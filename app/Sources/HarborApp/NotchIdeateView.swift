import SwiftUI
import AppKit

/// The notch's Ideate tab: a creative partner on Harbor's own model. Pick a mode
/// (Brainstorm, Refine, Sketch, Write), type an idea, and the reply streams in as
/// Markdown. Follow-up chips carry the idea into another mode ("Refine it", "Sketch it").
///
/// Everything stays inline (the panel is non-activating: no sheets, alerts or popovers).
/// Calm and monochrome: colour only for status, soft red for a failure.
struct NotchIdeateView: View {
    @NotchPageObserved var ideate: IdeateModel
    var wide = false
    /// The tab scrolls inside this height when it is given.
    var cap: CGFloat?
    /// Told when what shows changes, so the panel can refit.
    var onResize: () -> Void = {}

    @State private var prompt = ""
    @State private var followUp = ""
    /// "Check again" is waiting for the service's answer.
    @State private var checking = false
    /// Copy was pressed: the button says so for a moment.
    @State private var copied = false
    @FocusState private var promptFocused: Bool
    @FocusState private var followUpFocused: Bool

    @Environment(\.accessibilityReduceMotion) private var systemReduceMotion
    @Environment(\.reduceMotionOverride) private var reduceMotionOverride
    private var reduceMotion: Bool { reduceMotionOverride ?? systemReduceMotion }

    init(ideate: IdeateModel, wide: Bool = false, cap: CGFloat? = nil, onResize: @escaping () -> Void = {}) {
        self.ideate = ideate
        self.wide = wide
        self.cap = cap
        self.onResize = onResize
    }

    private var kind: IdeateKind { ideate.kind }

    /// Which branches show, and how much text: the panel refits as a reply grows.
    private struct Branches: Equatable {
        var mode: Int
        var messages: Int
        var earlier: Bool
        var thinking: Bool
        var message: Bool
        var length: Int
    }

    private var branches: Branches {
        Branches(mode: mode.rawValue, messages: ideate.conversation.messages.count,
                 earlier: ideate.conversation.earlier > 0, thinking: ideate.thinking, message: ideate.message != nil,
                 // Steps of about two lines, so a streaming reply refits the panel without
                 // asking for a new layout on every word.
                 length: (ideate.conversation.messages.last?.text.count ?? 0) / 120)
    }

    private enum Mode: Int { case unavailable, home, conversation }

    private var mode: Mode {
        if ideate.current != nil { return .conversation }
        if ideate.availabilityKnown && !ideate.availability.available { return .unavailable }
        return .home
    }

    var body: some View {
        CappedScroll(cap: cap, reveals: true) {
            VStack(alignment: .leading, spacing: 12) {
                switch mode {
                case .unavailable: unavailable.transition(.opacity)
                case .home: home.transition(.opacity)
                case .conversation: conversation.transition(.opacity)
                }
                if let message = ideate.message {
                    Text(message).font(.harbor(.footnote)).foregroundStyle(Theme.warn)
                        .fixedSize(horizontal: false, vertical: true)
                        .transition(.opacity)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.bottom, 8)
        }
        .animation(Theme.Motion.panel(reduceMotion: reduceMotion), value: branches)
        .onChange(of: branches) { _, _ in onResize() }
        .onNotchPageShown { ideate.appeared() }
        .onNotchPageHidden { ideate.disappeared() }
    }

    // MARK: Empty

    private var home: some View {
        VStack(alignment: .leading, spacing: 12) {
            modePicker
            Text(kind.subtitle).font(.harbor(.body)).foregroundStyle(Theme.textSecondary)
                .fixedSize(horizontal: false, vertical: true)
            promptField
            // One row when the three fit; otherwise one per line, so none is cut short.
            ViewThatFits(in: .horizontal) {
                HStack(spacing: 8) { ForEach(kind.starters, id: \.self) { starterChip($0) } }
                VStack(alignment: .leading, spacing: 6) { ForEach(kind.starters, id: \.self) { starterChip($0) } }
            }
            if !ideate.ideas.isEmpty { recent }
            footer
        }
    }

    /// The four modes. The chosen one is filled; it applies to the next thing sent.
    private var modePicker: some View {
        ViewThatFits(in: .horizontal) {
            HStack(spacing: 6) { ForEach(IdeateKind.allCases, id: \.self) { modeChip($0) } }
            VStack(alignment: .leading, spacing: 6) {
                HStack(spacing: 6) { ForEach(IdeateKind.allCases.prefix(2), id: \.self) { modeChip($0) } }
                HStack(spacing: 6) { ForEach(IdeateKind.allCases.suffix(2), id: \.self) { modeChip($0) } }
            }
        }
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Ideate mode")
    }

    private func modeChip(_ option: IdeateKind) -> some View {
        let chosen = option == kind
        return Button { ideate.kind = option } label: {
            Label(option.title, systemImage: option.symbol).font(.harbor(.footnote, weight: .medium))
                .foregroundStyle(chosen ? Color.black : Theme.textSecondary)
                .padding(.horizontal, 10).padding(.vertical, 5)
                .background(Capsule().fill(chosen ? Color.white : Theme.chipFill))
                .overlay(Capsule().stroke(chosen ? Color.clear : Theme.chipStroke, lineWidth: 1))
                .contentShape(Capsule())
        }
        .buttonStyle(.plain)
        .fixedSize()
        .disabled(ideate.isActive)
        .accessibilityAddTraits(chosen ? .isSelected : [])
        .accessibilityLabel("\(option.title) mode")
    }

    private var promptField: some View {
        VStack(alignment: .leading, spacing: 8) {
            TextField(kind.placeholder, text: $prompt, axis: .vertical)
                .textFieldStyle(.plain)
                .lineLimit(1...4)
                .font(.harbor(size: 13))
                .foregroundStyle(Theme.textPrimary)
                .padding(.horizontal, 10).padding(.vertical, 6)
                .background(RoundedRectangle(cornerRadius: 8).fill(Theme.chipFill))
                .overlay(RoundedRectangle(cornerRadius: 8)
                    .stroke(promptFocused ? Color.white.opacity(0.35) : Theme.chipStroke, lineWidth: 1))
                .focused($promptFocused)
                .onSubmit { begin() }
                .accessibilityLabel("Your idea")
            if !prompt.isEmpty {
                pill(kind.title, icon: kind.symbol, filled: true) { begin() }
                    .disabled(prompt.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                    .transition(.opacity)
            }
        }
    }

    private func begin() {
        let text = prompt.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else { return }
        // Kept when Ideate didn't take it (over its limit, say), so nothing pasted is lost.
        if ideate.start(prompt: text, kind: kind) { prompt = "" }
    }

    private var recent: some View {
        VStack(alignment: .leading, spacing: 4) {
            label("Recent")
            ForEach(ideate.ideas.prefix(3)) { idea in
                Button { ideate.open(idea) } label: {
                    HStack(alignment: .firstTextBaseline, spacing: 8) {
                        Image(systemName: idea.kind.symbol).font(.harbor(size: 10))
                            .foregroundStyle(Theme.textMuted).frame(width: 14)
                            .accessibilityHidden(true)
                        Text(idea.name).font(.harbor(.body)).foregroundStyle(Theme.textPrimary).lineLimit(1)
                        Spacer(minLength: 12)
                        Text(idea.kind.title).font(.harbor(.caption)).foregroundStyle(Theme.textMuted)
                    }
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel("Open \(idea.name), \(idea.kind.title)")
            }
        }
    }

    private var footer: some View {
        Text(ideate.availability.footer + " · for ideas, not actions")
            .font(.harbor(.footnote)).foregroundStyle(Theme.textMuted)
            .fixedSize(horizontal: false, vertical: true)
    }

    // MARK: Conversation

    private var conversation: some View {
        VStack(alignment: .leading, spacing: 12) {
            header
            if ideate.conversation.earlier > 0 {
                Text(ideate.conversation.earlier == 1 ? "1 earlier message" : "\(ideate.conversation.earlier) earlier messages")
                    .font(.harbor(.caption)).foregroundStyle(Theme.textMuted)
            }
            ForEach(ideate.conversation.messages) { item in
                messageView(item)
                    .id("ideate-message-\(item.id)")
                    .transition(.opacity)
            }
            if ideate.thinking || (ideate.isActive && ideate.conversation.messages.last?.role != .ideate) {
                Label("Thinking…", systemImage: "ellipsis")
                    .font(.harbor(.body)).foregroundStyle(Theme.textMuted)
                    .transition(.opacity)
            }
            RevealNewest(id: ideate.conversation.messages.last { $0.role == .user }.map { "ideate-message-\($0.id)" })
            if ideate.isActive {
                pill("Stop", icon: "stop.circle", filled: false) { ideate.cancel() }
            } else {
                nextSteps
                followUpField
            }
        }
    }

    private var header: some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Text(ideate.current?.name ?? "New idea").font(.harbor(.headline, weight: .semibold))
                .foregroundStyle(Theme.textPrimary).lineLimit(1)
            if ideate.isActive {
                Text(ideate.conversation.messages.last?.id == -1 ? "Writing…" : ideate.status.text)
                    .font(.harbor(.footnote)).foregroundStyle(Theme.textSecondary)
            }
            Spacer(minLength: 0)
            if !ideate.isActive {
                Button { ideate.newIdea() } label: {
                    Label("New idea", systemImage: "plus").font(.harbor(.footnote, weight: .medium))
                        .foregroundStyle(Theme.textSecondary)
                }
                .buttonStyle(.plain)
                .fixedSize()
            }
        }
        .accessibilityElement(children: .contain)
    }

    @ViewBuilder
    private func messageView(_ item: IdeateMessage) -> some View {
        switch item.role {
        case .user:
            VStack(alignment: .leading, spacing: 3) {
                if let mode = item.mode {
                    Label(mode.title, systemImage: mode.symbol).font(.harbor(.caption))
                        .foregroundStyle(Theme.textMuted)
                }
                Text(item.text).font(.harbor(.body)).foregroundStyle(Theme.textPrimary)
                    .textSelection(.enabled)
                    .fixedSize(horizontal: false, vertical: true)
            }
            .padding(.horizontal, 10).padding(.vertical, 7)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(RoundedRectangle(cornerRadius: 10).fill(Theme.chipFill))
            .accessibilityElement(children: .combine)
            .accessibilityLabel("You: \(item.text)")
        case .ideate:
            MarkdownView(text: item.id < 0 ? StreamingMarkdown.withoutOpenBold(item.text) : item.text)
                .textSelection(.enabled)
                .frame(maxWidth: .infinity, alignment: .leading)
        case .note:
            Label(item.text, systemImage: item.isError ? "exclamationmark.circle" : "stop.circle")
                .font(.harbor(.footnote))
                .foregroundStyle(item.isError ? Theme.bad : Theme.textMuted)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    /// After a reply: carry the idea into another mode, copy the reply, or try again.
    private var nextSteps: some View {
        let failed = ideate.status == .failed || ideate.status == .cancelled
        let chips = nextStepChips(failed: failed)
        let split = failed ? 1 : 2
        return ViewThatFits(in: .horizontal) {
            chipRow(chips)
            VStack(alignment: .leading, spacing: 6) {
                chipRow(Array(chips.prefix(split)))
                chipRow(Array(chips.dropFirst(split)))
            }
        }
    }

    private func chipRow(_ chips: [AnyView]) -> some View {
        HStack(spacing: 6) {
            ForEach(Array(chips.enumerated()), id: \.offset) { _, chip in chip }
        }
    }

    private func nextStepChips(failed: Bool) -> [AnyView] {
        var chips: [AnyView] = []
        if failed {
            chips.append(AnyView(pill("Try again", icon: "arrow.clockwise", filled: true) {
                ideate.send("Please try that again.")
            }))
        } else {
            for option in IdeateKind.allCases {
                chips.append(AnyView(pill(option.followUpLabel, icon: option.symbol, filled: false) {
                    ideate.send(option.followUp, kind: option)
                }.help(option.followUp)))
            }
        }
        if ideate.conversation.lastReply != nil {
            chips.append(AnyView(pill(copied ? "Copied" : "Copy", icon: copied ? "checkmark" : "doc.on.doc", filled: false) {
                ideate.copyLastReply()
                copied = true
                Task { try? await Task.sleep(nanoseconds: 1_500_000_000); copied = false }
            }.help("Copy the last reply as Markdown")))
        }
        return chips
    }

    private var followUpField: some View {
        TextField("Reply, or say what to change…", text: $followUp, axis: .vertical)
            .textFieldStyle(.plain)
            .lineLimit(1...4)
            .font(.harbor(size: 13)).foregroundStyle(Theme.textPrimary)
            .padding(.horizontal, 10).padding(.vertical, 5)
            .background(RoundedRectangle(cornerRadius: 8).fill(Theme.chipFill))
            .overlay(RoundedRectangle(cornerRadius: 8)
                .stroke(followUpFocused ? Color.white.opacity(0.35) : Theme.chipStroke, lineWidth: 1))
            .focused($followUpFocused)
            .onSubmit {
                let text = followUp.trimmingCharacters(in: .whitespacesAndNewlines)
                guard !text.isEmpty else { return }
                if ideate.send(text) { followUp = "" }
            }
            .accessibilityLabel("Reply to Ideate in \(kind.title) mode")
    }

    // MARK: Unavailable

    private var unavailable: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("Ideate isn't ready").font(.harbor(.headline, weight: .semibold)).foregroundStyle(Theme.textPrimary)
            Text(ideate.availability.reason.isEmpty ? "Ideate can't answer on this Mac yet." : ideate.availability.reason)
                .font(.harbor(.body)).foregroundStyle(Theme.textSecondary)
                .fixedSize(horizontal: false, vertical: true)
            pill(checking ? "Checking…" : "Check again", icon: "arrow.clockwise", filled: false) {
                checking = true
                Task {
                    await ideate.refresh()
                    checking = false
                }
            }
            .disabled(checking)
        }
    }

    // MARK: Pieces

    private func starterChip(_ starter: String) -> some View {
        Button { prompt = starter; promptFocused = true } label: {
            Text(starter).font(.harbor(.footnote)).foregroundStyle(Theme.textSecondary)
                .lineLimit(1)
                .padding(.horizontal, 10).padding(.vertical, 5)
                .background(Capsule().fill(Theme.chipFill))
                .overlay(Capsule().stroke(Theme.chipStroke, lineWidth: 1))
                .contentShape(Capsule())
        }
        .buttonStyle(.plain)
        .help(starter)
        .accessibilityLabel("Use the idea: \(starter)")
    }

    private func label(_ text: String) -> some View {
        Text(text).font(.harbor(.footnote, weight: .semibold)).foregroundStyle(Theme.textSecondary)
            .accessibilityAddTraits(.isHeader)
    }

    private func pill(_ title: String, icon: String, filled: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Label(title, systemImage: icon).font(.harbor(.footnote, weight: .medium))
                .foregroundStyle(filled ? Color.black : Theme.textPrimary)
                .padding(.horizontal, 12).padding(.vertical, 6)
                .background(Capsule().fill(filled ? Color.white : Theme.chipFill))
                .overlay(Capsule().stroke(filled ? Color.clear : Theme.chipStroke, lineWidth: 1))
                .contentShape(Capsule())
        }
        .buttonStyle(.plain)
        .fixedSize()
    }
}

/// Scrolls the tab to the newest thing the person sent, once, when it changes, so a new
/// reply starts in view. Reads the enclosing CappedScroll's reveal (nil without a cap).
private struct RevealNewest: View {
    let id: String?
    @Environment(\.panelReveal) private var reveal

    var body: some View {
        Color.clear.frame(height: 0)
            .onChange(of: id) { _, new in
                guard let new else { return }
                reveal?.scroll(new)
            }
            .accessibilityHidden(true)
    }
}
