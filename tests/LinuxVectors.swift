// Records what the app's Foundation-only logic answers, so the Linux ports in
// linux/harbor_shell/logic can be held to it (docs/linux/DESIGN.md, section 12).
//
// A check program wraps the calls it already makes:
//
//     check(vector("DayTimeline.length", ["minutes": 25], DayTimeline.length(25)) == "25 min", "…")
//
// and ends with LinuxVectors.finish("notch_day", floor: 2300), the floor a little under its real count. With HARBOR_VECTORS_WRITE naming a folder, that
// writes <folder>/<name>.json (scripts/export_linux_vectors.sh). Otherwise it compares what it
// recorded with tests/linux/vectors/<name>.json and fails when they differ, so a change to the
// app's behaviour says that the Linux port has to follow.
//
// Test code only. Nothing here is compiled into the app.
import Foundation

/// Records one call and hands its answer back unchanged.
@discardableResult
func vector<T>(_ call: String, _ args: KeyValuePairs<String, Any?>, _ result: T) -> T {
    LinuxVectors.record(call, args, result)
    return result
}

/// Stands in for a closure argument: the Python test supplies its own function of that name.
struct VectorFunction { let name: String }

enum LinuxVectors {
    private static var cases: [String] = []
    private static var seen = Set<String>()

    static func record(_ call: String, _ args: KeyValuePairs<String, Any?>, _ result: Any) {
        var fields: [String: Any] = [:]
        for (name, value) in args { fields[name] = json(value as Any) }
        let text = line(["call": call, "args": fields, "result": json(result)])
        if seen.insert(text).inserted { cases.append(text) }
    }

    /// Writes the cases or compares them, and starts again for the next file. `systemData` is for
    /// answers that come from macOS and not from Harbor: another macOS may differ, so that is only said.
    static func finish(_ name: String, floor: Int, systemData: Bool = false) {
        let recorded = cases
        cases = []
        seen = []
        guard recorded.count >= floor else {
            fail("\(name): only \(recorded.count) Linux vectors were recorded, expected at least \(floor)")
        }
        let body = "[\n" + recorded.joined(separator: ",\n") + "\n]\n"
        let environment = ProcessInfo.processInfo.environment
        if let folder = environment["HARBOR_VECTORS_WRITE"], !folder.isEmpty {
            do {
                try body.write(toFile: folder + "/" + name + ".json", atomically: false, encoding: .utf8)
            } catch { fail("\(name): could not write the Linux vectors: \(error)") }
            print("Linux vectors: wrote \(recorded.count) cases to \(name).json")
            return
        }
        // Every runner starts in the repository, so no file means no check, not a pass.
        guard let kept = try? String(contentsOfFile: "tests/linux/vectors/" + name + ".json", encoding: .utf8) else {
            fail("tests/linux/vectors/\(name).json is missing or unreadable, so nothing was compared. " +
                 "Run the check from the repository, or record it with scripts/export_linux_vectors.sh.")
        }
        guard kept != body else {
            print("Linux vectors: \(name).json matches, \(recorded.count) cases")
            return
        }
        let old = Set(kept.split(separator: "\n").map { $0.hasSuffix(",") ? String($0.dropLast()) : String($0) })
        let changed = recorded.first { !old.contains($0) } ?? "a case was removed or moved"
        if systemData && recorded.count == old.count - 2 {     // the file's brackets are two lines more
            print("Linux vectors: this macOS answers \(name).json differently: \(changed.prefix(200))")
            return
        }
        fail("""
            \(name).json no longer matches the app. Port the change to linux/harbor_shell/logic, \
            then run scripts/export_linux_vectors.sh. First difference: \(changed.prefix(600))
            """)
    }

    private static func fail(_ message: String) -> Never {
        fputs("FAIL: Linux vectors: \(message)\n", stderr)
        exit(1)
    }

    private static func line(_ value: Any) -> String {
        guard let data = try? JSONSerialization.data(withJSONObject: value, options: [.sortedKeys, .withoutEscapingSlashes, .fragmentsAllowed]),
              let text = String(data: data, encoding: .utf8) else { fail("a recorded value is not JSON: \(value)") }
        return text
    }

    /// A value as JSON: structs by stored property, enums by case name (or {case: payload}),
    /// tuples by label (or as an array), sets in a fixed order.
    static func json(_ value: Any) -> Any {
        switch value {
        case let v as VectorFunction: return ["$function": v.name]
        case let v as Bool: return v
        case let v as Int: return v
        case let v as Int64: return v
        case let v as Double:
            guard v.isFinite else { return ["$double": "\(v)"] }
            return v == v.rounded() && abs(v) < 9e15 ? Int64(v) as Any : v as Any
        case let v as String: return v.replacingOccurrences(of: "Files & Folders", with: "Full Disk Access")
        case let v as Substring: return String(v).replacingOccurrences(of: "Files & Folders", with: "Full Disk Access")
        case let v as Character: return String(v)
        case let v as Date: return ["$date": v.timeIntervalSince1970]
        case let v as URL: return v.absoluteString
        case let v as Data: return String(decoding: v, as: UTF8.self)
        case let v as TimeZone: return v.identifier
        case let v as Locale: return v.identifier
        default: break
        }
        let mirror = Mirror(reflecting: value)
        switch mirror.displayStyle {
        case .optional:
            return mirror.children.first.map { json($0.value) } ?? NSNull()
        case .collection:
            return mirror.children.map { json($0.value) }
        case .set:
            return mirror.children.map { json($0.value) }.sorted { line($0) < line($1) }
        case .dictionary:
            var fields: [String: Any] = [:]
            for child in mirror.children {
                let pair = Mirror(reflecting: child.value).children.map(\.value)
                guard pair.count == 2 else { continue }
                fields[pair[0] as? String ?? "\(json(pair[0]))"] = json(pair[1])
            }
            return fields
        case .enum:
            guard let payload = mirror.children.first, let name = payload.label else { return "\(value)" }
            return [name: json(payload.value)]
        case .tuple:
            let children = Array(mirror.children)
            if children.isEmpty { return NSNull() }
            if children.allSatisfy({ $0.label?.hasPrefix(".") ?? true }) { return children.map { json($0.value) } }
            return object(mirror)
        case .struct:
            return object(mirror)
        default:
            fail("cannot record a \(type(of: value))")
        }
    }

    private static func object(_ mirror: Mirror) -> Any {
        var fields: [String: Any] = [:]
        for child in mirror.children {
            guard let label = child.label else { continue }
            fields[label] = json(child.value)
        }
        return fields
    }
}
