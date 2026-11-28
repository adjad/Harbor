import AppKit
import SwiftUI

/// Settings › Models › Advanced: the model for each use, the model folders, sampling and the
/// GPU power limits. Reads and writes `/settings/advanced` (the menus use `/config`, through
/// SettingsLoader, like the Models page). The rows show what the service confirmed.
@MainActor
final class AdvancedSettingsModel: ObservableObject {
    @Published private(set) var state: AdvancedSettingsState?
    @Published private(set) var loading = false
    @Published private(set) var busy = false
    /// The last refusal or failure, in the service's own words when it gave some.
    @Published var problem: String?
    @Published var temperatureText = ""
    @Published var topPText = ""
    @Published var topKText = ""
    @Published var batteryWatts = 15
    @Published var backgroundWatts = 10
    @Published var folderPath = ""

    func refresh() async {
        loading = true
        defer { loading = false }
        let url = HarborClient.baseURL.appendingPathComponent("settings/advanced")
        guard let (data, response) = try? await URLSession.shared.data(from: url),
              (response as? HTTPURLResponse)?.statusCode == 200,
              let read = AdvancedSettingsState(json: data) else {
            if state == nil { problem = "Harbor couldn't read these settings. Try again." }
            return
        }
        apply(read)
    }

    enum Section { case sampling, gpu, folders }

    /// Shows what the service confirmed. Only `sections` reset their typed values, so a save
    /// in one part never wipes what the person is typing in another.
    private func apply(_ read: AdvancedSettingsState, sections: Set<Section> = [.sampling, .gpu, .folders]) {
        state = read
        if sections.contains(.sampling) {
            temperatureText = AdvancedSettingsRules.text(read.temperature)
            topPText = AdvancedSettingsRules.text(read.topP)
            topKText = read.topK.map(String.init) ?? ""
        }
        if sections.contains(.gpu) {
            batteryWatts = read.batteryWatts
            backgroundWatts = read.backgroundWatts
        }
    }

    private func save(section: Section, _ body: [String: Any]) async {
        busy = true
        defer { busy = false }
        var req = URLRequest(url: HarborClient.baseURL.appendingPathComponent("settings/advanced"))
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try? JSONSerialization.data(withJSONObject: body)
        let reply = try? await URLSession.shared.data(for: req)
        let status = (reply?.1 as? HTTPURLResponse)?.statusCode
        if status == 200, let data = reply?.0, let read = AdvancedSettingsState(json: data) {
            problem = nil
            apply(read, sections: [section])
            NotificationCenter.default.post(name: .harborInferenceConfigurationChanged, object: nil)
        } else {
            // Nothing was saved; the typed values stay so the person can fix them.
            problem = AdvancedSettingsRules.problem(status: status, data: reply?.0)
        }
    }

    func saveSampling() {
        let t = AdvancedSettingsRules.temperature(temperatureText)
        let p = AdvancedSettingsRules.topP(topPText)
        let k = AdvancedSettingsRules.topK(topKText)
        for parsed in [t.problemText, p.problemText, k.problemText] {
            if let parsed { problem = parsed; return }
        }
        Task { await save(section: .sampling, AdvancedSettingsRules.samplingBody(temperature: t.number, topP: p.number, topK: k.number)) }
    }

    func resetSampling() {
        Task { await save(section: .sampling, AdvancedSettingsRules.samplingBody(temperature: nil, topP: nil, topK: nil)) }
    }

    func saveGPU() {
        if let p = AdvancedSettingsRules.gpuWattsProblem(batteryWatts, name: "On battery")
            ?? AdvancedSettingsRules.gpuWattsProblem(backgroundWatts, name: "Background") {
            problem = p
            return
        }
        Task { await save(section: .gpu, AdvancedSettingsRules.gpuBody(batteryWatts: batteryWatts, backgroundWatts: backgroundWatts)) }
    }

    private var ownFolder: String? { state?.folders.first(where: \.own)?.path }

    private func saveFolders(_ result: Result<[String], AdvancedSettingsRules.FolderProblem>) {
        switch result {
        case .failure(let why): problem = why.message
        case .success(let folders):
            folderPath = ""
            Task { await save(section: .folders, AdvancedSettingsRules.foldersBody(folders)) }
        }
    }

    func addFolder(_ path: String) {
        saveFolders(AdvancedSettingsRules.adding(path, to: state?.chosenFolders ?? [], own: ownFolder))
    }

    func changeModelFolder(_ path: String) {
        saveFolders(AdvancedSettingsRules.replacingFirst(with: path, in: state?.chosenFolders ?? [], own: ownFolder))
    }

    func removeFolder(_ path: String) {
        let rest = (state?.chosenFolders ?? []).filter { $0 != path }
        Task { await save(section: .folders, AdvancedSettingsRules.foldersBody(rest)) }
    }

    func useUsualFolders() {
        Task { await save(section: .folders, AdvancedSettingsRules.foldersBody(nil)) }
    }

    /// The system folder picker, as its own window (never a sheet on the panel).
    func pickFolder(_ then: @escaping (String) -> Void) {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.allowsMultipleSelection = false
        panel.prompt = "Use Folder"
        panel.message = "Pick a folder that holds oMLX models."
        NSApp.activate(ignoringOtherApps: true)
        panel.begin { answer in
            guard answer == .OK, let url = panel.url else { return }
            Task { @MainActor in then(url.path) }
        }
    }
}

private extension AdvancedSettingsRules.Parsed {
    var problemText: String? { if case .problem(let p) = self { return p } else { return nil } }
    var number: T? { if case .value(let v) = self { return v } else { return nil } }
}

struct AdvancedSettingsView: View {
    @ObservedObject var loader: SettingsLoader
    @StateObject private var model = AdvancedSettingsModel()

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("Advanced").font(.title3.weight(.medium))
            if let problem = model.problem {
                Text(problem)
                    .font(.caption)
                    .foregroundStyle(.orange)
                    .fixedSize(horizontal: false, vertical: true)
                    .accessibilityLabel("Problem: \(problem)")
            }
            roles
            Divider()
            if let state = model.state {
                folders(state)
                Divider()
                sampling
                Divider()
                gpu(state)
            } else if model.loading {
                ProgressView().controlSize(.small)
            }
        }
        .disabled(model.busy)
        .task { await model.refresh() }
    }

    // MARK: Models for each use

    private var roles: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("Model for each use").font(.system(size: 14, weight: .medium))
            ForEach(ModelUseGroups.all) { group in
                HStack {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(group.title).font(.system(size: 13))
                        Text(group.detail).font(.caption).foregroundStyle(.secondary)
                    }
                    Spacer()
                    if loader.roles.isEmpty {
                        Label("Model unknown", systemImage: "questionmark.circle")
                            .font(.system(size: 12, weight: .medium))
                            .foregroundStyle(.secondary)
                            .frame(width: 190, alignment: .trailing)
                    } else {
                        Picker("", selection: Binding(
                            get: { loader.selectedModel(for: group.primary) },
                            set: { loader.setGroup(group, $0) })) {
                            ForEach(loader.modelChoices(for: group), id: \.self) {
                                Text(OverlayModel.abbrev($0)).tag($0)
                            }
                        }
                        .pickerStyle(.menu)
                        .labelsHidden()
                        .frame(width: 190)
                        .accessibilityLabel(group.title)
                    }
                }
            }
            if let problem = loader.roleSaveProblem {
                Text(problem).font(.caption).foregroundStyle(.orange)
            }
        }
    }

    // MARK: Model folders

    @ViewBuilder private func folders(_ state: AdvancedSettingsState) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("Model folders").font(.system(size: 14, weight: .medium))
            Text(state.foldersApply
                 ? "The built-in engine lists the models in every folder here. Downloads always go to Harbor's own folder."
                 : "Harbor is using your own oMLX app, which keeps its own folders. These apply to the built-in engine.")
                .font(.caption).foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
            ForEach(Array(state.folders.enumerated()), id: \.element.id) { index, folder in
                HStack(alignment: .firstTextBaseline) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(folderTitle(folder, index: index)).font(.caption.weight(.medium))
                        Text(folder.path)
                            .font(.system(size: 12))
                            .lineLimit(1).truncationMode(.middle)
                            .textSelection(.enabled)
                        Text(folderModels(folder))
                            .font(.caption).foregroundStyle(.secondary)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    Spacer()
                    if !folder.own {
                        if index == 1 {
                            Button("Change…") { model.pickFolder { model.changeModelFolder($0) } }
                        }
                        Button("Remove") { model.removeFolder(folder.path) }
                    }
                }
            }
            HStack {
                TextField("/Volumes/Models", text: $model.folderPath)
                    .textFieldStyle(.roundedBorder)
                    .frame(width: 260)
                    .onSubmit { model.addFolder(model.folderPath) }
                Button("Add") { model.addFolder(model.folderPath) }
                    .disabled(model.folderPath.trimmingCharacters(in: .whitespaces).isEmpty)
                Button("Choose…") { model.pickFolder { model.addFolder($0) } }
                if state.customFolders {
                    Button("Use the usual folders") { model.useUsualFolders() }
                        .buttonStyle(.link)
                }
            }
            if state.restartRequired {
                Label("Restart Harbor to use the new folders.", systemImage: "arrow.clockwise")
                    .font(.caption).foregroundStyle(.orange)
            }
        }
    }

    private func folderTitle(_ folder: AdvancedSettingsState.Folder, index: Int) -> String {
        if folder.own { return "Harbor's downloads" }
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

    // MARK: Sampling

    private var sampling: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("Sampling").font(.system(size: 14, weight: .medium))
            Text("Used for replies on this Mac's engine. Leave a box empty to use the model's own setting.")
                .font(.caption).foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
            HStack(spacing: 14) {
                field("Temperature", "0–2", $model.temperatureText)
                field("Top-p", "0–1", $model.topPText)
                field("Top-k", "0–1000", $model.topKText)
            }
            HStack {
                Button("Save sampling") { model.saveSampling() }
                Button("Use model defaults") { model.resetSampling() }.buttonStyle(.link)
            }
        }
    }

    private func field(_ title: String, _ hint: String, _ text: Binding<String>) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(title).font(.caption.weight(.medium))
            TextField(hint, text: text)
                .textFieldStyle(.roundedBorder)
                .frame(width: 90)
                .accessibilityLabel(title)
        }
    }

    // MARK: GPU power

    @ViewBuilder private func gpu(_ state: AdvancedSettingsState) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("GPU power limits").font(.system(size: 14, weight: .medium))
            Text(gpuCaption(state))
                .font(.caption).foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
            wattsRow("On battery", "Replies and the Brief while on battery", $model.batteryWatts)
            wattsRow("Background", "Background work, and the Brief while you're away", $model.backgroundWatts)
            Button("Save limits") { model.saveGPU() }
        }
    }

    private func gpuCaption(_ state: AdvancedSettingsState) -> String {
        if !state.gpuApplies { return "These limits apply only to Harbor's built-in engine." }
        if !state.savePower { return "Save power is off in General, so no limit applies now. 0 W means no limit." }
        return "Harbor's work runs under these limits when other apps aren't using the GPU. 0 W means no limit."
    }

    private func wattsRow(_ title: String, _ detail: String, _ value: Binding<Int>) -> some View {
        HStack {
            VStack(alignment: .leading, spacing: 2) {
                Text(title).font(.system(size: 13))
                Text(detail).font(.caption).foregroundStyle(.secondary)
            }
            Spacer()
            Stepper(value: value, in: 0...60, step: 1) {
                Text(value.wrappedValue == 0 ? "No limit" : "\(value.wrappedValue) W")
                    .font(.system(size: 13, weight: .medium))
                    .frame(width: 64, alignment: .trailing)
            }
            .frame(width: 150)
            .accessibilityLabel(title)
        }
    }
}
