"""Source contracts for the Harbor window's planner, Memory and Routines views
and the first-run window's status inks.

These read the Swift sources only: no compiler, no app, no service.
"""
from pathlib import Path
import re

APP = Path(__file__).resolve().parents[1] / "app" / "Sources" / "HarborApp"
WINDOW_FILES = ("TodayView.swift", "DailyWorkspaceView.swift", "MemoryView.swift", "LearnedView.swift")
SYSTEM_TEXT_STYLE = re.compile(
    r"\.font\(\.(caption2?|callout|headline|subheadline|footnote|body|title[23]?|largeTitle)\b")


def _swift(name: str) -> str:
    return (APP / name).read_text()


def _between(text: str, start: str, end: str) -> str:
    assert start in text, start
    tail = text[text.index(start):]
    assert end in tail, end
    return tail[:tail.index(end)]


def test_window_views_follow_text_size():
    # Theme.swift: Font.harbor multiplies every font by Text size, in the notch
    # and in the Harbor window.
    for name in WINDOW_FILES:
        source = _swift(name)
        assert not SYSTEM_TEXT_STYLE.search(source), name
        assert ".system(size:" not in source, name
        assert ".font(.harbor(.body, on: .window))" in source, name
    # The Memory review line is drawn on the notch's Ask page: the notch role.
    notice = _between(_swift("MemoryView.swift"), "struct MemoryReviewNotice: View {", "\n}\n")
    assert ".font(.harbor(.caption))" in notice and "on: .window" not in notice


def test_planner_status_text_uses_the_window_inks():
    today = _swift("TodayView.swift")
    ink = _between(today, "enum TodayInk {", "\n}\n")
    assert "HarborInk.danger.light" in ink and "HarborInk.attention.light" in ink
    for name in ("TodayView.swift", "DailyWorkspaceView.swift"):
        source = _swift(name)
        # The planner's standalone checks compile these without the Chat folder.
        assert "ChatTheme." not in source, name
        assert not re.search(r"(Color)?\.(orange|red)\b", source), name
        assert "TodayInk." in source, name


def test_planner_pickers_follow_the_clock_locale():
    today = _swift("TodayView.swift")
    assert 'Locale(identifier: "en_US"))' not in today
    assert today.count(".environment(\\.locale, model.clockLocale)") == 3


def test_planner_without_a_plan_shows_loading_or_the_failure():
    body = _between(_swift("TodayView.swift"), "struct TodayView: View {", "private func refreshForClockChange()")
    assert "Your day is loading" not in body
    assert "ProgressView()" in body and "model.outageNotice" in body
    failed = _between(body, "} else if !model.error.isEmpty {", "} else {")
    assert "ContentUnavailableView" in failed and "Text(model.error)" in failed
    assert 'Button("Refresh") { Task { await model.refresh() } }' in failed
    # The top error line is for a day that has a plan on screen.
    assert "if !model.error.isEmpty, visiblePlan != nil {" in body


def test_working_hours_pickers_keep_the_plans_minutes():
    """The pickers held whole hours, so a plan of 8:30 to 5:30 showed 8:00 to 5:00 and Replan saved
    those. Copying the plan in also counted as the person's change, so a later plan never showed.
    tests/TodayPlanChecks.swift checks TodayHoursDraft itself."""
    today = _swift("TodayView.swift")
    body = _between(today, "struct TodayView: View {", "private func refreshForClockChange()")
    assert "start_minute / 60" not in body and "end_minute / 60" not in body
    assert ".onAppear { syncHours();" in body
    hours = _between(today, "private func workingHours(", "private var taskForm")
    assert "model.replan(start: hours.start, end: hours.end)" in hours and "* 60" not in hours
    # Only the person's own pick marks the hours as changed, never the copy from the plan.
    assert "hours.setStart($0)" in hours and "hours.setEnd($0)" in hours
    assert ".onChange(of:" not in hours


def test_task_checkbox_is_labelled_and_remove_can_be_undone():
    tasks = _between(_swift("TodayView.swift"), "private func taskList(", "private struct TodayTaskEditor")
    assert ".frame(width: 24, height: 24)" in tasks and ".contentShape(Rectangle())" in tasks
    assert ".accessibilityLabel(task.title)" in tasks
    assert '.accessibilityValue(task.status == "done" ? "Done" : "Not done")' in tasks
    # Remove keeps the status the task had; Undo sends it back for the dismissed row.
    assert "removedTasks[task.id] = task.status" in tasks
    assert 'model.edit(task, values: ["status": "dismissed"])' in tasks
    assert 'Button("Undo")' in tasks and 'model.edit(task, values: ["status": before])' in tasks
    assert '$0.status != "dismissed" || removedTasks[$0.id] != nil' in tasks


def test_memory_review_notice_reads_only_the_count_while_ask_is_shown():
    notice = _between(_swift("MemoryView.swift"), "struct MemoryReviewNotice: View {", "\n}\n")
    assert ".notchPageTask {" in notice and ".task {" not in notice
    # The count lives in a shared store so an open draws the last one at once;
    # the notice still only reads the count, never a whole MemoryModel.
    assert "MemoryReviewCount.shared" in notice and "await store.refresh()" in notice
    assert "MemoryModel()" not in notice
    store = _between(_swift("MemoryView.swift"), "final class MemoryReviewCount: ObservableObject {", "\n}\n")
    assert "MemoryModel.unreviewedCount()" in store and "MemoryModel()" not in store


def test_first_run_ok_ink_and_step_bar_fit():
    onboarding = _swift("OnboardingViews.swift")
    assert "static let ok = Color(nsColor: HarborInk.rgb(HarborInk.ok.dark))" in onboarding
    setup = _swift("FirstRunSetupView.swift")
    for name, source in (("OnboardingViews.swift", onboarding), ("FirstRunSetupView.swift", setup)):
        assert "Color.green" not in source, name
    bar = _between(setup, "private var stepBar: some View {", "private var compactProgress")
    # 2026-12-17: the numbers moved to one "Step N of 7" badge; each step keeps its
    # number for VoiceOver.
    # Item 5A: the download is a pill in the corner on every step, step 1 included.
    assert "let progress = compactProgress" in bar and "OnboardingDownloadPill(pill: pill)" in bar
    assert 'Text("Step \\(step.rawValue + 1) of \\(Step.allCases.count)")' in bar
    assert '.accessibilityLabel("Step \\(s.rawValue + 1) of \\(Step.allCases.count), \\(s.title)")' in bar
    assert ("if let progress {" in bar or "if progress != nil {" in bar) and "downloadPill(stalled: progressWatch.stalled(at: tick.date))" in bar
