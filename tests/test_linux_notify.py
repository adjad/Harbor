"""Desktop notifications asked of Harbor's card (service/linux/notify.py), and the work a Mac
leaves until the app is connected. A stand-in card, invented text, no D-Bus and no account."""
from __future__ import annotations

import asyncio
import inspect
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from service import hostplatform
from service.assistant import outbox
from service.assistant.hub import Hub
from service.assistant.store import AssistantStore
from service.linux import api, executors, notify, peers


@pytest.fixture(autouse=True)
def hub(tmp_path, monkeypatch):
    made = Hub(AssistantStore(tmp_path / "assistant.db"))
    monkeypatch.setattr(outbox, "hub", made)
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setattr(hostplatform, "IS_MACOS", False)
    monkeypatch.setattr(executors, "_handlers", {})
    monkeypatch.setattr(executors, "_checks", {})
    monkeypatch.setattr(executors, "_unsure", set())
    notify._notices.clear()
    yield made
    notify._notices.clear()


async def shown(hub, answer, *args, **more):
    """send() with a card connected that answers `answer`: (what send said, the event)."""
    queue = hub.subscribe()
    asked = asyncio.create_task(notify.send(*args, **more))
    event = await asyncio.wait_for(queue.get(), 5)
    outbox.complete(event["action_id"], answer)
    said = await asked
    hub.unsubscribe(queue)
    return said, event


def test_with_no_card_nothing_is_claimed_to_be_shown():
    assert asyncio.run(notify.send("Invented", "Text", key="k")) is False
    assert not notify._notices


@pytest.mark.parametrize("answer, said", [({"ok": True}, True), ({"ok": False, "error": "none"}, False)])
def test_the_card_is_asked_and_its_answer_is_the_result(hub, answer, said):
    result, event = asyncio.run(shown(hub, answer, "Invented", "Text", key="k", sound="alarm",
                                      urgency="critical", actions=[("go", "Go")], on_action=print))
    assert result is said
    assert {name: event[name] for name in ("type", "key", "title", "body", "urgency", "sound", "actions")} == {
        "type": "ui_notify", "key": "k", "title": "Invented", "body": "Text", "urgency": "critical",
        "sound": "alarm", "actions": [["go", "Go"]]}
    assert hub.store.pending_events() == []                  # never replayed later


def test_a_button_works_once_and_only_for_the_notice_on_screen(hub):
    heard = []

    async def later(action):
        heard.append(action)

    async def scenario():
        offer = {"key": "k", "actions": [("go", "Go")]}
        _, old = await shown(hub, {"ok": True}, "One", "", on_action=heard.append, **offer)
        _, new = await shown(hub, {"ok": True}, "Two", "", on_action=later, **offer)
        assert not notify.pressed(old["notice"], "go")       # replaced
        assert not notify.pressed(new["notice"], "other")
        assert notify.pressed(new["notice"], "go") and not notify.pressed(new["notice"], "go")
        await asyncio.sleep(0.01)
        assert heard == ["go"]
        _, closed = await shown(hub, {"ok": True}, "Three", "", on_action=heard.append, **offer)
        await notify.close("k")
        assert not notify.pressed(closed["notice"], "go")

        def breaks(_action):
            raise SystemExit(1)
        _, bad = await shown(hub, {"ok": True}, "Four", "", on_action=breaks, **offer)
        assert notify.pressed(bad["notice"], "go")           # and the service goes on
    asyncio.run(scenario())


@pytest.mark.parametrize("after", [-1.0, 0.0, 1.0])
def test_a_button_pressed_after_the_notice_ran_out_does_nothing_and_says_so(hub, monkeypatch, after):
    heard, expires = [], 2_000_000_000.0
    _, event = asyncio.run(shown(hub, {"ok": True}, "Stand-up", "", key="k", actions=[("snooze", "Snooze")],
                                 on_action=heard.append, expires=expires))
    assert event["expires"] == expires
    monkeypatch.setattr(notify, "time", SimpleNamespace(time=lambda: expires + after))
    monkeypatch.setattr(peers, "is_shell", lambda request: True)
    app = FastAPI()
    app.include_router(api.router)
    press = lambda: TestClient(app).post(  # noqa: E731
        "/linux/notify", json={"notice": event["notice"], "action": "snooze"}).json()
    assert press() == ({"ok": True} if after < 0 else {"ok": False, "error": notify.TOO_LATE})
    assert heard == (["snooze"] if after < 0 else [])
    assert press() == {"ok": False}                          # gone either way


@pytest.mark.parametrize("wrong", [{"urgency": "loud"}, {"sound": "bang"}, {"key": ""}, {"actions": [("a", "A")]}])
def test_a_malformed_notification_is_refused(wrong):
    with pytest.raises(ValueError):
        asyncio.run(notify.send("Invented", "Text", **{"key": "k", **wrong}))


@pytest.mark.parametrize("card, status", [(False, 403), (True, 200)])
def test_only_the_card_may_press_a_button(monkeypatch, card, status):
    heard = []
    notify._notices["invented"] = notify._Notice("k", frozenset({"go"}), heard.append)
    monkeypatch.setattr(peers, "is_shell", lambda request: card)
    app = FastAPI()
    app.include_router(api.router)
    reply = TestClient(app).post("/linux/notify", json={"notice": "invented", "action": "go"})
    assert reply.status_code == status and heard == (["go"] if card else [])


@pytest.mark.parametrize("linux", [True, False])
def test_work_waits_for_the_app_only_on_a_mac(monkeypatch, linux):
    monkeypatch.setattr(hostplatform, "IS_LINUX", linux)
    away, here = SimpleNamespace(has_subscribers=False), SimpleNamespace(has_subscribers=True)
    assert executors.ready(away) is linux and executors.ready(here) is True
    assert executors.ready(away, "send_email") is False
    assert executors.ready(here, "send_email") is not linux  # a window can't send
    executors.register("send_email", lambda event: {}, calls_begin=True)
    assert executors.ready(away, "send_email") is linux


@pytest.mark.parametrize("says, ready", [
    (True, True), (False, False), (None, False), ("yes", False), (1, False),
    (RuntimeError("locked"), False), (SystemExit(1), False), (asyncio.CancelledError(), False)])
def test_an_executor_can_say_not_now(caplog, says, ready):
    """Calendar, reminders and mail register at start-up, also with no account connected."""
    def can_run():
        if isinstance(says, BaseException):
            raise says
        return says
    away = SimpleNamespace(has_subscribers=False)
    take_back = executors.register("send_email", lambda event: {}, calls_begin=True, can_run=can_run)
    assert executors.ready(away, "send_email") is ready
    assert executors.available("send_email") and executors.handler("send_email")    # a person may still ask
    assert "locked" not in caplog.text
    take_back()
    assert executors.ready(away, "send_email") is False
    executors._handlers["send_email"] = print               # as tests put a stand-in there
    assert executors.ready(away, "send_email") is True      # a check speaks only for its own executor
    del executors._handlers["send_email"]
    executors.register("send_email", lambda event: {}, calls_begin=True)
    assert executors.ready(away, "send_email") is True


def test_the_answer_is_asked_for_each_time_and_never_on_a_mac(monkeypatch):
    connected = []
    here = SimpleNamespace(has_subscribers=True)
    executors.register("send_email", lambda event: {}, calls_begin=True, can_run=lambda: bool(connected))
    assert executors.ready(here, "send_email") is False
    connected.append("an invented account")
    assert executors.ready(here, "send_email") is True
    connected.clear()
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    assert executors.ready(here, "send_email") is True


def test_a_failing_check_is_logged_once_and_never_its_words(caplog):
    def broken():
        raise RuntimeError("an invented address someone@example.invalid")
    executors.register("send_email", lambda event: {}, calls_begin=True, can_run=broken)
    for _ in range(3):
        assert executors.ready(None, "send_email") is False
    said = [record.getMessage() for record in caplog.records if "send_email" in record.getMessage()]
    assert len(said) == 1 and "example" not in said[0] and "RuntimeError" in said[0]


def test_ctrl_c_still_stops_it():
    def interrupted():
        raise KeyboardInterrupt
    executors.register("send_email", lambda event: {}, calls_begin=True, can_run=interrupted)
    with pytest.raises(KeyboardInterrupt):
        executors.ready(None, "send_email")


def test_registering_again_keeps_the_check_or_is_refused():
    def handle(event):
        return {}
    check = lambda: False  # noqa: E731
    executors.register("send_email", handle, calls_begin=True, can_run=check)
    executors.register("send_email", handle, calls_begin=True, can_run=check)      # the same: fine
    for other in (None, lambda: True):
        with pytest.raises(ValueError):
            executors.register("send_email", handle, calls_begin=True, can_run=other)
    assert executors.ready(None, "send_email") is False


def test_a_check_that_hands_back_a_coroutine_is_not_ready():
    async def later():
        return True
    made = []

    def sneaky():
        made.append(later())
        return made[-1]
    executors.register("send_email", lambda event: {}, calls_begin=True, can_run=sneaky)
    assert executors.ready(None, "send_email") is False
    assert inspect.getcoroutinestate(made[0]) == inspect.CORO_CLOSED     # not left to warn later


def test_the_check_must_be_a_plain_function():
    async def later():
        return False                                        # its coroutine would count as an answer

    class Waits:
        async def __call__(self):
            return True
    for wrong in (later, True, Waits()):
        with pytest.raises(TypeError):
            executors.register("send_email", lambda event: {}, calls_begin=True, can_run=wrong)
    assert executors.handler("send_email") is None
