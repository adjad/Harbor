"""What the card's own PageContext opens, on a real display and with nothing really opened."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "linux"))

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
from harbor_shell.card import context  # noqa: E402


class Card:
    shell = None

    def __init__(self):
        self.notices, self.stepped = [], 0
        self.service = type("Service", (), {"api": None, "events": None})

    def notice(self, text, *, bad=False):
        self.notices.append((text, bad))

    def step_back(self):
        self.stepped += 1

    def launch_context(self):
        return None


@pytest.fixture
def made(monkeypatch):
    opened = []
    monkeypatch.setattr(context.Gio, "AppInfo", type("AppInfo", (), {
        "launch_default_for_uri_async": staticmethod(lambda uri, *_: opened.append(uri))}))
    card = Card()
    ctx = context.Context(card, None)
    ctx.opened = opened
    return ctx


@pytest.mark.parametrize("uri", [
    "javascript:alert(1)", "data:text/html,x", "smb://host/share", "ssh://host", "file://host/share", "vscode://file/x",
    "http:example.com", " https://example.com", "x-terminal:rm", "example.com", "", "file:", "HTTPS:/example.com"])
def test_any_other_kind_of_address_is_refused_and_said(made, uri):
    made.open_uri(uri)
    assert made.opened == [] and made._card.notices == [("Harbor doesn't open that kind of link.", True)]
    assert made._card.stepped == 0, "the card stays to say so"


@pytest.mark.parametrize("uri, opens", [
    ("https://example.com/a?b=c", "https://example.com/a?b=c"), ("HTTP://example.com", "HTTP://example.com"),
    ("mailto:ana@example.com", "mailto:ana@example.com"), ("file:///home/ana/a.md", "file:///home/ana/a.md"),
    ("/home/ana/a b.md", "file:///home/ana/a%20b.md"), ("//host/share", "file:////host/share")])
def test_web_pages_and_this_computers_files_open(made, uri, opens):
    made.open_uri(uri)
    assert made.opened == [opens] and made._card.notices == [] and made._card.stepped == 1
