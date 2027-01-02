import SwiftUI

/// Settings › Models › Advanced: the model folders, sampling and the GPU power limits, read
/// from and written to `/settings/advanced` (NotchSettingsModelsAdvanced draws them). The rows
/// show what the service confirmed; typed values wait here until they are saved.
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
        guard !loading else { return }
        loading = true
        defer { loading = false }
        let url = HarborClient.baseURL.appendingPathComponent("settings/advanced")
        guard let (data, response) = try? await URLSession.shared.data(from: url),
              (response as? HTTPURLResponse)?.statusCode == 200,
              let read = AdvancedSettingsState(json: data) else {
            if state == nil { problem = "Harbor couldn't read these settings. Try again." }
            return
        }
        // The only problem a first read leaves is that it failed; it answered now.
        if state == nil { problem = nil }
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

    /// True when the service confirmed the save (the typed values were taken).
    @discardableResult
    private func save(section: Section, _ body: [String: Any]) async -> Bool {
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
            return true
        } else {
            // Nothing was saved; the typed values stay so the person can fix them.
            problem = AdvancedSettingsRules.problem(status: status, data: reply?.0)
            return false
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

    func resetSamplingAndConfirm() async -> Bool {
        await save(section: .sampling, AdvancedSettingsRules.samplingBody(temperature: nil, topP: nil, topK: nil))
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
            // The typed path stays until the service takes it, so a refused path can be fixed.
            Task { if await save(section: .folders, AdvancedSettingsRules.foldersBody(folders)) { folderPath = "" } }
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

    #if HARBOR_NOTCH_QA
    /// The render fixtures' confirmed state, without asking the service.
    func qaShow(_ read: AdvancedSettingsState) { apply(read) }
    #endif
}

/// The typed field's refusal, or its number (nil for the model's own setting).
extension AdvancedSettingsRules.Parsed {
    var problemText: String? { if case .problem(let p) = self { return p } else { return nil } }
    var number: T? { if case .value(let v) = self { return v } else { return nil } }
}
