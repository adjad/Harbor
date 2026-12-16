"""Reading the window in front, over a made-up accessibility tree."""
from __future__ import annotations

import sys
from enum import IntEnum, auto
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "linux"))
from harbor_shell.desktop import document  # noqa: E402


class Role(IntEnum):
    FRAME = auto()
    PANEL = auto()
    TEXT = auto()
    PARAGRAPH = auto()
    DOCUMENT_WEB = auto()
    LABEL = auto()
    STATIC = auto()
    HEADING = auto()
    PASSWORD_TEXT = auto()
    MENU_BAR = auto()
    TOOL_BAR = auto()
    STATUS_BAR = auto()
    SCROLL_BAR = auto()
    PAGE_TAB_LIST = auto()


class State(IntEnum):
    ACTIVE = auto()
    VISIBLE = auto()


class Node:
    def __init__(self, role, *children, name="", text=None, states=(State.VISIBLE,), attrs=None,
                 pid=77, utf16=False):
        self.role, self.children, self.name, self.text = role, list(children), name, text
        self.states, self.attrs, self.pid, self.utf16 = set(states), attrs, pid, utf16
        self.selected, self.scrolled = None, False

    def get_child_count(self): return len(self.children)
    def get_child_at_index(self, i): return self.children[i]
    def get_role(self): return self.role
    def get_name(self): return self.name
    def get_process_id(self): return self.pid
    def get_state_set(self): return SimpleNamespace(contains=self.states.__contains__)
    def get_text_iface(self): return self if self.text is not None else None
    def get_component_iface(self): return self
    def get_document_iface(self): return self if self.attrs is not None else None


class Text:
    @staticmethod
    def get_character_count(node): return len(node.text)

    @staticmethod
    def get_text(node, start, end):
        if node.utf16:
            raw = node.text.encode("utf-16-le")
            return raw[2 * start: None if end == -1 else 2 * end].decode("utf-16-le", "replace")
        return node.text[start: None if end == -1 else end]

    @staticmethod
    def set_selection(node, number, start, end): return False

    @staticmethod
    def add_selection(node, start, end):
        node.selected = Text.get_text(node, start, end)
        return True


class Component:
    @staticmethod
    def scroll_to(node, kind):
        node.scrolled = True
        return True


def fake(*apps):
    return SimpleNamespace(
        Role=Role, StateType=State, Text=Text, Component=Component,
        ScrollType=SimpleNamespace(ANYWHERE=6),
        Document=SimpleNamespace(get_document_attribute_value=lambda n, k: n.attrs.get(k, "")),
        get_desktop=lambda n: Node(Role.PANEL, *apps))


def app(name, *frames, **kw):
    return Node(Role.PANEL, *frames, name=name, **kw)


def frame(*children, active=True, title="Notes"):
    return Node(Role.FRAME, *children, name=title,
                states=(State.VISIBLE, State.ACTIVE) if active else (State.VISIBLE,))


LONG = "The boiler inspection is due every spring and the form lives in the blue folder."


def test_the_active_window_is_read_in_order_without_its_menus_or_passwords():
    tree = fake(
        app("Other", frame(Node(Role.TEXT, text="not this one"), active=False)),
        app("Editor", frame(
            Node(Role.MENU_BAR, Node(Role.LABEL, name="File")),
            Node(Role.PANEL, Node(Role.HEADING, name="Boiler"), Node(Role.TEXT, text=LONG)),
            Node(Role.PASSWORD_TEXT, text="invented-secret"),
            Node(Role.TEXT, text="hidden words", states=()))))
    page = document.read_active_document(atspi=tree)
    assert page["ok"] and (page["app"], page["title"]) == ("Editor", "Notes")
    assert page["text"] == f"Boiler\n{LONG}\n\n"


def test_a_web_page_is_read_from_its_paragraphs_once():
    doc = Node(Role.DOCUMENT_WEB, Node(Role.PARAGRAPH, text=LONG), Node(Role.PARAGRAPH, text="Second."),
               text="\ufffc\ufffc", attrs={"DocURL": "https://example.org/a"})
    page = document.read_active_document(atspi=fake(app("Web", frame(doc))))
    assert page["text"] == f"{LONG}\n\nSecond.\n" and page["url"] == "https://example.org/a"


@pytest.mark.parametrize("address,path", [
    ("file:///home/sam/B%C3%BCcher/lease.pdf", "/home/sam/Bücher/lease.pdf"),
    ("file://localhost/tmp/a", "/tmp/a"), ("file://server/share/a", ""),
    ("file:///tmp/a%00b", ""), ("javascript:alert(1)", ""), ("http://[", "")])
def test_only_a_file_on_this_computer_is_a_path(address, path):
    assert document._local_path(address) == path


def test_a_document_on_disk_is_enough_without_any_text():
    doc = Node(Role.DOCUMENT_WEB, attrs={"DocURL": "file:///home/sam/lease.pdf"})
    page = document.read_active_document(atspi=fake(app("Viewer", frame(doc))))
    assert page["ok"] and page["path"] == "/home/sam/lease.pdf"


def test_harbors_own_window_is_never_the_one_read(monkeypatch):
    tree = fake(app(document.HARBOR, frame(Node(Role.TEXT, text=LONG))))
    assert document.read_active_document(atspi=tree)["reason"] == document.NO_WINDOW


def test_each_dead_end_has_its_reason(monkeypatch):
    empty = document.read_active_document(atspi=fake(app("Blank", frame())))
    assert not empty["ok"] and empty["reason"] == document.NO_TEXT
    monkeypatch.setattr(document, "_atspi", lambda: None)
    assert document.read_active_document()["reason"] == document.NO_SERVICE


def test_an_app_that_stops_answering_is_skipped():
    class Stuck(Node):
        def get_role(self): raise RuntimeError("timeout from dbind")
    page = document.read_active_document(atspi=fake(app("E", frame(Stuck(Role.TEXT), Node(Role.TEXT, text=LONG)))))
    assert page["text"].startswith("The boiler")


def test_a_huge_page_stops_at_the_limits(monkeypatch):
    monkeypatch.setattr(document, "MAX_CHARS", 100)
    page = document.read_active_document(atspi=fake(app("E", frame(Node(Role.TEXT, text="word " * 500)))))
    assert page["partial"] and len(page["text"]) <= 102
    monkeypatch.setattr(document, "MAX_NODES", 3)
    many = frame(*[Node(Role.TEXT, text="ab") for _ in range(50)])
    assert document.read_active_document(atspi=fake(app("E", many)))["partial"]


def test_the_walk_can_be_taken_in_steps():
    tree = fake(app("E", frame(*[Node(Role.TEXT, text=LONG) for _ in range(20)])))
    reader = document.Reader(document.active_window(atspi=tree), timeout=5)
    steps = 1
    while not reader.step(budget=0):
        steps += 1
    assert 20 <= steps <= 22 and reader.page.text.count("boiler") == 20


@pytest.mark.parametrize("utf16", [False, True])
def test_a_passage_is_selected_whichever_way_the_app_counts(utf16):
    body = Node(Role.TEXT, text="  🇳🇱👩‍👧 " + LONG, utf16=utf16)
    if utf16:
        body_count = len(body.text.encode("utf-16-le")) // 2
        original = Text.get_character_count
        Text.get_character_count = staticmethod(lambda node: body_count)
    try:
        reader = document.Reader(document.active_window(atspi=fake(app("E", frame(body)))))
        assert reader.step(budget=5)
    finally:
        if utf16:
            Text.get_character_count = staticmethod(original)
    page = reader.page
    at = page.text.index("blue folder")
    assert page.reveal(at, len("blue folder"))
    assert body.selected == "blue folder" and body.scrolled
    assert not page.reveal(10_000, 3)


def test_a_different_text_than_the_one_read_is_not_selected():
    body = Node(Role.TEXT, text=LONG)
    reader = document.Reader(document.active_window(atspi=fake(app("E", frame(body)))))
    reader.step(budget=5)
    body.text = "Everything was rewritten meanwhile, so the old positions mean nothing now."
    reader.page.reveal(5, 6)
    assert body.selected is None


def test_a_sentence_with_a_link_inside_stays_one_sentence():
    link = Node(Role.STATIC, text="blue folder")
    para = Node(Role.PARAGRAPH, link, text="The form lives in the \ufffc beside the door, under the lamp.")
    page = document.read_active_document(atspi=fake(app("Web", frame(para))))
    assert page["text"] == "The form lives in the blue folder beside the door, under the lamp.\n\n"
