import SwiftUI

/// Which half of a section a view draws: what the section leads with, or what
/// waits under Advanced.
enum NotchSettingsPart { case main, more }

/// Power and memory: how hard Harbor works while you're away (Models leads with
/// it), and which models stay loaded (under Advanced).
struct NotchSettingsPower: View {
    @ObservedObject var model: OverlayModel
    @ObservedObject var settings: SettingsLoader
    /// Off only in the render fixtures, which never contact the service.
    let refreshes: Bool
    let part: NotchSettingsPart

    init(model: OverlayModel, settings: SettingsLoader, refreshes: Bool, preset: NotchSettingsPreset,
         part: NotchSettingsPart) {
        self.model = model
        self.settings = settings
        self.refreshes = refreshes
        self.part = part
    }

    /// The idle timer's range and step, as the service accepts them.
    private static let idleRange: ClosedRange<Double> = 0...120
    private static let idleStep: Double = 5

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            switch part {
            case .main:
                NotchSettingsChrome.card {
                    saveWhenAwayRow
                    NotchSettingsChrome.hairline
                    saveMemoryRow
                }
            case .more:
                NotchSettingsChrome.card {
                    idleUnloadRow
                    NotchSettingsChrome.hairline
                    memoryRow
                }
            }
        }
        .task {
            // Only Model memory reads what is loaded.
            guard refreshes, part == .more else { return }
            await model.refreshModelMemory()
        }
        // A reply or a brief may have loaded a model while this is open.
        .onChange(of: model.conversationSettled) { _, settled in
            if settled, refreshes, part == .more { Task { await model.refreshModelMemory() } }
        }
        .onChange(of: model.briefComposing) { _, composing in
            if !composing, refreshes, part == .more { Task { await model.refreshModelMemory() } }
        }
    }

    // MARK: Rows

    private var saveWhenAwayRow: some View {
        NotchSettingsRow("Save power", help: QuickSettingsText.saveWhenAwayHelp) {
            Text(QuickSettingsText.saveWhenAway(on: settings.saveWhenAway, pending: settings.saveWhenAwayPending,
                                                applies: settings.saveWhenAwayApplies))
        } control: {
            if settings.saveWhenAway != nil {
                Toggle("Save power", isOn: Binding(get: { settings.saveWhenAway == true },
                                                       set: { settings.setSaveWhenAway($0) }))
                    .toggleStyle(NotchSwitch())
                    .disabled(settings.saveWhenAwayPending)
            } else {
                NotchSettingsChrome.pill("Check") { Task { await settings.refreshSaveWhenAway() } }
                    .disabled(settings.saveWhenAwayPending)
            }
        }
    }

    private var saveMemoryRow: some View {
        NotchSettingsRow("Save memory", help: QuickSettingsText.saveMemoryHelp(detail: settings.saveMemoryDetail)) {
            Text(QuickSettingsText.saveMemory(on: settings.saveMemory, pending: settings.saveMemoryPending,
                                              detail: settings.saveMemoryDetail))
        } control: {
            if settings.saveMemory != nil {
                Toggle("Save memory", isOn: Binding(get: { settings.saveMemory == true },
                                                        set: { settings.setSaveMemory($0) }))
                    .toggleStyle(NotchSwitch())
                    .disabled(settings.saveMemoryPending)
            } else {
                NotchSettingsChrome.pill("Check") { Task { await settings.refreshSaveMemory() } }
                    .disabled(settings.saveMemoryPending)
            }
        }
    }

    /// The timer for Harbor's other models; the chat model follows Save memory.
    /// A change that didn't save is put back and said under the row.
    @ViewBuilder private var idleUnloadRow: some View {
        let minutes = settings.idleMinutes
        NotchSettingsRow("Auto-unload idle models", help: QuickSettingsText.idleUnload(minutes: minutes),
                         detailLines: nil) {
            Text(QuickSettingsText.idleUnload(minutes: minutes))
        } control: {
            NotchSettingsChrome.stepper(
                minutes <= 0 ? "Off" : "\(Int(minutes))m",
                label: "Auto-unload idle models",
                decrease: minutes > Self.idleRange.lowerBound
                    ? { settings.setIdleMinutes(max(Self.idleRange.lowerBound, minutes - Self.idleStep)) } : nil,
                increase: minutes < Self.idleRange.upperBound
                    ? { settings.setIdleMinutes(min(Self.idleRange.upperBound, minutes + Self.idleStep)) } : nil)
        }
        if let problem = settings.idleSaveProblem {
            NotchSettingsChrome.note(problem, tone: .warn)
        }
    }

    private var memoryRow: some View {
        let line = QuickSettingsText.memory(model.modelMemory, physicalBytes: ProcessInfo.processInfo.physicalMemory)
        return NotchSettingsRow("Model memory", help: model.modelMemory?.models.map(\.id).joined(separator: ", ")
                                ?? "Unload models now. Harbor reloads them on the next ask.") {
            Text(line.text)
        } control: {
            HStack(spacing: 10) {
                if let fraction = line.fraction {
                    NotchSettingsChrome.progress(fraction)
                }
                NotchSettingsChrome.pill(model.freeingMemory ? "Unloading…" : "Unload") { model.freeUpMemory() }
                    .disabled(model.freeingMemory || !model.conversationSettled || model.briefComposing
                              || model.modelMemory?.models.isEmpty == true)
                    .help(model.conversationSettled ? "Unload models now" : "Available when Harbor finishes answering")
            }
        }
    }
}
