import AppKit
import SwiftUI

// The first minute's views (OnboardingBrief.swift has their rules): the Brief
// preview on Your apps, the download's pill in the window's corner, and step 1's
// way past the download.

/// Reads `/assistant/today` for the preview: quickly just after a grant, slowly
/// once everything is read. Only GETs, on loopback, with no model call; the window
/// runs it only while Your apps is on screen (OnboardingBriefPace.polls).
@MainActor
final class OnboardingBriefLoader: ObservableObject {
    @Published private(set) var digest: OnboardingBriefDigest?
    /// When the latest grant was seen; the preview asks quickly for a while after it.
    @Published private(set) var grantAt: Date?
    /// When the preview first had something real to show after a grant (the
    /// acceptance clock: within 10 s, said in the timeline).
    private(set) var shownAfterGrant: TimeInterval?
    /// Showing a render fixture: nothing reads, Refresh included.
    private var fixed = false
    private var loop: Task<Void, Never>?
    private let session: URLSession
    private let now: () -> Date

    init(session: URLSession = .shared, now: @escaping () -> Date = Date.init) {
        self.session = session
        self.now = now
    }

    /// A source the preview reads was just allowed: ask now, then quickly.
    func noteGrant() {
        grantAt = now()
        shownAfterGrant = nil
        start(restart: true)
    }

    func start(restart: Bool = false) {
        if loop != nil && !restart { return }
        loop?.cancel()
        loop = Task { [weak self] in
            while !Task.isCancelled {
                guard let self else { return }
                await self.refresh()
                let since = self.grantAt.map { self.now().timeIntervalSince($0) }
                let wait = OnboardingBriefPace.next(sinceGrant: since, digest: self.digest)
                try? await Task.sleep(nanoseconds: UInt64(wait * 1_000_000_000))
            }
        }
    }

    func stop() {
        loop?.cancel()
        loop = nil
    }

    func refresh() async {
        guard !fixed else { return }
        let zone = TimeZone.current
        let today = now()
        let formatter = DateFormatter()
        formatter.calendar = Calendar(identifier: .gregorian)
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.timeZone = zone
        formatter.dateFormat = "yyyy-MM-dd"
        var components = URLComponents()
        components.path = "/assistant/today"
        components.queryItems = [URLQueryItem(name: "day", value: formatter.string(from: today)),
                                 URLQueryItem(name: "timezone", value: zone.identifier)]
        guard let path = components.string, let url = URL(string: path, relativeTo: HarborClient.baseURL) else { return }
        var request = URLRequest(url: url)
        request.timeoutInterval = 8
        // A service still starting or busy: keep what is on screen and ask again on the next tick.
        guard let (data, response) = try? await session.data(for: request),
              let http = response as? HTTPURLResponse, (200..<300).contains(http.statusCode),
              let next = OnboardingBriefDigest.parse(data, now: today, zone: zone) else { return }
        guard !Task.isCancelled else { return }
        if next != digest { digest = next }
        if next.hasContent, shownAfterGrant == nil, let at = grantAt {
            let seconds = now().timeIntervalSince(at)
            shownAfterGrant = seconds
            OnboardingTimeline.record(String(format: "brief preview shown %.1f s after a grant", seconds))
        }
    }

#if HARBOR_NOTCH_QA
    /// NotchQA's renders: a fixed digest, and no reads.
    func qaShow(_ fixture: OnboardingBriefDigest) {
        stop()
        fixed = true
        digest = fixture
    }
#endif
}

/// Today's Brief, live, on Your apps as soon as a source is allowed. Each row
/// opens its app; sections open past three rows; Refresh asks again.
struct OnboardingBriefPreview: View {
    @ObservedObject var loader: OnboardingBriefLoader
    /// The download is still going: the lede says the Brief doesn't wait for it.
    var modelArriving: Bool
    @State private var showAll: Set<OnboardingBriefDigest.Source> = []

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Image(systemName: "sun.horizon").foregroundStyle(OnboardingPalette.gold).accessibilityHidden(true)
                Text("Your Brief, already").font(.system(size: 15, weight: .semibold)).accessibilityAddTraits(.isHeader)
                OnboardingPill(text: "Live")
                Spacer(minLength: 8)
                Button {
                    Task { await loader.refresh() }
                } label: {
                    Label("Refresh", systemImage: "arrow.clockwise").font(.system(size: 12))
                }
                .buttonStyle(.plain).foregroundStyle(Theme.textMuted)
                .help("Read today again")
            }
            Text(lede).font(.system(size: 12.5)).foregroundStyle(Theme.textSecondary)
                .fixedSize(horizontal: false, vertical: true)
            if let digest = loader.digest, digest.hasContent || !digest.reading.isEmpty {
                VStack(alignment: .leading, spacing: 12) {
                    ForEach(OnboardingBriefDigest.Source.allCases, id: \.self) { source in
                        section(source, digest: digest)
                    }
                }
            } else {
                HStack(spacing: 8) {
                    ProgressView().controlSize(.small)
                    Text("Reading your apps…").font(.system(size: 12.5)).foregroundStyle(Theme.textMuted)
                }
                .padding(.vertical, 4)
            }
        }
        .padding(16)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: 14).fill(OnboardingPalette.tileFill))
        .overlay(RoundedRectangle(cornerRadius: 14).stroke(OnboardingPalette.mint.opacity(0.35)))
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Your Brief")
    }

    private var lede: String {
        let found = loader.digest?.summary ?? "Reading your apps…"
        return modelArriving
            ? found + " Ready now, without the model: its download carries on in the corner."
            : found
    }

    @ViewBuilder private func section(_ source: OnboardingBriefDigest.Source, digest: OnboardingBriefDigest) -> some View {
        let rows = digest.rows(source)
        let state = digest.reading[source]
        let line = source == .mail ? digest.mailLine : nil
        let fix: String? = { if case .blocked(let fix) = state { return fix ?? "Harbor can't read this yet." }; return nil }()
        if !rows.isEmpty || line != nil || state == .reading || (fix != nil && rows.isEmpty) {
            VStack(alignment: .leading, spacing: 5) {
                HStack(spacing: 6) {
                    Image(systemName: source.icon).font(.system(size: 11, weight: .semibold))
                        .foregroundStyle(OnboardingPalette.mint).accessibilityHidden(true)
                    Text(source.title.uppercased()).font(.system(size: 11, weight: .semibold)).tracking(0.6)
                        .foregroundStyle(Theme.textMuted).accessibilityAddTraits(.isHeader)
                    if state == .reading {
                        ProgressView().controlSize(.mini)
                        Text("Reading…").font(.system(size: 11)).foregroundStyle(Theme.textMuted)
                    }
                }
                if let fix, rows.isEmpty {
                    // A source Harbor can't read is said, with the service's own fix, never
                    // shown as "nothing due".
                    Label(fix, systemImage: "exclamationmark.circle").font(.system(size: 12))
                        .foregroundStyle(Theme.warn).fixedSize(horizontal: false, vertical: true)
                }
                if let line {
                    Text(line).font(.system(size: 12.5)).foregroundStyle(Theme.textSecondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
                let shown = OnboardingBriefDigest.shown(rows, all: showAll.contains(source))
                ForEach(shown.rows) { row in rowButton(row, source: source) }
                if shown.more > 0 {
                    Button("+\(shown.more) more · Show all") { showAll.insert(source) }
                        .buttonStyle(.plain).font(.system(size: 12)).foregroundStyle(OnboardingPalette.mint)
                }
            }
        }
    }

    private func rowButton(_ row: OnboardingBriefDigest.Row, source: OnboardingBriefDigest.Source) -> some View {
        Button {
            OnboardingFirstMinute.open(source)
        } label: {
            HStack(alignment: .firstTextBaseline, spacing: 10) {
                Text(row.lead ?? "•")
                    .font(.system(size: 12, weight: .medium).monospacedDigit())
                    .foregroundStyle(row.lead == "Overdue" ? Theme.warn : Theme.textMuted)
                    .frame(width: 92, alignment: .leading)
                    .lineLimit(1)
                Text(row.title).font(.system(size: 13)).foregroundStyle(Theme.textPrimary)
                    .lineLimit(2).frame(maxWidth: .infinity, alignment: .leading)
                Image(systemName: "arrow.up.forward").font(.system(size: 9, weight: .semibold))
                    .foregroundStyle(Theme.textMuted).accessibilityHidden(true)
            }
            .padding(.vertical, 3).padding(.horizontal, 6)
            .background(RoundedRectangle(cornerRadius: 7).fill(Color.white.opacity(0.03)))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .help("Open in \(OnboardingFirstMinute.appName(source))")
        .accessibilityLabel([row.lead, row.title].compactMap { $0 }.joined(separator: ", "))
        .accessibilityHint("Opens \(OnboardingFirstMinute.appName(source))")
    }
}

enum OnboardingFirstMinute {
    static func appName(_ source: OnboardingBriefDigest.Source) -> String {
        switch source {
        case .calendar: return "Calendar"
        case .reminders: return "Reminders"
        case .notes: return "Notes"
        case .mail: return "Mail"
        }
    }

    /// Opens the row's app. Launching an app asks macOS for nothing.
    static func open(_ source: OnboardingBriefDigest.Source) {
        guard let url = NSWorkspace.shared.urlForApplication(withBundleIdentifier: source.bundleID) else { return }
        NSWorkspace.shared.openApplication(at: url, configuration: NSWorkspace.OpenConfiguration())
    }
}

/// The download in the window's corner: a ring and a word or two. A click opens
/// its details (the popover's content comes from the window, which owns Stop).
struct OnboardingDownloadPill<Details: View>: View {
    let pill: OnboardingDownloadPillText
    @ViewBuilder var details: () -> Details
    @State private var open = false

    var body: some View {
        Button { open.toggle() } label: {
            HStack(spacing: 6) {
                if let fraction = pill.fraction {
                    ZStack {
                        Circle().stroke(Color.white.opacity(0.15), lineWidth: 2.5)
                        Circle().trim(from: 0, to: max(0.02, fraction))
                            .stroke(OnboardingPalette.mint, style: StrokeStyle(lineWidth: 2.5, lineCap: .round))
                            .rotationEffect(.degrees(-90))
                    }
                    .frame(width: 13, height: 13)
                    .accessibilityHidden(true)
                } else {
                    Image(systemName: pill.icon).font(.system(size: 11, weight: .semibold)).accessibilityHidden(true)
                }
                Text(pill.text).font(.system(size: 12, weight: .medium).monospacedDigit()).lineLimit(1)
            }
            .foregroundStyle(Theme.textSecondary)
            .padding(.horizontal, 10).padding(.vertical, 4)
            .background(Capsule().fill(Color.white.opacity(0.07)))
            .overlay(Capsule().strokeBorder(Theme.hairline))
            .contentShape(Capsule())
        }
        .buttonStyle(.plain)
        .help("The model's download. It carries on while you set up the rest.")
        .accessibilityLabel(pill.text)
        .accessibilityHint("Shows the download's details")
        .popover(isPresented: $open, arrowEdge: .bottom) {
            details()
                .padding(16)
                .frame(width: 340, alignment: .leading)
                .background(OnboardingBackdrop())
                .preferredColorScheme(.dark)
        }
    }
}

/// Step 1's Skip local download: the existing Settings › Models pages for an
/// app on this Mac (Ollama, LM Studio, …) and for a cloud key, in a sheet.
/// Nothing here is a new setting: both pages save exactly as Settings does.
struct OnboardingSkipDownloadSheet: View {
    @StateObject private var settings = SettingsLoader()
    @State var choice: OnboardingSkipDownload.Choice
    /// Off only in the render fixtures, which never contact the service.
    var refreshes: Bool
    /// Detected local engines from `/setup/status.engines`, used to prefill Ollama / LM Studio.
    var detectedEngines: [SetupStatus.Engine] = []
    var openDetailedSetup: () -> Void
    var done: () -> Void

    @State private var confirmingFullCloud = false
    @AppStorage("HarborGeminiEverythingConsented.v2") private var geminiEverythingConsented = false

    /// True once a connection is active that genuinely replaces Harbor's local download.
    private var isReadyWithoutDownload: Bool {
        if settings.geminiEverythingEnabled || settings.savedCloudRoles.contains("everything") {
            return true
        }
        return settings.localProviderConnected && settings.localProviderActive
            && Set(["fast", "general", "coding", "reasoning"]).isSubset(of: settings.savedLocalProviderRoles)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            OnboardingHeading(title: OnboardingSkipDownload.title, subtitle: OnboardingSkipDownload.detail, compact: true)
            Picker("Use", selection: $choice) {
                ForEach(OnboardingSkipDownload.Choice.allCases) { Text($0.title).tag($0) }
            }
            .pickerStyle(.segmented)
            .labelsHidden()
            ScrollView {
                VStack(alignment: .leading, spacing: 10) {
                    switch choice {
                    case .local:
                        NotchSettingsLocalApp(settings: settings, refreshes: refreshes,
                                              onboardingMode: true, detectedEngines: detectedEngines)
                    case .cloud:
                        fullCloudCard
                        NotchSettingsCloud(settings: settings, refreshes: refreshes, onboardingMode: true)
                    }
                }
                .padding(.vertical, 2)
            }
            .scrollIndicators(.visible)
            HStack(spacing: 10) {
                Button("Open detailed setup…") { openDetailedSetup() }.buttonStyle(FirstRunButtonStyle())
                Spacer()
                if isReadyWithoutDownload {
                    Button("Done") { done() }
                        .buttonStyle(FirstRunButtonStyle(primary: true))
                        .keyboardShortcut(.defaultAction)
                } else {
                    Button("Close") { done() }
                        .buttonStyle(FirstRunButtonStyle())
                }
            }
        }
        .padding(18)
        .frame(width: 600, height: 640)
        .background(OnboardingBackdrop())
        .foregroundStyle(Theme.textPrimary)
        .preferredColorScheme(.dark)
        .onAppear {
#if HARBOR_NOTCH_QA
            if !refreshes {
                settings.localProviderStateUnknown = false
                settings.localProviderStatus = "Not connected"
                settings.cloudStateUnknown = false
                settings.cloudStatus = "Local models only"
            }
#endif
            settings.prefillDetectedLocalProvider(from: detectedEngines, selectAllTextRoles: true)
            if settings.cloudModelID.isEmpty,
               let preset = settings.cloudPresets.first(where: { $0.id == settings.cloudPreset }) {
                settings.cloudModelID = preset.defaultModelID
            }
        }
        .task {
            guard refreshes else { return }
            _ = await settings.refreshLocalProvider()
            settings.prefillDetectedLocalProvider(from: detectedEngines, selectAllTextRoles: true)
            await settings.refreshCloud()
            await settings.refreshGeminiEverything()
        }
    }

    @ViewBuilder private var fullCloudCard: some View {
        NotchSettingsChrome.card {
            if confirmingFullCloud {
                NotchSettingsChrome.confirm(
                    "Enable Full Cloud?",
                    message: NotchSettingsModels.geminiEverythingDisclosure,
                    confirmTitle: "Turn on Full Cloud",
                    confirm: {
                        confirmingFullCloud = false
                        geminiEverythingConsented = true
                        Task { await settings.setGeminiEverything(true) }
                    },
                    cancel: { confirmingFullCloud = false }
                )
            } else {
                NotchSettingsRow("Full Cloud (skip local download)",
                                 help: NotchSettingsModels.geminiEverythingDisclosure,
                                 detailLines: nil) {
                    if settings.geminiEverythingEnabled || settings.savedCloudRoles.contains("everything") {
                        Text("On. Harbor answers with your cloud key — no local model download needed.")
                            .foregroundStyle(OnboardingPalette.ok)
                    } else if settings.geminiEverythingAvailable {
                        Text("Your key is connected. Turn on Full Cloud to run all of Harbor without a local download.")
                    } else if settings.cloudConnected {
                        Text("Connect a Gemini API key below to enable Full Cloud, or keep this key for selected cloud workloads.")
                    } else {
                        Text("Step 1: Connect a Gemini API key below. Step 2: Turn on Full Cloud here to skip the local download.")
                    }
                } control: {
                    HStack(spacing: 6) {
                        if settings.geminiEverythingBusy {
                            NotchSettingsChrome.spinner
                        } else if !settings.geminiEverythingAvailable && !settings.geminiEverythingEnabled
                                    && settings.cloudPreset != "gemini" {
                            NotchSettingsChrome.pill("Use Gemini API") {
                                settings.selectCloudPreset("gemini", fillDefaultModel: true)
                            }
                        }
                        Toggle("Full Cloud", isOn: Binding(
                            get: { settings.geminiEverythingEnabled || settings.savedCloudRoles.contains("everything") },
                            set: { on in
                                guard refreshes else { return }
                                if on && !geminiEverythingConsented {
                                    confirmingFullCloud = true
                                } else {
                                    Task { await settings.setGeminiEverything(on) }
                                }
                            }))
                        .toggleStyle(NotchSwitch(amber: true))
                        .disabled(!refreshes || settings.geminiEverythingBusy
                                  || (!settings.geminiEverythingAvailable && !settings.geminiEverythingEnabled))
                    }
                }
                if let problem = settings.geminiEverythingProblem {
                    NotchSettingsChrome.note(problem, tone: .bad)
                }
            }
        }
    }
}
