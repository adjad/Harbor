"""Source checks for the 0.5.0 rc3 Settings repairs: the role menus offer chat
models only and say when a pick wasn't saved (the logic itself is checked in
tests/QuickSettingsChecks.swift), Google's Disconnect & erase asks first, in its
row, and the Auto-unload row says which models it is about and when a change wasn't
saved, and the reset card's Keeps list names no retired device. The notch's
Settings › Privacy has the switch for learning facts from mail and the button that
forgets them with the kept attachment text (requests checked in
tests/MailMemoryChecks.swift). The loader is SettingsLoader.swift; the rows are in
NotchSettings/.
Save power's line is honest when the service says nothing can be capped (the
wording itself is checked in tests/QuickSettingsChecks.swift).
Reads source only; no app, service or network."""
import re
from pathlib import Path

import yaml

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


def test_role_menus_offer_chat_models_only():
    settings = _read("SettingsLoader.swift")
    models = _read("NotchSettings/NotchSettingsModels.swift")
    # Every role's menu is built by RoleModelChoices, which leaves out the
    # embedder and the reranker; no list shows the raw roster any more.
    # Two groups since 2026-11-21 (General use, Coding), both built on RoleModelChoices;
    # a dropdown each since 2026-12-02, in place of a chip per model.
    assert "let choices = settings.modelChoices(for: group)" in models
    assert "NotchSettingsChrome.dropdown(group.title, chosen: chosen, options: choices," in models
    assert "installed + roles.values" not in models
    groups = _body(_read("QuickSettingsText.swift"), "enum ModelUseGroups")
    assert "RoleModelChoices.choices(installed: installed, roles: roles, keeping: keeping)" in groups
    assert "installed + roles.values" not in settings
    choices = _body(settings, "func modelChoices(for role: String) -> [String]")
    assert "RoleModelChoices.choices(installed: installed, roles: roles, keeping: selectedModel(for: role))" in choices
    rules = _body(_read("QuickSettingsText.swift"), "enum RoleModelChoices")
    assert 'static let nonChatRoles = ["embedding", "reranker"]' in rules
    assert 'name.contains("embed")' in rules and 'name.contains("rerank")' in rules


def test_role_fallback_is_the_model_the_service_ships():
    rules = _body(_read("QuickSettingsText.swift"), "enum RoleModelChoices")
    default = re.search(r'static let bundledDefault = "([^"]+)"', rules).group(1)
    roles = yaml.safe_load((ROOT / "service/config/models.yaml").read_text())["roles"]
    for role in ("fast", "coding", "reasoning", "general"):
        assert roles[role] == default, role
        assert f'"{role}": bundledDefault' in rules, role
    # The two roles the menus leave out are still what the service calls them.
    assert {"embedding", "reranker"} <= set(roles)
    assert "Mellum" not in _read("SettingsLoader.swift") and "Mellum" not in rules
    assert "Mellum" not in _read("NotchSettings/NotchSettingsModels.swift")


def test_a_model_pick_the_service_did_not_save_goes_back_and_says_so():
    settings = _read("SettingsLoader.swift")
    save = _body(settings, "    func set(_ role: String, _ model: String)")
    assert "_ = try? await URLSession.shared.data(for: req)" not in save
    assert "(200..<300).contains(http.statusCode)" in save and 'object["ok"] as? Bool == true' in save
    assert "let previous = roles[role]" in save and "self.roles[role] = previous" in save
    assert "self.roleSaveProblem = RoleModelChoices.saveProblem" in save
    # A later pick or a refresh is never overwritten by an older failure.
    assert "if !saved, self.roles[role] == model {" in save
    # The setup test is still marked stale whatever happened.
    assert "post(name: .harborInferenceConfigurationChanged" in save
    # The group pick the notch makes goes back the same way.
    group = _body(settings, "    func setGroup(_ group: ModelUseGroups.Group, _ model: String)")
    assert "(200..<300).contains(http.statusCode)" in group and 'object["ok"] as? Bool == true' in group
    assert "if !saved, self.roles[group.primary] == model {" in group
    assert "self.roleSaveProblem = RoleModelChoices.saveProblem" in group
    assert "post(name: .harborInferenceConfigurationChanged" in group
    models = _read("NotchSettings/NotchSettingsModels.swift")
    assert "if let problem = settings.roleSaveProblem {" in models
    assert ".disabled(settings.saving)" in models


def test_google_disconnect_and_erase_asks_first():
    google = _read("NotchSettings/NotchSettingsGoogle.swift")
    # The account's button only opens the question in its row; one click erases nothing.
    block = _body(google, "@ViewBuilder private func accountBlock(_ account: GoogleStatus.Account) -> some View")
    button = block[block.index('NotchSettingsChrome.dangerPill("Disconnect & erase…")'):]
    assert _body(button, 'dangerPill("Disconnect & erase…")').strip("{} ") == "erasing = account.id"
    # The erase runs from the question's destructive button and nowhere else.
    assert google.count(".disconnect(") == 1
    question = block[block.index("if erasing == account.id {"):block.index("} else {")]
    assert "NotchSettingsChrome.confirm(" in question and "destructive: true" in question
    assert 'confirmTitle: "Erase"' in question and "\\(account.id)" in question
    confirm = _body(question, "confirm: {")
    assert "google.disconnect(account.id)" in confirm and "erasing = nil" in confirm
    assert "cancel: { erasing = nil }" in question
    for part in ("mail", "calendar events", "summaries", "to-dos", "revokes Harbor's Google access"):
        assert part in question, part
    # A question left open for an account that has gone is dropped.
    assert "if let erasing, !ids.contains(erasing) { self.erasing = nil }" in google
    # What the erase does, and how its result is reported, did not change.
    model = _read("GoogleSettingsPane.swift")
    disconnect = _body(model, "    func disconnect(_ account: String)")
    assert '"assistant/gmail/disconnect", body: ["account": account]' in disconnect
    assert "GoogleErase.note(account: account, response: response)" in disconnect


def test_auto_unload_row_says_what_it_governs_and_when_a_change_was_not_saved():
    settings = _read("SettingsLoader.swift")
    power = _read("NotchSettings/NotchSettingsPower.swift")
    text = _read("QuickSettingsText.swift")
    # The caption names the other models and sends the chat model to Save memory.
    caption = _body(text, "static func idleUnload(minutes: Double) -> String")
    assert "Smart Search" in caption and "The chat model follows Save memory instead." in caption
    row = _body(power, "@ViewBuilder private var idleUnloadRow: some View")
    assert 'NotchSettingsRow("Auto-unload idle models"' in row
    assert "Text(QuickSettingsText.idleUnload(minutes: minutes))" in row
    assert "settings.setIdleMinutes(" in row
    assert "models stay resident until you unload them" not in power
    assert "Unload a model after" not in power
    # A change the service didn't confirm goes back to the last confirmed value and says so.
    save = _body(settings, "    func setIdleMinutes(_ minutes: Double)")
    assert "client.setIdleTimeout" not in save
    assert "SettingsLoader.idleTimeoutReply(setting: minutes)" in save
    assert "self.idleMinutes = self.confirmedIdleMinutes" in save
    assert "self.idleSaveProblem = QuickSettingsText.idleUnloadSaveProblem" in save
    assert "guard generation == self.idleSaveGeneration else { return }" in save
    reply = _body(settings, "private static func idleTimeoutReply(setting minutes: Double? = nil) async -> Double?")
    assert "(200..<300).contains(http.statusCode)" in reply and "else { return nil }" in reply
    assert "if let problem = settings.idleSaveProblem {" in row
    # An unanswered read no longer shows a made-up 20 minutes.
    refresh = _body(settings, "    func refresh()")
    assert "client.idleTimeout()" not in refresh
    assert "if let idle = await SettingsLoader.idleTimeoutReply() {" in refresh


def test_learning_copy_stays_free_of_transport_for_its_standalone_check():
    # tests/test_behavior_activity_native.py compiles this stretch of SettingsLoader
    # by itself, ending at setIdleMinutes, and it must not reach the network.
    settings = _read("SettingsLoader.swift")
    start = settings.index("    var behaviorExplanation: String {")
    copy = settings[start:settings.index("    func setIdleMinutes", start)]
    assert "URLSession" not in copy and "idleTimeoutReply" not in copy
    properties = settings[settings.index("    @PublishedIfChanged var behaviorEnabled"):
                          settings.index("    @PublishedIfChanged var behaviorForgetStatus")]
    assert "idle" not in properties and "roleSaveProblem" not in properties


def test_reset_card_keeps_list_names_no_retired_device():
    reset = _read("ResetHarbor.swift")
    keeps = reset[reset.index("    static let keeps = ["):reset.index("    static let internetAccountsNote")]
    assert "Mac mini" not in keeps and "Air node" not in keeps
    assert ('"Everything outside Harbor: your own oMLX app and its cache, and the iPhone app\'s cache",'
            in keeps)
    # What the reset deletes and the accounts note are as they were.
    assert '"The model and Harbor\'s engine, so nothing downloads again",' in keeps
    assert reset.count("static let deletes = [") == 1 and 'list("Keeps", HarborReset.keeps)' in reset


def test_settings_can_switch_mail_facts_and_forget_what_harbor_learned_from_mail():
    model = _read("MailMemory.swift")
    # The switch shows what the service said, never a guess.
    refresh = _body(model, "    func refresh() async")
    assert 'update(\\.factsEnabled, (reply["facts"] as? [String: Any])?["enabled"] as? Bool)' in refresh
    switch = _body(model, "    func setFacts(_ enabled: Bool) async")
    assert '"assistant/mail_memory/facts"' in switch and 'request.httpMethod = "PUT"' in switch
    assert 'withJSONObject: ["enabled": enabled]' in switch
    forget = _body(model, "    func forgetFromMail() async -> Bool")
    assert '"assistant/mail_memory/forget_facts"' in forget and 'request.httpMethod = "POST"' in forget
    # The route refuses anything but the app's own JSON (service/mail_memory/api.py _native_only).
    assert 'request.setValue("application/json", forHTTPHeaderField: "Content-Type")' in forget
    assert 'request.httpBody = Data("{}".utf8)' in forget
    # The service's ok covers the facts alone: a reply with complete false is never "Forgotten".
    assert 'if done, body["complete"] as? Bool == false {' in forget
    assert forget.index("MailFactsText.forgotPartly(") < forget.index("factsStatus = partly ??")
    assert "return done && partly == nil" in forget
    api = (ROOT / "service/mail_memory/api.py").read_text()
    # ...and the older copies a storage move archived (service/storage/consolidate.py).
    assert '"complete": bool(attachment_erased and reading_off and style_erased and archived.ok)' in api
    for field in ('"attachment_text": "erased" if attachment_erased else "failed"',
                  '"attachment_reading": "off" if reading_off else "still on"',
                  '"writing_style": "erased" if style_erased else "failed"'):
        assert field in api, field
    assert '@router.put("/assistant/mail_memory/facts", dependencies=[Depends(_native_only)])' in api
    assert '@router.post("/assistant/mail_memory/forget_facts", dependencies=[Depends(_native_only)])' in api
    assert "attachment_store.forget_all" in api
    # This file is compiled with tests/MailMemoryChecks.swift alone: Foundation only.
    assert "harborForgetChatDebugArchive" not in model and "import SwiftUI" not in model

    view = _read("NotchSettings/NotchSettingsPrivacySources.swift")
    rows = _body(view, "@ViewBuilder private var mailFactsRows: some View")
    assert "NotchSettingsRow(MailFactsText.title" in rows
    # The switch shows only once the service has said whether it is on; until then
    # Check (and, when the service answers, Turn off), never a guessed off.
    assert "if mail.known, let on = mail.factsEnabled {" in rows
    assert ".disabled(mail.factsChanging)" in rows
    # The button only opens the question; the erase runs from its destructive button and nowhere else.
    button = rows[rows.index("NotchSettingsChrome.dangerPill(MailFactsText.forgetButton)"):]
    assert _body(button, "dangerPill(MailFactsText.forgetButton)").strip("{} ") == "confirmingForgetMail = true"
    assert ".disabled(off)" in button and "let off = !mail.known || mail.factsChanging" in rows
    assert view.count("mail.forgetFromMail()") == 1
    start = rows.index("if confirmingForgetMail {")
    question = rows[start:rows.index("} else {", start)]
    assert "NotchSettingsChrome.confirm(MailFactsText.forgetTitle, message: MailFactsText.forgetMessage" in question
    assert 'confirmTitle: "Forget", destructive: true' in question
    erase = _body(question, "confirm: {")
    assert "mail.forgetFromMail()" in erase and ".harborForgetChatDebugArchive" in erase
    assert "cancel: { confirmingForgetMail = false }" in question
    words = _body(model, "enum MailFactsText")
    assert 'static let forgetButton = "Forget what Harbor learned from mail…"' in words
    message = words[words.index("static let forgetMessage"):words.index("static let forgetHelp")]
    for part in ("attachments it read", "turns off learning facts from mail", "mail suggestions, stay"):
        assert part in message, part
    # Settings › Privacy still shows the row, and the routines forget is a different button.
    privacy = _read("NotchSettings/NotchSettingsPrivacy.swift")
    assert "NotchSettingsPrivacySources(settings: settings, refreshes: refreshes)" in privacy
    assert "mailFactsRows" in _body(view, "var body: some View")
    assert 'NotchSettingsChrome.dangerPill("Forget what Harbor learned…") { confirmingForgetLearned = true }' in privacy


def test_save_power_line_is_honest_when_nothing_can_be_capped():
    text = _read("QuickSettingsText.swift")
    line = _body(text, "static func saveWhenAway(on: Bool?, pending: Bool, applies: Bool? = nil) -> String")
    # A pending change still waits; an unconfirmed switch is still "Not confirmed".
    assert line.index("if pending {") < line.index("if on != nil, applies == false { return saveWhenAwayNotActive }")
    assert line.index("applies == false") < line.index("switch on {")
    assert 'static let saveWhenAwayNotActive = "Not active · only Harbor\'s built-in engine is capped"' in text
    view = _read("NotchSettings/NotchSettingsPower.swift")
    row = _body(view, "private var saveWhenAwayRow: some View")
    assert "applies: settings.saveWhenAwayApplies" in row
    # The switch itself is untouched: it still shows and changes the stored choice.
    assert "settings.setSaveWhenAway($0)" in row and "settings.saveWhenAway == true" in row

    settings = _read("SettingsLoader.swift")
    assert "@PublishedIfChanged private(set) var saveWhenAwayApplies: Bool?" in settings
    refresh = _body(settings, "    func refreshSaveWhenAway() async")
    assert "let applies = await client.saveWhenAwayApplies()" in refresh and "setIfChanged(\\.saveWhenAwayApplies, applies)" in refresh
    change = _body(settings, "    func setSaveWhenAway(_ on: Bool)")
    assert "self.saveWhenAwayApplies = await self.client.saveWhenAwayApplies()" in change

    client = _read("HarborClient.swift")
    applies = _body(client, "    func saveWhenAwayApplies() async -> Bool?")
    # Optional and strict: a service that doesn't send the field, or sends something
    # that isn't a boolean, gives nil, and nil reads as it always has.
    assert 'appendingPathComponent("power")' in applies and 'Self.flag("applies", in: data)' in applies
    assert "else { return nil }" in applies and "httpMethod" not in applies
    flag = _body(client, "    private static func flag(_ key: String, in data: Data) -> Bool?")
    assert "CFGetTypeID(flag) == CFBooleanGetTypeID()" in flag
    # What the switch reads and writes did not change.
    state = _body(client, "    private static func saveWhenAwayFlag(_ data: Data) -> Bool?")
    assert 'obj["save_when_away"] as? NSNumber' in state
    post = _body(client, "    func setSaveWhenAway(_ on: Bool) async -> Bool?")
    assert 'withJSONObject: ["save_when_away": on]' in post


def test_gpu_limits_caption_points_to_where_save_power_is():
    # The Save power switch sits in the Models page's Power group; General has none.
    models = _read("NotchSettings/NotchSettingsModels.swift")
    assert re.search(r'groupTitle\("Power & memory"\)\s*\n\s*NotchSettingsPower\([^\n]*part: \.main\)', models)
    assert "Save power" not in _read("NotchSettings/NotchSettingsGeneral.swift")
    caption = _body(_read("NotchSettings/NotchSettingsModelsAdvanced.swift"),
                    "private func gpuCaption(_ state: AdvancedSettingsState) -> String")
    assert '"Save power is off in Models (Power & memory), so no limit applies now. 0 W means no limit."' in caption
    assert "in General" not in caption


def test_brief_calendar_read_never_undoes_a_change_made_during_it():
    # The calendar list is read off the main thread. A switch flipped or a calendar
    # picked while it reads must not be overwritten by the older answer.
    view = _read("NotchSettings/NotchSettingsSchedule.swift")
    load = _body(view, "    private func loadCalendars() async")
    read_at = load.index("await Self.readCalendarChoices()")
    guard_at = load.index("guard edits == calendarEdits, !calendarTurning else { return }")
    assert load.index("let edits = calendarEdits") < read_at < guard_at
    assert guard_at < load.index("calendarChoices = choices")
    assert guard_at < load.index("calendarSelection = ")
    for change in ("    private func choseCalendar(_ id: String)", "    private func turnCalendar(_ on: Bool)"):
        assert "calendarEdits += 1" in _body(view, change)
