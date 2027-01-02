// Contract for app control's pure rules (app/Sources/HarborApp/ScreenLogic.swift
// and the never list in ScreenFloor.swift): role words, labels, fingerprints,
// element numbers, the wire shape, key combinations, menu titles, the never
// list, the "person took over" timing, settling and frame conversion.
// Pure logic: never touches Accessibility, posts no events, launches nothing.
import CoreGraphics
import Foundation

@main
struct ScreenControlChecks {
    static func main() {
        var count = 0
        func check(_ condition: Bool, _ message: String) {
            count += 1
            if !condition { fputs("FAIL: \(message)\n", stderr); exit(1) }
        }
        typealias L = ScreenLogic

        // Role words: only contract.py's ROLES, subroles decide.
        let contractRoles = ["button", "link", "textfield", "textarea", "searchfield", "combobox", "checkbox",
                             "radio", "switch", "popup", "menubutton", "tab", "slider", "stepper", "row", "cell",
                             "text", "heading", "image", "list", "table", "outline", "group", "toolbar", "menu",
                             "menuitem", "scrollarea", "webarea", "dialog", "sheet", "window", "element"]
        check(L.roleWords == Set(contractRoles), "role words are exactly contract.py's ROLES")
        check(L.roleWord(role: "AXButton", subrole: "") == "button", "button")
        check(L.roleWord(role: "AXButton", subrole: "AXToggle") == "checkbox", "a toggle button is a checkbox")
        check(L.roleWord(role: "AXCheckBox", subrole: "AXSwitch") == "switch", "a switch")
        check(L.roleWord(role: "AXCheckBox", subrole: "") == "checkbox", "checkbox")
        check(L.roleWord(role: "AXTextField", subrole: "AXSearchField") == "searchfield", "search field")
        check(L.roleWord(role: "AXTextField", subrole: "AXSecureTextField") == "textfield", "secure field is a textfield")
        check(L.isSecure(role: "AXTextField", subrole: "AXSecureTextField"), "secure subrole is secure")
        check(!L.isSecure(role: "AXTextField", subrole: "AXSearchField"), "search field is not secure")
        check(L.roleWord(role: "AXRadioButton", subrole: "AXTabButton") == "tab", "a tab button is a tab")
        check(L.roleWord(role: "AXRadioButton", subrole: "") == "radio", "radio")
        check(L.roleWord(role: "AXPopUpButton", subrole: "") == "popup", "popup")
        check(L.roleWord(role: "AXMenuButton", subrole: "") == "menubutton", "menu button")
        check(L.roleWord(role: "AXIncrementor", subrole: "") == "stepper", "stepper")
        check(L.roleWord(role: "AXStaticText", subrole: "") == "text", "text")
        check(L.roleWord(role: "AXWindow", subrole: "AXDialog") == "dialog", "dialog window")
        check(L.roleWord(role: "AXWindow", subrole: "AXStandardWindow") == "window", "window")
        check(L.roleWord(role: "AXSheet", subrole: "") == "sheet", "sheet")
        check(L.roleWord(role: "AXSomethingNew", subrole: "") == "element", "unknown role is element")
        for skipped in ["AXScrollBar", "AXGrowArea", "AXSplitter", "AXRuler", "AXMenuBar"] {
            check(L.roleWord(role: skipped, subrole: "") == nil, "\(skipped) is skipped")
        }
        for role in ["AXButton", "AXLink", "AXTextArea", "AXComboBox", "AXSlider", "AXRow", "AXCell", "AXHeading",
                     "AXImage", "AXList", "AXTable", "AXOutline", "AXGroup", "AXToolbar", "AXMenu", "AXMenuItem",
                     "AXScrollArea", "AXWebArea"] {
            check(L.roleWords.contains(L.roleWord(role: role, subrole: "") ?? "-"), "\(role) maps to a contract word")
        }

        // What is emitted.
        check(L.emits(role: "button", label: "", value: ""), "controls always")
        check(!L.emits(role: "group", label: "", value: ""), "unlabelled container walked through")
        check(L.emits(role: "group", label: "Sidebar", value: ""), "labelled container emitted")
        check(!L.emits(role: "text", label: "", value: ""), "empty text skipped")
        check(L.emits(role: "text", label: "Hello", value: ""), "text with content")
        check(!L.emits(role: "image", label: "", value: ""), "unlabelled image skipped")
        check(L.emits(role: "cell", label: "", value: "42"), "cell with content")

        // Labels: title, description, title element, help; private-use glyphs out; clipped.
        check(L.chooseLabel(title: "Send", description: "x", titleElement: nil, help: nil) == "Send", "title first")
        check(L.chooseLabel(title: "", description: "Close", titleElement: nil, help: "h") == "Close", "then description")
        check(L.chooseLabel(title: nil, description: "", titleElement: "Name:", help: "h") == "Name:", "then title element")
        check(L.chooseLabel(title: nil, description: nil, titleElement: nil, help: "Helps") == "Helps", "then help")
        check(L.chooseLabel(title: "\u{F8FF}\u{E001}", description: "Share", titleElement: nil, help: nil) == "Share",
              "a title of icon glyphs only counts as empty")
        check(L.clean("  Save\u{E000}  as\n PDF ", limit: 120) == "Save as PDF", "glyphs and whitespace cleaned")
        let long = L.chooseLabel(title: String(repeating: "a", count: 300), description: nil, titleElement: nil, help: nil)
        check(long.count == 120 && long.hasSuffix("…"), "label clipped to 120")
        check(L.clean("a\u{202E}b", limit: 10) == "ab", "display-changing characters removed")
        check(L.checked(from: NSNumber(value: 1)) == "on" && L.checked(from: NSNumber(value: 0)) == "off"
              && L.checked(from: NSNumber(value: 2)) == "mixed" && L.checked(from: nil) == nil, "checked states")
        check(L.valueText(NSNumber(value: 5.0)) == "5" && L.valueText(NSNumber(value: 0.5)) == "0.5", "numbers")
        check(L.valueText(String(repeating: "b", count: 400)).count == 160, "value clipped to 160")

        // Fingerprint: 10 hex characters, stable, from role, label and ancestors only.
        let fp = L.fingerprint(role: "button", label: "Send", ancestors: ["toolbar"])
        check(fp.count == 10 && fp.allSatisfy { $0.isHexDigit }, "10 hex characters")
        check(fp == L.fingerprint(role: "button", label: "Send", ancestors: ["toolbar"]), "stable")
        check(fp != L.fingerprint(role: "button", label: "Delete", ancestors: ["toolbar"]), "label matters")
        check(fp != L.fingerprint(role: "link", label: "Send", ancestors: ["toolbar"]), "role matters")
        check(fp != L.fingerprint(role: "button", label: "Send", ancestors: ["sheet", "toolbar"]), "ancestors matter")
        check(L.fnv1a64("") == 0xcbf2_9ce4_8422_2325, "FNV-1a offset basis")
        check(L.fnv1a64("a") == 0xaf63_dc4c_8601_ec8c, "FNV-1a of \"a\"")

        // Element numbers: from 1, first sight, kept, never reused.
        var ids = L.IDRegistry<String>()
        check(ids.id(for: "send") == 1 && ids.id(for: "cancel") == 2 && ids.id(for: "send") == 1, "kept per element")
        check(ids.id(for: "new") == 3 && ids.known("cancel") == 2 && ids.known("gone") == nil, "next number, lookups")

        // Wire: false and empty keys left out except id, role and enabled; never a secure value.
        var node = L.Node(id: 4, role: "textfield")
        node.secure = true
        node.value = "hunter2"
        node.enabled = false
        let wire = node.wire()
        check(wire["id"] as? Int == 4 && wire["role"] as? String == "textfield" && wire["enabled"] as? Bool == false,
              "id, role, enabled always")
        check(wire["value"] == nil && wire["secure"] as? Bool == true, "secure value never sent")
        check(wire["label"] == nil && wire["focused"] == nil && wire["parent"] == nil && wire["more"] == nil,
              "empty keys left out")
        var button = L.Node(id: 1, role: "button")
        button.parent = 7; button.depth = 2; button.label = "Send"; button.canPress = true; button.more = 3; button.fp = fp
        let b = button.wire()
        check(b["parent"] as? Int == 7 && b["depth"] as? Int == 2 && b["can_press"] as? Bool == true
              && b["more"] as? Int == 3 && b["fp"] as? String == fp && b["label"] as? String == "Send", "keys present")
        let snap = L.snapshotWire(appName: "Mail", bundleID: "com.apple.mail", title: "New Message", modal: false,
                                  defaultID: 1, cancelID: nil, focusID: 4, nodes: [button, node], truncated: false,
                                  elapsedMS: 84)
        check(snap["ok"] as? Bool == true && (snap["app"] as? [String: Any])?["bundle_id"] as? String == "com.apple.mail",
              "snapshot app")
        let window = snap["window"] as? [String: Any]
        check(window?["default"] as? Int == 1 && window?["cancel"] is NSNull && window?["modal"] as? Bool == false,
              "snapshot window")
        check(snap["focus"] as? Int == 4 && (snap["nodes"] as? [[String: Any]])?.count == 2, "snapshot focus, nodes")
        check(JSONSerialization.isValidJSONObject(snap), "snapshot is JSON")
        let failure = L.failure(L.errBlocked, "No.")
        check(failure["ok"] as? Bool == false && failure["error"] as? String == "blocked", "error shape")
        check(L.clampNodes(10) == 50 && L.clampNodes(5000) == 800 && L.clampNodes(300) == 300 && L.clampNodes(nil) == 250,
              "max_nodes clamped")

        // Key combinations.
        let save = L.parseCombo("cmd+s")
        check(save?.command == true && save?.keyCode == 0x01 && save?.character == "s" && save?.shift == false, "cmd+s")
        let shifted = L.parseCombo("Shift+Command+Z")
        check(shifted?.command == true && shifted?.shift == true && shifted?.keyCode == 0x06, "any order, any case")
        check(L.parseCombo("ctrl-alt-delete")?.control == true && L.parseCombo("ctrl-alt-delete")?.option == true
              && L.parseCombo("ctrl-alt-delete")?.keyCode == 0x33, "dashes and delete")
        check(L.parseCombo("option+⌘+left")?.keyCode == 0x7B, "aliases and arrows")
        check(L.parseCombo("return")?.keyCode == 0x24 && L.parseCombo("enter")?.keyCode == 0x24, "return, enter")
        check(L.parseCombo("escape")?.keyCode == 0x35 && L.parseCombo("esc")?.keyCode == 0x35, "escape")
        check(L.parseCombo("tab")?.keyCode == 0x30 && L.parseCombo("space")?.keyCode == 0x31, "tab, space")
        check(L.parseCombo("backspace")?.keyCode == 0x33, "backspace")
        check(L.parseCombo("page down")?.keyCode == 0x79 && L.parseCombo("pageup")?.keyCode == 0x74, "page keys")
        check(L.parseCombo("home")?.keyCode == 0x73 && L.parseCombo("end")?.keyCode == 0x77, "home, end")
        check(L.parseCombo("f1")?.keyCode == 0x7A && L.parseCombo("F12")?.keyCode == 0x6F && L.parseCombo("f5")?.keyCode == 0x60,
              "function keys")
        check(L.parseCombo("cmd+1")?.keyCode == 0x12, "digits")
        check(L.parseCombo("cmd+return")?.character == nil, "named keys carry no character")
        check(L.parseCombo("cmd s")?.command == true, "spaces separate")
        // Exactly the names the backend sends (modifiers cmd, shift, alt, ctrl joined by "+").
        let backendKeys: [String: UInt16] = [
            "return": 0x24, "enter": 0x24, "escape": 0x35, "tab": 0x30, "space": 0x31, "delete": 0x33,
            "forwarddelete": 0x75, "up": 0x7E, "down": 0x7D, "left": 0x7B, "right": 0x7C, "home": 0x73,
            "end": 0x77, "pageup": 0x74, "pagedown": 0x79, "comma": 0x2B, "period": 0x2F, "slash": 0x2C,
            "backslash": 0x2A, "minus": 0x1B, "equal": 0x18, "semicolon": 0x29, "quote": 0x27, "grave": 0x32,
            "leftbracket": 0x21, "rightbracket": 0x1E, "a": 0x00, "z": 0x06, "0": 0x1D, "9": 0x19,
        ]
        for (name, code) in backendKeys {
            check(L.parseCombo(name)?.keyCode == code, "backend key \(name)")
            let all = L.parseCombo("cmd+shift+alt+ctrl+" + name)
            check(all?.keyCode == code && all?.command == true && all?.shift == true && all?.option == true
                  && all?.control == true, "backend key \(name) with every modifier")
        }
        for n in 1...12 { check(L.parseCombo("f\(n)") != nil, "backend key f\(n)") }
        check(L.parseCombo("cmd+comma")?.character == ",", "punctuation names carry their character")
        check(L.parseCombo("command+option+control+esc")?.keyCode == 0x35, "aliases still accepted")
        check(L.parseCombo("") == nil && L.parseCombo("cmd+") == nil && L.parseCombo("hyper+s") == nil
              && L.parseCombo("cmd+s+t") == nil && L.parseCombo("f13") == nil && L.parseCombo("cmd+é") == nil,
              "malformed combinations refused")

        // Typing when a value write is ignored: whole grapheme clusters, at most
        // 20 UTF-16 units a piece, never a line break, tab or control character.
        check(L.typingChunks("") == [] && L.typingChunks("hello") == ["hello"], "short text is one piece")
        let longText = String(repeating: "abcdefghij", count: 5)
        let pieces = L.typingChunks(longText) ?? []
        check(pieces.count == 3 && pieces.joined() == longText && pieces.allSatisfy { $0.utf16.count <= 20 }, "cut at 20 units")
        let emoji = String(repeating: "\u{1F600}", count: 15)          // 2 units each
        let emojiPieces = L.typingChunks(emoji) ?? []
        check(emojiPieces.joined() == emoji && emojiPieces.allSatisfy { $0.utf16.count <= 20 && $0.utf16.count % 2 == 0 },
              "surrogate pairs never split")
        let family = "a" + String(repeating: "\u{1F468}\u{200D}\u{1F469}\u{200D}\u{1F467}", count: 3)  // 8 units each
        let familyPieces = L.typingChunks(family) ?? []
        check(familyPieces.joined() == family && familyPieces.allSatisfy { $0.utf16.count <= 20 }
              && familyPieces.dropFirst().allSatisfy { $0.count >= 1 && $0.unicodeScalars.first != "\u{200D}" },
              "grapheme clusters never split")
        check(L.typingChunks("e\u{301}" + String(repeating: "x", count: 19)) == ["e\u{301}" + String(repeating: "x", count: 18), "x"],
              "a combining mark stays with its letter")
        check(L.typingChunks("a" + String(repeating: "\u{301}", count: 25)) == nil, "an over-long cluster can't be typed")
        check(L.typingChunks("abc", maxUnits: 0) == nil, "no zero-size pieces")
        for broken in ["one\ntwo", "one\rtwo", "a\r\nb", "a\u{2028}b", "a\u{2029}b", "a\u{85}b", "tab\there", "bell\u{7}"] {
            check(L.typingRefusal(broken) != nil, "never typed: \(broken.unicodeScalars.map { $0.value })")
        }
        check(L.typingRefusal("one\ntwo")?.contains("line break") == true, "the detail names the line break")
        check(L.typingUnitLimit == 240 && L.typingUnitLimit / L.typingChunkUnits == 12, "at most 12 pieces")
        check(L.typingLengthRefusal(String(repeating: "a", count: 240)) == nil, "240 units are typed")
        check(L.typingLengthRefusal(String(repeating: "a", count: 241))?.contains("too long") == true, "241 are not")
        check(L.typingLengthRefusal(String(repeating: "\u{1F600}", count: 121)) != nil
              && L.typingLengthRefusal(String(repeating: "\u{1F600}", count: 120)) == nil, "counted in UTF-16 units")
        // The person's own input while Harbor types (from the hardware state).
        check(L.inputSince(secondsSince: [.key: 0.2, .click: 9, .scroll: 9], now: 100, start: 99.5), "a key press while typing")
        check(L.inputSince(secondsSince: [.key: 9, .click: 0.1, .scroll: 9], now: 100, start: 99.5), "a click while typing")
        check(!L.inputSince(secondsSince: [.key: 1, .click: 9, .scroll: .infinity], now: 100, start: 99.5),
              "input before typing began does not count")
        // An unreadable value is marked, never sent as an empty one.
        check(L.valueIsUnread(read: false, noValue: false) && !L.valueIsUnread(read: true, noValue: false)
              && !L.valueIsUnread(read: false, noValue: true), "unread only on a failed read")
        var unread = L.Node(id: 9, role: "textarea")
        unread.valueUnread = true
        check(unread.wire()["value_unread"] as? Bool == true && unread.wire()["value"] == nil, "value_unread sent")
        check(L.Node(id: 9, role: "textarea").wire()["value_unread"] == nil, "left out when read")
        unread.secure = true
        check(unread.wire()["value_unread"] == nil, "never for a secure field")
        check(L.typingRefusal("Meeting moved to 3 pm, café ✓ \u{1F600}") == nil, "ordinary text is typed")

        // Menu titles.
        check(L.menuForm("  Export   as PDF... ") == "export as pdf…", "trimmed, spaces collapsed, ... is …, lower case")
        check(L.menuMatch("Export", in: ["Open…", "Export…"]) == 1, "a request without … finds the item that has it")
        check(L.menuMatch("Export", in: ["Export…", "Export"]) == 1, "an exact title wins over the … form")
        check(L.menuMatch("Print…", in: ["Print"]) == nil, "a request with … never finds an item without it")
        check(L.menuMatch("export as pdf...", in: ["Export", "Export as PDF…", "Print…"]) == 1, "matched")
        check(L.menuMatch("Export as PDF…", in: ["Export as PDF..."]) == 0, "… and ... are the same")
        check(L.menuMatch("Save", in: ["Save As…"]) == nil && L.menuMatch("", in: ["File"]) == nil, "no partial match")
        check(L.menuMatch("Résumé", in: ["Resume"]) == nil && L.menuMatch("Dēlete", in: ["Delete"]) == nil,
              "no accent folding")
        check(L.menuMatch("résumé", in: ["Résumé"]) == 0, "case still folded")
        check(L.menuMatch("Dele\u{200B}te", in: ["Delete"]) == nil && L.menuMatch("Del\u{00AD}ete", in: ["Delete"]) == nil,
              "zero-width and soft hyphen never match")
        for hidden in ["Dele\u{200B}te", "Del\u{00AD}ete", "Delete\u{202E}", "\u{E000}Delete", "Dele\u{0007}te",
                       "\u{FEFF}Delete"] {
            check(L.menuTitleHasHiddenCharacters(hidden), "hidden character in \(hidden.unicodeScalars.map { $0.value })")
            check(L.menuPathRefusal(["Edit", hidden]) != nil, "a path with a hidden character is refused")
        }
        check(!L.menuTitleHasHiddenCharacters("Export as PDF…") && !L.menuTitleHasHiddenCharacters("Dēlete"),
              "visible text is not hidden")
        let missing = L.menuMissingDetail("Exprot", titles: ["New", "Open…", "Save"])
        check(missing.contains("Exprot") && missing.contains("Open…") && missing.count <= 280, "not found lists titles")

        // The never list.
        check(L.floorReason(bundleID: "com.1password.1password", appName: "1Password") != nil, "1Password")
        check(L.floorReason(bundleID: "com.AgileBits.onepassword7", appName: "") != nil, "bundle ids folded")
        check(L.floorReason(bundleID: "", appName: "Bitwarden") != nil, "by name")
        check(L.floorReason(bundleID: "com.apple.Passwords", appName: "Passwords") != nil, "Apple Passwords")
        check(L.floorReason(bundleID: "com.apple.keychainaccess", appName: "Keychain Access") != nil, "Keychain Access")
        check(L.floorReason(bundleID: "org.keepassxc.keepassxc", appName: "KeePassXC") != nil, "KeePassXC")
        check(L.floorReason(bundleID: "com.apple.SecurityAgent", appName: "SecurityAgent") != nil, "SecurityAgent")
        check(L.floorReason(bundleID: "com.apple.coreservices.uiagent", appName: "CoreServicesUIAgent") != nil, "CSUIAgent")
        check(L.floorReason(bundleID: "com.apple.UserNotificationCenter", appName: "") != nil, "UserNotificationCenter")
        check(L.floorReason(bundleID: "com.apple.Terminal", appName: "Terminal") != nil, "Terminal")
        check(L.floorReason(bundleID: "com.googlecode.iterm2", appName: "iTerm2") != nil, "iTerm2")
        check(L.floorReason(bundleID: "dev.warp.Warp-Stable", appName: "Warp") != nil, "Warp")
        check(L.floorReason(bundleID: "com.mitchellh.ghostty", appName: "Ghostty") != nil, "Ghostty")
        check(L.floorReason(bundleID: "", appName: "kitty") != nil && L.floorReason(bundleID: "", appName: "Alacritty") != nil,
              "terminals by name")
        check(L.floorReason(bundleID: "com.example.harbor", appName: "Harbor", harborBundleID: "com.example.Harbor") != nil,
              "Harbor itself")
        check(L.floorReason(bundleID: "com.apple.mail", appName: "Mail") == nil, "Mail is fine")
        check(L.floorReason(bundleID: "com.apple.Safari", appName: "Safari") == nil, "Safari is fine")
        // System Settings is refused as a whole, by bundle id or name, whatever pane is open.
        check(L.floorReason(bundleID: "com.apple.systempreferences", appName: "System Settings") != nil, "System Settings")
        check(L.floorReason(bundleID: "com.apple.Settings", appName: "") != nil, "com.apple.Settings")
        check(L.floorReason(bundleID: "com.apple.systempreferences.extensionhost", appName: "") != nil, "pane extension host")
        check(L.floorReason(bundleID: "", appName: "System Preferences") != nil
              && L.floorReason(bundleID: "", appName: "System Settings") != nil, "System Settings by name")
        // Scripting, code editors and IDEs, more terminals, remote control.
        let refusedApps: [(String, String)] = [
            ("com.apple.ScriptEditor2", "Script Editor"), ("com.apple.Automator", "Automator"),
            ("com.apple.shortcuts", "Shortcuts"), ("com.microsoft.VSCode", "Code"),
            ("com.microsoft.VSCodeInsiders", "Code - Insiders"), ("com.vscodium", "VSCodium"),
            ("com.todesktop.230313mzl4w4u92", "Cursor"), ("com.exafunction.windsurf", "Windsurf"),
            ("dev.zed.Zed", "Zed"), ("com.apple.dt.Xcode", "Xcode"), ("com.jetbrains.intellij", "IntelliJ IDEA"),
            ("com.jetbrains.pycharm.ce", "PyCharm CE"), ("com.jetbrains.fleet", "Fleet"),
            ("com.sublimetext.4", "Sublime Text"), ("com.panic.Nova", "Nova"),
            ("com.google.android.studio", "Android Studio"), ("org.tabby", "Tabby"),
            ("com.raphaelamorim.rio", "Rio"), ("com.apple.ScreenSharing", "Screen Sharing"),
            ("com.apple.RemoteDesktop", "Remote Desktop"), ("com.teamviewer.TeamViewer", "TeamViewer"),
            ("com.philandro.anydesk", "AnyDesk"),
        ]
        for (bundle, name) in refusedApps {
            check(L.floorReason(bundleID: bundle, appName: "") != nil, "\(bundle) refused by bundle id")
            check(L.floorReason(bundleID: "", appName: name) != nil, "\(name) refused by name")
        }
        check(L.floorReason(bundleID: "", appName: "cool-retro-term") != nil, "cool-retro-term by name")
        let moreRefused: [(String, String)] = [
            ("dev.kiro.desktop", "Kiro"), ("com.trae.app", "Trae"), ("com.voideditor.code", "Void"),
            ("com.rstudio.positron", "Positron"), ("com.visualstudio.code.oss", "Code - OSS"),
            ("com.barebones.bbedit", "BBEdit"), ("com.macromates.TextMate", "TextMate"), ("org.gnu.Emacs", "Emacs"),
            ("org.vim.MacVim", "MacVim"), ("com.latenightsw.ScriptDebugger8", "Script Debugger"),
            ("com.stairways.keyboardmaestro.editor", "Keyboard Maestro"), ("org.hammerspoon.Hammerspoon", "Hammerspoon"),
            ("com.docker.docker", "Docker Desktop"), ("com.utmapp.UTM", "UTM"),
            ("com.parallels.desktop.console", "Parallels Desktop"), ("com.vmware.fusion", "VMware Fusion"),
            ("org.virtualbox.app.VirtualBox", "VirtualBox"), ("com.apple.CoreAuthUI", "coreauthui"),
            ("com.yourcompany.cool-retro-term", "cool-retro-term"),
        ]
        for (bundle, name) in moreRefused {
            check(L.floorReason(bundleID: bundle, appName: "") != nil, "\(bundle) refused by bundle id")
            check(L.floorReason(bundleID: "", appName: name) != nil, "\(name) refused by name")
        }
        let tools: [(String, String)] = [
            ("com.raycast.macos", "Raycast"), ("com.runningwithcrayons.Alfred", "Alfred 5"),
            ("at.obdev.LaunchBar", "LaunchBar"), ("com.apple.ActivityMonitor", "Activity Monitor"),
            ("com.apple.DiskUtility", "Disk Utility"), ("com.apple.MigrateAssistant", "Migration Assistant"),
            ("com.apple.bootcampassistant", "Boot Camp Assistant"), ("com.apple.DirectoryUtility", "Directory Utility"),
            ("com.apple.Console", "Console"), ("com.apple.keychainaccess", "Keychain Access"),
        ]
        for (bundle, name) in tools {
            check(L.floorReason(bundleID: bundle, appName: "") != nil, "\(bundle) refused by bundle id")
            check(L.floorReason(bundleID: "", appName: name) != nil, "\(name) refused by name")
        }
        check(L.floorReason(bundleID: "", appName: "Keeper") != nil, "Keeper by its bare name")
        for (bundle, name) in [("com.apple.installer", "Installer"), ("at.obdev.littlesnitch.agent", "Little Snitch 6"),
                               ("com.objective-see.lulu.app", "LuLu")] {
            check(L.floorReason(bundleID: bundle, appName: "") != nil, "\(bundle) refused by id or prefix")
            check(L.floorReason(bundleID: "", appName: name) != nil, "\(name) refused by name")
        }
        // Entries of the backend's list, matched here by name, prefix or id.
        for name in ["1Password 7", "1Password 8", "Keeper Password Manager", "Keyboard Maestro Editor", "Xcode-beta"] {
            check(L.floorReason(bundleID: "", appName: name) != nil, "\(name) refused by name")
        }
        for bundle in ["com.apple.coreservicesuiagent", "com.apple.universalaccessauthwarn",
                       "com.markmcguill.strongbox.mac-pro", "com.vscodium.other", "dev.zed.zed-nightly", "dev.zed.other",
                       "com.philandro.anydesk.helper", "com.philandro.other", "at.obdev.LaunchBar.helper",
                       "com.rstudio.positron.helper"] {
            check(L.floorReason(bundleID: bundle, appName: "") != nil, "\(bundle) refused by id or prefix")
        }
        check(ScreenFloor.codeEditors.bundlePrefixes.contains("com.vscodium."),
              "VSCodium bundle prefix parity with service/screen/risk.py")
        check(L.floorReason(bundleID: "com.vscodium.helper", appName: "") != nil,
              "com.vscodium.helper refused by prefix")
        check(L.floorReason(bundleID: "com.apple.Preview", appName: "Preview") == nil
              && L.floorReason(bundleID: "com.apple.calculator", appName: "Calculator") == nil, "other Apple apps allowed")
        for bundle in ["com.apple.dt.Instruments", "com.exafunction.anything", "com.nordsec.nordvpn",
                       "com.example.HarborPreview", "dev.harbor.helper"] {
            check(L.floorReason(bundleID: bundle, appName: "") != nil, "\(bundle) refused by prefix or word")
        }
        check(L.floorReason(bundleID: "com.example.unknown", appNames: ["Notes", "Visual Studio Code.app"]) != nil,
              "any of the names counts, .app ignored")
        check(L.floorReason(bundleID: "com.apple.Notes", appName: "Notes") == nil
              && L.floorReason(bundleID: "com.apple.TextEdit", appName: "TextEdit") == nil
              && L.floorReason(bundleID: "com.apple.finder", appName: "Finder") == nil, "everyday apps allowed")
        check(L.floorReason(bundleID: "com.example.codecs", appName: "Codecs") == nil, "whole names only for short words")

        // open: an app name or a bundle id, never a path, URL or document.
        check(L.openQuery("Safari") == .name("Safari") && L.openQuery(" Safari.app ") == .name("Safari"), "names, .app dropped")
        check(L.openQuery("com.apple.Safari") == .bundleID("com.apple.Safari") && L.openQuery("org.tabby") == .bundleID("org.tabby"),
              "bundle ids")
        check(L.openQuery("") == .empty && L.openQuery(".app") == .empty, "nothing named")
        for bad in ["/Applications/Safari.app", "~/Applications/Foo", "https://example.com", "file:///tmp/x",
                    "Foo/Bar", "notes.txt", "Report final.pdf", "run.command", "x:y", "a\\b", "evil.scpt"] {
            if case .refused = L.openQuery(bad) { check(true, "refused \(bad)") } else { check(false, "refused \(bad)") }
        }

        // Menus: the Apple menu and Services are refused; titles compared literally.
        check(L.menuPathRefusal(["Apple", "System Settings…"]) != nil, "Apple menu")
        check(L.menuPathRefusal(["\u{F8FF}", "About This Mac"]) != nil, "Apple logo title")
        check(L.menuPathRefusal(["Safari", "Services", "New Terminal at Folder"]) != nil, "Services anywhere")
        check(L.menuPathRefusal(["File", "Export…"]) == nil && L.menuPathRefusal(["Mail", "Quit Mail"]) == nil,
              "ordinary paths, Quit left to the backend")
        check(L.menuMatch("Exp*", in: ["Export…"]) == nil && L.menuMatch(".*", in: ["File"]) == nil, "never patterns")

        // Return, Enter and Space go only where the last snapshot said.
        check(L.isJudgedKey(L.parseCombo("return")!) && L.isJudgedKey(L.parseCombo("enter")!)
              && L.isJudgedKey(L.parseCombo("space")!) && L.isJudgedKey(L.parseCombo("cmd+return")!), "judged keys")
        check(!L.isJudgedKey(L.parseCombo("escape")!) && !L.isJudgedKey(L.parseCombo("cmd+s")!), "other keys")
        let seen = L.KeyTarget<String>(pid: 10, focus: "field", defaultButton: "send")
        check(L.judgedKeyProblem(last: nil, now: seen) != nil, "no snapshot yet is stale")
        check(L.judgedKeyProblem(last: seen, now: seen) == nil, "unchanged goes ahead")
        check(L.judgedKeyProblem(last: seen, now: L.KeyTarget<String>(pid: 11, focus: "field", defaultButton: "send")) != nil,
              "another app in front")
        check(L.judgedKeyProblem(last: seen, now: L.KeyTarget<String>(pid: 10, focus: "other", defaultButton: "send")) != nil,
              "focus moved")
        check(L.judgedKeyProblem(last: seen, now: L.KeyTarget<String>(pid: 10, focus: nil, defaultButton: "send")) != nil,
              "focus lost")
        check(L.judgedKeyProblem(last: seen, now: L.KeyTarget<String>(pid: 10, focus: "field", defaultButton: nil)) != nil,
              "default button appeared or went")
        let none = L.KeyTarget<String>(pid: 10, focus: nil, defaultButton: nil)
        check(L.judgedKeyProblem(last: none, now: none) == nil, "both none")

        // Fingerprints travel back and must match.
        check(L.fingerprintHolds(requested: "abc", shown: "abc", live: "abc"), "fp holds")
        check(!L.fingerprintHolds(requested: "", shown: "abc", live: "abc"), "missing fp is stale")
        check(!L.fingerprintHolds(requested: "abc", shown: "abc", live: "abd"), "changed element is stale")
        check(!L.fingerprintHolds(requested: "abd", shown: "abc", live: "abc"), "wrong fp is stale")
        check(L.needsManualAccessibility(bundleID: "com.google.Chrome", frameworks: []), "Chrome")
        check(L.needsManualAccessibility(bundleID: "com.tinyspeck.slackmacgap", frameworks: ["Electron Framework.framework"]),
              "Electron")
        check(!L.needsManualAccessibility(bundleID: "com.apple.Safari", frameworks: ["Sparkle.framework"]), "Safari")
        check(L.appMatches("safari", name: "Safari", bundleID: "com.apple.Safari")
              && L.appMatches("com.apple.safari", name: "Safari", bundleID: "com.apple.Safari")
              && L.appMatches("Safari.app", name: "Safari", bundleID: "") && !L.appMatches("Saf", name: "Safari", bundleID: ""),
              "app names")

        // The person takes over.
        let quiet: [L.InputKind: Double] = [.key: 50, .click: 50, .scroll: 50]
        let noAim: [L.InputKind: Bool] = [:]
        func ages(_ kind: L.InputKind, _ seconds: Double) -> [L.InputKind: Double] {
            var all = quiet
            all[kind] = seconds
            return all
        }
        // A task answered at 95; now is 100.
        check(!L.userTookOver(secondsSince: ages(.key, 0.1), aimedAtHarbor: noAim, now: 100, lastPostedAt: nil,
                              lastAnswerAt: 95, firstAction: true), "never on a task's first action")
        for kind in L.InputKind.allCases {
            check(L.userTookOver(secondsSince: ages(kind, 3), aimedAtHarbor: noAim, now: 100, lastPostedAt: nil,
                                 lastAnswerAt: 95, firstAction: false), "\(kind) after the last answer, even 3 s ago")
            check(!L.userTookOver(secondsSince: ages(kind, 3), aimedAtHarbor: [kind: true], now: 100, lastPostedAt: nil,
                                  lastAnswerAt: 95, firstAction: false), "\(kind) aimed at Harbor")
            check(!L.userTookOver(secondsSince: ages(kind, 6), aimedAtHarbor: noAim, now: 100, lastPostedAt: nil,
                                  lastAnswerAt: 95, firstAction: false), "\(kind) before the last answer")
        }
        check(!L.userTookOver(secondsSince: quiet, aimedAtHarbor: noAim, now: 100, lastPostedAt: nil,
                              lastAnswerAt: 95, firstAction: false), "nothing since")
        check(!L.userTookOver(secondsSince: ages(.key, 0.1), aimedAtHarbor: noAim, now: 100, lastPostedAt: 99.8,
                              lastAnswerAt: 95, firstAction: false), "input within the grace of Harbor's own event")
        check(L.userTookOver(secondsSince: ages(.click, 0.1), aimedAtHarbor: noAim, now: 100, lastPostedAt: 99.5,
                             lastAnswerAt: 95, firstAction: false), "input after the grace is the person's")
        check(!L.userTookOver(secondsSince: ages(.key, 2), aimedAtHarbor: noAim, now: 100, lastPostedAt: 90,
                              lastAnswerAt: 99, firstAction: false), "the later of answer and own event counts")
        check(!L.userTookOver(secondsSince: ages(.key, 0.1), aimedAtHarbor: noAim, now: 100, lastPostedAt: nil,
                              lastAnswerAt: nil, firstAction: false), "no reference yet")
        check(!L.userTookOver(secondsSince: ages(.key, .infinity), aimedAtHarbor: noAim, now: 100, lastPostedAt: nil,
                              lastAnswerAt: 95, firstAction: false), "never seen input")
        check(L.harborReceived(lastHarborEventAt: 97, inputAt: 97.02) && !L.harborReceived(lastHarborEventAt: 96, inputAt: 97)
              && !L.harborReceived(lastHarborEventAt: nil, inputAt: 97), "Harbor's own windows got it")

        // Harbor in front never gives the front away while the person types in it.
        // A task answered at 95; now is 100.
        func typing(_ ages: [L.InputKind: Double], front: Bool = true, text: Bool = true,
                    posted: Double? = nil, answered: Double? = 95) -> Bool {
            L.typingInHarbor(secondsSince: ages, now: 100, harborFrontmost: front, harborTextHasKeyboard: text,
                             lastPostedAt: posted, lastAnswerAt: answered)
        }
        check(typing(ages(.key, 0.2)), "typing in Harbor's text input after the last answer refuses")
        check(typing(ages(.key, 4)), "even a key 4 s ago, after the last answer")
        check(!typing(ages(.click, 0.5)), "a card click, no key since the answer, goes ahead")
        check(!typing([.key: 2, .click: 0.5, .scroll: 50]), "typed, then clicked a card: goes ahead")
        check(!typing([.key: 1, .click: 1, .scroll: 50]), "a click at the moment of the key counts as the click")
        check(typing([.key: 0.5, .click: 2, .scroll: 50]), "clicked a card, then typed again: refuses")
        check(typing([.key: 0.5, .click: 50, .scroll: 0.1]), "a scroll after the key doesn't make it a card click")
        check(!typing(quiet), "no recent input goes ahead")
        check(!typing(ages(.key, 6)), "a key before the last answer goes ahead")
        check(!typing(ages(.key, 0.2), front: false), "Harbor not frontmost: unchanged, never refuses")
        check(!typing(ages(.key, 0.2), text: false), "a key on a focused card button, not in a text input, goes ahead")
        check(!typing(ages(.key, 0.2), answered: nil), "the task's first event: the Return that sent the request")
        check(!typing(ages(.key, 0.2), posted: 60, answered: nil),
              "a new task's first event goes ahead whatever an earlier task posted")
        check(!typing(ages(.key, 0.2), posted: 99.9, answered: nil), "even when the earlier post was recent")
        check(typing(ages(.key, 0.2), posted: 60, answered: 95), "an older post doesn't move a later answer back")
        check(!typing(ages(.key, 3), posted: 98, answered: 95), "a later post moves the answer time later")
        check(!typing(ages(.key, 0.1), posted: 99.8, answered: 95), "a key within the grace of Harbor's own event")
        check(typing(ages(.key, 0.1), posted: 99.5, answered: 95), "a key after that grace is the person's")
        check(!typing(ages(.key, .infinity)) && !typing(ages(.key, -1)), "never seen or unreadable key time")
        check(L.typingInHarborDetail == "You're typing in Harbor", "the sentence the person reads")

        // Every action is bound to the app the last snapshot was read from.
        check(L.frontBindingProblem(snapshotPID: nil, frontPID: 10, keyboardPID: nil) != nil, "no snapshot is stale")
        check(L.frontBindingProblem(snapshotPID: 10, frontPID: 10, keyboardPID: nil) == nil
              && L.frontBindingProblem(snapshotPID: 10, frontPID: 10, keyboardPID: 10) == nil, "same app goes ahead")
        check(L.frontBindingProblem(snapshotPID: 10, frontPID: 11, keyboardPID: 11) != nil, "another app in front")
        check(L.frontBindingProblem(snapshotPID: 10, frontPID: 10, keyboardPID: 12) != nil, "another app has the keyboard")
        check(L.elementBindingProblem(ownerPID: 10, snapshotPID: 10, accepted: []) == nil, "the snapshot's app")
        check(L.elementBindingProblem(ownerPID: 20, snapshotPID: 10, accepted: [20]) == nil, "a process the walk accepted")
        check(L.elementBindingProblem(ownerPID: 21, snapshotPID: 10, accepted: [20]) != nil, "another process")
        check(L.elementBindingProblem(ownerPID: nil, snapshotPID: 10, accepted: []) != nil, "unknown owner")
        check(L.elementBindingProblem(ownerPID: 10, snapshotPID: nil, accepted: []) != nil, "no snapshot")

        // Walk limits.
        check(L.maxWalkDepth == 40 && L.walkEnters(level: 40, alreadyVisited: false)
              && !L.walkEnters(level: 41, alreadyVisited: false) && !L.walkEnters(level: 3, alreadyVisited: true),
              "depth cap and cycle guard")

        // Settling.
        check(!L.settled(elapsed: 0.05, sinceChange: 0.05), "floor of 80 ms")
        check(L.settled(elapsed: 0.2, sinceChange: 0.19), "quiet for 180 ms")
        check(!L.settled(elapsed: 1.0, sinceChange: 0.1), "still changing")
        check(L.settled(elapsed: 2.0, sinceChange: 0.0), "2 s at most")

        // Frames: AX (top-left, y down) to AppKit (bottom-left, y up), every display.
        check(L.appKitRect(fromAX: CGRect(x: 100, y: 50, width: 200, height: 30), primaryHeight: 1000)
              == CGRect(x: 100, y: 920, width: 200, height: 30), "primary display")
        check(L.appKitRect(fromAX: CGRect(x: -1500, y: -400, width: 100, height: 100), primaryHeight: 1000)
              == CGRect(x: -1500, y: 1300, width: 100, height: 100), "a display above and left of the primary")
        check(L.appKitRect(fromAX: CGRect(x: 1800, y: 1100, width: 50, height: 20), primaryHeight: 1117)
              == CGRect(x: 1800, y: -3, width: 50, height: 20), "a display below the primary")
        let round = L.axRect(fromAppKit: L.appKitRect(fromAX: CGRect(x: 3, y: 4, width: 5, height: 6), primaryHeight: 900),
                             primaryHeight: 900)
        check(round == CGRect(x: 3, y: 4, width: 5, height: 6), "round trip")
        let clip = CGRect(x: 0, y: 0, width: 800, height: 600)
        check(L.visibility(of: CGRect(x: 10, y: 10, width: 20, height: 20), in: clip) == .on, "on screen")
        check(L.visibility(of: CGRect(x: 10, y: 900, width: 20, height: 20), in: clip) == .off, "scrolled away")
        check(L.visibility(of: nil, in: clip) == .unknown && L.visibility(of: .zero, in: clip) == .unknown, "unknown")
        check(L.wheelDeltas(direction: "down", amount: 1, size: CGSize(width: 400, height: 500))?.dy == -425, "wheel down")
        check(L.wheelDeltas(direction: "left", amount: 2, size: CGSize(width: 400, height: 500))?.dx == 680, "wheel left")
        check(L.wheelDeltas(direction: "sideways", amount: 1, size: .zero) == nil, "bad direction")
        check(L.pageAction("up") == "AXScrollUpByPage", "page actions")

        // Wire numbers go through JSONSerialization, as the real payload does: a
        // JSON 0 or 1 must stay a number, a JSON true or false must not become one.
        func json(_ text: String) -> [String: Any] {
            let data = Data(text.utf8)
            return (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] ?? [:]
        }
        for (text, want) in [("0", 0), ("1", 1), ("2", 2), ("21", 21)] {
            check(ScreenActRequest.int(json("{\"v\": \(text)}")["v"]) == want, "JSON \(text) is an element number")
        }
        check(ScreenActRequest.int(json("{\"v\": true}")["v"]) == nil, "JSON true is not a number")
        check(ScreenActRequest.int(json("{\"v\": false}")["v"]) == nil, "JSON false is not a number")
        check(ScreenActRequest.int(json("{\"v\": 2.0}")["v"]) == 2, "an integral double is a number")
        check(ScreenActRequest.int(json("{\"v\": 2.5}")["v"]) == nil, "a fractional number is not a whole number")
        check(ScreenActRequest.int(json("{\"v\": \"3\"}")["v"]) == nil, "a string is not a number")
        check(ScreenActRequest.int(json("{\"v\": null}")["v"]) == nil, "null is not a number")
        check(ScreenActRequest.int(json("{\"v\": [1]}")["v"]) == nil, "an array is not a number")
        check(ScreenActRequest.int(nil) == nil, "missing is not a number")
        // Ids and counts are never negative or huge, whichever way the number came.
        for text in ["-1", "9223372036854775807", "1e16", "1.0e16", "-3.0", "18446744073709551615", "9000000000000000"] {
            check(ScreenActRequest.int(json("{\"v\": \(text)}")["v"]) == nil, "JSON \(text) is out of range")
        }
        check(ScreenActRequest.int(NSNumber(value: Int64.max)) == nil, "Int64.max is out of range")
        check(ScreenActRequest.int(NSNumber(value: -1)) == nil, "-1 is out of range")
        check(ScreenActRequest.int(NSNumber(value: 1e16)) == nil, "1e16 is out of range")
        for (text, want) in [("0", 0), ("1", 1), ("3", 3), ("3.0", 3), ("8999999999999999", 8_999_999_999_999_999)] {
            check(ScreenActRequest.int(json("{\"v\": \(text)}")["v"]) == want, "JSON \(text) parses")
        }
        check(ScreenActRequest.int(NSNumber(value: 3.0)) == 3, "the double 3.0 parses")
        check(ScreenActRequest.int(json("{\"v\": 1.5}")["v"]) == nil && ScreenActRequest.int(json("{\"v\": \"1\"}")["v"]) == nil,
              "1.5 and \"1\" are no numbers")
        check(ScreenActRequest(json("{\"kind\": \"press\", \"id\": -1}")).id == nil, "id -1 is no element")
        check(ScreenActRequest(json("{\"kind\": \"scroll\", \"amount\": -4}")).amount == 1, "amount -4 falls back to 1, as it was clamped before")
        check(ScreenActRequest(json("{\"kind\": \"press\", \"max_nodes\": -5}")).maxNodes == nil
              && L.clampNodes(nil) == L.clampNodes(-5), "max_nodes -5 gets the default, as before")
        let act = ScreenActRequest(json("{\"kind\": \"set\", \"id\": 1, \"fp\": \"ab\", \"text\": \"hi\", \"amount\": 1, \"max_nodes\": 1, \"observe\": true}"))
        check(act.id == 1, "a screen_act payload with id 1 keeps id 1")
        check(act.amount == 1 && act.maxNodes == 1, "amount 1 and max_nodes 1 parse")
        check(act.observe && act.kind == "set" && act.text == "hi", "the rest of the payload parses")
        check(ScreenActRequest(json("{\"kind\": \"press\", \"id\": 0}")).id == 0, "id 0 parses")
        check(ScreenActRequest(json("{\"kind\": \"press\", \"id\": true}")).id == nil, "id true is no element")
        check(ScreenActRequest(json("{\"kind\": \"scroll\", \"amount\": false}")).amount == 1, "amount false falls back to 1")

        // The app a request made in Harbor's own panel or window acts on.
        let harbor: Int32 = 500
        func app(_ pid: Int32, _ name: String = "TextEdit", running: Bool = true, hidden: Bool = false) -> L.RememberedApp {
            L.RememberedApp(pid: pid, name: name, running: running, hidden: hidden)
        }
        check(L.targetChoice(frontPID: 42, harborPID: harbor, remembered: app(42), snapshotPID: nil) == .front,
              "another app in front is used as before")
        check(L.targetChoice(frontPID: 77, harborPID: harbor, remembered: app(42), snapshotPID: 42) == .front,
              "another app in front mid-task is left to the usual binding checks")
        check(L.targetChoice(frontPID: harbor, harborPID: harbor, remembered: app(42), snapshotPID: nil) == .bringBack(42),
              "asked from Harbor: the app used just before is brought back")
        check(L.targetChoice(frontPID: harbor, harborPID: harbor, remembered: app(42), snapshotPID: 42) == .bringBack(42),
              "a card clicked mid-task: the app read is brought back for the next step")
        check(L.targetChoice(frontPID: harbor, harborPID: harbor, remembered: app(77, "Notes"), snapshotPID: 42) == .moved(77),
              "the person went to a third app, then Harbor: never brought forward")
        check(L.targetChoice(frontPID: harbor, harborPID: harbor, remembered: app(77, "Notes", hidden: true), snapshotPID: 42)
              == .moved(77), "a third app is reported as moved even when hidden")
        check(L.targetChoice(frontPID: harbor, harborPID: harbor, remembered: nil, snapshotPID: nil) == .refuse(L.noEarlierApp),
              "no earlier app: a plain failure")
        check(L.targetChoice(frontPID: harbor, harborPID: harbor, remembered: app(harbor, "Harbor"), snapshotPID: nil)
              == .refuse(L.noEarlierApp), "Harbor is never its own target")
        check(L.targetChoice(frontPID: harbor, harborPID: harbor, remembered: app(42, running: false), snapshotPID: nil)
              == .refuse("TextEdit has quit."), "an earlier app that quit: a plain failure")
        check(L.targetChoice(frontPID: harbor, harborPID: harbor, remembered: app(42, running: false), snapshotPID: 42)
              == .refuse("TextEdit has quit."), "the app read quit mid-task: a plain failure")
        check(L.targetChoice(frontPID: harbor, harborPID: harbor, remembered: app(42, hidden: true), snapshotPID: nil)
              == .refuse("TextEdit is hidden. Show it, then ask again."), "a hidden earlier app is not brought back")
        check(L.targetChoice(frontPID: harbor, harborPID: harbor, remembered: app(42, "", running: false), snapshotPID: nil)
              == .refuse("The app you were using has quit."), "an app with no name")
        check(L.targetChoice(frontPID: nil, harborPID: harbor, remembered: app(42), snapshotPID: nil)
              == .refuse("No app is in front."), "nothing in front, as before")
        check(L.remembersAsTarget(isHarbor: false, isRegular: true), "an ordinary app is remembered")
        check(!L.remembersAsTarget(isHarbor: true, isRegular: true), "Harbor is never remembered")
        check(!L.remembersAsTarget(isHarbor: false, isRegular: false), "a menu-bar helper or system prompt is not remembered")
        check(!L.frontChangeMatters(nowPID: harbor, readPID: 42, harborPID: harbor), "Harbor coming forward for a card")
        check(L.frontChangeMatters(nowPID: 77, readPID: 42, harborPID: harbor), "another app coming forward")
        check(!L.frontChangeMatters(nowPID: 42, readPID: 42, harborPID: harbor), "the same app")
        check(!L.frontChangeMatters(nowPID: nil, readPID: 42, harborPID: harbor), "nothing in front")
        check(L.bringBackWait > 0 && L.bringBackWait + L.bringBackSettle < L.eventCeiling, "bringing back fits in one event")

        print("ScreenControlChecks:\(count) checks passed")
    }
}
