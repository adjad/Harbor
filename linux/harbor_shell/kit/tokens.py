"""Design tokens, the same values as the Mac app's Theme.swift, and the CSS made from them.

Sizes are in logical pixels, which match the Mac's points. Pages style themselves with the
classes written here and should not need CSS of their own; one that does can add it with
`theme.add_css(page_id, css_for)`, where `css_for` takes a `Tokens`.
"""
from __future__ import annotations

from dataclasses import dataclass

# Text roles (HarborTextRole, notch sizes). `title` is the date line on Brief and Day.
TEXT = {
    "caption": 10.0, "small": 10.5, "footnote": 11.0, "chip": 11.5, "body": 12.0, "callout": 13.0,
    "reading": 14.0, "headline": 15.0, "title": 17.0, "input": 19.0,
}
WEIGHTS = {"regular": 400, "medium": 500, "semibold": 600, "bold": 700, "heavy": 800}

TEXT_SIZES = (("Default", 1.0), ("Large", 1.15), ("Extra large", 1.3))

# The card (SurfaceLayout). The surface package holds the placement rules.
CARD_WIDTH = 640
CARD_WIDTH_WIDE = 840
CARD_RADIUS = 24
CARD_PADDING = 16

# Motion, in milliseconds (Theme.Motion).
PANEL_MS = 300
PAGE_OUT_MS = 100
PAGE_IN_DELAY_MS = 50
SETTLE_MS = 400
SLIDE_STEP = 12
PULSE_MS = 1000

ICON_BUTTON = 24
ICON_GLYPH = 12

SANS = '"Inter", "Adwaita Sans", "Cantarell", "Ubuntu Sans", "Ubuntu", "Noto Sans", sans-serif'
MONO = '"JetBrains Mono", "Adwaita Mono", "Ubuntu Sans Mono", "Ubuntu Mono", "Noto Sans Mono", "DejaVu Sans Mono", monospace'


def _white(alpha: float) -> str:
    return f"rgba(255,255,255,{alpha:g})"


def _grey(level: float) -> str:
    value = round(level * 255)
    return f"rgb({value},{value},{value})"


@dataclass(frozen=True)
class Tokens:
    """One resolved set: text scale, contrast and motion are the person's own settings."""

    scale: float = 1.0
    contrast: bool = False
    reduced_motion: bool = False

    surface = "rgb(0,0,0)"
    primary = "rgb(255,255,255)"
    warn = "#f0b45a"          # needs you
    bad = "#ff8a80"           # something failed
    ok = "#6fd69a"
    teal = "#5ad0c6"
    blue = "#7db4ff"          # a suggestion on Day
    chip_fill = _white(0.08)
    hover_fill = _white(0.14)
    card_fill = _white(0.04)
    code_fill = _white(0.06)
    raised = _grey(0.043)
    ready_fill = "rgba(240,180,90,0.035)"
    ready_stroke = "rgba(240,180,90,0.22)"

    @property
    def secondary(self) -> str:
        return _grey(0.85 if self.contrast else 0.72)

    @property
    def muted(self) -> str:
        return _grey(0.7 if self.contrast else 0.52)

    @property
    def hairline(self) -> str:
        return _white(0.28 if self.contrast else 0.12)

    @property
    def chip_stroke(self) -> str:
        return _white(0.4 if self.contrast else 0.14)

    @property
    def control_fill(self) -> str:
        return _grey(0.3 if self.contrast else 0.17)

    def px(self, size: float) -> str:
        """A font size at the person's text size."""
        return f"{size * self.scale:.4g}px"

    def ms(self, duration: int) -> str:
        return "0ms" if self.reduced_motion else f"{duration}ms"


def css(t: Tokens = Tokens()) -> str:
    """The whole stylesheet for one set of tokens."""
    out = [f"""
.harbor {{ font-family: {SANS}; font-size: {t.px(TEXT['body'])}; color: {t.primary};
  -gtk-icon-size: 12px; caret-color: {t.bad}; }}
.harbor selection {{ background-color: {_white(0.28)}; color: {t.primary}; }}
.h-surface {{ background-color: {t.surface}; border-radius: {CARD_RADIUS}px; }}
.h-surface.square {{ border-radius: 0; }}
.h-surface.outlined {{ box-shadow: inset 0 0 0 1px {t.hairline}; }}
window.h-card-window {{ background: none; box-shadow: none; border-radius: 0; }}
/* Not `none`: GTK never shows a window that draws nothing, and the strip must be there to be felt. */
window.h-sensor {{ background: {_white(0.01)}; box-shadow: none; border-radius: 0; }}
.h-notice {{ font-size: {t.px(TEXT['body'])}; color: {t.secondary}; }}
.h-notice.bad {{ color: {t.bad}; }}
.h-mono {{ font-family: {MONO}; }}
.h-tabular {{ font-feature-settings: "tnum"; }}
.h-primary {{ color: {t.primary}; }} .h-secondary {{ color: {t.secondary}; }}
.h-muted {{ color: {t.muted}; }} .h-warn {{ color: {t.warn}; }} .h-bad {{ color: {t.bad}; }}
.h-ok {{ color: {t.ok}; }} .h-blue {{ color: {t.blue}; }} .h-teal {{ color: {t.teal}; }}
.h-on-light {{ color: rgb(0,0,0); }}
.harbor link, .harbor label link {{ color: {t.blue}; text-decoration: underline; }}
.h-caps {{ letter-spacing: 1.1px; }}
"""]
    out += [f".h-text-{role} {{ font-size: {t.px(size)}; }}" for role, size in TEXT.items()]
    out += [f".h-{name} {{ font-weight: {value}; }}" for name, value in WEIGHTS.items()]
    move = f"transition: background-color {t.ms(120)} ease-out, color {t.ms(120)} ease-out, opacity {t.ms(120)} ease-out;"
    ring = f"outline: 2px solid {t.blue}; outline-offset: 1px;"
    out.append(f"""
.h-button {{ all: unset; {move} }}
.h-button:focus-visible, .h-row:focus-visible, .h-seg:focus-visible, .h-switch:focus-visible {{ {ring} }}
.h-button:disabled, .h-button.waiting {{ opacity: 0.4; }}

.h-button.quiet, .h-button.primary, .h-button.danger {{ border-radius: 999px; padding: 5px 14px;
  font-size: {t.px(TEXT['body'])}; font-weight: 500; }}
.h-button.quiet {{ background-color: {t.chip_fill}; color: {t.secondary};
  box-shadow: inset 0 0 0 1px {t.chip_stroke}; }}
.h-button.quiet:hover {{ background-color: {t.hover_fill}; color: {t.primary}; }}
.h-button.primary {{ background-color: {t.primary}; color: rgb(0,0,0); font-weight: 600; }}
.h-button.primary:hover {{ background-color: {_grey(0.88)}; }}
.h-button.danger {{ background-color: {t.bad}; color: rgb(0,0,0); font-weight: 600; }}
.h-button.danger:hover {{ background-color: #ffa39b; }}
.h-button.chip {{ border-radius: 999px; padding: 4px 10px; font-size: {t.px(TEXT['chip'])};
  font-weight: 500; background-color: {t.chip_fill}; color: {t.secondary};
  box-shadow: inset 0 0 0 1px {t.chip_stroke}; }}
.h-button.chip:hover {{ background-color: {t.hover_fill}; color: {t.primary}; }}
.h-button.chip.selected {{ background-color: {t.primary}; color: rgb(0,0,0); }}
.h-button.small {{ border-radius: 999px; padding: 3px 9px; font-size: {t.px(TEXT['small'])};
  font-weight: 500; color: {t.secondary}; box-shadow: inset 0 0 0 1px {t.chip_stroke}; }}
.h-button.small:hover {{ background-color: {t.chip_fill}; color: {t.primary}; }}
.h-button.plain {{ padding: 4px 2px; color: {t.secondary}; font-weight: 500; border-radius: 6px; }}
.h-button.plain:hover {{ color: {t.primary}; }}
.h-button.link {{ padding: 4px 0; color: {t.muted}; font-size: {t.px(TEXT['caption'])}; border-radius: 4px; }}
.h-button.link:hover {{ color: {t.primary}; }}
.h-button.suggestion {{ border-radius: 14px; padding: 7px 12px; background-color: {t.chip_fill};
  color: {t.secondary}; box-shadow: inset 0 0 0 1px {t.chip_stroke}; font-size: {t.px(TEXT['body'])}; }}
.h-button.suggestion:hover {{ background-color: {t.hover_fill}; color: {t.primary}; }}

.h-button.round {{ border-radius: 999px; color: {t.secondary}; background-color: {t.chip_fill};
  box-shadow: inset 0 0 0 1px {t.chip_stroke}; }}
.h-button.round:hover {{ background-color: {t.hover_fill}; color: {t.primary}; }}
.h-button.round.active {{ background-color: {t.primary}; color: rgb(0,0,0); box-shadow: none; }}
.h-button.bare {{ border-radius: 999px; color: {t.secondary}; }}
.h-button.bare:hover {{ background-color: {t.chip_fill}; color: {t.primary}; }}
.h-button.send {{ border-radius: 999px; background-color: {t.primary}; color: rgb(0,0,0); }}
.h-button.send:disabled {{ background-color: {t.muted}; opacity: 0.55; }}

.h-card {{ border-radius: 12px; padding: 12px; background-color: {t.chip_fill};
  box-shadow: inset 0 0 0 1px {t.chip_stroke}; }}
.h-card.faint {{ background-color: {t.card_fill}; }}
.h-card.raised {{ background-color: {t.raised}; box-shadow: inset 0 0 0 1px {t.hairline}; }}
.h-card.ready {{ background-color: {t.ready_fill}; box-shadow: inset 0 0 0 1px {t.ready_stroke}; border-radius: 14px; }}
.h-card.danger {{ box-shadow: inset 0 0 0 1px {t.bad}; }}

.h-row {{ all: unset; padding: 7px 8px; border-radius: 8px; {move} }}
.h-row.selected {{ background-color: {t.card_fill}; }}
.h-row.clickable:hover {{ background-color: {t.card_fill}; }}
.h-divider {{ background-color: {t.hairline}; min-height: 1px; min-width: 1px; }}

.h-bubble {{ border-radius: 12px; padding: 7px 12px; background-color: {t.chip_fill};
  box-shadow: inset 0 0 0 1px {t.chip_stroke}; font-size: {t.px(TEXT['reading'])}; }}

.h-fade {{ background-image: linear-gradient(to bottom, rgba(0,0,0,0), {t.surface}); min-height: 14px; }}
.h-chip {{ border-radius: 999px; padding: 4px 4px 4px 10px; background-color: {t.chip_fill};
  box-shadow: inset 0 0 0 1px {t.chip_stroke}; }}
.h-keys {{ border-radius: 999px; padding: 3px 8px; background-color: {t.chip_fill}; color: {t.muted};
  font-size: {t.px(TEXT['footnote'])}; }}
.h-commands {{ border-radius: 10px; padding: 4px; background-color: {t.chip_fill};
  box-shadow: inset 0 0 0 1px {t.chip_stroke}; }}

.h-badge {{ border-radius: 999px; padding: 1px 5px; font-size: {t.px(TEXT['caption'])}; font-weight: 700;
  background-color: {_white(0.85)}; color: rgb(0,0,0); }}
.h-badge.ready {{ background-color: transparent; color: {t.warn}; box-shadow: inset 0 0 0 1px {t.warn}; }}
.h-badge.on-light {{ background-color: rgb(0,0,0); color: {t.primary}; }}
.h-tag {{ border-radius: 4px; padding: 1px 5px; font-size: {t.px(9.5)}; font-weight: 600; letter-spacing: 0.6px;
  font-family: {MONO}; color: {t.secondary}; box-shadow: inset 0 0 0 1px {t.chip_stroke}; }}
.h-tag.warn {{ color: {t.warn}; box-shadow: inset 0 0 0 1px {t.ready_stroke}; }}
.h-tag.bad {{ color: {t.bad}; box-shadow: inset 0 0 0 1px rgba(255,138,128,0.4); }}
.h-tag.strong {{ color: {t.primary}; box-shadow: inset 0 0 0 1px {t.secondary}; }}

.h-switch {{ all: unset; min-width: 36px; min-height: 18px; border-radius: 999px; padding: 2px;
  background-color: {t.control_fill}; {move} }}
.h-switch:checked {{ background-color: {t.primary}; }}
.h-switch:disabled {{ opacity: 0.4; }}
.h-switch > image {{ opacity: 0; -gtk-icon-size: 1px; min-width: 0; min-height: 0; margin: 0; padding: 0; }}
.h-switch > slider {{ all: unset; min-width: 18px; min-height: 18px; border-radius: 999px;
  background-color: {_grey(0.85)}; }}
.h-switch:checked > slider {{ background-color: rgb(0,0,0); }}

.h-segmented {{ border-radius: 999px; padding: 2px; background-color: {t.chip_fill};
  box-shadow: inset 0 0 0 1px {t.chip_stroke}; }}
.h-seg {{ all: unset; border-radius: 999px; padding: 4px 10px; font-size: {t.px(TEXT['footnote'])};
  font-weight: 500; color: {t.secondary}; {move} }}
.h-seg:hover {{ color: {t.primary}; }}
.h-seg:checked, .h-seg:checked:hover {{ color: rgb(0,0,0); }}
.h-segmented.amber .h-seg:checked {{ color: {t.warn}; }}

.h-field {{ border-radius: 12px; background-color: {t.chip_fill};
  box-shadow: inset 0 0 0 1px {t.chip_stroke}; {move} }}
.h-field:focus-within {{ box-shadow: inset 0 0 0 1px {_white(0.4 if t.contrast else 0.26)}; }}
.h-field.error {{ box-shadow: inset 0 0 0 1px {t.bad}; }}
.h-field textview, .h-field textview text, .h-field text, .h-field entry {{ all: unset;
  background-color: transparent; color: {t.primary}; }}
.h-field textview text {{ caret-color: {t.bad}; }}
.h-field .placeholder, .h-field text > placeholder {{ color: {t.muted}; opacity: 0.8; }}
.h-field.input {{ font-size: {t.px(TEXT['input'])}; }}
.h-field.body {{ font-size: {t.px(TEXT['body'])}; border-radius: 10px; }}

.h-popover > contents {{ background-color: {_grey(0.11)}; color: {t.primary}; border-radius: 12px;
  padding: 4px; box-shadow: 0 0 0 1px {t.chip_stroke}, 0 8px 24px rgba(0,0,0,0.5); }}
.h-popover > arrow {{ background-color: transparent; border: none; }}
.h-menu-item {{ all: unset; border-radius: 8px; padding: 6px 10px; font-size: {t.px(TEXT['body'])};
  color: {t.secondary}; }}
.h-menu-item:hover, .h-menu-item:focus-visible {{ background-color: {t.hover_fill}; color: {t.primary}; }}
.h-menu-item.danger {{ color: {t.bad}; }}
.h-menu-item:disabled {{ opacity: 0.4; }}

.h-code {{ border-radius: 8px; padding: 10px; background-color: {t.code_fill};
  box-shadow: inset 0 0 0 1px {t.chip_stroke}; }}
.h-code .code-text {{ font-family: {MONO}; font-size: {t.px(12.5)}; }}
.h-table {{ border-radius: 8px; padding: 10px; background-color: {t.card_fill};
  box-shadow: inset 0 0 0 1px {t.chip_stroke}; }}
.h-table label {{ font-size: {t.px(13)}; }}
.h-md {{ font-size: {t.px(TEXT['reading'])}; line-height: 1.25; }}
.h-md-h1 {{ font-size: {t.px(19)}; font-weight: 600; }}
.h-md-h2 {{ font-size: {t.px(17)}; font-weight: 600; }}
.h-md-h3 {{ font-size: {t.px(15)}; font-weight: 600; }}
.h-trace {{ border-radius: 6px; padding: 4px 8px; background-color: {t.card_fill};
  box-shadow: inset 0 0 0 1px {t.hairline}; }}

.harbor scrolledwindow {{ background: none; }}
.harbor scrolledwindow undershoot, .harbor scrolledwindow overshoot {{ background: none; box-shadow: none; }}
.harbor scrollbar {{ background: none; border: none; }}
.harbor scrollbar slider {{ background-color: {_white(0.3)}; min-width: 4px; min-height: 24px;
  border-radius: 999px; border: none; margin: 2px; }}
.harbor scrollbar slider:hover {{ background-color: {_white(0.5)}; }}
.harbor tooltip, tooltip.background {{ background-color: {_grey(0.13)}; color: {t.primary}; border-radius: 8px; }}
""")
    return "\n".join(out)
