"""Draws an answer's markdown as GTK widgets. No web view: parsing is in `markdown_text`."""
from __future__ import annotations

from typing import Callable

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, Gio, GLib, Gtk, Pango  # noqa: E402

from . import markdown_text, theme, tokens, widgets  # noqa: E402

_MONO = tokens.MONO.replace('"', "")


def open_web_page(uri: str) -> None:
    """The one way a link in an answer opens: a web page in the browser, nothing else."""
    if markdown_text.may_open(uri):
        try:
            Gio.AppInfo.launch_default_for_uri(uri, None)
        except GLib.Error:
            pass


def copy_text(text: str) -> None:
    Gdk.Display.get_default().get_clipboard().set(markdown_text.whole(text))


class CodeBlock(Gtk.Box):
    """A fenced block with Copy, and whatever else `actions(lang, code)` offers."""

    __gtype_name__ = "HarborCodeBlock"

    def __init__(self, lang: str, code: str, actions: Callable[[str, str], list[Gtk.Widget]] | None = None):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=4, css_classes=["h-code"])
        self.lang, self.code = lang, code
        copy = widgets.button("Copy", self._copy, "small", icon_name="copy", say="Copy code")
        self._copy_button = copy
        extra = actions(lang, code) if actions else []
        self.append(widgets.hbox(widgets.label(lang, "caption", tone="muted", weight="medium") if lang else None,
                                 widgets.spacer(), copy, *extra))
        self.text = widgets.Text(markdown_text.drawable(code), xalign=0, selectable=True, wrap=True,
                              wrap_mode=Pango.WrapMode.WORD_CHAR, css_classes=["code-text"])
        self.append(self.text)

    def set_code(self, code: str) -> None:
        self.code = code
        self.text.set_text(markdown_text.drawable(code))

    def _copy(self) -> None:
        copy_text(self.code)
        widgets.set_title(self._copy_button, "Copied")
        GLib.timeout_add(1500, lambda: widgets.set_title(self._copy_button, "Copy"))


class Markdown(Gtk.Box):
    """An answer. Call `set_text` as it grows: blocks already drawn are kept and updated."""

    __gtype_name__ = "HarborMarkdown"

    def __init__(self, text: str = "", *, code_actions: Callable[[str, str], list[Gtk.Widget]] | None = None,
                 open_link: Callable[[str], None] = open_web_page):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self._code_actions, self._open = code_actions, open_link
        self._parser = markdown_text.StreamingParser()
        self._blocks: list[tuple[markdown_text.Block, Gtk.Widget]] = []
        self.text = ""
        self.set_text(text)

    def set_text(self, text: str) -> None:
        if text == self.text:
            return
        self.text = text
        blocks = self._parser.parse(text)
        for i, block in enumerate(blocks):
            if i < len(self._blocks):
                old, widget = self._blocks[i]
                if old == block:
                    continue
                if self._update(old, widget, block):
                    self._blocks[i] = (block, widget)
                    continue
                for _, stale in self._blocks[i:]:
                    self.remove(stale)
                del self._blocks[i:]
            widget = self._build(block)
            self._blocks.append((block, widget))
            self.append(widget)
        for _, stale in self._blocks[len(blocks):]:
            self.remove(stale)
        del self._blocks[len(blocks):]

    def _markup(self, text: str) -> str:
        marked = markdown_text.inline_markup(text, link_color=theme.current().blue)
        return marked.replace("<tt>", f"<span font_family='{_MONO}'>").replace("</tt>", "</span>")

    def _words(self, text: str, *classes: str, heading: bool = False) -> Gtk.Label:
        widget = widgets.Text(xalign=0, yalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, selectable=True,
                           hexpand=True, css_classes=list(classes),
                           accessible_role=Gtk.AccessibleRole.HEADING if heading else Gtk.AccessibleRole.LABEL)
        widget.set_markup(self._markup(text))
        widget.connect("activate-link", self._link)
        return widget

    def _link(self, _label, uri: str) -> bool:
        if markdown_text.may_open(uri):     # whoever opens it, only a web page
            self._open(uri)
        return True

    def _update(self, old: markdown_text.Block, widget: Gtk.Widget, new: markdown_text.Block) -> bool:
        """Changes a block's widget in place where its shape is the same."""
        if old.kind != new.kind:
            return False
        if new.kind == "paragraph":
            widget.set_markup(self._markup(new.body))
            return True
        if new.kind == "heading" and old.level == new.level:
            widget.set_markup(self._markup(new.body))
            return True
        if new.kind == "code" and old.lang == new.lang:
            widget.set_code(new.body)
            return True
        if new.kind == "list" and len(new.items) >= len(old.items):
            for i, item in enumerate(new.items):
                if i >= len(old.items):
                    self._item(widget, i, item)
                elif item != old.items[i]:
                    widget.get_child_at(0, i).set_text(item[0])
                    widget.get_child_at(1, i).set_markup(self._markup(item[1]))
            return True
        return False

    def _item(self, grid: Gtk.Grid, i: int, item: tuple[str, str]) -> None:
        # The words' own size and line height, so the mark sits level with the first line.
        marker = widgets.label(item[0], "reading", tone="muted", wrap=False, align="right")
        marker.add_css_class("h-md")
        marker.set_size_request(14, -1)
        marker.set_valign(Gtk.Align.START)
        grid.attach(marker, 0, i, 1, 1)
        grid.attach(self._words(item[1], "h-md"), 1, i, 1, 1)

    def _build(self, block: markdown_text.Block) -> Gtk.Widget:
        if block.kind == "code":
            return CodeBlock(block.lang, block.body, self._code_actions)
        if block.kind == "heading":
            return self._words(block.body, f"h-md-h{min(block.level, 3)}", heading=True)
        if block.kind == "list":
            grid = Gtk.Grid(column_spacing=7, row_spacing=5, accessible_role=Gtk.AccessibleRole.LIST)
            for i, item in enumerate(block.items):
                self._item(grid, i, item)
            return grid
        if block.kind == "table":
            grid = Gtk.Grid(column_spacing=14, row_spacing=7, css_classes=["h-table"],
                            accessible_role=Gtk.AccessibleRole.TABLE)
            columns = max((len(r) for r in block.rows), default=0)
            for r, cells in enumerate(block.rows):
                at = r if r == 0 else r + 1
                for c in range(columns):
                    cell = self._words(cells[c] if c < len(cells) else "", *(["h-semibold"] if r == 0 else []))
                    grid.attach(cell, c, at, 1, 1)
            if columns:
                grid.attach(widgets.divider(), 0, 1, columns, 1)
            return grid
        return self._words(block.body, "h-md")


class RollingMarkdown(Gtk.Overlay):
    """An answer that arrived whole, shown as if it were being written (two seconds at most).

    The full text is laid out, unseen, from the start, so the card takes its height once."""

    __gtype_name__ = "HarborRollingMarkdown"

    def __init__(self, text: str, **options):
        super().__init__()
        self.full = Markdown(text, **options)
        self.set_child(self.full)
        self._started = 0
        if theme.current().reduced_motion or not text:
            return
        self.full.set_opacity(0)
        self.shown = Markdown("", **options)
        self.shown.set_valign(Gtk.Align.START)
        self.add_overlay(self.shown)
        self._last = 0
        self.add_tick_callback(self._step)

    def _step(self, _widget, clock) -> bool:
        now = clock.get_frame_time()
        self._started = self._started or now
        elapsed = (now - self._started) / 1e6
        if elapsed >= markdown_text.rolling_duration(len(self.full.text)):
            self.remove_overlay(self.shown)
            self.full.set_opacity(1)
            return GLib.SOURCE_REMOVE
        if now - self._last > 33_000:
            self._last = now
            self.shown.set_text(markdown_text.without_open_bold(
                markdown_text.rolling_prefix(self.full.text, elapsed)))
        return GLib.SOURCE_CONTINUE
