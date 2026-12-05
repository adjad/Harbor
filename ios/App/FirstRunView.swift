import SwiftUI

/// Shown once on a fresh install: the three places Harbor can run, one line each, so nobody
/// starts in a mode this iPhone can't use. Picking one opens Settings if it still needs setting up.
struct FirstRunView: View {
    var onChoose: (EngineKind) -> Void

    private var pinned: PinnedModel { .gemma4E2B }
    private var onDeviceAvailable: Bool {
        OnDeviceModel.isSupportedHere && pinned.kind.fits(physicalMemory: OnDeviceModel.physicalMemory)
    }
    private var onDeviceDetail: String {
        if !OnDeviceModel.isSupportedHere { return OnDeviceError.unsupported.localizedDescription }
        guard onDeviceAvailable else {
            return "Needs an iPhone with \(pinned.kind.minimumMemoryName) of memory (iPhone 15 Pro or later). This one has less."
        }
        return "Private: chats never leave the phone. Needs a one-time \(OnDeviceModel.format(pinned.totalBytes)) download over Wi-Fi."
    }

    var body: some View {
        ZStack {
            AuroraBackground()
            ScrollView {
                VStack(spacing: 18) {
                    BreathingOrb(active: false, diameter: 96)
                    Text("Where should Harbor run?")
                        .font(.title2.weight(.semibold))
                    Text("You can switch any time from the top of the chat.")
                        .font(.footnote)
                        .foregroundStyle(.white.opacity(0.7))
                    VStack(spacing: 12) {
                        choice(.onDevice, title: "On this iPhone", detail: onDeviceDetail, available: onDeviceAvailable)
                        choice(.cloud, title: "Cloud",
                               detail: "Uses your own API key from OpenRouter, OpenAI or another provider. Your messages go to that provider.",
                               available: true)
                        choice(.mac, title: "Your Mac",
                               detail: "Uses Harbor on your Mac, with your mail, calendar and tools. Needs Harbor running on your Mac and Tailscale on both devices.",
                               available: true)
                    }
                    .padding(.top, 6)
                }
                .padding(.horizontal, 24)
                .padding(.vertical, 40)
            }
        }
        .preferredColorScheme(.dark)
    }

    private func choice(_ kind: EngineKind, title: String, detail: String, available: Bool) -> some View {
        Button { onChoose(kind) } label: {
            HStack(alignment: .top, spacing: 14) {
                Image(systemName: kind.symbol)
                    .font(.title3)
                    .foregroundStyle(Theme.teal)
                    .frame(width: 28)
                VStack(alignment: .leading, spacing: 4) {
                    HStack(spacing: 8) {
                        Text(title).font(.headline)
                        if available, kind == AppModel.firstRunEngine {
                            Text("Suggested")
                                .font(.caption2.weight(.semibold))
                                .padding(.horizontal, 7)
                                .padding(.vertical, 2)
                                .background(Theme.teal.opacity(0.25), in: Capsule())
                        }
                    }
                    Text(detail)
                        .font(.footnote)
                        .foregroundStyle(.white.opacity(0.75))
                        .multilineTextAlignment(.leading)
                        .fixedSize(horizontal: false, vertical: true)
                }
                Spacer(minLength: 0)
            }
            .padding(16)
            .frame(maxWidth: .infinity, alignment: .leading)
            .glassCard(cornerRadius: 18)
            .opacity(available ? 1 : 0.55)
        }
        .buttonStyle(.plain)
        .disabled(!available)
    }
}
