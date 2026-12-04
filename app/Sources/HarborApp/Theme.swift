import SwiftUI
import AppKit

// MARK: - Shared ink

/// Harbor's one set of base colors. Every surface (the notch Theme, the window's
/// ChatTheme, the Day and quick-settings accents) takes its hues from here, so
/// a red, an amber or a teal means the same thing wherever it appears.
/// Each pair is (light, dark); the notch is always dark and takes the second.
enum HarborInk {
    static func rgb(_ hex: UInt32, _ alpha: CGFloat = 1) -> NSColor {
        NSColor(srgbRed: CGFloat((hex >> 16) & 0xff) / 255, green: CGFloat((hex >> 8) & 0xff) / 255,
                blue: CGFloat(hex & 0xff) / 255, alpha: alpha)
    }

    /// A color that follows the Mac's appearance, including Increase Contrast,
    /// which macOS reports as its own high-contrast appearances. A window that
    /// draws with these needs no rebuild when either setting changes.
    static func dynamic(light: NSColor, dark: NSColor,
                        lightContrast: NSColor? = nil, darkContrast: NSColor? = nil) -> Color {
        Color(nsColor: NSColor(name: nil) { appearance in
            switch appearance.bestMatch(from: [.aqua, .darkAqua, .accessibilityHighContrastAqua,
                                               .accessibilityHighContrastDarkAqua]) {
            case .darkAqua?: return dark
            case .accessibilityHighContrastDarkAqua?: return darkContrast ?? dark
            case .accessibilityHighContrastAqua?: return lightContrast ?? light
            default: return light
            }
        })
    }

    // Status. Only these two carry color on the notch: an error and a
    // "your call" (waiting for a yes, or something that needs you).
    static let danger: (light: UInt32, dark: UInt32) = (0xb3302a, 0xff8a80)
    static let attention: (light: UInt32, dark: UInt32) = (0x96560c, 0xf0b45a)
    static let ok: (light: UInt32, dark: UInt32) = (0x1f8f55, 0x6fd69a)

    // Aurora hues: the window's accents and the Day's suggestion blue.
    static let teal: (light: UInt32, dark: UInt32) = (0x16857c, 0x5ad0c6)
    static let blue: (light: UInt32, dark: UInt32) = (0x2f6fd0, 0x7db4ff)
}

/// Text roles. Each surface maps a role to its own point size (the notch is a
/// glance, the window is for reading); `Font.harbor(_:)` applies the user's Text
/// size on top, so a role is the only way a view needs to name a size.
enum HarborTextRole {
    /// Badges, tiny counts, secondary meta.
    case caption
    /// Hints, status lines, metadata under a reply.
    case footnote
    /// Ordinary UI text: rows, chips, buttons.
    case body
    /// Card titles and emphasized rows.
    case callout
    /// A conversation's text: prompts and replies.
    case reading
    /// Section and window headings.
    case headline
    /// The main text field.
    case input

    enum Surface { case notch, window }

    func size(on surface: Surface) -> CGFloat {
        switch (self, surface) {
        case (.caption, .notch): return 10
        case (.footnote, .notch): return 11
        case (.body, .notch): return 12
        case (.callout, .notch): return 13
        case (.reading, .notch): return 14
        case (.headline, .notch): return 15
        case (.input, .notch): return 19
        case (.caption, .window): return 11
        case (.footnote, .window): return 12
        case (.body, .window): return 13
        case (.callout, .window): return 14
        case (.reading, .window): return 15
        case (.headline, .window): return 15
        case (.input, .window): return 15
        }
    }
}

// MARK: - Skins

/// A skin: the hues the panel's few coloured parts take (what is selected or
/// switched on, the orb, a raised card's cast) and the inks of its decal. The
/// surface stays black under every skin, so the panel still joins the notch,
/// and status keeps its own red and amber. `classic` is Harbor as it always
/// was, black and white. Chosen in the notch's Settings > General.
enum HarborSkin: String, CaseIterable {
    case classic, daybreak, tide, dusk

    /// The chosen skin's raw value.
    static let key = "HarborSkin"
    /// Whether the decal is drawn across the panel. Off until switched on.
    static let decalKey = "HarborSkinDecal"

    static var current: HarborSkin { ThemeSettingsCache.shared.skin }
    static var showsDecal: Bool { ThemeSettingsCache.shared.decal }

    fileprivate static func read() -> HarborSkin {
        UserDefaults.standard.string(forKey: key).flatMap(HarborSkin.init(rawValue:)) ?? .classic
    }

    var title: String {
        switch self {
        case .classic: return "Classic"
        case .daybreak: return "Daybreak"
        case .tide: return "Tide"
        case .dusk: return "Dusk"
        }
    }

    /// Accent: the send arrow, progress, links of emphasis.
    var accent: UInt32 {
        switch self {
        case .classic: return 0xffffff
        case .daybreak: return 0x9fe6c4
        case .tide: return 0x8fc0ff
        case .dusk: return 0xc9b6ff
        }
    }

    /// The fill of what is selected or on (a tab, a chip, a switch). Always
    /// light enough for black text on it (each is over 13:1).
    var selected: UInt32 {
        switch self {
        case .classic: return 0xf2f2f2
        case .daybreak: return 0xcff6e3
        case .tide: return 0xd3e6ff
        case .dusk: return 0xe6dcff
        }
    }

    /// A raised card: just off black, with the skin's cast.
    var raised: UInt32 {
        switch self {
        case .classic: return 0x0b0b0b
        case .daybreak: return 0x08100d
        case .tide: return 0x080c13
        case .dusk: return 0x0d0a13
        }
    }

    /// The orb's core.
    var orbCore: UInt32 {
        switch self {
        case .classic: return 0xffffff
        case .daybreak: return 0xffe1a0
        case .tide: return 0xd3e6ff
        case .dusk: return 0xe6dcff
        }
    }

    /// The decal's two inks, for alternate rows of its water.
    var decal: (light: UInt32, deep: UInt32) {
        switch self {
        case .classic: return (0xd0d0d0, 0x9a9a9a)
        case .daybreak: return (0xa8ecc9, 0x57b3ab)
        case .tide: return (0x8fc0ff, 0x4f86d6)
        case .dusk: return (0xc9b6ff, 0x8a74d6)
        }
    }

    func color(_ hex: UInt32) -> Color { Color(nsColor: HarborInk.rgb(hex)) }
}

// MARK: - Notch

// Monochrome "notch" palette — pure black surface to blend into the notch,
// white/gray content, so it reads as an extension of the hardware. The one
// exception is status: an error is red and something that needs you is amber,
// from HarborInk, so neither can be mistaken for ordinary text.
enum Theme {
    static let surface = Color.black
    static let textPrimary = Color.white
    /// The chosen skin's accent; white in Classic.
    static var accent: Color { HarborSkin.current.color(HarborSkin.current.accent) }
    /// The fill of what is selected or on; black text goes on it.
    static var selected: Color { HarborSkin.current.color(HarborSkin.current.selected) }
    /// Healthy and ready: deliberately neutral, the notch's normal state.
    static let good = Color.white
    /// Needs you: waiting for a yes, setup set aside, a degraded source.
    static let warn = Color(nsColor: HarborInk.rgb(HarborInk.attention.dark))
    /// Something failed.
    static let bad = Color(nsColor: HarborInk.rgb(HarborInk.danger.dark))

    // Contrast tokens are computed so they follow System Settings >
    // Accessibility > Display > Increase contrast. Default textMuted is white
    // 0.52 (about 5.6:1 on black, over WCAG AA); Increase Contrast lifts the
    // greys further and brightens the chip outlines.
    static var increaseContrast: Bool { ThemeSettingsCache.shared.increaseContrast }
    static var textSecondary: Color { Color(white: increaseContrast ? 0.85 : 0.72) }
    static var textMuted: Color { Color(white: increaseContrast ? 0.7 : 0.52) }

    // Hairline + chip fills on black
    static var hairline: Color { Color.white.opacity(increaseContrast ? 0.28 : 0.12) }
    static let chipFill = Color.white.opacity(0.08)
    static var chipStroke: Color { Color.white.opacity(increaseContrast ? 0.4 : 0.14) }
    /// A card raised just off the black, for grouped settings.
    /// Over the decal it is a wash of the same tone instead of a solid, so the
    /// decal carries on under cards and does not stop at their edges.
    static var raised: Color {
        let skin = HarborSkin.current
        guard HarborSkin.showsDecal else { return skin.color(skin.raised) }
        return skin == .classic ? Color.white.opacity(0.043) : skin.color(skin.accent).opacity(0.06)
    }
    /// A switch's track or a control's resting fill on a raised card.
    static var controlFill: Color { Color(white: increaseContrast ? 0.3 : 0.17) }

    // MARK: - Text size
    // "Text size" in the notch's Settings > General > Voice. Stored as the scale
    // itself under this key; Font.harbor multiplies every font by it, in the
    // notch and in the Harbor window.
    static let textSizeKey = "HarborTextSize"
    static let textSizeChoices: [(label: String, scale: Double)] = [
        ("Default", 1.0), ("Large", 1.15), ("Extra large", 1.3),
    ]
    static var textScale: CGFloat { ThemeSettingsCache.shared.textScale }

    /// The stored Text size as a scale: 1 when unset, else clamped to 1...1.3.
    fileprivate static func readTextScale() -> CGFloat {
        let raw = UserDefaults.standard.double(forKey: textSizeKey)
        guard raw > 0 else { return 1 }
        return CGFloat(min(max(raw, 1.0), 1.3))
    }

    // MARK: - Controls
    /// The notch's round icon buttons: a 24 pt hit area (macOS asks for at
    /// least 20) around an 11 pt glyph.
    static let iconButtonSize: CGFloat = 24
    static let iconGlyphSize: CGFloat = 11

    // MARK: - Motion
    /// Every change inside the open panel moves the same way: a tab switch, quick
    /// settings and the permission pages arriving and leaving, the selected tab
    /// gliding, the panel's height following its content. One calm spring with
    /// no bounce, so nothing overshoots. Opening and closing the panel have their
    /// own paths (RevealMotion), also without a bounce.
    enum Motion {
        static let panel = Animation.spring(duration: 0.3, bounce: 0)
        /// The panel's animation, or nil with Reduce Motion: an instant swap.
        static func panel(reduceMotion: Bool) -> Animation? { reduceMotion ? nil : panel }
        /// How long the content takes to come to rest. A window shrink waits
        /// this long, so it lands under content that has already settled and
        /// never cuts off a page still animating out. Longer than the spring's
        /// 0.3 s: at 0.4 s under 0.3 % of the move is left.
        static let settle: TimeInterval = 0.4
        /// One slide step, in points: a tab moves one step, a pushed page
        /// (quick settings, a permission page) three.
        static let slideStep: CGFloat = 12
        /// A leaving page's fade: gone in a tenth of a second. On the panel's
        /// spring it was still at 18 % at 0.15 s and 8 % at 0.2 s, a faint copy
        /// of the old page under the new one and, going from a tall page to a
        /// short one, in the strip the surface was still gliding up over.
        static let pageFadeOut = Animation.easeOut(duration: 0.1)
        /// An arriving page's fade: the panel's spring, held back until the
        /// leaving page is mostly gone, so the two never show at once. Its
        /// slide and the panel's height start at once, on the spring.
        static let pageFadeIn = panel.delay(0.05)
        /// The fade for a page that is arriving (`shown`) or leaving, or nil
        /// with Reduce Motion: an instant swap.
        static func pageFade(shown: Bool, reduceMotion: Bool) -> Animation? {
            reduceMotion ? nil : (shown ? pageFadeIn : pageFadeOut)
        }
    }

    // Soft radial glow, not a glossy sphere — a bright core fading fully to
    // transparent reads as ambient light sitting on the black surface rather
    // than an opaque ball. Still strictly monochrome (no color), just diffuse
    // instead of hard-edged, so it doesn't fight the surface for attention.
    static var orb: RadialGradient {
        let skin = HarborSkin.current
        if skin == .classic {
            return RadialGradient(
                colors: [Color.white, Color(white: 0.85).opacity(0.55), Color(white: 0.7).opacity(0)],
                center: .center, startRadius: 0, endRadius: 15)
        }
        let core = skin.color(skin.orbCore)
        return RadialGradient(colors: [core, core.opacity(0.47), core.opacity(0)],
                              center: .center, startRadius: 0, endRadius: 15)
    }
}

/// Text size, the skin and Increase Contrast, kept: every font and colour token reads one,
/// hundreds of times per render. Each is read on first use and again after it
/// changes: Text size through key-value observing of its default (synchronous
/// with a write in this process, so the next read already sees it, and also
/// told of a change from outside, as @AppStorage is), contrast when the Mac
/// posts its accessibility display change.
private final class ThemeSettingsCache: NSObject, @unchecked Sendable {
    static let shared = ThemeSettingsCache()

    private let lock = NSLock()
    private var scale: CGFloat?
    private var contrast: Bool?
    private var chosenSkin: HarborSkin?
    private var decalShown: Bool?
    /// Bumped on every change, so a read that raced one doesn't keep the old value.
    private var generation = 0

    private override init() {
        super.init()
        UserDefaults.standard.addObserver(self, forKeyPath: Theme.textSizeKey, options: [], context: nil)
        UserDefaults.standard.addObserver(self, forKeyPath: HarborSkin.key, options: [], context: nil)
        UserDefaults.standard.addObserver(self, forKeyPath: HarborSkin.decalKey, options: [], context: nil)
        NSWorkspace.shared.notificationCenter.addObserver(
            forName: NSWorkspace.accessibilityDisplayOptionsDidChangeNotification, object: nil, queue: nil
        ) { [weak self] _ in
            guard let self else { return }
            self.lock.lock(); self.contrast = nil; self.generation &+= 1; self.lock.unlock()
        }
    }

    override func observeValue(forKeyPath keyPath: String?, of object: Any?,
                               change: [NSKeyValueChangeKey: Any]?, context: UnsafeMutableRawPointer?) {
        lock.lock(); scale = nil; chosenSkin = nil; decalShown = nil; generation &+= 1; lock.unlock()
    }

    var decal: Bool {
        lock.lock()
        if let decalShown { lock.unlock(); return decalShown }
        let seen = generation
        lock.unlock()
        let value = UserDefaults.standard.bool(forKey: HarborSkin.decalKey)
        lock.lock(); if generation == seen { decalShown = value }; lock.unlock()
        return value
    }

    var skin: HarborSkin {
        lock.lock()
        if let chosenSkin { lock.unlock(); return chosenSkin }
        let seen = generation
        lock.unlock()
        let value = HarborSkin.read()
        lock.lock(); if generation == seen { chosenSkin = value }; lock.unlock()
        return value
    }

    var textScale: CGFloat {
        lock.lock()
        if let scale { lock.unlock(); return scale }
        let seen = generation
        lock.unlock()
        // Read outside the lock: a write that notifies while this reads must not wait on it.
        let value = Theme.readTextScale()
        lock.lock(); if generation == seen { scale = value }; lock.unlock()
        return value
    }

    var increaseContrast: Bool {
        lock.lock()
        if let contrast { lock.unlock(); return contrast }
        let seen = generation
        lock.unlock()
        let value = NSWorkspace.shared.accessibilityDisplayShouldIncreaseContrast
        lock.lock(); if generation == seen { contrast = value }; lock.unlock()
        return value
    }
}

/// The colours of a view drawn with Theme's tokens. The notch, its windows and
/// the setup guide default to `notch`, black and white; a host whose surface
/// follows the Mac's appearance (the Harbor window's Settings section) supplies
/// its own palette through `\.themePalette`, so the same views stay readable
/// on a light window. Theme.swift alone defines it: the files compiled with
/// only Theme.swift (SetupGuideView among them) can read it.
struct ThemePalette {
    var surface: Color
    var textPrimary: Color
    var textSecondary: Color
    var textMuted: Color
    var hairline: Color
    var chipFill: Color
    var chipStroke: Color
    var accent: Color
    /// Text on an `accent` fill (an "on" pill).
    var onAccent: Color
    /// A selected row or chip.
    var selectedFill: Color
    var selectedStroke: Color
    /// A step's card, a block of code, and a small action button.
    var cardFill: Color
    var codeFill: Color
    var actionFill: Color

    /// Theme itself. Computed, so Increase Contrast applies as Theme's own tokens do.
    static var notch: ThemePalette {
        ThemePalette(surface: Theme.surface, textPrimary: Theme.textPrimary,
                     textSecondary: Theme.textSecondary, textMuted: Theme.textMuted,
                     hairline: Theme.hairline, chipFill: Theme.chipFill, chipStroke: Theme.chipStroke,
                     accent: Theme.accent, onAccent: .black,
                     selectedFill: Theme.accent.opacity(0.10), selectedStroke: Theme.accent.opacity(0.35),
                     cardFill: .white.opacity(0.04), codeFill: .white.opacity(0.06),
                     actionFill: .white.opacity(0.12))
    }
}

private struct ThemePaletteKey: EnvironmentKey {
    static var defaultValue: ThemePalette { .notch }
}

extension EnvironmentValues {
    var themePalette: ThemePalette {
        get { self[ThemePaletteKey.self] }
        set { self[ThemePaletteKey.self] = newValue }
    }

    /// Reduce Motion for the panel's page changes when set, instead of the
    /// system's (whose environment value is read-only). Only the native motion
    /// checks set it, to measure both ways on one Mac.
    var reduceMotionOverride: Bool? {
        get { self[ReduceMotionOverrideKey.self] }
        set { self[ReduceMotionOverrideKey.self] = newValue }
    }
}

private struct ReduceMotionOverrideKey: EnvironmentKey {
    static let defaultValue: Bool? = nil
}

/// A pop-up Picker keeps the title colour of the appearance it was built in, so
/// switching the Mac from dark to light left white titles on light buttons.
/// Rebuilding it when the colour scheme changes redraws the title.
private struct RedrawsOnAppearanceChange: ViewModifier {
    @Environment(\.colorScheme) private var colorScheme
    func body(content: Content) -> some View { content.id(colorScheme) }
}

extension View {
    func redrawsOnAppearanceChange() -> some View { modifier(RedrawsOnAppearanceChange()) }
}

extension Font {
    /// `.system(size:weight:design:)` multiplied by the user's Text size scale.
    /// For SF Symbol glyphs and the few fixed sizes outside the text roles.
    static func harbor(size: CGFloat, weight: Font.Weight = .regular, design: Font.Design = .default) -> Font {
        .system(size: size * Theme.textScale, weight: weight, design: design)
    }

    /// A text role at its size on `surface`, multiplied by the Text size scale.
    static func harbor(_ role: HarborTextRole, on surface: HarborTextRole.Surface = .notch,
                     weight: Font.Weight = .regular, design: Font.Design = .default) -> Font {
        harbor(size: role.size(on: surface), weight: weight, design: design)
    }
}
