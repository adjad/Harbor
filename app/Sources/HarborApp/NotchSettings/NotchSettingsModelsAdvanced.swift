import AppKit
import SwiftUI

/// Models › Engine & tuning: combines model folders, GPU power limits,
/// sampling overrides (Temperature, Top-p, Top-k), auto-unload idle models,
/// and Model memory in one cohesive page. Nothing shows as a value until the
/// service has confirmed it, and every control waits while a save is in flight.
struct NotchSettingsModelsAdvanced: View {
    @ObservedObject var settings: SettingsLoader
    /// Off only in the render fixtures, which never contact the service.
    let refreshes: Bool
    /// Back to the Models overview, where the model for each kind of work is chosen.
    let openOverview: (() -> Void)?
    /// Passed through to Model memory when hosted inside Settings.
    let model: OverlayModel?
    @StateObject private var advanced: AdvancedSettingsModel
    /// This page's first read has come back, answered or not.
    @State private var checked = false
    /// The card whose button was last used: a refusal is shown there, beside what
    /// caused it, not at the top of a page that may be scrolled away.
    @State private var acted: AdvancedSettingsModel.Section?
    /// Restart now is under way, and what went wrong with the last one.
    @State private var restarting = false
    @State private var restartProblem: String?

    /// `advanced` is the render fixtures' seeded model; the app always starts a fresh one.
    init(settings: SettingsLoader, refreshes: Bool, openOverview: (() -> Void)? = nil,
         model: OverlayModel? = nil, advanced: AdvancedSettingsModel? = nil) {
        _settings = ObservedObject(wrappedValue: settings)
        self.refreshes = refreshes
        self.openOverview = openOverview
        self.model = model
        _advanced = StateObject(wrappedValue: advanced ?? AdvancedSettingsModel())
    }

    /// The GPU steppers' reach, as the Settings window had it; 1 W is skipped (oMLX's floor is 2).
    private static let wattsMax = 60

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            NotchSettingsChrome.card { statusCard }
            if let state = advanced.state {
                Group {
                    NotchSettingsChrome.groupTitle("Model folders")
                    NotchSettingsChrome.card { folders(state) }
                    NotchSettingsChrome.groupTitle("GPU power limits")
                    NotchSettingsChrome.card { gpu(state) }
                }
                .disabled(advanced.busy)
            }
            NotchSettingsChrome.groupTitle("Sampling")
            NotchSettingsChrome.card { NotchSettingsSampling(refreshes: refreshes, advanced: advanced) }
            if let model {
                NotchSettingsChrome.groupTitle("Idle & memory")
                NotchSettingsPower(model: model, settings: settings, refreshes: refreshes,
                                   preset: NotchSettingsPreset(), part: .more)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .task {
            guard refreshes else { return }
            await advanced.refresh()
            checked = true
        }
    }

    // MARK: Status

    @ViewBuilder private var statusCard: some View {
        NotchSettingsRow("Engine & tuning",
                         help: "Model folders, GPU power limits, sampling overrides, idle unloading, and Model memory.",
                         detailLines: nil) {
            if advanced.state != nil {
                Text("Folders, GPU limits, sampling overrides, idle unloading, and memory.")
            } else {
                NotchSettingsChrome.status(advanced.loading || (refreshes && !checked) ? "Checking…" : "Not confirmed",
                                           symbol: "questionmark.circle")
            }
        } control: {
            if advanced.busy || advanced.loading {
                NotchSettingsChrome.spinner
            } else if advanced.state == nil {
                NotchSettingsChrome.pill("Check") {
                    acted = nil
                    Task {
                        await advanced.refresh()
                        checked = true
                    }
                }
                .disabled(!refreshes)
                .accessibilityLabel("Check Engine & tuning settings")
                .help("Ask Harbor for its model folders and GPU power limits")
            }
        }
        if advanced.busy {
            NotchSettingsChrome.note("Saving · waiting for confirmation…")
        }
        problemNote(nil)
    }

    /// The last refusal, in the card it belongs to (`nil`: the status card).
    @ViewBuilder private func problemNote(_ part: AdvancedSettingsModel.Section?) -> some View {
        if let problem = advanced.problem, acted == part || (part == nil && advanced.state == nil) {
            NotchSettingsChrome.note(problem, tone: .bad)
                .accessibilityLabel("Problem: \(problem)")
        }
    }

    /// Restarts the service, then reads the folders again until the engine uses them.
    private func restartNow() {
        guard !restarting else { return }
        restarting = true
        restartProblem = nil
        Task {
            let done = await HarborServiceRestart.now {
                await advanced.refresh()
                return advanced.state.map { !$0.restartRequired } ?? false
            }
            restarting = false
            if !done { restartProblem = HarborServiceRestart.stillWaiting }
        }
    }

    // MARK: Model folders

    @ViewBuilder private func folders(_ state: AdvancedSettingsState) -> some View {
        NotchSettingsRow("Model folders", help: "Where the built-in engine looks for models.", detailLines: nil) {
            Text(state.foldersApply
                 ? "The built-in engine lists the models in every folder here. Downloads always go to Harbor's own folder."
                 : "Harbor is using your own oMLX app, which keeps its own folders. These apply to the built-in engine.")
        } control: {
            if state.customFolders {
                NotchSettingsChrome.pill("Use the usual folders") {
                    acted = .folders
                    advanced.useUsualFolders()
                }
                .help("Go back to the usual oMLX folders found on this Mac")
            }
        }
        if state.restartRequired || restarting {
            NotchSettingsChrome.restartNote("Restart Harbor to use the new folders.", restarting: restarting,
                                            problem: restartProblem, restart: restartNow)
                .disabled(!refreshes)
        }
        ForEach(Array(state.folders.enumerated()), id: \.element.id) { index, folder in
            NotchSettingsChrome.hairline
            folderRow(folder, title: folderTitle(folder, index: index))
        }
        NotchSettingsChrome.hairline
        addFolderRow(state)
        problemNote(.folders)
    }

    private func folderRow(_ folder: AdvancedSettingsState.Folder, title: String) -> some View {
        NotchSettingsRow(title, help: folder.path, detailLines: nil) {
            VStack(alignment: .leading, spacing: 2) {
                Text(folder.path).textSelection(.enabled)
                Text(folderModels(folder)).foregroundStyle(folder.available ? Theme.textMuted : Theme.warn)
            }
        } control: {
            HStack(spacing: 6) {
                if folder.available {
                    NotchSettingsChrome.pill("Show in Finder") {
                        NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: folder.path)])
                    }
                    .accessibilityLabel("Show \(title) in Finder")
                }
                if !folder.own {
                    NotchSettingsChrome.dangerPill("Remove") {
                        acted = .folders
                        advanced.removeFolder(folder.path)
                    }
                    .accessibilityLabel("Remove \(title)")
                    .accessibilityValue(folder.path)
                    .help("Stop listing the models in \(folder.path). Nothing is deleted.")
                }
            }
        }
    }

    /// A folder is typed as a full path: the panel can't show the system folder picker.
    @ViewBuilder private func addFolderRow(_ state: AdvancedSettingsState) -> some View {
        let typed = !advanced.folderPath.trimmingCharacters(in: .whitespaces).isEmpty
        VStack(alignment: .leading, spacing: 8) {
            VStack(alignment: .leading, spacing: 2) {
                Text("Add a folder").font(.harbor(.reading, weight: .medium)).foregroundStyle(Theme.textPrimary)
                Text(state.chosenFolders.isEmpty
                     ? "Type the full path of a folder that holds oMLX models. The first one you add is the model folder."
                     : "Type the full path of a folder that holds oMLX models. Add lists it too; Use as model folder replaces the model folder.")
                    .font(.harbor(.body)).foregroundStyle(Theme.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            NotchSettingsChrome.field("/Volumes/Models", text: $advanced.folderPath, label: "Folder path",
                                      width: nil, monospaced: true)
                .onSubmit {
                    guard typed else { return }
                    acted = .folders
                    advanced.addFolder(advanced.folderPath)
                }
            SetupFlowLayout(spacing: 6) {
                NotchSettingsChrome.pill("Add", primary: true) {
                    acted = .folders
                    advanced.addFolder(advanced.folderPath)
                }
                .disabled(!typed)
                .accessibilityLabel("Add folder")
                if !state.chosenFolders.isEmpty {
                    NotchSettingsChrome.pill("Use as model folder") {
                        acted = .folders
                        advanced.changeModelFolder(advanced.folderPath)
                    }
                    .disabled(!typed)
                    .help("Replace the model folder with this one; the other folders stay")
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.horizontal, NotchSettingsChrome.inset).padding(.vertical, 11)
        .accessibilityElement(children: .contain)
    }

    /// Harbor's own folders are listed first, where downloads go, and, with the encrypted vault
    /// on, last: models an older Harbor let the engine download into the vault, which never get
    /// downloads (service/advanced_settings.folder_listing). Only the first is Harbor's downloads.
    private func folderTitle(_ folder: AdvancedSettingsState.Folder, index: Int) -> String {
        if folder.own {
            return index == 0 ? "Harbor's downloads" : "Left in the vault (not used for downloads)"
        }
        return index == 1 ? "Model folder" : "Other folder"
    }

    private func folderModels(_ folder: AdvancedSettingsState.Folder) -> String {
        if !folder.available { return "Not found. Connect the disk or remove the folder." }
        switch folder.models.count {
        case 0: return "No models found."
        case 1...4: return folder.models.map(OverlayModel.abbrev).joined(separator: ", ")
        default:
            return folder.models.prefix(3).map(OverlayModel.abbrev).joined(separator: ", ")
                + " and \(folder.models.count - 3) more"
        }
    }

    // MARK: GPU power

    @ViewBuilder private func gpu(_ state: AdvancedSettingsState) -> some View {
        NotchSettingsRow("GPU power limits", help: "What Harbor's work may draw from the GPU.", detailLines: nil) {
            Text(gpuCaption(state))
        }
        NotchSettingsChrome.hairline
        wattsRow("On battery", detail: "Replies and the Brief while on battery",
                 value: $advanced.batteryWatts, saved: state.batteryWatts)
        NotchSettingsChrome.hairline
        wattsRow("Background", detail: "Background work, and the Brief while you're away",
                 value: $advanced.backgroundWatts, saved: state.backgroundWatts)
        NotchSettingsChrome.hairline
        HStack(spacing: 6) {
            NotchSettingsChrome.pill("Save limits", primary: true) {
                acted = .gpu
                advanced.saveGPU()
            }
            .disabled(advanced.batteryWatts == state.batteryWatts && advanced.backgroundWatts == state.backgroundWatts)
            Spacer(minLength: 0)
        }
        .padding(.horizontal, NotchSettingsChrome.inset).padding(.vertical, 11)
        problemNote(.gpu)
    }

    private func gpuCaption(_ state: AdvancedSettingsState) -> String {
        if !state.gpuApplies { return "These limits apply only to Harbor's built-in engine." }
        if !state.savePower { return "Save power is off in Models (Power & memory), so no limit applies now. 0 W means no limit." }
        return "Harbor's work runs under these limits when other apps aren't using the GPU. 0 W means no limit."
    }

    private static func watts(_ value: Int) -> String { value == 0 ? "No limit" : "\(value) W" }

    /// A limit in whole watts. A change waits for Save limits, and the row says so.
    private func wattsRow(_ title: String, detail: String, value: Binding<Int>, saved: Int) -> some View {
        let current = value.wrappedValue
        return NotchSettingsRow(title, help: detail, detailLines: nil) {
            Text(current == saved ? detail : "\(detail). Not saved yet; saved: \(Self.watts(saved)).")
        } control: {
            NotchSettingsChrome.stepper(
                Self.watts(current), label: title,
                decrease: current > 0 ? { value.wrappedValue = current <= 2 ? 0 : current - 1 } : nil,
                increase: current < Self.wattsMax ? { value.wrappedValue = current == 0 ? 2 : current + 1 } : nil)
        }
    }
}

/// Models › Sampling, on the Models page under the model for each kind of work: temperature,
/// top-p and top-k for replies on this Mac's engine. Nothing shows as a value until the
/// service has confirmed it (`/settings/advanced`), and a save waits for its answer.
struct NotchSettingsSampling: View {
    /// Off only in the render fixtures, which never contact the service.
    let refreshes: Bool
    @ObservedObject var advanced: AdvancedSettingsModel
    /// This card's first read has come back, answered or not.
    @State private var checked = false

    /// Observes the parent's `AdvancedSettingsModel` so Models › Engine & tuning doesn't
    /// create a duplicate model or fire a second `GET /settings/advanced`.
    init(refreshes: Bool, advanced: AdvancedSettingsModel) {
        self.refreshes = refreshes
        _advanced = ObservedObject(wrappedValue: advanced)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            if let state = advanced.state {
                sampling(state).disabled(advanced.busy)
            } else {
                NotchSettingsRow("Sampling", help: "How varied replies on this Mac's engine are.", detailLines: nil) {
                    NotchSettingsChrome.status(advanced.loading || (refreshes && !checked) ? "Checking…" : "Not confirmed",
                                               symbol: "questionmark.circle")
                } control: {
                    if advanced.loading {
                        NotchSettingsChrome.spinner
                    } else {
                        NotchSettingsChrome.pill("Check") {
                            Task { await advanced.refresh(); checked = true }
                        }
                        .disabled(!refreshes)
                        .accessibilityLabel("Check sampling")
                    }
                }
                if let problem = advanced.problem {
                    NotchSettingsChrome.note(problem, tone: .bad)
                }
            }
        }
        .task {
            guard refreshes else { return }
            if advanced.state == nil && !advanced.loading {
                await advanced.refresh()
            }
            checked = true
        }
    }

    @ViewBuilder private func sampling(_ state: AdvancedSettingsState) -> some View {
        let t = AdvancedSettingsRules.temperature(advanced.temperatureText)
        let p = AdvancedSettingsRules.topP(advanced.topPText)
        let k = AdvancedSettingsRules.topK(advanced.topKText)
        NotchSettingsRow("Sampling", help: "How varied replies on this Mac's engine are.", detailLines: nil) {
            Text("How varied replies on this Mac's engine are. Leave a box empty to use the model's own setting.")
        } control: {
            if advanced.busy { NotchSettingsChrome.spinner }
        }
        NotchSettingsChrome.hairline
        samplingRow("Temperature", hint: "0–2", text: $advanced.temperatureText,
                    saved: state.temperature.map { AdvancedSettingsRules.text($0) }, problem: t.problemText)
        NotchSettingsChrome.hairline
        samplingRow("Top-p", hint: "0–1", text: $advanced.topPText,
                    saved: state.topP.map { AdvancedSettingsRules.text($0) }, problem: p.problemText)
        NotchSettingsChrome.hairline
        samplingRow("Top-k", hint: "0–1000", text: $advanced.topKText,
                    saved: state.topK.map(String.init), problem: k.problemText)
        NotchSettingsChrome.hairline
        SetupFlowLayout(spacing: 6) {
            NotchSettingsChrome.pill("Save sampling", primary: true) {
                advanced.saveSampling()
            }
            .disabled(t.problemText != nil || p.problemText != nil || k.problemText != nil)
            NotchSettingsChrome.pill("Use model defaults") {
                advanced.resetSampling()
            }
            .help("Clear all three and use each model's own settings")
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.horizontal, NotchSettingsChrome.inset).padding(.vertical, 11)
        if let problem = advanced.problem {
            NotchSettingsChrome.note(problem, tone: .bad)
                .accessibilityLabel("Problem: \(problem)")
        }
    }

    /// One sampling number: what the service saved, the box to type a new one, and
    /// why a typed value can't be used, in the same words the save would give.
    @ViewBuilder private func samplingRow(_ title: String, hint: String, text: Binding<String>,
                                          saved: String?, problem: String?) -> some View {
        NotchSettingsRow(title, help: "\(hint). Empty uses the model's own setting.") {
            Text(saved.map { "Saved: \($0)" } ?? "The model's own setting")
        } control: {
            NotchSettingsChrome.field(hint, text: text, label: title, width: 90)
                .onSubmit {
                    guard problem == nil else { return }
                    advanced.saveSampling()
                }
        }
        if let problem {
            NotchSettingsChrome.note(problem, tone: .bad)
        }
    }

}
