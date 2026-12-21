import SwiftUI

/// Voice: when Harbor reads its answers aloud, with which of the Mac's voices,
/// and how fast. Everything here stays on this Mac.
struct NotchSettingsVoice: View {
    @ObservedObject var model: OverlayModel
    @ObservedObject var settings: SettingsLoader
    /// Off only in the render fixtures, which never contact the service.
    let refreshes: Bool
    /// The voice list is open.
    @State private var choosingVoice: Bool
    /// The voice list includes the novelty voices (Zarvox, Bells…).
    @State private var showNovelty = false
    /// Seeded in init from the list kept since the last read, so the Voice row's
    /// first frame names the voice instead of "Automatic" and then changing.
    @State private var voices: [ReadAloudVoice.Candidate]
    @StateObject private var voicePreview = ReadAloudPreview()
    @AppStorage(ReadAloudVoice.defaultsKey) private var voiceChoice = ""
    @AppStorage(ReadAloudVoice.rateKey) private var voiceRate = 1.0
    @AppStorage(VoiceReplyMode.defaultsKey) private var voiceRepliesRaw = VoiceReplyMode.afterVoice.rawValue

    @MainActor
    init(model: OverlayModel, settings: SettingsLoader, refreshes: Bool, preset: NotchSettingsPreset) {
        self.model = model
        self.settings = settings
        self.refreshes = refreshes
        _choosingVoice = State(initialValue: preset.choosingVoice)
        _voices = State(initialValue: ReadAloudVoice.keptForOpening)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            NotchSettingsChrome.card {
                voiceRepliesRow
                if voiceReplies != .off {
                    NotchSettingsChrome.hairline
                    voiceChoiceRow
                    NotchSettingsChrome.hairline
                    speakingRateRow
                }
            }
        }
        // Kept from the last read when there is one (installedForOpening), so
        // opening the section doesn't wait on macOS listing its voices.
        .onAppear {
            voices = ReadAloudVoice.installedForOpening { voices = $0 }
            if choosingVoice { revealChosenNovelty() }
        }
        .onDisappear { voicePreview.stop() }
        .onChange(of: choosingVoice) { _, open in
            if open { revealChosenNovelty() } else { voicePreview.stop() }
        }
    }

    // MARK: Read answers aloud

    private var voiceReplies: VoiceReplyMode { VoiceReplyMode(rawValue: voiceRepliesRaw) ?? .afterVoice }
    /// The voice key as the Ask shortcut makes it (⌥⇧Space by default); none when it has none.
    private var voiceKey: String? { AskShortcut.stored().voice?.compact }

    /// When Harbor says its answer out loud (VoiceReplyMode). Three chips, not a
    /// menu: the panel is non-activating, so no popup.
    private var voiceRepliesRow: some View {
        NotchSettingsRow("Read answers aloud",
                         help: "Harbor speaks its answer with one of your Mac's voices, chosen in the Voice row below. Ask by voice with the mic"
                            + (voiceKey.map { " or \($0)." } ?? ".")) {
            Text(voiceReplies == .afterVoice ? "When you ask by voice" + (voiceKey.map { " (\($0))" } ?? "")
                 : voiceReplies == .always ? "Every answer" : "Never")
        } control: {
            HStack(spacing: 6) {
                ForEach([VoiceReplyMode.afterVoice, .always, .off], id: \.self) { mode in
                    NotchSettingsChrome.pill(mode == .afterVoice ? "Voice" : mode.title, primary: voiceReplies == mode) {
                        voiceRepliesRaw = mode.rawValue
                        if mode == .off {
                            model.speaker.stop()
                            voicePreview.stop()
                            choosingVoice = false
                        }
                    }
                    .accessibilityLabel(mode.title)
                    .accessibilityAddTraits(voiceReplies == mode ? [.isButton, .isSelected] : .isButton)
                }
            }
        }
    }

    // MARK: Voice

    /// Every voice the list can offer (ReadAloudVoice.listed), novelty voices last.
    private var allListedVoices: [ReadAloudVoice.Candidate] {
        ReadAloudVoice.listed(voices, preferredLanguage: Locale.preferredLanguages.first ?? "en")
    }

    /// What the list shows: the novelty voices only when asked for.
    private var listedVoices: [ReadAloudVoice.Candidate] {
        showNovelty ? allListedVoices : allListedVoices.filter { !$0.isNovelty }
    }

    private var hasNoveltyVoices: Bool { allListedVoices.contains(where: \.isNovelty) }

    /// A saved novelty voice stays visible as chosen when the list opens.
    private func revealChosenNovelty() {
        if allListedVoices.contains(where: { $0.id == voiceChoice && $0.isNovelty }) { showNovelty = true }
    }

    private var voiceLine: String {
        if voiceChoice == ReadAloudVoice.systemChoice { return "Your Mac's system voice" }
        if let saved = listedVoices.first(where: { $0.id == voiceChoice })
            ?? voices.first(where: { $0.id == voiceChoice }) {
            return ReadAloudVoice.shortLabel(saved, among: listedVoices)
        }
        return ReadAloudVoice.automatic(voices).map { "Automatic · \($0.name)" } ?? "Automatic"
    }

    @ViewBuilder private var voiceChoiceRow: some View {
        NotchSettingsRow("Voice", help: "The voice Harbor reads answers with. It stays on this Mac.") {
            Text(voiceLine)
        } control: {
            HStack(spacing: 6) {
                NotchSettingsChrome.pill(voicePreview.speaking ? "Stop" : "Hear it") {
                    if voicePreview.speaking { voicePreview.stop() } else { voicePreview.play(choice: voiceChoice, rate: voiceRate) }
                }
                .accessibilityLabel(voicePreview.speaking ? "Stop the sample" : "Hear this voice")
                NotchSettingsChrome.pill(choosingVoice ? "Close" : "Change") { choosingVoice.toggle() }
                    .accessibilityLabel(choosingVoice ? "Close the voice list" : "Change the voice")
            }
        }
        if choosingVoice { voiceList.revealInPanel("voice-list") }
    }

    private var voiceList: some View {
        VStack(alignment: .leading, spacing: 8) {
            ScrollView(.vertical) {
                LazyVGrid(columns: [GridItem(.adaptive(minimum: 150), spacing: 4)], spacing: 4) {
                    voiceChip(ReadAloudVoice.automatic(voices).map { "Automatic · \($0.name)" } ?? "Automatic", id: "")
                    voiceChip("System voice", id: ReadAloudVoice.systemChoice)
                    ForEach(listedVoices, id: \.id) { voice in
                        voiceChip(ReadAloudVoice.shortLabel(voice, among: listedVoices), id: voice.id,
                                  detail: Self.fullLabel(voice))
                    }
                }
            }
            .frame(height: 104 * Theme.textScale)
            if hasNoveltyVoices { noveltySwitch }
            ViewThatFits(in: .horizontal) {
                HStack(spacing: 10) {
                    voiceDownloadNote
                    Spacer(minLength: 8)
                    voiceDownloadButton
                }
                VStack(alignment: .leading, spacing: 6) {
                    voiceDownloadNote
                    voiceDownloadButton
                }
            }
        }
        .padding(.horizontal, NotchSettingsChrome.inset).padding(.bottom, 11)
    }

    /// The old speech voices (Fred, Zarvox, Bells…): fine to pick, out of the way by default.
    private var noveltySwitch: some View {
        HStack(spacing: 10) {
            Text("Show novelty voices").font(.harbor(.body)).foregroundStyle(Theme.textSecondary)
                .fixedSize(horizontal: false, vertical: true)
            Spacer(minLength: 8)
            Toggle("Show novelty voices", isOn: $showNovelty).toggleStyle(NotchSwitch())
        }
        .frame(minHeight: Theme.iconButtonSize)
        .help("Adds the Mac's older character voices, such as Zarvox and Bells, to the list.")
    }

    private var voiceDownloadNote: some View {
        Text(ReadAloudVoice.onlyBasicVoices(listedVoices)
             ? "These are all basic voices. Natural ones are a free download in System Settings."
             : "More natural voices are a free download in System Settings.")
            .font(.harbor(.footnote)).foregroundStyle(Theme.textSecondary)
            .fixedSize(horizontal: false, vertical: true)
            .frame(minWidth: 150, idealWidth: 150, alignment: .leading)
            .help("System Settings › Accessibility › Spoken Content › System Voice › Manage Voices.")
    }

    private var voiceDownloadButton: some View {
        NotchSettingsChrome.pill("Get voices") {
            if let url = URL(string: ReadAloudVoice.downloadPane) { Permissions.openFix(url) }
        }
        .accessibilityLabel("Get more voices in System Settings")
    }

    /// One voice in the list. A saved voice that is no longer installed shows as
    /// Automatic, which is what speaks. `detail` is the voice's full description.
    private func voiceChip(_ title: String, id: String, detail: String? = nil) -> some View {
        let chosen = voiceChoice == id
            || (id.isEmpty && voiceChoice != ReadAloudVoice.systemChoice && !voices.contains { $0.id == voiceChoice })
        return Button {
            voiceChoice = id
            voicePreview.stop()
        } label: {
            Text(title).lineLimit(1).font(.harbor(.body, weight: chosen ? .semibold : .regular))
                .foregroundStyle(chosen ? Color.black : Theme.textPrimary)
                .frame(maxWidth: .infinity).padding(.vertical, 4).padding(.horizontal, 6)
                .frame(minHeight: Theme.iconButtonSize)
                .background(RoundedRectangle(cornerRadius: 7).fill(chosen ? Theme.textPrimary : Theme.chipFill))
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .help(detail ?? title)
        .accessibilityLabel(detail ?? title)
        .accessibilityAddTraits(chosen ? [.isButton, .isSelected] : .isButton)
    }

    /// Name, quality, gender and region ("Evan · Enhanced · Male · United States"),
    /// for the chip's tooltip and spoken name where the chip shows only the short label.
    private static func fullLabel(_ voice: ReadAloudVoice.Candidate) -> String {
        let code = voice.language.split(whereSeparator: { $0 == "-" || $0 == "_" }).dropFirst().first.map(String.init)
        let region = code.flatMap { Locale.current.localizedString(forRegionCode: $0) } ?? voice.language
        return ([voice.name, voice.qualityLabel, voice.genderLabel].compactMap { $0 } + [region])
            .joined(separator: " · ")
    }

    // MARK: Speaking rate

    /// How fast it reads. Chips, like the rows around it: the panel is
    /// non-activating, and a slider's drag is untested there.
    private var speakingRateRow: some View {
        let multiple = ReadAloudVoice.rateMultiple(voiceRate)
        return NotchSettingsRow("Speaking rate", help: "How fast Harbor reads answers aloud. Hear it with the Voice row's button.") {
            Text(ReadAloudVoice.rateText(multiple))
        } control: {
            ViewThatFits(in: .horizontal) {
                HStack(spacing: 4) { rateChips(ReadAloudVoice.rateChoices, multiple: multiple) }
                VStack(alignment: .leading, spacing: 4) {
                    HStack(spacing: 4) { rateChips(Array(ReadAloudVoice.rateChoices.prefix(3)), multiple: multiple) }
                    HStack(spacing: 4) { rateChips(Array(ReadAloudVoice.rateChoices.dropFirst(3)), multiple: multiple) }
                }
            }
        }
    }

    private func rateChips(_ choices: [Double], multiple: Double) -> some View {
        ForEach(choices, id: \.self) { choice in
            let on = abs(choice - multiple) < 0.001
            NotchSettingsChrome.pill(choice == 1 ? "Normal" : "\(Int((choice * 100).rounded()))%", primary: on) { voiceRate = choice }
                .accessibilityLabel(ReadAloudVoice.rateText(choice))
                .accessibilityAddTraits(on ? [.isButton, .isSelected] : .isButton)
        }
    }
}
