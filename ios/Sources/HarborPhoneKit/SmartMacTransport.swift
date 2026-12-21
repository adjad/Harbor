import Foundation

public enum ActiveMacTransport: String, Equatable, Sendable {
    case localWiFi = "Local Wi-Fi (Encrypted)"
    case tailscale = "Tailscale"
    case iCloud = "iCloud (End-to-End Encrypted)"
}

/// Automatically routes between fast direct local Wi-Fi (Pinned TLS + Bonjour) / Tailscale
/// and seamless away-from-home end-to-end encrypted iCloud Private DB relay.
///
/// Security invariants:
/// - Always prefers direct local Wi-Fi when on the same network (`< 50 ms`).
/// - Fails over to iCloud ONLY when direct transport throws `GatewayError.unreachable`.
/// - NEVER swallows or fails over on `.unauthorized` or `.unverified` security errors!
/// - Probes reachability before dispatching an `agent` prompt so a turn is never double-executed.
public actor SmartMacTransport {
    public nonisolated let pairing: MacPairing
    public nonisolated let gateway: GatewayClient
    public nonisolated let icloud: ICloudRelayClient?
    private var lastTransport: ActiveMacTransport?

    public init(
        pairing: MacPairing,
        gateway: GatewayClient? = nil,
        icloud: ICloudRelayClient? = nil
    ) {
        self.pairing = pairing
        self.gateway = gateway ?? GatewayClient(pairing: pairing)
        if let icloud {
            self.icloud = icloud
        } else if pairing.hasICloudRelay {
            self.icloud = try? ICloudRelayClient(pairing: pairing)
        } else {
            self.icloud = nil
        }
    }

    public func activeTransport() -> ActiveMacTransport? {
        lastTransport
    }

    public func hello() async throws -> (hello: GatewayHello, transport: ActiveMacTransport) {
        if gateway.hasDirectEndpoints {
            do {
                let response = try await gateway.hello()
                let transport = await gateway.activeDirectTransport() ?? .localWiFi
                lastTransport = transport
                return (response, transport)
            } catch GatewayError.unreachable {
                // Direct path unreachable (e.g. walked onto 5G/cellular); fall through to iCloud.
            }
        }
        if let icloud {
            let response = try await icloud.hello()
            lastTransport = .iCloud
            return (response, .iCloud)
        }
        throw GatewayError.unreachable
    }

    public func approve(_ request: ApprovalRequest, approved: Bool, scope: ApprovalScope) async throws {
        if lastTransport == .iCloud, let icloud {
            try await icloud.approve(request, approved: approved, scope: scope)
            return
        }
        if gateway.hasDirectEndpoints {
            do {
                try await gateway.approve(request, approved: approved, scope: scope)
                return
            } catch GatewayError.unreachable {
                // Direct network dropped while card was open; fall through to iCloud.
            }
        }
        if let icloud {
            lastTransport = .iCloud
            try await icloud.approve(request, approved: approved, scope: scope)
            return
        }
        throw GatewayError.unreachable
    }

    public nonisolated func agent(prompt: String, sessionId: String?) -> AsyncThrowingStream<ChatEvent, Error> {
        AsyncThrowingStream { continuation in
            let task = Task {
                do {
                    let chosen = try await self.resolveTransportForAgent()
                    let stream: AsyncThrowingStream<ChatEvent, Error>
                    switch chosen {
                    case .localWiFi, .tailscale:
                        stream = self.gateway.agent(prompt: prompt, sessionId: sessionId)
                    case .iCloud:
                        guard let icloud = self.icloud else { throw GatewayError.unreachable }
                        stream = icloud.agent(prompt: prompt, sessionId: sessionId)
                    }
                    for try await event in stream {
                        continuation.yield(event)
                    }
                    continuation.finish()
                } catch is CancellationError {
                    continuation.finish()
                } catch {
                    continuation.finish(throwing: error)
                }
            }
            continuation.onTermination = { _ in task.cancel() }
        }
    }

    private func resolveTransportForAgent() async throws -> ActiveMacTransport {
        if gateway.hasDirectEndpoints {
            do {
                let transport = try await gateway.ensureReachable()
                lastTransport = transport
                return transport
            } catch GatewayError.unreachable {
                // Direct path unreachable: seamlessly fail over to encrypted iCloud relay.
            }
        }
        if icloud != nil {
            lastTransport = .iCloud
            return .iCloud
        }
        throw GatewayError.unreachable
    }
}
