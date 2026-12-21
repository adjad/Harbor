// Contract for quick settings' lines (app/Sources/HarborApp/QuickSettingsText.swift).
// Compiled with NotchTabChecks.swift, which calls quickSettingsChecks. Pure logic:
// never launches Harbor or contacts its service.
import Foundation

func quickSettingsChecks(_ check: (Bool, String) -> Void) {
    // Full access: on is amber "On", unconfirmed is never "Off", pending waits.
    check(QuickSettingsText.fullAccess(on: true, pending: false) == ("On", "Commands and file changes run without asking"), "Full access on")
    check(QuickSettingsText.fullAccess(on: false, pending: false).status == "Off", "Full access off")
    let unconfirmed = QuickSettingsText.fullAccess(on: nil, pending: false)
    check(unconfirmed.status == nil && unconfirmed.rest.hasPrefix("Not confirmed"), "unconfirmed Full access is never off")
    check(QuickSettingsText.fullAccess(on: true, pending: true).status == nil, "a pending change shows no status word")

    // Save memory: neutral lines; unconfirmed is never "off"; the help names no
    // fixed size, both timers, the reload on opening Ask, the ~6 s wait, the hourly
    // catch-up and what off means.
    check(QuickSettingsText.saveMemory(on: true, pending: false).contains("memory")
          && QuickSettingsText.saveMemory(on: true, pending: false).contains("not using"), "Save memory on")
    check(QuickSettingsText.saveMemory(on: false, pending: false) == "Harbor's model stays loaded", "Save memory off")
    check(QuickSettingsText.saveMemory(on: nil, pending: false) == "Not confirmed", "unconfirmed Save memory is never off")
    check(QuickSettingsText.saveMemory(on: true, pending: true).hasPrefix("Updating"), "a pending Save memory change waits")
    let memoryHelp = QuickSettingsText.saveMemoryHelp
    check(!memoryHelp.contains("GB") && memoryHelp.contains("5 minutes without using Harbor")
          && memoryHelp.contains("sooner when your Mac runs low on memory"),
          "Save memory help names no fixed size and says when it unloads")
    check(memoryHelp.contains("Research and Smart Search keep it loaded"), "Save memory help says running work holds it")
    check(memoryHelp.contains("Opening Ask") && memoryHelp.contains("6 seconds") && memoryHelp.contains("once an hour"),
          "Save memory help names the reload, the wait and the catch-up")
    check(memoryHelp.contains("Off keeps the model loaded, except after you close Harbor's panel with its X"),
          "Save memory help says what off still does")
    // Shown on every display, notched or not (M1 Air, Mac mini, iMac): it never names a notch.
    check(!memoryHelp.lowercased().contains("notch"), "Save memory help names no notch")

    // Save memory on the user's oMLX: the row never promises memory it can't free.
    let omlx = SaveMemoryDetail(applies: true, onOMLX: true)
    check(QuickSettingsText.saveMemory(on: true, pending: false, detail: omlx).contains("Gemma memory"),
          "on oMLX it names the Gemma")
    let omlxHelp = QuickSettingsText.saveMemoryHelp(detail: omlx)
    check(!omlxHelp.contains("GB"), "the oMLX help names no fixed size")
    check(omlxHelp.contains("only ever unloads that one model") && omlxHelp.contains("another app has used")
          && omlxHelp.contains("unless another model is loaded"), "the oMLX help says what it leaves alone")
    check(!omlxHelp.lowercased().contains("notch"), "the oMLX help names no notch")
    let holding = SaveMemoryDetail(applies: true, otherApp: true, onOMLX: true)
    check(QuickSettingsText.saveMemory(on: true, pending: false, detail: holding).contains("another app"),
          "another app's use is what keeps it loaded")
    check(QuickSettingsText.saveMemory(on: false, pending: false, detail: holding) == "Harbor's model stays loaded",
          "off stays off while another app uses it")
    for why in ["not_gemma", "pinned", "not_omlx", "not_reported"] {
        let blocked = SaveMemoryDetail(applies: false, whyNot: why)
        for on in [true, false] {
            let line = QuickSettingsText.saveMemory(on: on, pending: false, detail: blocked)
            check(line.hasPrefix("Not active") && !line.contains("Frees"), "\(why) says it isn't active")
        }
        check(QuickSettingsText.saveMemoryHelp(detail: blocked).contains("isn't freeing any memory"),
              "\(why) help doesn't promise memory")
        check(QuickSettingsText.saveMemory(on: nil, pending: false, detail: blocked) == "Not confirmed",
              "\(why) with an unconfirmed switch stays unconfirmed")
    }
    check(QuickSettingsText.saveMemoryHelp(detail: SaveMemoryDetail(applies: true)) == memoryHelp,
          "the built-in engine keeps the general help")
    check(QuickSettingsText.saveMemoryHelp(detail: nil) == memoryHelp, "no reply keeps the general help")
    let reply = #"{"save_memory":true,"applies":false,"why_not":"not_gemma","engine":"omlx","other_app":false}"#
    check(SaveMemoryDetail(json: Data(reply.utf8))
          == SaveMemoryDetail(applies: false, whyNot: "not_gemma", onOMLX: true), "the reply parses")
    check(SaveMemoryDetail(json: Data(#"{"save_memory":true}"#.utf8)) == nil, "no applies, no detail")

    // Save power: says it saves power on battery and while away; unconfirmed
    // is never "off"; the help names the 15 W and 10 W caps and what they cover
    // (background work always, the Brief after 10 minutes away), that light GPU
    // use by other apps doesn't stop them and a busier app lifts them within
    // about a second, and that only the built-in engine is capped.
    check(QuickSettingsText.saveWhenAway(on: true, pending: false).contains("on battery")
          && QuickSettingsText.saveWhenAway(on: true, pending: false).contains("while you're away"), "Save power on")
    check(QuickSettingsText.saveWhenAway(on: false, pending: false) == "Harbor always runs at full speed", "Save power off")
    check(QuickSettingsText.saveWhenAway(on: nil, pending: false) == "Not confirmed", "unconfirmed Save power is never off")
    check(QuickSettingsText.saveWhenAway(on: true, pending: true).hasPrefix("Updating"), "a pending Save power change waits")
    // On the person's own oMLX app nothing is capped, so the line never says it saves power.
    for on in [true, false] {
        check(QuickSettingsText.saveWhenAway(on: on, pending: false, applies: false)
              == "Not active · only Harbor's built-in engine is capped", "Save power says when it caps nothing (\(on))")
    }
    let usualSavePower: String = QuickSettingsText.saveWhenAway(on: true, pending: false)
    check(QuickSettingsText.saveWhenAway(on: true, pending: false, applies: true) == usualSavePower,
          "a service that says Save power applies keeps the usual line")
    check(QuickSettingsText.saveWhenAway(on: true, pending: false, applies: nil) == usualSavePower,
          "a service that doesn't say keeps the usual Save power line")
    check(QuickSettingsText.saveWhenAway(on: false, pending: false, applies: nil) == "Harbor always runs at full speed",
          "a service that doesn't say keeps the usual Save power off line")
    check(QuickSettingsText.saveWhenAway(on: nil, pending: false, applies: false) == "Not confirmed",
          "an unconfirmed Save power switch is still not confirmed")
    check(QuickSettingsText.saveWhenAway(on: true, pending: true, applies: false).hasPrefix("Updating"),
          "a pending Save power change still waits")
    let saveHelp = QuickSettingsText.saveWhenAwayHelp
    check(saveHelp.contains("10 minutes") && saveHelp.contains("10 W"), "Save power help names when and how much")
    check(saveHelp.contains("On battery") && saveHelp.contains("15 W") && saveHelp.contains("chat reply")
          && saveHelp.contains("Brief"), "Save power help names the battery cap and what it covers")
    check(saveHelp.contains("ends as soon as"), "Save power help says the cap ends with the work")
    check(saveHelp.contains("another app") && saveHelp.contains("GPU") && saveHelp.contains("within about a second"),
          "Save power help says another app on the GPU lifts the cap within about a second")
    check(!saveHelp.contains("never slow"), "Save power help doesn't promise other apps never slow down")
    check(saveHelp.contains("use little of the GPU") && !saveHelp.contains("no other app"),
          "Save power help says light use by other apps doesn't stop the cap")
    check(saveHelp.contains("background work always") && saveHelp.contains("plugged in too")
          && saveHelp.contains("built-in engine") && saveHelp.contains("oMLX"),
          "Save power help names the 10 W background cap, always, and the engine it needs")
    check(!saveHelp.contains("20 W") && !saveHelp.contains("full power"),
          "Save power help no longer says replies always get full power")

    // Learn my routines: "stays on this Mac" only when nothing learned leaves it.
    let local = QuickSettingsText.learning(enabled: true, changing: false, status: nil, remote: false, phraser: true)
    check(local == ("From calendar, reminders and how you use Harbor", "stays on this Mac"), "local learning stays on this Mac")
    for phraser in [true, false] {
        let remote = QuickSettingsText.learning(enabled: true, changing: false, status: nil, remote: true, phraser: phraser)
        check(remote.local == nil && remote.text.contains("inference server"), "remote learning never claims it stays on this Mac")
    }
    check(QuickSettingsText.learning(enabled: true, changing: false, status: nil, remote: true, phraser: true).text.contains("titles"),
          "the phraser sends titles and says so")
    check(QuickSettingsText.learning(enabled: nil, changing: false, status: nil, remote: false, phraser: true).text.hasPrefix("Not confirmed"),
          "unknown learning is not confirmed, never off")
    check(QuickSettingsText.learning(enabled: false, changing: false, status: nil, remote: false, phraser: true).text.hasPrefix("Off"),
          "learning off")
    check(QuickSettingsText.learning(enabled: true, changing: true, status: "Turning learning on. Waiting for confirmation…",
                                     remote: false, phraser: true).text.hasPrefix("Turning learning on"), "a change in flight shows its status")

    check(QuickSettingsText.brief(pending: false, confirmed: true) == "In Brief, and as a notification", "daily summary line")
    // The Brief's own pace: the row says the person's hours, and never invents any.
    check(QuickSettingsText.briefUpdates(hours: "9 AM to 5 PM") == "About 4 times a day, 9 AM to 5 PM", "Brief updates line")
    check(QuickSettingsText.briefUpdates(hours: nil) == "About 4 times a day, across your working hours",
          "no answer from the service names no hours")
    check(QuickSettingsText.briefUpdates(chosen: "9 AM and 1 PM") == "At 9 AM and 1 PM", "chosen Brief times")
    check(QuickSettingsText.briefUpdatesHelp.contains("a chat comes first"), "the help says a chat comes first")
    check(QuickSettingsText.dailySummaryHelp.contains("doesn't change when the Brief updates"),
          "the summary's times don't claim to set the Brief")

    // Five single-row sections (falling back to 3 + 2 on narrow panels).
    check(QuickSettingsSection.allCases.map(\.title)
          == ["General", "Schedule", "Models", "Accounts", "Privacy"], "the five sections")
    check(NotchAdvancedGroup.allCases.allSatisfy { !$0.title.isEmpty && !$0.summary.isEmpty },
          "every Advanced group has a name and says what it holds")
    check(QuickSettingsSection.firstRow + QuickSettingsSection.secondRow == QuickSettingsSection.allCases,
          "the switcher's two rows hold every section once, in order")
    check(QuickSettingsSection.firstRow.count == 3 && QuickSettingsSection.secondRow.count == 2,
          "two balanced fallback rows")
    check(QuickSettingsSection.accounts.contents.contains("WhatsApp"), "the Accounts section says it holds WhatsApp")
    // A build without WhatsApp (BuildFeatures.whatsApp, from Info.plist) never names it.
    check(BuildFeatures.decideWhatsApp(info: [:]), "a run without the pipeline's Info.plist keeps WhatsApp")
    check(!BuildFeatures.decideWhatsApp(info: ["HarborSourceCommit": "0000000"]),
          "a pipeline bundle without the key leaves WhatsApp out")
    check(!BuildFeatures.decideWhatsApp(info: ["HarborSourceCommit": "0000000", "HarborWhatsAppEnabled": false]),
          "a pipeline bundle built without --with-whatsapp leaves WhatsApp out")
    check(BuildFeatures.decideWhatsApp(info: ["HarborSourceCommit": "0000000", "HarborWhatsAppEnabled": true]),
          "a pipeline bundle built with --with-whatsapp has WhatsApp")
    check(!BuildFeatures.decideWhatsApp(info: ["HarborWhatsAppEnabled": "yes"]), "only a real true turns WhatsApp on")
    let builtWithWhatsApp = BuildFeatures.whatsApp
    BuildFeatures.whatsApp = false
    check(!QuickSettingsSection.accounts.contents.contains("WhatsApp")
          && QuickSettingsSection.accounts.contents.contains("Slack and Discord"),
          "without WhatsApp the Accounts section names only Slack and Discord")
    BuildFeatures.whatsApp = builtWithWhatsApp
    check(QuickSettingsSection.general.contents.contains("Text size"), "the General section says it holds Text size")
    check(QuickSettingsSection.general.contents.contains("Speaking rate"), "the General section says it holds Voice")
    check(QuickSettingsSection.accounts.contents.contains("Google accounts"), "the Accounts section says it holds Google")
    check(QuickSettingsSection.privacy.contents.contains("Reset settings to defaults"), "the Privacy section says it holds Reset settings to defaults")
    check(QuickSettingsSection.allCases.allSatisfy { !$0.contents.isEmpty }, "every section says what it holds")
    let pageSuite = "harbor.notch-models-page-check"
    let pageDefaults = EphemeralDefaults()
    defer { pageDefaults.removePersistentDomain(forName: pageSuite) }
    check(NotchModelsPage.saved(in: pageDefaults) == .overview, "Models opens on its overview until a page is chosen")
    NotchModelsPage.setup.save(in: pageDefaults)
    check(NotchModelsPage.saved(in: pageDefaults) == .setup, "the last Models page comes back")
    pageDefaults.set("gone", forKey: NotchModelsPage.defaultsKey)
    check(NotchModelsPage.saved(in: pageDefaults) == .overview, "an unknown Models page reads as the overview")
    pageDefaults.set("advanced", forKey: NotchModelsPage.defaultsKey)
    check(NotchModelsPage.saved(in: pageDefaults) == .advanced, "the Advanced page the Settings window saved comes back")
    pageDefaults.removePersistentDomain(forName: pageSuite)
    check(NotchModelsPage.overview.rawValue == "assignments", "the overview keeps the value the Settings window wrote")
    check(NotchModelsPage.allCases == [.overview, .local, .cloud, .setup, .advanced], "the five Models pages, in order")
    check(QuickSettingsSection.models.contents.contains("GPU power limits"), "the Models section says it holds Advanced")
    let sectionSuite = "harbor.quick-settings-section-check"
    let sectionDefaults = EphemeralDefaults()
    defer { sectionDefaults.removePersistentDomain(forName: sectionSuite) }
    check(QuickSettingsSection.saved(in: sectionDefaults) == .general, "General until one is chosen")
    QuickSettingsSection.privacy.save(in: sectionDefaults)
    check(QuickSettingsSection.saved(in: sectionDefaults) == .privacy, "the last section comes back")
    for (old, now) in [
        ("voice", QuickSettingsSection.general),
        ("brief", .schedule),
        ("power", .models),
        ("apps", .accounts),
        ("phone", .accounts),
        ("google", .accounts),
        ("advanced", .privacy),
    ] {
        sectionDefaults.set(old, forKey: QuickSettingsSection.defaultsKey)
        check(QuickSettingsSection.saved(in: sectionDefaults) == now, "a saved \(old) section opens where it went")
    }
    sectionDefaults.set("gone", forKey: QuickSettingsSection.defaultsKey)
    check(QuickSettingsSection.saved(in: sectionDefaults) == .general, "an unknown section reads as General")
    sectionDefaults.removePersistentDomain(forName: sectionSuite)
    // Instant search finds collapsed settings and routes them to the right sub-page.
    check(QuickSettingsSearchIndex.search("gpu").contains { $0.id == "engine-tuning" && $0.route.modelsPage == .advanced },
          "search finds GPU limits inside Models › Engine & tuning")
    check(QuickSettingsSearchIndex.search("vault").contains { $0.id == "vault" && $0.route.section == .privacy },
          "search finds Encrypted vault in Privacy")
    check(QuickSettingsSearchIndex.search("reset defaults").contains { $0.id == "reset-defaults" && $0.route.openTroubleshooting },
          "search finds Reset settings to defaults")
    check(QuickSettingsSearchIndex.search("slack").contains { $0.route.section == .accounts },
          "search finds Slack in Accounts")
    check(QuickSettingsSearchIndex.search("   ").isEmpty, "blank search returns no results")
    check(QuickSettingsText.brief(pending: false, confirmed: false).contains("not confirmed"), "unconfirmed brief times")
    check(QuickSettingsText.brief(pending: true, confirmed: true).hasPrefix("Saving"), "brief times saving")

    // Brief time pills and labels.
    check(QuickSettingsText.pill(8) == ("AM", "8:00") && QuickSettingsText.pill(20) == ("PM", "8:00"), "AM 8:00 and PM 8:00")
    check(QuickSettingsText.pill(0) == ("AM", "12:00") && QuickSettingsText.pill(12) == ("PM", "12:00"), "midnight and noon")
    check(QuickSettingsText.hourLabel(0) == "12 AM" && QuickSettingsText.hourLabel(13) == "1 PM", "hour labels")

    // Model memory: only measured sizes ever become a number or a bar.
    let gib: Int64 = 1_073_741_824
    let physical = UInt64(24 * gib)
    let one = ModelMemory(models: [.init(id: "Mellum2.1-8B-oQ4e", bytes: 6 * gib)])
    let line = QuickSettingsText.memory(one, physicalBytes: physical)
    check(line.text == "Mellum2.1 · 6.0 GB in use · reloads on next ask", "a measured model shows its GB")
    check(line.fraction.map { abs($0 - 0.25) < 0.0001 } == true, "the bar is the share of this Mac's memory")
    let unmeasured = QuickSettingsText.memory(ModelMemory(models: [.init(id: "Ling-3.0-tiny", bytes: 4 * gib), .init(id: "embed", bytes: nil)]),
                                              physicalBytes: physical)
    check(unmeasured.text == "Ling +1 · loaded · reloads on next ask" && unmeasured.fraction == nil,
          "an unmeasured model shows no number and no bar")
    check(QuickSettingsText.memory(ModelMemory(models: []), physicalBytes: physical) == ("Not loaded", nil), "nothing loaded")
    let unknown = QuickSettingsText.memory(nil, physicalBytes: physical)
    check(unknown.fraction == nil && !unknown.text.contains("GB"), "unknown memory never shows a number")
    check(QuickSettingsText.memory(ModelMemory(models: [.init(id: "huge", bytes: 99 * gib)]), physicalBytes: physical).fraction == 1,
          "the bar never overflows")
    check(QuickSettingsText.shortName("mlx-community/Qwen3.6-35B") == "Qwen3.6" && QuickSettingsText.shortName("-x") == "x",
          "short model names")

    // The Models page's line about the user's own oMLX: only a loaded model warns
    // about memory; an idle or silent server is plain information.
    check(QuickSettingsText.otherEngine(running: false, loaded: true, modelBytes: 4 * gib) == nil, "no other engine, no line")
    let idleOther = QuickSettingsText.otherEngine(running: true, loaded: false, modelBytes: nil)
    check(idleOther?.warns == false && idleOther?.text.contains("no model loaded") == true
          && idleOther?.text.contains("memory") == false, "an idle oMLX never claims memory")
    let silentOther = QuickSettingsText.otherEngine(running: true, loaded: nil, modelBytes: nil)
    check(silentOther?.warns == false && silentOther?.text.contains("memory") == false, "an unknown oMLX never claims memory")
    let busyOther = QuickSettingsText.otherEngine(running: true, loaded: true, modelBytes: 4 * gib)
    check(busyOther?.warns == true && busyOther?.text.contains("(4.0 GB)") == true
          && busyOther?.text.contains("both engines use memory") == true, "a loaded oMLX warns with its size")
    check(QuickSettingsText.otherEngine(running: true, loaded: true, modelBytes: nil)?.text.contains("GB") == false,
          "an unmeasured model shows no size")

    // The Models page's encoder line (/engine's `encoders`).
    check(EncoderResidency.parse(nil) == nil && EncoderResidency.parse(NSNull()) == nil
          && EncoderResidency.parse(["on_demand": 1, "towers": [:]]) == nil, "an unreadable encoders row is unknown")
    check(QuickSettingsText.encoders(nil) == nil, "no encoders row, no line")
    let released = EncoderResidency.parse(["on_demand": true, "idle_release_s": 300, "towers": [
        "audio": ["state": "released", "bytes": 611_900_000], "vision": ["state": "released", "bytes": 335_800_000]]])
    check(released?.towers.count == 2 && released?.towers.allSatisfy { !$0.resident } == true, "both released")
    check(QuickSettingsText.encoders(released)?.contains("none in memory now") == true, "released encoders say so")
    let hearing = EncoderResidency.parse(["on_demand": true, "idle_release_s": 300, "towers": [
        "audio": ["state": "resident", "bytes": 611_900_000], "vision": ["state": "released", "bytes": 335_800_000]]])
    check(QuickSettingsText.encoders(hearing) == "Encoders in memory: voice 612 MB; they leave after 5 min unused",
          "a resident encoder shows its size and when it leaves")
    let loading = EncoderResidency.parse(["on_demand": true, "towers": [
        "vision": ["state": "loading", "bytes": true]]])
    check(QuickSettingsText.encoders(loading) == "Encoders in memory: pictures; they leave when unused",
          "a loading encoder counts as in memory, a bad size shows none")
    let resident = EncoderResidency.parse(["on_demand": false, "reason": "unsupported_model", "towers": [
        "audio": ["state": "resident", "bytes": 5]]])
    check(QuickSettingsText.encoders(resident) == "Voice and picture encoders stay loaded with the model",
          "a model without on-demand encoders keeps them loaded")
    check(QuickSettingsText.encoders(EncoderResidency.parse(["on_demand": false, "towers": [:]])) == nil,
          "a model without encoders has no line")

    // Settings › Models: a kind of work offers chat models only.
    let gemma = "gemma-4-E4B-it-oQ4e-mtp"
    let embedder = "Qwen3-Embedding-0.6B-4bit-DWQ"
    let reranker = "Qwen3-Reranker-0.6B-mlx-6bit"
    let shipped: [String: String] = [
        "fast": gemma, "router": gemma, "coding": gemma, "reasoning": gemma, "agent": gemma,
        "general": gemma, "embedding": embedder, "reranker": reranker]
    let wrongPick: [String: String] = ["general": embedder, "embedding": embedder]
    let chatRoles: [String: String] = ["fast": gemma, "coding": gemma, "reasoning": gemma, "general": gemma]
    check(RoleModelChoices.choices(installed: [gemma, embedder, "Other-Chat-4bit"], roles: shipped)
          == ["Other-Chat-4bit", gemma],
          "an installed embedder and the reranker role are never offered as chat models")
    check(RoleModelChoices.choices(installed: [gemma], roles: shipped) == [gemma],
          "the embedding and reranker roles add nothing to the menu")
    check(RoleModelChoices.choices(installed: ["Plain-Name-A", gemma],
                                   roles: ["general": gemma, "embedding": "Plain-Name-A"]) == [gemma],
          "the embedding role's model is left out whatever it is called")
    check(RoleModelChoices.choices(installed: ["bge-reranker-v2", "nomic-embed-text", gemma], roles: [:]) == [gemma],
          "an embedder or reranker is known by its name too")
    check(RoleModelChoices.choices(installed: [], roles: [:]) == [gemma],
          "with nothing reported, the menu holds the bundled Gemma")
    check(RoleModelChoices.fallbackModels == [gemma], "the fallback model is the bundled Gemma")
    check(RoleModelChoices.fallbackRoles == chatRoles, "every fallback role is the bundled Gemma")
    check(RoleModelChoices.choices(installed: [], roles: shipped) == [gemma],
          "while the engine starts, the menu holds the saved model")
    check(RoleModelChoices.choices(installed: [], roles: ["general": "My-Own-Chat", "embedding": embedder])
          == ["My-Own-Chat"],
          "a Mac with its own model is not offered the bundled one it never installed")
    check(RoleModelChoices.choices(installed: [gemma], roles: ["general": "Cloud-Chat", "fast": ""])
          == ["Cloud-Chat", gemma],
          "a model a chat role already uses stays in the menu; an empty role adds nothing")
    check(RoleModelChoices.choices(installed: [gemma, embedder], roles: wrongPick, keeping: embedder)
          == [embedder, gemma],
          "a wrong saved pick shows in its own menu, so it can be changed back")
    check(RoleModelChoices.choices(installed: [gemma, embedder], roles: wrongPick) == [gemma],
          "a wrong saved pick is in no other menu")
    check(RoleModelChoices.choices(installed: [gemma], roles: shipped, keeping: "") == [gemma],
          "no selection keeps nothing")
    check(RoleModelChoices.isChatModel(gemma, roles: shipped), "the bundled Gemma is a chat model")
    check(!RoleModelChoices.isChatModel(""), "no name is no chat model")
    check(!RoleModelChoices.isChatModel(embedder), "the embedder is not a chat model")
    check(!RoleModelChoices.isChatModel(reranker), "the reranker is not a chat model")
    check(RoleModelChoices.saveProblem.contains("couldn't save"), "a failed model pick is said")

    // Settings › Power: the idle timer says it is about the other models.
    let idleOn: String = "Unloads Harbor's other models, like the one Smart Search uses, after 5 min unused. "
        + "The chat model follows Save memory instead."
    check(QuickSettingsText.idleUnload(minutes: 5) == idleOn, "the idle timer names what it unloads and when")
    let idleOff: String = QuickSettingsText.idleUnload(minutes: 0)
    check(idleOff.hasPrefix("Never. Harbor's other models"), "an idle timer that is off says never")
    check(idleOff.contains("stay loaded until you unload them"), "an idle timer that is off says models stay")
    check(idleOff.hasSuffix("The chat model follows Save memory instead."),
          "an idle timer that is off still says the chat model is Save memory's")
    check(QuickSettingsText.idleUnloadSaveProblem.contains("couldn't save"), "a failed idle timer change is said")

    // The service's reply.
    check(ModelMemory.parse(["available": false, "models": []]) == nil, "an unavailable engine is unknown")
    check(ModelMemory.parse(nil) == nil, "an unreadable reply is unknown")
    let parsed = ModelMemory.parse(["available": true, "models": [
        ["id": "a", "bytes": 5], ["id": "b", "bytes": NSNull()], ["id": "c", "bytes": true], ["id": "d", "bytes": 0], ["bytes": 1],
    ]])
    check(parsed?.models == [.init(id: "a", bytes: 5), .init(id: "b", bytes: nil), .init(id: "c", bytes: nil), .init(id: "d", bytes: nil)],
          "only positive measured sizes count")
    check(parsed?.totalBytes == nil && ModelMemory(models: [.init(id: "a", bytes: 5)]).totalBytes == 5, "a total needs every size")

    // Always allow rules (Settings › Privacy): every rule in GET /permissions
    // is listed with what it covers, and Remove names exactly one rule.
    let folder = "/Users/sam/C++ notes"
    let rulesReply = #"{"grants":{"write_file":{"allow":[{"scope":"/Users/sam/C++ notes","granted_at":1.5},{"scope":""}],"deny":[]},"#
        + #""open_app":{"allow":[],"deny":[{"scope":""}]}},"never_grantable":[],"read_only":false,"full_access":false}"#
    let blockApp = StandingRule(tool: "open_app", scope: "", allow: false)
    let anyWrite = StandingRule(tool: "write_file", scope: "", allow: true)
    let folderWrite = StandingRule(tool: "write_file", scope: folder, allow: true)
    let listed: [StandingRule]? = StandingRule.parse(Data(rulesReply.utf8))
    let expectedRules: [StandingRule] = [blockApp, anyWrite, folderWrite]
    check(listed == expectedRules, "every standing rule is listed, sorted by tool")
    let unreadRules: [StandingRule]? = StandingRule.parse(Data(#"{"detail":"x"}"#.utf8))
    check(unreadRules == nil, "an unreadable rules reply is never an empty list")
    let emptyRules: [StandingRule]? = StandingRule.parse(Data(#"{"grants":{}}"#.utf8))
    check(emptyRules?.isEmpty == true, "no rules is an empty list")
    check(anyWrite.summary == "Always allow · every action", "a tool-wide rule says it covers every action")
    check(folderWrite.summary == "Always allow · only /Users/sam/C++ notes", "a limited rule names its folder")
    check(blockApp.summary == "Always block · every action", "a block rule is named as one")
    check(anyWrite.id != folderWrite.id, "two rules of one tool are told apart")
    // A move rule saved before rc3 no longer covers moves: the service's own line
    // replaces "every action", and the row still removes that one rule.
    let oldMoveReply = #"{"grants":{"move_path":{"allow":[{"scope":"","summary":"No longer used · Harbor asks again for moves"}],"deny":[]}}}"#
    let oldMove: [StandingRule]? = StandingRule.parse(Data(oldMoveReply.utf8))
    check(oldMove?.first?.summary == "No longer used · Harbor asks again for moves",
          "an inert move rule says it is no longer used, never every action")
    check(oldMove?.first?.id == "allow|move_path|", "an inert move rule is still one removable rule")
    let service = URL(string: "http://127.0.0.1:8765")!
    let removeAny: String? = anyWrite.removeURL(base: service)?.absoluteString
    check(removeAny == "http://127.0.0.1:8765/permissions/write_file?scope=",
          "removing a tool-wide rule sends an empty scope, never none: \(removeAny ?? "nil")")
    let removeFolder: String? = folderWrite.removeURL(base: service)?.absoluteString
    check(removeFolder == "http://127.0.0.1:8765/permissions/write_file?scope=%2FUsers%2Fsam%2FC%2B%2B%20notes",
          "a folder's slashes, plus signs and spaces are percent-encoded: \(removeFolder ?? "nil")")
    let slashBase = URL(string: "http://127.0.0.1:8765/")!
    let removeSlash: String? = anyWrite.removeURL(base: slashBase)?.absoluteString
    check(removeSlash == removeAny, "a base with a trailing slash gives the same request")
    let noTool = StandingRule(tool: "", scope: "", allow: true)
    check(noTool.removeURL(base: service) == nil, "a rule with no tool has nothing to remove")
}
