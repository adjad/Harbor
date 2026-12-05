"""Source checks for skins: Classic is Harbor exactly as it was, every skin keeps
black text readable on what is selected, a new skin rebuilds the panel as Text
size does, and the decal is off until switched on, faint, slow, and still with Reduce
Motion. Reads source only; no app, service or network."""
import re
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "app/Sources/HarborApp"
THEME = (APP / "Theme.swift").read_text()
DECAL = (APP / "SkinDecal.swift").read_text()
OVERLAY = (APP / "OverlayView.swift").read_text()
GENERAL = (APP / "NotchSettings/NotchSettingsGeneral.swift").read_text()


def _table(name: str) -> dict[str, int]:
    body = THEME[THEME.index(f"var {name}: UInt32"):]
    body = body[:body.index("\n    }\n") ]
    return {case: int(value, 16) for case, value in re.findall(r"case \.(\w+): return 0x([0-9a-f]{6})", body)}


def _luminance(hex_value: int) -> float:
    def channel(c: int) -> float:
        c /= 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    return (0.2126 * channel(hex_value >> 16) + 0.7152 * channel((hex_value >> 8) & 0xff)
            + 0.0722 * channel(hex_value & 0xff))


def test_classic_is_the_default_and_unchanged():
    assert "case classic, daybreak, tide, dusk" in THEME
    assert "flatMap(HarborSkin.init(rawValue:)) ?? .classic" in THEME
    assert _table("accent")["classic"] == 0xffffff
    assert _table("selected")["classic"] == 0xf2f2f2      # white 0.95, as the chips and switch were
    assert _table("raised")["classic"] == 0x0b0b0b        # white 0.043, as the cards were
    assert "colors: [Color.white, Color(white: 0.85).opacity(0.55), Color(white: 0.7).opacity(0)]" in THEME
    # The surface and status never follow a skin.
    assert "static let surface = Color.black" in THEME
    assert "static let warn = Color(nsColor: HarborInk.rgb(HarborInk.attention.dark))" in THEME


def test_black_text_reads_on_every_selected_fill_and_cards_stay_near_black():
    selected, raised = _table("selected"), _table("raised")
    assert set(selected) == set(raised) == {"classic", "daybreak", "tide", "dusk"}
    for skin, value in selected.items():
        assert (_luminance(value) + 0.05) / 0.05 >= 13, skin
    for skin, value in raised.items():
        assert _luminance(value) < 0.006, skin


def test_a_new_skin_is_seen_at_once_and_rebuilds_the_panel():
    assert "UserDefaults.standard.addObserver(self, forKeyPath: HarborSkin.key" in THEME
    assert "UserDefaults.standard.addObserver(self, forKeyPath: HarborSkin.decalKey" in THEME
    assert "scale = nil; chosenSkin = nil; decalShown = nil; generation &+= 1" in THEME
    assert 'private var renderKey: String { "\\(textSize)-\\(contrastTick)-\\(skin)-\\(showsDecal)" }' in OVERLAY
    assert "NotchSettingsRow(\"Skin\"" in GENERAL and "ForEach(HarborSkin.allCases" in GENERAL


def test_the_decal_is_opt_in_quiet_and_still_with_reduce_motion():
    assert "@AppStorage(HarborSkin.decalKey) private var showsDecal = false" in OVERLAY
    assert "@AppStorage(HarborSkin.decalKey) private var showsDecal = false" in GENERAL
    assert "SkinDecal(skin: HarborSkin(rawValue: skin) ?? .classic, animated: !reduceMotion)" in OVERLAY
    assert "paused: !animated" in DECAL and "animated ? timeline.date.timeIntervalSinceReferenceDate : nil" in DECAL
    assert ".allowsHitTesting(false)" in DECAL and ".accessibilityHidden(true)" in DECAL
    # Across the whole surface, not one corner, and cards let it through.
    assert ".background {\n            if showsDecal {" in OVERLAY
    assert "guard HarborSkin.showsDecal else { return skin.color(skin.raised) }" in THEME
    swell = float(re.search(r"static let swellStrength: Double = ([\d.]+)", DECAL).group(1))
    speed = float(re.search(r"static let driftSpeed: Double = ([\d.]+)", DECAL).group(1))
    assert swell <= 0.1 and speed <= 3
    assert "sin(2 * .pi * (seconds / 10 - Double(y) / 180))" in DECAL
    # Water only: Harbor's mark is not drawn on the panel.
    assert "markSize" not in DECAL and "sunDrop" not in DECAL


def test_the_decal_clock_wraps_without_a_jump():
    """Time is wrapped to keep the sums small. The wrap must be a whole number of drift
    cycles (one pattern span at the drift speed) and of the ten-second brightening, or
    every row snaps sideways when it wraps."""
    pairs = re.search(r"static let rowPattern: \[\(length: CGFloat, gap: CGFloat\)\] = \[(.*)\]", DECAL).group(1)
    span = sum(float(n) for n in re.findall(r"[\d.]+", pairs))
    speed = float(re.search(r"static let driftSpeed: Double = ([\d.]+)", DECAL).group(1))
    wrap = float(re.search(r"static let wrapSeconds: Double = ([\d.]+)", DECAL).group(1))
    assert "time.map { $0.truncatingRemainder(dividingBy: wrapSeconds) }" in DECAL
    assert (wrap * speed) % span == 0, (wrap, speed, span)
    assert wrap % 10 == 0
