import AppKit
import SwiftUI

private final class AmbientPreviewPanel: NSPanel {
    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { false }
}

/// Client + floating preview controller for Harbor's local ambient shortcuts.
@MainActor
final class AmbientOverlayController: ObservableObject {
    enum Mode {
        case reply
        case summarize
        case proofread
    }

    @Published var visible = false
    @Published var loading = false
    @Published var mode: Mode = .reply
    @Published var header = ""
    @Published var bodyText = ""
    @Published var bullets: [String] = []
    @Published var takeaway = ""
    @Published var errorMessage = ""
    @Published var elapsedMs: Int? = nil

    private var lastFocus: AmbientSelectionBridge.FocusSnapshot?
    private var lastInputText = ""
    private var panel: NSPanel?
    private var activeTask: Task<Void, Never>?
    private var localKeyMonitor: Any?
    private var globalKeyMonitor: Any?

    deinit {
        if let localKeyMonitor {
            NSEvent.removeMonitor(localKeyMonitor)
        }
        if let globalKeyMonitor {
            NSEvent.removeMonitor(globalKeyMonitor)
        }
    }

    func triggerReply() {
        activeTask?.cancel()
        activeTask = Task {
            let (text, focus) = await AmbientSelectionBridge.readFocusedText()
            guard !Task.isCancelled else { return }
            guard !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
                lastFocus = focus
                lastInputText = ""
                presentError(mode: .reply, header: "Instant Reply", message: "Select a message or focus a chat box first.")
                return
            }
            await runReply(text: text, focus: focus)
        }
    }

    private func runReply(text: String, focus: AmbientSelectionBridge.FocusSnapshot?) async {
        lastFocus = focus
        lastInputText = text
        presentLoading(mode: .reply, header: "Drafting local reply…")
        let channel = Self.channelFor(bundleId: focus?.bundleId ?? "")
        let payload: [String: Any] = [
            "visible_text": String(text.prefix(16_000)),
            "app_bundle_id": focus?.bundleId ?? "",
            "contact_hint": focus?.windowTitle ?? "",
            "channel": channel,
            "stream": false,
        ]
        guard let json = await Self.postJSON("/ambient/reply", body: payload) else {
            guard !Task.isCancelled, visible else { return }
            presentError(mode: .reply, header: "Instant Reply", message: "Harbor's local model is unavailable right now.")
            return
        }
        guard !Task.isCancelled, visible else { return }
        if (json["not_a_message"] as? Bool) == true {
            presentError(mode: .reply, header: "Instant Reply", message: "That selection didn't look like a message to reply to.")
            return
        }
        let reply = (json["reply"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        guard !reply.isEmpty else {
            presentError(mode: .reply, header: "Instant Reply", message: "No reply generated.")
            return
        }
        loading = false
        errorMessage = ""
        elapsedMs = json["elapsed_ms"] as? Int
        header = (json["used_personal_style"] as? Bool) == true ? "Instant Reply · Your Style" : "Instant Reply · Local"
        bodyText = reply
    }

    func triggerSummarize() {
        activeTask?.cancel()
        activeTask = Task {
            let (text, focus) = await AmbientSelectionBridge.readFocusedText()
            guard !Task.isCancelled else { return }
            guard !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
                lastFocus = focus
                lastInputText = ""
                presentError(mode: .summarize, header: "Local Summary", message: "Select text to summarize first.")
                return
            }
            await runSummarize(text: text, focus: focus)
        }
    }

    private func runSummarize(text: String, focus: AmbientSelectionBridge.FocusSnapshot?) async {
        lastFocus = focus
        lastInputText = text
        presentLoading(mode: .summarize, header: "Summarizing locally…")
        let payload: [String: Any] = [
            "text": String(text.prefix(28_000)),
            "title": focus?.windowTitle ?? "",
        ]
        guard let json = await Self.postJSON("/ambient/summarize", body: payload) else {
            guard !Task.isCancelled, visible else { return }
            presentError(mode: .summarize, header: "Local Summary", message: "Harbor's local model is unavailable right now.")
            return
        }
        guard !Task.isCancelled, visible else { return }
        loading = false
        errorMessage = ""
        elapsedMs = json["elapsed_ms"] as? Int
        header = "Local Summary"
        bullets = json["bullets"] as? [String] ?? []
        takeaway = json["takeaway"] as? String ?? ""
        bodyText = json["summary"] as? String ?? ""
    }

    func triggerProofread() {
        activeTask?.cancel()
        activeTask = Task {
            let (text, focus) = await AmbientSelectionBridge.readFocusedText()
            guard !Task.isCancelled else { return }
            guard !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
                lastFocus = focus
                lastInputText = ""
                presentError(mode: .proofread, header: "Local Proofread", message: "Select text to proofread first.")
                return
            }
            await runProofread(text: text, focus: focus)
        }
    }

    private func runProofread(text: String, focus: AmbientSelectionBridge.FocusSnapshot?) async {
        lastFocus = focus
        lastInputText = text
        presentLoading(mode: .proofread, header: "Proofreading locally…")
        let payload: [String: Any] = ["text": String(text.prefix(12_000))]
        guard let json = await Self.postJSON("/ambient/proofread", body: payload),
              let corrected = json["corrected_text"] as? String else {
            guard !Task.isCancelled, visible else { return }
            presentError(mode: .proofread, header: "Local Proofread", message: "Could not safely proofread that selection.")
            return
        }
        guard !Task.isCancelled, visible else { return }
        loading = false
        errorMessage = ""
        elapsedMs = json["elapsed_ms"] as? Int
        header = (json["changed"] as? Bool) == true ? "Proofread · Ready to Paste" : "Proofread · Looks Good"
        bodyText = corrected
    }

    func regenerate() {
        let text = lastInputText
        let focus = lastFocus
        guard !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            switch mode {
            case .reply: triggerReply()
            case .summarize: triggerSummarize()
            case .proofread: triggerProofread()
            }
            return
        }
        let currentMode = mode
        activeTask?.cancel()
        activeTask = Task {
            switch currentMode {
            case .reply: await runReply(text: text, focus: focus)
            case .summarize: await runSummarize(text: text, focus: focus)
            case .proofread: await runProofread(text: text, focus: focus)
            }
        }
    }

    func confirmPaste() {
        let textToPaste = bodyText
        let focus = lastFocus
        dismiss()
        guard !textToPaste.isEmpty else { return }
        Task {
            // Brief settle after ordering out the non-activating preview panel so
            // key focus returns to the target app before posting ⌘V.
            try? await Task.sleep(nanoseconds: 40_000_000)
            _ = await AmbientSelectionBridge.pasteVerified(textToPaste, expectedFocus: focus)
        }
    }

    func copyResult() {
        let text = !bodyText.isEmpty ? bodyText : bullets.joined(separator: "\n")
        guard !text.isEmpty else { dismiss(); return }
        let pb = NSPasteboard.general
        pb.clearContents()
        pb.setString(text, forType: .string)
        dismiss()
    }

    func dismiss() {
        activeTask?.cancel()
        activeTask = nil
        tearDownKeyMonitors()
        visible = false
        panel?.orderOut(nil)
    }

    private func installKeyMonitors() {
        if localKeyMonitor == nil {
            localKeyMonitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { [weak self] event in
                guard let self else { return event }
                return MainActor.assumeIsolated {
                    self.handleKeyEvent(event) ? nil : event
                }
            }
        }
        if globalKeyMonitor == nil {
            globalKeyMonitor = NSEvent.addGlobalMonitorForEvents(matching: .keyDown) { [weak self] event in
                Task { @MainActor [weak self] in
                    _ = self?.handleKeyEvent(event)
                }
            }
        }
    }

    private func tearDownKeyMonitors() {
        if let localKeyMonitor {
            NSEvent.removeMonitor(localKeyMonitor)
            self.localKeyMonitor = nil
        }
        if let globalKeyMonitor {
            NSEvent.removeMonitor(globalKeyMonitor)
            self.globalKeyMonitor = nil
        }
    }

    private func handleKeyEvent(_ event: NSEvent) -> Bool {
        guard visible else { return false }
        let mods = event.modifierFlags.intersection(.deviceIndependentFlagsMask)
        // Esc (keyCode 53): dismisses from any state (loading, error, or result).
        if event.keyCode == 53 && mods.isEmpty {
            dismiss()
            return true
        }
        // Return / Numpad Enter (keyCodes 36, 76): confirm paste for reply/proofread.
        if (event.keyCode == 36 || event.keyCode == 76) && mods.isEmpty {
            if !loading && errorMessage.isEmpty && !bodyText.isEmpty && (mode == .reply || mode == .proofread) {
                confirmPaste()
                return true
            }
            return false
        }
        // ⌘R (keyCode 15): regenerate/retry reusing lastInputText.
        if mods == .command,
           event.keyCode == 15 || event.charactersIgnoringModifiers?.lowercased() == "r" {
            if !loading {
                regenerate()
                return true
            }
            return false
        }
        return false
    }

    private func presentLoading(mode: Mode, header: String) {
        self.mode = mode
        self.header = header
        self.bodyText = ""
        self.bullets = []
        self.takeaway = ""
        self.errorMessage = ""
        self.elapsedMs = nil
        self.loading = true
        self.visible = true
        showPanel()
    }

    private func presentError(mode: Mode, header: String, message: String) {
        self.mode = mode
        self.header = header
        self.bodyText = ""
        self.bullets = []
        self.takeaway = ""
        self.errorMessage = message
        self.loading = false
        self.visible = true
        showPanel()
    }

    private func showPanel() {
        if panel == nil {
            let p = AmbientPreviewPanel(
                contentRect: NSRect(x: 0, y: 0, width: 420, height: 210),
                styleMask: [.nonactivatingPanel, .borderless],
                backing: .buffered,
                defer: false
            )
            p.level = .floating
            p.isOpaque = false
            p.backgroundColor = .clear
            p.hasShadow = true
            p.becomesKeyOnlyIfNeeded = false
            p.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
            p.contentView = NSHostingView(rootView: AmbientPreviewCard(controller: self))
            panel = p
        }
        guard let panel else { return }
        if let screen = NSScreen.main {
            let f = screen.visibleFrame
            let x = f.midX - panel.frame.width / 2
            let y = f.maxY - panel.frame.height - 48
            panel.setFrameOrigin(NSPoint(x: x, y: y))
        }
        installKeyMonitors()
        panel.makeKeyAndOrderFront(nil)
    }

    private static func channelFor(bundleId: String) -> String {
        let low = bundleId.lowercased()
        if low.contains("mobilesms") || low.contains("messages") { return "messages" }
        if low.contains("mail") { return "mail" }
        if low.contains("slack") { return "slack" }
        if low.contains("whatsapp") { return "whatsapp" }
        return "generic"
    }

    private static func postJSON(_ path: String, body: [String: Any]) async -> [String: Any]? {
        var req = URLRequest(url: HarborClient.baseURL.appendingPathComponent(path))
        req.httpMethod = "POST"
        req.timeoutInterval = 30
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try? JSONSerialization.data(withJSONObject: body)
        guard let (data, resp) = try? await URLSession.shared.data(for: req),
              let http = resp as? HTTPURLResponse,
              (200..<300).contains(http.statusCode),
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
        else { return nil }
        return obj
    }
}

private struct AmbientPreviewCard: View {
    @ObservedObject var controller: AmbientOverlayController

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Text(controller.header)
                    .font(.harbor(size: 12, weight: .semibold))
                    .foregroundStyle(Theme.textSecondary)
                if let ms = controller.elapsedMs {
                    Text("\(ms) ms")
                        .font(.harbor(size: 10, weight: .medium))
                        .foregroundStyle(Theme.textMuted)
                        .padding(.horizontal, 6)
                        .padding(.vertical, 2)
                        .background(Color.white.opacity(0.08), in: Capsule())
                }
                Spacer()
                Button("Esc") { controller.dismiss() }
                    .buttonStyle(.plain)
                    .font(.harbor(size: 11))
                    .foregroundStyle(Theme.textMuted)
            }
            if controller.loading {
                HStack(spacing: 8) {
                    ProgressView().controlSize(.small)
                    Text("Running 100% locally on this Mac…")
                        .font(.system(size: 13))
                        .foregroundStyle(.secondary)
                }
                .padding(.vertical, 12)
            } else if !controller.errorMessage.isEmpty {
                Text(controller.errorMessage)
                    .font(.system(size: 13))
                    .foregroundStyle(.secondary)
            } else if controller.mode == .summarize && !controller.bullets.isEmpty {
                VStack(alignment: .leading, spacing: 4) {
                    ForEach(controller.bullets, id: \.self) { bullet in
                        Text("• \(bullet)").font(.system(size: 13))
                    }
                    if !controller.takeaway.isEmpty {
                        Text(controller.takeaway)
                            .font(.system(size: 12, weight: .medium))
                            .foregroundStyle(.secondary)
                            .padding(.top, 4)
                    }
                }
            } else {
                ScrollView {
                    Text(controller.bodyText)
                        .font(.system(size: 13))
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
                .frame(maxHeight: 110)
            }

            if !controller.loading && controller.errorMessage.isEmpty && (!controller.bodyText.isEmpty || !controller.bullets.isEmpty) {
                HStack(spacing: 8) {
                    if controller.mode == .reply || controller.mode == .proofread {
                        Button("Paste") { controller.confirmPaste() }
                            .keyboardShortcut(.return, modifiers: [])
                    }
                    Button("Copy") { controller.copyResult() }
                    Button("Retry") { controller.regenerate() }
                        .keyboardShortcut("r", modifiers: .command)
                    Spacer()
                    Button("Dismiss") { controller.dismiss() }
                        .keyboardShortcut(.escape, modifiers: [])
                }
            }
        }
        .padding(14)
        .background(.ultraThinMaterial, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: 14, style: .continuous).stroke(.white.opacity(0.12), lineWidth: 1))
        .frame(width: 420)
    }
}
