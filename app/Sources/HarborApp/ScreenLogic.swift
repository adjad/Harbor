import CoreGraphics
import Foundation

/// App control's pure rules: everything that can be decided without
/// Accessibility, so tests/ScreenControlChecks.swift checks it on any Mac.
/// The wire shapes follow service/screen/contract.py; the never list's data is
/// in ScreenFloor.
enum ScreenLogic {
    // MARK: - Limits

    static let defaultNodes = 250
    static let nodeRange = 50...800
    /// Elements visited per emitted element at most (a hard ceiling on the walk).
    static let visitFactor = 12
    /// Wall clock for one walk of a window.
    static let walkBudget: TimeInterval = 2.5
    /// One Accessibility call may wait this long for the other app.
    static let messagingTimeout: Float = 0.25
    /// After this many timed-out calls the walk stops and says it was cut short.
    static let maxTimeouts = 3
    /// Rows kept per list, table or outline; the rest are counted in `more`.
    static let rowCap = 25
    static let labelLimit = 120
    static let valueLimit = 160
    static let urlLimit = 200
    static let textLimit = 4000
    /// Every event is answered within this, whatever happens.
    static let eventCeiling: TimeInterval = 20
    /// A task that sees no event for this long is ended by the app.
    static let idleTimeout: TimeInterval = 120

    static func clampNodes(_ requested: Int?) -> Int {
        guard let requested, requested > 0 else { return defaultNodes }
        return min(nodeRange.upperBound, max(nodeRange.lowerBound, requested))
    }

    // MARK: - Roles

    /// The role words of contract.py's ROLES, and the only ones sent.
    static let roleWords: Set<String> = [
        "button", "link", "textfield", "textarea", "searchfield", "combobox", "checkbox", "radio",
        "switch", "popup", "menubutton", "tab", "slider", "stepper", "row", "cell", "text", "heading",
        "image", "list", "table", "outline", "group", "toolbar", "menu", "menuitem", "scrollarea",
        "webarea", "dialog", "sheet", "window", "element",
    ]

    /// Accessibility roles never read and never walked into.
    static let skippedRoles: Set<String> = [
        "AXScrollBar", "AXGrowArea", "AXSplitter", "AXRuler", "AXRulerMarker", "AXMenuBar",
        "AXMenuBarItem", "AXValueIndicator", "AXMatte",
    ]

    /// The role word for an Accessibility role and subrole, or nil for one that is
    /// skipped (scroll bars, grow areas, splitters, rulers, the menu bar).
    static func roleWord(role: String, subrole: String) -> String? {
        if skippedRoles.contains(role) { return nil }
        switch role {
        case "AXButton":
            if subrole == "AXToggle" { return "checkbox" }
            if subrole == "AXSwitch" { return "switch" }
            if subrole == "AXTabButton" { return "tab" }
            return "button"
        case "AXDisclosureTriangle", "AXColorWell": return "button"
        case "AXLink": return "link"
        case "AXTextField":
            if subrole == "AXSearchField" { return "searchfield" }
            return "textfield"
        case "AXSecureTextField": return "textfield"
        case "AXSearchField": return "searchfield"
        case "AXTextArea": return "textarea"
        case "AXComboBox": return "combobox"
        case "AXCheckBox":
            if subrole == "AXSwitch" { return "switch" }
            return "checkbox"
        case "AXSwitch": return "switch"
        case "AXToggle": return "checkbox"
        case "AXRadioButton":
            if subrole == "AXTabButton" { return "tab" }
            return "radio"
        case "AXTab": return "tab"
        case "AXPopUpButton": return "popup"
        case "AXMenuButton": return "menubutton"
        case "AXSlider": return "slider"
        case "AXIncrementor", "AXStepper": return "stepper"
        case "AXRow": return "row"
        case "AXCell": return "cell"
        case "AXStaticText": return "text"
        case "AXHeading": return "heading"
        case "AXImage": return "image"
        case "AXList", "AXCollection": return "list"
        case "AXTable", "AXGrid", "AXBrowser": return "table"
        case "AXOutline": return "outline"
        case "AXGroup", "AXRadioGroup", "AXTabGroup", "AXSplitGroup", "AXLayoutArea",
             "AXLayoutItem", "AXLandmark", "AXForm", "AXColumn":
            return "group"
        case "AXToolbar": return "toolbar"
        case "AXMenu": return "menu"
        case "AXMenuItem": return "menuitem"
        case "AXScrollArea": return "scrollarea"
        case "AXWebArea": return "webarea"
        case "AXSheet": return "sheet"
        case "AXDialog": return "dialog"
        case "AXWindow":
            return subrole == "AXDialog" || subrole == "AXSystemDialog" ? "dialog" : "window"
        default:
            return "element"
        }
    }

    /// A secure text field: never read, never written.
    static func isSecure(role: String, subrole: String) -> Bool {
        role == "AXSecureTextField" || subrole == "AXSecureTextField"
    }

    static let textLikeRoles: Set<String> = ["textfield", "textarea", "searchfield", "combobox"]
    static let toggleRoles: Set<String> = ["checkbox", "radio", "switch"]
    /// Controls a person presses: only these can have `can_press`.
    static let pressableRoles: Set<String> = [
        "button", "link", "checkbox", "radio", "switch", "popup", "menubutton", "tab", "row", "cell",
        "menuitem",
    ]
    /// Roles whose value is worth reading (never for a secure field).
    static let valueRoles: Set<String> = [
        "textfield", "textarea", "searchfield", "combobox", "slider", "stepper", "popup",
        "checkbox", "radio", "switch", "tab", "text", "heading", "cell",
    ]
    /// Containers: emitted only when labelled, otherwise walked through.
    static let containerRoles: Set<String> = [
        "group", "toolbar", "list", "table", "outline", "scrollarea", "webarea", "menu", "dialog",
        "sheet", "window",
    ]
    /// Roles whose rows are capped at `rowCap`.
    static let rowContainerRoles: Set<String> = ["list", "table", "outline"]
    /// Accessibility actions that count as a press.
    static let pressActions: [String] = ["AXPress", "AXPick", "AXConfirm"]

    /// Whether an element with this role word is put in the snapshot. Controls
    /// always; text, headings, cells, images and unknown elements only with
    /// something to say; containers only when labelled.
    static func emits(role: String, label: String, value: String) -> Bool {
        if containerRoles.contains(role) { return !label.isEmpty }
        switch role {
        case "text", "heading", "cell": return !label.isEmpty || !value.isEmpty
        case "image", "element": return !label.isEmpty
        default: return true
        }
    }

    // MARK: - Text

    /// Plain text as Harbor sends it: control, format and private-use characters
    /// removed (icon-font glyphs), whitespace collapsed, clipped to `limit`
    /// characters with an ellipsis.
    static func clean(_ text: String, limit: Int) -> String {
        let kept = text.unicodeScalars.filter { scalar in
            switch scalar.properties.generalCategory {
            case .privateUse, .surrogate, .unassigned, .format: return false
            case .control: return scalar == "\n" || scalar == "\t"
            default: return true
            }
        }
        let joined = String(String.UnicodeScalarView(kept))
            .split(whereSeparator: { $0.isWhitespace || $0.isNewline }).joined(separator: " ")
        return clip(joined, limit: limit)
    }

    static func clip(_ text: String, limit: Int) -> String {
        guard limit > 0 else { return "" }
        guard text.count > limit else { return text }
        return String(text.prefix(limit - 1)) + "…"
    }

    /// An element's label: its title, else its description, else the text of the
    /// element that titles it, else its help.
    static func chooseLabel(title: String?, description: String?, titleElement: String?, help: String?) -> String {
        for candidate in [title, description, titleElement, help] {
            let text = clean(candidate ?? "", limit: labelLimit)
            if !text.isEmpty { return text }
        }
        return ""
    }

    /// "on", "off" or "mixed" for a checkbox, radio, switch or toggle's value.
    static func checked(from value: Any?) -> String? {
        let number: Int?
        if let n = value as? NSNumber { number = n.intValue }
        else if let i = value as? Int { number = i }
        else if let s = value as? String { number = Int(s) }
        else { number = nil }
        switch number {
        case 0: return "off"
        case 1: return "on"
        case 2: return "mixed"
        default: return nil
        }
    }

    /// A value as the snapshot shows it: text, a number or nothing.
    static func valueText(_ value: Any?) -> String {
        if let s = value as? String { return clean(s, limit: valueLimit) }
        if let a = value as? NSAttributedString { return clean(a.string, limit: valueLimit) }
        if let n = value as? NSNumber {
            let d = n.doubleValue
            if d == d.rounded(), abs(d) < 1e15 { return String(Int64(d)) }
            return String(format: "%g", d)
        }
        return ""
    }

    // MARK: - Fingerprint

    /// 64-bit FNV-1a.
    static func fnv1a64(_ text: String) -> UInt64 {
        var hash: UInt64 = 0xcbf2_9ce4_8422_2325
        for byte in text.utf8 {
            hash ^= UInt64(byte)
            hash = hash &* 0x0000_0100_0000_01b3
        }
        return hash
    }

    /// The element's fingerprint: its role word, its label and the role words of
    /// its emitted ancestors (outermost first). Not its value, not its position.
    static func fingerprint(role: String, label: String, ancestors: [String]) -> String {
        let source = role + "\u{1F}" + label + "\u{1F}" + ancestors.joined(separator: "/")
        let hex = String(fnv1a64(source), radix: 16)
        let padded = String(repeating: "0", count: max(0, 16 - hex.count)) + hex
        return String(padded.prefix(10))
    }

    /// Whether an action aimed at an element may go ahead: the request carries
    /// the fingerprint the snapshot gave (a missing one is not enough), and the
    /// element's fingerprint recomputed now is still that one.
    static func fingerprintHolds(requested: String, shown: String, live: String) -> Bool {
        if shown.isEmpty { return requested.isEmpty || requested == live }
        return requested == shown && live == shown
    }

    // MARK: - Element numbers

    /// The numbers one task hands out: from 1, in order of first sight, the same
    /// number for the same element for the whole task, never reused.
    struct IDRegistry<Key: Hashable> {
        private var numbers: [Key: Int] = [:]
        private(set) var next = 1

        mutating func id(for key: Key) -> Int {
            if let known = numbers[key] { return known }
            let id = next
            next += 1
            numbers[key] = id
            return id
        }

        func known(_ key: Key) -> Int? { numbers[key] }
        var count: Int { numbers.count }
    }

    // MARK: - Wire

    /// One element as the snapshot sends it (contract.py Node).
    struct Node {
        var id: Int
        var role: String
        var parent: Int?
        var depth = 0
        var label = ""
        var value = ""
        var placeholder = ""
        var enabled = true
        var focused = false
        var selected = false
        var checked: String?
        var secure = false
        var canPress = false
        var canSet = false
        var canScroll = false
        var more = 0
        var url = ""
        var fp = ""
        /// The value couldn't be read (a timeout or an error): `value` is empty
        /// because it is unknown, not because the field is.
        var valueUnread = false

        /// Keys that are false or empty are left out, except id, role and enabled.
        func wire() -> [String: Any] {
            var out: [String: Any] = ["id": id, "role": role, "enabled": enabled]
            if let parent { out["parent"] = parent }
            if depth > 0 { out["depth"] = depth }
            if !label.isEmpty { out["label"] = label }
            if !value.isEmpty, !secure { out["value"] = value }
            if !placeholder.isEmpty { out["placeholder"] = placeholder }
            if focused { out["focused"] = true }
            if selected { out["selected"] = true }
            if let checked { out["checked"] = checked }
            if secure { out["secure"] = true }
            if canPress { out["can_press"] = true }
            if canSet { out["can_set"] = true }
            if canScroll { out["can_scroll"] = true }
            if more > 0 { out["more"] = more }
            if !url.isEmpty { out["url"] = url }
            if !fp.isEmpty { out["fp"] = fp }
            if valueUnread, !secure { out["value_unread"] = true }
            return out
        }
    }

    static func snapshotWire(appName: String, bundleID: String, title: String, modal: Bool,
                             defaultID: Int?, cancelID: Int?, focusID: Int?, nodes: [Node],
                             truncated: Bool, elapsedMS: Int) -> [String: Any] {
        [
            "ok": true,
            "app": ["name": appName, "bundle_id": bundleID],
            "window": ["title": title, "modal": modal,
                       "default": defaultID.map { $0 as Any } ?? NSNull(),
                       "cancel": cancelID.map { $0 as Any } ?? NSNull()],
            "focus": focusID.map { $0 as Any } ?? NSNull(),
            "nodes": nodes.map { $0.wire() },
            "truncated": truncated,
            "elapsed_ms": elapsedMS,
        ]
    }

    // Error codes (contract.py ERR_*).
    static let errNotPermitted = "not_permitted"
    static let errBlocked = "blocked"
    static let errStale = "stale"
    static let errNotFound = "not_found"
    static let errNoWindow = "no_window"
    static let errFailed = "failed"
    static let errTimeout = "timeout"
    static let errUserActive = "user_active"

    static func failure(_ code: String, _ detail: String) -> [String: Any] {
        ["ok": false, "error": code, "detail": detail]
    }

    // MARK: - Typing (when an app ignores a value write)

    /// UTF-16 units per synthesized key event at most.
    static let typingChunkUnits = 20
    /// UTF-16 units Harbor types key by key at most (12 pieces): longer typing
    /// takes long enough for the person to be at the keyboard meanwhile.
    static let typingUnitLimit = 240

    /// Why `text` is too long to type key by key, or nil.
    static func typingLengthRefusal(_ text: String) -> String? {
        guard text.utf16.count > typingUnitLimit else { return nil }
        return "The app didn't take the text as a value, and it is too long for Harbor to type safely key by key."
    }

    /// Whether a value that was asked for counts as unread: the call failed for
    /// a reason other than the element having no value (a timeout, an error).
    static func valueIsUnread(read: Bool, noValue: Bool) -> Bool {
        !read && !noValue
    }

    /// Whether any key press, click or scroll happened after `start`, given
    /// the seconds since the last of each kind (all times on one clock).
    static func inputSince(secondsSince: [InputKind: Double], now: Double, start: Double) -> Bool {
        secondsSince.values.contains { seconds in seconds.isFinite && seconds >= 0 && now - seconds > start }
    }

    /// Why `text` can't be typed key by key, or nil. A line break would arrive
    /// as Return (which can submit a form) and a tab as Tab (which moves to
    /// another field), so text with either, or with any other control
    /// character, is never typed: only written as the field's value.
    static func typingRefusal(_ text: String) -> String? {
        for scalar in text.unicodeScalars {
            switch scalar {
            case "\n", "\r", "\u{2028}", "\u{2029}", "\u{0085}", "\u{000B}", "\u{000C}":
                return "The app didn't take the text as a value, and Harbor doesn't type a line break, which could press Return."
            default:
                if scalar.properties.generalCategory == .control {
                    return "The app didn't take the text as a value, and Harbor doesn't type tabs or control characters."
                }
            }
        }
        return nil
    }

    /// `text` cut into pieces of at most `maxUnits` UTF-16 units for typing,
    /// never inside a grapheme cluster (so never inside a surrogate pair).
    /// Joined, the pieces are exactly `text`. Nil when one grapheme cluster is
    /// itself longer than `maxUnits`.
    static func typingChunks(_ text: String, maxUnits: Int = typingChunkUnits) -> [String]? {
        guard maxUnits > 0 else { return nil }
        var chunks: [String] = []
        var current = ""
        var units = 0
        for character in text {
            let size = String(character).utf16.count
            if size > maxUnits { return nil }
            if units + size > maxUnits {
                chunks.append(current)
                current = ""
                units = 0
            }
            current.append(character)
            units += size
        }
        if !current.isEmpty { chunks.append(current) }
        return chunks
    }

    // MARK: - Key combinations

    struct KeyCombo: Equatable {
        var command = false
        var shift = false
        var option = false
        var control = false
        /// The US-layout key code (also the fallback when the layout can't be read).
        var keyCode: UInt16
        /// The character typed for a letter, digit or punctuation key; nil for a
        /// named key (return, f5, …), which is layout-independent.
        var character: Character?
    }

    static let modifierAliases: [String: String] = [
        "cmd": "cmd", "command": "cmd", "⌘": "cmd", "meta": "cmd", "super": "cmd", "win": "cmd",
        "shift": "shift", "⇧": "shift",
        "alt": "alt", "option": "alt", "opt": "alt", "⌥": "alt",
        "ctrl": "ctrl", "control": "ctrl", "ctl": "ctrl", "⌃": "ctrl",
    ]

    /// Named keys and their (layout-independent) key codes.
    static let namedKeys: [String: UInt16] = [
        "return": 0x24, "enter": 0x24, "ret": 0x24, "↩": 0x24,
        "escape": 0x35, "esc": 0x35,
        "tab": 0x30, "space": 0x31, "spacebar": 0x31,
        "delete": 0x33, "backspace": 0x33, "del": 0x33, "forwarddelete": 0x75, "fwddelete": 0x75,
        "up": 0x7E, "down": 0x7D, "left": 0x7B, "right": 0x7C,
        "arrowup": 0x7E, "arrowdown": 0x7D, "arrowleft": 0x7B, "arrowright": 0x7C,
        "home": 0x73, "end": 0x77, "pageup": 0x74, "pagedown": 0x79, "pgup": 0x74, "pgdn": 0x79,
        "f1": 0x7A, "f2": 0x78, "f3": 0x63, "f4": 0x76, "f5": 0x60, "f6": 0x61,
        "f7": 0x62, "f8": 0x64, "f9": 0x65, "f10": 0x6D, "f11": 0x67, "f12": 0x6F,
    ]

    /// Punctuation keys by name, as the backend writes them: the character the
    /// key types on a US layout (then mapped through the current layout).
    static let punctuationNames: [String: Character] = [
        "comma": ",", "period": ".", "slash": "/", "backslash": "\\", "minus": "-", "equal": "=",
        "semicolon": ";", "quote": "'", "grave": "`", "leftbracket": "[", "rightbracket": "]",
    ]

    /// Key codes of the US layout's character keys.
    static let usKeyCodes: [Character: UInt16] = [
        "a": 0x00, "s": 0x01, "d": 0x02, "f": 0x03, "h": 0x04, "g": 0x05, "z": 0x06, "x": 0x07,
        "c": 0x08, "v": 0x09, "b": 0x0B, "q": 0x0C, "w": 0x0D, "e": 0x0E, "r": 0x0F, "y": 0x10,
        "t": 0x11, "1": 0x12, "2": 0x13, "3": 0x14, "4": 0x15, "6": 0x16, "5": 0x17, "=": 0x18,
        "9": 0x19, "7": 0x1A, "-": 0x1B, "8": 0x1C, "0": 0x1D, "]": 0x1E, "o": 0x1F, "u": 0x20,
        "[": 0x21, "i": 0x22, "p": 0x23, "l": 0x25, "j": 0x26, "'": 0x27, "k": 0x28, ";": 0x29,
        "\\": 0x2A, ",": 0x2B, "/": 0x2C, "n": 0x2D, "m": 0x2E, ".": 0x2F, "`": 0x32,
    ]

    /// Parses "cmd+shift+s", "Ctrl-Alt-Delete", "return", "f5". Modifiers in any
    /// order with common aliases, then exactly one key. nil when it isn't one.
    static func parseCombo(_ raw: String) -> KeyCombo? {
        let text = raw.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard !text.isEmpty, text.count <= 40 else { return nil }
        var parts: [String]
        if text.contains("+") && text != "+" {
            parts = text.split(separator: "+", omittingEmptySubsequences: false).map {
                $0.trimmingCharacters(in: .whitespaces)
            }
            // "cmd++" means cmd and the "=" key's shifted "+": not supported; an
            // empty part is a malformed combination.
            if parts.contains(where: { $0.isEmpty }) { return nil }
        } else if text.contains(" ") {
            parts = text.split(separator: " ").map(String.init)
            // "page up" and "forward delete" are one key.
            if parts.count >= 2 {
                let lastTwo = parts.suffix(2).joined()
                if namedKeys[lastTwo] != nil { parts = Array(parts.dropLast(2)) + [lastTwo] }
            }
        } else if text.count > 1, text.contains("-"),
                  let dash = text.lastIndex(of: "-"), dash != text.startIndex {
            // "cmd-s": dashes separate only when everything before the key is a modifier.
            let pieces = text.split(separator: "-", omittingEmptySubsequences: false).map(String.init)
            var candidate = pieces
            if text.hasSuffix("--") { candidate = Array(pieces.dropLast(2)) + ["-"] }
            if candidate.dropLast().allSatisfy({ modifierAliases[$0] != nil }), !(candidate.last ?? "").isEmpty {
                parts = candidate
            } else {
                parts = [text]
            }
        } else {
            parts = [text]
        }
        guard let keyPart = parts.last else { return nil }
        let pageSpaced = keyPart.replacingOccurrences(of: " ", with: "")
        var combo: KeyCombo
        if let code = namedKeys[pageSpaced] {
            combo = KeyCombo(keyCode: code, character: nil)
        } else if let character = punctuationNames[pageSpaced], let code = usKeyCodes[character] {
            combo = KeyCombo(keyCode: code, character: character)
        } else if keyPart.count == 1, let character = keyPart.first, let code = usKeyCodes[character] {
            combo = KeyCombo(keyCode: code, character: character)
        } else {
            return nil
        }
        for part in parts.dropLast() {
            switch modifierAliases[part] {
            case "cmd": combo.command = true
            case "shift": combo.shift = true
            case "alt": combo.option = true
            case "ctrl": combo.control = true
            default: return nil
            }
        }
        return combo
    }

    // MARK: - Menus

    /// Whether a requested menu title carries a character that can't be seen or
    /// typed as text: control, format (zero-width, soft hyphen, direction
    /// marks), private-use, surrogate or unassigned. Such a request is refused,
    /// never cleaned up: the backend judged the text it saw, not this one.
    static func menuTitleHasHiddenCharacters(_ title: String) -> Bool {
        title.unicodeScalars.contains { scalar in
            switch scalar.properties.generalCategory {
            case .control, .format, .privateUse, .surrogate, .unassigned: return true
            default: return false
            }
        }
    }

    /// A menu title as compared, on both sides: trimmed, runs of white space
    /// collapsed to one space, "..." read as "…", lower-cased. Nothing else:
    /// no accent folding and no characters removed, so "Dēlete" is not "Delete".
    static func menuForm(_ title: String) -> String {
        let collapsed = title.split(whereSeparator: { $0.isWhitespace }).joined(separator: " ")
        return collapsed.replacingOccurrences(of: "...", with: "…").lowercased()
    }

    /// The index of the first title equal to `wanted` in `menuForm`, or nil.
    /// A literal comparison, never a pattern. One allowance, in the strict
    /// direction only: a request written without the closing "…" also finds the
    /// item that has it ("Export" finds "Export…"), because the backend judged the
    /// request as an item that acts at once, which is the stricter reading. A
    /// request written with "…" never finds an item without it.
    static func menuMatch(_ wanted: String, in titles: [String]) -> Int? {
        let key = menuForm(wanted)
        guard !key.isEmpty, !menuTitleHasHiddenCharacters(wanted) else { return nil }
        if let exact = titles.firstIndex(where: { menuForm($0) == key }) { return exact }
        guard !key.hasSuffix("…") else { return nil }
        return titles.firstIndex { menuForm($0) == key + "…" }
    }

    /// The `not_found` detail for a menu level: what is there, briefly.
    static func menuMissingDetail(_ wanted: String, titles: [String]) -> String {
        let shown = titles.map { clean($0, limit: 40) }.filter { !$0.isEmpty }
        let list = clip(shown.prefix(15).joined(separator: ", "), limit: 200)
        let name = clean(wanted, limit: 60)
        return list.isEmpty ? "There is no \"\(name)\" menu item here."
            : "There is no \"\(name)\" here. There is: \(list)"
    }

    // MARK: - The never list

    /// Why an app is off limits, or nil, from its resolved bundle id and its
    /// name(s). `harborBundleID` is Harbor's own. System Settings is refused as
    /// a whole (ScreenFloor.systemSettings): pane titles are localised, so no
    /// pane is judged by its title.
    static func floorReason(bundleID: String, appName: String, harborBundleID: String = "") -> String? {
        floorReason(bundleID: bundleID, appNames: [appName], harborBundleID: harborBundleID)
    }

    static func floorReason(bundleID: String, appNames: [String], harborBundleID: String = "") -> String? {
        let bundle = bundleID.lowercased().trimmingCharacters(in: .whitespacesAndNewlines)
        let names = appNames.map { name -> String in
            var folded = name.lowercased().trimmingCharacters(in: .whitespacesAndNewlines)
            if folded.hasSuffix(".app") { folded = String(folded.dropLast(4)) }
            return folded
        }.filter { !$0.isEmpty }
        let own = harborBundleID.lowercased()
        if (!own.isEmpty && bundle == own) || ScreenFloor.harborBundlePrefixes.contains(where: { bundle.hasPrefix($0) })
            || bundle.contains(ScreenFloor.harborBundleWord) {
            return "Harbor doesn't use its own windows."
        }
        for group in ScreenFloor.groups {
            if !bundle.isEmpty, group.bundleIDs.contains(bundle)
                || group.bundlePrefixes.contains(where: { bundle.hasPrefix($0) }) {
                return group.reason
            }
            for name in names {
                let squeezed = name.replacingOccurrences(of: " ", with: "")
                if group.names.contains(name) || group.names.contains(squeezed)
                    || group.namePrefixes.contains(where: { name.hasPrefix($0) }) {
                    return group.reason
                }
            }
        }
        return nil
    }

    // MARK: - Return, Enter and Space

    /// Whether a key is one the backend judges against the focused element and
    /// the default button of the last snapshot (Return, Enter, Space, with any
    /// modifiers): such a key is posted only when those are unchanged.
    static func isJudgedKey(_ combo: KeyCombo) -> Bool {
        combo.character == nil && (combo.keyCode == 0x24 || combo.keyCode == 0x4C || combo.keyCode == 0x31)
    }

    /// What a snapshot reported about where Return and Space go, as identities
    /// the app can compare later (element keys or nil).
    struct KeyTarget<Key: Equatable>: Equatable {
        var pid: Int32
        var focus: Key?
        var defaultButton: Key?
    }

    /// Why a judged key must not be posted now, or nil: no snapshot yet, or the
    /// front app, its focused element or its default button differs from what
    /// the last snapshot reported.
    static func judgedKeyProblem<Key: Equatable>(last: KeyTarget<Key>?, now: KeyTarget<Key>) -> String? {
        guard let last else { return "Harbor hasn't read this window yet." }
        if last.pid != now.pid { return "A different app is in front now." }
        if last.focus != now.focus { return "The focus moved since Harbor last read the window." }
        if last.defaultButton != now.defaultButton { return "The window's default button changed." }
        return nil
    }

    // MARK: - Menus (refused paths)

    /// Why a menu path is refused before it is looked up, or nil: a title with
    /// hidden characters, the Apple menu (as its first title) and the Services
    /// menu (anywhere in the path).
    static func menuPathRefusal(_ path: [String]) -> String? {
        if path.contains(where: menuTitleHasHiddenCharacters) {
            return "That menu title has hidden characters; Harbor won't guess what it means."
        }
        let keys = path.map(menuForm)
        if let first = keys.first, first == "apple" || first.isEmpty {
            return "Harbor never uses the Apple menu."
        }
        if keys.contains("services") { return "Harbor never uses the Services menu." }
        return nil
    }

    // MARK: - Chromium and Electron

    static let chromiumBundleIDs: Set<String> = [
        "com.google.chrome", "com.google.chrome.beta", "com.google.chrome.dev", "com.google.chrome.canary",
        "org.chromium.chromium", "company.thebrowser.browser", "com.brave.browser", "com.brave.browser.beta",
        "com.microsoft.edgemac", "com.microsoft.edgemac.beta", "com.microsoft.edgemac.dev",
        "com.vivaldi.vivaldi", "com.operasoftware.opera", "com.operasoftware.operagx",
        "ai.perplexity.comet", "com.openai.atlas",
    ]

    /// Whether an app exposes its tree only once AXManualAccessibility is set:
    /// a Chromium browser, or any app shipping the Electron or Chromium framework.
    static func needsManualAccessibility(bundleID: String, frameworks: [String]) -> Bool {
        if chromiumBundleIDs.contains(bundleID.lowercased()) { return true }
        return frameworks.contains { name in
            let lower = name.lowercased()
            return lower == "electron framework.framework" || lower.hasSuffix("chromium framework.framework")
                || lower == "chromium embedded framework.framework"
        }
    }

    // MARK: - Opening apps

    /// What `open` was asked for: an app name or a bundle id, never a path,
    /// a URL or a document.
    enum OpenQuery: Equatable {
        case name(String)
        case bundleID(String)
        /// Nothing usable was named (`not_found`).
        case empty
        /// A path, a URL or a document (`blocked`), with the reason.
        case refused(String)
    }

    /// Endings that name a document or a script, never an app's bundle id.
    static let fileExtensions: Set<String> = [
        "txt", "rtf", "md", "pdf", "doc", "docx", "pages", "html", "htm", "json", "xml", "plist", "csv",
        "sh", "zsh", "bash", "command", "tool", "py", "rb", "pl", "js", "scpt", "scptd", "applescript",
        "workflow", "shortcut", "terminal", "webloc", "url", "inetloc", "zip", "dmg", "pkg", "mpkg",
        "png", "jpg", "jpeg", "gif", "mov", "mp4", "mp3", "prefpane", "appex", "bundle", "framework",
    ]

    /// Classifies `open`'s argument. Refused: empty or over 100 characters,
    /// control characters, anything with "/", "\\" or "://", a leading "~",
    /// or a file extension other than ".app". A trailing ".app" is dropped. A
    /// dotted word without spaces (reverse-DNS: letters, digits, "-", ".") is a
    /// bundle id and is only ever resolved as one.
    static func openQuery(_ raw: String) -> OpenQuery {
        var text = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else { return .empty }
        guard text.count <= 100 else { return .refused("That is too long to be an app's name.") }
        let pathLike = "Harbor opens apps by name, not files, folders or links."
        if text.unicodeScalars.contains(where: { $0.properties.generalCategory == .control }) { return .refused(pathLike) }
        if text.contains("/") || text.contains("\\") || text.contains("://") || text.hasPrefix("~") {
            return .refused(pathLike)
        }
        if text.lowercased().hasSuffix(".app") {
            text = String(text.dropLast(4)).trimmingCharacters(in: .whitespaces)
            guard !text.isEmpty else { return .empty }
        }
        if text.contains(":") { return .refused(pathLike) }
        guard text.contains(".") else { return .name(text) }
        let bundleChars = CharacterSet(charactersIn: "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-.")
        let parts = text.split(separator: ".", omittingEmptySubsequences: false)
        let last = String(parts.last ?? "").lowercased()
        if text.unicodeScalars.allSatisfy({ bundleChars.contains($0) }), parts.count >= 2,
           !parts.contains(where: { $0.isEmpty }), !fileExtensions.contains(last) {
            return .bundleID(text)
        }
        // A name with a dot that isn't a bundle id ("Notes.txt", "report.pdf").
        return .refused(pathLike)
    }

    /// Whether `query` names this app: its bundle id, or its name (case and
    /// diacritics folded, a trailing ".app" ignored).
    static func appMatches(_ query: String, name: String, bundleID: String) -> Bool {
        let fold = { (s: String) -> String in
            var t = s.trimmingCharacters(in: .whitespacesAndNewlines)
            if t.lowercased().hasSuffix(".app") { t = String(t.dropLast(4)) }
            return t.folding(options: [.caseInsensitive, .diacriticInsensitive], locale: nil)
        }
        let wanted = fold(query)
        guard !wanted.isEmpty else { return false }
        return wanted == bundleID.lowercased() || wanted == fold(name)
    }

    // MARK: - The person takes over

    /// Input up to this long after Harbor's own posted event is taken as Harbor's.
    static let ownEventGrace: Double = 0.25

    /// The kinds of input that mean the person is using the Mac. Pointer
    /// movement alone is not one of them.
    enum InputKind: CaseIterable, Hashable { case key, click, scroll }

    /// Whether the person took over: a key press, a click or a scroll wheel
    /// event after Harbor's last answer for this task or its last own posted
    /// event (plus the grace), whichever is later, that was not aimed at Harbor.
    /// `secondsSince` is the system's seconds since the last input of each kind;
    /// `aimedAtHarbor` says, per kind, that it went to a Harbor window. Never
    /// for a task's first action: the person just typed or clicked to ask.
    /// Times are seconds on one clock (systemUptime).
    static func userTookOver(secondsSince: [InputKind: Double], aimedAtHarbor: [InputKind: Bool], now: Double,
                             lastPostedAt: Double?, lastAnswerAt: Double?, firstAction: Bool) -> Bool {
        if firstAction { return false }
        var reference: Double?
        if let posted = lastPostedAt { reference = posted + ownEventGrace }
        if let answered = lastAnswerAt { reference = max(reference ?? answered, answered) }
        guard let reference else { return false }
        for kind in InputKind.allCases {
            guard let seconds = secondsSince[kind], seconds.isFinite, seconds >= 0 else { continue }
            if now - seconds > reference, aimedAtHarbor[kind] != true { return true }
        }
        return false
    }

    /// Whether Harbor itself received input of a kind at about the moment the
    /// system last saw that kind (it went to a Harbor window, wherever the
    /// pointer or the key window is now).
    static func harborReceived(lastHarborEventAt: Double?, inputAt: Double) -> Bool {
        guard let at = lastHarborEventAt else { return false }
        return at >= inputAt - 0.05
    }

    static let typingInHarborDetail = "You're typing in Harbor"
    static let keyDuringSwitchDetail = "You pressed a key while Harbor was switching apps"

    /// Whether Harbor must keep the front because the person is typing in it.
    /// With Harbor frontmost and a text input of Harbor's holding the keyboard,
    /// a key press after Harbor's last answer for this task or its last own
    /// posted event (plus the grace), whichever is later (only once the task
    /// has an answer: `lastPostedAt` is app-wide), and not followed by a
    /// click, means they are typing there: giving another app the front would
    /// send their next keys into it. A click after the key (a card's button)
    /// goes ahead, as does a key press on a focused button rather than in a text
    /// input. Nothing to compare with (the task's first event, which follows the
    /// Return that sent the request) goes ahead. Harbor not frontmost: never.
    /// Times are seconds on one clock (systemUptime).
    static func typingInHarbor(secondsSince: [InputKind: Double], now: Double, harborFrontmost: Bool,
                               harborTextHasKeyboard: Bool, lastPostedAt: Double?, lastAnswerAt: Double?) -> Bool {
        guard harborFrontmost, harborTextHasKeyboard else { return false }
        // The task's first event has no answer yet: it goes ahead, whatever
        // Harbor posted in an earlier task. Harbor's own last event only ever
        // moves a task's answer time later.
        guard let answered = lastAnswerAt else { return false }
        var reference = answered
        if let posted = lastPostedAt { reference = max(reference, posted + ownEventGrace) }
        guard let keySeconds = secondsSince[.key], keySeconds.isFinite, keySeconds >= 0 else { return false }
        let keyAt = now - keySeconds
        guard keyAt > reference else { return false }
        if let clickSeconds = secondsSince[.click], clickSeconds.isFinite, clickSeconds >= 0,
           now - clickSeconds >= keyAt {
            return false
        }
        return true
    }

    // MARK: - Binding actions to the judged app

    /// Why a key, a menu item or a window-level scroll must not go to the app
    /// in front, or nil: there is no snapshot yet, or the front app or the app
    /// holding the keyboard is not the one the last snapshot was read from.
    /// `keyboardPID` is nil when only Harbor (or nothing readable) holds it.
    static func frontBindingProblem(snapshotPID: Int32?, frontPID: Int32, keyboardPID: Int32?) -> String? {
        guard let snapshotPID else { return "Harbor hasn't read this window yet." }
        if frontPID != snapshotPID { return "A different app is in front now." }
        if let keyboardPID, keyboardPID != snapshotPID { return "Another app has the keyboard now." }
        return nil
    }

    /// Why an action on an element must not go ahead, or nil: no snapshot yet,
    /// or the element's process is neither the snapshot's app nor one the
    /// snapshot's walk accepted.
    static func elementBindingProblem(ownerPID: Int32?, snapshotPID: Int32?, accepted: Set<Int32>) -> String? {
        guard let snapshotPID else { return "Harbor hasn't read this window yet." }
        guard let ownerPID else { return "Harbor couldn't tell which app that element belongs to." }
        if ownerPID == snapshotPID || accepted.contains(ownerPID) { return nil }
        return "That element belongs to an app Harbor hasn't read in this task."
    }

    // MARK: - The app a request from Harbor acts on

    /// The person asks in Harbor's own panel or window, and asking makes Harbor
    /// the frontmost app (OverlayPanel.takeKeyboard, HarborWindowController.present).
    /// So the app Harbor acts on is the app in front when that is not Harbor, and
    /// otherwise the last ordinary app that was in front before Harbor: the one
    /// the person was using just before they asked.

    /// Whether an app that just came to the front is remembered as that app:
    /// never Harbor, and only an ordinary app (one with a Dock icon), so a
    /// menu-bar helper or a system prompt passing through doesn't replace it.
    static func remembersAsTarget(isHarbor: Bool, isRegular: Bool) -> Bool {
        !isHarbor && isRegular
    }

    /// The app last in front before Harbor, as it is now.
    struct RememberedApp: Equatable {
        var pid: Int32
        var name: String
        var running: Bool
        var hidden: Bool
    }

    enum TargetChoice: Equatable {
        /// An app other than Harbor is in front: use it, as before.
        case front
        /// Harbor is in front: give this app the front again, then use it.
        case bringBack(Int32)
        /// Harbor is in front, and the app last in front before it is not the
        /// one this task last read: the person went to another app. Never brought
        /// forward and never acted on; a reading reports it where it is, so the
        /// task stops as for any other app that came to the front.
        case moved(Int32)
        /// Nothing to use; the plain sentence to answer with.
        case refuse(String)
    }

    static let noEarlierApp = "Harbor doesn't know which app you were using. Click in it, then ask again."

    /// Where an app control event goes. `snapshotPID` is the app this task's
    /// last reading came from (nil before the first reading).
    static func targetChoice(frontPID: Int32?, harborPID: Int32, remembered: RememberedApp?,
                             snapshotPID: Int32?) -> TargetChoice {
        guard let frontPID else { return .refuse("No app is in front.") }
        if frontPID != harborPID { return .front }
        guard let remembered, remembered.pid != harborPID else { return .refuse(noEarlierApp) }
        let name = remembered.name.isEmpty ? "The app you were using" : remembered.name
        guard remembered.running else { return .refuse("\(name) has quit.") }
        if let snapshotPID, snapshotPID != remembered.pid { return .moved(remembered.pid) }
        guard !remembered.hidden else { return .refuse("\(name) is hidden. Show it, then ask again.") }
        return .bringBack(remembered.pid)
    }

    /// How long an app brought back has to become the frontmost app, and the
    /// moment after that for its window to take the keyboard.
    static let bringBackWait: Double = 1.0
    static let bringBackSettle: Double = 0.15

    /// Whether a check that the app in front is still the one read must look at
    /// `nowPID`: Harbor coming to the front (the person clicked a card in its
    /// panel) is not another app coming to the front.
    static func frontChangeMatters(nowPID: Int32?, readPID: Int32, harborPID: Int32) -> Bool {
        guard let nowPID else { return false }
        return nowPID != readPID && nowPID != harborPID
    }

    // MARK: - Walk limits

    /// How deep the walk of a window goes, counting every element on the way.
    static let maxWalkDepth = 40

    /// Whether the walk enters an element: not past the depth cap and not one
    /// already visited in this walk (an app can report a cycle).
    static func walkEnters(level: Int, alreadyVisited: Bool) -> Bool {
        !alreadyVisited && level <= maxWalkDepth
    }

    // MARK: - Settling

    static let settleQuiet: Double = 0.18
    static let settleMax: Double = 2.0
    static let settleFloor: Double = 0.08

    /// Whether the window has settled: quiet for 180 ms after at least 80 ms, or
    /// 2 s in all. `sinceChange` counts from the action when nothing changed.
    static func settled(elapsed: Double, sinceChange: Double) -> Bool {
        if elapsed >= settleMax { return true }
        return elapsed >= settleFloor && sinceChange >= settleQuiet
    }

    // MARK: - Geometry

    /// An Accessibility frame (global, origin at the primary display's top left,
    /// y down) as an AppKit screen rectangle (origin at the primary display's
    /// bottom left, y up). The same formula holds on every display, since both
    /// spaces are anchored to the primary display.
    static func appKitRect(fromAX frame: CGRect, primaryHeight: CGFloat) -> CGRect {
        CGRect(x: frame.minX, y: primaryHeight - frame.maxY, width: frame.width, height: frame.height)
    }

    static func axRect(fromAppKit frame: CGRect, primaryHeight: CGFloat) -> CGRect {
        CGRect(x: frame.minX, y: primaryHeight - frame.maxY, width: frame.width, height: frame.height)
    }

    enum Visibility: Equatable { case on, off, unknown }

    /// Whether an element's frame is within the visible area `clip`. A frame
    /// that couldn't be read is unknown (kept); an empty one is unknown too, so
    /// its children are still looked at.
    static func visibility(of frame: CGRect?, in clip: CGRect) -> Visibility {
        guard let frame, frame.width > 0, frame.height > 0 else { return .unknown }
        guard clip.width > 0, clip.height > 0 else { return .unknown }
        return frame.intersects(clip) ? .on : .off
    }

    /// The scroll wheel's pixel deltas for `amount` pages of a view `size` high
    /// and wide, in `direction` (wheel1 is vertical, positive scrolls up).
    static func wheelDeltas(direction: String, amount: Int, size: CGSize) -> (dy: Int32, dx: Int32)? {
        let pages = CGFloat(max(1, min(10, amount)))
        let height = max(40, size.height * 0.85) * pages, width = max(40, size.width * 0.85) * pages
        switch direction {
        case "down": return (Int32(-height.rounded()), 0)
        case "up": return (Int32(height.rounded()), 0)
        case "right": return (0, Int32(-width.rounded()))
        case "left": return (0, Int32(width.rounded()))
        default: return nil
        }
    }

    /// The Accessibility actions that scroll a page in `direction`.
    static func pageAction(_ direction: String) -> String? {
        switch direction {
        case "down": return "AXScrollDownByPage"
        case "up": return "AXScrollUpByPage"
        case "left": return "AXScrollLeftByPage"
        case "right": return "AXScrollRightByPage"
        default: return nil
        }
    }
}

/// One `screen_act` request, as the backend sent it (contract.py Action.to_wire
/// plus `observe` and `max_nodes`).
struct ScreenActRequest: Sendable {
    var kind: String
    var id: Int?
    var fp: String
    var text: String
    var combo: String
    var path: [String]
    var direction: String
    var amount: Int
    var app: String
    var observe: Bool
    var maxNodes: Int?

    init(_ payload: [String: Any]) {
        kind = payload["kind"] as? String ?? ""
        id = ScreenActRequest.int(payload["id"])
        fp = payload["fp"] as? String ?? ""
        text = payload["text"] as? String ?? ""
        combo = payload["combo"] as? String ?? ""
        path = (payload["path"] as? [Any] ?? []).compactMap { $0 as? String }
        direction = (payload["direction"] as? String ?? "").lowercased()
        amount = ScreenActRequest.int(payload["amount"]) ?? 1
        app = payload["app"] as? String ?? ""
        observe = payload["observe"] as? Bool ?? false
        maxNodes = ScreenActRequest.int(payload["max_nodes"])
    }

    /// A whole number from a JSON payload. JSONSerialization hands numbers back as
    /// NSNumber, and Swift's `is Bool` is true for the numbers 0 and 1, so the
    /// real boolean is told apart by its CoreFoundation type instead. Element
    /// ids, amounts and node counts are never negative or huge, so a number
    /// outside 0 ..< 9e15 is no number here, whether it came as an integer or
    /// as a double (callers: `id`, `amount`, `max_nodes`, ScreenBridge's
    /// `max_nodes`; each treats nil as it treated a negative number before).
    static func int(_ value: Any?) -> Int? {
        guard let n = value as? NSNumber, CFGetTypeID(n) != CFBooleanGetTypeID() else { return nil }
        if let i = value as? Int {
            guard i >= 0, Double(i) < intLimit else { return nil }
            return i
        }
        let d = n.doubleValue
        guard d == d.rounded(), d >= 0, d < intLimit else { return nil }
        return Int(d)
    }

    static let intLimit: Double = 9e15
}
