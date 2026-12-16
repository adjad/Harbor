"""The clipboard through the card, wl-clipboard and xclip, with the programs replaced."""
from __future__ import annotations

import pytest

from service.linux.desktop import clipboard, proc, shell, wayland_globals
from service.linux.desktop import session as sessions
from tests.linux.desktop.fakes import Programs, session

SECRET = "hunter2 correct horse battery staple"
DATA_CONTROL = frozenset({"wl_compositor", "zwlr_data_control_manager_v1"})


@pytest.fixture(autouse=True)
def reading_on(monkeypatch):
    monkeypatch.setattr(clipboard, "READ_ASKS", True)


def desk(monkeypatch, found, globals_=DATA_CONTROL):
    monkeypatch.setattr(sessions, "detect", lambda *a, **k: found)
    monkeypatch.setattr(wayland_globals, "names", lambda *a, **k: globals_)


class Board:
    """A clipboard that wl-copy fills and wl-paste empties out."""

    def __init__(self, types="text/plain;charset=utf-8\nUTF8_STRING\n", text="hello"):
        self.types, self.text = types, text

    def answers(self):
        def copy(argv, stdin):
            self.text = stdin
            return proc.Result(0)

        def paste(argv, stdin):
            if "--list-types" in argv:
                return proc.Result(0, self.types)
            if "x-kde-passwordManagerHint" in argv:
                return proc.Result(0, "secret")
            return proc.Result(0, self.text, raw=self.text.encode())
        return {("wl-copy",): copy, ("wl-paste",): paste}


# -- GNOME and compositors without data-control: the card ------------------------------

def test_gnome_goes_through_the_card_and_its_reasons_are_sentences(monkeypatch):
    desk(monkeypatch, session("gnome"))
    asked = []

    def ask(kind, payload, timeout=20.0):
        asked.append((kind, payload))
        return {"ok": True, "text": "from the card"}
    monkeypatch.setattr(shell, "ask", ask)
    assert clipboard.read() == "from the card"
    assert clipboard.write("abc") == "copied 3 chars to the clipboard"
    assert asked == [("ui_clipboard_read", {}), ("ui_clipboard_write", {"text": "abc"})]

    sentences = set()
    for reason in ("not_focused", "not_text", "declined", "unavailable", "busy"):
        monkeypatch.setattr(shell, "ask", lambda *a, r=reason, **k: {"ok": False, "reason": r})
        said = clipboard.read()
        assert said.startswith("(") and said.endswith(".)")
        sentences.add(said)
    assert len(sentences) == 5


def test_no_card_connected_and_unknown_write_failures(monkeypatch):
    desk(monkeypatch, session("gnome"))
    monkeypatch.setattr(shell, "ask", lambda *a, **k: None)
    assert clipboard.read() == "(Harbor can only use the clipboard while its card is open on this desktop.)"
    assert clipboard.write("x") == "(Harbor can only use the clipboard while its card is open on this desktop.)"
    monkeypatch.setattr(shell, "ask", lambda *a, **k: {"ok": False})
    said = clipboard.write("x")
    assert said.startswith("(I asked") and "can't tell" in said
    assert clipboard.read() == "(Harbor couldn't read the clipboard.)"


def test_a_wayland_compositor_without_data_control_uses_the_card_not_wl_clipboard(monkeypatch):
    desk(monkeypatch, session("sway"), globals_=frozenset({"wl_compositor"}))
    programs = Programs(monkeypatch, Board().answers())
    monkeypatch.setattr(shell, "ask", lambda *a, **k: {"ok": True, "text": "t"})
    assert clipboard.read() == "t"
    assert programs.calls == []


def test_the_card_is_the_whole_answer_to_availability_on_gnome(monkeypatch):
    desk(monkeypatch, session("gnome"))
    monkeypatch.setattr(shell, "available", lambda: False)
    assert clipboard.available()["clipboard_write"].startswith("Harbor can only use the clipboard")
    monkeypatch.setattr(shell, "available", lambda: True)
    assert clipboard.available() == {"clipboard_read": "", "clipboard_write": ""}


# -- wl-clipboard -------------------------------------------------------------------------

def test_wl_read_is_clipped_and_cleaned(monkeypatch):
    desk(monkeypatch, session("sway"))
    board = Board(text="line\x1b[31m one\x00\n\ttwo" + "x" * 5000)
    Programs(monkeypatch, board.answers())
    said = clipboard.read()
    assert "\x1b" not in said and "\x00" not in said and "\n\t" in said
    body, _, tail = said.partition("\n…[truncated ")
    assert len(body) == 4000 and tail.endswith(" chars]")
    assert int(tail.split()[0]) == len("line[31m one\n\ttwo") + 5000 - 4000


def test_wl_read_refusals(monkeypatch):
    desk(monkeypatch, session("sway"))
    board = Board(types="image/png\n")
    Programs(monkeypatch, board.answers())
    assert clipboard.read() == "(The clipboard holds an image, not text.)"
    board.types = "text/uri-list\n"
    assert clipboard.read() == "(The clipboard holds something that isn't text.)"
    board.types = "text/plain\nx-kde-passwordManagerHint\n"
    assert "marked as secret" in clipboard.read()
    board.types, board.text = "text/plain\n", "   \n"
    assert clipboard.read() == "(clipboard is empty)"


def test_wl_empty_clipboard_and_a_hint_that_cannot_be_read(monkeypatch):
    desk(monkeypatch, session("sway"))
    Programs(monkeypatch, {("wl-paste", "--list-types"): proc.Result(1, err="Nothing is copied")})
    assert clipboard.read() == "(clipboard is empty)"
    Programs(monkeypatch, {
        ("wl-paste", "--list-types"): "text/plain\nx-kde-passwordManagerHint\n",
        ("wl-paste", "--no-newline", "--type", "x-kde-passwordManagerHint"): proc.Result(1)})
    assert "marked as secret" in clipboard.read()


def test_wl_write_puts_text_on_stdin_never_in_argv_and_reads_it_back(monkeypatch):
    desk(monkeypatch, session("sway"))
    board = Board()
    programs = Programs(monkeypatch, board.answers())
    hostile = f"--help $(id) `x` {SECRET}\nline two"
    assert clipboard.write(hostile) == f"copied {len(hostile)} chars to the clipboard"
    assert board.text == hostile
    assert hostile in programs.stdin
    assert not any(SECRET in part for call in programs.calls for part in call)


def test_wl_write_that_did_not_stick_is_not_called_done(monkeypatch):
    desk(monkeypatch, session("sway"))
    answers = Board().answers()
    answers[("wl-copy",)] = lambda argv, stdin: proc.Result(0)      # ignores the text
    Programs(monkeypatch, answers)
    assert clipboard.write("new text").startswith("(I asked for that to be copied")
    answers[("wl-copy",)] = proc.Result(1)
    Programs(monkeypatch, answers)
    assert clipboard.write("new text") == "(Harbor couldn't copy to the clipboard.)"


def test_wl_clipboard_missing_names_the_package(monkeypatch):
    desk(monkeypatch, session("sway"))
    Programs(monkeypatch, {})
    got = clipboard.available()
    assert got["clipboard_write"] == "Harbor needs the wl-clipboard package to use the clipboard on Sway."
    assert clipboard.write("x").startswith("(Harbor needs the wl-clipboard")


def test_text_is_never_in_an_error(monkeypatch):
    desk(monkeypatch, session("sway"))
    answers = Board().answers()
    answers[("wl-copy",)] = lambda argv, stdin: proc.Result(1, err=f"cannot copy {stdin}")
    Programs(monkeypatch, answers)
    assert SECRET not in clipboard.write(SECRET)


# -- X11 ----------------------------------------------------------------------------------

def test_x11_read_checks_targets_then_reads(monkeypatch):
    desk(monkeypatch, session("xfce", wayland=False))
    state = {"targets": "TARGETS\nUTF8_STRING\nSTRING\n"}
    Programs(monkeypatch, {
        ("xclip", "-selection", "clipboard", "-o", "-t", "TARGETS"): lambda a, s: state["targets"],
        ("xclip", "-selection", "clipboard", "-o", "-t", "UTF8_STRING"): "pasted",
        ("xclip", "-selection", "clipboard", "-o", "-t", "x-kde-passwordManagerHint"): "secret"})
    assert clipboard.read() == "pasted"
    state["targets"] = "TARGETS\nimage/png\n"
    assert clipboard.read() == "(The clipboard holds an image, not text.)"
    state["targets"] = "TARGETS\nUTF8_STRING\nx-kde-passwordManagerHint\n"
    assert "marked as secret" in clipboard.read()


def test_x11_write_with_xclip_and_with_only_xsel(monkeypatch):
    desk(monkeypatch, session("xfce", wayland=False))
    held = {}
    programs = Programs(monkeypatch, {
        ("xclip",): lambda argv, stdin: (held.update(t=stdin) or proc.Result(0, held["t"])
                                         if "-i" in argv else proc.Result(0, held["t"]))})
    assert clipboard.write(SECRET) == f"copied {len(SECRET)} chars to the clipboard"
    assert not any(SECRET in p for c in programs.calls for p in c)
    programs = Programs(monkeypatch, {
        ("xsel", "-b", "-i"): lambda argv, stdin: held.update(t=stdin) or proc.Result(0),
        ("xsel", "-b", "-o"): lambda argv, stdin: proc.Result(0, held["t"])})
    assert clipboard.write("via xsel") == "copied 8 chars to the clipboard"
    assert clipboard.available()["clipboard_read"] == "Harbor needs the xclip package to use the clipboard on Xfce."


# -- reading is off until the ask exists -------------------------------------------------

def test_reading_is_off_in_this_build_for_every_backend(monkeypatch):
    monkeypatch.setattr(clipboard, "READ_ASKS", False)
    for found in (session("gnome"), session("sway"), session("xfce", wayland=False)):
        desk(monkeypatch, found)
        programs = Programs(monkeypatch, Board().answers())
        monkeypatch.setattr(shell, "available", lambda: True)
        monkeypatch.setattr(shell, "ask", lambda *a, **k: pytest.fail("asked the card"))
        assert clipboard.available()["clipboard_read"] == "Reading the clipboard isn't turned on in this build yet."
        assert clipboard.read() == "(Reading the clipboard isn't turned on in this build yet.)"
        assert programs.calls == []
