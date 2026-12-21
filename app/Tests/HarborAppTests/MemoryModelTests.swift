import Foundation
import XCTest
@testable import HarborApp

/// The Memory view's wire models, scopes and initial state. No request is made:
/// MemoryModel's network methods are not called here.
final class MemoryModelTests: XCTestCase {
    func testMemoryFactDecodesWithAndWithoutEvidence() throws {
        let full = Data("""
        {"id": 7, "text": "Prefers morning meetings", "category": "preference", "status": "active",
         "origin": "chat", "pinned": 1, "observed_at": 1700000000.5, "explanation": "Said so in chat",
         "evidence": [{"id": 1, "source_type": "chat", "source_id": "s1", "session_id": null, "turn_idx": 3,
                       "quote": "mornings are best", "observed_at": 1700000000, "label": "Chat"}],
         "supersedes": [3], "superseded_by": []}
        """.utf8)
        let fact = try JSONDecoder().decode(MemoryFact.self, from: full)
        XCTAssertEqual(fact.id, 7)
        XCTAssertEqual(fact.pinned, 1)
        XCTAssertEqual(fact.observed_at, 1_700_000_000.5)
        XCTAssertEqual(fact.evidence?.count, 1)
        XCTAssertNil(fact.evidence?.first?.session_id)
        XCTAssertEqual(fact.evidence?.first?.turn_idx, 3)
        XCTAssertEqual(fact.supersedes, [3])
        XCTAssertEqual(fact.superseded_by, [])

        let bare = Data("""
        {"id": 8, "text": "t", "category": "c", "status": "proposed", "origin": "mail", "pinned": 0,
         "observed_at": 1, "explanation": ""}
        """.utf8)
        let minimal = try JSONDecoder().decode(MemoryFact.self, from: bare)
        XCTAssertNil(minimal.evidence)
        XCTAssertNil(minimal.supersedes)
    }

    func testMemoryFactRejectsMissingOrMistypedRequiredFields() {
        let missingPinned = Data(#"{"id": 8, "text": "t", "category": "c", "status": "s", "origin": "o", "observed_at": 1, "explanation": ""}"#.utf8)
        XCTAssertThrowsError(try JSONDecoder().decode(MemoryFact.self, from: missingPinned))
        let stringID = Data(#"{"id": "8", "text": "t", "category": "c", "status": "s", "origin": "o", "pinned": 0, "observed_at": 1, "explanation": ""}"#.utf8)
        XCTAssertThrowsError(try JSONDecoder().decode(MemoryFact.self, from: stringID))
        let badEvidence = Data(#"{"id": 8, "text": "t", "category": "c", "status": "s", "origin": "o", "pinned": 0, "observed_at": 1, "explanation": "", "evidence": [{"id": 1}]}"#.utf8)
        XCTAssertThrowsError(try JSONDecoder().decode(MemoryFact.self, from: badEvidence))
    }

    func testMemoryStatusDecoding() throws {
        let status = try JSONDecoder().decode(MemoryStatus.self, from: Data("""
        {"capture_enabled": true, "jobs": {"pending": 2, "failed": 0}, "worker": "idle",
         "count": 12, "proposals": 3, "unreviewed": 4}
        """.utf8))
        XCTAssertTrue(status.capture_enabled)
        XCTAssertEqual(status.jobs["pending"], 2)
        XCTAssertEqual(status.unreviewed, 4)
        XCTAssertNil(status.retention_policy)

        XCTAssertThrowsError(try JSONDecoder().decode(MemoryStatus.self, from: Data("""
        {"capture_enabled": true, "jobs": {}, "worker": "idle", "count": 12, "proposals": 3}
        """.utf8)), "an older reply without the unreviewed count does not decode")
    }

    func testMemoryScopesAndRoutes() {
        XCTAssertEqual(MemoryScope.facts.filters.map { $0.status }, ["active", "superseded"])
        XCTAssertEqual(MemoryScope.facts.filters.map { $0.title }, ["Saved", "Corrections"])
        XCTAssertEqual(MemoryScope.review.filters.map { $0.status }, ["proposed", "deferred"])
        XCTAssertEqual(MemoryScope.review.filters.map { $0.title }, ["Waiting", "Later"])

        XCTAssertEqual(HarborRoute.MemoryFocus.allCases.map(\.title), ["Facts", "Routines", "About you", "Review"])
        XCTAssertEqual(HarborRoute.TodayFocus.attention.tab, 0)
        XCTAssertEqual(HarborRoute.TodayFocus.plan.tab, 1)
        XCTAssertEqual(HarborRoute.memory(.review), .memory(.review))
        XCTAssertNotEqual(HarborRoute.memory(.review), .memory(.facts))
        XCTAssertNotEqual(HarborRoute.chat(sessionId: nil), .chat(sessionId: ""), "nil (current chat) and empty (new chat) differ")
    }

    @MainActor
    func testMemoryModelStartsEmptyAndIdle() {
        let model = MemoryModel()
        XCTAssertTrue(model.facts.isEmpty)
        XCTAssertTrue(model.activeFacts.isEmpty)
        XCTAssertNil(model.status)
        XCTAssertEqual(model.error, "")
        XCTAssertFalse(model.busy)
        XCTAssertEqual(model.filter, "active")
        XCTAssertEqual(model.query, "")
    }
}
