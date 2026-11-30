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
    assert cases == ["general", "brief", "voice", "models", "power", "google", "privacy", "advanced"]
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
    for case in cases:
        assert text.count(f"case .{case}: return ") == 2, case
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
    "Reply details", "Human-sounding replies", "Chat debug log",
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
    assert "model folders, sampling and GPU power limits" in _read("QuickSettingsText.swift")


# Controls a non-activating panel can't show well, or that the notch replaced with
# chips, in-row questions and its own stepper and switch.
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
