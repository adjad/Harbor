import AppKit
import SwiftUI

// The onboarding window's shared pieces (cards, headings, its backdrop), its
// Google step, and the two drawings on its last step: where the notch is, and
// the notch opened on its three tabs. Drawn in SwiftUI shapes, no bitmaps, and
// the screen around the notch follows light and dark (the notch itself is
// black in both, as the hardware is).

/// The Daybreak mark's colours (the app icon, linux/packaging/harbor-icon.svg): a
/// night-sea green, mint water and a gold sun. The window is always dark, so each
/// is the one shade that reads on its green.
enum OnboardingPalette {
    static func hex(_ value: UInt32, _ alpha: Double = 1) -> Color {
        Color(red: Double((value >> 16) & 0xff) / 255, green: Double((value >> 8) & 0xff) / 255,
              blue: Double(value & 0xff) / 255, opacity: alpha)
    }
    /// The icon's sky, top to bottom.
    static let deepGreen = hex(0x14332c)
    static let sea = hex(0x0f2a27)
    static let night = hex(0x061210)
    /// Its water: accents, icons, the primary button.
    static let mint = hex(0x86dfbd)
    static let mintLight = hex(0xd2f8ea)
    /// The breakwater: a darker mint for light backgrounds.
    static let teal = hex(0x2f8f8a)
    /// Its sun: the step you are on, and the warm glow at the top.
    static let gold = hex(0xffdd84)
    /// Text on a mint button.
    static let onMint = hex(0x0c2521)
    /// The faint fill under an onboarding card and the "Try asking" prompts.
    static let cardFill = Color.white.opacity(0.05)
    /// A card's icon tile.
    static let tileFill = hex(0x86dfbd, 0.12)
    /// Done and connected: the notch's ok ink, for this always-dark window.
    static let ok = Color(nsColor: HarborInk.rgb(HarborInk.ok.dark))
}

/// The night sea of the Daybreak icon, frosted, with the sun's warm glow at the
/// top: dark enough for white text, never flat black.
struct OnboardingBackdrop: View {
    var body: some View {
        ZStack {
            LinearGradient(colors: [OnboardingPalette.deepGreen, OnboardingPalette.sea, OnboardingPalette.night],
                           startPoint: .top, endPoint: .bottom)
            VisualEffectBlur().opacity(0.18)
            RadialGradient(colors: [OnboardingPalette.gold.opacity(0.13), .clear],
                           center: .top, startRadius: 0, endRadius: 460)
        }
        .ignoresSafeArea()
    }
}

/// The window's own behind-window blur, so the backdrop is frosted, not flat.
struct VisualEffectBlur: NSViewRepresentable {
    func makeNSView(context: Context) -> NSVisualEffectView {
        let view = NSVisualEffectView()
        view.material = .hudWindow
        view.blendingMode = .behindWindow
        view.state = .followsWindowActiveState
        return view
    }
    func updateNSView(_ nsView: NSVisualEffectView, context: Context) {}
}

struct OnboardingHeading: View {
    let title: String
    let subtitle: String
    /// A chip beside the title ("Optional"), when the step can be skipped outright.
    var badge: String? = nil
    /// A smaller heading, for a column beside the step's own.
    var compact = false

    var body: some View {
        VStack(alignment: .leading, spacing: compact ? 4 : 8) {
            HStack(alignment: .firstTextBaseline, spacing: 10) {
                Text(title).font(.system(size: compact ? 17 : 26, weight: .bold, design: .rounded))
                    .accessibilityAddTraits(.isHeader)
                if let badge {
                    Text(badge).font(.system(size: 12, weight: .semibold))
                        .foregroundStyle(OnboardingPalette.mint)
                        .padding(.horizontal, 9).padding(.vertical, 3)
                        .background(Capsule().fill(OnboardingPalette.tileFill))
                }
            }
            if !subtitle.isEmpty {
                Text(subtitle).font(.system(size: compact ? 13 : 15)).foregroundStyle(Theme.textSecondary)
                    .lineSpacing(2)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .padding(.bottom, compact ? 10 : 14)
    }
}

/// A shortcut on a keycap, as macOS draws keys ("⌥ Space").
struct OnboardingKeycap: View {
    let text: String
    var body: some View {
        Text(text).font(.system(size: 14, weight: .semibold, design: .rounded))
            .padding(.horizontal, 10).padding(.vertical, 4)
            .background(RoundedRectangle(cornerRadius: 7).fill(Color.white.opacity(0.10)))
            .overlay(RoundedRectangle(cornerRadius: 7).stroke(Color.white.opacity(0.24)))
            .accessibilityLabel("Shortcut \(text)")
    }
}

struct OnboardingCard<Trailing: View>: View {
    let icon: String
    let title: String
    let detail: String
    /// In a grid row, stretch to the tallest card so the row lines up.
    var fillsHeight = false
    @ViewBuilder var trailing: () -> Trailing

    var body: some View {
        HStack(spacing: 14) {
            Image(systemName: icon).font(.system(size: 18, weight: .medium))
                .foregroundStyle(OnboardingPalette.mint)
                .frame(width: 40, height: 40)
                .background(RoundedRectangle(cornerRadius: 11).fill(OnboardingPalette.tileFill))
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 3) {
                Text(title).font(.system(size: 15, weight: .semibold))
                Text(detail).font(.system(size: 13)).foregroundStyle(Theme.textSecondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            // A long detail wraps instead of squeezing a trailing button onto two lines.
            .layoutPriority(1)
            Spacer(minLength: 10)
            trailing().fixedSize()
        }
        .padding(.horizontal, 15).padding(.vertical, 11)
        .frame(maxHeight: fillsHeight ? .infinity : nil)
        .background(RoundedRectangle(cornerRadius: 14).fill(OnboardingPalette.cardFill))
        .overlay(RoundedRectangle(cornerRadius: 14).stroke(Theme.hairline))
        .padding(.bottom, 8)
    }
}

struct OnboardingPill: View {
    let text: String
    var body: some View {
        Text(text).font(.system(size: 12, weight: .medium)).foregroundStyle(OnboardingPalette.mint)
            .padding(.horizontal, 10).padding(.vertical, 4)
            .background(Capsule().fill(OnboardingPalette.tileFill))
    }
}

// MARK: - Google

/// Step 3: connect Google, optional. The same sign-in as Settings ▸ Privacy
/// (GoogleAccountModel.connect with Harbor's built-in client), run from here: the
/// browser opens Google's consent page, this says "Waiting for Google…", and
/// then shows the account with what it shared. More than one account is fine.
struct OnboardingGoogleStep: View {
    @ObservedObject var model: GoogleAccountModel
    /// Off in NotchQA's renders, which must not reach the service.
    var refreshes = true

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            OnboardingHeading(title: "Connect Google",
                              subtitle: OnboardingGoogleCopy.optionalLine,
                              badge: OnboardingGoogleCopy.optionalBadge)
            HStack(alignment: .top, spacing: 10) {
                ForEach(OnboardingGoogleCopy.gives, id: \.title) { item in
                    OnboardingTile(icon: item.icon, title: item.title, detail: item.line, compact: true) { EmptyView() }
                }
            }
            .fixedSize(horizontal: false, vertical: true)
            .padding(.bottom, 10)
            ForEach(model.status.accounts) { account in accountCard(account) }
            if model.authorizing {
                OnboardingCard(icon: "globe", title: "Waiting for Google…",
                               detail: "Finish signing in in your browser, then come back here.") {
                    HStack(spacing: 8) {
                        ProgressView().controlSize(.small)
                        if model.lastAuthURL != nil {
                            Button("Open again") { model.reopenBrowser() }
                                .buttonStyle(FirstRunButtonStyle())
                        }
                        Button("Cancel") { model.cancelAuthorization() }
                            .buttonStyle(FirstRunButtonStyle())
                            .accessibilityHint("Cancels waiting for Google sign-in")
                    }
                }
                .accessibilityElement(children: .contain)
            } else {
                connectRow
            }
            if model.message == GoogleAccountModel.serviceDown {
                // The service didn't answer: nothing about the sign-in itself, so
                // the action reads again instead of starting a new sign-in.
                noticeRow(OnboardingGoogleCopy.serviceDown, button: "Check again") { Task { await model.refresh() } }
            } else if !model.authorizing, let problem {
                noticeRow(problem, button: "Try again") { model.connect() }
            }
        }
        .task {
            guard refreshes else { return }
            await model.refresh()
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: 10_000_000_000)
                guard !Task.isCancelled else { return }
                if !model.authorizing { await model.refresh() }
            }
        }
    }

    /// The last sign-in's trouble, when there is one worth showing.
    private var problem: String? { OnboardingGoogleCopy.signInProblem(model.message) }

    @ViewBuilder private var connectRow: some View {
        if model.loaded && !model.canConnect {
            OnboardingCard(icon: "person.crop.circle.badge.questionmark", title: "Google sign-in isn't built into this copy",
                           detail: "You can add your own Google sign-in in Settings ▸ Privacy later. Skip this step for now.") {
                EmptyView()
            }
        } else {
            let first = model.status.accounts.isEmpty
            OnboardingCard(icon: first ? "person.crop.circle.badge.plus" : "plus.circle",
                           title: first ? "Google account" : "Add another account",
                           detail: OnboardingGoogleCopy.connectDetail(model.status)) {
                // Google's sign-in branding: the button says "Sign in with Google", for a
                // first account and another one alike.
                // The same weight as the footer's Skip: connecting is a choice, not the way on.
                Button(model.status.clientSource == "builtin" ? NotchGoogleModel.continueTitle : OnboardingGoogleCopy.signInTitle) { model.connect() }
                    .buttonStyle(FirstRunButtonStyle(tinted: true))
                    .disabled(!model.loaded || model.authorizing)
                    .accessibilityHint(first ? "Opens Google's sign-in page in your browser"
                                             : "Adds another Google account. Opens Google's sign-in page in your browser")
            }
        }
    }

    private func noticeRow(_ text: String, button: String, action: @escaping () -> Void) -> some View {
        HStack(alignment: .top, spacing: 10) {
            Image(systemName: "exclamationmark.circle").foregroundStyle(Theme.warn).accessibilityHidden(true)
            Text(text).font(.system(size: 12)).foregroundStyle(Theme.textSecondary)
                .fixedSize(horizontal: false, vertical: true)
            Spacer(minLength: 8)
            Button(button, action: action).buttonStyle(FirstRunButtonStyle())
                .disabled(model.authorizing)
        }
        .padding(.top, 2).padding(.bottom, 9)
    }

    private func accountCard(_ account: GoogleStatus.Account) -> some View {
        let tools = GoogleGrantNames.split(calendar: account.calendar, workspaceRequested: account.workspaceRequested,
                                           declinedScopes: account.workspaceDeclined)
        return VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 12) {
                Image(systemName: account.state == .connected ? "checkmark.circle.fill" : "exclamationmark.circle")
                    .font(.system(size: 15))
                    .foregroundStyle(account.state == .connected ? OnboardingPalette.ok : Theme.warn)
                    .frame(width: 30, height: 30)
                    .accessibilityHidden(true)
                VStack(alignment: .leading, spacing: 2) {
                    Text(account.id).font(.system(size: 13, weight: .medium))
                    Text(account.statusLine).font(.system(size: 12)).foregroundStyle(Theme.textMuted)
                        .fixedSize(horizontal: false, vertical: true)
                }
                Spacer(minLength: 8)
                if let title = account.reconnectTitle {
                    Button(title) { model.connect(reconnect: account.id) }
                        .buttonStyle(FirstRunButtonStyle())
                        .disabled(model.authorizing)
                }
            }
            toolLine("Shared", tools.granted, icon: "checkmark", color: OnboardingPalette.ok)
            if !tools.declined.isEmpty {
                toolLine("Not shared", tools.declined, icon: "minus", color: Theme.textMuted)
                Text("To add them, sign in again and tick their boxes on Google's screen.")
                    .font(.system(size: 11)).foregroundStyle(Theme.textMuted)
            }
        }
        .padding(.horizontal, 14).padding(.vertical, 11)
        .background(RoundedRectangle(cornerRadius: 10).fill(Color.white.opacity(0.04)))
        .overlay(RoundedRectangle(cornerRadius: 10).stroke(Theme.hairline))
        .padding(.bottom, 9)
        .accessibilityElement(children: .contain)
    }

    private func toolLine(_ label: String, _ names: [String], icon: String, color: Color) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 6) {
            Image(systemName: icon).font(.system(size: 9, weight: .bold)).foregroundStyle(color).accessibilityHidden(true)
            Text(label + ": ").font(.system(size: 11.5, weight: .medium)).foregroundStyle(Theme.textSecondary)
                + Text(names.joined(separator: ", ")).font(.system(size: 11.5)).foregroundStyle(Theme.textSecondary)
        }
        .padding(.leading, 42)
    }
}

/// What the Google step says under its rows. Pure.
enum OnboardingGoogleCopy {
    static let serviceDown = "Harbor didn't answer just now, so this can't show your accounts yet."

    /// The sign-in button's words, here and in Settings › Privacy: Google's
    /// sign-in branding asks for "Sign in with Google" and no other wording.
    static let signInTitle = "Sign in with Google"

    /// The step's heading line: what the sign-in lets Harbor do, as the scopes it
    /// asks for allow (NotchGoogleModel.consentText says the same in Settings).
    /// The step is optional, and says what happens without it (0.2.2, the owner's ask).
    /// True to the code: Mail on this Mac is read with or without Google (MailReader through
    /// Mail & Notes, MailDBReader through Full Disk Access), and both need that access, which
    /// setup's last page offers.
    static let optionalBadge = "Optional"
    /// 2026-12-17: said in everyday terms, and aimed at the person it is for: someone who
    /// reads Gmail in a web browser, whose mail the Apple Mail app never sees.
    static let optionalLine = "Read Gmail in a web browser? Connect it here so Harbor can see it. "
        + "If you use the Apple Mail app, you can skip this (Harbor reads Mail once you allow it in Your apps)."

    /// What connecting gives, honest about the minimal read-only default scope tier
    /// (Gmail + Calendar on sign-in, with Drive/Docs/Tasks opt-in later in Settings).
    static let gives: [(icon: String, title: String, line: String)] = [
        ("envelope.open", "Gmail (read-only)", "Included on sign-in: spots deadlines and replies you owe in Brief."),
        ("calendar", "Google Calendar", "Included on sign-in: brings your schedule into Brief and Day."),
        ("plus.square.on.square", "Drive, Docs & Tasks", "Optional add-ons: turn them on later in Settings ▸ Accounts if you want."),
    ]

    /// Harbor's built-in Google sign-in is still in Google's testing stage (README,
    /// Connect Google): only accounts on its tester list get in, and a sign-in lasts
    /// 7 days. Said before the click, not after. The unverified-app warning between
    /// them is GoogleConsentCopy's, so the service's own notice still wins.
    static let testerList = "For now, your Google account has to be on Harbor's tester list."
    static let sevenDays = "Sign-in lasts 7 days, then Harbor asks you to reconnect."

    /// The connect row's line: where the click goes, and what to expect there.
    static func connectDetail(_ status: GoogleStatus) -> String {
        let opens = "Opens Google's sign-in page in your browser."
        let notice = GoogleConsentCopy.notice(status)
        let parts = status.clientSource == "builtin" ? [opens, testerList, notice, sevenDays] : [opens, notice]
        return parts.filter { !$0.isEmpty }.joined(separator: " ")
    }

    /// A sign-in's outcome worth showing as a problem, in plain words; nil for
    /// none (success, the "finish in your browser" hint, or a service outage,
    /// which is not a sign-in problem).
    static func signInProblem(_ message: String) -> String? {
        let text = message.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty, text != "Account connected.", text != "Finish signing in with Google in your browser.",
              text != GoogleAccountModel.serviceDown else { return nil }
        return GoogleGrantNames.gmailNotGranted(text) ? GoogleGrantNames.gmailNotGrantedMessage : text
    }
}

// MARK: - Where the notch is

/// The top of a Mac screen: the menu bar, Harbor in the middle (the camera notch,
/// or on a Mac without one the top-centre spot Harbor opens from), and Harbor's
/// menu-bar icon on the right, each marked. Light or dark like the person's Mac.
struct NotchLocationIllustration: View {
    let style: SurfaceLayout.Style
    @Environment(\.colorScheme) private var scheme

    private var dark: Bool { scheme == .dark }
    private var wallpaper: [Color] {
        // A daybreak sky, as on Harbor's icon.
        dark ? [Color(red: 0.12, green: 0.27, blue: 0.24), Color(red: 0.05, green: 0.12, blue: 0.11)]
             : [Color(red: 0.80, green: 0.94, blue: 0.89), Color(red: 0.99, green: 0.95, blue: 0.84)]
    }
    private var menuBar: Color { dark ? Color.black.opacity(0.35) : Color.white.opacity(0.55) }
    private var ink: Color { dark ? Color.white.opacity(0.78) : Color.black.opacity(0.72) }
    private var faint: Color { dark ? Color.white.opacity(0.32) : Color.black.opacity(0.28) }
    private var mark: Color { dark ? OnboardingPalette.mint : OnboardingPalette.teal }

    private let barHeight: CGFloat = 22
    /// Shorter on How to use, where it shares the step with the how-to list.
    var height: CGFloat = 118

    var body: some View {
        GeometryReader { _ in
            ZStack(alignment: .top) {
                LinearGradient(colors: wallpaper, startPoint: .top, endPoint: .bottom)
                menuBarRow
                harborSpot.frame(maxWidth: .infinity)
                // The marker under Harbor's spot.
                VStack(spacing: 3) {
                    Image(systemName: "arrow.up").font(.system(size: 11, weight: .bold))
                    Text(FirstRunSetupView.openHint(style)).font(.system(size: 12, weight: .semibold))
                }
                .foregroundStyle(mark)
                .padding(.top, barHeight + (style == .floating ? 34 : 18))
                .frame(maxWidth: .infinity)
            }
        }
        .frame(height: height)
        .clipShape(RoundedRectangle(cornerRadius: 12))
        .overlay(RoundedRectangle(cornerRadius: 12).stroke(dark ? Theme.hairline : Color.black.opacity(0.12)))
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(accessibilityText)
    }

    private var accessibilityText: String {
        switch style {
        case .notch: return "The top of your screen: Harbor lives in the camera notch at the top centre, and has an icon in the menu bar."
        case .menuBar: return "The top of your screen: Harbor opens from the top centre when you push the pointer there, and has an icon in the menu bar."
        case .floating: return "The top of your screen: Harbor is the small bar at the top centre, and has an icon in the menu bar."
        }
    }

    private var menuBarRow: some View {
        HStack(spacing: 12) {
            // A plain mark where the system menu sits: no trademarked logo.
            RoundedRectangle(cornerRadius: 2.5).fill(ink).frame(width: 9, height: 10)
                .accessibilityHidden(true)
            Text("Finder").font(.system(size: 11, weight: .bold)).foregroundStyle(ink)
            // Two menus, so none peeks out half-hidden beside the notch in a wide picture.
            ForEach(["File", "Edit"], id: \.self) { Text($0).font(.system(size: 11)).foregroundStyle(ink) }
            Spacer()
            // Harbor's own icon: the orb, ringed.
            Circle().fill(RadialGradient(colors: [ink, ink.opacity(0.4)], center: .center, startRadius: 0, endRadius: 5))
                .frame(width: 9, height: 9)
                .padding(4)
                .overlay(Circle().stroke(mark, lineWidth: 1.5))
                // The marker under it, hanging below the menu bar.
                .overlay(alignment: .top) {
                    VStack(spacing: 2) {
                        Image(systemName: "arrow.up").font(.system(size: 9, weight: .bold))
                        Text("Menu bar icon").font(.system(size: 10.5, weight: .medium))
                    }
                    .foregroundStyle(ink)
                    .fixedSize()
                    .offset(y: 24)
                }
                .padding(.trailing, 6)
            Image(systemName: "wifi").font(.system(size: 10.5)).foregroundStyle(ink)
            Image(systemName: "battery.75percent").font(.system(size: 11)).foregroundStyle(ink)
            Text("9:41").font(.system(size: 11, weight: .medium)).foregroundStyle(ink)
        }
        .padding(.horizontal, 12)
        .frame(height: barHeight)
        .frame(maxWidth: .infinity)
        .background(menuBar)
    }

    @ViewBuilder private var harborSpot: some View {
        switch style {
        case .notch:
            UnevenRoundedRectangle(bottomLeadingRadius: 9, bottomTrailingRadius: 9)
                .fill(Color.black)
                .frame(width: 112, height: barHeight + 4)
                .overlay(alignment: .bottom) {
                    // The camera.
                    Circle().fill(Color(white: 0.12)).frame(width: 5, height: 5).padding(.bottom, 9)
                }
                .padding(3)
                .overlay(UnevenRoundedRectangle(bottomLeadingRadius: 11, bottomTrailingRadius: 11)
                    .stroke(mark, lineWidth: 2))
        case .menuBar:
            // No notch: the top-centre spot Harbor opens from, drawn as the shape it opens into.
            UnevenRoundedRectangle(bottomLeadingRadius: 9, bottomTrailingRadius: 9)
                .fill(mark.opacity(0.14))
                .frame(width: 112, height: barHeight + 4)
                .overlay(UnevenRoundedRectangle(bottomLeadingRadius: 9, bottomTrailingRadius: 9)
                    .stroke(mark, style: StrokeStyle(lineWidth: 1.5, dash: [4, 3])))
        case .floating:
            Capsule().fill(Color.black)
                .frame(width: 96, height: 18)
                .padding(3)
                .overlay(Capsule().stroke(mark, lineWidth: 2))
                .padding(.top, barHeight + 4)
        }
    }
}

// MARK: - The notch, open

/// The notch opened: its black shape fused to the top edge, the orb, and the
/// tabs in their real order (Ask · Brief · Day), each with its one line.
struct OpenNotchIllustration: View {
    let tabs: [(tab: String, line: String)]
    @State private var breathe = false
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(spacing: 8) {
                Circle().fill(Theme.orb).frame(width: 16, height: 16)
                    .scaleEffect(breathe ? 1.08 : 0.95)
                    .animation(reduceMotion ? nil : .easeInOut(duration: 4).repeatForever(autoreverses: true), value: breathe)
                ForEach(Array(tabs.enumerated()), id: \.offset) { index, tab in
                    Text(tab.tab).font(.system(size: 11.5, weight: index == 0 ? .semibold : .regular))
                        .foregroundStyle(index == 0 ? Theme.textPrimary : Theme.textSecondary)
                        .padding(.horizontal, 10).padding(.vertical, 3)
                        .background(Capsule().fill(index == 0 ? Theme.chipFill : .clear))
                        .overlay(Capsule().stroke(index == 0 ? Theme.chipStroke : .clear))
                }
                Spacer()
            }
            ForEach(Array(tabs.enumerated()), id: \.offset) { _, tab in
                HStack(alignment: .firstTextBaseline, spacing: 10) {
                    Text(tab.tab).font(.system(size: 12, weight: .semibold)).foregroundStyle(Theme.textPrimary)
                        .frame(width: 44, alignment: .leading)
                    Text(tab.line).font(.system(size: 12)).foregroundStyle(Theme.textSecondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
                .accessibilityElement(children: .combine)
            }
        }
        .padding(.horizontal, 18).padding(.top, 14).padding(.bottom, 16)
        .background(UnevenRoundedRectangle(bottomLeadingRadius: 22, bottomTrailingRadius: 22).fill(Color.black))
        .overlay(UnevenRoundedRectangle(bottomLeadingRadius: 22, bottomTrailingRadius: 22)
            .stroke(Color.white.opacity(0.10)))
        .onAppear { if !reduceMotion { breathe = true } }
    }
}
