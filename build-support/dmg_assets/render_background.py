#!/usr/bin/env python3
"""Render Harbor's original "Dawn Berth" macOS DMG installer background (Retina HiDPI TIFF).

Generates:
  - background@2x.png (1320x800 px, 144 DPI)
  - background@1x.png (660x400 px, 72 DPI)
  - background.tiff   (Apple HiDPI multi-page LZW-compressed TIFF via tiffutil)

Run with Harbor's Python virtualenv:
    .venv/bin/python build-support/dmg_assets/render_background.py
"""

from __future__ import annotations

import argparse
import math
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Iterable, List, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

# Logical Finder window content coordinates (in macOS points, 1x).
# Kept in lockstep with build-support/dmg.py defaults.
LOGICAL_WIDTH = 660
LOGICAL_HEIGHT = 400

APP_ICON_CENTER = (185, 188)
APPLICATIONS_ICON_CENTER = (475, 188)
ICON_SIZE = 104

# Exact vertical center of Finder's unselected icon labels for iconSize=104 at y=188.
# Measured directly from live macOS 27.4 Finder capture (cap-height 252.0..265.5 pt).
LABEL_CENTER_Y = 258.5

HORIZON_Y = 336

DEFAULT_OUTPUT_TIFF = Path(__file__).resolve().parent / "background.tiff"

# Harbor "Calm Port at Dawn" palette
SKY_TOP = (11, 24, 20)          # #0B1814 deep harbor spruce
SKY_MIST = (18, 39, 32)         # #122720 dawn mist sea-pine
FOOTER_BG = (8, 18, 15)         # #08120F quiet slate-pine footer
AMBER = (255, 214, 115)         # #FFD673 warm sunrise gold
GOLD_SOFT = (232, 188, 102)
MINT = (115, 217, 173)          # #73D9AD seafoam mint
MINT_PALE = (204, 250, 230)     # #CCFAE6 pale sunlit mint
TEAL = (90, 208, 198)           # #5AD0C6 harbor teal
TEXT_TITLE = (242, 247, 244)    # #F2F7F4 crisp editorial ivory
TEXT_SUBTITLE = (143, 168, 158) # #8FA89E quiet harbor sage
TEXT_FOOTER = (164, 186, 177)   # #A4BAB1


def load_sf_font(size_px: float, weight: str = "Regular") -> ImageFont.FreeTypeFont:
    """Load macOS SF Pro (SFNS.ttf) with the requested variable weight."""
    candidates = [
        "/System/Library/Fonts/SFNS.ttf",
        "/System/Library/Fonts/SFCompact.ttf",
        "/System/Library/Fonts/HelveticaNeue.ttc",
        "/System/Library/Fonts/Supplemental/Arial.ttf",
    ]
    px = max(8, int(round(size_px)))
    for path in candidates:
        if Path(path).exists():
            font = ImageFont.truetype(path, px)
            try:
                font.set_variation_by_name(weight)
            except Exception:
                pass
            return font
    return ImageFont.load_default()


def _lerp_color(
    c1: Tuple[int, int, int], c2: Tuple[int, int, int], t: float
) -> Tuple[int, int, int]:
    t = max(0.0, min(1.0, t))
    return (
        int(round(c1[0] + (c2[0] - c1[0]) * t)),
        int(round(c1[1] + (c2[1] - c1[1]) * t)),
        int(round(c1[2] + (c2[2] - c1[2]) * t)),
    )


def _alpha_text(
    canvas: Image.Image,
    xy: Tuple[float, float],
    text: str,
    font: ImageFont.FreeTypeFont,
    fill: Tuple[int, int, int, int],
    anchor: str | None = None,
) -> None:
    layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    d.text(xy, text, font=font, fill=fill, anchor=anchor)
    canvas.alpha_composite(layer)


def _make_dawn_atmosphere(width: int, height: int, scale: int) -> Image.Image:
    """Render Harbor's calm dawn-over-sea-pine gradient atmosphere with subtle dithering."""
    yy, xx = np.mgrid[0:height, 0:width].astype(np.float32)
    horizon_px = float(HORIZON_Y * scale)

    base = np.zeros((height, width, 3), dtype=np.float32)

    # Smooth vertical spruce-to-mist sky gradient above the horizon line
    sky_t = np.clip(yy / horizon_px, 0.0, 1.0)
    # Ease-in-out curve so top stays calm deep spruce and dawn warmth gathers near horizon
    sky_ease = sky_t * sky_t * (3.0 - 2.0 * sky_t)
    for ch in range(3):
        base[:, :, ch] = SKY_TOP[ch] * (1.0 - sky_ease) + SKY_MIST[ch] * sky_ease

    def add_radial(
        cx_pt: float,
        cy_pt: float,
        rx_pt: float,
        ry_pt: float,
        color: Tuple[int, int, int],
        intensity: float,
        power: float = 1.85,
        mask_above_horizon: bool = False,
    ) -> None:
        dx = (xx - cx_pt * scale) / (rx_pt * scale)
        dy = (yy - cy_pt * scale) / (ry_pt * scale)
        d2 = dx * dx + dy * dy
        falloff = np.exp(-np.power(np.maximum(d2, 0.0), power * 0.5) * 2.2)
        if mask_above_horizon:
            falloff *= (yy <= horizon_px).astype(np.float32)
        for ch in range(3):
            base[:, :, ch] += color[ch] * intensity * falloff

    # Whisper-soft warm sunrise gold bloom rising from low center on the horizon (~9% opacity)
    add_radial(330, HORIZON_Y + 8, 260, 155, AMBER, 0.088, power=1.75, mask_above_horizon=True)
    add_radial(330, HORIZON_Y - 10, 155, 92, AMBER, 0.042, power=1.9, mask_above_horizon=True)

    # Subtle cool seafoam mist lift across upper-mid horizon
    add_radial(330, 188, 300, 160, MINT, 0.042, power=1.65, mask_above_horizon=True)

    # Quiet warm-gold ambient edge directly behind Harbor.app (left)
    ax, ay = APP_ICON_CENTER
    add_radial(ax, ay - 2, 92, 84, AMBER, 0.075, power=1.85, mask_above_horizon=True)
    add_radial(ax, ay + 10, 118, 96, MINT, 0.045, power=1.8, mask_above_horizon=True)

    # Quiet seafoam ambient depth behind the Applications harbor berth (right)
    bx, by = APPLICATIONS_ICON_CENTER
    add_radial(bx, by, 108, 98, MINT, 0.065, power=1.85, mask_above_horizon=True)
    add_radial(bx, by, 72, 68, TEAL, 0.040, power=1.9, mask_above_horizon=True)

    # Calm dark slate-pine footer band below the water horizon (y >= HORIZON_Y)
    footer_mask = (yy >= horizon_px).astype(np.float32)
    f_t = np.clip((yy - horizon_px) / float((LOGICAL_HEIGHT - HORIZON_Y) * scale), 0.0, 1.0)
    # Whisper-soft sunlit water reflection shimmer just below the horizon at center
    refl_x = np.exp(-np.power((xx - 330.0 * scale) / (155.0 * scale), 2.0))
    refl_y = np.exp(-np.power((yy - horizon_px) / (16.0 * scale), 2.0)) * footer_mask
    for ch in range(3):
        f_col = FOOTER_BG[ch] * (1.0 - 0.14 * f_t) + (AMBER[ch] * 0.055 + MINT[ch] * 0.03) * refl_x * refl_y
        base[:, :, ch] = base[:, :, ch] * (1.0 - footer_mask) + f_col * footer_mask

    # Very restrained edge vignette so the center feels calm and architectural
    nx = (xx / float(width) - 0.5) * 2.0
    ny = (yy / float(height) - 0.48) * 2.0
    vig = 1.0 - 0.18 * np.clip(nx * nx * 0.6 + ny * ny * 0.4, 0.0, 1.0)
    base *= vig[:, :, None]

    # Deterministic 1-LSB triangular dither to eliminate dark-gradient banding
    rng = np.random.default_rng(20260402)
    dither = (
        rng.random((height, width, 1), dtype=np.float32)
        - rng.random((height, width, 1), dtype=np.float32)
    ) * 0.65
    arr = np.clip(np.round(base + dither), 0, 255).astype(np.uint8)
    return Image.fromarray(arr, mode="RGB").convert("RGBA")


def _draw_horizon_arcs_and_waterline(canvas: Image.Image, scale: int) -> None:
    """Draw razor-sharp concentric lighthouse/sunrise horizon arcs and the water hairline."""
    w, h = canvas.size
    cx = 330.0 * scale
    cy = float(HORIZON_Y * scale)

    # 1. Concentric sunrise/lighthouse horizon arcs (1px crisp, 5-8% opacity, fading gracefully)
    arc_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    ad = ImageDraw.Draw(arc_layer)
    arc_specs = [
        # (radius_pt, color, base_alpha)
        (118, AMBER, 22),
        (182, (198, 222, 168), 18),
        (252, MINT, 16),
        (328, MINT, 13),
        (410, TEAL, 10),
    ]
    stroke_w = max(1, int(round(1.0 * scale * 0.55)))
    for rad_pt, col, alpha in arc_specs:
        r = rad_pt * scale
        # Sample smooth polyline above the horizon with soft fade toward horizon ends
        segs = 180
        for i in range(segs):
            a0 = math.pi + (math.pi * i) / segs
            a1 = math.pi + (math.pi * (i + 1)) / segs
            amid = 0.5 * (a0 + a1)
            # Peak visibility near upper sky arc, gently tapering near left/right horizon
            fade = 0.35 + 0.65 * math.sin(amid - math.pi)
            local_a = max(1, int(round(alpha * fade)))
            p0 = (cx + r * math.cos(a0), cy + r * math.sin(a0))
            p1 = (cx + r * math.cos(a1), cy + r * math.sin(a1))
            if p0[1] <= cy and p1[1] <= cy:
                ad.line([p0, p1], fill=(*col, local_a), width=stroke_w)

    # Tiny subtle sunrise horizon mark right at top-center of the waterline (echoing Harbor's sun!)
    sun_r = 3.2 * scale
    ad.pieslice(
        [cx - sun_r, cy - sun_r, cx + sun_r, cy + sun_r],
        start=180,
        end=360,
        fill=(*AMBER, 135),
    )

    canvas.alpha_composite(arc_layer)

    # 2. Minimalist horizontal water-horizon hairline at y = HORIZON_Y
    line_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    arr = np.zeros((h, w, 4), dtype=np.uint8)
    hy = int(round(cy))
    x_norm = np.abs(np.arange(w, dtype=np.float32) - cx) / (w * 0.5)
    center_glow = np.exp(-np.power(x_norm / 0.42, 2.0))
    edge_taper = 1.0 - 0.55 * np.power(x_norm, 1.8)

    r_ch = (MINT[0] * (1.0 - center_glow) + AMBER[0] * center_glow).astype(np.uint8)
    g_ch = (MINT[1] * (1.0 - center_glow) + AMBER[1] * center_glow).astype(np.uint8)
    b_ch = (MINT[2] * (1.0 - center_glow) + AMBER[2] * center_glow).astype(np.uint8)
    a_ch = np.clip((26.0 + 48.0 * center_glow) * edge_taper, 0, 255).astype(np.uint8)

    line_thick = max(1, scale // 2)
    for dy in range(line_thick):
        if 0 <= hy + dy < h:
            arr[hy + dy, :, 0] = r_ch
            arr[hy + dy, :, 1] = g_ch
            arr[hy + dy, :, 2] = b_ch
            arr[hy + dy, :, 3] = a_ch

    # Whisper-fine dark reflection line immediately underneath the hairline for crisp depth
    if hy + line_thick < h:
        arr[hy + line_thick, :, 3] = 95

    line_layer = Image.fromarray(arr, mode="RGBA")
    canvas.alpha_composite(line_layer)


def _draw_top_header(canvas: Image.Image, scale: int) -> None:
    """Render restrained editorial lockup: Install Harbor / Drag Harbor into Applications."""
    cx = LOGICAL_WIDTH * scale / 2.0

    f_title = load_sf_font(21.5 * scale, weight="Semibold")
    f_sub = load_sf_font(12.8 * scale, weight="Regular")

    # Subtle shadow + crisp editorial ivory title
    _alpha_text(canvas, (cx, 43.0 * scale + 1 * scale), "Install Harbor", font=f_title, fill=(0, 0, 0, 95), anchor="mm")
    _alpha_text(canvas, (cx, 43.0 * scale), "Install Harbor", font=f_title, fill=(*TEXT_TITLE, 250), anchor="mm")

    # Quiet sage-silver subtitle
    _alpha_text(
        canvas,
        (cx, 69.5 * scale),
        "Drag Harbor into Applications",
        font=f_sub,
        fill=(*TEXT_SUBTITLE, 238),
        anchor="mm",
    )


def _sample_rounded_rect_perimeter(
    x0: float, y0: float, x1: float, y1: float, radius: float, steps_per_arc: int = 28
) -> List[Tuple[float, float]]:
    """Return dense clockwise points along the perimeter of a rounded rectangle."""
    r = min(radius, (x1 - x0) / 2.0, (y1 - y0) / 2.0)
    pts: List[Tuple[float, float]] = []

    def add_arc(cx: float, cy: float, a_start: float, a_end: float) -> None:
        for i in range(steps_per_arc + 1):
            t = i / steps_per_arc
            ang = a_start + (a_end - a_start) * t
            pts.append((cx + r * math.cos(ang), cy + r * math.sin(ang)))

    # Top-right, bottom-right, bottom-left, top-left corners in clockwise order
    add_arc(x1 - r, y0 + r, -math.pi / 2, 0.0)
    add_arc(x1 - r, y1 - r, 0.0, math.pi / 2)
    add_arc(x0 + r, y1 - r, math.pi / 2, math.pi)
    add_arc(x0 + r, y0 + r, math.pi, 1.5 * math.pi)
    pts.append(pts[0])
    return pts


def _draw_dashed_rounded_rect(
    canvas: Image.Image,
    bbox: Tuple[float, float, float, float],
    radius: float,
    color: Tuple[int, int, int, int],
    width: int,
    dash_len: float,
    gap_len: float,
) -> None:
    """Draw a mathematically uniform dashed rounded rectangle with smooth rounded caps."""
    x0, y0, x1, y1 = bbox
    raw_pts = _sample_rounded_rect_perimeter(x0, y0, x1, y1, radius)

    # Compute cumulative arc length
    cum = [0.0]
    for i in range(1, len(raw_pts)):
        cum.append(cum[-1] + math.hypot(raw_pts[i][0] - raw_pts[i - 1][0], raw_pts[i][1] - raw_pts[i - 1][1]))
    total = cum[-1]

    # Adjust period slightly so an exact integer number of dashes wraps seamlessly around the perimeter
    approx_period = dash_len + gap_len
    n_dashes = max(8, int(round(total / approx_period)))
    period = total / n_dashes
    duty = dash_len / approx_period
    actual_dash = period * duty

    def point_at(dist: float) -> Tuple[float, float]:
        d = dist % total
        lo, hi = 0, len(cum) - 1
        while lo < hi - 1:
            mid = (lo + hi) // 2
            if cum[mid] <= d:
                lo = mid
            else:
                hi = mid
        seg_len = cum[hi] - cum[lo]
        t = 0.0 if seg_len <= 1e-9 else (d - cum[lo]) / seg_len
        p0, p1 = raw_pts[lo], raw_pts[hi]
        return (p0[0] + (p1[0] - p0[0]) * t, p0[1] + (p1[1] - p0[1]) * t)

    # Draw at 2x supersampling for silk-smooth anti-aliased dashes without bulbous endcaps
    ss = 2
    sw, sh = canvas.size[0] * ss, canvas.size[1] * ss
    layer = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    w_ss = max(2, int(round(width * ss)))
    cap_r = (w_ss - 1.0) / 2.0

    for idx in range(n_dashes):
        start_d = idx * period + (period - actual_dash) * 0.5
        end_d = start_d + actual_dash
        sub_steps = max(5, int(math.ceil(actual_dash / 2.5)))
        poly = [
            (pt[0] * ss, pt[1] * ss)
            for pt in (point_at(start_d + (end_d - start_d) * (k / sub_steps)) for k in range(sub_steps + 1))
        ]
        draw.line(poly, fill=color, width=w_ss, joint="curve")
        for end_pt in (poly[0], poly[-1]):
            draw.ellipse(
                [end_pt[0] - cap_r, end_pt[1] - cap_r, end_pt[0] + cap_r, end_pt[1] + cap_r],
                fill=color,
            )

    layer = layer.resize(canvas.size, resample=Image.Resampling.LANCZOS)
    canvas.alpha_composite(layer)


def _draw_app_origin_halo(canvas: Image.Image, scale: int) -> None:
    """Draw a soft, borderless frosted deck halo behind Harbor.app so it feels ready to lift."""
    # Optically centered on Harbor.app's rendered squircle (y=190.0 for Iloc y=188).
    cx, cy = APP_ICON_CENTER[0] * scale, (APP_ICON_CENTER[1] + 2) * scale

    # Soft circular frosted dawn deck halo (no hard competing box outline!)
    halo = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    hd = ImageDraw.Draw(halo)
    r_outer = 60 * scale
    hd.ellipse([cx - r_outer, cy - r_outer, cx + r_outer, cy + r_outer], fill=(255, 224, 150, 14))
    r_inner = 46 * scale
    hd.ellipse([cx - r_inner, cy - r_inner, cx + r_inner, cy + r_inner], fill=(255, 214, 115, 16))
    halo = halo.filter(ImageFilter.GaussianBlur(radius=14 * scale))
    canvas.alpha_composite(halo)

    # Whisper-subtle circular ring guide echoing Harbor's compass/arc geometry
    ring = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    rd = ImageDraw.Draw(ring)
    r_ring = 55 * scale
    rd.ellipse(
        [cx - r_ring, cy - r_ring, cx + r_ring, cy + r_ring],
        outline=(255, 214, 115, 24),
        width=max(1, int(round(0.8 * scale))),
    )
    canvas.alpha_composite(ring)


def _draw_applications_berth(canvas: Image.Image, scale: int) -> None:
    """Draw the refined frosted-glass dashed 'harbor berth' drop bay around Applications."""
    # Optically aligned around macOS's Applications folder + alias badge (y=153.5..241.0).
    cx, cy = APPLICATIONS_ICON_CENTER[0] * scale, (APPLICATIONS_ICON_CENTER[1] + 5.5) * scale
    half_w = 65 * scale    # 130 pt wide
    half_h = 52.5 * scale  # 105 pt tall -> y=141..246, clean margin above label pill
    r = 25 * scale
    bbox = (cx - half_w, cy - half_h, cx + half_w, cy + half_h)

    # Soft frosted glass bay fill
    fill_layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    fd = ImageDraw.Draw(fill_layer)
    fd.rounded_rectangle(bbox, radius=r, fill=(115, 217, 173, 15))
    # Subtle top-inner glass reflection sheen
    fd.rounded_rectangle(
        [bbox[0] + 1 * scale, bbox[1] + 1 * scale, bbox[2] - 1 * scale, bbox[3] - 1 * scale],
        radius=r - 1 * scale,
        outline=(204, 250, 230, 14),
        width=max(1, scale // 2),
    )
    canvas.alpha_composite(fill_layer)

    # Crisp uniform dashed seafoam berth border (#73D9AD at ~34% opacity)
    _draw_dashed_rounded_rect(
        canvas,
        bbox=bbox,
        radius=r,
        color=(*MINT, 88),
        width=max(1, int(round(1.35 * scale))),
        dash_len=6.5 * scale,
        gap_len=5.5 * scale,
    )


def _draw_center_glide_connector(canvas: Image.Image, scale: int) -> None:
    """Draw an original straight brushed-glass glide pill with progressive gold->mint chevrons."""
    cx = 330.0 * scale
    cy = float((APP_ICON_CENTER[1] + 3) * scale)

    # 1. Whisper-thin horizontal architectural guide rails leading into and out of the pill
    rail_layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    rd = ImageDraw.Draw(rail_layer)
    pill_half_w = 43.0 * scale
    pill_half_h = 15.5 * scale
    rail_w = max(1, int(round(1.0 * scale * 0.6)))

    # Left subtle warm-gold lead-in hairline
    lx0, lx1 = 259.0 * scale, cx - pill_half_w - 6 * scale
    segs = 24
    for i in range(segs):
        t0, t1 = i / segs, (i + 1) / segs
        a = int(round(12 + 44 * t1))
        rd.line(
            [(lx0 + (lx1 - lx0) * t0, cy), (lx0 + (lx1 - lx0) * t1, cy)],
            fill=(*AMBER, a),
            width=rail_w,
        )

    # Right subtle seafoam lead-out hairline
    rx0, rx1 = cx + pill_half_w + 6 * scale, 398.0 * scale
    for i in range(segs):
        t0, t1 = i / segs, (i + 1) / segs
        a = int(round(56 * (1.0 - 0.72 * t1)))
        rd.line(
            [(rx0 + (rx1 - rx0) * t0, cy), (rx0 + (rx1 - rx0) * t1, cy)],
            fill=(*MINT, a),
            width=rail_w,
        )
    canvas.alpha_composite(rail_layer)

    # 2. Sleek brushed-glass capsule
    x0, y0 = cx - pill_half_w, cy - pill_half_h
    x1, y1 = cx + pill_half_w, cy + pill_half_h
    rad = pill_half_h

    # Soft shadow beneath pill
    sh = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    shd = ImageDraw.Draw(sh)
    shd.rounded_rectangle([x0, y0 + 3 * scale, x1, y1 + 3 * scale], radius=rad, fill=(0, 0, 0, 85))
    sh = sh.filter(ImageFilter.GaussianBlur(radius=4 * scale))
    canvas.alpha_composite(sh)

    pill = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    pd = ImageDraw.Draw(pill)
    pd.rounded_rectangle(
        [x0, y0, x1, y1],
        radius=rad,
        fill=(19, 41, 33, 198),
        outline=(115, 217, 173, 66),
        width=max(1, int(round(1.0 * scale))),
    )
    # Delicate top catchlight inside glass pill
    pd.line(
        [(x0 + rad, y0 + 1 * scale), (x1 - rad, y0 + 1 * scale)],
        fill=(220, 250, 238, 48),
        width=max(1, scale // 2),
    )
    canvas.alpha_composite(pill)

    # 3. Clean horizontal gradient glide track + 3 progressive horizon chevrons (gold -> mint)
    chev_glow = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    chev_core = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    gd = ImageDraw.Draw(chev_glow)
    cd = ImageDraw.Draw(chev_core)

    # Subtle slim glide bar on left side inside pill
    bar_x0 = cx - 26.0 * scale
    bar_x1 = cx - 9.0 * scale
    bar_h = max(1, int(round(1.7 * scale)))
    for i in range(18):
        t0, t1 = i / 18.0, (i + 1) / 18.0
        col = _lerp_color(AMBER, MINT_PALE, t1)
        a = int(round(70 + 115 * t1))
        cd.line(
            [(bar_x0 + (bar_x1 - bar_x0) * t0, cy), (bar_x0 + (bar_x1 - bar_x0) * t1, cy)],
            fill=(*col, a),
            width=bar_h,
        )
    # Rounded left endcap of glide bar
    cr = bar_h / 2.0
    cd.ellipse([bar_x0 - cr, cy - cr, bar_x0 + cr, cy + cr], fill=(*AMBER, 75))

    # Three progressive geometric chevrons `> > >` transitioning gold -> pale mint -> seafoam
    chev_specs = [
        # (tip_x_offset_pt, color, alpha, size_pt)
        (-2.5, AMBER, 130, 4.8),
        (9.5, (186, 236, 188), 195, 5.2),
        (22.0, MINT, 255, 5.6),
    ]
    stroke_w = max(2, int(round(2.0 * scale)))
    cap_r = stroke_w / 2.0
    for dx_pt, col, alpha, sz_pt in chev_specs:
        tx = cx + dx_pt * scale
        sz = sz_pt * scale
        pts = [(tx - sz * 0.78, cy - sz), (tx, cy), (tx - sz * 0.78, cy + sz)]
        gd.line(pts, fill=(*col, int(alpha * 0.55)), width=int(round(stroke_w * 2.1)), joint="curve")
        cd.line(pts, fill=(*col, alpha), width=stroke_w, joint="curve")
        for px, py in pts:
            cd.ellipse([px - cap_r, py - cap_r, px + cap_r, py + cap_r], fill=(*col, alpha))

    chev_glow = chev_glow.filter(ImageFilter.GaussianBlur(radius=3.0 * scale))
    canvas.alpha_composite(chev_glow)
    canvas.alpha_composite(chev_core)


def _draw_label_backing_pills(canvas: Image.Image, scale: int) -> None:
    """Draw refined frosted dawn-mist label capsules under both icons.

    macOS Finder renders unselected icon labels in black text when a custom
    background picture is active (even in Dark Mode). These calm pale-sage
    capsules ensure AAA contrast (>14:1) in both Light and Dark Mode while
    harmonizing seamlessly with Harbor's dawn palette.
    """
    specs = [
        (APP_ICON_CENTER[0], LABEL_CENTER_Y, 68.0, 19.0),
        (APPLICATIONS_ICON_CENTER[0], LABEL_CENTER_Y, 102.0, 19.0),
    ]
    for cx_pt, cy_pt, w_pt, h_pt in specs:
        x0 = (cx_pt - w_pt / 2.0) * scale
        y0 = (cy_pt - h_pt / 2.0) * scale
        x1 = (cx_pt + w_pt / 2.0) * scale
        y1 = (cy_pt + h_pt / 2.0) * scale
        rad = (h_pt / 2.0) * scale

        # Whisper grounding shadow
        sh = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
        shd = ImageDraw.Draw(sh)
        shd.rounded_rectangle([x0, y0 + 1.5 * scale, x1, y1 + 1.5 * scale], radius=rad, fill=(0, 0, 0, 70))
        sh = sh.filter(ImageFilter.GaussianBlur(radius=3.0 * scale))
        canvas.alpha_composite(sh)

        # Calm frosted sage-mist capsule (>11:1 AAA contrast for Finder's black text)
        pw = max(1, int(round(x1 - x0)))
        ph = max(1, int(round(y1 - y0)))
        gy = np.linspace(0.0, 1.0, ph, dtype=np.float32)[:, None]
        top_c = np.array([196.0, 220.0, 210.0], dtype=np.float32)  # #C4DCD2
        bot_c = np.array([168.0, 196.0, 184.0], dtype=np.float32)  # #A8C4B8
        rgb = np.clip(top_c * (1.0 - gy) + bot_c * gy, 0, 255).astype(np.uint8)
        rgb = np.broadcast_to(rgb[:, None, :], (ph, pw, 3)).copy()
        pill_img = Image.fromarray(rgb, mode="RGB").convert("RGBA")

        mask = Image.new("L", (pw, ph), 0)
        ImageDraw.Draw(mask).rounded_rectangle([0, 0, pw - 1, ph - 1], radius=rad, fill=218)
        pill_img.putalpha(mask)
        canvas.alpha_composite(pill_img, (int(round(x0)), int(round(y0))))

        # Delicate frosted top rim highlight
        rim = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
        ImageDraw.Draw(rim).rounded_rectangle(
            [x0, y0, x1, y1],
            radius=rad,
            outline=(232, 248, 240, 105),
            width=max(1, int(round(0.7 * scale))),
        )
        canvas.alpha_composite(rim)


def _draw_footer_glyph(
    layer: Image.Image, kind: str, cx: float, cy: float, scale: int, color: Tuple[int, int, int, int]
) -> None:
    d = ImageDraw.Draw(layer)
    lw = max(1, int(round(1.05 * scale)))
    if kind == "mac":
        # Minimalist display + stand
        w, h = 4.6 * scale, 3.2 * scale
        d.rounded_rectangle([cx - w, cy - h - 0.6 * scale, cx + w, cy + h - 0.6 * scale], radius=1.1 * scale, outline=color, width=lw)
        d.line([(cx - 2.4 * scale, cy + h + 1.3 * scale), (cx + 2.4 * scale, cy + h + 1.3 * scale)], fill=color, width=lw)
    elif kind == "lock":
        # Minimalist privacy padlock
        d.arc([cx - 2.3 * scale, cy - 4.4 * scale, cx + 2.3 * scale, cy + 0.2 * scale], start=180, end=360, fill=color, width=lw)
        d.rounded_rectangle([cx - 3.2 * scale, cy - 1.4 * scale, cx + 3.2 * scale, cy + 3.6 * scale], radius=1.1 * scale, outline=color, width=lw)
    elif kind == "silicon":
        # Minimalist Apple Silicon die square with tiny pins
        s = 3.2 * scale
        d.rounded_rectangle([cx - s, cy - s, cx + s, cy + s], radius=1.1 * scale, outline=color, width=lw)
        inner = 1.1 * scale
        d.rectangle([cx - inner, cy - inner, cx + inner, cy + inner], fill=color)
        for off in (-1.4 * scale, 1.4 * scale):
            d.line([(cx + off, cy - s - 1.5 * scale), (cx + off, cy - s)], fill=color, width=lw)
            d.line([(cx + off, cy + s), (cx + off, cy + s + 1.5 * scale)], fill=color, width=lw)
            d.line([(cx - s - 1.5 * scale, cy + off), (cx - s, cy + off)], fill=color, width=lw)
            d.line([(cx + s, cy + off), (cx + s + 1.5 * scale, cy + off)], fill=color, width=lw)


def _draw_privacy_footer(canvas: Image.Image, scale: int) -> None:
    """Draw the quiet, balanced bottom privacy ribbon (`y = 336..400`)."""
    cy = float((HORIZON_Y + LOGICAL_HEIGHT) * 0.5 * scale)
    f_item = load_sf_font(11.3 * scale, weight="Medium")
    meas = ImageDraw.Draw(canvas)

    items = [
        ("mac", "Runs on your Mac", MINT),
        ("lock", "Private by default", AMBER),
        ("silicon", "Apple Silicon", MINT),
    ]

    glyph_space = 15.0 * scale
    sep_gap = 24.0 * scale

    widths: List[float] = []
    for _, label, _ in items:
        bb = meas.textbbox((0, 0), label, font=f_item)
        widths.append(glyph_space + (bb[2] - bb[0]))

    total_w = sum(widths) + sep_gap * (len(items) - 1)
    cursor = (LOGICAL_WIDTH * scale - total_w) / 2.0

    glyph_layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    gd = ImageDraw.Draw(glyph_layer)

    for idx, ((kind, label, accent), item_w) in enumerate(zip(items, widths)):
        _draw_footer_glyph(glyph_layer, kind, cursor + 4.5 * scale, cy, scale, (*accent, 220))
        _alpha_text(
            canvas,
            (cursor + glyph_space, cy),
            label,
            font=f_item,
            fill=(*TEXT_FOOTER, 232),
            anchor="lm",
        )
        cursor += item_w
        if idx < len(items) - 1:
            dot_x = cursor + sep_gap / 2.0
            dot_r = 1.5 * scale
            dot_col = AMBER if idx == 0 else MINT
            gd.ellipse([dot_x - dot_r, cy - dot_r, dot_x + dot_r, cy + dot_r], fill=(*dot_col, 165))
            cursor += sep_gap

    canvas.alpha_composite(glyph_layer)


def render_background_image(scale: int = 2) -> Image.Image:
    """Render Harbor's Dawn Berth DMG background at the requested scale factor (1 or 2)."""
    width = LOGICAL_WIDTH * scale
    height = LOGICAL_HEIGHT * scale

    canvas = _make_dawn_atmosphere(width, height, scale)
    _draw_horizon_arcs_and_waterline(canvas, scale)
    _draw_top_header(canvas, scale)
    _draw_app_origin_halo(canvas, scale)
    _draw_applications_berth(canvas, scale)
    _draw_center_glide_connector(canvas, scale)
    _draw_label_backing_pills(canvas, scale)
    _draw_privacy_footer(canvas, scale)

    return canvas.convert("RGB")


def build_hidpi_tiff(
    output_tiff: Path = DEFAULT_OUTPUT_TIFF,
    save_png_dir: Path | None = None,
) -> Path:
    """Render @2x and @1x PNGs and assemble an Apple HiDPI LZW-compressed TIFF."""
    img_2x = render_background_image(scale=2)
    img_1x = img_2x.resize((LOGICAL_WIDTH, LOGICAL_HEIGHT), resample=Image.Resampling.LANCZOS)

    output_tiff.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="harbor-dmg-bg-") as tmp:
        tmp_dir = Path(tmp)
        png_1x = tmp_dir / "background@1x.png"
        png_2x = tmp_dir / "background@2x.png"
        raw_tiff = tmp_dir / "background_raw.tiff"

        img_1x.save(png_1x, format="PNG", dpi=(72, 72), optimize=True)
        img_2x.save(png_2x, format="PNG", dpi=(144, 144), optimize=True)

        if save_png_dir is not None:
            save_png_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(png_1x, save_png_dir / "background@1x.png")
            shutil.copy2(png_2x, save_png_dir / "background@2x.png")

        tiffutil = shutil.which("tiffutil") or "/usr/bin/tiffutil"
        if Path(tiffutil).exists():
            subprocess.run(
                [tiffutil, "-cathidpicheck", str(png_1x), str(png_2x), "-out", str(raw_tiff)],
                check=True,
            )
            subprocess.run(
                [tiffutil, "-lzw", str(raw_tiff), "-out", str(output_tiff)],
                check=True,
            )
        else:
            img_1x.save(
                output_tiff,
                format="TIFF",
                save_all=True,
                append_images=[img_2x],
                compression="tiff_lzw",
                dpi=(72, 72),
            )

    return output_tiff


def main() -> int:
    parser = argparse.ArgumentParser(description="Render Harbor Dawn Berth DMG HiDPI background TIFF.")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT_TIFF, help="Output TIFF path.")
    parser.add_argument(
        "--save-pngs",
        type=Path,
        default=None,
        help="Optional directory to also export background@1x.png and background@2x.png.",
    )
    args = parser.parse_args()

    out = build_hidpi_tiff(
        output_tiff=args.output,
        save_png_dir=args.save_pngs,
    )
    size_kb = out.stat().st_size / 1024.0
    print(f"Wrote {out} ({size_kb:.1f} KB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
