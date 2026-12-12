"""The shared widgets. Every page is built from these, so they look and behave alike.

All are plain GTK 4 widgets: keep the returned object, or `pack` it. Text given to a widget
is always shown as written; only `label(..., markup=True)` and `Markdown` interpret it.
Buttons and rows take their spoken name from the title, so an icon-only control must be
given `tip`, which is also what a screen reader says.
"""
from __future__ import annotations

import math
from typing import Any, Callable, Iterable, Sequence

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Graphene", "1.0")
gi.require_version("Gsk", "4.0")
gi.require_version("Pango", "1.0")
from gi.repository import Gdk, GLib, Graphene, Gsk, Gtk, Pango  # noqa: E402

from . import icons, paint, theme, tokens  # noqa: E402
from .markdown_text import whole  # noqa: E402

Action = Callable[[], Any]


def spoken(widget: Gtk.Widget, name: str, description: str = "") -> Gtk.Widget:
    """Sets what a screen reader says for this widget."""
    widget.update_property([Gtk.AccessibleProperty.LABEL], [whole(name)])
    if description:
        widget.update_property([Gtk.AccessibleProperty.DESCRIPTION], [whole(description)])
    return widget


def can_announce(widget: Gtk.Widget) -> bool:
    """Whether GTK has a screen reader's bus to speak to. Without one it uses a stand-in that cannot
    announce, and its `announce` then crashes (seen in GTK 4.14, still so in 4.20)."""
    context = widget.get_at_context()
    return context is not None and context.__gtype__.name != "GtkTestATContext"


unlocked: Callable[[Callable[[], Any]], Any] = lambda then: then()
"""Set by the card: runs `then` unless the screen is locked."""
heard: Callable[[Callable[[], Any]], Any] = lambda then: then()
"""Set by the card: runs `then` if the screen is not locked and a screen reader listens."""


def announce(widget: Gtk.Widget, words: str, *, urgent: bool = False,
             still: Callable[[], bool] = lambda: True) -> None:
    """A screen reader says `words`, if one listens and the screen is not locked. `still` is asked
    just before. Never call the widget's own `announce`: see `can_announce`."""
    def say() -> None:
        if still() and can_announce(widget):
            priority = Gtk.AccessibleAnnouncementPriority
            widget.announce(whole(words), priority.HIGH if urgent else priority.MEDIUM)

    heard(say)


readable: Callable[[], bool] = lambda: True
"""Set by the card: False while it is still opening, when nothing on it can be read yet."""


def when_painted(widget: Gtk.Widget, done: Action) -> Action:
    """Runs `done` once `widget` has really been on the screen for a frame, which can be long after
    it was made: the first frames on a new computer take half a second. Returns what cancels it."""
    left, tick = [2], 0

    def step(_widget, _clock) -> bool:
        left[0] = left[0] - 1 if widget.get_mapped() and readable() else 2
        if left[0] > 0:
            return GLib.SOURCE_CONTINUE
        done()
        return GLib.SOURCE_REMOVE

    def cancel() -> None:
        if left[0] > 0:
            left[0] = 0
            widget.remove_tick_callback(tick)

    tick = widget.add_tick_callback(step)
    return cancel


def set_waiting(button: Gtk.Widget, on: bool) -> None:
    """A button whose press does not count yet: dimmed, and "unavailable" to a screen reader. It
    keeps its place and the keyboard, and takes the press itself, so nothing under it gets one."""
    toggle_class(button, "waiting", on)
    button.update_state([Gtk.AccessibleState.DISABLED], [on or not button.get_sensitive()])


def when_settled(widget: Gtk.Widget, buttons: Iterable[Gtk.Widget], seconds: float, painted: Action) -> Action:
    """`buttons` show that they wait until `widget` has been in sight for `seconds`. `painted` runs
    when that time starts, for whoever decides whether a press counts. Returns what cancels it."""
    buttons, timer = list(buttons), [0]
    for button in buttons:
        set_waiting(button, True)

    def over() -> bool:
        timer[0] = 0
        for button in buttons:
            set_waiting(button, False)
        return GLib.SOURCE_REMOVE

    def seen() -> None:
        painted()
        timer[0] = GLib.timeout_add(int(seconds * 1000) + 5, over)      # never before a press counts

    stop = when_painted(widget, seen)

    def cancel() -> None:
        stop()
        if timer[0]:
            GLib.source_remove(timer[0])
            timer[0] = 0

    return cancel


def classes(widget: Gtk.Widget, *names: str) -> Gtk.Widget:
    for name in " ".join(names).split():
        widget.add_css_class(name)
    return widget


def toggle_class(widget: Gtk.Widget, name: str, on: bool) -> None:
    (widget.add_css_class if on else widget.remove_css_class)(name)


# ---- layout

def _as_widget(child: "Gtk.Widget | str") -> Gtk.Widget:
    return label(child) if isinstance(child, str) else child


def pack(box: Gtk.Box, *children: "Gtk.Widget | str | None") -> Gtk.Box:
    for child in children:
        if child is not None:
            box.append(_as_widget(child))
    return box


def vbox(*children: "Gtk.Widget | str | None", spacing: int = 0, css: str = "") -> Gtk.Box:
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=spacing)
    classes(box, css)
    return pack(box, *children)


def hbox(*children: "Gtk.Widget | str | None", spacing: int = 8, css: str = "") -> Gtk.Box:
    box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=spacing)
    classes(box, css)
    for child in children:
        if child is not None:
            widget = _as_widget(child)
            if widget.get_valign() == Gtk.Align.FILL:
                widget.set_valign(Gtk.Align.CENTER)
            box.append(widget)
    return box


def spacer() -> Gtk.Widget:
    """Takes the free room in an `hbox`, pushing what follows to the far side."""
    box = Gtk.Box(hexpand=True)
    return box


def margins(widget: Gtk.Widget, top: int = 0, right: int = 0, bottom: int = 0, left: int = 0) -> Gtk.Widget:
    widget.set_margin_top(top)
    widget.set_margin_end(right)
    widget.set_margin_bottom(bottom)
    widget.set_margin_start(left)
    return widget


def clear(box: Gtk.Widget) -> None:
    while (child := box.get_first_child()) is not None:
        box.remove(child)


def divider(vertical: bool = False, margin: int = 0) -> Gtk.Widget:
    line = Gtk.Box(css_classes=["h-divider"], accessible_role=Gtk.AccessibleRole.PRESENTATION)
    if vertical:
        line.set_margin_start(margin)
        line.set_margin_end(margin)
        line.set_size_request(1, 16)
    else:
        line.set_margin_top(margin)
        line.set_margin_bottom(margin)
        line.set_hexpand(True)
    return line


def wrap_lines(width: int, gap: int, widths: list[int]) -> list[list[int]]:
    """Which items share each line of `width`."""
    lines: list[list[int]] = []
    used = 0
    for i, wide in enumerate(widths):
        if lines and used + gap + wide <= width:
            lines[-1].append(i)
            used += gap + wide
        else:
            lines.append([i])
            used = wide
    return lines


def children_of(widget: Gtk.Widget) -> list[Gtk.Widget]:
    found, child = [], widget.get_first_child()
    while child is not None:
        found.append(child)
        child = child.get_next_sibling()
    return found


class _FlowLayout(Gtk.LayoutManager):
    __gtype_name__ = "HarborFlowLayout"
    gap = 0

    def do_get_request_mode(self, _widget):
        return Gtk.SizeRequestMode.HEIGHT_FOR_WIDTH

    def _parts(self, widget) -> list[tuple[Gtk.Widget, int, int]]:
        return [(c, c.measure(Gtk.Orientation.HORIZONTAL, -1)[1], c.measure(Gtk.Orientation.VERTICAL, -1)[1])
                for c in children_of(widget) if c.should_layout()]

    def _lines(self, parts, width: int) -> list[list[tuple[Gtk.Widget, int, int]]]:
        return [[parts[i] for i in line] for line in wrap_lines(width, self.gap, [p[1] for p in parts])]

    def do_measure(self, widget, orientation, for_size):
        parts = self._parts(widget)
        if not parts:
            return 0, 0, -1, -1
        if orientation == Gtk.Orientation.HORIZONTAL:
            return (max(p[0].measure(orientation, -1)[0] for p in parts),
                    sum(p[1] for p in parts) + self.gap * (len(parts) - 1), -1, -1)
        lines = self._lines(parts, for_size) if for_size >= 0 else [parts]
        tall = sum(max(p[2] for p in line) for line in lines) + self.gap * (len(lines) - 1)
        return tall, tall, -1, -1

    def do_allocate(self, widget, width, _height, _baseline):
        y, mirrored = 0, widget.get_direction() == Gtk.TextDirection.RTL
        for line in self._lines(self._parts(widget), width):
            x, tall = 0, max(p[2] for p in line)
            for child, wide, high in line:
                wide = min(wide, width)
                at = Gdk.Rectangle()
                at.x, at.y = width - x - wide if mirrored else x, y + (tall - high) // 2
                at.width, at.height = wide, high
                child.size_allocate(at, -1)
                x += wide + self.gap
            y += tall + self.gap


class Flow(Gtk.Box):
    __gtype_name__ = "HarborFlow"

    def __init__(self, *children: Gtk.Widget, spacing: int = 6):
        super().__init__(hexpand=True)
        layout = _FlowLayout()
        layout.gap = spacing
        self.set_layout_manager(layout)
        for child in children:
            self.append(child)


def flow(*children: Gtk.Widget, spacing: int = 6) -> Flow:
    """Chips and buttons on one line, going on to further lines when there is no room."""
    return Flow(*children, spacing=spacing)


BAR_ROOM = 10


def scroll(child: Gtk.Widget, max_height: int = 0) -> Gtk.ScrolledWindow:
    """As tall as its content up to `max_height` (0: no limit), then it scrolls."""
    view = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, propagate_natural_height=True,
                              vscrollbar_policy=Gtk.PolicyType.AUTOMATIC)
    if max_height:
        view.set_max_content_height(max_height)
    view.set_child(child)
    bar = view.get_vadjustment()
    due = [False]

    def clear() -> bool:
        """The bar is drawn over the content, so the content makes way while there is one."""
        due[0] = False
        child.set_margin_end(BAR_ROOM if bar.get_upper() > bar.get_page_size() + 1 else 0)
        return GLib.SOURCE_REMOVE

    def changed(*_: Any) -> None:
        if not due[0]:          # not now: this can come in the middle of laying out
            due[0] = True
            GLib.idle_add(clear)

    bar.connect("changed", changed)
    return view


class _PinnedLayout(Gtk.LayoutManager):
    __gtype_name__ = "HarborPinnedLayout"
    width = 0

    def do_get_request_mode(self, _widget):
        return Gtk.SizeRequestMode.HEIGHT_FOR_WIDTH

    def do_measure(self, widget, orientation, _for_size):
        if orientation == Gtk.Orientation.HORIZONTAL:
            return self.width, self.width, -1, -1
        minimum, natural, _, _ = widget.get_first_child().measure(orientation, self.width)
        return minimum, natural, -1, -1

    def do_allocate(self, widget, width, height, baseline):
        widget.get_first_child().allocate(width, height, baseline, None)


class Pinned(Gtk.Box):
    """Holds its child at one width, so long text wraps instead of widening the card."""

    __gtype_name__ = "HarborPinned"

    def __init__(self, child: Gtk.Widget, width: int):
        super().__init__()
        self.child = child
        self._layout = _PinnedLayout()
        self._layout.width = width
        self.set_layout_manager(self._layout)
        self.append(child)

    def set_width(self, width: int) -> None:
        if width != self._layout.width:
            self._layout.width = width
            self.queue_resize()


# ---- text and icons

TONES = ("primary", "secondary", "muted", "warn", "bad", "ok", "blue", "teal", "on-light")


class Text(Gtk.Label):
    """A label that can draw any text: see `markdown_text.whole`."""

    __gtype_name__ = "HarborText"

    def __init__(self, text: str = "", **options: Any):
        super().__init__(**options)
        if text:
            self.set_text(text)

    def set_text(self, text: str) -> None:
        super().set_text(whole(text))

    def set_label(self, text: str) -> None:
        super().set_label(whole(text))

    def set_markup(self, markup: str) -> None:
        super().set_markup(whole(markup))


def label(text: str, role: str = "body", *, tone: str = "primary", weight: str = "", mono: bool = False,
          wrap: bool = True, lines: int = 0, selectable: bool = False, markup: bool = False,
          align: str = "left", expand: bool = False) -> Gtk.Label:
    """Text in one of the roles in `tokens.TEXT`. `lines` cuts it with an ellipsis; a label with
    `wrap=False` is cut at one line when there is no room."""
    if role not in tokens.TEXT or tone not in TONES:
        raise ValueError(f"unknown text role or tone: {role}, {tone}")
    widget = Text(xalign={"left": 0.0, "center": 0.5, "right": 1.0}[align], selectable=selectable,
                       css_classes=[f"h-text-{role}", f"h-{tone}"], hexpand=expand)
    (widget.set_markup if markup else widget.set_text)(text)
    if weight:
        classes(widget, f"h-{weight}")
    if mono:
        classes(widget, "h-mono")
    if align == "center":
        widget.set_justify(Gtk.Justification.CENTER)
    if wrap:
        widget.set_wrap(True)
        widget.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        widget.set_natural_wrap_mode(Gtk.NaturalWrapMode.NONE)
        if lines:
            widget.set_lines(lines)
            widget.set_ellipsize(Pango.EllipsizeMode.END)
    else:
        widget.set_ellipsize(Pango.EllipsizeMode.END)
    return widget


def heading(text: str, role: str = "headline") -> Gtk.Label:
    """A title. Screen readers can move between these."""
    widget = Text(text, xalign=0, wrap=True, accessible_role=Gtk.AccessibleRole.HEADING,
                       css_classes=[f"h-text-{role}", "h-semibold"])
    return widget


def section(title: str, trailing: Gtk.Widget | None = None, detail: str = "") -> Gtk.Box:
    """A small capitals line over a group: YOUR LISTS."""
    name = Text(title.upper(), xalign=0, accessible_role=Gtk.AccessibleRole.HEADING,
                     css_classes=["h-mono", "h-caps", "h-text-footnote", "h-muted"])
    spoken(name, title)
    return hbox(name, label(detail, "footnote", tone="muted", wrap=False) if detail else None,
                spacer(), trailing)


class Icon(Gtk.Widget):
    """One of `kit/icons.py`, in the surrounding text colour."""

    __gtype_name__ = "HarborIcon"

    def __init__(self, name: str, size: float = tokens.ICON_GLYPH, weight: float = 1.5):
        super().__init__(valign=Gtk.Align.CENTER, halign=Gtk.Align.CENTER, can_target=False,
                         accessible_role=Gtk.AccessibleRole.PRESENTATION)
        self.name, self.size, self.weight = icons.resolve(name), size, weight

    def set_icon(self, name: str) -> None:
        self.name = icons.resolve(name)
        self.queue_draw()

    def do_measure(self, _orientation, _for_size):
        side = math.ceil(self.size * theme.current().scale)
        return side, side, -1, -1

    def do_snapshot(self, snapshot):
        width, height = self.get_width(), self.get_height()
        side = min(width, height)
        colour = self.get_color()

        def draw(cr) -> None:
            cr.translate((width - side) / 2, (height - side) / 2)
            icons.draw(cr, self.name, side, (colour.red, colour.green, colour.blue, colour.alpha), self.weight)

        paint.draw_icon(snapshot, width, height, draw)


def icon(name: str, size: float = tokens.ICON_GLYPH, tone: str = "") -> Icon:
    return classes(Icon(name, size), f"h-{tone}" if tone else "")


def badge(text: str | int, style: str = "") -> Gtk.Label:
    """A small count. Styles: "" (white), "ready" (amber outline), "on-light"."""
    return Text(str(text), css_classes=["h-badge", "h-tabular", *style.split()],
                     valign=Gtk.Align.CENTER, halign=Gtk.Align.CENTER)


def tag(text: str, style: str = "") -> Gtk.Label:
    """A boxed word: FOUND, REPLY. Styles: "", "warn", "bad", "strong"."""
    widget = Text(text.upper(), css_classes=["h-tag", *style.split()],
                       valign=Gtk.Align.CENTER, halign=Gtk.Align.START)
    return spoken(widget, text)


# ---- buttons

BUTTONS = ("quiet", "primary", "danger", "chip", "small", "plain", "link", "suggestion")


def button(title: str, on_click: Action | None = None, style: str = "quiet", *, icon_name: str = "",
           trailing_icon: str = "", tip: str = "", say: str = "", enabled: bool = True,
           wrap: bool = False) -> Gtk.Button:
    """A text button. `primary` is the one main action on a card; `say` replaces the spoken name."""
    if style not in BUTTONS:
        raise ValueError(f"unknown button style {style!r}")
    text = Text(title, xalign=0 if style == "suggestion" else 0.5)
    if wrap or style == "suggestion":
        text.set_wrap(True)
        text.set_lines(2)
    text.set_ellipsize(Pango.EllipsizeMode.END)
    glyph = 10 if style in ("chip", "small", "link") else 12
    inner = text if not (icon_name or trailing_icon) else hbox(
        icon(icon_name, glyph) if icon_name else None, text,
        icon(trailing_icon, glyph - 1) if trailing_icon else None, spacing=5)
    widget = Gtk.Button(child=inner, css_classes=["h-button", style], sensitive=enabled,
                        valign=Gtk.Align.CENTER, halign=Gtk.Align.FILL if style == "suggestion" else Gtk.Align.START)
    widget.text_label = text
    widget.set_cursor_from_name("pointer")
    spoken(widget, say or title)
    if tip:
        widget.set_tooltip_text(whole(tip))
    if on_click:
        widget.connect("clicked", lambda _b: on_click())
    return widget


def set_title(widget: Gtk.Button, title: str) -> None:
    """Changes a `button`'s text ("Send" to "Sending…")."""
    widget.text_label.set_label(title)
    spoken(widget, title)


def say_expanded(widget: Gtk.Widget, open: bool) -> None:
    """Tells a screen reader whether what `widget` opens is showing. GTK reads this one as a whole
    number, and takes a bool for "closed"."""
    widget.update_state([Gtk.AccessibleState.EXPANDED], [int(open)])


class IconButton(Gtk.Button):
    """A round icon button with a 24 px target. `active` fills it white."""

    __gtype_name__ = "HarborIconButton"

    def __init__(self, name: str, tip: str, on_click: Action | None = None, *, style: str = "round",
                 size: int = tokens.ICON_BUTTON, glyph: float = tokens.ICON_GLYPH, enabled: bool = True,
                 active: bool = False):
        self.glyph = Icon(name, glyph)
        super().__init__(child=self.glyph, css_classes=["h-button", *style.split()], sensitive=enabled,
                         valign=Gtk.Align.CENTER, halign=Gtk.Align.CENTER)
        self.set_size_request(size, size)
        self.set_cursor_from_name("pointer")
        self.set_tip(tip)
        self.set_active(active)
        if on_click:
            self.connect("clicked", lambda _b: on_click())

    def set_tip(self, tip: str) -> None:
        self.set_tooltip_text(whole(tip))
        spoken(self, tip)

    def set_icon(self, name: str) -> None:
        self.glyph.set_icon(name)

    def set_active(self, active: bool) -> None:
        toggle_class(self, "active", active)


def icon_button(name: str, tip: str, on_click: Action | None = None, **options: Any) -> IconButton:
    return IconButton(name, tip, on_click, **options)


def menu_button(title: str, items: "Sequence[MenuItem] | Callable[[], Sequence[MenuItem]]", *,
                style: str = "chip", icon_name: str = "", tip: str = "") -> Gtk.Button:
    """A button that opens a list of actions. Pass a function to build the list each time."""
    widget = (IconButton(icon_name, tip or title, style="bare") if icon_name and not style
              else button(title, style=style, trailing_icon="chevron-down", tip=tip, icon_name=icon_name))
    widget.connect("clicked", lambda b: open_menu(b, items() if callable(items) else items))
    return widget


class MenuItem:
    def __init__(self, title: str, action: Action, *, icon_name: str = "", enabled: bool = True,
                 danger: bool = False, checked: bool = False):
        self.title, self.action, self.icon_name = title, action, icon_name
        self.enabled, self.danger, self.checked = enabled, danger, checked


on_menu: "Callable[[Gtk.Popover], Any] | None" = None
"""Set by the card, which stays open while a menu is."""


def open_menu(anchor: Gtk.Widget, items: "Iterable[MenuItem | None]") -> Gtk.Popover:
    """Shows `items` under `anchor`; None draws a line between groups."""
    column = vbox()
    popover = Gtk.Popover(has_arrow=False, css_classes=["h-popover"], position=Gtk.PositionType.BOTTOM)
    for item in items:
        if item is None:
            column.append(divider(margin=4))
            continue

        def choose(_b, chosen=item):
            popover.popdown()
            chosen.action()

        text = Text(item.title, xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.END,
                         max_width_chars=46)
        line = hbox(icon(item.icon_name) if item.icon_name else None, text,
                    icon("check", 11) if item.checked else None)
        row = Gtk.Button(child=line, css_classes=["h-menu-item"], sensitive=item.enabled,
                         accessible_role=Gtk.AccessibleRole.MENU_ITEM)
        spoken(row, item.title)
        toggle_class(row, "danger", item.danger)
        row.connect("clicked", choose)
        column.append(row)
    popover.set_child(scroll(column, 340))
    popover.set_parent(anchor)
    if on_menu:
        on_menu(popover)
    popover.connect("closed", lambda p: GLib.idle_add(lambda: p.unparent() if p.get_parent() else None))
    popover.popup()
    return popover


# ---- choices

class Switch(Gtk.Switch):
    """On or off. `changed(on)` runs only when the person moves it, not on `set_on`."""

    __gtype_name__ = "HarborSwitch"

    def __init__(self, name: str, on: bool = False, changed: Callable[[bool], Any] | None = None,
                 enabled: bool = True):
        super().__init__(active=on, sensitive=enabled, valign=Gtk.Align.CENTER, halign=Gtk.Align.END,
                         css_classes=["h-switch"])
        self._changed, self._quiet = changed, False
        self.set_cursor_from_name("pointer")
        spoken(self, name)
        self.connect("notify::active", self._moved)

    def _moved(self, *_args) -> None:
        if not self._quiet and self._changed:
            self._changed(self.get_active())

    def set_on(self, on: bool) -> None:
        self._quiet = True
        self.set_active(on)
        self._quiet = False


def spring(elapsed: float, duration: float = tokens.PANEL_MS / 1000) -> float:
    """The panel's motion from 0 to 1: a spring with no bounce, as on the Mac."""
    if elapsed <= 0:
        return 0.0
    omega = 2 * math.pi / duration
    value = 1 - (1 + omega * elapsed) * math.exp(-omega * elapsed)
    return 1.0 if value > 0.999 else value


class Segmented(Gtk.Box):
    """One choice out of a few, with a capsule that slides to it. Also the card's tab strip.

    `options` are (id, title) or (id, title, count) tuples."""

    __gtype_name__ = "HarborSegmented"

    def __init__(self, options: Sequence[tuple], selected: str, changed: Callable[[str], Any] | None = None,
                 *, name: str, amber: bool = False):
        super().__init__(spacing=2, css_classes=["h-segmented"], valign=Gtk.Align.CENTER, halign=Gtk.Align.START,
                         accessible_role=Gtk.AccessibleRole.RADIO_GROUP)
        toggle_class(self, "amber", amber)
        spoken(self, name)
        self._amber, self._changed, self._quiet = amber, changed, False
        self._buttons: dict[str, Gtk.ToggleButton] = {}
        self._badges: dict[str, Gtk.Label] = {}
        self._marks: set[str] = set()
        self.selected = selected
        self._from: tuple[float, float] | None = None
        self._started = 0
        self._tick = 0
        self.set_options(options, selected)

    def set_options(self, options: Sequence[tuple], selected: str | None = None) -> None:
        self._quiet = True
        for old in self._buttons.values():
            self.remove(old)
        self._buttons.clear()
        self._badges.clear()
        first = None
        for option in options:
            key, title = option[0], option[1]
            count = badge("", "")
            inner = hbox(Text(title), count, spacing=5)
            toggle = Gtk.ToggleButton(child=inner, css_classes=["h-seg"], focus_on_click=False)
            toggle.title = title
            toggle.set_cursor_from_name("pointer")
            if first is None:
                first = toggle
            else:
                toggle.set_group(first)
            toggle.connect("toggled", self._toggled, key)
            self._buttons[key], self._badges[key] = toggle, count
            self.append(toggle)
            self.set_count(key, option[2] if len(option) > 2 else 0)
        if selected is not None:
            self.selected = selected
        if self.selected in self._buttons:
            self._buttons[self.selected].set_active(True)
        self._from = None
        self._quiet = False
        self._restyle()

    def set_count(self, key: str, count: int) -> None:
        if key not in self._buttons:
            return
        mark, toggle = self._badges[key], self._buttons[key]
        mark.set_label(str(count))
        mark.set_visible(count > 0)
        toggle.count = count
        self._name(key)

    def _name(self, key: str) -> None:
        toggle = self._buttons[key]
        spoken(toggle, ", ".join([toggle.title, *([str(toggle.count)] if toggle.count > 0 else []),
                                  *(["waiting for you"] if key in self._marks else [])]))

    def set_mark(self, key: str, on: bool) -> None:
        """A dot on a choice that is waiting for the person. It takes no room, so nothing moves."""
        if on != (key in self._marks):
            (self._marks.add if on else self._marks.discard)(key)
            if key in self._buttons:
                self._name(key)
            self.queue_draw()

    def select(self, key: str) -> None:
        """Moves the choice without calling `changed`."""
        if key in self._buttons and key != self.selected:
            self._quiet = True
            self._buttons[key].set_active(True)
            self._quiet = False

    def select_none(self) -> None:
        """For a page that is in none of the tabs."""
        self._quiet = True
        for toggle in self._buttons.values():
            toggle.set_active(False)
        self._quiet = False
        self.selected, self._from = "", None
        self._restyle()
        self.queue_draw()

    def _toggled(self, toggle: Gtk.ToggleButton, key: str) -> None:
        if not toggle.get_active() or key == self.selected:
            return
        self._from = self._capsule()
        self.selected = key
        self._started = 0
        self._restyle()
        if not theme.current().reduced_motion and self.get_mapped() and not self._tick:
            self._tick = self.add_tick_callback(self._step)
        self.queue_draw()
        if not self._quiet and self._changed:
            self._changed(key)

    def _restyle(self) -> None:
        for key, mark in self._badges.items():
            toggle_class(mark, "on-light", key == self.selected and not self._amber)

    def _step(self, _widget, clock) -> bool:
        now = clock.get_frame_time()
        self._started = self._started or now
        self._elapsed = (now - self._started) / 1e6
        self.queue_draw()
        if spring(self._elapsed) >= 1:
            self._tick, self._from = 0, None
            return GLib.SOURCE_REMOVE
        return GLib.SOURCE_CONTINUE

    _elapsed = 0.0

    def _target(self) -> tuple[float, float] | None:
        toggle = self._buttons.get(self.selected)
        if toggle is None:
            return None
        ok, box = toggle.compute_bounds(self)
        return (box.get_x(), box.get_width()) if ok else None

    def _capsule(self) -> tuple[float, float] | None:
        target = self._target()
        if target is None or self._from is None or theme.current().reduced_motion or not self._tick:
            return target
        f = spring(self._elapsed) if self._started else 0.0
        return (self._from[0] + (target[0] - self._from[0]) * f, self._from[1] + (target[1] - self._from[1]) * f)

    def do_snapshot(self, snapshot):
        where = self._capsule()
        if where:
            rect = Graphene.Rect().init(where[0], 0, where[1], self.get_height())
            shape = Gsk.RoundedRect()
            shape.init_from_rect(rect, self.get_height() / 2)
            colour = Gdk.RGBA()
            colour.parse("rgba(240,180,90,0.24)" if self._amber else "rgb(255,255,255)")
            snapshot.push_rounded_clip(shape)
            snapshot.append_color(colour, rect)
            snapshot.pop()
        Gtk.Box.do_snapshot(self, snapshot)
        for key in self._marks & self._buttons.keys():
            ok, box = self._buttons[key].compute_bounds(self)
            if ok:
                dot = Gsk.RoundedRect()
                dot.init_from_rect(Graphene.Rect().init(box.get_x() + box.get_width() - 10, 2, 7, 7), 3.5)
                colour = Gdk.RGBA()
                colour.parse(theme.current().warn)
                snapshot.push_rounded_clip(dot)
                snapshot.append_color(colour, dot.bounds)
                snapshot.pop()


class Pager(Gtk.Box):
    """‹ 1 of 5 ›. `changed(index)` runs when the person turns the page."""

    __gtype_name__ = "HarborPager"

    def __init__(self, count: int, index: int = 0, changed: Callable[[int], Any] | None = None, *,
                 name: str = "Page"):
        super().__init__(spacing=4, valign=Gtk.Align.CENTER)
        self._changed, self._name = changed, name
        self._back = IconButton("chevron-left", f"Previous {name.lower()}", lambda: self._turn(-1), style="bare")
        self._next = IconButton("chevron-right", f"Next {name.lower()}", lambda: self._turn(1), style="bare")
        self._text = classes(label("", "body", tone="muted", wrap=False), "h-tabular")
        pack(self, self._back, self._text, self._next)
        self.set_page(count, index)

    def set_page(self, count: int, index: int) -> None:
        self.count, self.index = count, max(0, min(index, count - 1))
        self._text.set_text(f"{self.index + 1} of {count}" if count else "")
        self._back.set_sensitive(self.index > 0)
        self._next.set_sensitive(self.index < count - 1)
        self.set_visible(count > 1)

    def _turn(self, step: int) -> None:
        self.set_page(self.count, self.index + step)
        if self._changed:
            self._changed(self.index)


# ---- rows and cards

def row(title: str, detail: str = "", *, leading: Gtk.Widget | None = None, trailing: Gtk.Widget | None = None,
        on_click: Action | None = None, title_lines: int = 2, detail_lines: int = 2,
        weight: str = "medium", say: str = "") -> Gtk.Widget:
    """A title with an optional line under it, something before and something after.

    With `on_click` the text is a button; `trailing` keeps its own clicks either way."""
    words = vbox(label(title, "callout", weight=weight, lines=title_lines),
                 label(detail, "footnote", tone="muted", lines=detail_lines) if detail else None, spacing=2)
    words.set_hexpand(True)
    words.set_valign(Gtk.Align.CENTER)
    if on_click is None:
        return hbox(leading, words, trailing, spacing=10, css="h-row")
    inner = Gtk.Button(child=hbox(leading, words, spacing=10), css_classes=["h-row", "clickable"], hexpand=True)
    inner.set_cursor_from_name("pointer")
    inner.connect("clicked", lambda _b: on_click())
    spoken(inner, say or title, detail)
    return inner if trailing is None else hbox(inner, trailing, spacing=6)


def setting(title: str, detail: str = "", control: Gtk.Widget | None = None) -> Gtk.Widget:
    """A settings line: words on the left, its switch or button on the right."""
    return row(title, detail, trailing=control, detail_lines=0)


def card(*children: "Gtk.Widget | str | None", style: str = "", spacing: int = 8) -> Gtk.Box:
    """A raised group. Styles: "", "faint", "raised", "ready" (amber), "danger"."""
    return vbox(*children, spacing=spacing, css=f"h-card {style}")


def group(*rows: "Gtk.Widget | None") -> Gtk.Box:
    """Settings lines in one raised card with a hairline between each."""
    box = vbox(css="h-card raised")
    box.set_margin_bottom(0)
    shown = [r for r in rows if r is not None]
    for i, line in enumerate(shown):
        if i:
            box.append(divider(margin=2))
        box.append(line)
    return box


class Disclosure(Gtk.Box):
    """A title that opens and closes what is under it."""

    __gtype_name__ = "HarborDisclosure"

    def __init__(self, title: str, child: Gtk.Widget, *, open: bool = False,
                 changed: Callable[[bool], Any] | None = None, style: str = "plain"):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self._changed = changed
        self._arrow = Icon("chevron-right", 10)
        self.header = Gtk.Button(child=hbox(self._arrow, Text(title), spacing=5),
                                 css_classes=["h-button", style], halign=Gtk.Align.START)
        self.header.set_cursor_from_name("pointer")
        spoken(self.header, title)
        self.header.connect("clicked", lambda _b: self.set_open(not self.is_open))
        self.child = child
        pack(self, self.header, child)
        self.is_open = not open
        self._set(open)

    def _set(self, open: bool) -> None:
        self.is_open = open
        self.child.set_visible(open)
        self._arrow.set_icon("chevron-down" if open else "chevron-right")
        say_expanded(self.header, open)

    def set_open(self, open: bool) -> None:
        if open != self.is_open:
            self._set(open)
            if self._changed:
                self._changed(open)


def empty_state(title: str, detail: str = "", *, icon_name: str = "", action: Gtk.Widget | None = None) -> Gtk.Box:
    """What a page or list says when it has nothing to show, or when it cannot load."""
    mark = icon(icon_name, 22, "muted") if icon_name else None
    box = vbox(mark, label(title, "callout", weight="semibold", align="center"),
               label(detail, "body", tone="muted", align="center") if detail else None, spacing=6)
    if action is not None:
        action.set_halign(Gtk.Align.CENTER)
        action.set_margin_top(4)
        box.append(action)
    box.set_halign(Gtk.Align.CENTER)
    return margins(box, 22, 24, 22, 24)


# ---- typing

class _GrowingLayout(Gtk.LayoutManager):
    __gtype_name__ = "HarborGrowingLayout"
    view: Gtk.TextView
    limit = 0

    def do_get_request_mode(self, _widget):
        return Gtk.SizeRequestMode.HEIGHT_FOR_WIDTH

    def do_measure(self, widget, orientation, for_size):
        if orientation == Gtk.Orientation.HORIZONTAL:
            return widget.get_first_child().measure(orientation, -1)
        buffer = self.view.get_buffer()
        # The zero-width space gives an empty last line its height.
        layout = self.view.create_pango_layout(buffer.get_text(*buffer.get_bounds(), False) + "\u200b")
        if for_size > 0:
            layout.set_width(for_size * Pango.SCALE)
            layout.set_wrap(Pango.WrapMode.WORD_CHAR)
        height = min(layout.get_pixel_size()[1] + 1, self.limit)
        return height, height, -1, -1

    def do_allocate(self, widget, width, height, baseline):
        widget.get_first_child().allocate(width, height, baseline, None)


def _growing(view: Gtk.TextView, limit: int) -> Gtk.Box:
    """Holds a text view as tall as its text up to `limit`, then it scrolls.

    Measured with Pango: a text view works its own height out later, when idle, and the field
    would show its last line cut off until then."""
    layout = _GrowingLayout()
    layout.view, layout.limit = view, limit
    box = Gtk.Box(hexpand=True, layout_manager=layout)
    # EXTERNAL: it scrolls, but there is no scrollbar to set a minimum height.
    box.append(Gtk.ScrolledWindow(child=view, hscrollbar_policy=Gtk.PolicyType.NEVER,
                                  vscrollbar_policy=Gtk.PolicyType.EXTERNAL))
    return box


class Field(Gtk.Box):
    """A text field. Return submits; with `multiline`, Shift+Return starts a new line and the
    field grows to `max_lines` before it scrolls.

    `changed(text)` runs on every edit by the person, `submitted(text)` on Return."""

    __gtype_name__ = "HarborField"

    def __init__(self, name: str, placeholder: str = "", text: str = "", *, role: str = "body",
                 multiline: bool = False, max_lines: int = 6, return_submits: bool = True,
                 changed: Callable[[str], Any] | None = None, submitted: Callable[[str], Any] | None = None,
                 secret: bool = False):
        super().__init__(css_classes=["h-field", role], hexpand=True)
        self._changed, self._submitted, self._quiet = changed, submitted, False
        self._composing = False
        self.multiline = multiline
        pad_x, pad_y = (12, 10) if role == "input" else (10, 6)
        if multiline:
            self.view = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, accepts_tab=False, hexpand=True,
                                     left_margin=0, right_margin=0)
            self.view.connect("preedit-changed", self._preedit)
            self.buffer = self.view.get_buffer()
            self.buffer.connect("changed", self._edited)
            self.hint = Text(placeholder, xalign=0, yalign=0, css_classes=["placeholder"],
                                  can_target=False, halign=Gtk.Align.START, valign=Gtk.Align.START,
                                  ellipsize=Pango.EllipsizeMode.END)
            line = tokens.TEXT[role] * 1.36 * theme.current().scale
            self._fit = _growing(self.view, round(line * max_lines))
            over = Gtk.Overlay(child=self._fit, hexpand=True)
            over.add_overlay(self.hint)
            margins(over, pad_y, pad_x, pad_y, pad_x)
            self.append(over)
            keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
            keys.connect("key-pressed", self._key, return_submits)
            self.view.add_controller(keys)
        else:
            self.view = Gtk.Text(placeholder_text=whole(placeholder), hexpand=True, visibility=not secret)
            self.view.connect("changed", self._edited)
            self.view.connect("activate", lambda _t: self._submit())
            margins(self.view, pad_y, pad_x, pad_y, pad_x)
            self.append(self.view)
        spoken(self.view, name)
        click = Gtk.GestureClick()
        click.connect("pressed", lambda *_: self.view.grab_focus())
        self.add_controller(click)
        self.set_cursor_from_name("text")
        if text:
            self.set_text(text)

    @property
    def text(self) -> str:
        if not self.multiline:
            return self.view.get_text()
        start, end = self.buffer.get_bounds()
        return self.buffer.get_text(start, end, False)

    def set_text(self, text: str) -> None:
        """Replaces the text without calling `changed`, and puts the cursor at its end."""
        self._quiet = True
        (self.buffer if self.multiline else self.view).set_text(whole(text))
        self._quiet = False
        if self.multiline:
            self.buffer.place_cursor(self.buffer.get_end_iter())
            self._hint()
        else:
            self.view.set_position(-1)

    def set_placeholder(self, text: str) -> None:
        self.hint.set_label(text) if self.multiline else self.view.set_placeholder_text(whole(text))

    def set_error(self, wrong: bool) -> None:
        toggle_class(self, "error", wrong)

    def focus(self) -> None:
        self.view.grab_focus()

    def _hint(self) -> None:
        self.hint.set_visible(not self._composing and self.buffer.get_char_count() == 0)

    def _preedit(self, _view, preedit: str) -> None:
        self._composing = bool(preedit)
        self._hint()

    def _edited(self, *_args) -> None:
        if self.multiline:
            self._hint()
            self._fit.queue_resize()
        if not self._quiet and self._changed:
            self._changed(self.text)

    def _submit(self) -> None:
        if self._submitted:
            self._submitted(self.text)

    def _key(self, _controller, key, _code, state, return_submits: bool) -> bool:
        # While an input method is composing, Return picks a word and is not ours.
        if key not in (Gdk.KEY_Return, Gdk.KEY_KP_Enter) or self._composing:
            return False
        if not return_submits and not state & Gdk.ModifierType.CONTROL_MASK:
            return False
        if state & (Gdk.ModifierType.SHIFT_MASK | Gdk.ModifierType.ALT_MASK):
            return False
        self._submit()
        return True


# ---- progress

class Progress(Gtk.Widget):
    """A thin bar from 0 to 1, or a moving one while the amount is unknown (None)."""

    __gtype_name__ = "HarborProgress"

    def __init__(self, fraction: float | None = None, *, name: str = "Progress", height: int = 4):
        super().__init__(hexpand=True, valign=Gtk.Align.CENTER, accessible_role=Gtk.AccessibleRole.PROGRESS_BAR)
        self.bar_height, self._phase = height, 0.0
        spoken(self, name)
        self.set_fraction(fraction)
        self.connect("map", lambda _w: self._animate())

    def set_fraction(self, fraction: float | None) -> None:
        self.fraction = None if fraction is None else max(0.0, min(1.0, fraction))
        if self.fraction is not None:
            self.update_property([Gtk.AccessibleProperty.VALUE_NOW], [self.fraction])
        self._animate()
        self.queue_draw()

    def _animate(self) -> None:
        if self.fraction is None and self.get_mapped() and not theme.current().reduced_motion:
            if not getattr(self, "_tick", 0):
                self._tick = self.add_tick_callback(self._step)

    def _step(self, _widget, clock) -> bool:
        if self.fraction is not None or not self.get_mapped():
            self._tick = 0
            return GLib.SOURCE_REMOVE
        self._phase = (clock.get_frame_time() / 1.4e6) % 1
        self.queue_draw()
        return GLib.SOURCE_CONTINUE

    def do_measure(self, orientation, _for_size):
        size = 40 if orientation == Gtk.Orientation.HORIZONTAL else self.bar_height
        return size, size, -1, -1

    def _bar(self, snapshot, x: float, width: float, colour: str) -> None:
        height = self.get_height()
        rect = Graphene.Rect().init(x, 0, max(width, 0), height)
        shape = Gsk.RoundedRect()
        shape.init_from_rect(rect, height / 2)
        rgba = Gdk.RGBA()
        rgba.parse(colour)
        snapshot.push_rounded_clip(shape)
        snapshot.append_color(rgba, rect)
        snapshot.pop()

    def do_snapshot(self, snapshot):
        width = self.get_width()
        self._bar(snapshot, 0, width, theme.current().control_fill)
        if self.fraction is not None:
            if self.fraction > 0:
                self._bar(snapshot, 0, max(width * self.fraction, self.get_height()), "rgb(255,255,255)")
        elif theme.current().reduced_motion:
            self._bar(snapshot, width * 0.35, width * 0.3, "rgba(255,255,255,0.6)")
        else:
            part = width * 0.3
            x = -part + (width + part) * self._phase
            left, right = max(0.0, x), min(width, x + part)
            self._bar(snapshot, left, right - left, "rgb(255,255,255)")


class Pulse(Gtk.Widget):
    """The dot that breathes while Harbor works; still with reduced motion."""

    __gtype_name__ = "HarborPulse"

    def __init__(self, size: int = 6, tone: str = "primary"):
        super().__init__(valign=Gtk.Align.CENTER, halign=Gtk.Align.CENTER, css_classes=[f"h-{tone}"],
                         accessible_role=Gtk.AccessibleRole.PRESENTATION)
        self.size, self._alpha, self._tick = size, 0.9, 0
        self.connect("map", self._start)

    def _start(self, *_args) -> None:
        if not self._tick and not theme.current().reduced_motion:
            self._tick = self.add_tick_callback(self._step)

    def _step(self, _widget, clock) -> bool:
        if not self.get_mapped():
            self._tick = 0
            return GLib.SOURCE_REMOVE
        turn = clock.get_frame_time() / (tokens.PULSE_MS * 2000)
        self._alpha = 0.625 + 0.375 * math.cos(2 * math.pi * turn)
        self.queue_draw()
        return GLib.SOURCE_CONTINUE

    def do_measure(self, _orientation, _for_size):
        return self.size, self.size, -1, -1

    def do_snapshot(self, snapshot):
        side = min(self.get_width(), self.get_height())
        rect = Graphene.Rect().init(0, 0, side, side)
        shape = Gsk.RoundedRect()
        shape.init_from_rect(rect, side / 2)
        colour = self.get_color()
        colour.alpha *= self._alpha
        snapshot.push_rounded_clip(shape)
        snapshot.append_color(colour, rect)
        snapshot.pop()


def working(text: str) -> Gtk.Box:
    """A line that says what Harbor is doing now."""
    words = label(text, "body", tone="secondary")
    box = hbox(Pulse(), words, spacing=8)
    box.words = words
    return box


ORB_STOPS = ((0.0, (1, 1, 1, 1)), (0.5, (0.85, 0.85, 0.85, 0.55)), (1.0, (0.7, 0.7, 0.7, 0)))


class Orb(Gtk.Widget):
    """Harbor's mark: a soft white glow."""

    __gtype_name__ = "HarborOrb"

    def __init__(self, size: int = 28):
        super().__init__(valign=Gtk.Align.CENTER, halign=Gtk.Align.CENTER, accessible_role=Gtk.AccessibleRole.PRESENTATION)
        self.size = size

    def do_measure(self, _orientation, _for_size):
        return self.size, self.size, -1, -1

    def do_snapshot(self, snapshot):
        side = min(self.get_width(), self.get_height())

        def draw(cr) -> None:
            if isinstance(cr, paint.Pen):       # no cairo: the glow as narrow rings (kit/paint.py)
                paint.glow_rings(cr, side, ORB_STOPS)
                return
            import cairo

            glow = cairo.RadialGradient(side / 2, side / 2, 0, side / 2, side / 2, side / 2)
            for offset, colour in ORB_STOPS:
                glow.add_color_stop_rgba(offset, *colour)
            cr.set_source(glow)
            cr.paint()

        paint.draw_icon(snapshot, side, side, draw)
