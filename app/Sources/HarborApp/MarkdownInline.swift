import Foundation

// The text side of MarkdownView, with no SwiftUI in it, so the standalone
// checks can compile it without SwiftUI's macro plugins.

/// Which links in an answer stay clickable. An answer can repeat text Harbor read
/// (an email, a web page, a file), and a click shows only the label, so a link
/// may open a web page and nothing else: never a Shortcut, a file, a call or a
/// share (`shortcuts:`, `file:`, `tel:`, `smb:` …), which Harbor itself would
/// only do behind a confirmation. A label that reads as one site's address
/// while the link opens another is not a link either. The label always stays,
/// as plain text.
enum MarkdownLinks {
    /// http or https with a host; nothing else opens from an answer.
    /// A host that hides a character (a control, a zero-width or direction
    /// mark, raw or percent-encoded) never opens: what it shows is not where it goes.
    static func mayOpen(_ url: URL) -> Bool {
        guard let scheme = url.scheme?.lowercased(), scheme == "http" || scheme == "https" else { return false }
        let host = url.host ?? ""
        guard !host.isEmpty else { return false }
        let encodedHost = URLComponents(url: url, resolvingAgainstBaseURL: false)?.percentEncodedHost ?? host
        return !hidesCharacters(host) && !hidesCharacters(encodedHost)
    }

    /// True when a host holds a control, invisible, direction or space
    /// character, as written or after undoing percent-encoding (also twice
    /// over), or encoding that does not decode.
    static func hidesCharacters(_ host: String) -> Bool {
        var text = host
        for _ in 0..<4 {
            if text.unicodeScalars.contains(where: { isHidden($0) || $0.properties.isWhitespace }) { return true }
            guard text.contains("%") else { return false }
            guard let decoded = text.removingPercentEncoding, decoded != text else { return true }
            text = decoded
        }
        return true
    }

    /// A character that shows nothing, or only reorders or joins what is around
    /// it: controls, format characters (zero-width spaces and joiners, direction
    /// marks and overrides, the byte-order mark, tags), variation selectors and
    /// the blank fillers that render as nothing.
    static func isHidden(_ scalar: Unicode.Scalar) -> Bool {
        switch scalar.properties.generalCategory {
        case .control, .format: return true
        default: break
        }
        switch scalar.value {
        case 0x034F, 0x115F, 0x1160, 0x17B4, 0x17B5, 0x180B...0x180F, 0x3164, 0xFFA0, 0xFE00...0xFE0F, 0xE0100...0xE01EF:
            return true
        default:
            return scalar.properties.isDefaultIgnorableCodePoint
        }
    }

    /// Text as a web address reads: hidden characters gone, near-invisible
    /// spaces gone, compatibility forms folded (full-width letters) and a
    /// look-alike dot next to an address character a dot ("bank。example" is
    /// bank.example to a browser). Dots are mapped before folding (which would
    /// turn "˙" into a space and "k" with a combining dot into one letter) and
    /// again after it (full-width "ｂａｎｋ。" folds to Latin). Other
    /// whitespace stays, so words stay apart.
    static func asRead(_ text: String) -> String {
        var kept: [Unicode.Scalar] = []
        kept.reserveCapacity(text.unicodeScalars.count)
        for scalar in text.unicodeScalars
        where (!isHidden(scalar) || scalar.properties.isWhitespace) && !nearInvisibleSpaces.contains(scalar.value) {
            kept.append(scalar)
        }
        let folded = scalarString(mappingDots(kept)).precomposedStringWithCompatibilityMapping
        return scalarString(mappingDots(Array(folded.unicodeScalars)))
    }

    private static func scalarString(_ scalars: [Unicode.Scalar]) -> String {
        var view = String.UnicodeScalarView()
        view.append(contentsOf: scalars)
        return String(view)
    }

    /// Each look-alike dot as "." where it can join an address: beside an
    /// ASCII letter or digit ("bank。example"), or between two of them for a
    /// combining dot. Sentence stops in Japanese and Chinese ("こちら。ご確認")
    /// and the Catalan middle dot between two l's ("Intel·ligència") stay.
    private static func mappingDots(_ scalars: [Unicode.Scalar]) -> [Unicode.Scalar] {
        func addressCharacter(_ index: Int) -> Bool {
            guard scalars.indices.contains(index) else { return false }
            let scalar = scalars[index]
            return scalar.isASCII && (scalar.properties.isAlphabetic || ("0"..."9").contains(scalar))
        }
        func isL(_ index: Int) -> Bool {
            scalars.indices.contains(index) && (scalars[index] == "l" || scalars[index] == "L")
        }
        var out = scalars
        for index in scalars.indices {
            let value = scalars[index].value
            if combiningDots.contains(value) {
                if addressCharacter(index - 1) && addressCharacter(index + 1) { out[index] = "." }
            } else if lookAlikeDots.contains(value) {
                if middleDots.contains(value) && isL(index - 1) && isL(index + 1) { continue }
                if addressCharacter(index - 1) || addressCharacter(index + 1) { out[index] = "." }
            }
        }
        return out
    }

    /// `text` with the link taken off every label that may not open. Untouched
    /// (the same value) when every link is fine.
    ///
    /// A label is judged as it reads on screen, not link by link: links that
    /// touch ("[bank](…)[.example](…)", bold inside a label) and any text
    /// stuck to them with no space between ("[ban](…)k.example") read as one
    /// word, so that whole stretch is judged against every link in it.
    static func safe(_ text: AttributedString) -> AttributedString {
        var chars: [Character] = []
        var urls: [URL?] = []
        for run in text.runs {
            for character in text[run.range].characters {
                chars.append(character)
                urls.append(run.link)
            }
        }
        guard urls.contains(where: { $0 != nil }) else { return text }
        // Stretches split only at a space outside a link (a space inside one
        // label keeps it whole); a near-invisible space splits nothing.
        var refused = [Bool](repeating: false, count: chars.count)
        var stretchStart = 0
        // Linear in the stretch: its sites are read once, each destination is
        // compared with them once, and refusals are marked from one index map.
        func judge(_ range: Range<Int>) {
            var places: [URL: [Int]] = [:]
            for index in range { if let url = urls[index] { places[url, default: []].append(index) } }
            guard !places.isEmpty else { return }
            let shown = shownSites(String(chars[range]))
            for (url, indices) in places where !mayOpen(url) || !shown.allows(url) {
                for index in indices { refused[index] = true }
            }
        }
        for index in chars.indices.dropFirst() {
            let insideOneLink = urls[index - 1] != nil && urls[index - 1] == urls[index]
            if !insideOneLink && (splitsWords(chars[index - 1]) || splitsWords(chars[index])) {
                judge(stretchStart..<index)
                stretchStart = index
            }
        }
        judge(stretchStart..<chars.count)
        guard refused.contains(true) else { return text }
        var out = AttributedString()
        var offset = 0
        for run in text.runs {
            var piece = AttributedString(text[run.range])
            let count = piece.characters.count
            if refused[offset..<(offset + count)].contains(true) { piece.link = nil }
            offset += count
            out.append(piece)
        }
        return out
    }

    /// A space that reads as one: not a near-invisible one (thin, hair,
    /// narrow no-break, six-per-em, punctuation, medium mathematical).
    static func splitsWords(_ character: Character) -> Bool {
        character.unicodeScalars.contains { $0.properties.isWhitespace && !nearInvisibleSpaces.contains($0.value) }
    }

    /// Spaces narrow enough to pass for nothing between "bank." and "example".
    static let nearInvisibleSpaces: Set<UInt32> = [0x2006, 0x2008, 0x2009, 0x200A, 0x202F, 0x205F]

    /// Characters that pass for a dot in an address: the ideographic and
    /// full-width stops, the one-dot leader, the middle dots, the Unicode
    /// confusables of "." (Lisu, Vai, Syriac, Kharoshthi, Arabic-Indic zeros,
    /// the musical augmentation dot, the sinological dot), the dot operators
    /// and the spacing and modifier dots.
    static let lookAlikeDots: Set<UInt32> = [
        0x3002, 0xFF61, 0xFE52, 0x2024, 0xFF0E, 0x00B7, 0x0387, 0x2027, 0x2219, 0x22C5, 0x2E31, 0x2E33,
        0x0660, 0x06F0, 0x0701, 0x0702, 0x16EB, 0x1427, 0xA4F8, 0xA60E, 0x10A50, 0x1D16D, 0xA78F, 0x02D9,
    ]

    /// Middle dots, which Catalan writes between two l's ("Col·legi").
    private static let middleDots: Set<UInt32> = [0x00B7, 0x0387]

    /// Combining marks that draw a lone dot: above, below, above right, above
    /// left, and the Hebrew upper and lower dots.
    static let combiningDots: Set<UInt32> = [0x0307, 0x0323, 0x0358, 0x1DF8, 0x05C4, 0x05C5]

    /// True when the label reads as a web address on a different site than the
    /// link opens: an address spelled out anywhere in it ("https://…", "www.…"),
    /// or any word in it shaped like a domain name ("accounts.example.com",
    /// "Log in at bank.example now"). The label is judged as a browser would
    /// read it: hidden characters dropped, look-alike dots as dots. A subdomain
    /// of the site shown is the same site. A file name ("notes.md") and an
    /// ordinary label ("Open in Maps", a page title) never count.
    static func labelNamesAnotherSite(_ label: String, destination: URL) -> Bool {
        !shownSites(label).allows(destination)
    }

    /// The sites a label names, read once and checked against any number of
    /// destinations.
    struct ShownSites {
        /// No destination fits: a word names no plain host, or two words name
        /// sites that no one host can be (neither is part of the other).
        var refusesAll = false
        /// The most specific site named; every other one is a part of it.
        var site: String?

        func allows(_ destination: URL) -> Bool {
            if refusesAll { return false }
            guard let shown = site else { return true }
            let actual = MarkdownLinks.site(MarkdownLinks.asRead(destination.host ?? ""))
            return actual == shown || actual.hasSuffix("." + shown)
        }
    }

    static func shownSites(_ label: String) -> ShownSites {
        var sites = Set<String>()
        for word in asRead(label).split(whereSeparator: { $0.isWhitespace }) {
            guard let shown = shownSite(String(word), bareDomain: true) else { continue }
            if shown.isEmpty { return ShownSites(refusesAll: true) }
            sites.insert(shown)
        }
        // A host fits every site only when they nest (maps.example.com, example.com).
        guard let longest = sites.max(by: { $0.count < $1.count }) else { return ShownSites() }
        guard sites.allSatisfy({ $0 == longest || longest.hasSuffix("." + $0) }) else { return ShownSites(refusesAll: true) }
        return ShownSites(site: longest)
    }

    /// The site a word names when it reads as a web address; nil when it does
    /// not read as one; "" when it reads as one but names no plain host. A word
    /// with no "http://", "https://" or "www." counts only when `bareDomain`.
    static func shownSite(_ word: String, bareDomain: Bool) -> String? {
        let read = asRead(word).lowercased()
        // A dot-like mark no list knows, between two Latin letters: no plain host.
        if joinsLatinLetters(read) { return "" }
        // A bracketed IPv6 address ("[2001:db8::1]", "http://[::1]:3000") is a host.
        if let open = read.firstIndex(of: "["), let close = read[open...].firstIndex(of: "]") {
            let inner = read[read.index(after: open)..<close]
            if inner.filter({ $0 == ":" }).count >= 2, inner.allSatisfy({ $0.isHexDigit || $0 == ":" || $0 == "." }) {
                return String(inner)
            }
        }
        var rest = read.trimmingCharacters(in: CharacterSet(charactersIn: "()[]{}<>\"'“”‘’.,;:!?…"))
        // An unbracketed IPv6 address ("2001:db8::1"): hex digits and colons,
        // with "::" or all eight groups, so a time ("12:30:45") is not one.
        if rest.contains(where: { $0.isNumber }),
           rest.allSatisfy({ $0.isASCII && ($0.isHexDigit || $0 == ":" || $0 == ".") }),
           rest.contains("::") || rest.filter({ $0 == ":" }).count == 7 {
            return rest
        }
        var explicit = false
        if rest.hasPrefix("https://") { rest.removeFirst(8); explicit = true }
        else if rest.hasPrefix("http://") { rest.removeFirst(7); explicit = true }
        var host = String(rest.prefix(while: { $0 != "/" && $0 != "?" && $0 != "#" }))
        // "name@host" without a scheme is an email address, not a web address.
        if host.contains("@") { return explicit ? "" : nil }
        if let colon = host.lastIndex(of: ":") {
            let port = host[host.index(after: colon)...]
            if !port.isEmpty && port.allSatisfy({ $0.isASCII && $0.isNumber }) { host = String(host[..<colon]) }
        }
        while host.hasSuffix(".") { host.removeLast() }
        if host.hasPrefix("www.") { explicit = true }
        // An IPv4 address as a browser reads one: four parts, each decimal,
        // octal or hex ("0xC0.0.2.1"), or one long number ("3232235521", above
        // 2^24 so ordinary numbers stay words). Shorter dotted numbers ("1.2.3")
        // stay version numbers.
        let numbers = host.split(separator: ".", omittingEmptySubsequences: false)
        func ipv4Part(_ part: Substring) -> Bool {
            if part.hasPrefix("0x") { return part.count > 2 && part.dropFirst(2).allSatisfy { $0.isASCII && $0.isHexDigit } }
            return !part.isEmpty && part.allSatisfy { $0.isASCII && $0.isNumber }
        }
        if numbers.count == 4, numbers.allSatisfy(ipv4Part) { explicit = true }
        if host.count <= 10, host.allSatisfy({ $0.isASCII && $0.isNumber }), let value = UInt64(host),
           (16_777_216...4_294_967_295).contains(value) { explicit = true }
        if !explicit {
            guard bareDomain else { return nil }
            // A bare word: only something shaped like a domain name, and not a file name.
            let parts = host.split(separator: ".", omittingEmptySubsequences: false)
            guard parts.count >= 2, let last = parts.last,
                  parts.allSatisfy({ part in !part.isEmpty && part.allSatisfy({ $0.isLetter || $0.isNumber || $0 == "-" }) }),
                  (2...24).contains(last.count), last.allSatisfy({ $0.isLetter }),
                  !fileEndings.contains(String(last))
            else { return nil }
        }
        return site(host)
    }

    /// True when a non-ASCII punctuation mark, digit or maths symbol sits
    /// between two Latin letters ("bank՝example"): a dot look-alike no list
    /// names yet. Words in other scripts ("ハリー・ポッター") are left alone.
    static func joinsLatinLetters(_ word: String) -> Bool {
        let scalars = Array(word.unicodeScalars)
        guard scalars.count >= 3 else { return false }
        func latinLetter(_ scalar: Unicode.Scalar) -> Bool { scalar.isASCII && scalar.properties.isAlphabetic }
        func isL(_ scalar: Unicode.Scalar) -> Bool { scalar == "l" || scalar == "L" }
        for index in 1..<(scalars.count - 1) where !scalars[index].isASCII {
            // Catalan's l·l is a spelling, not an address.
            if middleDots.contains(scalars[index].value) && isL(scalars[index - 1]) && isL(scalars[index + 1]) { continue }
            switch scalars[index].properties.generalCategory {
            case .otherPunctuation, .decimalNumber, .mathSymbol:
                if latinLetter(scalars[index - 1]) && latinLetter(scalars[index + 1]) { return true }
            default: continue
            }
        }
        return false
    }

    fileprivate static func site(_ host: String) -> String {
        var out = host.lowercased()
        if out.hasPrefix("[") && out.hasSuffix("]") { out = String(out.dropFirst().dropLast()) }
        while out.hasSuffix(".") { out.removeLast() }
        if out.hasPrefix("www.") { out.removeFirst(4) }
        return out
    }

    /// Endings that make a bare word a file name ("README.md", "report.pdf"),
    /// which a link may be labelled with wherever it goes.
    private static let fileEndings: Set<String> = [
        "md", "txt", "rtf", "pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "pages", "numbers", "key", "csv", "json",
        "xml", "yml", "yaml", "toml", "plist", "log", "html", "htm", "css", "js", "ts", "py", "rb", "go", "rs", "sh",
        "swift", "java", "cpp", "png", "jpg", "jpeg", "gif", "heic", "svg", "mov", "mp4", "mp3", "wav", "zip", "dmg",
        "pkg", "exe", "app",
    ]
}

/// Inline Markdown for MarkdownView: a paragraph, list item or table cell.
enum MarkdownInline {
    /// A paragraph, list item or table cell as styled text, remembered by its
    /// source. Block parsing was already cached, but this ran again for every
    /// piece of every reply each time the surface redrew (a key typed in Ask,
    /// a streamed token, a voice level), and it is the costliest step: an
    /// Ask chat of a few replies spent most of each redraw here. While a reply
    /// streams, only its last piece is new, so the pieces before it hit too.
    static func cached(_ s: String) -> AttributedString {
        let key = s as NSString
        if let hit = inlineCache.object(forKey: key) { return hit.text }
        let made = parsed(s)
        inlineCache.setObject(InlineText(made), forKey: key, cost: key.length)
        return made
    }

    /// The uncached parse (cached's miss, and the checks' reference).
    static func parsed(_ s: String) -> AttributedString {
        let opts = AttributedString.MarkdownParsingOptions(interpretedSyntax: .inlineOnlyPreservingWhitespace)
        guard let parsed = try? AttributedString(markdown: s, options: opts) else { return AttributedString(s) }
        // Paragraphs, list items and table cells all come through here.
        return MarkdownLinks.safe(parsed)
    }

    private final class InlineText {
        let text: AttributedString
        init(_ text: AttributedString) { self.text = text }
    }
    private static let inlineCache: NSCache<NSString, InlineText> = {
        let cache = NSCache<NSString, InlineText>()
        cache.countLimit = 4096
        cache.totalCostLimit = 4_000_000   // characters of source text
        return cache
    }()
}
