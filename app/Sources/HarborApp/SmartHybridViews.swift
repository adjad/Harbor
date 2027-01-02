import SwiftUI

// Smart Hybrid Mode (optional frontier escape hatch powered by on-device `laya-coreml`
// + `cloud_mask.py`), per-turn provenance pill, and 1-click "Retry with Cloud" consent UI.

/// Formats the live `laya_router_status()` string (`ready` / `warming` / `unavailable` / `not_loaded`)
/// into human-readable copy and tone.
enum LayaRouterDisplay {
    static func label(for status: String) -> String {
        switch status {
        case "ready": return "Privacy router ready"
        case "warming", "loading": return "Privacy router warming…"
        case "unavailable": return "Privacy router unavailable (stays local)"
        default: return "Privacy router on standby"
        }
    }

    static func symbol(for status: String) -> String {
        switch status {
        case "ready": return "checkmark.shield.fill"
        case "warming", "loading": return "hourglass"
        case "unavailable": return "exclamationmark.shield"
        default: return "shield"
        }
    }

    static func tone(for status: String) -> NotchSettingsTone {
        switch status {
        case "ready": return .good
        case "unavailable": return .warn
        default: return .plain
        }
    }
}

/// Top-level Smart Hybrid Mode card for Settings › Models.
/// Local-first (**100% Local**) remains the default; Smart Hybrid is an optional opt-in
/// with 1-field API key entry for OpenRouter, Gemini, OpenAI, or Anthropic.
struct SmartHybridModeCard: View {
    @ObservedObject var settings: SettingsLoader
    let refreshes: Bool
    let openCloudPage: () -> Void
    /// When embedded inside Models' 3-way mode switcher, omit duplicate radio buttons.
    var embedded: Bool = false

    @State private var chosenMode: Mode = .localOnly
    @State private var selectedPresetID: String = "openrouter"
    @State private var apiKeyInput: String = ""
    @State private var showKeyForm = false

    private enum Mode: String, Equatable {
        case localOnly
        case smartHybrid
    }

    private var quickPresets: [CloudProviderPreset] {
        settings.cloudPresets.filter { ["openrouter", "gemini", "openai", "anthropic"].contains($0.id) }
    }

    private var activePreset: CloudProviderPreset {
        quickPresets.first(where: { $0.id == selectedPresetID }) ?? quickPresets[0]
    }

    private var isSmartHybridActive: Bool {
        settings.cloudConnected && settings.superModelEnabled
    }

    private var needsAPIKey: Bool {
        apiKeyInput.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            && (!settings.cloudConnected || settings.cloudPreset != selectedPresetID)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            if embedded {
                if isSmartHybridActive {
                    activeHybridFooter
                } else {
                    quickConnectForm
                }
            } else {
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("Inference mode")
                            .font(.harbor(.reading, weight: .medium))
                            .foregroundStyle(Theme.textPrimary)
                        Text("Local-first by default. Optionally enable Smart Hybrid for complex coding or research.")
                            .font(.harbor(.footnote))
                            .foregroundStyle(Theme.textSecondary)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    Spacer(minLength: 8)
                    if isSmartHybridActive {
                        NotchSettingsChrome.status(
                            LayaRouterDisplay.label(for: settings.superModelRouterStatus),
                            symbol: LayaRouterDisplay.symbol(for: settings.superModelRouterStatus),
                            tone: LayaRouterDisplay.tone(for: settings.superModelRouterStatus))
                    } else {
                        NotchSettingsChrome.status("100% Local", symbol: "lock.fill", tone: .good)
                    }
                }
                .padding(.horizontal, NotchSettingsChrome.inset)
                .padding(.vertical, 11)

                NotchSettingsChrome.hairline

                modeOption(
                    mode: .localOnly,
                    title: "100% Local (Default)",
                    detail: "Everything runs on-device via Gemma. Nothing ever leaves this Mac.",
                    selected: chosenMode == .localOnly
                ) {
                    chosenMode = .localOnly
                    showKeyForm = false
                    if isSmartHybridActive && refreshes {
                        settings.disableSmartHybridKeepLocal()
                    }
                }

                NotchSettingsChrome.hairline

                modeOption(
                    mode: .smartHybrid,
                    title: "Smart Hybrid (Recommended if you have an API key)",
                    detail: "Personal and private questions stay strictly on-device via Harbor's local privacy gate. Complex general, coding, and research prompts route to your chosen cloud model with automatic PII masking.",
                    selected: chosenMode == .smartHybrid
                ) {
                    chosenMode = .smartHybrid
                    showKeyForm = true
                }

                if chosenMode == .smartHybrid && (showKeyForm || !isSmartHybridActive) {
                    NotchSettingsChrome.hairline
                    quickConnectForm
                } else if isSmartHybridActive {
                    NotchSettingsChrome.hairline
                    activeHybridFooter
                }
            }
        }
        .onAppear { syncFromSettings() }
        .onChange(of: settings.superModelEnabled) { _, _ in syncFromSettings() }
        .onChange(of: settings.cloudConnected) { _, _ in syncFromSettings() }
    }

    private func syncFromSettings() {
        chosenMode = isSmartHybridActive ? .smartHybrid : .localOnly
        if quickPresets.contains(where: { $0.id == settings.cloudPreset }) {
            selectedPresetID = settings.cloudPreset
        }
    }

    private func modeOption(mode: Mode, title: String, detail: String, selected: Bool,
                            action: @escaping () -> Void) -> some View {
        Button(action: action) {
            HStack(alignment: .top, spacing: 10) {
                Image(systemName: selected ? "largecircle.fill.circle" : "circle")
                    .font(.harbor(size: 14, weight: .medium))
                    .foregroundStyle(selected ? Theme.accent : Theme.textMuted)
                    .padding(.top, 2)
                    .accessibilityHidden(true)
                VStack(alignment: .leading, spacing: 2) {
                    Text(title)
                        .font(.harbor(.body, weight: .medium))
                        .foregroundStyle(Theme.textPrimary)
                    Text(detail)
                        .font(.harbor(.footnote))
                        .foregroundStyle(Theme.textSecondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
                Spacer(minLength: 4)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal, NotchSettingsChrome.inset)
            .padding(.vertical, 10)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityAddTraits(selected ? [.isButton, .isSelected] : .isButton)
    }

    private var quickConnectForm: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 6) {
                ForEach(quickPresets) { preset in
                    NotchSettingsChrome.choice(preset.label, chosen: selectedPresetID == preset.id) {
                        selectedPresetID = preset.id
                    }
                }
            }
            HStack(spacing: 8) {
                NotchSettingsChrome.field(
                    settings.cloudConnected && settings.cloudPreset == selectedPresetID
                        ? "Saved in Keychain (paste to replace)"
                        : "Paste \(activePreset.label) API key (stored in Keychain)",
                    text: $apiKeyInput,
                    label: "\(activePreset.label) API key",
                    secure: true
                )
                if settings.cloudSaving { NotchSettingsChrome.spinner }
                NotchSettingsChrome.pill("Enable Smart Hybrid", primary: true) {
                    guard refreshes else { return }
                    settings.connectSmartHybrid(presetID: selectedPresetID, apiKey: apiKeyInput)
                    apiKeyInput = ""
                }
                .disabled(!refreshes || settings.cloudSaving || settings.cloudStateUnknown || needsAPIKey)
            }
            HStack(spacing: 8) {
                Text("Default model: \(activePreset.defaultModelID) · \(LayaRouterDisplay.label(for: settings.superModelRouterStatus))")
                    .font(.harbor(.caption))
                    .foregroundStyle(Theme.textMuted)
                    .lineLimit(1)
                Spacer(minLength: 6)
                Button("Advanced Cloud settings…") { openCloudPage() }
                    .buttonStyle(.plain)
                    .font(.harbor(.caption, weight: .medium))
                    .foregroundStyle(Theme.textSecondary)
            }
            if !settings.cloudStatus.isEmpty && settings.cloudStatus != "Local models only"
                && !settings.cloudStatus.hasPrefix("Checking") {
                Text(settings.cloudStatus)
                    .font(.harbor(.footnote))
                    .foregroundStyle(Theme.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .padding(.horizontal, NotchSettingsChrome.inset)
        .padding(.vertical, 10)
    }

    private var activeHybridFooter: some View {
        HStack(spacing: 8) {
            Text("\(activePreset.label) · \(settings.cloudModelID.isEmpty ? activePreset.defaultModelID : settings.cloudModelID)")
                .font(.harbor(.footnote, design: .monospaced))
                .foregroundStyle(Theme.textSecondary)
                .lineLimit(1)
            Spacer(minLength: 8)
            NotchSettingsChrome.pill("Change key / model") { openCloudPage() }
        }
        .padding(.horizontal, NotchSettingsChrome.inset)
        .padding(.vertical, 9)
    }
}

/// Optional, skippable Smart Hybrid card for Onboarding (Welcome step) and Setup Guide.
/// Default stays 100% Local; users can skip outright or paste 1 API key in place.
struct OnboardingSmartHybridCard: View {
    @StateObject private var settings = SettingsLoader()
    var refreshes: Bool = true
    var palette: ThemePalette? = nil

    @State private var expanded = false
    @State private var selectedPresetID = "openrouter"
    @State private var apiKeyInput = ""

    private var quickPresets: [CloudProviderPreset] {
        settings.cloudPresets.filter { ["openrouter", "gemini", "openai", "anthropic"].contains($0.id) }
    }

    private var activePreset: CloudProviderPreset {
        quickPresets.first(where: { $0.id == selectedPresetID }) ?? quickPresets[0]
    }

    private var textPrimary: Color { palette?.textPrimary ?? Theme.textPrimary }
    private var textSecondary: Color { palette?.textSecondary ?? Theme.textSecondary }
    private var textMuted: Color { palette?.textMuted ?? Theme.textMuted }
    private var hairline: Color { palette?.hairline ?? Theme.hairline }
    private var fill: Color { palette?.cardFill ?? OnboardingPalette.cardFill }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .top, spacing: 12) {
                Image(systemName: settings.superModelEnabled && settings.cloudConnected ? "sparkles" : "lock.shield")
                    .font(.system(size: 16, weight: .medium))
                    .foregroundStyle(OnboardingPalette.mint)
                    .frame(width: 34, height: 34)
                    .background(RoundedRectangle(cornerRadius: 9).fill(OnboardingPalette.tileFill))
                    .accessibilityHidden(true)

                VStack(alignment: .leading, spacing: 3) {
                    HStack(spacing: 8) {
                        Text("Smart Hybrid Mode")
                            .font(.system(size: 14, weight: .semibold))
                            .foregroundStyle(textPrimary)
                        OnboardingPill(text: settings.superModelEnabled && settings.cloudConnected ? "Enabled" : "Optional")
                    }
                    Text("Harbor runs 100% locally by default. Optionally add an OpenRouter, Gemini, OpenAI, or Anthropic key to route complex general/coding prompts to the cloud while keeping personal data strictly on-device.")
                        .font(.system(size: 12.5))
                        .foregroundStyle(textSecondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
                Spacer(minLength: 8)
                if !(settings.superModelEnabled && settings.cloudConnected) {
                    Button(expanded ? "Skip · Stay 100% Local" : "Add API key") {
                        expanded.toggle()
                    }
                    .buttonStyle(FirstRunButtonStyle())
                } else {
                    Button("Switch to 100% Local") {
                        guard refreshes else { return }
                        settings.disableSmartHybridKeepLocal()
                    }
                    .buttonStyle(FirstRunButtonStyle())
                }
            }

            if expanded && !(settings.superModelEnabled && settings.cloudConnected) {
                VStack(alignment: .leading, spacing: 8) {
                    HStack(spacing: 6) {
                        ForEach(quickPresets) { preset in
                            Button(preset.label) { selectedPresetID = preset.id }
                                .buttonStyle(FirstRunButtonStyle(primary: selectedPresetID == preset.id))
                        }
                    }
                    HStack(spacing: 8) {
                        SecureField("Paste \(activePreset.label) API key (stored in macOS Keychain)", text: $apiKeyInput)
                            .textFieldStyle(.plain)
                            .font(.system(size: 12.5))
                            .foregroundStyle(textPrimary)
                            .padding(.horizontal, 10).padding(.vertical, 6)
                            .background(RoundedRectangle(cornerRadius: 8).fill(Color.white.opacity(0.06)))
                            .overlay(RoundedRectangle(cornerRadius: 8).stroke(Theme.chipStroke, lineWidth: 1))
                        if settings.cloudSaving { ProgressView().controlSize(.small) }
                        Button("Enable") {
                            guard refreshes else { return }
                            settings.connectSmartHybrid(presetID: selectedPresetID, apiKey: apiKeyInput)
                            apiKeyInput = ""
                        }
                        .buttonStyle(FirstRunButtonStyle(primary: true))
                        .disabled(!refreshes || settings.cloudSaving
                                  || apiKeyInput.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                    }
                    Text("Model: \(activePreset.defaultModelID) · \(LayaRouterDisplay.label(for: settings.superModelRouterStatus)) · Automatic PII masking enabled")
                        .font(.system(size: 11.5))
                        .foregroundStyle(textMuted)
                }
                .padding(.top, 2)
            }

            if !settings.cloudStatus.isEmpty && settings.cloudStatus != "Local models only"
                && !settings.cloudStatus.hasPrefix("Checking") {
                Text(settings.cloudStatus)
                    .font(.system(size: 11.5))
                    .foregroundStyle(textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 12)
        .background(RoundedRectangle(cornerRadius: 12).fill(fill))
        .overlay(RoundedRectangle(cornerRadius: 12).stroke(hairline))
        .task {
            guard refreshes else { return }
            await settings.refreshCloud()
        }
    }
}

/// Subtle per-turn provenance badge rendered on finished Notch Ask replies:
/// e.g. `Local · Gemma` vs `Cloud · claude-sonnet (3 items masked)`.
struct TurnProvenancePill: View {
    let route: String
    let model: String
    let maskedEntitiesCount: Int
    let providerLabel: String
    let layaReason: String

    private var isCloud: Bool { route == "cloud" }

    private var shortModel: String {
        let abbrev = OverlayModel.abbrev(model)
        return abbrev.isEmpty ? (isCloud ? providerLabel : "Gemma") : abbrev
    }

    private var labelText: String {
        if isCloud {
            let masked = maskedEntitiesCount > 0
                ? " (\(maskedEntitiesCount) item\(maskedEntitiesCount == 1 ? "" : "s") masked)"
                : ""
            return "Cloud · \(shortModel)\(masked)"
        }
        return "Local · \(shortModel)"
    }

    private var helpText: String {
        var parts: [String] = [isCloud ? "Answered by \(providerLabel.isEmpty ? "Cloud" : providerLabel)" : "Answered on this Mac"]
        if maskedEntitiesCount > 0 {
            parts.append("\(maskedEntitiesCount) personal identifier\(maskedEntitiesCount == 1 ? "" : "s") masked before sending")
        }
        if !layaReason.isEmpty {
            parts.append(layaReason)
        }
        return parts.joined(separator: " · ")
    }

    var body: some View {
        HStack(spacing: 4) {
            Image(systemName: isCloud ? "cloud" : "lock.fill")
                .font(.harbor(size: 9.5, weight: .medium))
                .accessibilityHidden(true)
            Text(labelText)
                .font(.harbor(.caption, weight: .medium))
                .lineLimit(1)
        }
        .foregroundStyle(isCloud ? Theme.accent : Theme.textMuted)
        .padding(.horizontal, 7)
        .padding(.vertical, 2)
        .background(Capsule().fill(isCloud ? Theme.accent.opacity(0.12) : Color.white.opacity(0.05)))
        .overlay(Capsule().stroke(isCloud ? Theme.accent.opacity(0.28) : Theme.hairline, lineWidth: 1))
        .help(helpText)
        .accessibilityLabel(labelText)
    }
}

/// Inline consent preview card shown when a user taps "Retry with Cloud" on a local reply.
/// Always shows the exact PII-masked prompt that will leave the Mac, and highlights a clear
/// warning whenever `laya-coreml` flagged the prompt as private/personal.
struct CloudRetryConsentCard: View {
    let preview: HarborClient.CloudMaskPreview?
    let loading: Bool
    let onConfirm: () -> Void
    let onCancel: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 6) {
                Image(systemName: preview?.flaggedPrivate == true ? "exclamationmark.shield.fill" : "cloud")
                    .font(.harbor(size: 12, weight: .semibold))
                    .foregroundStyle(preview?.flaggedPrivate == true ? Theme.warn : Theme.accent)
                    .accessibilityHidden(true)
                Text(preview?.flaggedPrivate == true
                     ? "Harbor kept this private — review before sending to cloud"
                     : "Review what will be sent to \(preview?.providerLabel ?? "Cloud")")
                    .font(.harbor(.footnote, weight: .semibold))
                    .foregroundStyle(Theme.textPrimary)
            }

            if loading {
                HStack(spacing: 6) {
                    ProgressView().controlSize(.small)
                    Text("Preparing PII-masked preview locally…")
                        .font(.harbor(.footnote))
                        .foregroundStyle(Theme.textSecondary)
                }
            } else if let preview {
                if preview.flaggedPrivate {
                    Text(preview.layaReason.isEmpty
                         ? "The on-device privacy router flagged this turn as potentially personal or private. Local tools and chat history will NOT be sent."
                         : "Privacy check: \(preview.layaReason). Local tools and chat history will NOT be sent.")
                        .font(.harbor(.footnote))
                        .foregroundStyle(Theme.warn)
                        .fixedSize(horizontal: false, vertical: true)
                } else {
                    Text("Only this prompt (no chat history, local memory, or Mac tools) will be sent to \(preview.providerLabel)\(preview.modelID.isEmpty ? "" : " (\(OverlayModel.abbrev(preview.modelID)))").")
                        .font(.harbor(.footnote))
                        .foregroundStyle(Theme.textSecondary)
                        .fixedSize(horizontal: false, vertical: true)
                }

                VStack(alignment: .leading, spacing: 3) {
                    Text(preview.maskedEntitiesCount > 0
                         ? "Masked prompt (\(preview.maskedEntitiesCount) item\(preview.maskedEntitiesCount == 1 ? "" : "s") automatically masked):"
                         : "Prompt to send (no emails/phones/names detected to mask):")
                        .font(.harbor(.caption, weight: .medium))
                        .foregroundStyle(Theme.textMuted)
                    Text(preview.maskedPrompt)
                        .font(.harbor(.footnote, design: .monospaced))
                        .foregroundStyle(Theme.textPrimary)
                        .textSelection(.enabled)
                        .fixedSize(horizontal: false, vertical: true)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(7)
                        .background(RoundedRectangle(cornerRadius: 6).fill(Color.black.opacity(0.22)))
                }

                HStack(spacing: 8) {
                    Spacer(minLength: 4)
                    Button("Keep Local", action: onCancel)
                        .buttonStyle(.plain)
                        .font(.harbor(.footnote, weight: .medium))
                        .foregroundStyle(Theme.textSecondary)
                        .padding(.horizontal, 10).padding(.vertical, 5)
                        .background(Capsule().fill(Theme.chipFill))
                        .overlay(Capsule().stroke(Theme.chipStroke, lineWidth: 1))
                    Button("Send to Cloud", action: onConfirm)
                        .buttonStyle(.plain)
                        .font(.harbor(.footnote, weight: .semibold))
                        .foregroundStyle(Color.black)
                        .padding(.horizontal, 11).padding(.vertical, 5)
                        .background(Capsule().fill(preview.flaggedPrivate ? Theme.warn : Theme.accent))
                }
            }
        }
        .padding(10)
        .background(RoundedRectangle(cornerRadius: 10).fill(Color.white.opacity(0.05)))
        .overlay(RoundedRectangle(cornerRadius: 10).stroke(
            preview?.flaggedPrivate == true ? Theme.warn.opacity(0.45) : Theme.hairline, lineWidth: 1))
    }
}
