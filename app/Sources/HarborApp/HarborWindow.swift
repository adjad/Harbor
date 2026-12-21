import AppKit
import SwiftUI

/// Owns the single reusable Harbor window: a real resizable window, not the notch
/// panel, for the work that needs room. Harbor starts in the notch; this window
/// opens only when asked for (the Dock, the menu bar, or a hand-off from the
/// notch). It survives the notch closing, and its chats live in the service, so
/// closing the window loses nothing.
@MainActor
final class HarborWindowController {
    private static let autosaveName = "HarborWindow"
    /// The autosave name this window had while it was the "Harbor Chat" window.
    private static let previousAutosaveName = "HarborChatWindow"

    private var window: NSWindow?
    private var closeObserver: NSObjectProtocol?
    /// Between the window's willClose and its next showing.
    private var closing = false
    let store: ChatStore
    let navigation = HarborWindowNavigation()
    private let launchers: ChatLaunchers

    init(backend: ChatBackend, launchers: ChatLaunchers, debug: @escaping () -> Bool = { false }) {
        store = ChatStore(backend: backend, debug: debug)
        self.launchers = launchers
        // App control put the app it uses over this window; its card is here, so
        // the window comes forward for it. The next step gives that app the front again.
        store.appControlCardShown = { [weak self] in
            guard let self, self.isOpen else { return }
            self.present()
        }
    }

    /// On screen or in the Dock, and not closing.
    var isOpen: Bool {
        guard let window, !closing else { return false }
        return window.isVisible || window.isMiniaturized
    }

    /// Open the window onto the chat list, or onto a new chat when there is none
    /// selected. A window already open comes forward as it is: the Dock or ⌘1
    /// never moves someone off Today, Memory or a chat they were in.
    func show() {
        guard !isOpen else { present(); return }
        showChats()
    }

    /// Open the window on Chats whatever it was showing: the notch's "All chats"
    /// and its corpus hand-off, which select a conversation first and need it seen.
    func showChats() {
        navigation.section = .chats
        present()
        if store.selected == nil { store.newChat() }
        Task { await store.refreshWhenReady() }
    }

    /// Open the window onto an existing chat by its service session id: the
    /// notch's "Open in Harbor Chat" hand-off. An empty id opens a new chat.
    func show(sessionId: String) {
        navigation.section = .chats
        present()
        Task { await store.open(sessionId: sessionId) }
    }

    /// Open the window's Memory section on one of its tabs.
    func show(memory focus: HarborRoute.MemoryFocus) {
        navigation.memoryTab = focus
        navigation.section = .memory
        present()
    }

    /// Open the window's Today section, the full planner, on one of its tabs
    /// (0 is Needs my attention, 1 is Day plan).
    func showToday(tab: Int) {
        navigation.todayTab = tab
        navigation.section = .today
        present()
        // A planner already on screen switches tabs and re-reads the clock.
        NotificationCenter.default.post(name: TodayWindow.didShowNotification, object: nil, userInfo: ["tab": tab])
    }

    /// Open the window's Research section: saved research jobs.
    func showResearch() {
        // Already on Research: a job may have finished or been saved since.
        if navigation.section == .research { navigation.researchLibrary?.refresh() }
        navigation.section = .research
        present()
    }

    private func present() {
        if window == nil {
            // 1120 x 740 where it fits; on a 13-inch display at a scaled mode or a
            // small monitor, the room under the menu bar and above the Dock.
            let room = (NSScreen.main ?? NSScreen.screens.first)?.visibleFrame
            let size = Self.fitted(Self.preferredSize, in: room)
            let win = NSWindow(contentRect: NSRect(origin: .zero, size: size),
                               styleMask: [.titled, .closable, .resizable, .miniaturizable, .fullSizeContentView],
                               backing: .buffered, defer: false)
            win.title = "Harbor"
            win.titleVisibility = .hidden
            win.titlebarAppearsTransparent = true
            win.isMovableByWindowBackground = false
            win.contentView = NSHostingView(rootView: ChatRootView(store: store, launchers: launchers,
                                                                   navigation: navigation))
            win.center()
            win.minSize = NSSize(width: min(Self.minimumSize.width, size.width),
                                 height: min(Self.minimumSize.height, size.height))
            win.isReleasedWhenClosed = false
            Self.carryOverSavedFrame()
            win.setFrameAutosaveName(Self.autosaveName)
            // A frame saved on a bigger display (an external monitor, or a mode with
            // more space) comes back inside the screen it opens on.
            if let visible = (win.screen ?? NSScreen.main ?? NSScreen.screens.first)?.visibleFrame {
                let kept = Self.constrained(win.frame, to: visible)
                if kept != win.frame { win.setFrame(kept, display: false) }
            }
            window = win
            closeObserver = NotificationCenter.default.addObserver(
                forName: NSWindow.willCloseNotification, object: win, queue: .main
            ) { [weak self] _ in
                MainActor.assumeIsolated {
                    guard let self else { return }
                    self.closing = true
                    self.store.trimIdleConversations(keepSelected: true)
                    // Tear down the NSWindow + NSHostingView backing store on the
                    // next run-loop turn (after AppKit finishes willClose) so a
                    // closed companion window doesn't hold Retina CoreAnimation
                    // surfaces and SwiftUI state in memory while Harbor sits in the notch.
                    DispatchQueue.main.async { [weak self] in
                        guard let self, self.closing else { return }
                        self.releaseBackingWindow()
                    }
                }
            }
        }
        closing = false
        NSApp.activate(ignoringOtherApps: true)
        if window?.isMiniaturized == true { window?.deminiaturize(nil) }
        window?.makeKeyAndOrderFront(nil)
    }

    /// Release the backing NSWindow and SwiftUI hosting view when closed.
    /// All state lives in `store` and `navigation`, and AppKit's frame autosave
    /// restores the exact size/position the next time the window opens.
    func releaseBackingWindow() {
        if let observer = closeObserver {
            NotificationCenter.default.removeObserver(observer)
            closeObserver = nil
        }
        if let win = window {
            win.contentView = nil
            window = nil
        }
        closing = false
    }

    static let preferredSize = NSSize(width: 1120, height: 740)
    static let minimumSize = NSSize(width: 820, height: 560)
    /// Room left around a window sized to the screen.
    static let screenMargin: CGFloat = 20

    /// `size`, no bigger than `room` less a margin on every side. No room known
    /// (no screen): `size` as it is.
    static func fitted(_ size: NSSize, in room: NSRect?) -> NSSize {
        guard let room, room.width > 0, room.height > 0 else { return size }
        return NSSize(width: min(size.width, max(room.width - 2 * screenMargin, 1)).rounded(.down),
                      height: min(size.height, max(room.height - 2 * screenMargin, 1)).rounded(.down))
    }

    /// `frame` moved, and shrunk only if it must be, to lie inside `visible`.
    /// A frame already inside is returned unchanged.
    static func constrained(_ frame: NSRect, to visible: NSRect) -> NSRect {
        guard visible.width > 0, visible.height > 0 else { return frame }
        var kept = frame
        kept.size.width = min(frame.width, visible.width)
        kept.size.height = min(frame.height, visible.height)
        kept.origin.x = min(max(frame.minX, visible.minX), visible.maxX - kept.width)
        kept.origin.y = min(max(frame.minY, visible.minY), visible.maxY - kept.height)
        return kept
    }

    /// Keep the window where the person last left it across the rename: copy the
    /// frame AppKit saved under the old name, once, if none is saved under the new one.
    private static func carryOverSavedFrame() {
        let defaults = UserDefaults.standard
        let key = "NSWindow Frame " + autosaveName
        guard defaults.object(forKey: key) == nil,
              let previous = defaults.string(forKey: "NSWindow Frame " + previousAutosaveName) else { return }
        defaults.set(previous, forKey: key)
    }
}

/// What the Harbor window's main column shows: chats, the full planner, the
/// merged Memory, or saved research. Settings are in the notch.
@MainActor
final class HarborWindowNavigation: ObservableObject {
    enum Section: Equatable { case chats, today, memory, research }
    /// The planner's tab when the Today section opens.
    var todayTab = 1
    @Published var section: Section = .chats
    @Published var memoryTab: HarborRoute.MemoryFocus = .facts
    /// The Routines tab's model lives as long as the window, as it did in the
    /// old What Harbor has learned window: a source-consent write still in flight
    /// when the person switches tabs reports its outcome when they come back.
    lazy var learned = LearnedModel()
    /// Saved research for the Research section. AppDelegate supplies it, with
    /// the service client; without one (the QA harness) the section is empty.
    var researchLibrary: ResearchLibraryModel?
    /// The app's one day plan, shared with the notch's Brief and Day tabs. Without one
    /// (the QA harness) the Today section is empty.
    var today: TodayModel?
}
