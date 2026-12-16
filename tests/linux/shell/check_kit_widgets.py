"""The kit on a real display (Xvfb in .github/workflows/linux-shell.yml). Named check_* because the
service's test environment has no GTK; that workflow runs this folder by name."""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
    pytest.skip("needs a display: run it under xvfb-run", allow_module_level=True)

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "linux"))

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

from harbor_shell.kit import gallery, markdown, shot, theme, widgets as w  # noqa: E402
from harbor_shell.kit.markdown import Markdown, RollingMarkdown  # noqa: E402

assert Gtk.init_check()
look = theme.install(portal=False)


def shown(widget: Gtk.Widget, width: int = 400) -> Gtk.Window:
    window = Gtk.Window(child=w.Pinned(w.vbox(widget, css="harbor h-surface"), width), decorated=False)
    window.present()
    shot.settle(150)
    return window


def walk(widget: Gtk.Widget):
    yield widget
    child = widget.get_first_child()
    while child is not None:
        yield from walk(child)
        child = child.get_next_sibling()


def test_the_stylesheet_has_no_errors_in_any_setting():
    for options in ({"contrast": True}, {"reduced_motion": True}, {"text_size": 1.3}, {"text_size": 1.0}):
        look.set(**options)
    assert look.css_errors == []


def test_a_flow_shares_lines_when_there_is_room_and_takes_the_height_it_needs():
    titles = ("Reply", "Later", "Open it")
    window = shown(w.hbox(*[w.button(t) for t in titles], spacing=6), 600)
    one, two, three = (b.measure(Gtk.Orientation.HORIZONTAL, -1)[1] for b in walk(window) if isinstance(b, Gtk.Button))
    window.destroy()
    for width, lines in ((one + two + three + 12, 1), (one + two + three + 11, 2), (max(one, two, three), 3)):
        buttons = [w.button(t) for t in titles]
        flow, under = w.flow(*buttons), w.label("Below")
        window = shown(w.vbox(flow, under, spacing=4), width)
        boxes = [b.compute_bounds(window)[1] for b in buttons]
        tops = sorted({round(b.get_y()) for b in boxes})
        assert len(tops) == lines, (width, tops)
        assert under.compute_bounds(window)[1].get_y() >= max(b.get_y() + b.get_height() for b in boxes), width
        assert all(b.get_x() + b.get_width() <= width for b in boxes), width
        window.destroy()


def test_a_scroll_bar_never_lies_over_the_content():
    for count, room in ((2, 0), (40, w.BAR_ROOM)):
        column = w.vbox(*[w.label(f"Line {i}") for i in range(count)])
        window = shown(w.scroll(column, 200), 300)
        shot.settle(150)
        assert column.get_margin_end() == room, count
        window.destroy()


def test_a_button_calls_its_action_and_its_title_can_change():
    pressed = []
    button = w.button("Send", lambda: pressed.append(1), "primary")
    button.emit("clicked")
    w.set_title(button, "Sending…")
    assert pressed == [1] and button.text_label.get_label() == "Sending…"


def test_setting_a_choice_in_code_never_calls_back():
    heard = []
    switch = w.Switch("On", False, heard.append)
    switch.set_on(True)
    assert switch.get_active() and heard == []
    switch.set_active(False)
    assert heard == [False]
    tabs = w.Segmented([("a", "A"), ("b", "B", 3)], "a", heard.append, name="Tabs")
    tabs.select("b")
    assert tabs.selected == "b" and heard == [False]
    tabs._buttons["a"].set_active(True)
    assert tabs.selected == "a" and heard == [False, "a"]


def test_a_pager_stops_at_both_ends_and_hides_for_one_page():
    heard = []
    pager = w.Pager(3, 0, heard.append)
    pager._back.emit("clicked") if pager._back.get_sensitive() else None
    pager._next.emit("clicked")
    pager._next.emit("clicked")
    assert heard == [1, 2] and not pager._next.get_sensitive()
    pager.set_page(1, 0)
    assert not pager.get_visible()


def test_return_submits_shift_return_does_not_and_composing_is_left_alone():
    sent = []
    field = w.Field("Ask", "Ask anything…", "hello", role="input", multiline=True, submitted=sent.append)
    press = lambda state=0: field._key(None, Gdk.KEY_Return, 0, Gdk.ModifierType(state), True)  # noqa: E731
    assert press() and sent == ["hello"]
    assert not press(Gdk.ModifierType.SHIFT_MASK) and sent == ["hello"]
    field._preedit(None, "に")
    assert not press() and sent == ["hello"]


def test_long_text_wraps_inside_the_card_instead_of_widening_it():
    window = shown(w.label("word " * 200, "reading"), 320)
    assert window.get_width() == 320 and window.get_height() > 200
    window.destroy()


def test_text_from_outside_is_never_read_as_markup():
    sly = "<b>bold</b> & <a href='file:///etc/passwd'>click</a>"
    for widget in (w.label(sly), w.row(sly, sly), w.button(sly), w.tag(sly), w.empty_state(sly, sly)):
        for part in walk(widget):
            if isinstance(part, Gtk.Label):
                assert not part.get_use_markup()


def test_other_peoples_text_shows_exactly_as_written_unless_the_caller_escapes_it_for_markup():
    """A subject, quote or sender from someone's email goes in as plain text: what it says is what shows."""
    sly = '<b>x</b> & <a href="http://example.test">y</a>'
    label = w.label(sly)
    assert label.get_text() == sly and label.get_label() == sly and not label.get_use_markup()
    label.set_text(sly)
    assert label.get_text() == sly and not label.get_use_markup()
    for widget in (w.row(sly, sly), w.button(sly), w.empty_state(sly, sly), w.heading(sly)):
        shown = [part for part in walk(widget) if isinstance(part, Gtk.Label) and part.get_text()]
        assert shown and all(not part.get_use_markup() for part in shown)
        assert any(part.get_text() == sly for part in shown)
    opted = w.label(GLib.markup_escape_text(sly), markup=True)
    assert opted.get_use_markup() and opted.get_text() == sly, "markup only when asked for, and escaped first"

def test_a_growing_answer_keeps_the_blocks_it_has():
    view = Markdown("First.\n\n- one")
    before = [widget for _, widget in view._blocks]
    view.set_text("First.\n\n- one\n- two\n\n```sh\nls\n```")
    assert [widget for _, widget in view._blocks][:2] == before
    for end in range(len(gallery.ANSWER) + 1):
        view.set_text(gallery.ANSWER[:end])
    fresh = Markdown(gallery.ANSWER)
    assert [b for b, _ in view._blocks] == [b for b, _ in fresh._blocks]
    view.set_text("")
    assert view.get_first_child() is None


def test_any_text_can_be_drawn():
    """Half an emoji and a NUL: GTK refuses the one and ends the text at the other."""
    bad, shown_as = "a\ud83d\0z", "a\ufffd\ufffdz"
    for widget in (w.label(bad), w.heading(bad), w.row(bad, bad), w.button(bad, tip=bad), w.tag(bad.upper()),
                   w.empty_state(bad, bad), w.icon_button("close", bad), Markdown(f"{bad}\n\n- {bad}\n\n```\n{bad}\n```")):
        assert widget is not None
    label = w.label("")
    for give in (label.set_text, label.set_label, label.set_markup):
        give(bad)
        assert label.get_text() == shown_as
    button = w.button("Send")
    w.set_title(button, bad)
    w.announce(button, bad)
    for field in (w.Field(bad, bad, bad), w.Field(bad, bad, bad, multiline=True)):
        assert field.text == shown_as
        field.set_placeholder(bad)


def test_a_mark_on_a_tab_moves_nothing_and_is_spoken():
    tabs = w.Segmented([("a", "Ask"), ("b", "Brief", 2)], "b", name="Tabs")
    window = shown(tabs)
    before = [(b.get_x(), b.get_width()) for b in (t.compute_bounds(window)[1] for t in tabs._buttons.values())]
    tabs.set_mark("a", True)
    shot.settle(100)
    assert before == [(b.get_x(), b.get_width()) for b in (t.compute_bounds(window)[1] for t in tabs._buttons.values())]
    assert tabs._marks == {"a"}
    tabs.set_mark("a", False)
    assert not tabs._marks
    window.destroy()


BAD_LINKS = ("file:///tmp/x", "https://evil.example\\@bank.example/", "", "mailto:a@example.com", "javascript:alert(1)",
             "data:text/html,x", "smb://host/x", "https://", "http:/x", "//example.com", "https://exa\u200bmple.com/")


@pytest.mark.parametrize("text", ["[a](https://example.com/x)", "# [a](https://example.com/x)", "- [a](https://example.com/x)",
                                  "| T |\n|---|\n| [a](https://example.com/x) |"])
def test_every_kind_of_block_checks_a_link_again_when_it_is_pressed(text):
    look.set(reduced_motion=True)
    for kind in (Markdown, RollingMarkdown):
        opened = []
        view = kind(text, open_link=opened.append)
        linked = [x for x in walk(view) if isinstance(x, Gtk.Label) and "<a href" in x.get_label()]
        assert len(linked) == 1
        for bad in BAD_LINKS:
            assert linked[0].emit("activate-link", bad), "GTK must not open it either"
        assert opened == []
        linked[0].emit("activate-link", "https://example.com/x")
        assert opened == ["https://example.com/x"]


def test_the_kits_own_opener_takes_only_web_pages(monkeypatch):
    opened = []
    monkeypatch.setattr(markdown.Gio, "AppInfo", type("AppInfo", (), {
        "launch_default_for_uri": staticmethod(lambda uri, _context: opened.append(uri))}))
    for bad in BAD_LINKS:
        markdown.open_web_page(bad)
    assert opened == []
    markdown.open_web_page("https://example.com/x")
    assert opened == ["https://example.com/x"]


def test_an_answers_link_goes_through_the_one_opener():
    opened = []
    view = Markdown("[a](https://example.com/x)", open_link=opened.append)
    for other in ("file:///tmp/x", "https://evil.example\\@bank.example/", "", "mailto:a@example.com"):
        view._blocks[0][1].emit("activate-link", other)
    assert opened == []
    view._blocks[0][1].emit("activate-link", "https://example.com/x")
    assert opened == ["https://example.com/x"]


def test_a_rolling_answer_ends_whole_and_reduced_motion_shows_it_at_once():
    look.set(reduced_motion=False)
    rolling = RollingMarkdown("word " * 40)
    window = shown(rolling)
    shot.settle(900)
    assert rolling.full.get_opacity() == 1 and rolling.shown.get_parent() is None
    window.destroy()
    look.set(reduced_motion=True)
    assert RollingMarkdown("word " * 40).full.get_opacity() == 1


def test_every_icon_only_button_in_the_gallery_has_a_tip():
    for build in gallery.SCENES.values():
        for part in walk(build()):
            if isinstance(part, w.IconButton):
                assert part.get_tooltip_text()


def test_a_field_is_tall_enough_for_its_lines_at_once():
    field = w.Field("Notes", "", "One", multiline=True, max_lines=3)
    window = shown(field)
    one = field.get_height()
    field.buffer.set_text("One\ntwo, with a g")
    shot.settle(60)
    two = field.get_height()
    field.buffer.set_text("\n".join("abcdefgh"))
    shot.settle(60)
    assert one + 12 < two < field.get_height() < one * 4
    window.destroy()


def test_a_switch_has_a_round_knob():
    switch = w.Switch("On", True)
    window = shown(w.hbox(switch))
    knob = next(child for child in walk(switch) if child.get_css_name() == "slider")
    assert knob.get_width() == knob.get_height()
    window.destroy()


def test_an_answer_that_takes_focus_is_not_selected():
    answer = Markdown("Some **words** to read")
    window = shown(answer)
    label = next(child for child in walk(answer) if isinstance(child, Gtk.Label))
    label.grab_focus()
    bounds = label.get_selection_bounds()
    assert not (bounds and bounds[0])
    window.destroy()


def test_without_the_cairo_bridge_every_icon_and_the_orb_still_draw(monkeypatch):
    """What PyGObject 3.5x without its cairo module does (issue 169): GTK's own paths instead."""
    from harbor_shell.kit import icons, paint

    def refuse(_rect):
        raise TypeError("Couldn't find foreign struct converter for 'cairo.Context'")

    monkeypatch.setattr(paint, "_bridge", True)
    monkeypatch.setattr(Gtk.Snapshot, "append_cairo", lambda _self, rect: refuse(rect), raising=False)
    for name in icons.ICONS:
        snapshot = Gtk.Snapshot()
        paint.draw_icon(snapshot, 24, 24, lambda cr, n=name: icons.draw(cr, n, 24, (1, 1, 1, 1)))
        node = snapshot.to_node()
        assert node is not None, name
        bounds = node.get_bounds()
        assert bounds.get_width() > 0 and bounds.get_x() >= -2 and bounds.get_x() + bounds.get_width() <= 26, name
    assert paint._bridge is False
    orb = w.Orb(28)
    window = shown(w.hbox(w.icon("done", 24), orb))
    shot.settle(100)
    snapshot = Gtk.Snapshot()
    Gtk.WidgetPaintable.new(orb).snapshot(snapshot, 28, 28)
    node = snapshot.to_node()
    assert node is not None and node.get_bounds().get_width() > 20, "the orb's glow is drawn"
    window.destroy()


def test_quiet_returns_once_nothing_is_left_to_do_and_not_before():
    import time

    window = Gtk.Window(child=w.Pinned(w.vbox(w.Text("Ready"), css="harbor h-surface"), 400), decorated=False)
    began = time.monotonic()
    window.present()
    shot.quiet(ready=window.get_mapped)
    took = time.monotonic() - began
    assert window.get_mapped() and window.get_width() > 0
    assert took < 0.35, f"a page with nothing more to do waited {took:.2f} s"
    fired = []
    GLib.timeout_add(30, lambda: fired.append(1) or False)      # shorter than the quiet time: still waited for
    shot.quiet()
    assert fired == [1]
    began = time.monotonic()
    shot.quiet(250, ready=lambda: False)
    assert 0.2 < time.monotonic() - began < 0.6, "never more than the most it may wait"
    window.destroy()
