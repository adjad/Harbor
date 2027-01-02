import AppKit
import SwiftUI

/// Floating, non-activating utility panel that stays visible next to System Settings ›
/// Privacy & Security › Files & Folders on macOS 27.4+ so users never have to hunt for
/// hidden `~/Library` folders or manually copy/paste paths with ⌘⇧G.
///
/// Each relevant folder (Messages, Mail, Notes, or WhatsApp) can be:
///   1. Dragged directly from the helper card into System Settings' `+` file picker
///      (jumping macOS straight to that hidden folder inside `~/Library`),
///   2. Revealed in Finder with one click (opening `~/Library` with the folder selected), or
///   3. Copied as a fully expanded absolute path (`/Users/.../Library/...`) as a fallback.
@MainActor
final class ProtectedFolderHelperController: NSObject, NSWindowDelegate {
    static let shared = ProtectedFolderHelperController()

    private var panel: NSPanel?
    private var model = ProtectedFolderHelperModel()
    private var isMonitoringProbe = false

    /// Opens (or updates) the floating helper beside System Settings.
    /// No-op in NotchQA fixture renders so headless renders never open windows.
    func show(targets: [ProtectedFolderTarget]? = nil) {
        #if HARBOR_NOTCH_QA
        return
        #else
        if let targets, !targets.isEmpty {
            model.explicitTargets = targets
        } else {
            model.explicitTargets = nil
        }
        model.copiedTargetID = nil
        model.revealedTargetID = nil

        if let existing = panel {
            resizePanel(existing)
            positionBesideSettings(existing)
            existing.orderFrontRegardless()
            startMonitoringIfNeeded()
            Task { await AccessProbeMonitor.shared.refresh() }
            return
        }

        let content = ProtectedFolderHelperView(
            model: model,
            onReveal: { [weak self] target in self?.revealInFinder(target) },
            onRevealAll: { [weak self] list in self?.revealAllInFinder(list) },
            onCopyPath: { [weak self] target in self?.copyFullPath(target) },
            onOpenSettings: { Permissions.openSettingsPaneOnly(Permissions.fullDiskAccessPane) },
            onClose: { [weak self] in self?.close() }
        )

        let host = NSHostingController(rootView: content)
        let panel = NSPanel(
            contentRect: NSRect(x: 0, y: 0, width: 380, height: 390),
            styleMask: [.titled, .closable, .miniaturizable, .utilityWindow, .nonactivatingPanel, .fullSizeContentView],
            backing: .buffered,
            defer: false
        )
        panel.title = "Add Folders for Harbor"
        panel.titleVisibility = .hidden
        panel.titlebarAppearsTransparent = true
        panel.isFloatingPanel = true
        panel.level = .floating
        panel.becomesKeyOnlyIfNeeded = true
        panel.hidesOnDeactivate = false
        // Keep false so dragging a folder card triggers SwiftUI .onDrag instead of dragging the window.
        panel.isMovableByWindowBackground = false
        panel.isReleasedWhenClosed = false
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        panel.backgroundColor = .clear
        panel.isOpaque = false
        panel.hasShadow = true
        panel.contentViewController = host
        panel.delegate = self

        resizePanel(panel)
        positionBesideSettings(panel)

        self.panel = panel
        panel.orderFrontRegardless()
        startMonitoringIfNeeded()
        Task { await AccessProbeMonitor.shared.refresh() }
        #endif
    }

    /// Opens the helper automatically when System Settings › Files & Folders opens on
    /// macOS 27.4+ and at least one Apple data store is still unreadable.
    func showIfNeeded() {
        #if HARBOR_NOTCH_QA
        return
        #else
        guard PrivacyNames.usesFilesAndFolders else { return }
        guard AccessProbeMonitor.shared.state != .on else { return }
        show(targets: nil)
        #endif
    }

    func close() {
        panel?.orderOut(nil)
        stopMonitoringIfNeeded()
    }

    func windowWillClose(_ notification: Notification) {
        stopMonitoringIfNeeded()
    }

    func revealInFinder(_ target: ProtectedFolderTarget) {
        let url = target.revealURL()
        NSWorkspace.shared.activateFileViewerSelecting([url])
        model.revealedTargetID = target.id
    }

    func revealAllInFinder(_ targets: [ProtectedFolderTarget]) {
        // Prefer exact existing folders so Finder doesn't open bare `~` or `~/Library`.
        let exact = targets.compactMap { $0.draggableURL() }
        let urls = exact.isEmpty ? targets.prefix(1).map { $0.revealURL() } : exact
        guard !urls.isEmpty else { return }
        NSWorkspace.shared.activateFileViewerSelecting(urls)
        model.revealedTargetID = targets.first?.id
    }

    private func resizePanel(_ window: NSPanel) {
        guard let host = window.contentViewController as? NSHostingController<ProtectedFolderHelperView> else { return }
        let fitting = host.sizeThatFits(in: CGSize(width: 380, height: 640))
        window.setContentSize(NSSize(width: 380, height: max(260, min(fitting.height, 560))))
    }

    func copyFullPath(_ target: ProtectedFolderTarget) {
        let fullPath = target.expandedPath()
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(fullPath, forType: .string)
        model.copiedTargetID = target.id
    }

    private func startMonitoringIfNeeded() {
        guard !isMonitoringProbe else { return }
        isMonitoringProbe = true
        AccessProbeMonitor.shared.pageOpened()
    }

    private func stopMonitoringIfNeeded() {
        guard isMonitoringProbe else { return }
        isMonitoringProbe = false
        AccessProbeMonitor.shared.pageClosed()
    }

    /// Places the helper neatly along the right edge of the active screen so it sits
    /// beside System Settings instead of covering its center sheet.
    private func positionBesideSettings(_ window: NSWindow) {
        let screen = NSScreen.main ?? NSScreen.screens.first
        guard let visible = screen?.visibleFrame else { return }
        let size = window.frame.size
        let margin: CGFloat = 24
        let x = max(visible.minX + margin, visible.maxX - size.width - margin)
        let y = min(visible.maxY - size.height - 40, max(visible.minY + margin, visible.midY - size.height / 2 + 40))
        window.setFrameOrigin(NSPoint(x: x, y: y))
    }
}

@MainActor
final class ProtectedFolderHelperModel: ObservableObject {
    @Published var explicitTargets: [ProtectedFolderTarget]?
    @Published var copiedTargetID: String?
    @Published var revealedTargetID: String?
}

/// Content of the floating "Add Folders for Harbor" helper panel.
struct ProtectedFolderHelperView: View {
    @ObservedObject var model: ProtectedFolderHelperModel
    @ObservedObject private var probe = AccessProbeMonitor.shared
    let onReveal: (ProtectedFolderTarget) -> Void
    let onRevealAll: ([ProtectedFolderTarget]) -> Void
    let onCopyPath: (ProtectedFolderTarget) -> Void
    let onOpenSettings: () -> Void
    let onClose: () -> Void

    private var targets: [ProtectedFolderTarget] {
        if let explicit = model.explicitTargets, !explicit.isEmpty {
            return explicit
        }
        return ProtectedFolderTarget.targets(forReading: probe.reading)
    }

    private var storeTargets: [AccessProbe.Store] {
        targets.compactMap(\.store)
    }

    private var allowedCount: Int {
        storeTargets.filter { probe.reading.outcomes[$0] == .readable }.count
    }

    private var allStoresAllowed: Bool {
        !storeTargets.isEmpty && allowedCount == storeTargets.count
    }

    private var remainingTargets: [ProtectedFolderTarget] {
        targets.filter { target in
            guard let store = target.store else { return true }
            return probe.reading.outcomes[store] != .readable
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            header
            stepsCard
            VStack(spacing: 8) {
                ForEach(targets) { target in
                    folderRow(target)
                }
            }
            if allStoresAllowed {
                allDoneBanner
            }
            footer
        }
        .padding(16)
        .frame(width: 380, alignment: .leading)
        .background(
            RoundedRectangle(cornerRadius: 14, style: .continuous)
                .fill(Color(nsColor: .windowBackgroundColor))
        )
        .overlay(
            RoundedRectangle(cornerRadius: 14, style: .continuous)
                .stroke(Color.primary.opacity(0.12), lineWidth: 1)
        )
    }

    private var header: some View {
        HStack(spacing: 10) {
            Image(systemName: "folder.badge.plus")
                .font(.system(size: 18, weight: .semibold))
                .foregroundStyle(Color(nsColor: HarborInk.rgb(HarborInk.teal.dark)))
                .frame(width: 30, height: 30)
                .background(
                    RoundedRectangle(cornerRadius: 8, style: .continuous)
                        .fill(Color(nsColor: HarborInk.rgb(HarborInk.teal.dark, 0.14)))
                )
            VStack(alignment: .leading, spacing: 2) {
                Text("Add Folders for Harbor")
                    .font(.system(size: 14, weight: .semibold))
                    .foregroundStyle(.primary)
                if !storeTargets.isEmpty {
                    Text(allStoresAllowed
                         ? "All selected folders are readable"
                         : "\(allowedCount) of \(storeTargets.count) added — updates automatically")
                        .font(.system(size: 11.5))
                        .foregroundStyle(allStoresAllowed ? Color(nsColor: HarborInk.rgb(HarborInk.ok.dark)) : .secondary)
                } else {
                    Text("Drag into System Settings or open in Finder")
                        .font(.system(size: 11.5))
                        .foregroundStyle(.secondary)
                }
            }
            Spacer()
            Button {
                onClose()
            } label: {
                Image(systemName: "xmark")
                    .font(.system(size: 11, weight: .semibold))
                    .foregroundStyle(.secondary)
                    .frame(width: 22, height: 22)
                    .background(Circle().fill(Color.primary.opacity(0.08)))
            }
            .buttonStyle(.plain)
            .help("Close folder helper")
            .accessibilityLabel("Close folder helper")
        }
    }

    private var stepsCard: some View {
        VStack(alignment: .leading, spacing: 5) {
            stepLine(number: "1", text: "In System Settings › Files & Folders, click Harbor (ⓘ) › +")
            stepLine(number: "2", text: "Drag any folder card below straight into the file picker, or click Show in Finder.")
        }
        .padding(10)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .fill(Color.primary.opacity(0.045))
        )
    }

    private func stepLine(number: String, text: String) -> some View {
        HStack(alignment: .top, spacing: 7) {
            Text(number)
                .font(.system(size: 10.5, weight: .bold))
                .foregroundStyle(.secondary)
                .frame(width: 16, height: 16)
                .background(Circle().fill(Color.primary.opacity(0.1)))
            Text(text)
                .font(.system(size: 11.5))
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    private func folderRow(_ target: ProtectedFolderTarget) -> some View {
        let allowed = target.store.map { probe.reading.outcomes[$0] == .readable } ?? false
        let copied = model.copiedTargetID == target.id
        let revealed = model.revealedTargetID == target.id
        let dragURL = allowed ? nil : target.draggableURL()
        let canDrag = dragURL != nil

        let card = HStack(spacing: 10) {
            if canDrag {
                Image(systemName: "line.3.horizontal")
                    .font(.system(size: 11, weight: .medium))
                    .foregroundStyle(.tertiary)
                    .help("Drag this card into System Settings' + file picker")
            }

            Image(systemName: allowed ? "checkmark.circle.fill" : target.symbol)
                .font(.system(size: 15, weight: .medium))
                .foregroundStyle(allowed
                                 ? Color(nsColor: HarborInk.rgb(HarborInk.ok.dark))
                                 : Color(nsColor: HarborInk.rgb(HarborInk.blue.dark)))
                .frame(width: 24)

            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 5) {
                    Text(target.label)
                        .font(.system(size: 13, weight: .semibold))
                        .foregroundStyle(.primary)
                    if canDrag {
                        Text("Drag me")
                            .font(.system(size: 9.5, weight: .medium))
                            .foregroundStyle(.secondary)
                            .padding(.horizontal, 5)
                            .padding(.vertical, 1.5)
                            .background(Capsule().fill(Color.primary.opacity(0.08)))
                    }
                }
                Text(allowed ? "Allowed — Harbor can read \(target.label)"
                     : canDrag ? target.purpose : "Folder not created yet on this Mac")
                    .font(.system(size: 11))
                    .foregroundStyle(allowed ? Color(nsColor: HarborInk.rgb(HarborInk.ok.dark)) : .secondary)
                    .lineLimit(1)
                if copied {
                    Text("Copied full path: \(target.expandedPath())")
                        .font(.system(size: 10))
                        .foregroundStyle(Color(nsColor: HarborInk.rgb(HarborInk.ok.dark)))
                        .lineLimit(1)
                        .truncationMode(.middle)
                } else if revealed && !allowed {
                    Text("Highlighted “\(target.folderDisplayName)” in Finder — drag it into +")
                        .font(.system(size: 10))
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                        .truncationMode(.tail)
                }
            }

            Spacer(minLength: 4)

            if !allowed {
                HStack(spacing: 6) {
                    Button {
                        onReveal(target)
                    } label: {
                        Label("Show", systemImage: "folder")
                            .font(.system(size: 11.5, weight: .medium))
                            .padding(.horizontal, 8)
                            .padding(.vertical, 4)
                            .background(
                                Capsule().fill(Color.accentColor.opacity(0.16))
                            )
                            .foregroundStyle(Color.accentColor)
                    }
                    .buttonStyle(.plain)
                    .help("Open Finder with \(target.folderDisplayName) highlighted so you can drag it into System Settings")
                    .accessibilityLabel("Show \(target.label) folder in Finder")

                    Button {
                        onCopyPath(target)
                    } label: {
                        Image(systemName: copied ? "checkmark" : "doc.on.doc")
                            .font(.system(size: 11, weight: .medium))
                            .foregroundStyle(copied ? Color(nsColor: HarborInk.rgb(HarborInk.ok.dark)) : .secondary)
                            .frame(width: 24, height: 24)
                            .background(Circle().fill(Color.primary.opacity(0.07)))
                    }
                    .buttonStyle(.plain)
                    .help("Copy full path (\(target.expandedPath()))")
                    .accessibilityLabel("Copy full path for \(target.label)")
                }
            }
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 9)
        .background(
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .fill(allowed ? Color(nsColor: HarborInk.rgb(HarborInk.ok.dark, 0.08)) : Color.primary.opacity(0.04))
        )
        .overlay(
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .stroke(allowed ? Color(nsColor: HarborInk.rgb(HarborInk.ok.dark, 0.25)) : Color.primary.opacity(0.09), lineWidth: 1)
        )
        .contentShape(RoundedRectangle(cornerRadius: 10, style: .continuous))

        return Group {
            if let dragURL {
                card.onDrag {
                    let provider = NSItemProvider(object: dragURL as NSURL)
                    provider.suggestedName = target.folderDisplayName
                    return provider
                }
            } else {
                card
            }
        }
    }

    private var allDoneBanner: some View {
        HStack(spacing: 8) {
            Image(systemName: "checkmark.seal.fill")
                .foregroundStyle(Color(nsColor: HarborInk.rgb(HarborInk.ok.dark)))
            Text("All set! Harbor can read your folders now.")
                .font(.system(size: 12, weight: .medium))
                .foregroundStyle(.primary)
            Spacer()
        }
        .padding(10)
        .background(
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .fill(Color(nsColor: HarborInk.rgb(HarborInk.ok.dark, 0.12)))
        )
    }

    private var footer: some View {
        HStack(spacing: 8) {
            Button {
                onOpenSettings()
            } label: {
                Text("Open Files & Folders")
                    .font(.system(size: 11.5, weight: .medium))
                    .padding(.horizontal, 10)
                    .padding(.vertical, 5)
                    .background(Capsule().fill(Color.primary.opacity(0.08)))
            }
            .buttonStyle(.plain)

            if !remainingTargets.isEmpty {
                Button {
                    onRevealAll(remainingTargets)
                } label: {
                    Text("Show in Finder")
                        .font(.system(size: 11.5, weight: .medium))
                        .padding(.horizontal, 10)
                        .padding(.vertical, 5)
                        .background(Capsule().fill(Color.primary.opacity(0.08)))
                }
                .buttonStyle(.plain)
                .help("Open Finder highlighting the folders Harbor still needs")
            }

            Spacer()

            Button {
                onClose()
            } label: {
                Text("Done")
                    .font(.system(size: 11.5, weight: .semibold))
                    .padding(.horizontal, 12)
                    .padding(.vertical, 5)
                    .background(Capsule().fill(Color.accentColor))
                    .foregroundStyle(.white)
            }
            .buttonStyle(.plain)
        }
        .padding(.top, 2)
    }
}

/// Compact inline bar for NotchPermissionsView and FirstRunSetupView on macOS 27.4+:
/// opens the floating drag-and-drop Folder Helper alongside System Settings, and offers
/// one-click "Show in Finder" / draggable folder pills for each needed store.
struct ProtectedFolderInlineBar: View {
    let stores: [AccessProbe.Store]
    let compact: Bool
    let primaryHelperButton: Bool
    let useLiveTargets: Bool
    let onBeforeOpenSettings: (() -> Void)?
    @State private var revealedStore: AccessProbe.Store?

    init(stores: [AccessProbe.Store], compact: Bool = true, primaryHelperButton: Bool = true,
         useLiveTargets: Bool = false, onBeforeOpenSettings: (() -> Void)? = nil) {
        self.stores = stores
        self.compact = compact
        self.primaryHelperButton = primaryHelperButton
        self.useLiveTargets = useLiveTargets
        self.onBeforeOpenSettings = onBeforeOpenSettings
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 5) {
            ViewThatFits(in: .horizontal) {
                HStack(spacing: 6) {
                    helperButton
                    storeButtons
                }
                VStack(alignment: .leading, spacing: 6) {
                    helperButton
                    HStack(spacing: 6) { storeButtons }
                }
            }
            if let store = revealedStore, stores.contains(store) {
                Text("Highlighted “\(store.folderDisplayName)” in Finder — drag it into Files & Folders › Harbor (ⓘ) › +.")
                    .font(compact ? .harbor(.caption) : .system(size: 11.5))
                    .foregroundStyle(Theme.good)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    @ViewBuilder private var helperButton: some View {
        if compact {
            NotchSettingsChrome.pill("Folder Helper…", primary: primaryHelperButton) {
                openHelperAndSettings()
            }
            .help("Opens a floating folder helper beside System Settings so you can drag folders straight into Harbor's + picker or show them in Finder")
        } else {
            Button("Folder Helper…") {
                openHelperAndSettings()
            }
            .buttonStyle(FirstRunButtonStyle(primary: primaryHelperButton))
            .help("Opens a floating folder helper beside System Settings so you can drag folders straight into Harbor's + picker or show them in Finder")
        }
    }

    @ViewBuilder private var storeButtons: some View {
        ForEach(stores, id: \.self) { store in
            let target = ProtectedFolderTarget.store(store)
            let revealed = revealedStore == store
            let label = revealed ? "Shown \(store.label) ✓" : "Show \(store.label)"
            let button = Group {
                if compact {
                    NotchSettingsChrome.pill(label, primary: false) {
                        ProtectedFolderHelperController.shared.revealInFinder(target)
                        revealedStore = store
                    }
                } else {
                    Button(label) {
                        ProtectedFolderHelperController.shared.revealInFinder(target)
                        revealedStore = store
                    }
                    .buttonStyle(FirstRunButtonStyle())
                }
            }
            .help("Click to highlight \(store.folderDisplayName) in Finder, or drag straight into System Settings' + picker")

            if let dragURL = target.draggableURL() {
                button.onDrag {
                    let provider = NSItemProvider(object: dragURL as NSURL)
                    provider.suggestedName = store.folderDisplayName
                    return provider
                }
            } else {
                button
            }
        }
    }

    private func openHelperAndSettings() {
        onBeforeOpenSettings?()
        let targets: [ProtectedFolderTarget]? = useLiveTargets ? nil : ProtectedFolderTarget.targets(for: stores)
        ProtectedFolderHelperController.shared.show(targets: targets)
        Permissions.openSettingsPaneOnly(Permissions.fullDiskAccessPane)
    }
}
