"""Source contracts for the notch UI audit fixes (the Swift views can't run here).

Ideate's starters wrap instead of truncating and say themselves on hover; one earlier
step is singular; a made file's name survives truncation; "Check again" shows it is
checking. The small capsule buttons, the round icon buttons and the row menus take a
24 pt hit area without growing their capsule or circle. The Move panel tells a failed
lookup from "nothing fits" and offers a retry. Study's hover-only delete is never an
invisible focus stop, and is reachable as an accessibility action. Theme keeps Text
size and Increase Contrast instead of reading them on every font and colour.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app" / "Sources" / "HarborApp"


def _swift(name: str) -> str:
    return (APP / name).read_text()


def _between(text: str, start: str, end: str) -> str:
    a = text.index(start)
    return text[a:text.index(end, a + len(start))]


def test_ideate_starters_wrap_and_have_tooltips():
    view = _swift("NotchIdeateView.swift")
    home = _between(view, "private var home: some View", "if !ideate.ideas.isEmpty")
    assert "ViewThatFits(in: .horizontal)" in home
    assert home.index("HStack(spacing: 8)") < home.index("VStack(alignment: .leading, spacing: 6)")
    chip = _between(view, "private func starterChip", "\n    }\n")
    assert ".help(starter)" in chip and '.accessibilityLabel("Use the idea: \\(starter)")' in chip


def test_ideate_small_states():
    view = _swift("NotchIdeateView.swift")
    assert '"1 earlier message"' in view
    steps = _between(view, "private func nextStepChips", "private var followUpField")
    assert ".help(option.followUp)" in steps and '.help("Copy the last reply as Markdown")' in steps
    unavailable = _between(view, "private var unavailable: some View", "// MARK: Pieces")
    assert 'checking ? "Checking…" : "Check again"' in unavailable
    assert ".disabled(checking)" in unavailable
    # Cleared only once the refresh has answered.
    assert unavailable.index("await ideate.refresh()") < unavailable.index("checking = false")


def test_notch_chrome_hit_targets():
    day = _swift("NotchDayView.swift")
    small = _between(day, "static func small(", "static func chip(")
    assert ".frame(minHeight: 24)" in small and ".contentShape(Rectangle())" in small
    # The capsule is drawn inside the hit area, at its old size.
    assert small.index(".background(Capsule()") < small.index(".frame(minHeight: 24)")
    assert ".padding(.horizontal, 7).padding(.vertical, 2)" in small
    icon = _between(day, "static func iconButton(", "static func nextFiveMinutes")
    assert ".frame(width: 19, height: 19)" in icon
    assert ".frame(width: Theme.iconButtonSize, height: Theme.iconButtonSize)" in icon
    assert ".padding(-2.5)" in icon
    more = _between(day, 'Image(systemName: "ellipsis").font(.harbor(size: 10, weight: .bold))', '.help("More")')
    assert "Theme.iconButtonSize" in more and ".padding(.horizontal, -2).padding(.vertical, -4)" in more

    know = _between(_swift("KnowYouView.swift"), "private func listRow", "private func primaryButton")
    assert "Theme.iconButtonSize" in know and ".contentShape(Rectangle())" in know and ".padding(-3)" in know
    search = _between(_swift("SearchPanel.swift"), "Button { model.copyAnswer() } label: {",
                      "if let n = model.expandedCitation")
    assert "Theme.iconButtonSize" in search and ".contentShape(Rectangle())" in search
    back = _between(_swift("CheckInView.swift"), 'Label("Back", systemImage: "chevron.left")', "Move “")
    assert ".frame(height: Theme.iconButtonSize)" in back and ".contentShape(Rectangle())" in back


def test_search_rows_take_the_click_everywhere():
    panel = _swift("SearchPanel.swift")
    row = _between(panel, "private func row(_ r: SearchModel.Result", "private func icon(for kind")
    assert ".contentShape(RoundedRectangle(cornerRadius: 8))" in row
    assert ".font(.harbor(.footnote))" in row and ".font(.harbor(.caption, design: .monospaced))" in row


def test_move_panel_tells_failure_from_nothing_fits():
    src = _swift("CheckInView.swift")
    fetch = _between(src, "func moveSuggestions(", "func answerGoal")
    assert "async -> [MoveSlot]? {" in fetch
    assert "else { return nil }" in fetch and "return []" not in fetch
    panel = _between(src, "struct CheckInMovePanel: View", "private func describe()")
    assert panel.index("} else if slotsFailed {") < panel.index("} else if slots.isEmpty {")
    assert 'chip("Try again") { lookups += 1 }' in panel
    assert '.task(id: "\\(event.id)|\\(lookups)")' in panel
    assert "slotsFailed = found == nil" in panel


def test_study_delete_is_never_an_invisible_focus_stop():
    src = _swift("NotchStudyView.swift")
    assert ".opacity(hovering ? 1 : 0)" not in src
    trailing = _between(src, "@ViewBuilder private var trailing: some View", "private var meta: String")
    assert "} else if hovering {" in trailing
    assert "Color.clear.frame(width: 24, height: 24).accessibilityHidden(true)" in trailing
    assert '.accessibilityAction(named: Text("Delete")) { if !disabled && !confirming { onAskDelete() } }' in src


def test_school_rows_show_the_whole_title_on_hover():
    help_line = '.help([assignment.title, item.course].filter { !$0.isEmpty }.joined(separator: " · "))'
    assert help_line in _between(_swift("NotchBriefView.swift"), "private func schoolGlance", ".accessibilityHint")
    assert help_line in _between(_swift("NotchDayView.swift"), "private func schoolRow", "private func fitRow")


def test_day_clock_formatters_are_kept():
    day = _swift("NotchDayView.swift")
    clock = _between(day, "static func dayClock(", "static func appName(")
    assert "DateFormatter()" in clock and "dayClockCache.formatters[key] = f" in clock
    assert 'let key = (h24 ? "24|" : "12|") + zone.identifier' in clock
    assert clock.index("dayClockCache.formatters[key] ??") < clock.index("DateFormatter()")


def test_theme_keeps_text_size_and_contrast():
    theme = _swift("Theme.swift")
    assert "static var textScale: CGFloat { ThemeSettingsCache.shared.textScale }" in theme
    assert "static var increaseContrast: Bool { ThemeSettingsCache.shared.increaseContrast }" in theme
    cache = _between(theme, "private final class ThemeSettingsCache", "/// The colours of a view")
    # A write in this process clears it synchronously (KVO), so a test that sets the
    # default reads the new scale at once.
    assert "UserDefaults.standard.addObserver(self, forKeyPath: Theme.textSizeKey" in cache
    assert "NSWorkspace.accessibilityDisplayOptionsDidChangeNotification" in cache
    assert "NSWorkspace.shared.notificationCenter.addObserver(" in cache
    # Same clamp as before.
    assert "return CGFloat(min(max(raw, 1.0), 1.3))" in theme


def test_study_hints_name_the_shortcut_study_has():
    """The digit is the tab's place in the strip (Ask, Brief, Day, then the
    chosen wildcards), so Study is ⌘4 for a student who picked only Study and
    ⌘5 opens Meet when Study comes first. The hints once said ⌘5 regardless."""
    tab = _swift("NotchTab.swift")
    hint = _between(tab, "func shortcutHint(in strip: [NotchTab] = NotchTab.strip) -> String {", "\n    }")
    assert 'strip.firstIndex(of: self).map { " (⌘\\($0 + 1))" } ?? ""' in hint
    sites = {
        "NotchBriefView.swift": 1,
        "NotchDayView.swift": 1,
        "ProactiveCards.swift": 5,
    }
    for name, count in sites.items():
        src = _swift(name)
        assert "(⌘5)" not in src, name
        assert src.count("NotchTab.study.shortcutHint()") == count, name
    assert '.help("Your school work" + NotchTab.study.shortcutHint())' in _swift("NotchBriefView.swift")
    assert '.help("Your school work" + NotchTab.study.shortcutHint())' in _swift("NotchDayView.swift")
    readme = (ROOT / "README.md").read_text()
    assert "Command-5 opens Study" not in readme
    assert "in the order they sit" in readme


def _calls(text: str, name: str) -> list[str]:
    """Each `name(...)` call in `text`, through its balanced closing paren."""
    out, at = [], text.find(name)
    while at != -1:
        depth, i = 0, at + len(name) - 1
        for i in range(at + len(name) - 1, len(text)):
            depth += {"(": 1, ")": -1}.get(text[i], 0)
            if depth == 0:
                break
        out.append(text[at:i + 1])
        at = text.find(name, i)
    return out


def test_school_due_times_and_hours_follow_the_macs_clock_everywhere():
    """StudyText's due times and UserHours' summary line take the Mac's clock,
    defaulting to 12-hour; Settings and the Brief's due rows passed it, but the
    Day, the Brief's school glance, Study and About you's last screen did not."""
    for name in ("NotchDayView.swift", "NotchBriefView.swift", "NotchStudyView.swift", "ProactiveCards.swift"):
        src = _swift(name)
        calls = [c for fn in ("StudyText.due(", "StudyText.dueShort(", "StudyText.time(") for c in _calls(src, fn)]
        assert calls or name == "ProactiveCards.swift", name
        for call in calls:
            assert "locale:" in call, (name, call)
    assert "StudyText.dueShort(assignment, now: today.now, calendar: calendar, locale: today.clockLocale)" \
        in _swift("NotchDayView.swift")
    assert "StudyText.dueShort(assignment, now: today.now, calendar: calendar, locale: today.clockLocale)" \
        in _swift("NotchBriefView.swift")
    study = _swift("NotchStudyView.swift")
    assert "StudyText.dueShort(item, now: now, calendar: .current, locale: .autoupdatingCurrent)" in study
    assert "StudyText.due(item, now: now, calendar: .current, locale: .autoupdatingCurrent)" in study
    know = _swift("KnowYouView.swift")
    assert "hours.summaryLine(h24: HarborClock.uses24Hour(.autoupdatingCurrent))" in know
    assert "[hours.summaryLine]" not in know


def test_the_day_reads_add_to_day_for_the_ask_it_was_made_on():
    """ProactiveActions.isAddedToDay holds the mark to the to-do's ask; the Day
    read the bare id, so someone writing again showed ADDED ✓ and no Plan time."""
    day = _swift("NotchDayView.swift")
    assert "addedToDay.contains" not in day
    assert day.count("proactive.isAddedToDay(todo)") == 2
    assert "if proactive.isAddedToDay(todo) {" in day
    assert "if todo.canAddToDay && !proactive.isAddedToDay(todo) {" in day


def test_a_reply_sent_without_its_calendar_hold_is_not_drawn_as_success():
    """The card says "Sent, but not added to your calendar" through its done
    capsule, which drew the success checkmark; it now takes the attention mark
    and colour the Brief uses for a warning."""
    models = _swift("ProactiveModels.swift")
    assert "static func doneWarns(_ line: String) -> Bool { line == holdFailedLine }" in models
    cards = _swift("ProactiveCards.swift")
    for start, end in (("@ViewBuilder private func compactFire(", "@ViewBuilder private func cardRowAction("),
                       ("@ViewBuilder private func fireButton(", "private func isFailed(")):
        done = _between(_between(cards, start, end), "case .done(let message):", "default:")
        assert "let warns: Bool = ProactiveOutcome.doneWarns(message)" in done
        assert 'Image(systemName: warns ? "exclamationmark.circle" : "checkmark")' in done
        assert "? Theme.warn :" in done
