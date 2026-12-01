import Foundation

/// Settings › Models › Advanced, the pure part: what `GET /settings/advanced` says, the
/// same range checks the service makes (so a wrong value is refused before it is sent),
/// and the body of `POST /settings/advanced`. The service checks again and is the judge.
struct AdvancedSettingsState: Equatable {
    struct Folder: Equatable, Identifiable {
        var id: String { path }
        let path: String
        /// Harbor's own download folder: always listed first, never removed.
        let own: Bool
        let available: Bool
        let models: [String]
    }

    var temperature: Double?
    var topP: Double?
    var topK: Int?
    var batteryWatts: Int
    var backgroundWatts: Int
    var savePower: Bool
    /// False when the caps limit nothing here (the person's own oMLX app).
    var gpuApplies: Bool
    var folders: [Folder]
    /// The person chose the folders (false: the usual oMLX folders found on this Mac).
    var customFolders: Bool
    /// False when Harbor runs on the person's own oMLX app, which keeps its own folder list.
    var foldersApply: Bool
    var restartRequired: Bool

    /// The folders besides Harbor's own, in order: the first is the model folder.
    var chosenFolders: [String] { folders.filter { !$0.own }.map(\.path) }

    /// Every model found in the folders, once each, sorted.
    var modelsInFolders: [String] {
        Array(Set(folders.filter(\.available).flatMap(\.models))).sorted()
    }

    /// Nil when the reply is missing a part the section needs.
    init?(json data: Data) {
        guard let object = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any],
              let sampling = object["sampling"] as? [String: Any],
              let gpu = object["gpu"] as? [String: Any],
              let folderInfo = object["model_folders"] as? [String: Any],
              let rows = folderInfo["folders"] as? [[String: Any]],
              let battery = (gpu["battery_w"] as? NSNumber)?.intValue,
              let background = (gpu["background_w"] as? NSNumber)?.intValue else { return nil }
        temperature = (sampling["temperature"] as? NSNumber)?.doubleValue
        topP = (sampling["top_p"] as? NSNumber)?.doubleValue
        topK = (sampling["top_k"] as? NSNumber)?.intValue
        batteryWatts = battery
        backgroundWatts = background
        savePower = gpu["save_power"] as? Bool ?? true
        gpuApplies = gpu["applies"] as? Bool ?? true
        folders = rows.compactMap { row in
            guard let path = row["path"] as? String else { return nil }
            return Folder(path: path, own: row["own"] as? Bool ?? false,
                          available: row["available"] as? Bool ?? false,
                          models: (row["models"] as? [String]) ?? [])
        }
        customFolders = folderInfo["custom"] as? Bool ?? false
        foldersApply = folderInfo["applies"] as? Bool ?? true
        restartRequired = folderInfo["restart_required"] as? Bool ?? false
    }
}

enum AdvancedSettingsRules {
    static let temperatureRange = 0.0...2.0
    static let topPMax = 1.0
    static let topKRange = 0...1000
    static let gpuWattsRange = 2...1000
    static let maxFolders = 8

    /// A typed field: empty means the model's own setting (nil); otherwise the number,
    /// or the plain reason it can't be used.
    enum Parsed<T: Equatable>: Equatable {
        case modelDefault
        case value(T)
        case problem(String)
    }

    private static func number(_ text: String) -> Double? {
        let trimmed = text.trimmingCharacters(in: .whitespaces).replacingOccurrences(of: ",", with: ".")
        guard let value = Double(trimmed), value.isFinite else { return nil }
        return value
    }

    static func temperature(_ text: String) -> Parsed<Double> {
        if text.trimmingCharacters(in: .whitespaces).isEmpty { return .modelDefault }
        guard let value = number(text), temperatureRange.contains(value) else {
            return .problem("Temperature must be a number from 0 to 2.")
        }
        return .value(value)
    }

    static func topP(_ text: String) -> Parsed<Double> {
        if text.trimmingCharacters(in: .whitespaces).isEmpty { return .modelDefault }
        guard let value = number(text), value > 0, value <= topPMax else {
            return .problem("Top-p must be more than 0 and at most 1.")
        }
        return .value(value)
    }

    static func topK(_ text: String) -> Parsed<Int> {
        let trimmed = text.trimmingCharacters(in: .whitespaces)
        if trimmed.isEmpty { return .modelDefault }
        guard let value = Int(trimmed), topKRange.contains(value) else {
            return .problem("Top-k must be a whole number from 0 to 1000 (0 means no limit).")
        }
        return .value(value)
    }

    /// 0 is no limit; otherwise oMLX's own 2–1000 W.
    static func gpuWattsProblem(_ watts: Int, name: String) -> String? {
        watts == 0 || gpuWattsRange.contains(watts)
            ? nil : "\(name) GPU limit must be 0 (no limit) or 2–1000 W."
    }

    /// The folders after adding `path`, or the plain reason it can't be added.
    static func adding(_ path: String, to folders: [String], own: String?) -> Result<[String], FolderProblem> {
        let clean = (path as NSString).standardizingPath
        guard clean.hasPrefix("/") else { return .failure(.notAbsolute) }
        if let own, (own as NSString).standardizingPath == clean { return .failure(.own) }
        if folders.contains(where: { ($0 as NSString).standardizingPath == clean }) {
            return .failure(.duplicate)
        }
        guard folders.count < maxFolders else { return .failure(.tooMany) }
        return .success(folders + [clean])
    }

    /// The folders with the model folder (the first) replaced by `path`.
    static func replacingFirst(with path: String, in folders: [String], own: String?) -> Result<[String], FolderProblem> {
        let rest = Array(folders.dropFirst())
        switch adding(path, to: rest, own: own) {
        case .failure(let problem): return .failure(problem)
        case .success(let added): return .success([added.last!] + rest)
        }
    }

    enum FolderProblem: Error, Equatable {
        case notAbsolute, own, duplicate, tooMany
        var message: String {
            switch self {
            case .notAbsolute: return "Use the full path of the model folder."
            case .own: return "That is Harbor's own model folder; it is always listed."
            case .duplicate: return "That folder is already listed."
            case .tooMany: return "Harbor can list at most 8 model folders."
            }
        }
    }

    /// The body for one Sampling save: a nil value sends JSON null (back to the model's own).
    static func samplingBody(temperature: Double?, topP: Double?, topK: Int?) -> [String: Any] {
        ["sampling": ["temperature": temperature.map { $0 as Any } ?? NSNull(),
                      "top_p": topP.map { $0 as Any } ?? NSNull(),
                      "top_k": topK.map { $0 as Any } ?? NSNull()]]
    }

    static func gpuBody(batteryWatts: Int, backgroundWatts: Int) -> [String: Any] {
        ["gpu": ["battery_w": batteryWatts, "background_w": backgroundWatts]]
    }

    /// nil folders: back to the usual oMLX folders.
    static func foldersBody(_ folders: [String]?) -> [String: Any] {
        ["model_folders": folders.map { $0 as Any } ?? NSNull()]
    }

    /// The service's plain refusal (a 400's `detail`), or a generic line.
    static func problem(status: Int?, data: Data?) -> String {
        if let data, let object = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any],
           let detail = object["detail"] as? String, !detail.isEmpty, status == 400 {
            return detail
        }
        return "Harbor couldn't save that. Try again."
    }

    /// A short form for a stored number: 0.8, not 0.800000001.
    static func text(_ value: Double?) -> String {
        guard let value else { return "" }
        var shown = String(format: "%.3f", value)
        while shown.hasSuffix("0") { shown.removeLast() }
        if shown.hasSuffix(".") { shown.removeLast() }
        return shown
    }
}
