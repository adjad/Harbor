"""Source checks for Settings in the notch: there is no Settings or Setup window
left to open and no Settings section in the Harbor window, every way into Settings
opens the notch's settings, the setup guide (Settings › Models › Setup guide) has
its host counted from the panel's state rather than SwiftUI's onAppear, and the
Harbor window keeps following the Mac's appearance. Reads source only; no app,
service or network."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app/Sources/HarborApp"


def _read(name: str) -> str:
    return (APP / name).read_text()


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


def test_no_settings_or_setup_window_is_built():
    app = _read("AppDelegate.swift")
    # KnowYouOffer.Moment's `setupWindowUp:` label stays; it now carries settingsSetupShown.
    assert "settingsWindow" not in app and not re.search(r"\bsetupWindow\b", app)
    assert '"Harbor Settings"' not in app and '"Harbor Setup"' not in app
    # Harbor's own window types: the Harbor window and the first-run window, plus
    # TodayWindow, which only the mounted planner checks host. QA harnesses
    # (main.swift's QA branches included) are never packaged as Harbor.app.
    built = {name for name in (p.relative_to(APP).as_posix() for p in APP.rglob("*.swift"))
             if re.search(r"\bNSWindow\(contentRect:", (APP / name).read_text())
             and not re.search(r"QA|Checks", name) and name != "main.swift"}
    assert built <= {"AppDelegate.swift", "HarborWindow.swift", "TodayView.swift"}, built


def test_every_way_into_settings_opens_the_notchs_settings():
    app = _read("AppDelegate.swift")
    assert _body(app, "@objc private func openSettings()").strip("{} \n").split() == ["showSettingsInNotch()"]
    show = _body(app, "private func showSettingsInNotch(")
    assert "model.openSettings(section: section, modelsPage: modelsPage)" in show
    # Settings no longer move the Harbor window aside: they open over it, in the notch.
    assert "stepAside" not in show and "harborWindow" not in show
    route = _body(app, "private func open(_ route: HarborRoute)")
    assert "case .settings:\n            openSettings()" in route
    # ⌘, in the app menu and the menu bar icon's Settings… both use openSettings.
    assert app.count('#selector(openSettings), keyEquivalent: ","') == 2
    # The Brief's Gmail reconnect link posts a notification AppDelegate observes,
    # never a selector string a rename could silently break; it lands on Accounts › Google.
    fix = _body(_read("NotchBriefView.swift"), "@MainActor static func open(_ action: BriefDetail.Action)")
    assert "NotificationCenter.default.post(name: .harborOpenSettings, object: nil)" in fix
    assert "sendAction" not in fix and "Selector(" not in fix
    observer = app[app.index("forName: .harborOpenSettings"):]
    obs_body = observer[:observer.index("\n        }\n")]
    assert "QuickSettingsRoute(section: .accounts, accountsPage: .google)" in obs_body
    assert "self.showSettingsInNotch(" in obs_body and "section: route.section" in obs_body
    # The notch saves the section (and Models page) asked for, tells settings already
    # on screen, shows them and expands a closed panel.
    opener = _body(_read("OverlayModel.swift"), "func openSettings(section: QuickSettingsSection? = nil")
    for step in ("section?.save()", "modelsPage?.save()", "post(name: .harborSettingsSectionChanged",
                 "showingQuickSettings = true", "if collapsed { requestExpand() }"):
        assert step in opener, step
    # Nothing builds a Settings section in the Harbor window any more: its sidebar
    # row and footer button hand off to the notch through the route.
    window = _read("HarborWindow.swift")
    assert "enum Section: Equatable { case chats, today, memory, research }" in window
    assert "func showSettings" not in window and "section = .settings" not in window
    views = _read("Chat/ChatViews.swift")
    assert not re.search(r"case \.settings\b|section == \.settings|section = \.settings", views)
    assert "SettingsView" not in views
    assert 'ChatNavRow(symbol: "gearshape", title: "Settings", action: launchers.settings)' in views
    assert "settings: { HarborRouter.shared.open(.settings) }" in app


def test_a_visible_window_is_not_reset_to_chats():
    window = _read("HarborWindow.swift")
    show = _body(window, "func show() {")
    assert show.index("guard !isOpen else { present(); return }") < show.index("showChats()")
    assert "navigation.section = .chats" in _body(window, "func showChats() {")


def test_notch_hand_offs_to_chats_switch_an_open_window_to_chats():
    # The corpus ⤢ / ⌘O / /window selects the run in the window's store, and the chat
    # menu's "All chats" asks for the list: both must land on Chats even when the
    # window is open on Settings. The Dock, ⌘1 and the menu keep .chat(nil), which
    # brings an open window forward as it is.
    app = _read("AppDelegate.swift")
    corpus = _body(app, "model.onOpenCorpus = { [weak self] in")
    assert "self.harborWindow.showChats()" in corpus and "harborWindow.show()" not in corpus
    route = _body(app, "private func open(_ route: HarborRoute)")
    assert "case .chatList:\n            harborWindow.showChats()" in route
    assert 'Button("All chats in the Harbor window") { HarborRouter.shared.open(.chatList) }' in _read("OverlayView.swift")
    # The notch Ask ⤢ passes the session id (empty for a new chat), never nil, so it
    # goes through show(sessionId:), which always selects Chats.
    assert "var onOpenChat: ((_ sessionId: String) -> Void)?" in _read("OverlayModel.swift")
    assert "navigation.section = .chats" in _body(_read("HarborWindow.swift"), "func show(sessionId: String) {")


def test_setup_guide_opens_as_settings_models_setup():
    app = _read("AppDelegate.swift")
    guide = _body(app, "@objc private func openSetupGuide()")
    assert "UserDefaults.standard.set(true, forKey: Self.setupGuideShownKey)" in guide
    assert guide.rstrip("} \n").endswith("showSettingsInNotch(section: .models, modelsPage: .setup)")
    # The first-run window still steps aside for it, once the guide is on screen,
    # and comes back when it is left.
    assert "firstRunAsideForGuide = true" in guide
    host = _body(app, "private func updateSettingsSetupHost()")
    assert "welcome.orderOut(nil)" in host and "firstRunHiddenForGuide = true" in host
    assert 'setupModel.show(in: "settings")' in host and 'setupModel.hide(from: "settings")' in host
    assert "self.openFirstRunSetup()" in host
    # Counted from the panel's state and the saved section and page, never from
    # SwiftUI's appear events.
    assert "settingsSetupOnScreen" in host and "onAppear" not in host
    on_screen = _body(app, "private var settingsSetupOnScreen: Bool")
    for part in ("!model.collapsed", "model.page == .settings",
                 "QuickSettingsSection.saved() == .models", "NotchModelsPage.saved() == .setup"):
        assert part in on_screen, part
    observers = _body(app, "private func observeSettingsSetupHost()")
    for source in ("model.$collapsed", "model.$showingQuickSettings", "model.$showingPermissions",
                   ".harborSettingsSectionChanged", "UserDefaults.didChangeNotification"):
        assert source in observers, source
    assert "observeSettingsSetupHost()" in app.replace("private func observeSettingsSetupHost()", "")


def test_know_you_waits_for_settings_setup_too():
    moment = _body(_read("AppDelegate.swift"), "private var knowYouMoment: KnowYouOffer.Moment")
    assert "setupWindowUp: settingsSetupShown" in moment


def test_know_you_offer_waits_while_the_model_gate_holds():
    # While setup holds the notch for the model, opening it brings the setup window
    # forward instead and takes the keyboard. An offer nobody asked for must not do
    # that: it waits, checked before asking the service and again with its answer,
    # so nothing opens if the gate came down on setup while the request was out.
    check = _body(_read("AppDelegate.swift"), "private func considerKnowYouOffer(after seconds: Double = 0)")
    ask = check.index("await HarborClient().profile()")
    before, after = check[:ask], check[ask:]
    assert "guard !Task.isCancelled, let self, KnowYouOffer.quiet(self.knowYouMoment), !self.modelGateHolds" in before
    opens = after.index("self.openAssistant()")
    assert "guard !self.modelGateHolds, KnowYouOffer.shouldOffer(" in after[:opens]
    # The one later offer after a skip is spent only when it is really shown.
    assert after.index("!self.modelGateHolds") < after.index("KnowYouSecondOffer.offeredKey")


def test_setup_page_hosts_the_guide_without_its_footer():
    models = _read("NotchSettings/NotchSettingsModels.swift")
    page = _body(models, "private struct NotchModelsSetupPage: View")
    assert "guide.header" in page and "guide.pageContent" in page
    assert "guide.footer" not in page and 'NotchSettingsChrome.pill("Check again")' in page
    assert '"Done"' not in page and '"Settings…"' not in page
    # In the notch the guide takes the notch's palette.
    assert "palette: ThemePalette.notch" in page
    # Theme.swift is all SetupGuideView may lean on: its colours come from the palette.
    guide = _read("SetupGuideView.swift")
    view = guide[guide.index("struct SetupGuideView: View"):]
    assert "Theme." not in view and "Color.white" not in view and "Color.black" not in view


def test_the_harbor_window_follows_the_macs_appearance():
    # Settings left the window, and with them the window's own palette; nothing the
    # Harbor window shows forces dark on it.
    assert "harborWindow" not in _read("Theme.swift")
    assert not (APP / "SettingsView.swift").exists()
    views = _read("Chat/ChatViews.swift")
    assert ".preferredColorScheme" not in views
    assert ".preferredColorScheme" not in _read("HarborWindow.swift")


def test_search_everything_left_the_window_sidebar():
    views = _read("Chat/ChatViews.swift")
    assert "Search everything" not in views and "searchEverything" not in views
    assert "searchEverything" not in _read("AppDelegate.swift")


def test_local_label_rereads_cloud_use_after_notch_settings():
    # Settings are in the non-activating notch, so no window becomes key when a
    # model changes there; the Local / Local + cloud label must re-read anyway.
    body = _body(_read("Chat/ChatViews.swift"), "var body: some View")
    assert re.search(r"publisher\(for: \.harborInferenceConfigurationChanged\)\)\s*\{[^}]*refreshCloudUse", body)
    assert re.search(r"onChange\(of: navigation\.section\)[^}]*\.chats[^}]*refreshCloudUse", body)
    for poster in ("SettingsLoader.swift", "EngineSettingsView.swift"):
        assert "post(name: .harborInferenceConfigurationChanged" in _read(poster), poster
