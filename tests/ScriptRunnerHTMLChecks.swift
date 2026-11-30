import Foundation

// The HTML a code block's "Open in Safari" writes (app/Sources/HarborApp/ScriptRunner.swift).
// Compile with ScriptRunner.swift only: swiftc -parse-as-library ScriptRunner.swift
// tests/ScriptRunnerHTMLChecks.swift. Opens nothing; writes only under a fresh temp folder.
@main struct ScriptRunnerHTMLChecks {
    static func check(_ ok: Bool, _ message: String) { precondition(ok, "html block: " + message) }

    static func main() {
        let meta = "<meta http-equiv=\"Content-Security-Policy\" content=\"\(ScriptRunner.htmlPolicy)\">"
        check(!ScriptRunner.htmlPolicy.contains("script-src") && ScriptRunner.htmlPolicy.contains("default-src 'none'"),
              "script stays off")

        let plain = ScriptRunner.lockedDownHTML("<p>Hi</p>")
        check(plain.hasPrefix(meta), "the policy is the first thing in a page with no doctype")
        check(plain.hasSuffix("<p>Hi</p>"), "the page itself follows")

        let doc = ScriptRunner.lockedDownHTML("\n<!DOCTYPE html><html><head><title>T</title></head></html>")
        check(doc.hasPrefix("<!DOCTYPE html>" + meta), "after the doctype, so standards mode holds")
        check(doc.contains("<html><head><title>T</title>"), "the rest is unchanged")

        let refresh = ScriptRunner.lockedDownHTML(
            "<meta HTTP-EQUIV=\"refresh\" content=\"0;url=https://example.invalid/?q=x\"><p>x</p>")
        check(!refresh.lowercased().replacingOccurrences(of: meta.lowercased(), with: "")
                  .replacingOccurrences(of: "<meta http-equiv=\"x-dns-prefetch-control\" content=\"off\">", with: "")
                  .contains("http-equiv"),
              "no http-equiv of the page's own survives, whatever its case")

        let base = FileManager.default.temporaryDirectory
            .appendingPathComponent("harbor-html-check-\(UUID().uuidString)", isDirectory: true)
        try? FileManager.default.createDirectory(at: base, withIntermediateDirectories: false)
        defer { try? FileManager.default.removeItem(at: base) }
        guard let path = ScriptRunner.writeTemp("<p>x</p>", ext: "html", in: base) else {
            check(false, "the page is written"); return
        }
        let fm = FileManager.default
        let dir = (path as NSString).deletingLastPathComponent
        check((dir as NSString).deletingLastPathComponent == base.path, "in its own folder under the base")
        check(((try? fm.attributesOfItem(atPath: dir))?[.posixPermissions] as? Int) == 0o700, "folder is owner-only")
        check(((try? fm.attributesOfItem(atPath: path))?[.posixPermissions] as? Int) == 0o600, "file is owner-only")
        check(fm.contents(atPath: path) == Data("<p>x</p>".utf8), "exact content")
        print("ScriptRunner HTML: locked-down page and private temp file checks passed")
    }
}
