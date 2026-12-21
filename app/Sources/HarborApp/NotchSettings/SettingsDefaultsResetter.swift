import Foundation

/// Resets Harbor's toggleable preferences back to their default values without
/// deleting accounts, tokens, API keys, paired phones, Keychain secrets, the
/// encrypted vault, learned memories, standing rules, or chat history.
enum SettingsDefaultsResetter {
    struct Summary: Equatable {
        let localResetCount: Int
        let serviceRequestedCount: Int
        let skippedOffline: Bool

        var statusLine: String {
            if skippedOffline {
                return "Reset \(localResetCount) local settings to defaults. Harbor's service wasn't connected, so service-backed switches were left unchanged."
            }
            if serviceRequestedCount > 0 {
                return "Reset \(localResetCount + serviceRequestedCount) settings to defaults. Accounts, API keys, paired phones, Vault, memories, and standing rules were kept."
            }
            return "Reset \(localResetCount) settings to defaults. Accounts, API keys, paired phones, Vault, memories, and standing rules were kept."
        }
    }

    static let confirmTitle = "Reset all settings to defaults?"
    static let confirmMessage =
        "Puts toggleable preferences back to their defaults: text size, voice replies, speaking rate, "
        + "extra tabs, Ask shortcut, calendar sync, browser/contacts access, reply options, power & memory "
        + "savers, idle unload, sampling overrides, automatic updates, Full access (off), Act for me (off), "
        + "and Brief refresh schedule (Automatic).\n\n"
        + "Your Google accounts, Slack/Discord/WhatsApp connections, paired iPhones, API keys, Keychain "
        + "secrets, Encrypted vault, memories, standing rules, and phone number are NOT deleted."

    /// Keys wiped/reset in UserDefaults (used by both the app and unit tests).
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

        defaults.set(false, forKey: BrowserHistoryReader.enabledKey)
        defaults.set(true, forKey: ContactsReader.enabledKey)
        defaults.set(false, forKey: DayCalendarSyncSettings.enabledKey)
        count += 3

        if postNotifications {
            NotificationCenter.default.post(name: .harborWildcardTabsChanged, object: nil)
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
            return Summary(localResetCount: localCount, serviceRequestedCount: 0, skippedOffline: true)
        }

        var serviceCount = 0

        if settings.fullAccess == true {
            settings.setFullAccess(false)
            serviceCount += 1
        }
        if ActForMeModel.shared.state?.enabled == true {
            ActForMeModel.shared.set(false)
            serviceCount += 1
        }
        if settings.saveWhenAway == false {
            settings.setSaveWhenAway(true)
            serviceCount += 1
        }
        if settings.saveMemory == false {
            settings.setSaveMemory(true)
            serviceCount += 1
        }
        if settings.idleMinutes != idleMinutesDefault {
            settings.setIdleMinutes(idleMinutesDefault)
            serviceCount += 1
        }
        if settings.humanizerEnabled == true {
            settings.setHumanizerEnabled(false)
            serviceCount += 1
        }
        if settings.mailDraftedLine == true {
            settings.setMailDraftedLine(false)
            serviceCount += 1
        }
        if settings.attachmentBackground?.enabled == true {
            settings.setAttachmentBackground(false)
            serviceCount += 1
        }
        if settings.useLogEnabled == false {
            settings.setUseLogEnabled(true)
            serviceCount += 1
        }
        if settings.behaviorEnabled == false {
            settings.setBehaviorEnabled(true)
            serviceCount += 1
        }

        // Reset sampling overrides back to model defaults if the service confirms state.
        let advanced = AdvancedSettingsModel()
        await advanced.refresh()
        if let advState = advanced.state,
           advState.temperature != nil || advState.topP != nil || advState.topK != nil {
            advanced.resetSampling()
            serviceCount += 1
        }

        // Reset custom Brief refresh times back to Automatic while keeping working hours intact.
        let client = HarborClient()
        if let hours = await client.userHours(), hours.briefTimes != nil {
            let reply = await client.saveBriefTimes([])
            if let saved = reply.hours {
                settings.rememberUserHours(saved)
                serviceCount += 1
            }
        }

        return Summary(localResetCount: localCount, serviceRequestedCount: serviceCount, skippedOffline: false)
    }
}
