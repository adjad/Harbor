import Foundation
import XCTest
@testable import HarborApp

/// JSON reply parsers and the settings contract validator. Input goes through
/// JSONSerialization so booleans and numbers bridge exactly as the service's do.
final class ParsersTests: XCTestCase {
    private func json(_ text: String, file: StaticString = #filePath, line: UInt = #line) -> [String: Any] {
        guard let object = try? JSONSerialization.jsonObject(with: Data(text.utf8)) as? [String: Any] else {
            XCTFail("fixture is not a JSON object", file: file, line: line)
            return [:]
        }
        return object
    }

    // MARK: - UserHours

    func testUserHoursWindowRejectsBooleansAndOutOfRangeMinutes() {
        XCTAssertEqual(UserHours.Window(json: json(#"{"start_minute": 540, "end_minute": 1440}"#)),
                       UserHours.Window(start: 540, end: 1440))
        XCTAssertNil(UserHours.Window(json: json(#"{"start_minute": true, "end_minute": 60}"#)))
        XCTAssertNil(UserHours.Window(json: json(#"{"start_minute": 0, "end_minute": 1441}"#)))
        XCTAssertNil(UserHours.Window(json: json(#"{"start_minute": -1, "end_minute": 60}"#)))
        XCTAssertNil(UserHours.Window(json: json(#"{"start_minute": "540", "end_minute": 600}"#)))
        XCTAssertNil(UserHours.Window(json: json(#"{"start_minute": 540}"#)))
        XCTAssertNil(UserHours.Window(json: nil))
        XCTAssertNil(UserHours.Window(json: "not a dictionary"))
    }

    func testUserHoursParsesTolerantlyAndKeepsDefaults() {
        let empty = UserHours(json: [:])
        XCTAssertEqual(empty, UserHours())
        XCTAssertEqual(empty.working, UserHours.defaultWorking)
        XCTAssertFalse(empty.isSet)

        let parsed = UserHours(json: json("""
        {"working": {"start_minute": 480, "end_minute": 960, "days": [0, 7, "x", 2, -1]},
         "quiet": {"start_minute": 600, "end_minute": 600},
         "offer_moves": false, "is_set": true,
         "brief_times": [780, 540, 540, 1440, -5, "noon"],
         "max_brief_times": 0}
        """))
        XCTAssertEqual(parsed.working, UserHours.Window(start: 480, end: 960))
        XCTAssertEqual(parsed.workingDays, [0, 2])
        XCTAssertTrue(parsed.quietIsOff)
        XCTAssertFalse(parsed.offerMoves)
        XCTAssertTrue(parsed.isSet)
        XCTAssertEqual(parsed.briefTimes, [540, 780])
        XCTAssertEqual(parsed.maxBriefTimes, 8, "a non-positive limit keeps the default")

        // Only invalid days: the default week stays rather than an empty one.
        let badDays = UserHours(json: json(#"{"working": {"start_minute": 480, "end_minute": 960, "days": [9]}}"#))
        XCTAssertEqual(badDays.workingDays, [0, 1, 2, 3, 4])
        // Only invalid Brief times: nil (the default day), not an empty choice.
        XCTAssertNil(UserHours(json: json(#"{"brief_times": [1440, -1]}"#)).briefTimes)
    }

    func testUserHoursBriefTimeTogglingAndSuggestions() {
        var hours = UserHours()
        XCTAssertEqual(hours.suggestedBriefTimes, [540, 720, 840, 1020])

        hours.briefTimes = [540]
        XCTAssertNil(hours.briefTimes(toggling: 540), "the last time can't be switched off")
        XCTAssertEqual(hours.briefTimes(toggling: 600), [540, 600])
        hours.briefTimes = [540, 600]
        hours.maxBriefTimes = 2
        XCTAssertNil(hours.briefTimes(toggling: 660), "never passes the limit")
        XCTAssertEqual(hours.briefTimes(toggling: 600), [540])
    }

    func testUserHoursSaveRulesPatchAndSummary() {
        var hours = UserHours()
        XCTAssertTrue(hours.canSave)
        XCTAssertEqual(hours.summaryLine, "I'll plan around 9 AM to 5 PM, and stay quiet from 10 PM to 8 AM.")
        XCTAssertEqual(hours.summaryLine(h24: true), "I'll plan around 09:00 to 17:00, and stay quiet from 22:00 to 08:00.")

        hours.workingDays = [4, 0, 2]
        let patch = hours.patch(timezone: "Europe/Paris")
        XCTAssertEqual(patch["timezone"] as? String, "Europe/Paris")
        XCTAssertEqual((patch["working"] as? [String: Any])?["days"] as? [Int], [0, 2, 4])
        XCTAssertEqual((patch["quiet"] as? [String: Any])?["start_minute"] as? Int, 1320)
        XCTAssertNil(patch["brief_times"], "saving hours never touches the Brief times")

        hours.quiet = UserHours.Window(start: 0, end: 0)
        XCTAssertEqual(hours.summaryLine, "I'll plan around 9 AM to 5 PM.")
        hours.workingDays = []
        XCTAssertFalse(hours.canSave)
        hours.workingDays = [0]
        hours.working = UserHours.Window(start: 600, end: 600)
        XCTAssertFalse(hours.canSave)

        let options = UserHours.options(including: 545)
        XCTAssertEqual(options.count, 49)
        XCTAssertTrue(options.contains(545))
        XCTAssertEqual(options, options.sorted())
        XCTAssertEqual(UserHours.options(including: 1500).count, 48, "an impossible saved time is not offered")
        XCTAssertEqual(UserHours.options(including: 1440, upTo: 1440).last, 1440)
    }

    func testHoursMoveOfferRequiresEveryFieldAndFlattensTitle() throws {
        let base = """
        {"id": "o1", "title": "Team \\"sync\\"\\n  now", "source_id": "evt-1", "when_ts": 1000,
         "duration_minutes": 30, "side": "before", "slot": {"start_ts": 5000, "label": "Tomorrow 10 AM"}}
        """
        let offer = try XCTUnwrap(HoursMoveOffer(json: json(base)))
        XCTAssertTrue(offer.isBefore)
        XCTAssertEqual(offer.line(eventTime: "7 AM"),
                       "“Team 'sync' now” is at 7 AM, before your working hours. Tomorrow 10 AM is free.")
        let request = offer.moveRequest(dayLabel: { $0 == 5000 ? "Tue" : "Mon" }, clock: { $0 == 5000 ? "10 AM" : "7 AM" })
        XCTAssertEqual(request, "Move this calendar event to Tue at 10 AM, keeping it 30 minutes: "
                       + "“Team 'sync' now” on Mon at 7 AM [calendar event evt-1]")

        XCTAssertNil(HoursMoveOffer(json: json(#"{"id": "o1", "title": "T", "source_id": "e", "when_ts": 1, "duration_minutes": 30}"#)))
        XCTAssertNil(HoursMoveOffer(json: json(#"{"id": "o1", "title": "T", "source_id": "e", "when_ts": 1, "duration_minutes": 0, "slot": {"start_ts": 2, "label": "L"}}"#)))
        XCTAssertNil(HoursMoveOffer(json: json(#"{"id": "", "title": "T", "source_id": "e", "when_ts": 1, "duration_minutes": 5, "slot": {"start_ts": 2, "label": "L"}}"#)))
        XCTAssertNil(HoursMoveOffer(json: json(#"{"id": "o1", "title": "T", "source_id": "e", "when_ts": 1, "duration_minutes": 5, "slot": {"start_ts": 2, "label": ""}}"#)))

        let after = try XCTUnwrap(HoursMoveOffer(json: json(#"{"id": "o2", "title": "\#(String(repeating: "x", count: 100))", "source_id": "e", "when_ts": 1, "duration_minutes": 5, "side": "after", "slot": {"start_ts": 2, "label": "L"}}"#)))
        XCTAssertFalse(after.isBefore)
        XCTAssertTrue(after.line(eventTime: "9 PM").contains(String(repeating: "x", count: 79) + "…"))
    }

    // MARK: - Stale reminders

    func testStaleReminderAskParseFiltersBadRows() throws {
        XCTAssertNil(StaleReminderAsk.parse(nil))
        XCTAssertNil(StaleReminderAsk.parse(json(#"{"asks": "nope"}"#)))
        XCTAssertEqual(StaleReminderAsk.parse(json(#"{"asks": []}"#)), [])

        let asks = try XCTUnwrap(StaleReminderAsk.parse(json("""
        {"asks": [
          {"source_id": "a", "title": "Buy stamps", "context": "Errands", "age_days": 9},
          {"source_id": "", "title": "No id"},
          {"source_id": "c", "title": ""},
          {"source_id": "d", "title": "Keep only", "actions": ["keep"]},
          {"source_id": "e", "title": "Both", "actions": ["delete", "keep", "snooze"], "reason": "overdue", "age_days": 3},
          {"source_id": "f", "title": "Passed", "passed_date": ""}
        ]}
        """)))
        XCTAssertEqual(asks.map(\.sourceID), ["a", "e", "f"])
        XCTAssertEqual(asks[0].context, "Errands")
        XCTAssertEqual(asks[0].ageDays, 9)
        XCTAssertFalse(asks[0].overdue)
        XCTAssertTrue(asks[1].overdue)
        XCTAssertNil(asks[2].passedDate, "an empty passed date is no date")
        XCTAssertEqual(asks[2].context, "")
    }

    func testStaleReminderFailureNeverClaimsAnUnknownDeleteDidNothing() {
        XCTAssertEqual(StaleReminderAsk.failure(status: 404, detail: "Gone from the list.", deleting: true), "Gone from the list.")
        XCTAssertEqual(StaleReminderAsk.failure(status: 404, detail: nil, deleting: false), "That reminder is no longer in the list.")
        XCTAssertEqual(StaleReminderAsk.failure(status: 409, detail: "", deleting: false), "That reminder can't be answered right now.")
        XCTAssertTrue(StaleReminderAsk.failure(status: 409, detail: nil, deleting: true).contains("couldn't confirm"))
        XCTAssertEqual(StaleReminderAsk.failure(status: 502, detail: nil, deleting: true), "Reminders didn't delete it.")
        // A 500 detail is not trusted: the delete may have happened.
        let unknown = StaleReminderAsk.failure(status: 500, detail: "Nothing was changed", deleting: true)
        XCTAssertTrue(unknown.contains("couldn't confirm"))
        XCTAssertFalse(unknown.contains("Nothing was changed"))
        XCTAssertEqual(StaleReminderAsk.failure(status: 500, detail: nil, deleting: false), "Couldn't keep it. Try again.")
    }

    // MARK: - Chats

    func testChatSummaryAndHistoryParsing() throws {
        XCTAssertNil(ChatSummary.parse(["title": "No id"]))
        XCTAssertNil(ChatSummary.parse(["id": ""]))
        let summary = try XCTUnwrap(ChatSummary.parse(json(#"{"id": "s1", "title": "   ", "last_used": 1700000000, "turn_count": 4}"#)))
        XCTAssertEqual(summary.title, "New chat")
        XCTAssertEqual(summary.lastUsed, Date(timeIntervalSince1970: 1_700_000_000))
        XCTAssertEqual(summary.turnCount, 4)
        XCTAssertEqual(summary.preview, "")
        let fractional = try XCTUnwrap(ChatSummary.parse(json(#"{"id": "s2", "title": " Plans ", "last_used": 12.5}"#)))
        XCTAssertEqual(fractional.title, "Plans")
        XCTAssertEqual(fractional.lastUsed.timeIntervalSince1970, 12.5)

        let messages = ChatHistory.messages(from: [
            ["role": "system", "content": "hidden"],
            ["role": "user", "content": "  What's on today?  "],
            ["role": "assistant", "content": "   "],
            ["role": "assistant", "content": "Two meetings.", "tool_digest": "read_calendar, search_email"],
            ["role": "user"],
        ])
        XCTAssertEqual(messages.map(\.role), [.user, .assistant])
        XCTAssertEqual(messages[0].text, "What's on today?")
        XCTAssertEqual(messages[1].tools.map(\.name), ["read_calendar", "search_email"])
        XCTAssertTrue(messages[1].tools.allSatisfy { $0.finished && $0.decision == "allow" })
    }

    func testChatCloudUseNeverClaimsLocalWhenUnsure() {
        XCTAssertNil(ChatCloudUse.active(from: nil))
        XCTAssertNil(ChatCloudUse.active(from: [:]))
        XCTAssertEqual(ChatCloudUse.active(from: json(#"{"enabled": false, "roles": ["reasoning"]}"#)), false)
        XCTAssertEqual(ChatCloudUse.active(from: json(#"{"enabled": true, "roles": ["reasoning"]}"#)), true)
        XCTAssertEqual(ChatCloudUse.active(from: json(#"{"enabled": true, "roles": []}"#)), false)
        XCTAssertEqual(ChatCloudUse.active(from: json(#"{"enabled": true, "roles": [], "super_model_enabled": true}"#)), true)
        // "Everything" running now, or still running until a pending restart.
        XCTAssertEqual(ChatCloudUse.active(from: json(#"{"enabled": true, "everything": true}"#)), true)
        XCTAssertEqual(ChatCloudUse.active(from: json(#"{"enabled": false, "everything": false, "restart_required": true}"#)), true)
        // Saved but not yet running: unknown.
        XCTAssertNil(ChatCloudUse.active(from: json(#"{"enabled": true, "everything": true, "restart_required": true}"#)))

        XCTAssertEqual(ChatCloudUse.ranOn(false), "This Mac")
        XCTAssertEqual(ChatCloudUse.ranOn(true), "This Mac or your cloud provider")
        XCTAssertEqual(ChatCloudUse.ranOn(nil), "—")
    }

    // MARK: - Settings contract

    func testSettingsContextValueRejectsBooleansFractionsAndRange() {
        XCTAssertEqual(SettingsResponseValidator.contextValue(NSNumber(value: 8192)), 8192)
        XCTAssertEqual(SettingsResponseValidator.contextValue(json(#"{"v": 32768}"#)["v"]), 32768)
        XCTAssertNil(SettingsResponseValidator.contextValue(json(#"{"v": true}"#)["v"]))
        XCTAssertNil(SettingsResponseValidator.contextValue(NSNumber(value: true)))
        XCTAssertNil(SettingsResponseValidator.contextValue(NSNumber(value: 8192.5)))
        XCTAssertNil(SettingsResponseValidator.contextValue(NSNumber(value: Double.nan)))
        XCTAssertNil(SettingsResponseValidator.contextValue(NSNumber(value: Double.infinity)))
        XCTAssertNil(SettingsResponseValidator.contextValue(NSNumber(value: -1)))
        XCTAssertNil(SettingsResponseValidator.contextValue(NSNumber(value: 262_145)))
        XCTAssertNil(SettingsResponseValidator.contextValue("8192"))
        XCTAssertNil(SettingsResponseValidator.contextValue(nil))
        XCTAssertNil(SettingsResponseValidator.contextValue(NSNumber(value: 4096), minimum: 8192))
    }

    func testSettingsQualificationReplyMustBeConsistent() {
        let passing = json(#"{"qualified": true, "effective_context": 16384, "checks": [{"id": "a", "label": "A", "ok": true}]}"#)
        XCTAssertTrue(SettingsResponseValidator.qualificationSucceeded(passing))
        XCTAssertTrue(SettingsResponseValidator.validQualificationResponse(passing, requestedContext: 16384))
        XCTAssertFalse(SettingsResponseValidator.validQualificationResponse(passing, requestedContext: 8192),
                       "an effective window larger than the one asked for is not trusted")
        XCTAssertFalse(SettingsResponseValidator.validQualificationResponse(passing, requestedContext: 100))

        // Claims success while a required check failed: malformed.
        let lying = json(#"{"qualified": true, "effective_context": 16384, "checks": [{"id": "a", "label": "A", "ok": false}]}"#)
        XCTAssertFalse(SettingsResponseValidator.valid(lying, path: "inference/local-provider/qualify"))
        XCTAssertFalse(SettingsResponseValidator.qualificationSucceeded(lying))

        // An honest failure validates but did not qualify.
        let failing = json(#"{"qualified": false, "effective_context": 16384, "checks": [{"id": "a", "label": "A", "ok": false}]}"#)
        XCTAssertTrue(SettingsResponseValidator.valid(failing, path: "inference/local-provider/qualify"))
        XCTAssertFalse(SettingsResponseValidator.qualificationSucceeded(failing))

        // An optional check failing does not fail the run; no required checks at all does.
        let optionalOnly = json(#"{"qualified": true, "effective_context": 16384, "checks": [{"id": "a", "label": "A", "ok": false, "required": false}]}"#)
        XCTAssertFalse(SettingsResponseValidator.valid(optionalOnly, path: "inference/local-provider/qualify"))
        let tooSmall = json(#"{"qualified": true, "effective_context": 4096, "checks": [{"id": "a", "label": "A", "ok": true}]}"#)
        XCTAssertFalse(SettingsResponseValidator.valid(tooSmall, path: "inference/local-provider/qualify"))
        let badCheck = json(#"{"qualified": false, "effective_context": 16384, "checks": [{"id": "a", "ok": true}]}"#)
        XCTAssertFalse(SettingsResponseValidator.valid(badCheck, path: "inference/local-provider/qualify"))
    }

    private func localProvider(_ overrides: [String: Any] = [:]) -> [String: Any] {
        var object = json("""
        {"enabled": true, "active": true, "authenticated": false, "roles": ["reasoning"],
         "base_url": "http://127.0.0.1:11434/", "api_prefix": "/v1", "model_id": "example-model",
         "context_window": 32768}
        """)
        for (key, value) in overrides { object[key] = value }
        return object
    }

    func testSettingsLocalProviderAcceptsOnlyLoopbackBindings() throws {
        XCTAssertTrue(SettingsResponseValidator.valid(localProvider(), path: "inference/local-provider"))
        let binding = try XCTUnwrap(SettingsResponseValidator.localBinding(localProvider()))
        XCTAssertEqual(binding.baseURL, "http://127.0.0.1:11434", "trailing slashes are dropped")
        XCTAssertEqual(binding.roles, ["reasoning"])
        XCTAssertNil(binding.qualifiedContext)

        let rejected: [(String, [String: Any])] = [
            ("localhost name", ["base_url": "http://localhost:11434"]),
            ("https", ["base_url": "https://127.0.0.1:11434"]),
            ("Harbor's own port", ["base_url": "http://127.0.0.1:8765"]),
            ("privileged port", ["base_url": "http://127.0.0.1:80"]),
            ("credentials in URL", ["base_url": "http://user:pw@127.0.0.1:11434"]),
            ("path", ["base_url": "http://127.0.0.1:11434/v1"]),
            ("query", ["base_url": "http://127.0.0.1:11434/?x=1"]),
            ("remote host", ["base_url": "http://10.0.0.2:11434"]),
            ("authenticated", ["authenticated": true]),
            ("unknown role", ["roles": ["everything"]]),
            ("duplicate role", ["roles": ["reasoning", "reasoning"]]),
            ("bad prefix", ["api_prefix": "v1"]),
            ("blank model", ["model_id": "   "]),
            ("boolean context", ["context_window": NSNumber(value: true)]),
            ("tiny context", ["context_window": 256]),
            ("tool role without qualification", ["roles": ["agent"]]),
        ]
        for (name, overrides) in rejected {
            XCTAssertFalse(SettingsResponseValidator.valid(localProvider(overrides), path: "inference/local-provider"), name)
        }

        // Disabled is valid only when nothing is active and no role is bound.
        XCTAssertTrue(SettingsResponseValidator.valid(localProvider(["enabled": false, "active": false, "roles": [String]()]),
                                                      path: "inference/local-provider"))
        XCTAssertFalse(SettingsResponseValidator.valid(localProvider(["enabled": false, "active": true, "roles": [String]()]),
                                                       path: "inference/local-provider"))
        XCTAssertNil(SettingsResponseValidator.localBinding(localProvider(["enabled": false, "active": false, "roles": [String]()])))
    }

    func testSettingsLocalBindingToolRolesNeedMeasuredContext() throws {
        let qualified = localProvider(["roles": ["agent"], "tools_qualified": true,
                                       "qualified_context": 16384, "context_window": 16384])
        XCTAssertTrue(SettingsResponseValidator.valid(qualified, path: "inference/local-provider"))
        let binding = try XCTUnwrap(SettingsResponseValidator.localBinding(qualified))
        XCTAssertEqual(binding.qualifiedContext, 16384)

        let requested = SettingsResponseValidator.LocalBinding(baseURL: "http://127.0.0.1:11434", apiPrefix: "/v1",
                                                               modelID: "example-model", contextWindow: 32768,
                                                               roles: ["agent"])
        // Saved window = min(requested, measured).
        XCTAssertTrue(binding.satisfies(requested))
        var other = requested
        other = .init(baseURL: other.baseURL, apiPrefix: other.apiPrefix, modelID: "another-model",
                      contextWindow: other.contextWindow, roles: other.roles)
        XCTAssertFalse(binding.satisfies(other))

        // A saved window above the measured one is not tool-qualified.
        let overreach = localProvider(["roles": ["agent"], "tools_qualified": true,
                                       "qualified_context": 16384, "context_window": 32768])
        XCTAssertNil(SettingsResponseValidator.toolQualificationContext(overreach))
        XCTAssertFalse(SettingsResponseValidator.valid(overreach, path: "inference/local-provider"))
    }

    func testSettingsLocalSaveRecoveryNeverInventsSuccess() {
        let requested = SettingsResponseValidator.LocalBinding(baseURL: "http://127.0.0.1:11434", apiPrefix: "/v1",
                                                               modelID: "m", contextWindow: 8192, roles: ["reasoning"])
        let saved = requested
        typealias V = SettingsResponseValidator
        XCTAssertEqual(V.localSaveRecovery(priorStateKnown: true, prior: nil, refreshed: saved, requested: requested, httpStatus: nil),
                       .recoveredReply)
        XCTAssertEqual(V.localSaveRecovery(priorStateKnown: true, prior: nil, refreshed: saved, requested: requested, httpStatus: 503),
                       .recoveredReply)
        // Already saved before: a match proves nothing about this attempt.
        XCTAssertEqual(V.localSaveRecovery(priorStateKnown: true, prior: saved, refreshed: saved, requested: requested, httpStatus: nil),
                       .savedMatchUnconfirmed)
        XCTAssertEqual(V.localSaveRecovery(priorStateKnown: false, prior: nil, refreshed: saved, requested: requested, httpStatus: nil),
                       .savedMatchUnconfirmed)
        XCTAssertEqual(V.localSaveRecovery(priorStateKnown: true, prior: nil, refreshed: nil, requested: requested, httpStatus: 400),
                       .currentTestFailed)
        XCTAssertEqual(V.localSaveRecovery(priorStateKnown: true, prior: nil, refreshed: nil, requested: requested, httpStatus: 500),
                       .outcomeUnknown)
        XCTAssertEqual(V.localSaveRecovery(priorStateKnown: true, prior: nil, refreshed: nil, requested: requested, httpStatus: nil),
                       .failed)
    }

    func testSettingsCloudReplyRequiresSafeIdentityWhenEnabled() {
        func cloud(_ overrides: [String: Any] = [:]) -> [String: Any] {
            var object = json("""
            {"enabled": true, "roles": ["reasoning"], "base_url": "https://api.example.com", "api_prefix": "/v1",
             "model_id": "example-model", "context_window": 65536, "provider": "openrouter",
             "provider_label": "Example", "credential_name": "example_key", "super_model_enabled": false,
             "super_model_router": ""}
            """)
            for (key, value) in overrides { object[key] = value }
            return object
        }
        XCTAssertTrue(SettingsResponseValidator.valid(cloud(), path: "inference/cloud"))
        XCTAssertFalse(SettingsResponseValidator.valid(cloud(["base_url": "http://api.example.com"]), path: "inference/cloud"))
        XCTAssertFalse(SettingsResponseValidator.valid(cloud(["provider": "unknown-provider"]), path: "inference/cloud"))
        XCTAssertFalse(SettingsResponseValidator.valid(cloud(["credential_name": "1bad"]), path: "inference/cloud"))
        XCTAssertFalse(SettingsResponseValidator.valid(cloud(["credential_name": ""]), path: "inference/cloud"))
        XCTAssertFalse(SettingsResponseValidator.valid(cloud(["roles": ["everything", "reasoning"]]), path: "inference/cloud"))
        XCTAssertFalse(SettingsResponseValidator.valid(cloud(["context_window": 1_000_000]), path: "inference/cloud"))
        // "Everything" alone may save the cloud model's larger window.
        XCTAssertTrue(SettingsResponseValidator.valid(cloud(["roles": ["everything"], "context_window": 1_000_000]), path: "inference/cloud"))
        // Disabled: identity fields need only be present.
        XCTAssertTrue(SettingsResponseValidator.valid(cloud(["enabled": false, "provider": "", "credential_name": ""]), path: "inference/cloud"))
        // Paths outside the contract are not checked here.
        XCTAssertTrue(SettingsResponseValidator.valid([:], path: "something/else"))
    }
}
