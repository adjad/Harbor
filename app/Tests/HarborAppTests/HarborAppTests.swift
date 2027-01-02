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

    // MARK: - OverlayPanel Bounds

    @MainActor
    func testOverlayPanelFixedHostHeightPreservesSmoothOpen() {
        XCTAssertEqual(OverlayPanel.hostHeight, 8192)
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

    func testStreamlinedSettingsSearchRedirectsAndResetLocalDefaults() {
        // Five single-row tabs with backward-compatible legacy redirects.
        XCTAssertEqual(QuickSettingsSection.allCases.map(\.title),
                       ["General", "Schedule", "Models", "Accounts", "Privacy"])

        let suiteName = "com.harbor.tests.settings-reset-\(UUID().uuidString)"
        let defaults = UserDefaults(suiteName: suiteName)!
        defer { defaults.removePersistentDomain(forName: suiteName) }

        for (legacy, expected): (String, QuickSettingsSection) in [
            ("voice", .general), ("brief", .schedule), ("power", .models),
            ("apps", .accounts), ("phone", .accounts), ("google", .accounts),
            ("advanced", .privacy),
        ] {
            defaults.set(legacy, forKey: QuickSettingsSection.defaultsKey)
            XCTAssertEqual(QuickSettingsSection.saved(in: defaults), expected, "legacy \(legacy)")
        }

        // Instant search routes collapsed items straight to their sub-page/disclosure.
        XCTAssertTrue(QuickSettingsSearchIndex.search("gpu").contains {
            $0.id == "engine-tuning" && $0.route.modelsPage == .advanced
        })
        XCTAssertTrue(QuickSettingsSearchIndex.search("reset defaults").contains {
            $0.id == "reset-defaults" && $0.route.openTroubleshooting
        })
        XCTAssertTrue(QuickSettingsSearchIndex.search("slack").contains { $0.route.section == .accounts })
        XCTAssertTrue(QuickSettingsSearchIndex.search("   ").isEmpty)

        // Seed non-default toggleable preferences plus account/calendar IDs that MUST survive.
        defaults.set(1.25, forKey: Theme.textSizeKey)
        defaults.set(VoiceReplyMode.always.rawValue, forKey: VoiceReplyMode.defaultsKey)
        defaults.set("com.apple.voice.compact.en-US.Samantha", forKey: ReadAloudVoice.defaultsKey)
        defaults.set(1.3, forKey: ReadAloudVoice.rateKey)
        defaults.set(["ideate"], forKey: SettingsDefaultsResetter.wildcardTabsKey)
        defaults.set("sketch", forKey: SettingsDefaultsResetter.ideateKindKey)
        defaults.set(true, forKey: BrowserHistoryReader.enabledKey)
        defaults.set(false, forKey: ContactsReader.enabledKey)
        defaults.set(true, forKey: DayCalendarSyncSettings.enabledKey)
        defaults.set(false, forKey: AmbientShortcutSettings.replyKey)
        defaults.set(false, forKey: AmbientShortcutSettings.summarizeKey)
        defaults.set(false, forKey: AmbientShortcutSettings.proofreadKey)
        defaults.set("cal-keep-me", forKey: "dayCalendarSync.calendarID")
        defaults.set("keep-consent", forKey: "HarborCloudConsents")

        let count = SettingsDefaultsResetter.resetLocalDefaults(in: defaults, postNotifications: false)
        XCTAssertEqual(count, 11)
        XCTAssertEqual(defaults.double(forKey: Theme.textSizeKey), 1.0)
        XCTAssertEqual(defaults.string(forKey: VoiceReplyMode.defaultsKey), VoiceReplyMode.afterVoice.rawValue)
        XCTAssertEqual(defaults.string(forKey: ReadAloudVoice.defaultsKey), "")
        XCTAssertEqual(defaults.double(forKey: ReadAloudVoice.rateKey), 1.0)
        XCTAssertNil(defaults.object(forKey: SettingsDefaultsResetter.wildcardTabsKey))
        XCTAssertNil(defaults.object(forKey: SettingsDefaultsResetter.ideateKindKey))
        XCTAssertFalse(defaults.bool(forKey: BrowserHistoryReader.enabledKey))
        // Privacy opt-outs (Contacts) and non-toggle account/data keys must stay untouched.
        XCTAssertFalse(defaults.bool(forKey: ContactsReader.enabledKey))
        XCTAssertFalse(defaults.bool(forKey: DayCalendarSyncSettings.enabledKey))
        XCTAssertTrue(defaults.bool(forKey: AmbientShortcutSettings.replyKey))
        XCTAssertTrue(defaults.bool(forKey: AmbientShortcutSettings.summarizeKey))
        XCTAssertTrue(defaults.bool(forKey: AmbientShortcutSettings.proofreadKey))
        XCTAssertEqual(defaults.string(forKey: "dayCalendarSync.calendarID"), "cal-keep-me")
        XCTAssertEqual(defaults.string(forKey: "HarborCloudConsents"), "keep-consent")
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

    // MARK: - Option 2: iCloud Private DB E2E Crypto & Relay Processor

    func testPhoneICloudCryptoRoundtripTamperAndAADRejection() throws {
        // 32 bytes of 0x11 in unpadded base64url (43 chars) — shared cross-platform vector with iOS HarborPhoneKit.
        let key = "ERERERERERERERERERERERERERERERERERERERERERE"
        XCTAssertTrue(PhoneICloudCrypto.isValidKey(key))
        XCTAssertFalse(PhoneICloudCrypto.isValidKey("short-key"))
        XCTAssertFalse(PhoneICloudCrypto.isValidKey(String(repeating: "!", count: 43)))

        let meta = PhoneICloudCrypto.EnvelopeMetadata(
            macId: "mac-uuid-1",
            deviceId: "dev01",
            requestId: "req-100",
            direction: .phoneToMac,
            seq: 0
        )
        let plaintext = Data(#"{"kind":"hello"}"#.utf8)
        let sealed = try PhoneICloudCrypto.seal(plaintext, masterKeyBase64URL: key, metadata: meta)
        XCTAssertNotEqual(sealed, plaintext)
        let opened = try PhoneICloudCrypto.open(sealed, masterKeyBase64URL: key, metadata: meta)
        XCTAssertEqual(opened, plaintext)

        // Tampered ciphertext byte MUST fail authentication.
        var tampered = sealed
        tampered[tampered.count - 1] ^= 0x01
        XCTAssertThrowsError(try PhoneICloudCrypto.open(tampered, masterKeyBase64URL: key, metadata: meta))

        // Wrong direction, wrong deviceId, wrong macId, wrong seq, wrong requestId MUST fail AAD verification.
        XCTAssertThrowsError(try PhoneICloudCrypto.open(
            sealed,
            masterKeyBase64URL: key,
            metadata: PhoneICloudCrypto.EnvelopeMetadata(macId: "mac-uuid-1", deviceId: "dev01", requestId: "req-100", direction: .macToPhone, seq: 0)
        ))
        XCTAssertThrowsError(try PhoneICloudCrypto.open(
            sealed,
            masterKeyBase64URL: key,
            metadata: PhoneICloudCrypto.EnvelopeMetadata(macId: "mac-uuid-1", deviceId: "dev02", requestId: "req-100", direction: .phoneToMac, seq: 0)
        ))
        XCTAssertThrowsError(try PhoneICloudCrypto.open(
            sealed,
            masterKeyBase64URL: key,
            metadata: PhoneICloudCrypto.EnvelopeMetadata(macId: "mac-uuid-2", deviceId: "dev01", requestId: "req-100", direction: .phoneToMac, seq: 0)
        ))
        XCTAssertThrowsError(try PhoneICloudCrypto.open(
            sealed,
            masterKeyBase64URL: key,
            metadata: PhoneICloudCrypto.EnvelopeMetadata(macId: "mac-uuid-1", deviceId: "dev01", requestId: "req-100", direction: .phoneToMac, seq: 1)
        ))
        XCTAssertThrowsError(try PhoneICloudCrypto.open(
            sealed,
            masterKeyBase64URL: "IiIiIiIiIiIiIiIiIiIiIiIiIiIiIiIiIiIiIiIiIiI",
            metadata: meta
        ))

        // Deterministic cross-platform HKDF + AAD check (exact match with iOS ICloudRelayCrypto).
        let expectedAAD = "harbor-ck-v1|mac-uuid-1|dev01|req-100|phone_to_mac|0"
        XCTAssertEqual(String(data: PhoneICloudCrypto.associatedData(for: meta), encoding: .utf8), expectedAAD)
    }

    @MainActor
    func testPhoneICloudRelayEntitlementCheckDoesNotCrashOnUnentitledTestBinary() async {
        // Test runner binary does NOT carry CloudKit entitlements: must safely return false & stay dormant.
        XCTAssertFalse(PhoneICloudRelay.hasICloudContainerEntitlement())
        let relay = PhoneICloudRelay()
        XCTAssertEqual(relay.status, .needsSignedBuild)
        await relay.startIfNeeded()
        XCTAssertEqual(relay.status, .needsSignedBuild)
    }

    func testPhoneICloudRelayProcessorHandlesHelloRejectsReplayRevocationAndAlwaysScope() async throws {
        final class FakeExecutor: PhoneICloudBackendExecutor, @unchecked Sendable {
            private let lock = NSLock()
            var seenDevices: [String] = []
            var approveCalls: [(String, String, Bool, String)] = []

            func checkBackendReachable() async -> Bool { true }
            func markDeviceSeen(_ deviceId: String) async {
                lock.withLock { seenDevices.append(deviceId) }
            }
            func runAgent(
                prompt: String,
                sessionId: String?,
                onEvent: @escaping @Sendable (PhoneRelayEventDTO) async -> Void
            ) async throws {
                await onEvent(PhoneRelayEventDTO(type: "session", id: "sess-42"))
                await onEvent(PhoneRelayEventDTO(type: "delta", text: "Echo: \(prompt)"))
                await onEvent(PhoneRelayEventDTO(type: "done"))
            }
            func approve(
                sessionId: String,
                actionId: String,
                requestId: String?,
                approved: Bool,
                scope: String
            ) async throws -> Bool {
                lock.withLock { approveCalls.append((sessionId, actionId, approved, scope)) }
                return true
            }
        }

        final class Collector: @unchecked Sendable {
            private let lock = NSLock()
            var envelopes: [PhoneICloudOutgoingEnvelope] = []
            func append(_ e: PhoneICloudOutgoingEnvelope) { lock.withLock { envelopes.append(e) } }
            func all() -> [PhoneICloudOutgoingEnvelope] { lock.withLock { envelopes } }
        }

        let key = "ERERERERERERERERERERERERERERERERERERERERERE"
        let macId = "mac-test-1"
        let deviceId = "dev-iphone-1"
        let snapshot = PhoneICloudKeysSnapshot(
            container: PhoneICloudCrypto.defaultContainerID,
            zone: PhoneICloudCrypto.zoneName,
            macId: macId,
            macName: "Adi's MacBook",
            keys: [deviceId: key],
            deviceNames: [deviceId: "Adi's iPhone"]
        )
        let processor = PhoneICloudRelayProcessor()
        let executor = FakeExecutor()
        let collector = Collector()

        func makeIncoming(requestId: String, payload: PhoneRelayRequestPayload, dev: String = deviceId) throws -> PhoneICloudIncomingEnvelope {
            let meta = PhoneICloudCrypto.EnvelopeMetadata(
                macId: macId,
                deviceId: dev,
                requestId: requestId,
                direction: .phoneToMac,
                seq: 0
            )
            let cipher = try PhoneICloudCrypto.seal(try JSONEncoder().encode(payload), masterKeyBase64URL: key, metadata: meta)
            return PhoneICloudIncomingEnvelope(
                recordID: "req-\(requestId)",
                macId: macId,
                deviceId: dev,
                requestId: requestId,
                seq: 0,
                ciphertext: cipher,
                createdAt: Date(),
                expiresAt: Date().addingTimeInterval(300)
            )
        }

        // 1. Valid encrypted hello succeeds and marks device seen.
        let helloReq = try makeIncoming(requestId: "r-hello-1", payload: PhoneRelayRequestPayload(kind: "hello"))
        let helloOutcome = await processor.handleEncryptedRequest(helloReq, snapshot: snapshot, executor: executor) {
            collector.append($0)
        }
        XCTAssertEqual(helloOutcome, .handled)
        XCTAssertEqual(executor.seenDevices, [deviceId])
        let outHello = try XCTUnwrap(collector.all().last)
        let outHelloPlain = try PhoneICloudCrypto.open(
            outHello.ciphertext,
            masterKeyBase64URL: key,
            metadata: PhoneICloudCrypto.EnvelopeMetadata(
                macId: macId,
                deviceId: deviceId,
                requestId: "r-hello-1",
                direction: .macToPhone,
                seq: outHello.seq
            )
        )
        let decodedHello = try JSONDecoder().decode(PhoneRelayResponsePayload.self, from: outHelloPlain)
        XCTAssertEqual(decodedHello.kind, "hello")
        XCTAssertEqual(decodedHello.macName, "Adi's MacBook")
        XCTAssertEqual(decodedHello.backendReachable, true)
        XCTAssertEqual(decodedHello.isFinal, true)

        // 2. Replaying the exact same requestId MUST be rejected!
        let replayOutcome = await processor.handleEncryptedRequest(helloReq, snapshot: snapshot, executor: executor) {
            collector.append($0)
        }
        XCTAssertEqual(replayOutcome, .rejectedReplay)

        // 3. Revoked device (absent from snapshot.keys) MUST be rejected immediately!
        let revokedSnapshot = PhoneICloudKeysSnapshot(
            container: snapshot.container,
            zone: snapshot.zone,
            macId: macId,
            macName: snapshot.macName,
            keys: [:],
            deviceNames: [:]
        )
        let revokedReq = try makeIncoming(requestId: "r-revoked-1", payload: PhoneRelayRequestPayload(kind: "hello"))
        let revokedOutcome = await processor.handleEncryptedRequest(revokedReq, snapshot: revokedSnapshot, executor: executor) {
            collector.append($0)
        }
        XCTAssertEqual(revokedOutcome, .rejectedRevokedOrUnknown)

        // 4. Approval with scope == "always" MUST be refused and NEVER forwarded to executor.approve!
        let alwaysReq = try makeIncoming(
            requestId: "r-approve-always",
            payload: PhoneRelayRequestPayload(
                kind: "approve",
                sessionId: "s1",
                actionId: "a1",
                approved: true,
                scope: "always"
            )
        )
        let alwaysOutcome = await processor.handleEncryptedRequest(alwaysReq, snapshot: snapshot, executor: executor) {
            collector.append($0)
        }
        XCTAssertEqual(alwaysOutcome, .rejectedForbiddenScope)
        XCTAssertTrue(executor.approveCalls.isEmpty)

        // 5. Approval with scope == "once" succeeds and forwards cleanly.
        let onceReq = try makeIncoming(
            requestId: "r-approve-once",
            payload: PhoneRelayRequestPayload(
                kind: "approve",
                sessionId: "s1",
                actionId: "a1",
                approved: true,
                scope: "once"
            )
        )
        let onceOutcome = await processor.handleEncryptedRequest(onceReq, snapshot: snapshot, executor: executor) {
            collector.append($0)
        }
        XCTAssertEqual(onceOutcome, .handled)
        XCTAssertEqual(executor.approveCalls.count, 1)
        XCTAssertEqual(executor.approveCalls.first?.3, "once")
    }

    func testEngineSettingsActiveSummaryAndPendingSwitchWording() {
        let bundled = EngineSettingsView.activeSummary(isBundled: true, running: true, version: "0.8.7")
        XCTAssertEqual(bundled.badge, "Built-in engine · active")
        XCTAssertTrue(bundled.detail.contains("8791"))
        XCTAssertTrue(bundled.detail.contains("oMLX 0.8.7"))

        let external = EngineSettingsView.activeSummary(isBundled: false, running: true, version: "0.8.7")
        XCTAssertEqual(external.badge, "Your own oMLX · active")
        XCTAssertTrue(external.detail.contains("8000"))
        XCTAssertTrue(external.detail.contains("built-in engine is off"))

        let stopped = EngineSettingsView.activeSummary(isBundled: false, running: false)
        XCTAssertEqual(stopped.badge, "Your own oMLX · not running")

        XCTAssertNil(EngineSettingsView.pendingSwitchLine(activeBundled: true, configuredBundled: true))
        let pending = EngineSettingsView.pendingSwitchLine(activeBundled: true, configuredBundled: false)
        XCTAssertNotNil(pending)
        XCTAssertTrue(pending?.contains("Built-in engine") == true)
        XCTAssertTrue(pending?.contains("My installed oMLX") == true)
    }
}
