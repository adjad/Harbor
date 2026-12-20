"""Source checks that lock in Settings' move into the notch: every section the
switcher offers is built and has its own file, every setting the Settings window
had is still somewhere in the notch's sections, the sections use only controls a
non-activating panel can show (no alerts, sheets, popup menus or system steppers),
nothing in the app still reaches for the deleted window views, and the cloud API
key is typed into a secure field and never printed. Reads source only; no app,
service or network."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app/Sources/HarborApp"
SECTIONS = APP / "NotchSettings"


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


def _section_sources() -> dict[str, str]:
    return {p.name: p.read_text() for p in sorted(SECTIONS.glob("*.swift"))}


def _all_settings_text() -> str:
    return "\n".join(_section_sources().values()) + "\n" + _read("EngineSettingsView.swift")


def _cases() -> list[str]:
    enum = _body(_read("QuickSettingsText.swift"), "enum QuickSettingsSection: String, CaseIterable, Identifiable")
    line = re.search(r"^\s*case ([a-z, ]+)$", enum, re.M).group(1)
    return [name.strip() for name in line.split(",")]


def test_every_section_is_built_and_has_its_own_file():
    cases = _cases()
    assert cases == ["general", "brief", "models", "phone", "apps", "privacy", "advanced"]
    switch = _body(_read("QuickSettingsView.swift"), "@ViewBuilder private var sectionBody: some View")
    handled = re.findall(r"case \.(\w+):\s*\n\s*(NotchSettings\w+)\(", switch)
    assert [case for case, _ in handled] == cases, handled
    assert "default:" not in switch
    for case, view in handled:
        assert view == "NotchSettings" + case.capitalize(), (case, view)
        source = SECTIONS / f"{view}.swift"
        assert source.exists(), source
        assert f"struct {view}: View" in source.read_text(), view
    # Each section has a title, says what it holds, and sits in one of the switcher's rows.
    text = _read("QuickSettingsText.swift")
    enum = _body(text, "enum QuickSettingsSection: String, CaseIterable, Identifiable")
    for case in cases:
        assert enum.count(f"case .{case}: return ") == 2, case
    rows = re.findall(r"static let (?:first|second)Row: \[QuickSettingsSection\] = \[([^\]]+)\]", text)
    assert [name.strip(" .") for row in rows for name in row.split(",")] == cases


# The rows the Settings window had, by the title each carries in the notch.
ROW_TITLES = [
    "Open Harbor when you log in", "Text size",
    "Daily summary", "Brief updates",
    "Read answers aloud", "Speaking rate",
    "Gemini handles everything", "Super Model", "API key", "Context window", "Test Tool Calling",
    "Save power", "Save memory", "Auto-unload idle models", "Model memory",
    "Disconnect & erase…",
    "Full access", "Browser history", "Contacts", "Read new attachments in the background",
    "Learn my routines", "Learn from my use", "Mac permissions",
    "Reply details", "Human-sounding replies", "Mark mail drafted by Harbor", "Chat debug log",
    # Models › Advanced, from the window's Settings › Models › Advanced.
    "Model folders", "Add a folder", "Use the usual folders", "Show in Finder", "Remove",
    "Sampling", "Temperature", "Top-p", "Top-k", "Save sampling", "Use model defaults",
    "GPU power limits", "On battery", "Background", "Save limits",
]


def test_every_setting_the_window_had_is_in_a_notch_section():
    text = _all_settings_text()
    for title in ROW_TITLES:
        assert f'"{title}"' in text, title
    # Standing rules and acting for you carry their models' own titles.
    privacy = _section_sources()["NotchSettingsPrivacy.swift"]
    assert "NotchSettingsRow(StandingRule.title" in privacy
    assert "NotchSettingsRow(ActForMe.title" in privacy
    sources = _section_sources()["NotchSettingsPrivacySources.swift"]
    assert "NotchSettingsRow(MailFactsText.title" in sources and '"Mail suggestions"' in sources
    assert 'static let writingStyleTitle = "Write reply drafts in my style"' in sources
    # The engine choice, the Local app and Cloud pages and the setup guide are Models pages.
    models = _section_sources()["NotchSettingsModels.swift"]
    assert "EngineSettingsView(" in models
    for page in ("NotchSettingsLocalApp(", "NotchSettingsCloud(", "NotchModelsSetupPage(",
                 "NotchSettingsModelsAdvanced("):
        assert page in models, page
    page_enum = _body(_read("QuickSettingsText.swift"), "enum NotchModelsPage: String, CaseIterable")
    assert 'case overview = "assignments"' in page_enum and "case local, cloud, setup, advanced" in page_enum


def test_models_advanced_is_a_page_of_the_models_section():
    """The window's Settings › Models › Advanced lives on as a Models page, reached from
    the Connections card, with the window view and its folder picker gone."""
    models = _section_sources()["NotchSettingsModels.swift"]
    switch = _body(models, "switch shown")
    assert re.search(r"case \.advanced:\s*\n\s*NotchSettingsChrome\.backButton\(\"Models\"\) \{ page = \.overview \}"
                     r"\s*\n\s*NotchSettingsModelsAdvanced\(settings: settings, refreshes: refreshes,", switch)
    connections = models[models.index('NotchSettingsChrome.groupTitle("Connections")'):]
    assert re.search(r'connectionRow\("Advanced",[^{]*\{ page = \.advanced \}', connections)
    # The Open pill says which page it opens.
    assert '.accessibilityLabel("Open \\(title)")' in models
    page = _section_sources()["NotchSettingsModelsAdvanced.swift"]
    assert "struct NotchSettingsModelsAdvanced: View" in page
    assert "init(settings: SettingsLoader, refreshes: Bool," in page
    # Nothing is read until the page is on screen for real, and an unknown is never a value.
    task = page[page.index(".task {"):]
    assert task.index("guard refreshes else { return }") < task.index("await advanced.refresh()")
    assert '"Checking…" : "Not confirmed"' in page and 'pill("Check")' in page
    assert ".disabled(advanced.busy)" in page and '"Saving · waiting for confirmation…"' in page
    assert "NotchSettingsChrome.note(problem, tone: .bad)" in page
    # Folders are typed (the panel can't show the system picker) and keep the old checks.
    for call in ("advanced.addFolder(", "advanced.changeModelFolder(", "advanced.removeFolder(",
                 "advanced.useUsualFolders()", "activateFileViewerSelecting("):
        assert call in page, call
    for call in ("AdvancedSettingsRules.temperature(", "AdvancedSettingsRules.topP(", "AdvancedSettingsRules.topK(",
                 "advanced.saveSampling()", "advanced.resetSampling()", "advanced.saveGPU()"):
        assert call in page, call
    # The window view is gone, and nothing in the app opens a folder panel.
    model = _read("AdvancedSettingsView.swift")
    assert "final class AdvancedSettingsModel: ObservableObject" in model
    for path in sorted(APP.rglob("*.swift")):
        text = path.read_text()
        assert not re.search(r"\bstruct AdvancedSettingsView\b|\bAdvancedSettingsView\(", text), path
    for name, text in _section_sources().items():
        assert "NSOpenPanel" not in text, name
    assert "NSOpenPanel" not in model
    # The Models section says what it holds.
    assert "the model for each kind of work, Save power, Save memory" in _read("QuickSettingsText.swift")
    assert "model folders and GPU power limits" in _read("QuickSettingsText.swift")


def test_sampling_sits_under_advanced_and_power_on_the_models_page():
    """Sampling waits under Advanced › Models and memory; the Models page leads with the
    model for each kind of work, then Save power and Save memory. Sampling still reads
    and saves through the same model and rules."""
    models = _section_sources()["NotchSettingsModels.swift"]
    overview = models[models.index("@ViewBuilder private var overview: some View"):]
    assert "NotchSettingsSampling(" not in overview
    assert overview.index('groupTitle("A model for each kind of work")') \
        < overview.index("NotchSettingsPower(model: model, settings: settings, refreshes: refreshes,") \
        < overview.index('groupTitle("Connections")')
    advanced_section = _section_sources()["NotchSettingsAdvanced.swift"]
    group = _body(advanced_section, "@ViewBuilder private func groupBody(")
    models_group = group[group.index("case .models:"):group.index("case .privacy:")]
    assert "NotchSettingsChrome.card { NotchSettingsSampling(refreshes: refreshes) }" in models_group
    assert "part: .more" in models_group
    page = _section_sources()["NotchSettingsModelsAdvanced.swift"]
    advanced = _body(page, "struct NotchSettingsModelsAdvanced: View")
    sampling = _body(page, "struct NotchSettingsSampling: View")
    assert "saveSampling" not in advanced and 'groupTitle("Sampling")' not in advanced
    for call in ("advanced.saveSampling()", "advanced.resetSampling()", "AdvancedSettingsRules.temperature("):
        assert call in sampling, call
    task = sampling[sampling.index(".task {"):]
    assert task.index("guard refreshes else { return }") < task.index("await advanced.refresh()")
    assert '"Checking…" : "Not confirmed"' in sampling


def test_five_sections_lead_with_the_everyday_settings_and_the_rest_waits_under_advanced():
    """General carries Voice; Privacy carries Google accounts and leads with what Harbor may
    do; Advanced is a list of groups that start closed and holds everything else."""
    general = _section_sources()["NotchSettingsGeneral.swift"]
    body = _body(general, "var body: some View")
    assert body.index("launchAtLoginRow") < body.index("textSizeRow") < body.index("NotchSettingsVoice(") \
        < body.index('groupTitle("Tabs")')
    assert "setupRow" not in body and "memoryRow" not in body
    privacy = _section_sources()["NotchSettingsPrivacy.swift"]
    main = privacy[privacy.index("case .main:"):privacy.index("case .more:")]
    assert main.index("fullAccessRow") < main.index("actForMeRow") < main.index("NotchSettingsGoogle(") \
        < main.index("macPermissionsRows")
    for hidden in ("standingRulesRows", "NotchSettingsPrivacySources(", "learningRows", "useLogRows", "NotchSettingsVault("):
        assert hidden not in main, hidden
    advanced = _section_sources()["NotchSettingsAdvanced.swift"]
    assert "_open = State(initialValue: preset.advancedOpen)" in advanced
    assert "var advancedOpen: Set<NotchAdvancedGroup> = []" in _read("QuickSettingsView.swift")
    group = _body(advanced, "@ViewBuilder private func groupBody(")
    for needle in ("NotchSettingsPrivacy(model: model, settings: settings, refreshes: refreshes, preset: preset, part: .more)",
                   "NotchSettingsSetupLinks()", "replyDetailsRow", "humanizerRow", "mailHistoryRow",
                   "debugLogRow", "reportProblemRow", "resetRow"):
        assert needle in group, needle
    # A section saved or linked before the merge lands where its settings went.
    text = _read("QuickSettingsText.swift")
    assert '["voice": .general, "power": .models, "google": .privacy]' in text


def test_a_change_that_needs_a_restart_offers_one_in_place():
    """Each "Restart Harbor to …" note has Restart now beside it, which restarts the service
    and reads again until the change is in force; none is a bare warning any more."""
    kit = _section_sources()["NotchSettingsKit.swift"]
    note = _body(kit, "@ViewBuilder static func restartNote(")
    assert 'pill("Restart now", primary: true, action: restart)' in note
    restart = _body(kit, "enum HarborServiceRestart")
    assert "NotificationCenter.default.post(name: .harborRestartBackend, object: nil)" in restart
    assert "if await applied() { return true }" in restart and "Date() < deadline" in restart
    engine = _read("EngineSettingsView.swift")
    page = _section_sources()["NotchSettingsModelsAdvanced.swift"]
    for text, needle, check in ((engine, '"Restart Harbor to apply"', "!$0.restartRequired"),
                                (page, '"Restart Harbor to use the new folders."', "!$0.restartRequired")):
        assert f"NotchSettingsChrome.restartNote({needle}" in text
        assert f'note({needle}' not in text
        assert check in _body(text, "private func restartNow()")


# Controls a non-activating panel can't show well, or that the notch replaced with
# chips, in-row questions and its own stepper and switch. A long list of choices is the
# kit's one dropdown (a Menu, which the notch holds open while it tracks, as Ask's chat
# switcher does), never a system Picker.
BANNED = [".alert(", ".sheet(", "Picker(", "Menu(", "Stepper(", "Slider(", ".toggleStyle(.switch)",
          "NSAlert", ".confirmationDialog(", ".popover("]


def test_the_sections_use_no_alert_sheet_menu_or_system_control():
    files = dict(_section_sources())
    files["QuickSettingsView.swift"] = _read("QuickSettingsView.swift")
    files["EngineSettingsView.swift"] = _read("EngineSettingsView.swift")
    for name, text in files.items():
        for line in text.splitlines():
            code = line.split("//", 1)[0]
            # NotchSwitch tells VoiceOver it is a switch; that system toggle is never drawn.
            if ".accessibilityRepresentation" in code:
                continue
            for banned in BANNED:
                assert not re.search(r"(?<![\w])" + re.escape(banned), code), f"{name}: {banned}: {line.strip()}"
    # The only menu is the kit's dropdown.
    for name, text in files.items():
        menus = len(re.findall(r"(?<![\w])Menu \{", text))
        assert menus == (1 if name == "NotchSettingsKit.swift" else 0), name
    kit = _section_sources()["NotchSettingsKit.swift"]
    assert "Menu {" in _body(kit, "static func dropdown(")
    # Questions are asked in place, through the kit's one confirm row.
    kit = _section_sources()["NotchSettingsKit.swift"]
    assert "static func confirm(_ title: String, message: String, confirmTitle: String, destructive: Bool = false," in kit


DELETED = [
    r"\bstruct SettingsView\b", r"\bSettingsView\(", r"\bSettingsView\.", r"\bSettingsHomeView\b",
    r"\bSettingsSetupPane\b", r"\bshowSettings\(\)", r"\bGoogleSettingsPane\(", r"\bstruct GoogleSettingsPane\b",
    r"\bMailMemorySettingsRow\b", r"\bWritingStyleSettingsRow\b", r"\bActForMeSettingsRow\b",
    r"\bDayCalendarSettingsRow\b", r"\bReadAloudVoiceSettings\b", r"\bNotchConnectGoogle\b",
    r"ThemePalette\.harborWindow\b", r"static let harborWindow\b", r"navigation\.section = \.settings",
    r"\bdebugLogPrivacyLine\b",
]


def test_nothing_in_the_app_reaches_for_the_deleted_window_views():
    assert not (APP / "SettingsView.swift").exists()
    for path in sorted(APP.rglob("*.swift")):
        text = path.read_text()
        for pattern in DELETED:
            assert not re.search(pattern, text), f"{path.relative_to(APP)}: {pattern}"
    window = _read("HarborWindow.swift")
    section = re.search(r"enum Section: Equatable \{ case ([a-z, ]+) \}", window).group(1)
    assert "settings" not in section.split(", "), section


def test_the_cloud_api_key_is_secure_and_never_printed():
    connections = _section_sources()["NotchSettingsModelConnections.swift"]
    field = connections[connections.index('NotchSettingsRow("API key"'):]
    field = field[:field.index("NotchSettingsChrome.hairline")]
    assert "text: $settings.cloudAPIKey" in field and "secure: true" in field
    kit = _section_sources()["NotchSettingsKit.swift"]
    secure = _body(kit, "static func field(_ placeholder: String, text: Binding<String>, label: String,")
    assert "if secure {\n                SecureField(placeholder, text: text)" in secure
    # The Google client secret is typed the same way.
    google = _section_sources()["NotchSettingsGoogle.swift"]
    assert re.search(r"text: \$google\.clientSecret, label: \"Client secret\", width: nil, secure: true\)", google)
    # The key is only ever bound to that field, and nothing in the sections logs.
    for name, text in _section_sources().items():
        uses = re.findall(r".*cloudAPIKey.*", text)
        assert all("text: $settings.cloudAPIKey" in use for use in uses), (name, uses)
        for logger in ("print(", "NSLog(", "os_log(", "Logger(", "debugPrint(", "dump("):
            assert logger not in text, (name, logger)
    loader = _read("SettingsLoader.swift")
    for line in loader.splitlines():
        if re.search(r"\b(print|NSLog|os_log|debugPrint|dump)\(", line):
            assert "cloudAPIKey" not in line and "requestedKey" not in line, line


def test_act_for_me_says_its_actions_briefly_and_shows_three_recent():
    """Under the switch: the service's short line for each action (the full lines stay in
    the row's help and the yes), and only the three latest things Harbor did."""
    privacy = _section_sources()["NotchSettingsPrivacy.swift"]
    details = _body(privacy, "@ViewBuilder private func actForMeDetails(")
    assert "state.doesShort : state.agreedShort" in details and "state.newShort.joined" in details
    assert "state.does " not in details and "state.new.joined" not in details
    assert "state.recent.prefix(Self.latelyShown)" in details
    assert "static let latelyShown = 3" in privacy
    model = _read("ActForMe.swift")
    for key, full in (("does_short", "does"), ("agreed_short", "agreed"), ("new_short", "new")):
        assert f'short("{key}", {full})' in model, key
    # An older service without short lines, or a mismatched list, falls back to the full ones.
    assert "return lines.count == full.count ? lines : full" in model


def _swift_string(text: str, declaration: str) -> str:
    """The value of a `static let` built from string literals joined with `+`."""
    lines = text[text.index(declaration):].splitlines()
    kept = [lines[0]]
    for line in lines[1:]:
        if not line.lstrip().startswith("+ "):
            break
        kept.append(line)
    return "".join(re.findall(r'"((?:[^"\\]|\\.)*)"', "\n".join(kept)))


def test_the_free_gemini_key_sentence_is_the_same_in_study_and_settings():
    # Study.swift is compiled on its own, so it keeps a literal copy: word for word.
    settings = _swift_string(_section_sources()["CloudConsent.swift"], "static let freeTier =")
    study = _swift_string(_read("Study.swift"), "static let geminiFreeKey =")
    assert settings == study
    assert "outside the EEA, Switzerland and the UK" in settings


def test_cloud_kinds_already_on_are_asked_about_when_the_page_opens():
    cloud = _section_sources()["NotchSettingsModelConnections.swift"]
    ask = _body(cloud, "private func askAboutExisting()")
    assert "settings.cloudConnected" in ask and "CloudConsent.missing(" in ask
    assert ".onAppear(perform: askAboutExisting)" in cloud
    assert "existing: true" in cloud and "turnOffExisting(kinds)" in cloud
    off = _body(cloud, "private func turnOffExisting(_ kinds: [String])")
    assert "settings.switchOffCloudKinds(kinds)" in off and "connectCloud()" not in off
    consent = _section_sources()["CloudConsent.swift"]
    assert "Harbor Research also uses it unless " in consent and "Research has its own model" in consent


def test_cloud_kinds_already_on_are_asked_about_when_harbor_starts():
    """Someone upgrading with a cloud kind already on is asked once the service is up, not
    only when Settings > Models is next opened; no is a plain switch-off of the saved settings."""
    delegate = _read("AppDelegate.swift")
    up = delegate[delegate.index("backend.onReachabilityChange = "):][:2000]
    assert "if up {" in up and up.index("if up {") < up.index("self.askAboutCloudKindsAlreadyOn()")
    assert up.index("self.askAboutCloudKindsAlreadyOn()") < up.index("self.resyncAllReaders()")   # before the block's return
    ask = _body(delegate, "private func askAboutCloudKindsAlreadyOn()")
    assert "await self.settingsLoader.refreshCloud()" in ask and "CloudConsent.missing(" in ask
    assert "settings.cloudConnected" in ask and "!self.settingsLoader.cloudStateUnknown" in ask
    # A window like any other, with no default answer; never an app-modal alert.
    assert "NonModalAlert(" in ask and "runModal(" not in ask and "NSAlert()" not in ask
    assert 'buttonTitle: "Keep Sending"' in ask and 'off: "Switch Off"' in ask
    # The yes is recorded by the first button (Keep Sending) only, never by Switch Off.
    switch_off = ask[ask.index("other: ("):ask.index("\n            ) { [weak self] in")]
    keep = ask[ask.index("\n            ) { [weak self] in"):]
    assert "CloudConsent.record(" not in switch_off and ask.count("CloudConsent.record(") == 1
    assert "CloudConsent.record(kinds, provider: provider)" in keep
    assert 'place: "in Settings \\u{203A} Models"' in ask
    assert '!settings.cloudRoles.contains("everything")' in ask
    off = _body(delegate, "private func switchOffCloudKinds(")
    assert "await self.settingsLoader.switchOffCloudKinds(kinds, baseURL: baseURL)" in off
    assert "CloudConsent.record(" not in off and "connectCloud()" not in off
    # A switch-off that didn't take is said, and asked about again.
    assert "self.cloudConsentChecked = false" in off and "couldn't switch that off" in off
    # The saved values go back with the kinds removed: never the page's fields or a typed key.
    save = _body(_read("SettingsLoader.swift"),
                 "func switchOffCloudKinds(_ kinds: [String], baseURL: String? = nil) async -> Bool")
    assert 'request("GET", path: "inference/cloud")' in save and 'request("POST", path: "inference/cloud", body: body)' in save
    for field in ("cloudAPIKey", "cloudModelID", "cloudContextWindow", "selectedPreset", "CloudCredentialStore.save"):
        assert field not in save, field
    assert '!roles.contains("everything")' in save and "PendingCloudCredential.load() == nil" in save
    assert save.index("await refreshCloud()") > save.index('request("POST"')
    assert "savedCloudRoles.isDisjoint(with: off)" in save and '"only_off": true' in save
    # Checked again after the GET, right before the save starts.
    assert save.count("!cloudSaving") == 2 and save.rindex("!cloudSaving") < save.index("cloudSaving = true")
    alert = _read("NonModalAlert.swift")
    assert 'keyEquivalent = ""' in alert and "#selector(closeOther)" in alert
    consent = _section_sources()["CloudConsent.swift"]
    assert 'off: String = "Cancel"' in consent and "\\(off) switches it off and saves." in consent


def test_the_launch_cloud_question_looks_again_when_it_could_not_be_decided():
    """A cloud save in flight, or saved settings that couldn't be read, when the service came
    up used to put the question off until the next service-up, which can be the next launch.
    Harbor now looks again a few times in the same launch, and only while the service is up."""
    delegate = _read("AppDelegate.swift")
    ask = _body(delegate, "private func askAboutCloudKindsAlreadyOn()")
    loop = ask[ask.index("for wait in [0] + CloudConsent.lookAgainAfter {"):ask.index("guard known, let self")]
    # Neither case gives up: both go round again, after the wait.
    assert "if self.settingsLoader.cloudSaving { continue }" in loop
    assert "if !self.settingsLoader.cloudStateUnknown { known = true; break }" in loop
    assert loop.index("Task.sleep(") < loop.index("cloudSaving") < loop.index("refreshCloud()")
    # Each look stops for good once the service is down, the question was asked, or one is up.
    assert ("guard let self, self.model.serviceReachable,\n"
            "                      !self.cloudConsentChecked, self.cloudConsentNotice == nil else { return }") in loop
    # Nothing is asked, and nothing counts as asked, on settings that are still unknown.
    after = ask[ask.index("guard known, let self"):]
    assert after.startswith("guard known, let self, !self.cloudConsentChecked, self.cloudConsentNotice == nil else { return }")
    assert after.index("self.cloudConsentChecked = true") < after.index("NonModalAlert(")
    assert ask.count("self.cloudConsentChecked = true") == 1 and "cloudConsentChecked = true" not in loop
    # One look at a time: a second service-up while one is waiting doesn't start another.
    assert "!cloudConsentLooking else { return }" in ask.split("Task {")[0]
    assert "cloudConsentLooking = true" in ask.split("Task {")[0]
    assert "defer { self?.cloudConsentLooking = false }" in ask
    # A short, bounded schedule: a handful of looks over a couple of minutes at most.
    consent = _section_sources()["CloudConsent.swift"]
    schedule = re.search(r"static let lookAgainAfter: \[Double\] = \[([^\]]*)\]", consent)
    waits = [float(n) for n in schedule.group(1).split(",")]
    assert 3 <= len(waits) <= 6 and all(w > 0 for w in waits) and waits == sorted(waits)
    assert 30 <= sum(waits) <= 120


def test_full_access_from_the_chat_window_asks_first_in_the_settings_words():
    views = _read("Chat/ChatViews.swift")
    composer = _body(views, "struct ChatComposer: View")
    assert "store.setFullAccess(true)" not in composer.split(".confirmationDialog(")[0]
    dialog = composer[composer.index(".confirmationDialog(QuickSettingsText.fullAccessConfirmTitle"):][:400]
    assert 'Button("Turn on") { store.setFullAccess(true) }' in dialog
    assert "Text(QuickSettingsText.fullAccessConfirm)" in dialog
    # Turning it off never asks.
    assert "Button { store.setFullAccess(false) }" in composer


def test_the_linked_accounts_line_points_at_privacy_not_a_google_section():
    # Google accounts are a card in Privacy; the switcher has no Google section.
    sources = _section_sources()["NotchSettingsPrivacySources.swift"]
    line = sources.split("static let linkedAccountsLine =")[1].split("static let writingStyleTitle")[0]
    assert "Google section" not in line
    assert "Settings ▸ Privacy" in line and "Google accounts" in line


def test_a_refused_model_folder_keeps_the_typed_path():
    """The path field is cleared only after the service accepted the folders."""
    model = _read("AdvancedSettingsView.swift")
    save = _body(model, "private func saveFolders(")
    assert "Task { if await save(section: .folders" in save
    assert save.index('folderPath = ""') > save.index("await save(section: .folders")
    assert "@discardableResult" in model[model.index("func save(section") - 40:model.index("func save(section")]
    assert re.search(r"func save\(section: Section, _ body: \[String: Any\]\) async -> Bool", model)


def test_a_use_log_switch_goes_back_when_nothing_was_saved_and_nothing_answers():
    """If the write fails and the re-read fails too (the service is restarting),
    the switch returns to where it was and says so, instead of keeping a value
    nothing stored."""
    loader = _read("SettingsLoader.swift")
    body = _body(loader, "func setUseLogEnabled(")
    assert "let previous = useLogEnabled" in body
    assert body.index("let previous = useLogEnabled") < body.index("useLogEnabled = on")
    # A stale "couldn't change this" must not outlive a later toggle.
    assert body.index("useLogStatus = nil") < body.index("Task {")
    failure = body.split("} else", 1)[1]
    assert "client.useLogState()" in failure
    assert "self.useLogEnabled = previous" in failure
    assert "self.useLogStatus" in failure
