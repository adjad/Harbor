import Foundation

/// Resets Harbor's toggleable preferences back to their default values without
/// deleting accounts, tokens, API keys, paired phones, Keychain secrets, the
/// encrypted vault, learned memories, standing rules, or chat history.
///
/// Privacy opt-outs (`Learn my routines`, `Local request log`, `Contacts`) are
/// never silently turned back ON if you turned them off.
enum SettingsDefaultsResetter {
    struct Summary: Equatable {
        let localResetCount: Int
        let serviceConfirmedCount: Int
        let serviceUnconfirmedCount: Int
        let skippedOffline: Bool

        var hadWarnings: Bool { skippedOffline || serviceUnconfirmedCount > 0 }

        var statusLine: String {
            if skippedOffline {
                return "Reset \(localResetCount) local settings to defaults. Harbor's service wasn't checked, so service-backed switches were left unchanged."
            }
            if serviceUnconfirmedCount > 0 {
                return "Reset \(localResetCount) local settings and confirmed \(serviceConfirmedCount) service \(serviceConfirmedCount == 1 ? "update" : "updates"), but \(serviceUnconfirmedCount) service \(serviceUnconfirmedCount == 1 ? "setting" : "settings") couldn't be confirmed."
            }
            if serviceConfirmedCount > 0 {
                return "Reset \(localResetCount) local settings and confirmed \(serviceConfirmedCount) service \(serviceConfirmedCount == 1 ? "update" : "updates"). Accounts, API keys, paired phones, Vault, memories, and standing rules were kept."
            }
            return "Reset \(localResetCount) local settings to defaults. Accounts, API keys, paired phones, Vault, memories, and standing rules were kept."
        }
    }

    static let confirmTitle = "Reset all settings to defaults?"
    static let confirmMessage =
        "Puts toggleable preferences back to their defaults: text size, voice replies, speaking rate, "
        + "extra tabs, Ask shortcut, ambient shortcuts (on), calendar sync (off), browser history (off), "
        + "Reply details (off), human-sounding replies (off), AI mail line (off), attachment background "
        + "reading (off), Save power (on), Save memory (on), idle unload (5m), sampling overrides (model defaults), "
        + "automatic updates (on), Full access (off), Act for me (off), and Brief refresh schedule (Automatic).\n\n"
        + "Your Google accounts, Slack/Discord/WhatsApp connections, paired iPhones, API keys, Keychain "
        + "secrets, Encrypted vault, memories, standing rules, phone number, and privacy opt-outs "
        + "(Contacts, Learn my routines, Local request log) are NOT changed or deleted."

    static let textSizeDefault = 1.0
    static let voiceRateDefault = 1.0
    static let idleMinutesDefault = 5.0
    static let ideateKindKey = "harbor.ideate.kind"
    static let wildcardTabsKey = "harbor.wildcardTabs"

    @discardableResult
    static func resetLocalDefaults(in defaults: UserDefaults = .standard,
                                   postNotifications: Bool = true) -> Int {
        var count = 0

        defaults.set(textSizeDefault, forKey: Theme.textSizeKey)
        count += 1

        defaults.set(VoiceReplyMode.afterVoice.rawValue, forKey: VoiceReplyMode.defaultsKey)
        defaults.set("", forKey: ReadAloudVoice.defaultsKey)
        defaults.set(voiceRateDefault, forKey: ReadAloudVoice.rateKey)
        count += 3

        defaults.removeObject(forKey: wildcardTabsKey)
        defaults.removeObject(forKey: ideateKindKey)
        count += 2

        // Turn opt-in browser history off; never silently turn Contacts back ON if opted out.
        defaults.set(false, forKey: BrowserHistoryReader.enabledKey)
        defaults.set(false, forKey: DayCalendarSyncSettings.enabledKey)
        count += 2

        // Restore ambient zero-prompt shortcuts back to their default ON state.
        defaults.set(true, forKey: AmbientShortcutSettings.replyKey)
        defaults.set(true, forKey: AmbientShortcutSettings.summarizeKey)
        defaults.set(true, forKey: AmbientShortcutSettings.proofreadKey)
        count += 3

        if postNotifications {
            NotificationCenter.default.post(name: .harborWildcardTabsChanged, object: nil)
            NotificationCenter.default.post(name: BrowserHistoryReader.preferenceChanged, object: nil)
            NotificationCenter.default.post(name: DayCalendarSyncSettings.changed, object: nil)
        }
        return count
    }

    @MainActor
    static func resetAll(model: OverlayModel, settings: SettingsLoader,
                         refreshes: Bool, defaults: UserDefaults = .standard) async -> Summary {
        var localCount = resetLocalDefaults(in: defaults, postNotifications: true)

        model.debugMode = false
        localCount += 1

        UpdateController.shared.automaticallyChecksForUpdates = true
        localCount += 1

        if !AskShortcutCenter.shared.current.isStandard {
            _ = AskShortcutCenter.shared.change(to: .standard)
            localCount += 1
        }

        guard refreshes else {
            return Summary(localResetCount: localCount, serviceConfirmedCount: 0,
                           serviceUnconfirmedCount: 0, skippedOffline: true)
        }

        // Refresh service-backed flags first so toggles on unvisited pages are never missed.
        await settings.refreshFullAccess()
        await ActForMeModel.shared.refresh()
        await settings.refreshSaveWhenAway()
        await settings.refreshSaveMemory()
        let idleConfirmed = await settings.refreshIdleMinutes()
        await settings.refreshHumanizer()
        await settings.refreshMailDraftedLine()
        await settings.refreshAttachmentBackground()

        var confirmed = 0
        var unconfirmed = 0

        if settings.fullAccess == true {
            if await settings.requestFullAccess(false) == false {
                confirmed += 1
            } else {
                unconfirmed += 1
            }
        } else if settings.fullAccess == nil {
            unconfirmed += 1
        }

        if ActForMeModel.shared.state?.enabled == true {
            if await ActForMeModel.shared.setAndConfirm(false) {
                confirmed += 1
            } else {
                unconfirmed += 1
            }
        } else if ActForMeModel.shared.state == nil {
            unconfirmed += 1
        }

        if settings.saveWhenAway == false {
            if await settings.setSaveWhenAwayAndConfirm(true) {
                confirmed += 1
            } else {
                unconfirmed += 1
            }
        } else if settings.saveWhenAway == nil {
            unconfirmed += 1
        }

        if settings.saveMemory == false {
            if await settings.setSaveMemoryAndConfirm(true) {
                confirmed += 1
            } else {
                unconfirmed += 1
            }
        } else if settings.saveMemory == nil {
            unconfirmed += 1
        }

        if idleConfirmed {
            if settings.idleMinutes != idleMinutesDefault {
                if await settings.setIdleMinutesAndConfirm(idleMinutesDefault) {
                    confirmed += 1
                } else {
                    unconfirmed += 1
                }
            }
        } else {
            unconfirmed += 1
        }

        if settings.humanizerEnabled == true {
            if await settings.setHumanizerEnabledAndConfirm(false) {
                confirmed += 1
            } else {
                unconfirmed += 1
            }
        } else if settings.humanizerEnabled == nil {
            unconfirmed += 1
        }

        if settings.mailDraftedLine == true {
            if await settings.setMailDraftedLineAndConfirm(false) {
                confirmed += 1
            } else {
                unconfirmed += 1
            }
        } else if settings.mailDraftedLine == nil {
            unconfirmed += 1
        }

        if settings.attachmentBackground?.enabled == true {
            if await settings.setAttachmentBackgroundAndConfirm(false) {
                confirmed += 1
            } else {
                unconfirmed += 1
            }
        } else if settings.attachmentBackground == nil {
            unconfirmed += 1
        }

        // Reset sampling overrides back to model defaults only when confirmed by the service.
        let advanced = AdvancedSettingsModel()
        await advanced.refresh()
        if let advState = advanced.state {
            if advState.temperature != nil || advState.topP != nil || advState.topK != nil {
                if await advanced.resetSamplingAndConfirm() {
                    confirmed += 1
                } else {
                    unconfirmed += 1
                }
            }
        } else {
            unconfirmed += 1
        }

        // Reset custom Brief refresh times back to Automatic while keeping working hours intact.
        let client = HarborClient()
        if let hours = await client.userHours() {
            if hours.briefTimes != nil {
                let reply = await client.saveBriefTimes([])
                if let saved = reply.hours {
                    settings.rememberUserHours(saved)
                    confirmed += 1
                } else {
                    unconfirmed += 1
                }
            }
        } else {
            unconfirmed += 1
        }

        return Summary(localResetCount: localCount,
                       serviceConfirmedCount: confirmed,
                       serviceUnconfirmedCount: unconfirmed,
                       skippedOffline: false)
    }
}
