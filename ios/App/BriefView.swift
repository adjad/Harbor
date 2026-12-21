import SwiftUI

/// The app's three places: Chat, the Mac's Brief, and the Mac's waiting approvals.
struct RootView: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        @Bindable var continuity = model.continuity
        TabView(selection: $continuity.selectedTab) {
            ChatView()
                .tabItem { Label("Chat", systemImage: "bubble.left.and.bubble.right") }
                .tag(MacContinuityModel.Tab.chat)
            BriefView()
                .tabItem { Label("Brief", systemImage: "sun.horizon") }
                .tag(MacContinuityModel.Tab.brief)
            ApprovalsView()
                .tabItem { Label("Approvals", systemImage: "hand.raised") }
                .badge(continuity.approvals.count)
                .tag(MacContinuityModel.Tab.approvals)
        }
    }
}

// MARK: Brief

struct BriefView: View {
    @Environment(AppModel.self) private var model
    @State private var showSettings = false
    @State private var showVoiceNote = false

    private var continuity: MacContinuityModel { model.continuity }

    var body: some View {
        NavigationStack {
            ZStack {
                AuroraBackground()
                ScrollView {
                    VStack(alignment: .leading, spacing: 16) {
                        content
                    }
                    .padding(16)
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
                .refreshable { await continuity.refreshBrief() }
            }
            .navigationTitle("Brief")
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button { showSettings = true } label: { Image(systemName: "gearshape") }
                        .accessibilityLabel("Settings")
                }
            }
            .toolbarBackground(.hidden, for: .navigationBar)
            .safeAreaInset(edge: .bottom) {
                if continuity.isPaired {
                    Button { showVoiceNote = true } label: {
                        Label("Voice note", systemImage: "mic.fill")
                            .font(.headline)
                            .foregroundStyle(Theme.night)
                            .padding(.horizontal, 22)
                            .padding(.vertical, 12)
                            .background(Capsule().fill(Theme.teal))
                    }
                    .accessibilityHint("Records up to 30 seconds and adds it to your Mac's Day")
                    .padding(.bottom, 10)
                }
            }
            .sheet(isPresented: $showSettings) { SettingsView() }
            .sheet(isPresented: $showVoiceNote) { VoiceNoteSheet() }
            .task(id: continuity.isPaired) { await continuity.refreshBrief() }
        }
    }

    @ViewBuilder private var content: some View {
        if !continuity.isPaired {
            EmptyState(symbol: "laptopcomputer",
                       title: "Pair your Mac",
                       message: "Your Mac's daily Brief shows up here once this iPhone is paired. Pair in Settings.")
        } else {
            switch continuity.briefState {
            case .idle, .loading:
                if continuity.brief == nil {
                    HStack(spacing: 10) {
                        ProgressView()
                        Text("Getting your Brief…").foregroundStyle(.white.opacity(0.7))
                    }
                    .frame(maxWidth: .infinity)
                    .padding(.top, 60)
                } else {
                    briefCard
                }
            case .loaded:
                briefCard
            case .empty:
                EmptyState(symbol: "sun.horizon",
                           title: "No Brief yet today",
                           message: "Your Mac writes one in the morning and evening. Pull down to check again.")
            case .offline(let reason):
                if continuity.brief != nil {
                    Label("Can't reach your Mac right now. This is the last Brief Harbor got.", systemImage: "wifi.slash")
                        .font(.footnote)
                        .foregroundStyle(.white.opacity(0.75))
                    briefCard
                } else {
                    EmptyState(symbol: "wifi.slash", title: "Can't reach your Mac", message: reason)
                    Button("Try again") { Task { await continuity.refreshBrief() } }
                        .buttonStyle(.bordered)
                        .frame(maxWidth: .infinity)
                }
            }
        }
    }

    @ViewBuilder private var briefCard: some View {
        if let brief = continuity.brief {
            VStack(alignment: .leading, spacing: 10) {
                Text(heading(brief))
                    .font(.headline)
                if let composed = brief.composedAt {
                    Text("Written at \(composed.formatted(date: .omitted, time: .shortened))")
                        .font(.caption)
                        .foregroundStyle(.white.opacity(0.6))
                }
                Text(Self.markdown(brief.text))
                    .textSelection(.enabled)
                    .environment(\.openURL, OpenURLAction { url in
                        MarkdownLinks.mayOpen(url) ? .systemAction : .discarded
                    })
            }
            .padding(16)
            .frame(maxWidth: .infinity, alignment: .leading)
            .glassCard(cornerRadius: 20)
        }
    }

    private func heading(_ brief: BriefDigest) -> String {
        switch brief.partOfDay.lowercased() {
        case "morning": "Morning Brief"
        case "afternoon": "Afternoon Brief"
        case "evening": "Evening Brief"
        default: "Today's Brief"
        }
    }

    /// The Brief can repeat mail or a web page: only safe web links stay links.
    private static func markdown(_ text: String) -> AttributedString {
        guard let parsed = try? AttributedString(markdown: text, options: .init(interpretedSyntax: .inlineOnlyPreservingWhitespace))
        else { return AttributedString(text) }
        return MarkdownLinks.safe(parsed)
    }
}

// MARK: Approvals

struct ApprovalsView: View {
    @Environment(AppModel.self) private var model
    @State private var showSettings = false

    private var continuity: MacContinuityModel { model.continuity }

    var body: some View {
        NavigationStack {
            ZStack {
                AuroraBackground()
                ScrollView {
                    VStack(alignment: .leading, spacing: 14) {
                        content
                    }
                    .padding(16)
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
                .refreshable { await continuity.refreshApprovals() }
            }
            .navigationTitle("Approvals")
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button { showSettings = true } label: { Image(systemName: "gearshape") }
                        .accessibilityLabel("Settings")
                }
            }
            .toolbarBackground(.hidden, for: .navigationBar)
            .sheet(isPresented: $showSettings) { SettingsView() }
            .task(id: continuity.isPaired) { await continuity.refreshApprovals() }
            .animation(.spring(duration: 0.3), value: continuity.approvals)
        }
    }

    @ViewBuilder private var content: some View {
        if !continuity.isPaired {
            EmptyState(symbol: "laptopcomputer",
                       title: "Pair your Mac",
                       message: "When Harbor on your Mac asks before it acts, you can answer here. Pair in Settings.")
        } else {
            if let error = continuity.approvalsError {
                Label(error, systemImage: "wifi.slash")
                    .font(.footnote)
                    .foregroundStyle(.white.opacity(0.75))
            }
            if continuity.approvals.isEmpty {
                if continuity.approvalsLoaded {
                    EmptyState(symbol: "checkmark.circle",
                               title: "Nothing waiting",
                               message: "When Harbor on your Mac asks before it acts, the request shows up here.")
                } else if continuity.approvalsError == nil {
                    ProgressView().frame(maxWidth: .infinity).padding(.top, 60)
                }
            } else {
                ForEach(continuity.approvals) { card in
                    PendingApprovalCard(card: card)
                        .transition(.opacity.combined(with: .move(edge: .leading)))
                }
            }
            Text("Answers from your iPhone apply once. Standing permissions are set on the Mac.")
                .font(.footnote)
                .foregroundStyle(.white.opacity(0.6))
                .padding(.top, 4)
        }
    }
}

private struct PendingApprovalCard: View {
    @Environment(AppModel.self) private var model
    let card: PendingApproval

    private var continuity: MacContinuityModel { model.continuity }
    private var busy: Bool { continuity.answering.contains(card.id) }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Label("Harbor wants to \(card.friendlyTool)", systemImage: "hand.raised")
                .font(.headline)
            if let raised = card.raisedDate {
                Text("Asked \(raised.formatted(.relative(presentation: .named)))")
                    .font(.caption)
                    .foregroundStyle(.white.opacity(0.6))
            }
            if !card.reason.isEmpty {
                Text(card.reason).font(.callout)
            }
            if !card.preview.isEmpty {
                Text(card.preview)
                    .font(.callout.monospaced())
                    .lineLimit(8)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(10)
                    .background(.black.opacity(0.25), in: RoundedRectangle(cornerRadius: 10))
                    .textSelection(.enabled)
            }
            if let error = continuity.answerErrors[card.id] {
                Label(error, systemImage: "exclamationmark.triangle")
                    .font(.footnote)
                    .foregroundStyle(Theme.danger)
            }
            HStack {
                Button("Deny", role: .cancel) { continuity.answer(card, approved: false) }
                    .buttonStyle(.bordered)
                Spacer()
                if busy { ProgressView() }
                Spacer()
                Button("Approve") { continuity.answer(card, approved: true) }
                    .buttonStyle(.borderedProminent)
                    .tint(Theme.teal)
            }
            .disabled(busy)
        }
        .padding(16)
        .glassCard(cornerRadius: 20, tint: Theme.teal)
    }
}

// MARK: Voice note

struct VoiceNoteSheet: View {
    @Environment(AppModel.self) private var model
    @Environment(\.dismiss) private var dismiss
    @State private var recorder = VoiceNoteRecorder()
    @State private var sending = false
    @State private var transcript: String?
    @State private var failure: String?

    var body: some View {
        NavigationStack {
            VStack(spacing: 22) {
                Spacer()
                if let transcript {
                    Image(systemName: "checkmark.circle.fill")
                        .font(.system(size: 44))
                        .foregroundStyle(Theme.teal)
                    Text("Added to your Mac's Day")
                        .font(.headline)
                    Text("“\(transcript)”")
                        .font(.body)
                        .multilineTextAlignment(.center)
                        .padding(.horizontal, 24)
                        .textSelection(.enabled)
                } else {
                    BreathingOrb(active: recorder.state == .recording || sending, diameter: 120)
                    Text(statusLine)
                        .font(.headline)
                    if recorder.state == .recording {
                        Text(timeLeft)
                            .font(.title3.monospacedDigit())
                            .foregroundStyle(.white.opacity(0.75))
                    }
                    if let message = failure ?? recorderFailure {
                        Text(message)
                            .font(.footnote)
                            .foregroundStyle(Theme.danger)
                            .multilineTextAlignment(.center)
                            .padding(.horizontal, 24)
                    }
                }
                Spacer()
                controls
                Text("Up to 30 seconds. Your Mac turns it into words and adds it to today's Day. The recording is deleted from this iPhone once it's sent.")
                    .font(.footnote)
                    .foregroundStyle(.white.opacity(0.6))
                    .multilineTextAlignment(.center)
                    .padding(.horizontal, 24)
                    .padding(.bottom, 12)
            }
            .frame(maxWidth: .infinity)
            .background(AuroraBackground())
            .navigationTitle("Voice note")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    Button(transcript == nil ? "Cancel" : "Done") {
                        recorder.discard()
                        dismiss()
                    }
                }
            }
        }
        .onDisappear { recorder.discard() }
        // Reaching 30 seconds stops the recording; send it then, as if Stop were tapped.
        .onChange(of: recorder.state) { _, state in
            if state == .finished, !sending { send() }
        }
        .interactiveDismissDisabled(recorder.state == .recording || sending)
    }

    @ViewBuilder private var controls: some View {
        if transcript != nil {
            Button("Record another") {
                transcript = nil
                failure = nil
            }
            .buttonStyle(.bordered)
        } else if recorder.state == .recording {
            Button { recorder.stop() } label: {
                Label("Stop and send", systemImage: "stop.fill")
                    .font(.headline)
                    .frame(maxWidth: 240)
            }
            .buttonStyle(.borderedProminent)
            .tint(Theme.teal)
        } else {
            Button {
                failure = nil
                Task { await recorder.start() }
            } label: {
                Label("Record", systemImage: "mic.fill")
                    .font(.headline)
                    .frame(maxWidth: 240)
            }
            .buttonStyle(.borderedProminent)
            .tint(Theme.teal)
            .disabled(sending)
        }
    }

    private var statusLine: String {
        if sending { return "Sending to your Mac…" }
        return recorder.state == .recording ? "Listening…" : "Tap Record and say your note"
    }

    private var recorderFailure: String? {
        if case .failed(let message) = recorder.state { return message }
        return nil
    }

    private var timeLeft: String {
        let left = max(0, Int((VoiceNoteRecorder.maxSeconds - recorder.elapsed).rounded(.up)))
        return "0:\(String(format: "%02d", left)) left"
    }

    private func send() {
        guard let clip = recorder.takeClip() else {
            failure = "That recording couldn't be read. Try again."
            return
        }
        sending = true
        Task {
            defer { sending = false }
            do {
                transcript = try await model.continuity.sendVoiceNote(clip)
            } catch {
                failure = error.localizedDescription
            }
        }
    }
}

// MARK: Shared

private struct EmptyState: View {
    let symbol: String
    let title: String
    let message: String

    var body: some View {
        VStack(spacing: 12) {
            Image(systemName: symbol)
                .font(.system(size: 38))
                .foregroundStyle(Theme.teal)
            Text(title).font(.title3.weight(.semibold))
            Text(message)
                .font(.callout)
                .foregroundStyle(.white.opacity(0.7))
                .multilineTextAlignment(.center)
        }
        .frame(maxWidth: .infinity)
        .padding(.top, 60)
        .padding(.horizontal, 16)
    }
}

/// Settings → Notifications: opt in to a local notice when the Mac asks for approval.
struct ApprovalNotificationsSection: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        let continuity = model.continuity
        Section {
            Toggle("Notify me when my Mac asks for approval", isOn: Binding(
                get: { continuity.notifyApprovals },
                set: { on in Task { await continuity.setNotifyApprovals(on) } }
            ))
            .disabled(!continuity.isPaired && !continuity.notifyApprovals)
            if let problem = continuity.notificationProblem {
                Text(problem).font(.footnote).foregroundStyle(Theme.danger)
            }
        } header: { Text("Notifications") } footer: {
            Text("While Harbor is open, it checks your Mac about every 30 seconds. Notifications name only what Harbor wants to do, never the details. Nothing goes through a push service.")
        }
    }
}
