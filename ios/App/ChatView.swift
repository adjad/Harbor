import SwiftUI
import UIKit

struct ChatView: View {
    @Environment(AppModel.self) private var model
    @State private var draft = ""
    @State private var showConversations = false
    @State private var showSettings = false
    @FocusState private var composerFocused: Bool

    var body: some View {
        NavigationStack {
            ZStack {
                AuroraBackground()
                VStack(spacing: 0) {
                    if let messages = model.current?.messages, !messages.isEmpty {
                        transcript(messages)
                    } else {
                        EmptyChat { suggestion in model.send(suggestion) }
                    }
                    if let request = model.pendingApproval {
                        ApprovalCard(request: request)
                            .padding(.horizontal, 16)
                            .padding(.bottom, 8)
                            .transition(.move(edge: .bottom).combined(with: .opacity))
                    }
                    composer
                }
                .animation(.spring(duration: 0.35), value: model.pendingApproval)
            }
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    Button { showConversations = true } label: { Image(systemName: "text.bubble") }
                        .accessibilityLabel("Conversations")
                }
                ToolbarItem(placement: .principal) { EngineSwitcher() }
                ToolbarItemGroup(placement: .topBarTrailing) {
                    Button { model.newChat() } label: { Image(systemName: "square.and.pencil") }
                        .accessibilityLabel("New chat")
                    Button { showSettings = true } label: { Image(systemName: "gearshape") }
                        .accessibilityLabel("Settings")
                }
            }
            .toolbarBackground(.hidden, for: .navigationBar)
            .sheet(isPresented: $showConversations) { ConversationsView() }
            .sheet(isPresented: $showSettings) { SettingsView() }
            .cloudConsentDialog()
            // A fresh install picks where Harbor runs first, then sets that up in Settings. A pairing
            // link opened meanwhile ends first run; its question appears once the cover has gone.
            .fullScreenCover(isPresented: Binding(get: { model.showFirstRun }, set: { _ in }),
                             onDismiss: {
                                 if model.showHeldPairingOffer() || model.pairingOffer != nil { return }
                                 if model.readiness != nil { showSettings = true }
                             }) {
                FirstRunView { kind in model.finishFirstRun(choosing: kind) }
            }
            // A link opened as the app launches can end first run before its screen is ever on
            // screen, and then nothing is dismissed: show the held question a moment later.
            .onChange(of: model.showFirstRun) { _, showing in
                guard !showing else { return }
                Task {
                    try? await Task.sleep(for: .seconds(1))
                    _ = model.showHeldPairingOffer()
                }
            }
        }
    }

    private func transcript(_ messages: [ChatMessage]) -> some View {
        ScrollViewReader { proxy in
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 14) {
                    ForEach(messages) { message in
                        MessageRow(message: message,
                                   isStreaming: model.isSending && message.id == messages.last?.id,
                                   status: model.statusText)
                            .id(message.id)
                    }
                    Color.clear.frame(height: 4).id("bottom")
                }
                .padding(.horizontal, 16)
                .padding(.top, 8)
            }
            .scrollDismissesKeyboard(.interactively)
            .onChange(of: messages.last?.text) { proxy.scrollTo("bottom", anchor: .bottom) }
            .onChange(of: messages.count) { withAnimation { proxy.scrollTo("bottom", anchor: .bottom) } }
            .onAppear { proxy.scrollTo("bottom", anchor: .bottom) }
        }
    }

    private var composer: some View {
        VStack(spacing: 6) {
            if let readiness = model.readiness {
                // Tapping it opens Settings, where every engine can be set up.
                Button { showSettings = true } label: {
                    Text(readiness)
                        .font(.footnote)
                        .foregroundStyle(.white.opacity(0.75))
                        .multilineTextAlignment(.center)
                        .padding(.horizontal, 24)
                }
                .buttonStyle(.plain)
                .accessibilityHint("Opens Settings")
            }
            HStack(alignment: .bottom, spacing: 10) {
                TextField("Ask Harbor", text: $draft, axis: .vertical)
                    .lineLimit(1...6)
                    .focused($composerFocused)
                    .submitLabel(.send)
                    // A vertical-axis field inserts Return as a newline instead of submitting.
                    // One new character that is a newline is Return, wherever the cursor was; a paste is left alone.
                    .onChange(of: draft) { old, text in
                        guard text.count == old.count + 1,
                              text.filter(\.isNewline).count == old.filter(\.isNewline).count + 1 else { return }
                        draft = old
                        submit()
                    }
                    .padding(.horizontal, 16)
                    .padding(.vertical, 11)
                    .glassCard(cornerRadius: 22)
                Button {
                    if model.isSending { model.stop() } else { submit() }
                } label: {
                    Image(systemName: model.isSending ? "stop.fill" : "arrow.up")
                        .font(.system(size: 17, weight: .bold))
                        .foregroundStyle(Theme.night)
                        .frame(width: 42, height: 42)
                        .background(Circle().fill(sendEnabled || model.isSending ? Theme.teal : .white.opacity(0.25)))
                }
                .disabled(!sendEnabled && !model.isSending)
                .accessibilityLabel(model.isSending ? "Stop" : "Send")
            }
            .padding(.horizontal, 12)
            .padding(.bottom, 8)
        }
        .padding(.top, 6)
    }

    private var sendEnabled: Bool {
        !draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }

    private func submit() {
        guard sendEnabled, !model.isSending else { return }
        // Kept when nothing was sent (Harbor is asking before a first Cloud chat).
        if model.send(draft) { draft = "" }
    }
}

private struct EmptyChat: View {
    @Environment(AppModel.self) private var model
    var onSuggestion: (String) -> Void

    private var suggestions: [String] {
        switch model.engine {
        case .mac: ["What's on my calendar today?", "Catch me up on unread email", "Remind me to call Mom at 6"]
        case .cloud, .onDevice: ["Help me plan a focused afternoon", "Explain this simply: compound interest", "Draft a polite reschedule note"]
        }
    }

    /// Scrolls instead of overflowing, so the keyboard can't push the composer off screen.
    var body: some View {
        GeometryReader { proxy in
            ScrollView {
                content.frame(maxWidth: .infinity, minHeight: proxy.size.height)
            }
            .scrollBounceBehavior(.basedOnSize)
            .scrollDismissesKeyboard(.interactively)
        }
    }

    private var content: some View {
        VStack(spacing: 18) {
            BreathingOrb(active: model.isSending, diameter: 120)
            Text("Hi, I'm Harbor")
                .font(.title2.weight(.semibold))
            Label(model.engine.privacyLine(cloud: model.cloudSettings), systemImage: model.engine.symbol)
                .font(.footnote)
                .foregroundStyle(.white.opacity(0.7))
                .multilineTextAlignment(.center)
                .padding(.horizontal, 32)
            Text("Harbor can be wrong. Check anything important.")
                .font(.caption)
                .foregroundStyle(.white.opacity(0.55))
                .multilineTextAlignment(.center)
                .padding(.horizontal, 32)
            VStack(spacing: 10) {
                ForEach(suggestions, id: \.self) { suggestion in
                    Button { onSuggestion(suggestion) } label: {
                        Text(suggestion)
                            .font(.callout)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .padding(.horizontal, 16)
                            .padding(.vertical, 12)
                            .glassCard(cornerRadius: 16)
                    }
                    .buttonStyle(.plain)
                    .disabled(model.readiness != nil)
                }
            }
            .padding(.horizontal, 24)
            .padding(.top, 8)
        }
        .padding(.vertical, 16)
    }
}

private struct MessageRow: View {
    let message: ChatMessage
    let isStreaming: Bool
    let status: String
    @Environment(\.openURL) private var openURL

    var body: some View {
        if message.role == .user {
            HStack {
                Spacer(minLength: 48)
                Text(message.text)
                    .textSelection(.enabled)
                    .padding(.horizontal, 14)
                    .padding(.vertical, 10)
                    .background(RoundedRectangle(cornerRadius: 18, style: .continuous)
                        .fill(LinearGradient(colors: [Theme.indigo.opacity(0.85), Theme.violet.opacity(0.75)],
                                             startPoint: .topLeading, endPoint: .bottomTrailing)))
            }
        } else {
            VStack(alignment: .leading, spacing: 8) {
                ForEach(message.activity, id: \.self) { line in
                    Label(line, systemImage: "sparkle")
                        .font(.caption)
                        .foregroundStyle(Theme.teal.opacity(0.9))
                }
                if message.text.isEmpty && isStreaming {
                    HStack(spacing: 10) {
                        BreathingOrb(active: true, diameter: 26)
                        Text(status.isEmpty ? "Thinking…" : status)
                            .font(.callout)
                            .foregroundStyle(.white.opacity(0.7))
                    }
                } else if !message.text.isEmpty {
                    Text(Self.markdown(message.text))
                        .textSelection(.enabled)
                        // Behind the link rule in `markdown`: nothing but a web page opens from an answer.
                        .environment(\.openURL, OpenURLAction { url in
                            MarkdownLinks.mayOpen(url) ? .systemAction : .discarded
                        })
                }
                if let failure = message.failure {
                    Label(failure, systemImage: "exclamationmark.triangle")
                        .font(.footnote)
                        .foregroundStyle(Theme.danger)
                }
                if !isStreaming && !message.text.isEmpty { replyMenu }
            }
            .padding(14)
            .frame(maxWidth: .infinity, alignment: .leading)
            .glassCard(cornerRadius: 18)
        }
    }

    /// Copy, and a way to report a bad answer. Reporting opens GitHub's issue form in the
    /// browser; nothing from the chat goes with it unless the person pastes it in.
    private var replyMenu: some View {
        HStack {
            Spacer()
            Menu {
                Button { UIPasteboard.general.string = message.text } label: {
                    Label("Copy reply", systemImage: "doc.on.doc")
                }
                Section("Opens GitHub. Nothing is sent unless you paste it.") {
                    Button { openURL(HarborLinks.reportProblem) } label: {
                        Label("Report this reply", systemImage: "flag")
                    }
                }
            } label: {
                Image(systemName: "ellipsis")
                    .font(.footnote.weight(.semibold))
                    .foregroundStyle(.white.opacity(0.5))
                    .frame(width: 32, height: 20)
                    .contentShape(Rectangle())
            }
            .accessibilityLabel("More for this reply")
        }
    }

    /// An answer can repeat mail or a web page Harbor read: a link that opens anything
    /// but a web page, or whose label names another site, is shown as plain text.
    private static func markdown(_ text: String) -> AttributedString {
        guard let parsed = try? AttributedString(markdown: text, options: .init(interpretedSyntax: .inlineOnlyPreservingWhitespace))
        else { return AttributedString(text) }
        return MarkdownLinks.safe(parsed)
    }
}

private struct ApprovalCard: View {
    @Environment(AppModel.self) private var model
    let request: ApprovalRequest
    @State private var previewHeight: CGFloat = 0

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Label("Harbor wants to \(ToolNames.friendly(request.tool))", systemImage: "hand.raised")
                .font(.headline)
            if !request.reason.isEmpty {
                Text(request.reason).font(.callout)
            }
            if !request.preview.isEmpty {
                // A short preview takes its own height; only a long one scrolls inside the cap.
                ScrollView {
                    preview.onGeometryChange(for: CGFloat.self) { $0.size.height } action: { previewHeight = $0 }
                }
                .frame(height: min(max(previewHeight, 20), 140))
                .padding(10)
                .background(.black.opacity(0.25), in: RoundedRectangle(cornerRadius: 10))
            }
            if request.grantable {
                // The gateway answers only this card (service/gateway_link.py), so the
                // phone offers no Always allow of its own.
                Text("This answer applies once. Always allow is set on your Mac.")
                    .font(.footnote)
                    .foregroundStyle(.white.opacity(0.7))
            }
            HStack {
                Button("Deny", role: .cancel) { model.answer(request, approved: false) }
                    .buttonStyle(.bordered)
                Spacer()
                Button("Allow") { model.answer(request, approved: true) }
                    .buttonStyle(.borderedProminent)
                    .tint(Theme.teal)
            }
        }
        .padding(16)
        .glassCard(cornerRadius: 20, tint: Theme.teal)
    }

    private var preview: some View {
        Text(request.preview)
            .font(.callout.monospaced())
            .frame(maxWidth: .infinity, alignment: .leading)
            .fixedSize(horizontal: false, vertical: true)
            .textSelection(.enabled)
    }
}

struct EngineSwitcher: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        Menu {
            ForEach(EngineKind.allCases) { kind in
                Button { model.select(kind) } label: {
                    Label(menuTitle(kind), systemImage: kind == model.engine ? "checkmark" : kind.symbol)
                }
            }
        } label: {
            HStack(spacing: 6) {
                Circle().fill(dotColor).frame(width: 7, height: 7)
                Image(systemName: model.engine.symbol).font(.footnote)
                Text(model.engine.title).font(.subheadline.weight(.semibold))
                Image(systemName: "chevron.down").font(.caption2.weight(.bold)).opacity(0.6)
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 6)
            .glassCard(cornerRadius: 14)
        }
        .accessibilityLabel("Harbor runs on \(model.engine.title)")
    }

    /// Cloud names its host, so the destination is visible before it's picked.
    private func menuTitle(_ kind: EngineKind) -> String {
        guard kind == .cloud, let host = model.cloudSettings.host else { return kind.title }
        return "\(kind.title) · \(host)"
    }

    private var dotColor: Color {
        if model.readiness != nil { return Theme.danger }
        if model.engine == .mac, case .checking = model.macStatus { return .yellow }
        return Theme.teal
    }
}
