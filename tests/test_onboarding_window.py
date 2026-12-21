"""Source checks for the onboarding window's promises that a pure Swift check
can't see: Harbor never asks macOS for a permission on its own, every Harbor window
can be minimized, a Dock click brings forward one window, and Getting to know
you lives in the window rather than in a notch offer. Reads source only; no
app, service or network."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app/Sources/HarborApp"

# Every API that makes macOS show a privacy prompt. Screen Recording's request and
# Accessibility's prompt option count too: either one shows macOS's question.
PROMPTING = re.compile(
    r"requestFullAccessToEvents|requestFullAccessToReminders|requestWriteOnlyAccessToEvents"
    r"|requestAccess\(to:|requestAccess\(for:|requestAuthorization\("
    r"|CGRequestScreenCaptureAccess\(|AXIsProcessTrustedWithOptions\(|kAXTrustedCheckOptionPrompt"
)

# Permissions' click-time requests for Screen Recording and Accessibility.
EXTRA_REQUESTS = re.compile(r"(?<![\w.])(?<!func )(?:Permissions\.)?request(?:ScreenRecording|Accessibility)\(\)")


def _sources() -> dict[str, str]:
    return {p.relative_to(APP).as_posix(): p.read_text() for p in APP.rglob("*.swift")}


def _body(text: str, signature: str) -> str:
    """The brace-balanced body that follows `signature`."""
    start = text.index(signature)
    open_at = text.index("{", start)
    depth = 0
    for i in range(open_at, len(text)):
        depth += {"{": 1, "}": -1}.get(text[i], 0)
        if depth == 0:
            return text[open_at:i + 1]
    raise AssertionError(f"unbalanced body after {signature!r}")


def test_prompts_only_follow_a_click():
    """A prompt may only come from the setup window's row button
    (FirstRunPermissions.request), the calendar sync's Yes (DayCalendarWriter.ensureFullAccess), ContactsReader's guarded request, which
    the app starts with mayAsk false, or the first alert Harbor has for you
    (Notifications.allowedAskingFirstTime, the one place Notifications is asked)."""
    hits = {}
    for name, text in _sources().items():
        for match in PROMPTING.finditer(text):
            hits.setdefault(name, []).append(text.count("\n", 0, match.start()) + 1)
    # PageReader's own Accessibility prompt (one on every call) now goes through Permissions'
    # once-then-Settings rule, so it no longer prompts by itself (0.2.2 permissions audit).
    assert set(hits) == {"FirstRunSetupView.swift", "ContactsReader.swift", "VoiceInput.swift",
                         "Permissions.swift", "Notifications.swift",
                         "DayCalendarWriter.swift"}, hits
    assert "func requestAccessibility" not in _sources()["PageReader.swift"]
    # A ContactsReader made anywhere else never asks unless its maker says so.
    assert "mayAsk: @escaping () -> Bool = { false })" in _sources()["ContactsReader.swift"]
    # The calendar sync asks for full Calendar access only when the person says Yes: the setup
    # card's Yes and the switch in the notch's Settings › Brief are the only callers.
    callers = {name for name, text in _sources().items() if "DayCalendarWriter.ensureFullAccess()" in text}
    assert callers == {"FirstRunSetupView.swift", "NotchSettings/NotchSettingsSchedule.swift"}, callers
    brief = _sources()["NotchSettings/NotchSettingsSchedule.swift"]
    assert brief.count("DayCalendarWriter.ensureFullAccess()") == 1
    turn = _body(brief, "private func turnCalendar(_ on: Bool)")
    assert "DayCalendarWriter.ensureFullAccess()" in turn
    # Turning it off never asks, and only the switch turns it on.
    assert turn.index("guard on else {") < turn.index("ensureFullAccess")
    assert brief.count("turnCalendar(") == 2 and "set: { turnCalendar($0) }" in brief
    assert "requestFullAccessToEvents" in _sources()["DayCalendarWriter.swift"]
    notes = _sources()["Notifications.swift"]
    asking = _body(notes, "static func allowedAskingFirstTime() async -> Bool")
    # Two requests exist: the first one (provisional, so macOS shows no question) and
    # the in-context ask for full alerts, which only the page's chip calls.
    first = _body(notes, "static func requestFirst() async -> Bool")
    later = _body(notes, "static func askForAlerts() async -> Bool")
    assert len(PROMPTING.findall(notes)) == len(PROMPTING.findall(first)) + len(PROMPTING.findall(later)) == 2
    assert "requestFirst()" in asking and "authorizationStatus == .notDetermined" in asking
    assert "firstRequestOptions" in first and ".provisional" in notes.split("firstRequestOptions: UNAuthorizationOptions =")[1].split("\n")[0]
    assert sum(t.count("Notifications.askForAlerts()") for t in _sources().values()) == 1
    assert "guard await allowedAskingFirstTime() else { return false }" in _body(notes, "static func deliver(")
    assert "allowedAskingFirstTime" not in _body(notes, "static func postIfAllowed(")
    # The microphone is asked for only by pressing the mic (or ⌥⇧Space): the one
    # prompt is inside start(), reached only through toggle(), which only the
    # mic button and the voice hotkey call (OverlayModel.toggleVoice).
    voice = _sources()["VoiceInput.swift"]
    assert len(PROMPTING.findall(_body(voice, "func start()"))) == len(PROMPTING.findall(voice)) == 1
    voice_input = _body(voice, "final class VoiceInput")
    assert len(re.findall(r"(?<![\w.])start\(\)", voice_input)) == 2 and "case .idle, .failed: start()" in voice
    overlay = _sources()["OverlayModel.swift"]
    assert overlay.count("voice.toggle()") == 1 and "voice.toggle()" in _body(overlay, "func toggleVoice()")
    setup = _sources()["FirstRunSetupView.swift"]
    request = _body(setup, "func request(_ item: Item) async")
    assert len(PROMPTING.findall(request)) == len(PROMPTING.findall(setup)), \
        "every prompt in the setup window is inside the row's request()"
    # Automation is asked (ask: true) only from that same click: once for Mail
    # and Notes, once for Messages, and nowhere else in the app.
    assert setup.count("automationState(ask: true)") == 1 and "automationState(ask: true)" in request
    assert setup.count("messagesAutomationState(ask: true)") == 1 and "messagesAutomationState(ask: true)" in request
    for name, text in _sources().items():
        if name != "FirstRunSetupView.swift":
            assert "ask: true)" not in text or "AEDeterminePermissionToAutomateTarget" not in text, name


def test_screen_recording_and_accessibility_prompt_only_from_a_click():
    """Screen Recording and Accessibility show macOS's question only inside
    Permissions' request functions, once (then the Settings page), and those are
    called only from a click: the setup window's row, More Access…'s button, the
    search panel's button, and the Allow… button on app control's settings page.
    PageReader's own prompt is never called."""
    sources = _sources()
    perms = sources["Permissions.swift"]
    screen = _body(perms, "static func requestScreenRecording()")
    access = _body(perms, "static func requestAccessibility()")
    assert len(PROMPTING.findall(screen)) + len(PROMPTING.findall(access)) == len(PROMPTING.findall(perms)), \
        "every prompt in Permissions.swift is inside its two request functions"
    for body, key in ((screen, "screenRecordingPromptedKey"), (access, "accessibilityPromptedKey")):
        prompt = body[body.index("case .prompt:"):body.index("case .settings:")]
        assert PROMPTING.search(prompt) and f"defaults.set(true, forKey: {key})" in prompt
        assert not PROMPTING.search(body[:body.index("case .prompt:")] + body[body.index("case .settings:"):])
    reader = sources["PageReader.swift"]
    assert not PROMPTING.search(reader)   # PageReader never prompts (its unused ask was removed)
    for name, text in sources.items():
        assert "PageReader.requestAccessibility(" not in text, name
    # Who may call Permissions' two requests (or request(_ extra), which wraps them).
    callers = {name: len(EXTRA_REQUESTS.findall(text)) for name, text in sources.items() if EXTRA_REQUESTS.search(text)}
    app_control = "NotchSettings/NotchSettingsAppControl.swift"
    assert set(callers) == {"Permissions.swift", "FirstRunSetupView.swift", "SearchPanel.swift", app_control}, callers
    # App control's settings page asks from its own Allow… button and nowhere else.
    assert callers[app_control] == 1
    assert len(EXTRA_REQUESTS.findall(_body(sources[app_control], 'NotchSettingsChrome.pill("Allow…", primary: true)'))) == 1
    assert len(EXTRA_REQUESTS.findall(_body(perms, "static func request(_ extra: Extra)"))) == callers["Permissions.swift"] == 2
    setup = sources["FirstRunSetupView.swift"]
    request = _body(setup, "func request(_ item: Item) async")
    assert len(EXTRA_REQUESTS.findall(request)) == callers["FirstRunSetupView.swift"] == 2
    panel = sources["SearchPanel.swift"]
    assert callers["SearchPanel.swift"] == 1
    assert len(EXTRA_REQUESTS.findall(_body(panel, 'Button("Open \\(PrivacyNames.accessibility) Settings…")'))) == 1
    wraps = {name for name, text in sources.items() if "Permissions.request(" in text}
    assert wraps == {"AppDelegate.swift"}, wraps
    more = _body(sources["AppDelegate.swift"], "private func grantMoreAccess()")
    assert "if alert.runModal() == .alertFirstButtonReturn, let next = missing.first { Permissions.request(next) }" in more
    # The setup window only reads them: CGPreflight and AXIsProcessTrusted never ask.
    refresh = _body(setup, "func refresh() async")
    assert "CGPreflightScreenCaptureAccess()" in refresh and "AXIsProcessTrusted()" in refresh
    assert not PROMPTING.search(refresh) and not EXTRA_REQUESTS.search(refresh)


def test_screen_recording_says_it_needs_a_reopen_and_marks_resume_first():
    setup = _sources()["FirstRunSetupView.swift"]
    request = _body(setup, "func request(_ item: Item) async")
    screen = request[request.index("case .screenRecording:"):request.index("case .accessibility:")]
    assert screen.index("FirstRunSetup.expectRelaunch(") < screen.index("Permissions.requestScreenRecording()")
    detail = _body(setup, "static func screenRecordingDetail(_ state: State) -> String")
    assert detail.count("screenRecordingRelaunchNote") == 2 and "NSAlert" not in detail


def test_nothing_asks_at_launch():
    sources = _sources()
    joined = "\n".join(sources.values())
    for gone in ("Permissions.bootstrap", "requestFirstRun", "didRequestPermissions", "didRequestExtraPermissions"):
        assert gone not in joined, gone
    app = sources["AppDelegate.swift"]
    assert "ContactsReader(mayAsk: { false })" in app
    # Calendar and Reminders readers report instead of requesting.
    for reader in ("CalendarReader.swift", "RemindersWriter.swift"):
        text = sources[reader]
        assert "Access.passive(" in text and "requestAccessTracked" not in text, reader
    # Mail and Notes skip scripted reads until Automation has an answer, asking nothing.
    for reader in ("MailReader.swift", "NotesReader.swift"):
        text = sources[reader]
        helper = _body(text, "static func automationDecided(")
        assert "AEEventID(typeWildCard), false)" in helper, reader
        assert "Self.automationDecided(" in text, reader


def test_every_harbor_window_can_be_minimized():
    for name, text in _sources().items():
        if name in {"main.swift", "NotchQA.swift", "Chat/ChatQA.swift"}:
            continue  # QA harness windows, never shown to a person
        if name == "SettingsQADriver.swift":
            # The settings render harness's capture window, compiled only into its QA build.
            assert text.startswith("#if HARBOR_SETTINGS_QA\n") and text.rstrip().endswith("#endif"), name
            continue
        for match in re.finditer(r"styleMask:\s*(\[[^\]]*\]|Self\.onboardingStyle)", text):
            mask = match.group(1)
            if mask == "Self.onboardingStyle":
                mask = re.search(r"static let onboardingStyle: NSWindow.StyleMask = (\[[^\]]*\])", text).group(1)
            if ".titled" in mask:
                assert ".miniaturizable" in mask, f"{name}: {mask}"
    app = _sources()["AppDelegate.swift"]
    assert '"Minimize", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m"' in app


def test_dock_click_brings_forward_one_window():
    app = _sources()["AppDelegate.swift"]
    body = _body(app, "func applicationShouldHandleReopen(")
    assert "HarborReopen.choose(" in body
    # Returning true would let AppKit bring back a minimized window as well.
    assert re.search(r"return false\s*}\s*$", body) and "return true" not in body


def test_know_you_is_a_window_step_not_a_notch_offer():
    setup = _sources()["FirstRunSetupView.swift"]
    assert "KnowYouView(model: knowYou, inWindow: true)" in setup
    quiet = _body(setup, "static func quiet(_ m: Moment)")
    assert "m.aboutYouDecidedInWindow" in quiet
    app = _sources()["AppDelegate.swift"]
    assert "aboutYouDecidedInWindow: FirstRunSetup.aboutYouDecidedInWindow" in app
    # The key is set only by the step's own Done or Skip for now, never by showing it.
    assert app.count("FirstRunSetup.aboutYouDecidedKey") == 1
    assert setup.count("aboutYouDecided()") == 2
    # Finishing setup no longer opens Getting to know you in the notch.
    finish = _body(app, "private func finishFirstRun(")
    assert "startKnowYou" not in finish and "tellHarborAboutYou" not in finish


def test_know_you_summary_greets_only_a_saved_name():
    """The name field is prefilled with a suggestion that is never saved; Skip
    leaves it there. The last screen must greet only the name the service kept."""
    view = _sources()["KnowYouView.swift"]
    load = _body(view, "func load() async")
    assert load.index("savedName = envelope.profile.name") < load.index("UserProfile.suggestedName(")
    apply = _body(view, "private func apply(_ envelope: ProfileEnvelope, step: KnowYouStep)")
    assert re.search(r"case \.name: profile\.name = saved\.name; savedName = saved\.name", apply)
    title = _body(view, "private func title(for step: KnowYouStep) -> String")
    assert "model.savedName" in title and "model.profile.name" not in title


def test_setup_thank_you_heading_greets_only_a_saved_name():
    """A reopened window with About you finished and no name saved has the Mac
    account's name suggested in profile.name; the heading must not thank them by it."""
    setup = _sources()["FirstRunSetupView.swift"]
    step = _body(setup, "private var knowYouStep: some View")
    assert "knowYou.savedName" in step and "Thank you" in step
    assert "knowYou.profile.name" not in step


def test_reopened_window_leaves_the_model_alone():
    """Opened again from Permissions… or a Brief link, the window must not
    switch the model or run its test by itself."""
    setup = _sources()["FirstRunSetupView.swift"]
    drive = _body(setup, "private func drive(_ state: FirstRunBrain)")
    guard = "guard FirstRunSetup.drivesModel(setupDone: setupDone) else { return }"
    assert guard in drive
    # Only the connect timer runs before the guard (so Try again appears after
    # setup is finished); starting the person's oMLX is gated on drivesModel too.
    before, after = drive.split(guard, 1)
    assert "setup.apply(" not in before and "setup.apply(" in after
    assert "setup.startExistingOmlxOnce()" not in after
    assert "if steps.startsOmlx { setup.startExistingOmlxOnce() }" in before
    gate = _body(setup, "static func whileConnecting(setupDone: Bool, connecting: Bool)")
    assert "connecting && FirstRunSetup.drivesModel(setupDone: setupDone)" in gate
    app = _sources()["AppDelegate.swift"]
    assert "setupDone: !FirstRunSetup.isUnfinished { defaults.bool(forKey: $0) }" in app


def test_fix_links_say_where_they_go():
    """Every Brief/Day fix link opens through openFix and is labelled by fixLabel."""
    for name in ("NotchBriefView.swift", "NotchDayView.swift", "ProactiveCards.swift"):
        text = _sources()[name]
        # 2026-11-23: the Brief's per-source rows became one "Finish setup" row, so a file may
        # offer no fix link at all; any it still offers go through openFix and fixLabel.
        if "openFix(" in text:
            assert "Permissions.openFix(url)" in text and "Permissions.fixLabel" in text, name
        assert "fix.label)" not in text, name


def test_nothing_the_notch_opens_lands_under_it():
    """2026-11-05: "when I click to add the permission, nothing happens - the window for
    it is hidden under the harbor notch". The panel sits above normal windows, and the
    click leaves the pointer inside it, so nothing closed it. Every surface now steps
    aside first, and a fix link opens the notch's own page instead of a window."""
    sources = _sources()
    perms = sources["Permissions.swift"]
    for call in ("CGRequestScreenCaptureAccess()", "AXIsProcessTrustedWithOptions("):
        body = _body(perms, "static func requestScreenRecording()" if "CG" in call else "static func requestAccessibility()")
        assert body.index("stepAside()") < body.index(call), call
    fix = _body(perms, "static func openFix(")
    assert fix.index("NotchPermissionPage.item(forFix:") < fix.index("NSWorkspace.shared.open(url)")
    assert ".harborOpenPermissionPage" in fix and ".harborOpenPermissions" not in fix
    request = _body(sources["FirstRunSetupView.swift"], "func request(_ item: Item) async")
    assert request.index("Permissions.stepAside()") < request.index("NSApp.activate(ignoringOtherApps: true)")
    voice = sources["VoiceInput.swift"]
    start = _body(voice, "func start()")
    assert start.index("Permissions.stepAside()") < start.index("AVCaptureDevice.requestAccess")
    open_mic = _body(voice, "func openMicrophoneSettings()")
    assert open_mic.index("Permissions.stepAside()") < open_mic.index("NSWorkspace.shared.open(url)")
    # A panel it stepped aside from comes back with the answer, and never opens the mic unseen.
    assert "if askingForMicrophone { return }" in _body(voice, "func cancel()")
    assert start.index("Permissions.stepBack()") < start.index("self.beginRecording()")
    app = sources["AppDelegate.swift"]
    assert "stepAside()" in _body(app, "private func openFirstRunSetup(")
    # Settings are the notch's own page: they open in the panel, which takes the
    # keyboard, so nothing they show can land under it.
    settings = _body(app, "private func showSettingsInNotch(")
    assert "model.openSettings(section: section, modelsPage: modelsPage)" in settings
    assert "panel.makeKeyAndOrderFront(nil)" in settings
    assert "case .settings, .setup, .knowYou: break" in _body(app, "private func open(_ route: HarborRoute)")
    assert "stepAside()" in _body(app, "private func grantMoreAccess()")
    assert "case .chat, .chatList, .today, .research, .memory: stepAside()" in _body(app, "private func open(_ route: HarborRoute)")
    # It overrides the holds: this is what the person just asked for.
    assert "holdsOpen" not in _body(app, "private func stepAside()")
    # Any window of Harbor's taking the keyboard, unless it is raised above the panel.
    assert "self?.stepAside(forKey: window)" in app
    # Every link reaches the page through openFix, the Brief's and the Ask's alike.
    # (ProactiveCards no longer draws access rows: the Brief has one "Finish setup" row.)
    for name in ("OverlayView.swift", "Chat/ChatViews.swift", "NotchDayView.swift"):
        assert "Permissions.openFix(url)" in sources[name], name
    assert "harborOpenPermissions" not in sources["OverlayModel.swift"]
    # The setup window stays where setup and Settings › General's Setup use it;
    # Settings › Privacy's Review opens the notch's own permission page.
    assert "NotificationCenter.default.post(name: .harborOpenPermissions" in sources["NotchSettings/NotchSettingsGeneral.swift"]
    assert "model.openPermissionPage(nil)" in sources["NotchSettings/NotchSettingsPrivacy.swift"]
    page = sources["NotchPermissionPage.swift"]
    act = _body(page, "func act(_ item: Item)")
    assert "access.request(item)" in act and "settingsThroughRequest" in act and "openSettingsPane" in act


def test_a_fast_answer_keeps_the_page_through_the_panels_close():
    """Release Auditor on #487: macOS can answer while the panel is still rolling up (a
    question it never showed). The wait must last until the panel has opened again, or
    the close dismisses the page and its "macOS didn't show its question" never shows.
    Motion check: AppDelegate.checkPermissionPageStepsAside."""
    sources = _sources()
    page = sources["NotchPermissionPage.swift"]
    assert "endWaiting" not in _body(page, "func act(_ item: Item)"), "the answer doesn't end the wait"
    answered = _body(page, "func answered(_ wait: Waiting)")
    assert "comeBack()" in answered and "endWaiting" not in answered
    forward = _body(page, "private func appCameForward(")
    assert "comeBack()" in forward and "endWaiting" not in forward
    # Only the panel opening (or the person leaving the page) ends it.
    assert "endWaiting()" in _body(page, "func panelOpened()") and "endWaiting()" in _body(page, "func closed()")
    app = sources["AppDelegate.swift"]
    # model.collapsed is still false during a roll-up, so openAssistant would do nothing.
    for name in ("private func permissionPageComesBack()", "private func stepBack()"):
        body = _body(app, name)
        assert "openAssistant()" not in body and "expand()" in body, name
    back = _body(app, "private func permissionPageComesBack()")
    assert "presentation.desired == .chat && !model.collapsed" in back
    assert "model.permissionPage.panelOpened()" in back, "an open panel has no opening to end the wait"


def test_only_the_explicit_finish_marks_setup_done():
    """A quit (macOS's Quit & Reopen after Full Disk Access included) or an
    early close must never end setup, even when the model can already answer:
    the window has steps after the model."""
    app = _sources()["AppDelegate.swift"]
    setup = _sources()["FirstRunSetupView.swift"]
    assert "closeFinishes" not in app and "closeFinishes" not in setup
    assert app.count("forKey: FirstRunSetup.doneKey)") == 1
    closed = _body(app, "private func firstRunClosed()")
    assert "FirstRunSetup.ending(finishing: firstRunFinishing, terminating: appTerminating)" in closed
    done_branch = _body(closed, "if FirstRunSetup.marksDone(ending)")
    assert "defaults.set(true, forKey: FirstRunSetup.doneKey)" in done_branch
    assert "canAnswer" not in done_branch, "a ready model no longer ends setup"
    assert "guard ending == .closedEarly else { return }" in closed
    marks = _body(setup, "static func marksDone(_ ending: Ending)")
    assert marks.strip("{} \n") == "ending == .finished"
    # Done — open Harbor and the last step's prompts are the only callers of finish.
    assert setup.count("finish(nil)") == 1 and setup.count("finish(prompt)") == 1


def test_termination_is_noted_before_any_window_closes():
    app = _sources()["AppDelegate.swift"]
    should = _body(app, "func applicationShouldTerminate(")
    assert should.lstrip("{ \n").startswith("noteTerminating()")
    for signature in ("private func beginShutdown()", "private func terminateWithoutShutdown()"):
        assert _body(app, signature).lstrip("{ \n").startswith("noteTerminating()"), signature
    note = _body(app, "private func noteTerminating()")
    assert "appTerminating = true" in note
    assert "firstRunWindow != nil" in note and "forKey: FirstRunSetup.resumeKey" in note


def test_setup_resumes_at_its_step_after_a_quit():
    app = _sources()["AppDelegate.swift"]
    setup = _sources()["FirstRunSetupView.swift"]
    # Every step change is saved, and the window opens at the saved step.
    assert "stepChanged: { [weak self] step in" in app
    assert "UserDefaults.standard.set(step.rawValue, forKey: FirstRunSetup.stepKey)" in app
    # The last step lets the service compose the first Brief, only while setup is unfinished
    # and the model answers (a Brief made without it would stand as the day's).
    hook = app[app.index("stepChanged: { [weak self] step in"):]
    hook = hook[:hook.index("askKeyRegistered:")]
    assert "if step == .tour, FirstRunSetup.isUnfinished({ UserDefaults.standard.bool(forKey: $0) })," in hook
    assert "self?.setupModel.status?.canAnswer == true {" in hook
    assert "self?.requestFirstBrief()" in hook
    assert hook.index("FirstRunSetup.stepKey") < hook.index("requestFirstBrief")
    # The request un-claims the Brief when the service didn't take it, so it's asked again.
    request = _body(app, "private func requestFirstBrief()")
    assert "client.onboardingBriefReady() == false" in request
    assert "removeObject(forKey: FirstBrief.requestedKey)" in request
    assert "initialStep: OnboardingStep.restored(defaults.object(forKey: FirstRunSetup.stepKey) as? Int)" in app
    on_step = setup[setup.index(".onChange(of: step)"):]
    assert "stepChanged(next)" in _body(on_step, ".onChange(of: step)")
    # The step is cleared only when setup is finished.
    assert app.count("removeObject(forKey: FirstRunSetup.stepKey)") == 1
    # Launch: the resume mark is consumed, and only a reopen after an early close counts.
    launch = _body(app, "private func launch()")
    assert "FirstRunSetup.launchCountsTowardCap(flag)" in launch
    assert "defaults.removeObject(forKey: FirstRunSetup.resumeKey)" in launch
    assert "if countsTowardCap {" in launch
    show = _body(setup, "static func shouldShow(")
    assert show.lstrip("{ \n").startswith("guard !flag(doneKey) else { return false }")


def test_full_disk_access_says_it_may_quit_and_marks_resume_first():
    setup = _sources()["FirstRunSetupView.swift"]
    request = _body(setup, "func request(_ item: Item) async")
    fda = request[request.index("case .fullDiskAccess:"):]
    assert fda.index("FirstRunSetup.expectRelaunch(") < fda.index("Permissions.openFullDiskAccessPane()")
    # Setup no longer has a Full Disk Access row (Brief and Day offer it when texts can't be read),
    # so no setup-only detail is left to say it.
    assert "fullDiskAccessDetail" not in setup


def test_messages_has_its_own_permission_row():
    """Setup asks only for what Brief and Day are built on: Calendar and Reminders.
    Mail & Notes Automation is asked by Brief's "Allow Harbor to read Mail" row and Full
    Disk Access by the "See your texts" row (BriefAccessRows). Sending a text scripts Messages
    (OutboundSender.sendMessage): its Automation is asked at the first approved
    send, with the panel out of the way, and stays a row of its own in Settings ›
    Privacy, asked only by a click there, on a target list apart from Mail's."""
    setup = _sources()["FirstRunSetupView.swift"]
    step = _body(setup, "private var permissionsStep: some View")
    # A title is a literal, or PrivacyNames for a permission macOS renamed.
    rows = re.findall(r'permissionRow\(\.(\w+), icon: "[^"]+", title: "?([^",]+)"?,', step)
    # 2026-11-23: setup asks the three basics. 2026-12-07: Full Disk Access shows right under
    # Contacts too (the owner's ask), optional and never counted toward "still off".
    assert rows == [("calendar", "Calendar"), ("reminders", "Reminders"), ("contacts", "Contacts"),
                    ("fullDiskAccess", "Full Disk Access")], rows
    assert "static let setup: [Item] = [.calendar, .reminders, .contacts]" in setup
    assert "permissionRow(.mail" not in step
    sender = _sources()["OutboundSender.swift"]
    send = _body(sender, "static func sendMessage(actionId: String, to given: String, text: String)")
    assert "let firstAsk = messagesNotAskedYet()" in send
    assert "name: .harborStepAside" in send and "name: .harborStepBack" in send
    assert "ask: false) == .notAsked" in _body(sender, "private static func messagesNotAskedYet() -> Bool")
    assert 'nonisolated static let automationTargets = ["com.apple.mail", "com.apple.Notes"]' in setup
    assert 'nonisolated static let messagesAutomationTargets = ["com.apple.MobileSMS"]' in setup
    request = _body(setup, "func request(_ item: Item) async")
    messages = request[request.index("case .messages:"):request.index("case .fullDiskAccess:")]
    assert "Self.messagesAutomationTargets" in messages and "Self.automationTargets" not in messages
    assert "launchHidden(id)" in messages and "messagesAutomationState(ask: true)" in messages
    assert "Self.quitAfterAsking(launched)" in messages
    assert "Self.quitAfterAsking(launched)" in request[request.index("case .mail:"):request.index("case .messages:")]
    refresh = _body(setup, "func refresh() async")
    # The last definite answer is remembered in UserDefaults (never in memory only):
    # a closed Mail, Notes or Messages reads "can't say", not "permission removed".
    # The read only probes; the answer is remembered when this generation is applied, so a
    # dropped stale read can't overwrite a newer stored answer.
    assert "await Self.messagesAutomationProbe(ask: false)" in refresh
    assert "await Self.automationProbe(ask: false)" in refresh
    assert "automationState(ask: false)" not in refresh
    applied = refresh.index("refreshApplied = generation")
    assert refresh.index("recordAutomation(mailRead, item: .mail)") > applied
    assert refresh.index("recordAutomation(messagesRead, item: .messages)") > applied
    assert "next[.mail] = Self.recordAutomation(" in refresh and "next[.messages] = Self.recordAutomation(" in refresh
    assert "private var answered" not in setup and "keepingAnswer" not in setup
    assert "defaults.set(answer.rawValue, forKey: automationKey(item))" in setup
    # Only a target Harbor started itself is closed again, politely.
    launch = _body(setup, "private static func launchHidden(_ bundleID: String) async -> NSRunningApplication?")
    assert "runningApplications.contains" in launch and "config.addsToRecentItems = false" in launch
    quit = _body(setup, "private static func quitAfterAsking(_ launched: [NSRunningApplication])")
    assert "app.terminate()" in quit and "forceTerminate" not in setup
    # No System Events in setup: it stays asked at use. Accessibility is a row, but
    # asked through Permissions.requestAccessibility, never prompted here directly.
    assert "com.apple.systemevents" not in setup.lower()
    assert "AXIsProcessTrustedWithOptions" not in setup and "CGRequestScreenCaptureAccess" not in setup
    # 2026-12-17: the long footnote became a row of "asked later" chips, each saying when
    # macOS will ask; Skipped one? still says where to find them again.
    assert 'Text("Skipped one? Choose Review next to Mac permissions' in step and "asked for later" not in step
    assert "OnboardingAskedLater(items: Self.askedLater)" in step
    later = _body(setup, "static var askedLater: [OnboardingAskedLater.Item]")
    for asked_at_use in ("Microphone", "When you first ask by voice", "When you first send a text",
                         "When Harbor first has an alert", "Screen Recording"):
        assert asked_at_use in later, asked_at_use
    # Nothing else in the step: the rest are asked when a task needs them, and
    # only the setup rows count toward "still off".
    assert "DisclosureGroup" not in step and "showMoreAccess" not in setup
    for name in ("static func summary(", "static func allAnswered("):
        assert "Item.setup." in _body(setup, name) and "Item.allCases" not in _body(setup, name), name


def test_relaunch_waits_for_a_quitting_copy_instead_of_yielding_to_it():
    """macOS's Quit & Reopen can start a new Harbor while the old one is still
    stopping its engine. Handing over to that dying copy left nothing running."""
    app = _sources()["AppDelegate.swift"]
    launch = _body(app, "func applicationDidFinishLaunching(")
    assert "SingleInstance.shouldYield(" in launch
    assert "FirstRunSetup.waitsForPeerToQuit(" in launch
    assert "defaults.bool(forKey: FirstRunSetup.resumeKey)" in launch
    assert "Self.shuttingDownPIDKey" in launch
    # Bounded, polled with an async sleep (never a blocking wait on the main thread).
    assert "FirstRunSetup.peerQuitWait" in launch and "Task.sleep" in launch
    for blocking in ("Thread.sleep", "usleep(", "waitUntilExit", "semaphore", "DispatchGroup"):
        assert blocking not in launch, blocking
    # Gone: launch. Still alive at the deadline: the old hand-over.
    assert "if peerApps.allSatisfy(\\.isTerminated) { self.launch() } else { self.yield(to: peerApps) }" in launch
    assert launch.rstrip("} \n").endswith("launch()")
    yield_body = _body(app, "private func yield(to peers: [NSRunningApplication])")
    assert ".activate(options: [])" in yield_body and "terminateWithoutShutdown()" in yield_body
    # The quitting copy says so before anything else, and only a launched copy does.
    note = _body(app, "private func noteTerminating()")
    assert note.index("guard launched else { return }") < note.index("forKey: Self.shuttingDownPIDKey")
    # While waiting, a Dock click or a quit touches nothing of Harbor's own.
    assert _body(app, "func applicationShouldHandleReopen(").lstrip("{ \n").startswith("guard launched else { return false }")
    assert "if !launched { shutdownFinished = true; return .terminateNow }" in _body(app, "func applicationShouldTerminate(")
    assert _body(app, "private func launch()").lstrip("{ \n").startswith("launched = true")


def test_quit_and_reopen_from_system_settings_reopens_harbor_itself():
    """System Settings' Quit & Reopen gave up while Harbor stopped its engine
    (rc1-beta1: quit 7 s, never reopened). Harbor now reopens itself after that
    quit, in setup and from Settings alike, and only after that quit."""
    sources = _sources()
    app = sources["AppDelegate.swift"]
    should = _body(app, "func applicationShouldTerminate(")
    # Read while the quit Apple Event is still being handled, before the slow stop,
    # and only by a launched copy (a waiting one owns nothing to reopen).
    read_at = should.index("relaunchIfSystemSettingsAsked(PrivacyRelaunch.Quit.current())")
    assert should.index("if !launched { shutdownFinished = true; return .terminateNow }") < read_at
    assert read_at < should.index("beginShutdown()")
    relaunch = _body(app, "private func relaunchIfSystemSettingsAsked(")
    assert "PrivacyRelaunch.shouldRelaunch(" in relaunch and "PrivacyRelaunch.paneOpenedAt()" in relaunch
    # The /resetharbor helper: waits for this PID to exit, then opens this bundle. Once.
    assert "HarborReset.relaunchArguments(" in relaunch and "ProcessInfo.processInfo.processIdentifier" in relaunch
    assert "Bundle.main.bundleURL" in relaunch and "HarborReset.relaunchShell" in relaunch
    assert "guard !relaunchScheduled else { return }" in relaunch and "relaunchScheduled = true" in relaunch
    assert relaunch.index("relaunchScheduled = true") < relaunch.index("PrivacyRelaunch.clearPaneOpened()")
    for blocking in ("waitUntilExit", "Thread.sleep", "usleep("):
        assert blocking not in relaunch, blocking
    current = _body(sources["PrivacyRelaunch.swift"], "static func current()")
    assert "currentAppleEvent" in current and "kAEQuitApplication" in current and "keySenderPIDAttr" in current and "kAEQuitReason" in current
    # Every privacy page or prompt Harbor opens notes it first.
    perms = sources["Permissions.swift"]
    pane = _body(perms, "static func openSettingsPane(")
    assert pane.index("PrivacyRelaunch.notePaneOpened(") < pane.index("NSWorkspace.shared.open(url)")
    for name, call in (("static func requestScreenRecording()", "CGRequestScreenCaptureAccess()"),
                       ("static func requestAccessibility()", "AXIsProcessTrustedWithOptions(")):
        body = _body(perms, name)
        assert body.index("PrivacyRelaunch.notePaneOpened()") < body.index(call), name
    fix = _body(perms, "static func openFix(")
    assert fix.index("PrivacyRelaunch.notePaneOpened()") < fix.index("NSWorkspace.shared.open(url)")
    assert fix.index("stepAside()") < fix.index("NSWorkspace.shared.open(url)")
    assert pane.index("stepAside()") < pane.index("NSWorkspace.shared.open(url)")
    for name, text in sources.items():
        for match in re.finditer(r"x-apple\.systempreferences:com\.apple\.(?:settings\.PrivacySecurity|preference\.security)", text):
            if name in ("BriefSummary.swift", "Permissions.swift"):
                continue   # constants: opened through Permissions.openFix / openSettingsPane
            opened = text[match.end():match.end() + 200]
            assert "PrivacyRelaunch.notePaneOpened()" in opened, name
    # PageReader no longer asks for Accessibility itself (0.2.2 audit): Permissions does.
    access = _body(sources["Permissions.swift"], "static func requestAccessibility()")
    assert "PrivacyRelaunch.notePaneOpened()" in access
    brief_fda = sources["OverlayView.swift"]
    at = brief_fda.index("URL(string: BriefDetail.fullDiskAccess.url)")
    assert "Permissions.openFix(url)" in brief_fda[at:at + 200]
    assert "PrivacyRelaunch.paneOpenedKey" in sources["ResetHarbor.swift"]


def test_an_early_close_clears_a_stale_resume_mark():
    app = _sources()["AppDelegate.swift"]
    closed = _body(app, "private func firstRunClosed()")
    tail = closed[closed.index("else if FirstRunSetup.resumesAtNextLaunch(ending)"):]
    early = _body(tail, "} else")
    assert "defaults.removeObject(forKey: FirstRunSetup.resumeKey)" in early


def test_a_pending_question_disables_only_its_own_row():
    """2026-10-27: "clicking Allow on Reminders does nothing". The Mail & Notes check waits
    until it is answered, and one shared lock disabled every other Allow button meanwhile."""
    setup = _sources()["FirstRunSetupView.swift"]
    assert "var asking: Set<Item>" in setup
    assert "guard !asking.contains(item)" in setup
    assert ".disabled(permissions.asking.contains(item))" in setup
    assert "asking != nil" not in setup and "asking == nil" not in setup


def test_open_at_login_is_opt_in_and_only_the_switch_changes_it():
    """Harbor never adds itself to Login Items: register()/unregister() live in
    LaunchAtLogin.set, and only the last step's switch calls that."""
    sources = _sources()
    setup = sources["FirstRunSetupView.swift"]
    set_body = _body(setup, "    func set(_ on: Bool) {")
    for call in ("SMAppService.mainApp.register()", "SMAppService.mainApp.unregister()"):
        assert setup.count(call) == 1 and call in set_body, call
        for name, text in sources.items():
            if name != "FirstRunSetupView.swift":
                assert call not in text, name
    assert setup.count("launchAtLogin.set(") == 1
    assert "set: { launchAtLogin.set($0) }" in _body(setup, "private var launchAtLoginRow: some View")
    # Read, never assumed: the switch's value is macOS's status.
    assert "get: { LaunchAtLogin.isOn(status) }" in setup
    assert "SMAppService.openSystemSettingsLoginItems()" in setup


def test_try_asking_waits_for_a_model_that_can_answer():
    """A prompt clicked before Harbor can answer used to finish setup and leave an
    unsendable question in Ask."""
    setup = _sources()["FirstRunSetupView.swift"]
    # 2026-11-23: Try asking moved to the last page, so a click ends setup with nothing skipped.
    tour = _body(setup, "private var accessStep: some View")
    assert "Try asking" not in _body(setup, "private var tourStep: some View")
    assert "let canAnswer = setup.status?.canAnswer == true" in tour
    assert "Self.tryPrompts(personal: askSuggestions.prompts" in tour
    assert tour.index("guard canAnswer else { return }") < tour.index("finish(prompt)")
    assert ".disabled(!canAnswer)" in tour and "These work once the model is ready." in tour


def test_last_step_listens_for_the_ask_shortcut():
    setup = _sources()["FirstRunSetupView.swift"]
    assert "NotificationCenter.default.publisher(for: .harborAskHotkeyPressed)" in setup
    assert "Self.shortcutTry(registered: askKeyRegistered, pressed: askKeyPressed)" in setup


def test_onboarding_copy_never_teaches_retired_features_or_jargon():
    """Smart Search (⌘⇧F) and Research are retired; the window speaks plainly."""
    for name in ("FirstRunSetupView.swift", "OnboardingViews.swift", "Onboarding.swift"):
        text = _sources()[name]
        literals = re.findall(r'"((?:[^"\\\n]|\\.)*)"', text)
        for literal in literals:
            assert "⌘ ⇧ F" not in literal and "⌘⇧F" not in literal, (name, literal)
            assert "Smart Search" not in literal and "Research" not in literal, (name, literal)
            low = literal.lower()
            assert "engine" not in low and "backend" not in low and "bundled" not in low, (name, literal)
            assert "service" not in low and "server" not in low, (name, literal)
            # oMLX only as the name of the person's own app, never as Harbor's machinery.
            if "omlx" in low:
                assert "your omlx" in low or "omlx app" in low, (name, literal)


def test_window_progress_and_return_follow_the_card():
    setup = _sources()["FirstRunSetupView.swift"]
    # The step bar tells a stop from a failure, as the card and VoiceOver do.
    progress = _body(setup, "private var compactProgress: String?")
    assert 'paused ? "Download stopped" : "Download failed"' in progress
    # A slow service and a stalled start give Return to the card's own button.
    assert "checkAgainButton(takesReturn: true)" in setup
    assert _body(setup, "private func checkAgainButton(takesReturn: Bool = false)").count(".keyboardShortcut(.defaultAction)") == 1
    # A window that opens on a model already ready still records it.
    assert "record(brain)" in _body(setup, ".onAppear {")


def test_download_paths_share_one_start_and_one_disk_warning():
    setup = _sources()["FirstRunSetupView.swift"]
    # Every Download, Retry, Resume and Download again goes through startDownload.
    assert setup.count("await setup.download(model)") == 1
    assert "await setup.download(model)" in _body(setup, "private func startDownload(_ model: String)")
    assert "OnboardingTimeline.record(\"download started\")" in _body(setup, "private func startDownload(_ model: String)")
    # The disk warning is drawn under step 1's card and on the last step, never only before the first Download.
    assert setup.count("diskWarningLine") == 3
    assert "brain.footer(stalled: stalled).fetches" in _body(setup, "private var diskWarning: String?")


def test_an_unanswered_automation_question_lets_its_row_go():
    """2026-10-27: an Automation question nobody answers left Mail & Notes on "Asking…"
    for good, since macOS waits for the answer with no time limit. After a short wait the
    row says where the question is and can ask again, and the first ask finishes
    (closing what it opened) whenever the person answers."""
    setup = _sources()["FirstRunSetupView.swift"]
    request = _body(setup, "func request(_ item: Item) async")
    for case, ask in (("case .mail:", "Self.automationState(ask: true)"),
                      ("case .messages:", "Self.messagesAutomationState(ask: true)")):
        end = "case .messages:" if case == "case .mail:" else "case .fullDiskAccess:"
        body = request[request.index(case):request.index(end)]
        order = ["let patience = letGoIfUnanswered(item, token: token)", ask, "patience.cancel()",
                 "waiting.remove(item)", "Self.quitAfterAsking(launched)"]
        at = [body.index(part) for part in order]
        assert at == sorted(at), case
    # Only the click that still owns the row clears it: an ask that was let go
    # returns later and must not end a newer click's "Asking…".
    assert "defer { if askTokens[item] == token { asking.remove(item); askTokens[item] = nil } }" in request
    let_go = _body(setup, "private func letGoIfUnanswered(_ item: Item, token: UUID) -> Task<Void, Never>")
    assert "self.askTokens[item] == token" in let_go and "self.waiting.insert(item)" in let_go
    refresh = _body(setup, "func refresh() async")
    assert "waiting = waiting.filter { !Self.isDecided(next[$0] ?? .checking) }" in refresh
    row = _body(setup, "private func permissionRow(")
    assert "permissions.waiting.contains(item)" in row and "FirstRunPermissions.automationWaitingNote" in row


def test_one_click_on_allow_gets_macos_to_ask():
    """2026-11-13, a tester on 0.5.0: Allow on Reminders and on Mail & Notes showed no
    question until a restart. Three ways a click could end with nothing on screen:
    a Calendar or Reminders ask with no time limit (stuck on "Asking…" behind another
    question), one that came back unanswered and was not tried again, and a Mail or
    Notes ask sent a fixed 1.5 s after Harbor started the app, before it could be asked."""
    setup = _sources()["FirstRunSetupView.swift"]
    request = _body(setup, "func request(_ item: Item) async")
    ask = request[request.index("case .ask:"):request.index("case .contacts:")]
    order = ["let patience = letGoIfUnanswered(item, token: token)", "eventStores[entity] = nil",
             "NSApp.activate(ignoringOtherApps: true)", "let store = eventStore(entity)",
             "requestFullAccessToReminders()", "if granted { Self.noteGranted(entity) }",
             "after = Self.effectiveStatus(EKEventStore.authorizationStatus(for: entity)",
             "while Self.eventKitAsksAgain(before: before, after: after, tries: tries)",
             "patience.cancel()", "waiting.remove(item)",
             "unanswered[item] = Self.eventKitUnanswered(before: before, after: after)"]
    at = [ask.index(part) for part in order]
    assert at == sorted(at)
    # No fixed wait before an Automation ask: Harbor waits until the app it started
    # can be asked about, and says so when it never could.
    assert "1_500_000_000" not in request
    for case, end, targets in (("case .mail:", "case .messages:", "Self.automationTargets"),
                               ("case .messages:", "case .fullDiskAccess:", "Self.messagesAutomationTargets")):
        body = request[request.index(case):request.index(end)]
        order = [f"if !launched.isEmpty {{ await Self.waitUntilReached({targets}) }}", "(ask: true)",
                 f"await noteReach(item, {targets})", "Self.quitAfterAsking(launched)"]
        at = [body.index(part) for part in order]
        assert at == sorted(at), case
    # After a yes Harbor leaves the Mail it opened running: the grant's first read
    # scripts Mail, and found it closed. Messages is only sent through, so it closes.
    mail = request[request.index("case .mail:"):request.index("case .messages:")]
    keep = "launched.removeAll { Self.staysOpenAfterAsking($0.bundleIdentifier, item: item, answer: answer) }"
    assert "let answer = await Self.automationState(ask: true)" in mail
    assert mail.index(keep) < mail.index("Self.quitAfterAsking(launched)")
    assert "staysOpenAfterAsking" not in request[request.index("case .messages:"):request.index("case .fullDiskAccess:")]
    # Waiting and the after-check never show a question themselves.
    for helper in ("private static func waitUntilReached(_ targets: [String]) async",
                   "private func noteReach(_ item: Item, _ targets: [String]) async"):
        body = _body(setup, helper)
        assert "ask: false" in body and "ask: true" not in body
    assert "notReached.remove(item)" in request
    refresh = _body(setup, "func refresh() async")
    assert "notReached = notReached.filter { !Self.isDecided(next[$0] ?? .checking) }" in refresh
    row = _body(setup, "private func permissionRow(")
    assert "FirstRunPermissions.rowNote(" in row and "permissions.notReached.contains(item)" in row
    notch = _sources()["NotchPermissionsView.swift"]
    assert "notReached: access.notReached.contains(item)" in notch


def test_readers_post_again_when_the_service_comes_up():
    """2026-10-29 fresh-install test: Reminders, allowed in setup, was missing after
    macOS's Quit & Reopen for Full Disk Access. The service keeps each source's last
    sync in memory only, and the readers' launch-time posts went out before the cold
    service listened; the reachability handler refreshed Today without re-posting."""
    app = _sources()["AppDelegate.swift"]
    handler = app[app.index("backend.onReachabilityChange = {"):]
    up = _body(handler, "if up")
    assert "self.resyncAllReaders()" in up
    assert up.index("self.resyncAllReaders()") < up.index("await self.todayModel.refresh()")
    # And Today looks again once the posts have landed.
    assert up.count("await self.todayModel.refresh()") == 2
    assert "NativeSyncPace.reachableRefreshDelay" in up
    resync = _body(app, "private func resyncAllReaders()")
    assert "Self.resyncedWhenReachable" in resync and "resyncReaders(after: item)" in resync
    # Reading only: no reader asks macOS for anything (test_prompts_only_follow_a_click).
    assert not PROMPTING.search(resync)


def test_notch_and_windows_wait_for_the_model_during_setup():
    """dev8: until the model has arrived, a click on the notch, the menu bar icon,
    a shortcut or a Harbor window route brings setup forward and says why."""
    app = _sources()["AppDelegate.swift"]
    hold = _body(app, "private func holdUntilModelReady() -> Bool")
    assert "guard modelGateHolds else { return false }" in hold
    assert "bringSetupForward()" in hold and ".harborHeldUntilModelReady" in hold
    gate = _body(app, "private var modelGateHolds: Bool")
    assert "FirstRunSetup.gatesUse(" in gate and "canAnswer: setupCanAnswer" in gate
    # A Mac that can never get a model is let in (the notch says it isn't set up).
    assert "brain: setupModel.status.map { FirstRunBrain.from(status: $0" in gate
    expand = _body(app, "private func expand()")
    assert expand.index("if holdUntilModelReady() { return }") < expand.index("requestPresentation(.chat)")
    assert "if holdUntilModelReady() { return }" in _body(app, "private func askByVoice()")
    assert "!modelGateHolds" in _body(app, "private var canHoverOpen: Bool")
    route = _body(app, "private func open(_ route: HarborRoute)")
    assert "case .settings, .setup: break" in route
    assert route.index("if holdUntilModelReady() { return }") < route.index("harborWindow.show")
    setup = _sources()["FirstRunSetupView.swift"]
    footer = _body(setup, "private var footer: some View")
    tour = footer[footer.index("case .tour:"):]
    assert tour.index("if setup.status?.canAnswer == true {") < tour.index('Button("Done — open Harbor")')
    assert 'Button("Close for now")' in tour and "closeForNow()" in tour


def test_open_at_login_sits_with_the_permissions():
    """dev8: the switch moved from How to use to the Permissions step (and the notch's Settings › General)."""
    sources = _sources()
    setup = sources["FirstRunSetupView.swift"]
    assert "launchAtLoginRow" in _body(setup, "private var permissionsStep: some View")
    assert "launchAtLoginRow" not in _body(setup, "private var tourStep: some View")
    settings = sources["NotchSettings/NotchSettingsGeneral.swift"]
    row = _body(settings, "private var launchAtLoginRow: some View")
    assert 'NotchSettingsRow("Open Harbor when you log in"' in row
    assert "launchAtLogin.set($0)" in row and "LaunchAtLogin.isOn(launchAtLogin.status)" in row
    # Opt-in: only that switch adds Harbor to Login Items.
    assert sum(text.count("launchAtLogin.set(") for text in sources.values()) == 2


def test_how_to_use_starts_with_the_download():
    setup = _sources()["FirstRunSetupView.swift"]
    tour = _body(setup, "private var tourStep: some View")
    assert tour.lstrip("{ \n").split("\n", 1)[1].lstrip().startswith("// The download first") or \
        tour.index("tourDownload") < tour.index("OnboardingHeading(")
    # 2026-12-18: the extras sit behind More about Harbor (moreAboutHarbor), after the download.
    assert tour.index("tourDownload") < tour.index("moreAboutHarbor")
    download = _body(setup, "@ViewBuilder private var tourDownload: some View")
    assert "FirstRunBrain.progressLine(" in download and "speedText" in download


def test_move_to_applications_only_on_a_click():
    """dev8: offered at the top of launch; nothing moves or is removed without the
    person's click, an existing Harbor goes to the Trash, and no password is asked."""
    sources = _sources()
    move = sources["MoveToApplications.swift"]
    offer = _body(move, "static func offerIfNeeded(")
    assert offer.index("ask.runModal()") < offer.index("try move(from:")
    assert "guard answer == .alertFirstButtonReturn" in offer
    assert offer.index("replace.runModal()") < offer.index("try move(from:")
    body = _body(move, "static func move(from bundle: URL, original: URL?, target: URL = URL(fileURLWithPath: destination)) throws")
    # The person's things only ever go to the Trash; removeItem is for Harbor's own staging copy.
    assert "trashItem(at: target" in body and "trashItem(at: original" in body
    assert body.count("removeItem(") == 1 and "removeItem(at: staging)" in body
    # A copy that stops part-way is cleaned up too (Release Auditor, 6c3d68d4).
    assert body.index("do {") < body.index("try fm.copyItem(at: bundle, to: staging)")
    assert "MoveFailure(underlying: error, oldHarborTrashed: oldTrashed)" in body
    assert body.index("moveItem(at: staging, to: target)") < body.index("trashItem(at: original")
    for forbidden in ("with administrator privileges", "AuthorizationExecuteWithPrivileges", "sudo "):
        assert forbidden not in move, forbidden
    app = sources["AppDelegate.swift"]
    launch = _body(app, "private func launch()")
    assert launch.index("MoveToApplications.offerIfNeeded()") < launch.index("HarborReset.readMarker()")
    # Only a real download: a quarantine mark, never a preview build (Release Auditor, 6c3d68d4).
    offer_call = offer[offer.index("guard offers("):offer.index("else { return .stayed }")]
    assert "quarantined: isQuarantined(bundle)" in offer_call and '"HarborPreviewBuild"' in offer_call


def test_waiting_out_the_download_keeps_people_close():
    """dev8 item 6 (the user's pick): a ring and words on the menu bar icon, a sample
    tour on How to use, and "Harbor is ready" even with setup left behind another app."""
    sources = _sources()
    app = sources["AppDelegate.swift"]
    status = _body(app, "private func updateMenuBarStatus()")
    assert "FirstRunSetup.menuBarProgress(" in status and "Self.menubarOrb(progress: progress)" in status
    assert "FirstRunSetup.menuBarProgressTitle" in status
    watch = _body(app, "private func watchSetupReadiness()")
    assert "harborFrontmost: NSApp.isActive" in watch and "onPermissions: onPermissions" in watch
    tour = _body(sources["FirstRunSetupView.swift"], "private var tourStep: some View")
    # 0.2.2: how to use first; the sample tour waits until after the steps.
    # 2026-12-18: the sample tour is one click away, behind More about Harbor.
    assert tour.index("tourDownload") < tour.index("Self.howToSteps(") and "OnboardingTourView()" not in tour
    more = _body(sources["FirstRunSetupView.swift"], "private var moreAboutHarbor: some View")
    assert more.index("Self.helpsYourDay") < more.index("OnboardingTourView()")
    sample = sources["OnboardingTour.swift"]
    mockups = sources["OnboardingMockups.swift"]
    # Sample cards only: nothing reads data, asks the service, or acts.
    for text in (sample, mockups):
        for call in ("HarborClient", "URLSession", "NotificationCenter", "NSWorkspace", "UserDefaults"):
            assert call not in text, call
    assert 'OnboardingPill(text: "Example")' in sample
    # Each mockup sits in a frame that carries its own mark and takes no clicks (Release Auditor, 98bba9ab).
    frame = mockups[mockups.index("struct OnboardingNotchFrame"):]
    assert "OnboardingTour.cardMark" in frame and ".allowsHitTesting(false)" in frame
    assert "polling: setupModel.isShown" in status


def test_first_brief_is_owed_once_permissions_are_behind():
    """The user wants the Brief waiting when Harbor first opens: owed from the step after
    Permissions and on Close for now, so the readiness watch asks for it at once."""
    app = _sources()["AppDelegate.swift"]
    assert "FirstRunSetup.owesFirstBrief(after: step)" in app
    close = app[app.index("closeForNow: { [weak self] in"):]
    close = close[:close.index("}))")]
    assert close.index("self?.oweFirstBrief()") < close.index("self?.firstRunWindow?.close()")


def test_setup_can_be_changed_from_the_menu_for_two_days_and_the_notch_always():
    """The user's dev8 ask: Change Setup… in the menu bar's menu, time-limited to two
    days after setup; a Setup entry in the notch's settings with no limit."""
    sources = _sources()
    app = sources["AppDelegate.swift"]
    toggle = _body(app, "@objc private func toggle()")
    assert "changeSetupMenuItem?.isHidden = !FirstRunSetup.offersChangeSetup(" in toggle
    assert "forKey: FirstRunSetup.doneAtKey" in toggle
    closed = _body(app, "private func firstRunClosed()")
    assert "defaults.set(Date(), forKey: FirstRunSetup.doneAtKey)" in closed
    # Only the first finish starts the two days.
    assert "if defaults.object(forKey: FirstRunSetup.doneAtKey) == nil" in closed
    assert "openFirstRunSetup(at: .permissions)" in _body(app, "@objc private func changeSetupFromMenu()")
    general = sources["NotchSettings/NotchSettingsGeneral.swift"]
    setup = _body(general, "private var setupRow: some View")
    assert "NotificationCenter.default.post(name: .harborOpenPermissions" in setup
    # No time limit in the notch.
    assert "doneAt" not in setup and "offersChangeSetup" not in general
    assert "offersChangeSetup" not in sources["QuickSettingsView.swift"]


def test_ask_always_asks_the_service_even_after_setup_said_no_model():
    """dev8 Auditor: setup's status freezes once its window closes, so a stale
    "no model here" (an own oMLX briefly down) must never refuse Ask. Ask always
    sends; only the service's own setup_needed answer keeps the question and
    points to setup and Settings › Models."""
    srcs = _sources()
    submit = _body(srcs["OverlayModel.swift"], "func submit()")
    assert "noModelHere" not in "".join(srcs.values())
    for stale in ("setupModel", "FirstRunBrain", ".unavailable", "setupCanAnswer"):
        assert stale not in submit
    assert "submissionState.submit(submission)" in submit
    send = srcs["AgentSend.swift"]
    assert 'case "setup_needed": return .setup' in send
    assert "choose a model in Settings › Models" in send


def test_a_yes_from_macos_counts_before_the_status_catches_up():
    """2026-11-18, the owner on 0.1.7 build 45: Allow on Reminders, the request
    answered YES, but EKEventStore.authorizationStatus still said notDetermined in
    that launch, so the row read "macOS didn't show its question". The request's own
    yes counts for the click (no second ask, no "didn't show" note). Since 2026-12-07 it no
    longer counts for the row, which reads macOS as it is (FirstRunSetupChecks)."""
    setup = _sources()["FirstRunSetupView.swift"]
    assert "static func effectiveStatus(_ raw: EKAuthorizationStatus, grantedThisLaunch: Bool)" in setup
    state = setup[setup.index("static func eventKitState("):]
    assert "eventKitState(status: eventKitStatus(entity, raw: raw), proof: nil)" in \
        state[:state.index("private static func contactsState()")]
    # The rows' own read: macOS's status, then (only while it says not decided) a store's read.
    refresh = _body(setup, "func refresh() async")
    assert "let status = Self.eventKitStatus(entity)" in refresh
    # The row keeps its last answer only while no proof read has hung (eventKitPrevious).
    assert "Self.eventKitState(status: status, proof: proofs[entity],\n" in refresh
    assert "previous: Self.eventKitPrevious(states[item], probeHung: hung))" in refresh
    # This launch's yes feeds only the stale-grant line, never the row's state.
    assert "effectiveStatus" not in refresh
    request = _body(setup, "func request(_ item: Item) async")
    assert "after = EKEventStore.authorizationStatus(for: entity)" not in request


def test_the_permission_page_stays_open_under_a_question():
    """2026-11-18, the owner: every click on a permission closed the notch. A
    question macOS asks in a dialog now leaves the page open, lowered under it,
    until the answer; System Settings pages still step aside."""
    app = _sources()["AppDelegate.swift"]
    aside = _body(app, "private func stepAside()")
    assert aside.index("if lowerForQuestion() { return }") < aside.index("switch presentation.desired")
    lower = _body(app, "private func lowerForQuestion() -> Bool")
    assert "model.permissionPage.waitsInPlace" in lower and "panel.level = .normal" in lower
    assert "questionHoldLimit" in lower
    assert "raiseAfterQuestion()" in _body(app, "private func permissionPageComesBack()")
    assert app.count("if self.levelBeforeQuestion != nil { return }") == 2
    page = _sources()["NotchPermissionPage.swift"]
    assert "var waitsInPlace: Bool { waiting?.inPlace == true }" in page


def test_brief_and_day_ask_for_what_setup_no_longer_does():
    """Setup asks for Calendar and Reminders only. Brief shows at most ONE row, "Finish setup",
    until onboarding is done and none after; it opens the notch permission page and has no
    per-source Allow button. Nothing here asks macOS: no request, no timer."""
    rows = _sources()["BriefAccessRows.swift"]
    model = rows[rows.index("final class BriefAccessRowsModel"):]
    assert "request(" not in rows and "ask: false" in model and "ask: true" not in model
    assert not PROMPTING.search(rows)
    assert "Timer" not in rows and "Task.sleep" not in rows
    # The row opens the notch permission page (the whole list) and keys off the onboarding flag.
    assert ".harborOpenPermissionPage" in _body(rows, "static func openPermissionPage()")
    assert "!FirstRunSetup.isUnfinished(flag)" in rows
    # Mounted once in each Brief layout and in Day, on the current day; no per-source rows beside it.
    brief = _sources()["NotchBriefView.swift"]
    assert brief.count("BriefAccessRowsView(") == 2 and "accessRow(" not in brief
    assert "BriefAccessRowsView(" in _sources()["NotchDayView.swift"]
    # Setup's step no longer lists Mail & Notes. Full Disk Access came back under Contacts
    # on 2026-12-07 (the owner's ask; test_full_disk_access_sits_under_contacts_and_is_probed_off_main).
    step = _body(_sources()["FirstRunSetupView.swift"], "private var permissionsStep: some View")
    assert "Mail & Notes" not in step and step.count("Full Disk Access\"") == 1


def test_day_calendar_sync_follows_its_long_lived_store():
    """Day's calendar sync waits while a new event store holds fewer calendars than its long-lived
    one (just after wake). That store is followed as CalendarReader and RemindersWriter follow theirs:
    EventKit keeps it in step with Calendar and posts .EKEventStoreChanged on it, so after a calendar
    or account is removed, or the chosen calendar deleted, a run goes through (the chosen one then
    falls back to the default calendar). It is never made again: a new store just after wake is the
    partial one.

    A run that held back is tried again when Calendar announces a change on that store
    (DayCalendarSync.retriesAfterChange), including a change heard while the run was under way
    (counted, and looked at when the run ends). A run that went through is not, so Harbor's own
    writes, which EventKit announces too, start nothing. The retry is paced as
    CalendarReader.scheduleChangeSync paces its reads (NativeSyncPace.changeDelay), and one already
    waiting is never pushed back, so a busy store can neither make a store per change nor starve it.
    Every run starts with nothing waiting, so one that stops early leaves no wait behind."""
    writer = _sources()["DayCalendarWriter.swift"]
    made = _body(writer, "private func makeReferenceStore() -> EKEventStore")
    assert "referenceStore = store" in made
    assert "forName: .EKEventStoreChanged, object: store, queue: .main" in made
    assert "self?.storeChanged()" in made
    assert "referenceStore ?? makeReferenceStore()" in _body(writer, "private func expectedLoad(")
    assert writer.count("makeReferenceStore()") == 2 and writer.count("referenceStore = ") == 1
    # A change is counted; only a held-back run is retried, and only through the paced retry.
    changed = _body(writer, "private func storeChanged()")
    assert "storeChanges += 1" in changed
    assert "DayCalendarSync.retriesAfterChange(waited: waitingForLoad, changedSinceRead: true)" in changed
    assert "scheduleRetry()" in changed and "start()" not in changed
    # Every run starts with nothing waiting; each read of the long-lived store notes the count first,
    # and the run records its hold, and any change heard since that read, when it ends.
    run = _body(writer, "private func run() async")
    assert run.lstrip("{ \n").startswith("waitingForLoad = false")
    assert len(re.findall(r"let seen = storeChanges\n\s*let \(expectedCalendars, chosenExpected\) = "
                          r"expectedLoad\(chosen: chosen\)", run)) == 2
    assert run.count("expectedLoad(") == 2 and run.count("noteHold(result, changesAtRead: seen)") == 2
    assert run.count("waitingForLoad = ") == 1 and not re.search(r"\bagain\s*=", run)
    hold = _body(writer, "private func noteHold(_ result: Result, changesAtRead seen: Int)")
    assert "waitingForLoad = result.waitedForLoad" in hold
    assert ("DayCalendarSync.retriesAfterChange(waited: result.waitedForLoad, "
            "changedSinceRead: storeChanges != seen)") in hold
    assert "scheduleRetry()" in hold and "start()" not in hold and not re.search(r"\bagain\s*=", hold)
    # Paced as CalendarReader paces its change-driven reads; a waiting retry is never pushed back.
    retry = _body(writer, "private func scheduleRetry()")
    assert retry.lstrip("{ \n").startswith("guard !retryPending else { return }")
    assert ("NativeSyncPace.changeDelay(lastSyncStartedAt: lastRetryStartedAt, "
            "now: Date().timeIntervalSince1970)") in retry
    assert "cancel" not in retry
    fire = retry[retry.index("Task.sleep("):]
    assert (fire.index("self.retryPending = false") < fire.index("guard self.waitingForLoad else { return }")
            < fire.index("self.lastRetryStartedAt = ") < fire.index("self.start()"))
    assert writer.count("lastRetryStartedAt = ") == 1 and writer.count("retryPending = true") == 1
    assert writer.count("scheduleRetry()") == 3   # its declaration, a change, a run that held back
    apply = _body(writer, "nonisolated static func apply(")
    held = apply[apply.index("guard DayCalendarSync.storeIsWhole("):apply.index("let from = ")]
    assert "waitedForLoad: true" in held and "waitedForLoad" not in apply.replace(held, "")


def test_a_stalled_download_flag_does_not_outlive_its_wait():
    """The 30 s 'can't find its files' flag belongs to one wait. A later wait for the
    same model (after Download again) gets its own 30 s, and an old timer cannot
    mark a newer wait stuck."""
    setup = _sources()["FirstRunSetupView.swift"]
    drive = _body(setup, "private func drive(_ state: FirstRunBrain)")
    # Cleared whenever the brain is anywhere but waiting for the engine.
    assert "stuckDownload = nil" in drive
    assert drive.index("stuckDownload = nil") < drive.index("guard FirstRunSetup.drivesModel(setupDone: setupDone)")
    waiting = drive[drive.index("case .waitingForEngine(let model, _):"):]
    assert "waitingSince" in waiting and "stuckDownload = model" in waiting
    assert waiting.index("timeIntervalSince(since)") < waiting.index("stuckDownload = model")
    # A new download starts a new wait.
    start = _body(setup, "private func startDownload(_ model: String)")
    assert "stuckDownload = nil" in start


def test_start_over_forgets_a_grant_noted_earlier_in_the_launch():
    """A yes noted this launch stands in for a lagging status. After Start over
    (tccutil reset) the answer is really gone, so the note must go too, or the row
    reads Allowed with no button while nothing can be read."""
    setup = _sources()["FirstRunSetupView.swift"]
    forget = _body(setup, "static func forgetGranted(_ item: Item)")
    assert "grantedThisLaunch.remove(.event)" in forget and "grantedThisLaunch.remove(.reminder)" in forget
    # One Start over for setup and the notch page: macOS's answer first, then the note.
    start_over = _body(setup, "func startOver(_ item: Item) -> Bool")
    assert start_over.index("Permissions.startOver(item)") < start_over.index("Self.forgetGranted(item)")
    assert "staleGrant.remove(item)" in start_over
    page = _sources()["NotchPermissionPage.swift"]
    assert "let reset = access.startOver(item)" in _body(page, "func startOver(_ item: Item)")


def test_fix_it_text_names_the_control_settings_really_has():
    """Settings › Privacy has a 'Mac permissions' row with Review, not a button
    called Permissions…, so no sentence shown to a person may send them there."""
    sources = _sources()
    privacy = sources["NotchSettings/NotchSettingsPrivacy.swift"]
    assert 'NotchSettingsRow("Mac permissions"' in privacy and 'pill("Review")' in privacy
    for name in ("FirstRunSetupView.swift", "Permissions.swift", "RemindersWriter.swift"):
        shown = [line for line in sources[name].splitlines()
                 if "Permissions…" in line and not line.lstrip().startswith("//")]
        assert shown == [], (name, shown)
        assert "Review next to Mac permissions" in sources[name]


def test_full_disk_access_sits_under_contacts_and_is_probed_off_main():
    """2026-12-07, the owner: "ask for full disk access ... under contacts". Only the wiring a
    native check can't reach is read here: where the row sits in setup's view and that
    refresh goes through the bounded probe. The order of Item (notch page, Settings), the
    probe's deadline, its one-at-a-time gate and the rows' status are run for real in
    tests/FirstRunSetupChecks.swift (scripts/test_first_run_setup.sh)."""
    setup = _sources()["FirstRunSetupView.swift"]
    step = _body(setup, "private var permissionsStep: some View")
    assert step.index("permissionRow(.contacts") < step.index("permissionRow(.fullDiskAccess")
    assert "OnboardingAccessPage.Row.fullDiskAccess.detail" in step
    refresh = _body(setup, "func refresh() async")
    assert "await Self.fullDiskAccessStateOffMain()" in refresh
    assert "NSApplication.didBecomeActiveNotification" in _body(setup, "func start()")
    # Privacy: the probe only opens the stores to see if macOS lets it, and never reads them.
    probe_src = _sources()["AccessProbe.swift"]
    assert "O_RDONLY" in probe_src and "read(" not in probe_src.replace("readdir(", "").replace("Reading", "")
    access = _sources()["OnboardingAccess.swift"]
    assert "Lets Harbor read Mail, Messages and Notes" in access
    perms = _sources()["Permissions.swift"]
    assert 'fullDiskAccessPane = "com.apple.settings.PrivacySecurity.extension?Privacy_AllFiles"' in perms


def test_permission_rows_show_allowed_only_from_macos_current_status():
    """2026-12-07: a row read "Allowed" from the request's own yes while macOS still said
    not decided. The behaviour is run in tests/FirstRunSetupChecks.swift with macOS stood in
    for; here only that the ask loop is the one place the yes is counted."""
    setup = _sources()["FirstRunSetupView.swift"]
    assert setup.count("effectiveStatus(") == 2  # its definition and the ask loop's one use
    assert "effectiveStatus" not in _sources()["Permissions.swift"]


def test_every_privacy_link_uses_the_current_anchor_and_falls_back():
    """0.2.2 permissions audit: every System Settings privacy link uses
    com.apple.settings.PrivacySecurity.extension, and a link macOS won't open falls back
    to the page above it instead of a button that does nothing."""
    for name, text in _sources().items():
        assert "com.apple.preference.security?" not in text, name
        assert "com.apple.preference.notifications" not in text, name
    perms = _sources()["Permissions.swift"]
    assert "if !NSWorkspace.shared.open(url) { openFallback(for: path) }" in _body(perms, "static func openSettingsPane(_ path: String)")
    mic = _body(_sources()["VoiceInput.swift"], "func openMicrophoneSettings()")
    assert "if !NSWorkspace.shared.open(url) { Permissions.openFallback(for: path) }" in mic


def test_setup_window_comes_back_after_a_macos_question_or_settings():
    """0.2.2, found live: answering macOS's Downloads-folder alert left the setup window
    behind the next app. AppDelegate watches NSWorkspace's activations and quits once, at
    launch, and SetupComesBack decides; the window is only brought forward, never reopened
    or rebuilt, and only while it is up (not minimized, not aside for the guide)."""
    app = _sources()["AppDelegate.swift"]
    assert "watchSetupComesBack()" in _body(app, "private func launch()")
    watch = _body(app, "private func watchSetupComesBack()")
    for needed in ("NSWorkspace.didActivateApplicationNotification", "NSWorkspace.didTerminateApplicationNotification",
                   "self.setupComesBack.activated(", "self.setupComesBack.terminated("):
        assert needed in watch, needed
    back = _body(app, "private func bringSetupBack(activate: Bool)")
    assert "setupWindowUp" in back and "makeKeyAndOrderFront" in back
    assert "openFirstRunSetup" not in back and "contentView" not in back
    up = _body(app, "private var setupWindowUp: Bool")
    assert "isMiniaturized" in up and "firstRunHiddenForGuide" in up
    assert "struct SetupComesBack" in _sources()["SetupComesBack.swift"]


def test_google_step_is_plainly_optional_and_names_the_mail_app():
    """0.2.2, the owner's ask: the Google step says Optional, says Mail on this Mac is
    used without it (and that it needs Mail access), and Skip weighs the same as Sign in.
    2026-12-17: said to the person it is for, someone reading Gmail in a web browser."""
    views = _sources()["OnboardingViews.swift"]
    assert 'static let optionalBadge = "Optional"' in views
    assert '"Read Gmail in a web browser? Connect it here so Harbor can see it. "' in views
    assert '"If you use the Apple Mail app, you can skip this (Harbor reads Mail once you allow it in Your apps)."' in views
    step = _body(views, "struct OnboardingGoogleStep: View")
    assert "badge: OnboardingGoogleCopy.optionalBadge" in step
    assert "OnboardingGoogleCopy.optionalLine" in step
    assert "FirstRunButtonStyle(primary:" not in step
    setup = _sources()["FirstRunSetupView.swift"]
    footer = setup[setup.index("case .google:\n                Text("):setup.index("case .knowYou:\n                // The questions")]
    assert 'Button("Skip, use Mail on this Mac")' in footer and "FirstRunButtonStyle(primary" not in footer.split("} else {")[0]
    app = _sources()["AppDelegate.swift"]
    assert "win.hidesOnDeactivate = false" in _body(app, "private func openFirstRunSetup(")
    assert "win.level" not in _body(app, "private func openFirstRunSetup(")


def test_know_you_choice_cards_are_one_height_and_continue_has_no_clipped_tip():
    """0.2.2 (owner screenshot): Tone and Length cards were uneven and centred, and
    Continue's tooltip ran off the window. FirstRunSetupChecks measures the heights."""
    view = _sources()["KnowYouView.swift"]
    row = _body(view, "struct KnowYouChoiceRow: View")
    assert "HStack(alignment: .top, spacing: 8)" in row
    assert ".frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)" in row
    assert ".fixedSize(horizontal: false, vertical: true)\n        }" in row
    assert "Each answer is saved when you continue\")" not in view


def test_how_to_use_opens_with_the_shortcut_then_the_steps():
    """0.2.2, the owner's ask: the open-Harbor shortcut at the top on a keycap (the one in
    Settings, never a literal), then How to use as steps, each saying what that part does;
    no "What Harbor is for" block before them."""
    setup = _sources()["FirstRunSetupView.swift"]
    tour = _body(setup, "private var tourStep: some View")
    assert tour.index("tourDownload") < tour.index("openHarborHeader") < tour.index('Text("How to use")') \
        < tour.index("Self.howToSteps(")
    # 2026-12-18: what it does beside the steps is behind More about Harbor.
    assert "ForEach(Self.helpsYourDay" in _body(setup, "private var moreAboutHarbor: some View")
    assert "What Harbor is for" not in tour and "Self.purposeLine" not in tour
    header = _body(setup, "private var openHarborHeader: some View")
    # 0.2.2: always the key in use (the person's, or the default picked at launch), with
    # the line saying why it isn't ⌥ Space, or that another app has it right now.
    assert "OnboardingKeycap(text: AskShortcut.stored().display)" in header and "if askKeyRegistered" not in header
    assert "AskShortcut.keycapNote(registered: askKeyRegistered, fallback: AskShortcutCenter.shared.fallbackNote)" in header
    app = _sources()["AppDelegate.swift"]
    launch = _body(app, "private func registerAskKeysAtLaunch()")
    assert launch.index("guard !AskShortcut.chosenByPerson(defaults)") < launch.index("AskShortcut.pickDefault(")
    assert "com.apple.symbolichotkeys" in launch and "runningApplications" in launch
    assert 'taken[candidate] = "another app"' in launch and "AskShortcut.saveAutoPicked(picked.pick, defaults)" in launch
    # Auditor notes on dd279ae: ⌥ Space is tried first on every launch (no sticky pick), and
    # the log never carries the note, which can name another app.
    assert "let chain = AskShortcut.defaultChain" in launch and "autoPicked(defaults)" not in launch
    assert 'NSLog("Harbor: the Ask key default moved past a key that was taken")' in launch
    assert "\\(note)" not in launch
    assert "defaults.bool(forKey: chosenKey)" in _sources()["AskShortcut.swift"]
    assert header.index('Text("Open Harbor")') < header.index("OnboardingKeycap(")
    assert "struct OnboardingKeycap: View" in _sources()["OnboardingViews.swift"]


def test_tour_pictures_share_one_frame_and_crossfade():
    """0.2.2 (the owner: the switching pictures "look a bit weird"): the pages used to be
    swapped with .id + a slide-in transition, so two pictures of different heights shared
    the stack mid-turn and everything below jumped. Now every page is laid out at once in
    one ZStack and only opacity changes; it turns itself on a hold, pauses on hover, and
    stops under Reduce Motion (OnboardingTour.advances). FirstRunSetupChecks measures it."""
    tour = _sources()["OnboardingTour.swift"]
    view = _body(tour, "struct OnboardingTourView: View")
    assert "EqualHeightStack {" in view and ".opacity(OnboardingTour.opacity(index, page: page, leaving: leaving))" in view
    assert ".id(page)" not in view and ".transition(" not in view
    assert ".onHover { hovering = $0 }" in view
    assert "OnboardingTour.advances(hovering: hovering, reduceMotion: reduceMotion)" in view
    assert "withAnimation(.easeInOut(duration: OnboardingTour.fade))" in view
    mocks = _sources()["OnboardingMockups.swift"]
    assert "DayWeekRow(cards: OnboardingMockups.week" in mocks
    assert "OnboardingTabStripPreview(tabs: OnboardingMockups.strip" in mocks
    assert 'Label("Details", systemImage: "chevron.right")' in mocks


def test_setup_says_the_three_things_a_first_timer_trips_on():
    """2026-12-17, the owner's ask: setup says plainly that the deadline check reads
    only the Apple Mail app, that Harbor may need to reopen after Full Disk Access
    (and offers the button there), and that the first answer can take ~20 s.
    2026-12-18: each said once, where it applies (Finish had too much on it)."""
    access = _sources()["OnboardingAccess.swift"]
    assert '"Mail means the Apple Mail app. Read Gmail in a web browser? "' in access
    assert '"Your first answer can take about 20 seconds. After that, it\'s quicker."' in access
    views = _sources()["OnboardingViews.swift"]
    assert '"Read Gmail in a web browser? Connect it here so Harbor can see it. "' in views
    setup = _sources()["FirstRunSetupView.swift"]
    page = _body(setup, "private var accessStep: some View")
    assert "OnboardingAccessPage.firstAnswerLine)" in page
    assert "SystemSettingsHint()" in page
    apps = _body(setup, "private var permissionsStep: some View")
    # Full Disk Access is on both steps, so the reopen card is too (0.2.3 audit).
    for step in (page, apps):
        assert re.search(r"if showsReopenCard \{\s*(//[^\n]*\s*)*reopenCard", step)
    shows = _body(setup, "private var showsReopenCard: Bool")
    assert "probe.reopenPromptVisible" in shows and "permissions.state(.fullDiskAccess) != .allowed" in shows
    assert "Button(ReopenPrompt.button) { probe.reopenHarbor() }" in _body(setup, "private var reopenCard: some View")
    assert "OnboardingAccessPage.appleMailOnlyShort" in apps
    note = setup[setup.index("static let fullDiskAccessRelaunchNote ="):][:300]
    assert "If macOS needs Harbor to quit and reopen, a Reopen Harbor button shows here." in note
    assert "FirstRunPermissions.fullDiskAccessRelaunchNote" in page


def test_your_apps_promises_only_what_the_policy_keeps():
    """0.2.3 audit: the step said Harbor "only reads them, and asks before it changes
    anything", but Harbor adds reminders when asked and Full access starts on. It now
    promises what still asks every time: sending a message or an email."""
    from service.safety.policy import ALWAYS_CONFIRM_CATEGORIES

    setup = _sources()["FirstRunSetupView.swift"]
    apps = _body(setup, "private var permissionsStep: some View")
    assert 'subtitle: "Turn on the ones you\'d like. Harbor asks before it sends a message or an email for you.")' in apps
    for text in _sources().values():
        assert "only reads them, and asks" not in text and "asks before it changes anything" not in text
    assert {"email_send", "messages_send"} <= ALWAYS_CONFIRM_CATEGORIES
