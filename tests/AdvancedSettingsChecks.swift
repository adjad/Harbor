import Foundation

/// AdvancedSettings: Settings › Models › Advanced reads the service's state, refuses the
/// same out-of-range values the service does, and builds its save bodies. Invented paths and
/// model names only. Pure.
@main
struct AdvancedSettingsChecks {
    static func main() {
        var count = 0, failed = 0
        func check(_ c: Bool, _ m: String) { count += 1; if !c { failed += 1; print("FAIL: \(m)") } }
        typealias R = AdvancedSettingsRules

        // Reading GET /settings/advanced.
        let reply = """
        {"sampling": {"temperature": 0.7, "top_p": null, "top_k": 40},
         "gpu": {"battery_w": 15, "background_w": 0, "save_power": true, "applies": true},
         "model_folders": {"custom": true, "applies": true, "restart_required": true,
           "folders": [
             {"path": "/Invented/Harbor/models", "own": true, "available": true, "models": ["Invented-Own-4B"]},
             {"path": "/Volumes/Invented Disk/Models", "own": false, "available": true,
              "models": ["Invented-Alpha-7B", "Invented-Own-4B"]},
             {"path": "/Volumes/Gone/Models", "own": false, "available": false, "models": []}]},
         "limits": {}}
        """.data(using: .utf8)!
        if let state = AdvancedSettingsState(json: reply) {
            check(state.temperature == 0.7 && state.topP == nil && state.topK == 40, "sampling read back")
            check(state.batteryWatts == 15 && state.backgroundWatts == 0, "GPU caps read back")
            check(state.chosenFolders == ["/Volumes/Invented Disk/Models", "/Volumes/Gone/Models"],
                  "chosen folders, own folder left out: \(state.chosenFolders)")
            check(state.modelsInFolders == ["Invented-Alpha-7B", "Invented-Own-4B"],
                  "models from every folder, once each: \(state.modelsInFolders)")
            check(state.customFolders && state.foldersApply && state.restartRequired, "folder flags")
        } else {
            check(false, "a full reply parses")
        }
        check(AdvancedSettingsState(json: Data("{\"sampling\": {}}".utf8)) == nil, "an incomplete reply is nil")
        check(AdvancedSettingsState(json: Data("not json".utf8)) == nil, "garbage is nil")

        // Sampling fields: empty is the model's own setting; out of range is refused plainly.
        check(R.temperature("") == .modelDefault, "empty temperature is the model's own")
        check(R.temperature("0.8") == .value(0.8), "0.8 is fine")
        check(R.temperature("0,5") == .value(0.5), "a comma decimal is read")
        check(R.temperature("2") == .value(2), "2 is the top of the range")
        check(R.temperature("2.1") == .problem("Temperature must be a number from 0 to 2."), "2.1 refused")
        check(R.temperature("-1") == .problem("Temperature must be a number from 0 to 2."), "negative refused")
        check(R.temperature("warm") == .problem("Temperature must be a number from 0 to 2."), "text refused")
        check(R.topP("1") == .value(1), "top-p 1 is fine")
        check(R.topP("0") == .problem("Top-p must be more than 0 and at most 1."), "top-p 0 refused")
        check(R.topP("1.5") == .problem("Top-p must be more than 0 and at most 1."), "top-p 1.5 refused")
        check(R.topK("0") == .value(0), "top-k 0 is no limit")
        check(R.topK("64") == .value(64), "top-k 64 is fine")
        check(R.topK("6.5") == .problem("Top-k must be a whole number from 0 to 1000 (0 means no limit)."),
              "fractional top-k refused")
        check(R.topK("1001") != .value(1001), "top-k above 1000 refused")

        // GPU caps: 0 or 2–1000 W.
        check(R.gpuWattsProblem(0, name: "On battery") == nil, "0 W is no limit")
        check(R.gpuWattsProblem(15, name: "On battery") == nil, "15 W is fine")
        check(R.gpuWattsProblem(1, name: "On battery") == "On battery GPU limit must be 0 (no limit) or 2–1000 W.",
              "1 W refused")
        check(R.gpuWattsProblem(1001, name: "Background") != nil, "1001 W refused")

        // Folders.
        let own = "/Invented/Harbor/models"
        check(R.adding("/Volumes/A/Models/", to: [], own: own) == .success(["/Volumes/A/Models"]),
              "a folder is added, trailing slash dropped")
        check(R.adding("relative", to: [], own: own) == .failure(.notAbsolute), "relative refused")
        check(R.adding(own, to: [], own: own) == .failure(.own), "Harbor's own folder refused")
        check(R.adding("/Volumes/A/Models", to: ["/Volumes/A/Models"], own: own) == .failure(.duplicate),
              "a duplicate refused")
        let eight = (1...8).map { "/Volumes/D\($0)" }
        check(R.adding("/Volumes/D9", to: eight, own: own) == .failure(.tooMany), "a ninth folder refused")
        check(R.replacingFirst(with: "/Volumes/New", in: ["/Volumes/Old", "/Volumes/B"], own: own)
              == .success(["/Volumes/New", "/Volumes/B"]), "changing the model folder keeps the others")
        check(R.replacingFirst(with: "/Volumes/B", in: ["/Volumes/Old", "/Volumes/B"], own: own)
              == .failure(.duplicate), "changing it to one already listed is refused")

        // Bodies.
        let sampling = R.samplingBody(temperature: 0.6, topP: nil, topK: 20)["sampling"] as? [String: Any]
        check(sampling?["temperature"] as? Double == 0.6 && sampling?["top_p"] is NSNull
              && sampling?["top_k"] as? Int == 20, "sampling body sends null for the model's own")
        let gpu = R.gpuBody(batteryWatts: 12, backgroundWatts: 0)["gpu"] as? [String: Int]
        check(gpu == ["battery_w": 12, "background_w": 0], "GPU body")
        check(R.foldersBody(nil)["model_folders"] is NSNull, "the usual folders send null")
        check(R.foldersBody(["/Volumes/A"])["model_folders"] as? [String] == ["/Volumes/A"], "folders body")
        check(JSONSerialization.isValidJSONObject(R.samplingBody(temperature: nil, topP: nil, topK: nil)),
              "bodies serialise")

        // The service's refusal is shown as is; anything else is a generic line.
        let refusal = Data("{\"detail\": \"Top-p must be more than 0 and at most 1.\"}".utf8)
        check(R.problem(status: 400, data: refusal) == "Top-p must be more than 0 and at most 1.", "400 detail shown")
        check(R.problem(status: 500, data: refusal) == "Harbor couldn't save that. Try again.", "500 is generic")
        check(R.problem(status: nil, data: nil) == "Harbor couldn't save that. Try again.", "no reply is generic")
        check(R.text(0.8000001) == "0.8" && R.text(1) == "1" && R.text(nil) == "", "short numbers")

        print("AdvancedSettingsChecks: \(count) checks, \(failed) failed")
        if failed > 0 { exit(1) }
    }
}
