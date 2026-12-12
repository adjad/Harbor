"""Drafts on Linux (service/providers/mail/draft.py): a window in the person's own mail app,
and nothing sent. The desktop is a stand-in with the shape of service/linux/bus.py."""
from __future__ import annotations

import asyncio
import contextlib
import sys
import types

import pytest

from service import hostplatform
from service.providers.mail import draft

PAYLOAD = {"to": ["ann@example.test"], "cc": [], "subject": "Hello", "body": "Plain words.\nSecond line."}


class BusError(Exception):
    pass


@pytest.fixture
def desktop(monkeypatch):
    """What the portal was asked, and what it answers."""
    import service.linux
    world = types.SimpleNamespace(version=4, answer=(0, {}), asked=[])

    class Session:
        def portal(self, *request):
            world.asked.append(request)
            if isinstance(world.answer, Exception):
                raise world.answer
            return world.answer

    @contextlib.contextmanager
    def connect(which="session"):
        yield Session()
    bus = types.ModuleType("service.linux.bus")
    bus.BusError, bus.connect, bus.portal_version = BusError, connect, lambda interface: world.version
    bus.__spec__ = types.SimpleNamespace(name="service.linux.bus")
    monkeypatch.setitem(sys.modules, "service.linux.bus", bus)
    monkeypatch.setattr(service.linux, "bus", bus, raising=False)
    return world


def test_one_person_gets_a_filled_in_window(desktop):
    desktop.version = 1
    assert draft.compose(PAYLOAD) == {"ok": True}
    [(interface, method, signature, args, options, wait)] = desktop.asked
    assert (interface, method, signature, args) == ("org.freedesktop.portal.Email", "ComposeEmail", "s", ("",))
    assert options == {"address": ("s", "ann@example.test"), "subject": ("s", "Hello"),
                       "body": ("s", "Plain words.\nSecond line.")}
    assert 0 < wait < 45, "done before the tool stops waiting"


def test_several_people_need_a_portal_that_can_name_them_all(desktop):
    many = {**PAYLOAD, "to": ["ann@example.test", "ben@example.test"], "cc": ["cy@example.test"]}
    desktop.version = 2
    assert draft.compose(many) == {"ok": False, "error": draft._OLD_PORTAL} and not desktop.asked
    desktop.version = 3
    assert draft.compose(many)["ok"]
    options = desktop.asked[0][4]
    assert options["addresses"] == ("as", many["to"]) and options["cc"] == ("as", many["cc"])
    assert "address" not in options


@pytest.mark.parametrize("change", [
    {"to": []}, {"to": ["not an address"]}, {"cc": ["a@b@c"]}, {"to": ["ann@example.test\nBcc: x@example.test"]},
    {"body": "x" * 100_001}, {"body": "é" * 20_000}, {"body": "a\0b"}])
def test_what_cannot_be_opened_is_refused_before_asking(desktop, change):
    assert draft.compose({**PAYLOAD, **change})["ok"] is False and not desktop.asked


def test_a_subject_is_one_line(desktop):
    draft.compose({**PAYLOAD, "subject": "Hello\r\nBcc: x@example.test"})
    assert desktop.asked[0][4]["subject"] == ("s", "Hello Bcc: x@example.test")


@pytest.mark.parametrize("answer", [(1, {}), (2, {}), TimeoutError("late"), BusError("Plain words. were refused")])
def test_no_window_is_never_called_a_draft(desktop, answer):
    desktop.answer = answer
    result = draft.compose(PAYLOAD)
    assert result["ok"] is False and "Plain words" not in result["error"]


async def test_drafts_are_offered_once_the_desktop_can_open_one(desktop, monkeypatch):
    import service.linux
    registered = []
    executors = types.SimpleNamespace(register=lambda kind, handler: registered.append((kind, handler)))
    monkeypatch.setitem(sys.modules, "service.linux.executors", executors)
    monkeypatch.setattr(service.linux, "executors", executors, raising=False)
    monkeypatch.setattr(draft, "PROBE_AGAIN_S", 0.01)
    desktop.version = 0
    task = asyncio.create_task(draft.offer())
    await asyncio.sleep(0.05)
    assert not registered and not task.done()
    desktop.version = 4
    await asyncio.wait_for(task, 2)
    assert registered == [("draft_email", draft.compose)]


async def test_a_build_without_the_desktop_part_offers_none(monkeypatch):
    monkeypatch.setattr(draft.importlib.util, "find_spec", lambda name: None)
    await asyncio.wait_for(draft.offer(), 1)


async def test_the_tool_s_receipt_counts_as_a_draft_and_a_refusal_does_not(monkeypatch):
    from service.tools import action_tools as A
    from service.tools.registry import classify_tool_outcome
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    answer = {"ok": True}

    async def ask(kind, payload, *a, **k):
        assert kind == "draft_email"
        return answer
    monkeypatch.setattr(A, "app_request", ask)
    said = await A.draft_email("ann@example.test", "Hello", "Plain words.")
    assert classify_tool_outcome("draft_email", said).status == "succeeded" and "nothing has been sent" in said
    answer = {"ok": False, "error": draft._NO_WINDOW}
    said = await A.draft_email("ann@example.test", "Hello", "Plain words.")
    assert classify_tool_outcome("draft_email", said).status == "failed"
