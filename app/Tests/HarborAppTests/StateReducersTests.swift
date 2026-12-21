import Foundation
import XCTest
@testable import HarborApp

/// State machines and reducers: the chat turn reducer, the prompt queue, Ask's
/// ↑/↓ recall, the notch page deck, and the stale-reminder model's fail-closed
/// Delete (driven through an injected transport, never the network).
final class StateReducersTests: XCTestCase {
    private let t0 = Date(timeIntervalSince1970: 1_000)

    private func apply(_ type: String, _ payload: [String: Any] = [:], to message: inout ChatMessage,
                       at now: Date? = nil) -> ChatTurnReducer.Outcome {
        ChatTurnReducer.apply(ChatEvent(type: type, payload: payload), to: &message, now: now ?? t0)
    }

    // MARK: - ChatTurnReducer

    func testReducerStreamsRoutesAndFinishes() {
        var message = ChatMessage(role: .assistant, phase: .waiting)
        XCTAssertEqual(apply("session", ["id": "sess-1"], to: &message), .session("sess-1"))
        XCTAssertEqual(apply("routed", ["model": "example-model-4bit", "role": "agent", "route": "local",
                                        "needs_tools": true, "masked_entities_count": 2], to: &message), .none)
        XCTAssertEqual(message.phase, .working)
        XCTAssertEqual(message.meta?.shortModel, "example-model")
        XCTAssertEqual(message.meta?.maskedEntitiesCount, 2)

        XCTAssertEqual(apply("delta", ["text": "Hel"], to: &message, at: t0.addingTimeInterval(1)), .none)
        XCTAssertEqual(apply("delta", ["text": "lo"], to: &message, at: t0.addingTimeInterval(2)), .none)
        XCTAssertEqual(message.text, "Hello")
        XCTAssertEqual(message.phase, .streaming)
        XCTAssertEqual(message.meta?.firstTokenAt, t0.addingTimeInterval(1), "first token time is kept, not moved")

        _ = apply("heartbeat", to: &message)
        _ = apply("heartbeat", to: &message)
        XCTAssertEqual(message.meta?.heartbeats, 2)

        // Provenance only overwrites what it actually names.
        _ = apply("provenance", ["route": "cloud", "laya_reason": ""], to: &message)
        XCTAssertEqual(message.meta?.route, "cloud")
        XCTAssertEqual(message.meta?.maskedEntitiesCount, 2)

        XCTAssertEqual(apply("done", to: &message, at: t0.addingTimeInterval(5)), .finished)
        XCTAssertEqual(message.phase, .done)
        XCTAssertEqual(message.meta?.finishedAt, t0.addingTimeInterval(5))
        XCTAssertEqual(apply("unknown_future_event", to: &message), .none)
    }

    func testReducerClearAnswerDropsPreambleBeforeTools() {
        var message = ChatMessage(role: .assistant, phase: .waiting)
        _ = apply("delta", ["text": "Let me check"], to: &message)
        _ = apply("clear_answer", to: &message)
        XCTAssertEqual(message.text, "")
        XCTAssertNil(message.meta?.firstTokenAt)
    }

    func testReducerToolRowsFinishAndInterruptOnError() {
        var message = ChatMessage(role: .assistant, phase: .waiting)
        _ = apply("tool_call", ["id": "c1", "name": "search_email", "decision": "allow"], to: &message)
        _ = apply("tool_call", ["id": "c2", "name": "read_calendar", "decision": "allow"], to: &message)
        _ = apply("tool_call", ["id": "c3", "name": "run_shell", "decision": "deny"], to: &message)
        XCTAssertEqual(message.phase, .working)
        XCTAssertEqual(message.traceTitle, "Working with 3 tools…")

        _ = apply("tool_result", ["id": "c1", "result": "\n\nFirst line\nsecond line"], to: &message)
        _ = apply("tool_result", ["id": "nope", "result": "ignored"], to: &message)
        XCTAssertTrue(message.tools[0].finished)
        XCTAssertEqual(message.tools[0].result, "First line")
        XCTAssertEqual(message.tools[0].detail, "First line")
        XCTAssertEqual(message.tools[0].title, "Mail · search email")
        XCTAssertEqual(message.tools[1].detail, "running")
        XCTAssertEqual(message.tools[2].detail, "blocked")

        XCTAssertEqual(apply("error", ["message": "Model crashed", "detail": "trace"], to: &message), .failed)
        XCTAssertTrue(message.isError)
        XCTAssertEqual(message.text, "Model crashed")
        XCTAssertEqual(message.errorDetail, "trace")
        XCTAssertEqual(message.phase, .failed)
        XCTAssertEqual(message.tools[1].detail, "stopped", "an open call stops saying running")
        XCTAssertEqual(message.tools[2].detail, "blocked", "a blocked call keeps saying so")
        XCTAssertEqual(message.traceTitle, "Used 3 tools")
    }

    func testReducerDroppedRequestBeforeAnythingIsOfferedAgain() {
        var empty = ChatMessage(role: .assistant, phase: .waiting)
        XCTAssertEqual(apply("error", ["dropped": true, "message": "Connection lost"], to: &empty), .droppedEmpty)
        XCTAssertFalse(empty.isError)
        XCTAssertEqual(empty.text, "")

        // Once anything arrived, a drop is a real failure.
        var started = ChatMessage(role: .assistant, phase: .waiting)
        _ = apply("delta", ["text": "Partial"], to: &started)
        XCTAssertEqual(apply("error", ["dropped": true], to: &started), .failed)
        XCTAssertEqual(started.text, "Something went wrong.")
    }

    func testToolKindsRowsAndSpeedEstimate() {
        let kinds: [(String, ChatToolKind)] = [
            ("search_email", .mail), ("send_imessage", .messages), ("create_reminder", .reminders),
            ("read_calendar", .calendar), ("list_notes", .notes), ("remember_fact", .memory),
            ("browse_page", .web), ("find_files", .files), ("calculate", .other),
        ]
        for (name, kind) in kinds { XCTAssertEqual(ChatToolKind.from(toolName: name), kind, name) }
        XCTAssertEqual(ChatToolRow(id: "x", name: "calculate", decision: "allow").title, "Calculate")

        var failed = ChatToolRow(id: "x", name: "t", decision: "allow", result: "  (error) boom", finished: true)
        XCTAssertTrue(failed.looksFailed)
        failed.result = "BLOCKED by policy"
        XCTAssertTrue(failed.looksFailed)
        failed.result = "ok"
        XCTAssertFalse(failed.looksFailed)
        let long = ChatToolRow(id: "x", name: "t", decision: "allow", result: String(repeating: "z", count: 200), finished: true)
        XCTAssertEqual(long.detail, String(repeating: "z", count: 60) + "…")
        XCTAssertEqual(ChatToolRow(id: "x", name: "t", decision: "confirm").detail, "waiting for you")
        XCTAssertEqual(ChatToolRow(id: "x", name: "t", decision: "allow", isTestPlan: true).detail, "dry run · not executed")

        XCTAssertEqual(ChatTurnReducer.tokensPerSecond(chars: 400, since: t0, now: t0.addingTimeInterval(0.2)), 0)
        XCTAssertEqual(ChatTurnReducer.tokensPerSecond(chars: 400, since: t0, now: t0.addingTimeInterval(2)), 50)
        XCTAssertEqual(ChatTurnReducer.tokensPerSecond(chars: 400, since: t0, now: t0.addingTimeInterval(-5)), 0)
    }

    func testCorpusSourceEvidenceNeverSplitsAScalar() {
        let evidence = ChatCorpusSourceEvidence("ab😀", byteLimit: 4)
        XCTAssertEqual(evidence.text, "ab", "a cut inside the emoji drops the partial scalar")
        XCTAssertTrue(evidence.isTruncated)
        XCTAssertEqual(evidence.sourceByteCount, 6)
        XCTAssertEqual(ChatCorpusSourceEvidence("abc", byteLimit: -1).text, "")
        XCTAssertFalse(ChatCorpusSourceEvidence("abc", byteLimit: 10).isTruncated)
    }

    // MARK: - Prompt queue

    private func prompt(_ text: String, research: Bool = false) -> QueuedPrompt {
        QueuedPrompt(text: text, image: nil, imageName: nil, researchMode: research)
    }

    func testPromptQueueRunsOneAtATimeInOrder() throws {
        var state = PromptSubmissionState()
        XCTAssertNil(state.waiting)
        let first = try XCTUnwrap(state.submit(prompt("one")))
        XCTAssertEqual(first.id, 1)
        XCTAssertTrue(state.isCurrent(first.id))
        XCTAssertNil(state.submit(prompt("two")))
        XCTAssertNil(state.submit(prompt("three")))
        XCTAssertEqual(state.queuedCount, 2)
        XCTAssertEqual(state.waiting, .reply)
        XCTAssertNil(state.beginDailySummary(), "no summary while a prompt runs")

        XCTAssertNil(state.complete(999), "a stale id completes nothing")
        let second = try XCTUnwrap(state.complete(first.id))
        XCTAssertEqual(second.work, .prompt(prompt("two")))
        XCTAssertGreaterThan(second.id, first.id)
        XCTAssertFalse(state.isCurrent(first.id))
        let third = try XCTUnwrap(state.complete(second.id))
        XCTAssertNil(state.complete(third.id))
        XCTAssertFalse(state.isActive)
    }

    func testPromptQueueHoldsAfterADropUntilResumed() throws {
        var state = PromptSubmissionState()
        let first = try XCTUnwrap(state.submit(prompt("one", research: true)))
        _ = state.submit(prompt("two"))
        XCTAssertEqual(state.waiting, .research)

        XCTAssertEqual(state.dropForRetry(first.id), prompt("one", research: true))
        XCTAssertTrue(state.held)
        XCTAssertEqual(state.waiting, .resend)
        XCTAssertNil(state.dropForRetry(first.id), "only the running prompt can be dropped")

        // A summary meanwhile doesn't release the held queue.
        let summary = try XCTUnwrap(state.beginDailySummary())
        XCTAssertEqual(state.waiting, .summary)
        XCTAssertNil(state.complete(summary.id))
        XCTAssertEqual(state.queuedCount, 1)

        let resumed = try XCTUnwrap(state.resume())
        XCTAssertEqual(resumed.work, .prompt(prompt("two")))
        XCTAssertFalse(state.held)
        XCTAssertNil(state.resume(), "nothing to resume while one runs")
    }

    func testPromptQueueDropToQueueAndResets() throws {
        var state = PromptSubmissionState()
        let first = try XCTUnwrap(state.submit(prompt("one")))
        XCTAssertFalse(state.dropToQueue(first.id + 1))
        XCTAssertTrue(state.dropToQueue(first.id))
        XCTAssertTrue(state.held)
        XCTAssertEqual(state.queuedCount, 1)
        XCTAssertEqual(try XCTUnwrap(state.resume()).work, .prompt(prompt("one")))

        // New chat keeps a running summary, drops the chat's prompts.
        var withSummary = PromptSubmissionState()
        let summary = try XCTUnwrap(withSummary.beginDailySummary())
        _ = withSummary.submit(prompt("queued"))
        withSummary.resetPrompts()
        XCTAssertTrue(withSummary.isCurrent(summary.id))
        XCTAssertEqual(withSummary.queuedCount, 0)
        withSummary.reset()
        XCTAssertFalse(withSummary.isActive)

        var aside = SetAsidePrompts()
        aside.push(prompt("a"))
        aside.push(nil)
        aside.push(prompt("b"))
        XCTAssertEqual(aside.count, 2)
        XCTAssertEqual(aside.restore(), prompt("b"))
        XCTAssertEqual(aside.restore(), prompt("a"))
        XCTAssertNil(aside.restore())
    }

    func testQueuedPromptHistoryMarkers() {
        var p = prompt("What's this?")
        XCTAssertNil(p.historyMarker)
        p = QueuedPrompt(text: "x", image: "data:image/png;base64,AAAA", imageName: nil, researchMode: false)
        XCTAssertEqual(p.historyMarker, "[image]")
        p.imageSource = "screen"
        XCTAssertEqual(p.historyMarker, "[screen]")
        p.document = QueuedDocument(name: "notes.pdf", data: nil, pages: [])
        XCTAssertEqual(p.historyMarker, "[document]")

        XCTAssertEqual(QueuedPrompt.withoutHistoryMarker("What's this? [screen]"), "What's this?")
        XCTAssertEqual(QueuedPrompt.withoutHistoryMarker("[screen]"), "[screen]", "a marker needs its leading space")
        XCTAssertEqual(QueuedPrompt.withoutHistoryMarker("Is [image] here"), "Is [image] here")
        XCTAssertTrue(QueuedPrompt.endsWithHistoryMarker("Look [clip]"))
        XCTAssertFalse(QueuedPrompt.endsWithHistoryMarker("Look [video]"))

        XCTAssertEqual(QueuedDocument(name: "a.pdf", data: nil, pages: []).wire["data"] as? String, "")
        XCTAssertNil(QueuedDocument(name: "a.pdf", data: "x", pages: ["p1"]).wire["data"])
    }

    // MARK: - Ask recall

    func testAskRecallHistoryCleansTurns() {
        let history = AskRecall.history(userTurns: [
            "Daily summary",
            "  first  ",
            "first",
            "",
            "[image attached]",
            "Describe this\n[screen capture attached]",
            "What's this? [screen]",
            "Daily summary",
        ])
        XCTAssertEqual(history, ["Daily summary", "What's this?", "Describe this", "first"])
        XCTAssertEqual(AskRecall.history(userTurns: (1...80).map { "q\($0)" }).count, AskRecall.limit)
        XCTAssertEqual(AskRecall.history(userTurns: (1...80).map { "q\($0)" }).first, "q80")
    }

    func testAskRecallStepsLikeAShell() {
        var recall = AskRecall()
        let history = ["newest", "middle", "oldest"]
        XCTAssertEqual(recall.step(.down, field: "", history: history), .pass)
        XCTAssertEqual(recall.step(.up, field: "typed", history: history), .pass)
        XCTAssertFalse(recall.isRecalling)

        XCTAssertEqual(recall.step(.up, field: "", history: history), .set("newest"))
        XCTAssertEqual(recall.step(.up, field: "newest", history: history), .set("middle"))
        XCTAssertEqual(recall.step(.up, field: "middle", history: history), .set("oldest"))
        XCTAssertEqual(recall.step(.up, field: "oldest", history: history), .stay)
        XCTAssertEqual(recall.step(.down, field: "oldest", history: history), .set("middle"))
        XCTAssertEqual(recall.step(.down, field: "middle", history: history), .set("newest"))
        XCTAssertEqual(recall.step(.down, field: "newest", history: history), .set(""))
        XCTAssertFalse(recall.isRecalling)

        // Editing a recalled question hands the arrows back to the field.
        _ = recall.step(.up, field: "", history: history)
        XCTAssertEqual(recall.step(.up, field: "newest edited", history: history), .pass)
        XCTAssertFalse(recall.isRecalling)

        // An empty history never starts a recall, and isn't read unless one starts.
        var reads = 0
        func counted() -> [String] { reads += 1; return [] }
        XCTAssertEqual(recall.step(.up, field: "", history: counted()), .pass)
        XCTAssertEqual(recall.step(.up, field: "text", history: counted()), .pass)
        XCTAssertEqual(reads, 1)
    }

    // MARK: - Notch page deck

    @MainActor
    func testNotchDeckKeepsBuiltPagesAndFadesTheLeavingOne() {
        let deck = NotchDeckState()
        let layout = NotchDeckLayout(width: 400, wide: false)
        let strip: [NotchTab] = [.ask, .brief, .day, .study]

        XCTAssertTrue(deck.show(.tab(.ask), layout: layout, strip: strip, animated: true))
        XCTAssertFalse(deck.show(.tab(.ask), layout: layout, strip: strip, animated: true), "same page is not a change")
        XCTAssertTrue(deck.show(.tab(.brief), layout: NotchDeckLayout(width: 600, wide: true), strip: strip, animated: true))
        XCTAssertEqual(deck.mounted, [.ask, .brief])
        XCTAssertEqual(deck.role(.brief), .front)
        XCTAssertEqual(deck.role(.ask), .leaving)
        XCTAssertEqual(deck.role(.day), .hidden)
        XCTAssertEqual(deck.layouts[.ask], layout, "a page out of front keeps its own layout")

        // Reduce Motion: the old page goes at once.
        deck.show(.tab(.day), layout: layout, strip: strip, animated: false)
        XCTAssertNil(deck.leaving)

        // Research is never kept; settings is not a tab.
        deck.show(.tab(.research), layout: layout, strip: strip, animated: false)
        XCTAssertNil(deck.front)
        XCTAssertFalse(deck.mounted.contains(.research))
        deck.show(.settings, layout: layout, strip: strip, animated: false)
        XCTAssertNil(deck.front)

        XCTAssertTrue(deck.releaseHidden())
        XCTAssertEqual(deck.mounted, [])
        XCTAssertFalse(deck.releaseHidden())
    }

    @MainActor
    func testNotchDeckDropsTabsLeftOutOfTheStripAndForgetsOnRebuild() {
        let deck = NotchDeckState()
        let layout = NotchDeckLayout(width: 400, wide: false)
        deck.show(.tab(.study), layout: layout, strip: [.ask, .study], animated: false)
        deck.show(.tab(.ask), layout: layout, strip: [.ask, .study], animated: false)
        XCTAssertEqual(deck.mounted, [.study, .ask])
        // Study turned off while hidden: it goes.
        deck.show(.tab(.ask), layout: layout, strip: [.ask], animated: false)
        XCTAssertEqual(deck.mounted, [.ask])
        XCTAssertNil(deck.layouts[.study])

        // A new generation (text size, contrast) rebuilds everything.
        deck.show(.tab(.brief), layout: layout, strip: [.ask, .brief], animated: true, generation: "large-text")
        XCTAssertEqual(deck.mounted, [.brief])
        XCTAssertNil(deck.leaving)

        XCTAssertEqual(NotchPageLifecycle.appeared(pageShown: false), nil)
        XCTAssertEqual(NotchPageLifecycle.appeared(pageShown: true), .shown)
        XCTAssertEqual(NotchPageLifecycle.disappeared(pageShown: true), .hidden)
        XCTAssertEqual(NotchPageLifecycle.pageChanged(to: false), .hidden)
    }

    func testPanelKeyPolicy() {
        XCTAssertEqual(PanelKeyPolicy.opening(revealsWithoutKey: true), .showOnly)
        XCTAssertEqual(PanelKeyPolicy.opening(revealsWithoutKey: false), .takeKeyboard)
        XCTAssertFalse(PanelKeyPolicy.flagAfterReveal(true), "the quiet open lasts exactly one open")
        XCTAssertTrue(PanelKeyPolicy.pressTakesKeyboard(isPress: true, isKey: true, harborFrontmost: false))
        XCTAssertTrue(PanelKeyPolicy.pressTakesKeyboard(isPress: true, isKey: false, harborFrontmost: true))
        XCTAssertFalse(PanelKeyPolicy.pressTakesKeyboard(isPress: true, isKey: true, harborFrontmost: true))
        XCTAssertFalse(PanelKeyPolicy.pressTakesKeyboard(isPress: false, isKey: false, harborFrontmost: false))
        XCTAssertFalse(PanelKeyPolicy.returnsKeyboard(otherHarborWindowKey: true))
        XCTAssertTrue(PanelKeyPolicy.activates(harborFrontmost: false))
    }

    // MARK: - Stale reminders model (injected transport)

    @MainActor
    func testStaleReminderDeleteThatEndsUnknownIsNeverSentTwice() async {
        final class Log { var paths: [String] = [] }
        let log = Log()
        let base = URL(string: "http://127.0.0.1:9")!
        let model = StaleRemindersModel(baseURL: base) { request in
            log.paths.append(request.url?.path ?? "")
            let response = HTTPURLResponse(url: request.url!, statusCode: 500, httpVersion: nil, headerFields: nil)!
            return (Data(#"{"detail": "Nothing was changed"}"#.utf8), response)
        }
        let ask = StaleReminderAsk(sourceID: "r1", title: "Old reminder", context: "", ageDays: 9)
        await model.delete(ask)
        XCTAssertEqual(log.paths, ["/assistant/stale_reminders/delete"])
        XCTAssertTrue(model.deleteBlocked.contains("r1"))
        XCTAssertTrue(model.failures["r1"]?.contains("couldn't confirm") ?? false)
        XCTAssertNil(model.answering)

        await model.delete(ask)
        XCTAssertEqual(log.paths.count, 1, "a second Delete never reaches the service")
    }

    @MainActor
    func testStaleReminderKeepSuccessRefreshesAndThrownDeleteIsUnknown() async {
        final class Log { var requests: [(String, String)] = [] }
        let log = Log()
        let base = URL(string: "http://127.0.0.1:9")!
        let model = StaleRemindersModel(baseURL: base) { request in
            let path = request.url?.path ?? ""
            log.requests.append((request.httpMethod ?? "GET", path))
            if path.hasSuffix("/delete") { throw URLError(.timedOut) }
            let response = HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil, headerFields: nil)!
            let body = path.hasSuffix("/keep") ? "{}" : #"{"asks": [{"source_id": "r2", "title": "Another"}]}"#
            return (Data(body.utf8), response)
        }
        await model.keep(StaleReminderAsk(sourceID: "r1", title: "Old", context: "", ageDays: 8))
        XCTAssertEqual(log.requests.map { $0.0 }, ["POST", "GET"])
        XCTAssertEqual(model.asks.map(\.sourceID), ["r2"])
        XCTAssertTrue(model.failures.isEmpty)

        await model.delete(model.asks[0])
        XCTAssertTrue(model.failures["r2"]?.contains("may or may not be deleted") ?? false)
        XCTAssertTrue(model.deleteBlocked.contains("r2"))
    }
}
