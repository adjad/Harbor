"""DayCards.refresh (NotchDayView.swift) never drops a forced refresh.

The real `DayCards` enum is compiled with stub models (no network, no app):
a forced refresh that arrives while a read is in flight gets exactly one more
read, including one that arrives after the read's last check but before its
caller has resumed (the gap that used to leave Day's rows stale for a minute).
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

# The compiler these checks run, and the one they skip without: the same path.
SWIFTC = "/usr/bin/swiftc"

ROOT = Path(__file__).resolve().parents[1]

HARNESS = r'''
import Foundation

@MainActor final class Probe {
    static var reads = 0
    static var onFirstRead: (() -> Void)?
    static var onLastStep: (() -> Void)?
    static var spawned: [Task<Void, Never>] = []
}
@MainActor final class AttentionModel {
    func refresh() async {
        Probe.reads += 1
        if let hook = Probe.onFirstRead { Probe.onFirstRead = nil; hook() }
        await Task.yield()
    }
}
@MainActor final class StaleRemindersModel {
    init<T>(baseURL: T) {}
    func refresh() async { await Task.yield() }
}
@MainActor final class HoursOfferModel {
    // Returns without suspending, so the read's last check follows at once.
    func refresh() async { if let hook = Probe.onLastStep { Probe.onLastStep = nil; hook() } }
}
enum HarborClient { static let baseURL = URL(string: "http://127.0.0.1:9")! }

@MainActor func forcedLater(_ now: Date) {
    Probe.spawned.append(Task { @MainActor in await DayCards.refresh(force: true, now: now) })
}

@MainActor func settle() async {
    while !Probe.spawned.isEmpty {
        let pending = Probe.spawned
        Probe.spawned = []
        for task in pending { await task.value }
    }
}

@MainActor func check(_ ok: Bool, _ what: String) {
    if !ok { print("FAIL: \(what) (reads \(Probe.reads))"); exit(1) }
}

@main struct Main {
    @MainActor static func main() async {
        var clock = Date(timeIntervalSince1970: 1_793_000_000)
        func next() -> Date { clock = clock.addingTimeInterval(120); return clock }

        // A forced refresh after the read's last check, before its caller resumes.
        Probe.reads = 0
        let gap = next()
        Probe.onLastStep = { forcedLater(gap) }
        await DayCards.refresh(force: true, now: gap)
        await settle()
        check(Probe.reads == 2, "a forced refresh in the gap still gets its read")

        // A forced refresh mid-read: one more read follows.
        Probe.reads = 0
        let mid = next()
        Probe.onFirstRead = { forcedLater(mid) }
        await DayCards.refresh(force: true, now: mid)
        await settle()
        check(Probe.reads == 2, "a forced refresh mid-read gets one more read")

        // A burst of forced refreshes mid-read: still one more read, not one each.
        Probe.reads = 0
        let burst = next()
        Probe.onFirstRead = { forcedLater(burst); forcedLater(burst); forcedLater(burst) }
        await DayCards.refresh(force: true, now: burst)
        await settle()
        check(Probe.reads == 2, "a burst mid-read is one more read")

        // Unforced within a minute of the last read: no read.
        Probe.reads = 0
        await DayCards.refresh(now: burst.addingTimeInterval(30))
        check(Probe.reads == 0, "an unforced refresh within a minute reads nothing")

        print("day cards refresh checks passed")
    }
}
'''


HOURS_HARNESS = r'''
import Foundation

struct HoursMoveOffer: Equatable, Identifiable { let id: String }

@MainActor final class Probe {
    static var reply: HoursMoveOffer?
    static var hold = false
    static var gate: CheckedContinuation<Void, Never>?
    static var posted: [String] = []
    static func read() async -> (offer: HoursMoveOffer?, answered: Bool) {
        if hold { await withCheckedContinuation { gate = $0 } }
        return (reply, true)
    }
    static func record(_ line: String) { posted.append(line) }
}
struct HarborClient {
    func hoursOffer() async -> (offer: HoursMoveOffer?, answered: Bool) { await Probe.read() }
    func finishHoursOffer(_ id: String, accepted: Bool) async { await Probe.record("\(id):\(accepted)") }
}

@MainActor func check(_ ok: Bool, _ what: String) {
    if !ok { print("FAIL: \(what)"); exit(1) }
}

@MainActor func slowRead(_ model: HoursOfferModel, at now: Date, during tap: () async -> Void) async {
    Probe.hold = true
    Probe.gate = nil
    let read = Task { @MainActor in await model.refresh(now: now) }
    while Probe.gate == nil { await Task.yield() }
    await tap()
    Probe.hold = false
    Probe.gate?.resume()
    Probe.gate = nil
    await read.value
}

@main struct Main {
    @MainActor static func main() async {
        let start = Date(timeIntervalSince1970: 1_793_000_000)

        // Move it while a read that began earlier is still in flight.
        var model = HoursOfferModel()
        Probe.reply = HoursMoveOffer(id: "offer-a")
        await model.refresh(now: start)
        check(model.offer?.id == "offer-a", "the offer is read")
        await slowRead(model, at: start.addingTimeInterval(16 * 60)) { await model.taken() }
        check(model.offer == nil, "a read in flight does not bring a taken offer back")
        check(Probe.posted == ["offer-a:true"], "accept is posted once: \(Probe.posted)")

        // Keep it likewise.
        Probe.posted = []
        model = HoursOfferModel()
        await model.refresh(now: start)
        await slowRead(model, at: start.addingTimeInterval(16 * 60)) { await model.keep() }
        check(model.offer == nil && Probe.posted == ["offer-a:false"], "a kept offer stays gone: \(Probe.posted)")

        // A different offer in that read still shows.
        model = HoursOfferModel()
        Probe.reply = HoursMoveOffer(id: "offer-a")
        await model.refresh(now: start)
        Probe.reply = HoursMoveOffer(id: "offer-b")
        await slowRead(model, at: start.addingTimeInterval(16 * 60)) { await model.taken() }
        check(model.offer?.id == "offer-b", "a new offer is shown")

        print("hours offer checks passed")
    }
}
'''


def _hours_offer_source() -> str:
    source = (ROOT / "app/Sources/HarborApp/UserHoursView.swift").read_text()
    start = source.index("@MainActor\nfinal class HoursOfferModel")
    end = source.index("struct HoursOfferRow", start)
    return source[start:end]


def _day_cards_source() -> str:
    source = (ROOT / "app/Sources/HarborApp/NotchDayView.swift").read_text()
    start = source.index("@MainActor\nenum DayCards {")
    end = source.index("    #if HARBOR_NOTCH_QA", start)
    return source[start:end] + "}\n"


def test_day_cards_region_is_only_the_coalescing_logic():
    region = _day_cards_source()
    assert "static func refresh(force: Bool = false" in region
    assert "View" not in region.replace("NotchDayView", "")


@pytest.mark.skipif(sys.platform != "darwin" or not os.access(SWIFTC, os.X_OK), reason="macOS compiler required")
def test_forced_day_refresh_is_never_dropped(tmp_path):
    (tmp_path / "DayCards.swift").write_text("import Foundation\n" + _day_cards_source())
    (tmp_path / "Harness.swift").write_text(HARNESS)
    env = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin"}
    for key, leaf in [("HOME", "home"), ("HARBOR_HOME", "state"), ("TMPDIR", "tmp")]:
        (tmp_path / leaf).mkdir()
        env[key] = str(tmp_path / leaf)
    executable = tmp_path / "day-cards-checks"
    compiled = subprocess.run(
        [SWIFTC, "-parse-as-library", "-swift-version", "5",
         "-module-cache-path", str(tmp_path / "modules"),
         str(tmp_path / "DayCards.swift"), str(tmp_path / "Harness.swift"), "-o", str(executable)],
        env=env, cwd=tmp_path, capture_output=True, text=True, timeout=180,
    )
    assert compiled.returncode == 0, compiled.stderr
    checked = subprocess.run([str(executable)], env=env, cwd=tmp_path, capture_output=True, text=True, timeout=15)
    assert checked.returncode == 0, checked.stdout + checked.stderr
    assert "day cards refresh checks passed" in checked.stdout


@pytest.mark.skipif(sys.platform != "darwin" or not os.access(SWIFTC, os.X_OK), reason="macOS compiler required")
def test_hours_offer_read_in_flight_never_brings_back_an_answered_offer(tmp_path):
    (tmp_path / "HoursOffer.swift").write_text("import Foundation\n" + _hours_offer_source())
    (tmp_path / "Harness.swift").write_text(HOURS_HARNESS)
    env = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin"}
    for key, leaf in [("HOME", "home"), ("HARBOR_HOME", "state"), ("TMPDIR", "tmp")]:
        (tmp_path / leaf).mkdir()
        env[key] = str(tmp_path / leaf)
    executable = tmp_path / "hours-offer-checks"
    compiled = subprocess.run(
        [SWIFTC, "-parse-as-library", "-swift-version", "5",
         "-module-cache-path", str(tmp_path / "modules"),
         str(tmp_path / "HoursOffer.swift"), str(tmp_path / "Harness.swift"), "-o", str(executable)],
        env=env, cwd=tmp_path, capture_output=True, text=True, timeout=180,
    )
    assert compiled.returncode == 0, compiled.stderr
    checked = subprocess.run([str(executable)], env=env, cwd=tmp_path, capture_output=True, text=True, timeout=15)
    assert checked.returncode == 0, checked.stdout + checked.stderr
    assert "hours offer checks passed" in checked.stdout
