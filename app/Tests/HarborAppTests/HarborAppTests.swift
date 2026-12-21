import AppKit
import Foundation
import XCTest
@testable import HarborApp

final class HarborAppTests: XCTestCase {

    // MARK: - BackendTrust

    func testBackendTrustParseIdentityValidAndMalformed() {
        let valid = Data(#"{"service":"harbor-backend","mode":"production","pid":4242,"launch_nonce":"abc123"}"#.utf8)
        let parsed = BackendTrust.parseIdentity(valid)
        XCTAssertEqual(parsed, BackendTrust.Identity(service: "harbor-backend", mode: "production",
                                                     pid: 4242, launchNonce: "abc123"))

        // Reject booleans coerced as NSNumber, negative/zero pids, or non-string nonces.
        XCTAssertNil(BackendTrust.parseIdentity(Data(#"{"service":"harbor-backend","mode":"production","pid":true}"#.utf8)))
        XCTAssertNil(BackendTrust.parseIdentity(Data(#"{"service":"harbor-backend","mode":"production","pid":0}"#.utf8)))
        XCTAssertNil(BackendTrust.parseIdentity(Data(#"{"service":"harbor-backend","mode":"production","pid":-5}"#.utf8)))
        XCTAssertNil(BackendTrust.parseIdentity(Data(#"{"service":"harbor-backend","mode":"production","pid":12,"launch_nonce":99}"#.utf8)))
        XCTAssertNil(BackendTrust.parseIdentity(Data("not json".utf8)))
    }

    func testBackendTrustDecideFailsClosed() {
        // Uninspectable port list must refuse rather than trust.
        let cannotInspect = BackendTrust.decide(listeners: nil, identity: .failed, receipt: .none, facts: { _ in nil })
        XCTAssertEqual(cannotInspect, .refused(.cannotInspect))
        XCTAssertFalse(cannotInspect.isTrusted)

        // Empty listener list means unreachable, not refused.
        let empty = BackendTrust.decide(listeners: [], identity: .failed, receipt: .none, facts: { _ in nil })
        XCTAssertEqual(empty, .unreachable)
        XCTAssertFalse(empty.isTrusted)

        // Plain-language descriptions never expose raw enum tags.
        XCTAssertTrue(BackendTrust.describe(.trusted(pids: [10])).contains("running"))
        XCTAssertTrue(BackendTrust.describe(.unreachable).contains("isn't running"))
        XCTAssertTrue(BackendTrust.describe(.refused(.cannotInspect)).contains("couldn't check"))
    }

    // MARK: - PlatformCredentialStore (pure validation, never touches real Keychain)

    func testPlatformCredentialStoreNormalizationAndPrefixRules() {
        XCTAssertEqual(PlatformCredentialStore.normalized("  tok-valid-sample-123  ", prefix: "tok-"),
                       "tok-valid-sample-123")
        XCTAssertNil(PlatformCredentialStore.normalized("   ", prefix: ""))
        XCTAssertNil(PlatformCredentialStore.normalized("alt-wrong-prefix", prefix: "tok-"))
        // Reject embedded whitespace, control chars, or non-ASCII characters.
        XCTAssertNil(PlatformCredentialStore.normalized("tok-has space", prefix: "tok-"))
        XCTAssertNil(PlatformCredentialStore.normalized("tok-has\nnewline", prefix: "tok-"))
        XCTAssertNil(PlatformCredentialStore.normalized("tok-café", prefix: "tok-"))
        // Enforce maxBytes ceiling.
        let exact = "tok-" + String(repeating: "a", count: PlatformCredentialStore.maxBytes - 4)
        XCTAssertEqual(PlatformCredentialStore.normalized(exact, prefix: "tok-"), exact)
        XCTAssertNil(PlatformCredentialStore.normalized(exact + "a", prefix: "tok-"))
    }

    func testPlatformCredentialStoreRejectsUnknownAccountWithoutTouchingKeychain() {
        XCTAssertFalse(PlatformCredentialStore.has(account: "not-a-real-platform-account"))
        XCTAssertThrowsError(try PlatformCredentialStore.save("tok-123", account: "not-a-real-platform-account", prefix: "tok-")) { error in
            guard case PlatformCredentialError.storage = error else {
                XCTFail("Expected .storage error, got \(error)")
                return
            }
        }
        // Invalid token format fails before Keychain write is ever attempted.
        XCTAssertThrowsError(try PlatformCredentialStore.save("bad-prefix", account: "slack-bot", prefix: "tok-")) { error in
            guard case PlatformCredentialError.invalidToken(let msg) = error else {
                XCTFail("Expected .invalidToken error, got \(error)")
                return
            }
            XCTAssertTrue(msg.contains("tok-"))
        }
    }

    // MARK: - OverlayPanel Dynamic Host Bounds

    @MainActor
    func testOverlayPanelComputeHostHeightCollapsedAndExpandedClampedToVisibleFrame() {
        // Collapsed pill height matches hardware notch / bar height (~32-36 pt), never 8192 pt.
        let collapsedNotch = OverlayPanel.computeHostHeight(
            collapsed: true, barHeight: 34, maxPanelHeight: 950, visibleFrameHeight: 944
        )
        XCTAssertEqual(collapsedNotch, 34)
        XCTAssertLessThan(collapsedNotch, 44)

        // Expanded height clamps strictly to visibleFrameHeight (<= visibleFrame.height, never 8192).
        let expandedClamped = OverlayPanel.computeHostHeight(
            collapsed: false, barHeight: 34, maxPanelHeight: 1200, visibleFrameHeight: 900
        )
        XCTAssertEqual(expandedClamped, 900)
        XCTAssertLessThanOrEqual(expandedClamped, 900)

        let expandedFits = OverlayPanel.computeHostHeight(
            collapsed: false, barHeight: 34, maxPanelHeight: 780, visibleFrameHeight: 900
        )
        XCTAssertEqual(expandedFits, 780)

        // Fallback when barHeight is zero uses reference notch height (32 pt), clamped to visible frame.
        let fallbackCollapsed = OverlayPanel.computeHostHeight(
            collapsed: true, barHeight: 0, maxPanelHeight: 800, visibleFrameHeight: 900
        )
        XCTAssertEqual(fallbackCollapsed, SurfaceLayout.referenceNotch.height)

        // Small screen safety: even collapsed clamps to visibleFrameHeight >= 1.
        let tinyScreen = OverlayPanel.computeHostHeight(
            collapsed: true, barHeight: 36, maxPanelHeight: 20, visibleFrameHeight: 20
        )
        XCTAssertEqual(tinyScreen, 20)
    }

    @MainActor
    func testOverlayPanelCoveringTopAnchoredBounds() {
        let current = NSRect(x: 400, y: 700, width: 640, height: 300) // top = 1000
        let target = NSRect(x: 300, y: 600, width: 840, height: 400)  // top = 1000
        let union = OverlayPanel.covering(current, target)
        XCTAssertEqual(union.maxY, 1000)
        XCTAssertEqual(union.width, 840)
        XCTAssertEqual(union.height, 400)
    }

    // MARK: - Idle Polling & Backoff Helpers

    @MainActor
    func testBackendReachabilityBackoffCalmsWhenHealthyAndIdle() {
        XCTAssertEqual(BackendManager.reachabilityPollInterval(answered: true, consecutiveHealthy: 1, consecutiveMisses: 0), 5)
        XCTAssertEqual(BackendManager.reachabilityPollInterval(answered: true, consecutiveHealthy: 2, consecutiveMisses: 0), 15)
        XCTAssertEqual(BackendManager.reachabilityPollInterval(answered: true, consecutiveHealthy: 3, consecutiveMisses: 0), 30)
        XCTAssertEqual(BackendManager.reachabilityPollInterval(answered: true, consecutiveHealthy: 10, consecutiveMisses: 0), 60)

        XCTAssertEqual(BackendManager.reachabilityPollInterval(answered: false, consecutiveHealthy: 0, consecutiveMisses: 1), 2)
        XCTAssertEqual(BackendManager.reachabilityPollInterval(answered: false, consecutiveHealthy: 0, consecutiveMisses: 4), 15)
    }

    @MainActor
    func testOverlaySSEAndSyncProgressBackoffCurves() {
        // Routine rotation reconnects calmly after 1 s; disconnects back off up to 30 s.
        XCTAssertEqual(OverlayModel.sseReconnectDelay(consecutiveFailures: 0), 1)
        XCTAssertEqual(OverlayModel.sseReconnectDelay(consecutiveFailures: 1), 2)
        XCTAssertEqual(OverlayModel.sseReconnectDelay(consecutiveFailures: 3), 8)
        XCTAssertEqual(OverlayModel.sseReconnectDelay(consecutiveFailures: 6), 30)

        // Sync progress slows down when notch is collapsed and not building a daily summary.
        XCTAssertEqual(OverlayModel.syncProgressPollInterval(pollIndex: 0, collapsed: true, dailySummaryRunning: false), 15)
        XCTAssertEqual(OverlayModel.syncProgressPollInterval(pollIndex: 0, collapsed: false, dailySummaryRunning: false), 1.5)
        XCTAssertEqual(OverlayModel.syncProgressPollInterval(pollIndex: 5, collapsed: false, dailySummaryRunning: false), 5)

        // PlatformsModel channel selection retries back off exponentially to 30 s.
        XCTAssertEqual(PlatformsModel.retryDelay(attempt: 0), 2)
        XCTAssertEqual(PlatformsModel.retryDelay(attempt: 2), 8)
        XCTAssertEqual(PlatformsModel.retryDelay(attempt: 5), 30)
    }

    // MARK: - macOS Floor Mismatch Fallback (Option A: macOS 15.6 vs 26.2+ engine)

    func testSetupStatusOlderMacosFallbackDetectsOllamaAndReportsVersions() throws {
        let json = """
        {
          "ready": false,
          "remote_only": false,
          "host_macos": "15.6",
          "engine_minimum_macos": "26.2",
          "bundled_engine_supported": false,
          "bundled_engine": {
            "available": false,
            "minimum_macos": "26.2",
            "unavailable_reason": "The bundled engine needs macOS 26.2 or newer (this Mac has 15.6)"
          },
          "hardware": {"chip": "Apple M3", "ram_gb": 16, "tier": "standard"},
          "omlx": {"installed": false, "running": false, "bundled": false, "model_dir": null, "min_macos": 26, "url": "https://github.com/jundot/omlx", "admin_url": "http://127.0.0.1:8000/admin"},
          "models": {"source": "saved", "installed": [], "recommended": "Gemma-Wisp", "use": null, "warning": null, "recommended_label": "Gemma 4", "fits": true, "download": null, "embedding_download": null},
          "roles": [{"role": "general", "label": "General", "model": "Gemma-Wisp", "endpoint": "local"}],
          "engines": [
            {"id": "omlx", "label": "oMLX", "port": 8000, "runs_tools": true, "summary": "", "how_to_start": "", "url": null, "running": false, "models": 0, "model_ids": []},
            {"id": "ollama", "label": "Ollama", "port": 11434, "runs_tools": false, "summary": "", "how_to_start": "", "url": "https://ollama.com", "running": true, "models": 1, "model_ids": ["llama3.2:latest"]}
          ],
          "checks": [
            {"id": "engine", "state": "todo", "title": "This Mac can't run Harbor's built-in engine or oMLX", "detail": "Both need a newer macOS than this Mac has (macOS 15).", "action": "unsupported_macos", "url": null}
          ],
          "disclosure": "Test disclosure",
          "configuration_token": null
        }
        """
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        let status = try decoder.decode(SetupStatus.self, from: Data(json.utf8))

        XCTAssertEqual(status.hostMacos, "15.6")
        XCTAssertEqual(status.engineMinimumMacos, "26.2")
        XCTAssertEqual(status.bundledEngineSupported, false)
        XCTAssertTrue(status.isOlderMacosForBundledEngine)
        XCTAssertTrue(status.unsupportedMacosSummary.contains("15.6"))
        XCTAssertTrue(status.unsupportedMacosSummary.contains("26.2+"))
        XCTAssertEqual(status.runningExternalLocalEngines.map(\.id), ["ollama"])
        XCTAssertEqual(status.runningExternalLocalEngines.first?.modelIds, ["llama3.2:latest"])

        // FirstRunBrain routes cleanly to .unavailable (never .needsDownload).
        let brain = FirstRunBrain.from(status: status, downloads: [])
        guard case .unavailable(let reason) = brain else {
            XCTFail("Expected .unavailable on macOS 15.6, got \(brain)")
            return
        }
        XCTAssertTrue(reason.contains("26.2"))
    }

    // MARK: - Google OAuth / NotchConnectGoogle State & ActForConsent Helpers

    func testNotchGoogleStageAndConsentHelpers() {
        let waiting = NotchGoogleStage.from(
            authorization: ["generation": 3, "state": "authorizing"],
            generation: 3,
            current: .starting
        )
        XCTAssertEqual(waiting, .waiting)
        XCTAssertTrue(waiting.busy)

        let superseded = NotchGoogleStage.from(
            authorization: ["generation": 4, "state": "authorizing"],
            generation: 3,
            current: .waiting
        )
        guard case .failed(let msg) = superseded else {
            XCTFail("Expected .failed on generation mismatch, got \(superseded)")
            return
        }
        XCTAssertTrue(msg.contains("replaced"))

        let ready = NotchGoogleStage.from(
            authorization: ["generation": 3, "state": "connected", "phase": "ready",
                            "email": "user@example.com", "analyze": "requested"],
            generation: 3,
            current: .analyzing
        )
        XCTAssertEqual(ready, .connected("user@example.com", analyze: "requested"))
        XCTAssertFalse(ready.busy)

        // ActForConsent mapping stays pure and nonisolated.
        XCTAssertEqual(ActForConsent.kind(method: "calendar_event", title: "Dentist"), .add)
        XCTAssertEqual(ActForConsent.kind(method: "block_time", title: "Deep work"), .hold)
        XCTAssertEqual(ActForConsent.kind(method: "reminder", title: "Reply to Alex"), .followUp)
        XCTAssertNil(ActForConsent.kind(method: "send_email", title: "Send"))
    }

    // MARK: - WS-2 Built-in PKCE Google OAuth State & Visibility

    func testWS2GooglePKCEStatusVisibilityAndIncrementalConsentCopy() {
        XCTAssertEqual(NotchGoogleModel.continueTitle, "Continue with Google")
        XCTAssertTrue(NotchGoogleModel.consentText.contains("read-only Gmail and Google Calendar"))
        XCTAssertTrue(NotchGoogleModel.consentText.contains("Upgrade anytime"))

        let builtinStatus = GoogleStatus.parse([
            "configured": true,
            "client_source": "builtin",
            "can_connect": true,
            "accounts": [],
        ])
        XCTAssertEqual(builtinStatus.clientSource, "builtin")
        XCTAssertTrue(builtinStatus.canConnect)
        XCTAssertEqual(GoogleConsentCopy.notice(builtinStatus), GoogleConsentCopy.unverified)

        // First-connect row appears when loaded, unlinked, and built-in PKCE client is available.
        XCTAssertFalse(NotchGoogleVisibility.showsConnect(loaded: false, status: builtinStatus, signInInProgress: false))
        XCTAssertTrue(NotchGoogleVisibility.showsConnect(loaded: true, status: builtinStatus, signInInProgress: false))
        XCTAssertTrue(NotchGoogleVisibility.showsConnect(loaded: false, status: builtinStatus, signInInProgress: true))

        let cancelled = NotchGoogleStage.from(
            authorization: ["generation": 7, "state": "cancelled"],
            generation: 7,
            current: .waiting
        )
        XCTAssertEqual(cancelled, .idle)

        let reading = NotchGoogleStage.from(
            authorization: ["generation": 7, "state": "connected", "phase": "reading"],
            generation: 7,
            current: .waiting
        )
        XCTAssertEqual(reading, .reading)
        XCTAssertTrue(reading.busy)
    }

    // MARK: - WS-4 Phone QR Renderer & Pairing Payload Parsing

    func testWS4PhoneQRRendererGeneratesValidImageAndRejectsInvalidInput() {
        XCTAssertNil(PhoneQRRenderer.image(for: "", pixelSize: 240))
        XCTAssertNil(PhoneQRRenderer.image(for: "harbor-pair://sample", pixelSize: 0))
        XCTAssertNil(PhoneQRRenderer.image(for: "harbor-pair://sample", pixelSize: -10))

        let payload = #"{"v":1,"host":"100.64.0.10","port":8770,"code":"sample-pairing-code"}"#
        let img = PhoneQRRenderer.image(for: payload, pixelSize: 240)
        XCTAssertNotNil(img)
        XCTAssertEqual(img?.size.width, 240)
        XCTAssertEqual(img?.size.height, 240)
    }

    func testWS4PhonePairStatusAndDeviceParsing() {
        let parsedStatus = PhonePairStatus.parse([
            "gateway": ["running": true, "port": 8770, "host": "100.64.0.10"],
            "tailscale": ["state": "ready", "message": "Connected", "ip": "100.64.0.10", "name": "macbook.ts.net"],
            "pairing": ["active": true, "claimed": false, "device_id": "dev-1"],
            "lan": ["ip": "192.168.1.5", "note": "Same Wi-Fi"],
            "has_paired_devices": true,
        ])
        XCTAssertTrue(parsedStatus.gatewayRunning)
        XCTAssertEqual(parsedStatus.gatewayPort, 8770)
        XCTAssertEqual(parsedStatus.gatewayHost, "100.64.0.10")
        XCTAssertEqual(parsedStatus.tailscaleState, "ready")
        XCTAssertEqual(parsedStatus.tailscaleIP, "100.64.0.10")
        XCTAssertTrue(parsedStatus.pairingActive)
        XCTAssertFalse(parsedStatus.pairingClaimed)
        XCTAssertEqual(parsedStatus.pairingDeviceId, "dev-1")
        XCTAssertTrue(parsedStatus.hasPairedDevices)

        // Missing or empty id is rejected.
        XCTAssertNil(PairedPhoneDevice.parse(["name": "No ID"]))
        XCTAssertNil(PairedPhoneDevice.parse(["id": "", "name": "Empty ID"]))

        let waitingDevice = PairedPhoneDevice.parse(["id": "dev-1", "name": "Adi's iPhone", "waiting": true])
        XCTAssertEqual(waitingDevice?.name, "Adi's iPhone")
        XCTAssertEqual(waitingDevice?.statusLine, "Waiting for scan…")

        let staleDevice = PairedPhoneDevice.parse(["id": "dev-2", "name": "", "unused_90_days": true])
        XCTAssertEqual(staleDevice?.name, "iPhone")
        XCTAssertEqual(staleDevice?.statusLine, "Unused for 90 days · Pair again")

        let idleDevice = PairedPhoneDevice.parse(["id": "dev-3", "name": "Work iPhone"])
        XCTAssertEqual(idleDevice?.statusLine, "Paired · Not connected yet")
    }

    func testPhoneLanTLSStatusParsingAndBonjourTXTRecord() {
        let fullFP = String(repeating: "a1b2c3d4", count: 8)
        let parsed = PhonePairStatus.parse([
            "gateway": [
                "running": true,
                "transport": "lan",
                "scheme": "https",
                "port": 8799,
                "host": "192.168.1.42",
                "tls_fp": fullFP,
            ],
            "tailscale": ["state": "not_installed", "message": "Tailscale isn't installed."],
            "pairing": ["active": false, "claimed": false],
            "lan": [
                "available": true,
                "ip": "192.168.1.42",
                "host": "harbor-mac.local",
                "tls_fp": fullFP,
                "note": "Ready over Wi-Fi",
            ],
            "can_pair": true,
            "has_paired_devices": true,
        ])
        XCTAssertTrue(parsed.canPair)
        XCTAssertTrue(parsed.lanAvailable)
        XCTAssertEqual(parsed.lanIP, "192.168.1.42")
        XCTAssertEqual(parsed.lanHost, "harbor-mac.local")
        XCTAssertEqual(parsed.lanTLSFingerprint, fullFP)
        XCTAssertEqual(parsed.gatewayTransport, "lan")
        XCTAssertEqual(parsed.gatewayScheme, "https")
        XCTAssertEqual(parsed.gatewayTLSFingerprint, fullFP)
        XCTAssertEqual(parsed.tailscaleState, "not_installed")

        // Bonjour TXT record must contain ONLY v=2, 16-char fp prefix, and mac (never any token/secret).
        let txtData = PhoneBonjourAdvertiser.txtRecordData(fingerprint: fullFP, macName: "Adi's MacBook Pro")
        let decoded = NetService.dictionary(fromTXTRecord: txtData)
        XCTAssertEqual(Set(decoded.keys), Set(["v", "fp", "mac"]))
        XCTAssertEqual(String(data: decoded["v"] ?? Data(), encoding: .utf8), "2")
        XCTAssertEqual(String(data: decoded["fp"] ?? Data(), encoding: .utf8), String(fullFP.prefix(16)))
        XCTAssertEqual(String(data: decoded["mac"] ?? Data(), encoding: .utf8), "Adi's MacBook Pro")
        XCTAssertNil(decoded["token"])
        XCTAssertNil(decoded["secret"])
    }
}
