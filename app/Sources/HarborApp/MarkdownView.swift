import SwiftUI

/// The colors and body size MarkdownView draws with. The default is the notch
/// panel's monochrome look; other surfaces (the Chat window) set their own
/// through the environment instead of forking the renderer.
struct MarkdownPalette {
    var text: Color
    var secondary: Color
    var muted: Color
    var chipFill: Color
    var chipStroke: Color
    var hairline: Color
    var codeFill: Color
    var tableFill: Color
    var bodySize: CGFloat = 14
    /// Multiplier for the renderer's fixed sizes (code, tables, chips), so a
    /// surface's palette can follow the Text size setting.
    var fontScale: CGFloat = 1
    /// The typeface of running text (paragraphs and list items). Answers read in
    /// a rounded face; code, tables and chips keep their own designs.
    var design: Font.Design = .default

    /// Computed so the colors and sizes follow Increase Contrast and the
    /// Text size setting at the moment the view is built.
    static var notch: MarkdownPalette {
        var p = MarkdownPalette(
            text: Theme.textPrimary, secondary: Theme.textSecondary, muted: Theme.textMuted,
            chipFill: Theme.chipFill, chipStroke: Theme.chipStroke, hairline: Theme.hairline,
            codeFill: Color.white.opacity(0.06), tableFill: Color.white.opacity(0.04))
        p.fontScale = Theme.textScale
        p.bodySize = 14 * Theme.textScale
        p.design = .rounded
        return p
    }

    /// A fixed-size font scaled for this palette's surface.
    func font(_ size: CGFloat, weight: Font.Weight = .regular, design: Font.Design = .default) -> Font {
        .system(size: size * fontScale, weight: weight, design: design)
    }
}

private struct MarkdownPaletteKey: EnvironmentKey {
    static var defaultValue: MarkdownPalette { MarkdownPalette.notch }
}

extension EnvironmentValues {
    var markdownPalette: MarkdownPalette {
        get { self[MarkdownPaletteKey.self] }
        set { self[MarkdownPaletteKey.self] = newValue }
    }
}

/// What a streaming answer shows while it is still being written.
enum StreamingMarkdown {
    /// A streaming answer without a bold marker still waiting for its pair:
    /// "is **Worksheet 3 for" showed the raw asterisks until the closing pair
    /// arrived, then flipped to bold. The words show plain until it does.
    /// Markers inside `inline code` don't count, and neither do asterisks with
    /// a space on both sides ("2 ** 3"), which can't open or close bold. Left
    /// alone with a code fence in it, where ** can be code (**kwargs).
    static func withoutOpenBold(_ text: String) -> String {
        guard !text.contains("```") else { return text }
        var inCode = false
        var markers: [Range<String.Index>] = []
        var i = text.startIndex
        while i < text.endIndex {
            let next = text.index(after: i)
            if text[i] == "`" {
                inCode.toggle()
            } else if !inCode, text[i] == "*", next < text.endIndex, text[next] == "*" {
                let end = text.index(after: next)
                let spaceBefore = i == text.startIndex || text[text.index(before: i)].isWhitespace
                let spaceAfter = end < text.endIndex && text[end].isWhitespace
                if !(spaceBefore && spaceAfter) { markers.append(i..<end) }
                i = end
                continue
            }
            i = next
        }
        // An odd marker with a space after it closes nothing and opens nothing.
        guard markers.count % 2 == 1, let last = markers.last,
              last.upperBound == text.endIndex || !text[last.upperBound].isWhitespace else { return text }
        return text.replacingCharacters(in: last, with: "")
    }
}

// Markdown renderer with real block-level parsing: fenced code blocks become
// monospaced cards, GFM tables render as an actual grid, lists get proper
// bullets/numbers, and prose renders inline markdown (bold, italic, inline
// code, links). `<br>` tags (common in LLM-generated table cells) become real
// line breaks instead of literal text.
struct MarkdownView: View {
    let text: String
    @Environment(\.markdownPalette) private var palette

    enum Kind { case code, table, list, paragraph }

    // NOT Identifiable via UUID on purpose: during streaming, `text` grows on
    // every token and `blocks()` re-parses the WHOLE thing from scratch each
    // time. A fresh UUID() per block per parse meant SwiftUI could never
    // recognize "the paragraph I'm already showing" across renders — it saw
    // an entirely new set of blocks every token and tore down/rebuilt the
    // whole tree, which is what made streaming look flickery/janky instead of
    // text just growing in place. The ForEach below keys on array position
    // instead (blocks only ever get APPENDED to as text streams in, so a
    // block's position is stable even as its own content keeps growing) —
    // that lets SwiftUI diff a block's Text content in place like any normal
    // growing string, the same trick already used for table rows/list items
    // below (`id: \.offset`).
    struct Block {
        let kind: Kind
        let lang: String = ""
        var body: String = ""          // code / paragraph
        var tableRows: [[String]] = [] // table: first row is the header
        var listItems: [(marker: String, text: String)] = []
        var codeLang: String = ""
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            ForEach(Array(cachedBlocks().enumerated()), id: \.offset) { _, b in
                switch b.kind {
                case .code:
                    codeCard(b)
                case .table:
                    tableGrid(b.tableRows)
                case .list:
                    listView(b.listItems)
                case .paragraph:
                    Text(inline(b.body))
                        .font(.system(size: palette.bodySize, design: palette.design))
                        .foregroundStyle(palette.text)
                        .textSelection(.enabled)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
            }
        }
        // Behind the link rule in `inline`: nothing but a web page opens from here.
        .environment(\.openURL, OpenURLAction { url in
            MarkdownLinks.mayOpen(url) ? .systemAction : .discarded
        })
    }

    // MARK: - Block rendering

    private func codeCard(_ b: Block) -> some View {
        CodeBlockCard(lang: b.codeLang, code: b.body)
    }

    // A real grid instead of literal "| a | b |" text — the header row is bold
    // with a bottom rule; every column left-aligns and wraps rather than
    // overflowing the panel width.
    private func tableGrid(_ rows: [[String]]) -> some View {
        let colCount = rows.map(\.count).max() ?? 0
        return Grid(alignment: .topLeading, horizontalSpacing: 14, verticalSpacing: 7) {
            ForEach(Array(rows.enumerated()), id: \.offset) { rowIdx, row in
                GridRow {
                    ForEach(0..<colCount, id: \.self) { col in
                        let cell = col < row.count ? row[col] : ""
                        Text(inline(cell))
                            .font(palette.font(13, weight: rowIdx == 0 ? .semibold : .regular))
                            .foregroundStyle(rowIdx == 0 ? palette.text : palette.text.opacity(0.9))
                            .textSelection(.enabled)
                            .fixedSize(horizontal: false, vertical: true)
                            .frame(maxWidth: .infinity, alignment: .leading)
                    }
                }
                if rowIdx == 0 {
                    Divider().overlay(palette.hairline).gridCellColumns(colCount)
                }
            }
        }
        .padding(10)
        .background(RoundedRectangle(cornerRadius: 8).fill(palette.tableFill))
        .overlay(RoundedRectangle(cornerRadius: 8).stroke(palette.chipStroke, lineWidth: 1))
    }

    private func listView(_ items: [(marker: String, text: String)]) -> some View {
        VStack(alignment: .leading, spacing: 5) {
            ForEach(Array(items.enumerated()), id: \.offset) { _, item in
                HStack(alignment: .top, spacing: 7) {
                    Text(item.marker)
                        .font(palette.font(13)).foregroundStyle(palette.muted)
                        .frame(minWidth: 14, alignment: .trailing)
                    Text(inline(item.text))
                        .font(.system(size: palette.bodySize, design: palette.design))
                        .foregroundStyle(palette.text)
                        .textSelection(.enabled)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
            }
        }
    }

    // MARK: - Parsing

    private static let tableRowRE = try! NSRegularExpression(pattern: #"^\s*\|.*\|\s*$"#)
    private static let tableSepRE = try! NSRegularExpression(pattern: #"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$"#)
    private static let bulletRE = try! NSRegularExpression(pattern: #"^\s*[-*•]\s+(.*)$"#)
    private static let numberedRE = try! NSRegularExpression(pattern: #"^\s*(\d+)[.)]\s+(.*)$"#)

    private func matches(_ re: NSRegularExpression, _ s: String) -> Bool {
        re.firstMatch(in: s, range: NSRange(s.startIndex..., in: s)) != nil
    }

    /// Parsed blocks, remembered by text. A surface re-renders every reply
    /// it shows whenever any of its state changes (each streamed token, for
    /// one), and parsing is the expensive part. A text is kept only once it is
    /// asked for a second time unchanged: a finished reply is, while a reply
    /// still streaming is new on nearly every token, so it rarely reaches the
    /// long-lived cache and can't churn finished replies out of it.
    private final class ParsedBlocks {
        let blocks: [Block]
        init(_ blocks: [Block]) { self.blocks = blocks }
    }
    private static let parsed: NSCache<NSString, ParsedBlocks> = {
        let cache = NSCache<NSString, ParsedBlocks>()
        cache.countLimit = 256
        cache.totalCostLimit = 8_000_000   // characters of source text
        return cache
    }()
    private static let seenOnce: NSCache<NSString, ParsedBlocks> = {
        let cache = NSCache<NSString, ParsedBlocks>()
        cache.countLimit = 32
        return cache
    }()

    func cachedBlocks() -> [Block] {
        let key = text as NSString
        if let hit = Self.parsed.object(forKey: key) { return hit.blocks }
        if let second = Self.seenOnce.object(forKey: key) {
            Self.seenOnce.removeObject(forKey: key)
            Self.parsed.setObject(second, forKey: key, cost: key.length)
            return second.blocks
        }
        let fresh = blocks()
        Self.seenOnce.setObject(ParsedBlocks(fresh), forKey: key)
        return fresh
    }

    func blocks() -> [Block] {
        var out: [Block] = []
        let segs = text.components(separatedBy: "```")
        for (i, seg) in segs.enumerated() {
            if i % 2 == 1 {
                var lang = ""
                var code = seg
                if let nl = code.firstIndex(of: "\n") {
                    let first = code[code.startIndex..<nl].trimmingCharacters(in: .whitespaces)
                    if !first.contains(" ") && first.count < 16 {
                        lang = first
                        code = String(code[code.index(after: nl)...])
                    }
                }
                var b = Block(kind: .code)
                b.body = code.trimmingCharacters(in: .newlines)
                b.codeLang = lang
                out.append(b)
            } else {
                out.append(contentsOf: parseProse(seg))
            }
        }
        return out
    }

    // Splits a non-code segment into table / list / paragraph blocks by
    // scanning line-by-line and grouping consecutive lines of the same kind.
    private func parseProse(_ seg: String) -> [Block] {
        // Math first, so a formula reads the same in a paragraph, a list item or a
        // table cell, and a `$$…$$` written across several lines is one line here.
        let lines = prettifyMath(seg).components(separatedBy: "\n")
        var out: [Block] = []
        var para: [String] = []
        var tableLines: [String] = []
        var listItems: [(String, String)] = []

        func flushPara() {
            let joined = para.joined(separator: "\n").trimmingCharacters(in: .whitespacesAndNewlines)
            if !joined.isEmpty {
                var b = Block(kind: .paragraph)
                b.body = deHTML(joined)
                out.append(b)
            }
            para.removeAll()
        }
        func flushTable() {
            guard tableLines.count >= 2, matches(Self.tableSepRE, tableLines[1]) else {
                para.append(contentsOf: tableLines)
                tableLines.removeAll()
                flushPara()
                return
            }
            let rows = tableLines.enumerated().compactMap { idx, line -> [String]? in
                if idx == 1 && matches(Self.tableSepRE, line) { return nil }  // drop the |---|---| rule
                var trimmed = line.trimmingCharacters(in: .whitespaces)
                if trimmed.hasPrefix("|") { trimmed.removeFirst() }
                if trimmed.hasSuffix("|") { trimmed.removeLast() }
                return trimmed.components(separatedBy: "|").map { deHTML($0.trimmingCharacters(in: .whitespaces)) }
            }
            if rows.count >= 1 {
                var b = Block(kind: .table)
                b.tableRows = rows
                out.append(b)
            }
            tableLines.removeAll()
        }
        func flushList() {
            guard !listItems.isEmpty else { return }
            var b = Block(kind: .list)
            b.listItems = listItems.map { (marker: $0.0, text: deHTML($0.1)) }
            out.append(b)
            listItems.removeAll()
        }

        for line in lines {
            if matches(Self.tableRowRE, line) {
                flushPara(); flushList()
                tableLines.append(line)
                continue
            } else if !tableLines.isEmpty {
                flushTable()
            }

            if let m = firstMatch(Self.bulletRE, line) {
                flushPara()
                listItems.append(("•", m))
                continue
            }
            if let m = firstMatchPair(Self.numberedRE, line) {
                flushPara()
                listItems.append(("\(m.0).", m.1))
                continue
            }
            if !listItems.isEmpty { flushList() }

            para.append(line)
        }
        flushTable(); flushList(); flushPara()
        return out
    }

    private func firstMatch(_ re: NSRegularExpression, _ s: String) -> String? {
        guard let m = re.firstMatch(in: s, range: NSRange(s.startIndex..., in: s)),
              let r = Range(m.range(at: 1), in: s) else { return nil }
        return String(s[r])
    }

    private func firstMatchPair(_ re: NSRegularExpression, _ s: String) -> (String, String)? {
        guard let m = re.firstMatch(in: s, range: NSRange(s.startIndex..., in: s)),
              let r1 = Range(m.range(at: 1), in: s), let r2 = Range(m.range(at: 2), in: s) else { return nil }
        return (String(s[r1]), String(s[r2]))
    }

    // LLM output (esp. inside table cells) sometimes uses HTML line breaks —
    // turn them into real newlines so SwiftUI Text wraps them instead of
    // showing "<br>" as literal characters.
    private func deHTML(_ s: String) -> String {
        s.replacingOccurrences(of: "<br/>", with: "\n", options: .caseInsensitive)
         .replacingOccurrences(of: "<br>", with: "\n", options: .caseInsensitive)
    }

    /// Styled, link-checked and remembered by its source (MarkdownInline).
    private func inline(_ s: String) -> AttributedString { MarkdownInline.cached(s) }
}


/// One fenced code block. "Run in Terminal" does not run anything: it swaps the
/// block into a confirming state right here, in the panel or chat it was drawn in,
/// showing the whole script (scrollable) and a Cancel / Run in Terminal choice.
/// The state is local to this block, so leaving the page drops it.
private struct CodeBlockCard: View {
    let lang: String
    let code: String
    @Environment(\.markdownPalette) private var palette
    @Environment(\.accessibilityReduceMotion) private var systemReduceMotion
    @Environment(\.reduceMotionOverride) private var reduceMotionOverride
    @State private var confirming = false
    private var reduceMotion: Bool { reduceMotionOverride ?? systemReduceMotion }

    var body: some View {
        let target = ScriptRunner.runTarget(forLang: lang)
        VStack(alignment: .leading, spacing: 4) {
            HStack(spacing: 10) {
                if !lang.isEmpty {
                    Text(lang).font(palette.font(10, weight: .medium))
                        .foregroundStyle(palette.muted)
                }
                Spacer(minLength: 8)
                if !confirming {
                    actionButton(icon: "doc.on.doc", label: "Copy") {
                        ScriptRunner.copy(code)
                    }
                    // Untagged blocks (no ```lang```) land on Pages as plain
                    // content; most languages with no sensible single-file "run"
                    // (json/css/swift/...) get no run button at all, just Copy.
                    if let target {
                        actionButton(icon: target.icon, label: target.label) {
                            if target.runsScript {
                                confirming = true
                            } else {
                                ScriptRunner.perform(target, code: code)
                            }
                        }
                    }
                }
            }
            if confirming, let target, target.runsScript {
                ScrollView {
                    Text(code)
                        .font(palette.font(12.5, design: .monospaced))
                        .foregroundStyle(palette.text)
                        .textSelection(.enabled)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(8)
                }
                .frame(maxHeight: 200)
                .background(RoundedRectangle(cornerRadius: 8).fill(palette.chipFill))
                .overlay(RoundedRectangle(cornerRadius: 8).stroke(palette.chipStroke, lineWidth: 1))
                .accessibilityLabel("The script that will run")
                confirmCard(target)
            } else {
                Text(code)
                    .font(palette.font(12.5, design: .monospaced))
                    .foregroundStyle(palette.text)
                    .textSelection(.enabled)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
        }
        .padding(10)
        .background(RoundedRectangle(cornerRadius: 8).fill(palette.codeFill))
        .overlay(RoundedRectangle(cornerRadius: 8).stroke(confirming ? Theme.bad : palette.chipStroke, lineWidth: 1))
        .animation(Theme.Motion.panel(reduceMotion: reduceMotion), value: confirming)
        .onExitCommand { confirming = false }
    }

    private func confirmCard(_ target: ScriptRunner.RunTarget) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("Run this script in Terminal?")
                .font(palette.font(13, weight: .semibold))
                .foregroundStyle(palette.text)
            Text(ScriptRunner.confirmationSentence(for: target))
                .font(palette.font(12))
                .foregroundStyle(palette.secondary)
                .fixedSize(horizontal: false, vertical: true)
            HStack(spacing: 8) {
                Spacer()
                Button("Cancel") { confirming = false }
                    .buttonStyle(.plain)
                    .keyboardShortcut(.defaultAction)
                    .font(palette.font(13))
                    .foregroundStyle(palette.secondary)
                    .padding(.horizontal, 14).padding(.vertical, 6)
                    .background(Capsule().fill(palette.chipFill))
                    .overlay(Capsule().stroke(palette.chipStroke, lineWidth: 1))
                    .accessibilityLabel("Cancel, do not run the script")
                Button("Run in Terminal") {
                    confirming = false
                    ScriptRunner.runInTerminalConfirmed(target, code: code)
                }
                .buttonStyle(.plain)
                .font(palette.font(13, weight: .medium))
                .foregroundStyle(.black)
                .padding(.horizontal, 14).padding(.vertical, 6)
                .background(Capsule().fill(Theme.bad))
                .accessibilityLabel("Run in Terminal, run the script")
            }
        }
        .padding(12)
        .background(RoundedRectangle(cornerRadius: 12).fill(palette.chipFill))
    }

    private func actionButton(icon: String, label: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            HStack(spacing: 4) {
                Image(systemName: icon).font(palette.font(9))
                Text(label).font(palette.font(10, weight: .medium))
            }
            .foregroundStyle(palette.secondary)
            .padding(.horizontal, 7).padding(.vertical, 3)
            .background(Capsule().fill(palette.chipFill))
            .overlay(Capsule().stroke(palette.chipStroke, lineWidth: 1))
        }
        .buttonStyle(.plain)
        .help(label)
    }
}

/// A finished answer that arrived in one piece, shown rolling in as if it were
/// being written. Ask's agent path checks a reply before publishing it, so it
/// never streams; this gives it the same live feel without showing anything
/// unchecked. The roll is a pure function of `start` and the clock, so the live
/// answer and the finished reply that replaces it continue the same roll, and
/// a reply shown again later (panel reopened) is simply whole.
///
/// The full text is laid out hidden underneath from the first frame, so the
/// panel takes its final height once and the words fill a still area instead
/// of pushing the layout on every tick.
struct RollingMarkdown: View {
    let text: String
    let start: Date?
    var reduceMotion = false
    @State private var finished = false

    /// Characters per second: at least `minRate`, and fast enough that a long
    /// reply is whole within `maxDuration`.
    static let minRate: Double = 450
    static let maxDuration: Double = 2.0

    static func duration(for count: Int) -> Double {
        min(Double(count) / minRate, maxDuration)
    }

    /// The prefix shown `elapsed` seconds in, cut at the end of a word so a
    /// half-written word or marker never shows.
    static func prefix(_ text: String, elapsed: Double) -> String {
        let total = text.count
        let d = duration(for: total)
        guard d > 0, elapsed < d else { return text }
        let shown = max(0, Int(Double(total) * elapsed / d))
        guard shown < total else { return text }
        var end = text.index(text.startIndex, offsetBy: shown)
        while end < text.endIndex, !text[end].isWhitespace { end = text.index(after: end) }
        return String(text[..<end])
    }

    var body: some View {
        if finished || reduceMotion || start == nil || Self.isDone(text, start: start) {
            MarkdownView(text: text)
        } else if let start {
            ZStack(alignment: .topLeading) {
                MarkdownView(text: text).hidden().accessibilityHidden(true)
                TimelineView(.periodic(from: start, by: 1.0 / 30)) { context in
                    let shown = Self.prefix(text, elapsed: context.date.timeIntervalSince(start))
                    MarkdownView(text: StreamingMarkdown.withoutOpenBold(shown))
                }
            }
            .task(id: text) {
                let left = start.addingTimeInterval(Self.duration(for: text.count)).timeIntervalSinceNow
                if left > 0 { try? await Task.sleep(for: .seconds(left)) }
                if !Task.isCancelled { finished = true }
            }
        }
    }

    static func isDone(_ text: String, start: Date?) -> Bool {
        guard let start else { return true }
        return Date().timeIntervalSince(start) >= duration(for: text.count)
    }
}
