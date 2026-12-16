"""The Meet page against the service's own recording routes: what it reads is there, what it
sends is accepted, and a place the person wasn't told about is refused before the microphone."""
from __future__ import annotations

import importlib.util

import pytest

from tests.linux.pages.fakes import FakeContext, press, said  # sets the import path
from harbor_shell.pages.meet.model import MeetModel  # noqa: E402

pytestmark = pytest.mark.skipif(
    importlib.util.find_spec("service.linux.voice") is None
    or importlib.util.find_spec("service.linux.voice.meeting_api") is None or importlib.util.find_spec("httpx") is None,
    reason="recording a meeting on Linux isn't merged yet")
HERE = "nothing leaves this computer"


@pytest.fixture
def goes(monkeypatch):
    from service import meetings_api
    to = {"audio": None, "notes": None}
    monkeypatch.setattr(meetings_api, "audio_destination", lambda: to["audio"])
    monkeypatch.setattr(meetings_api, "notes_destination", lambda: to["notes"])
    return to


@pytest.fixture
def meet(goes, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from service import harbor_reset, hostplatform, meetings_api
    from service.linux.voice import capture, meeting, meeting_api
    opened = []
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setattr(harbor_reset, "caller_is_shell", lambda _request: True)   # the card asks

    class NoMicrophone:
        def __init__(self):
            opened.append(1)
            raise capture.CaptureError("No microphone in a test.")
    monkeypatch.setattr(capture, "Recorder", NoMicrophone)
    monkeypatch.setattr(meeting.sign, "can_show", lambda: True)
    monkeypatch.setattr(meeting.sign, "claimed", "")
    monkeypatch.setattr(meeting, "_now", None)
    app = FastAPI()
    app.include_router(meeting_api.router)
    app.include_router(meetings_api.router)
    web = TestClient(app)

    def ask(method, path):
        def route(body):
            answer = web.request(method, path, json=body) if body is not None else web.request(method, path)
            return answer.status_code, answer.json()
        return route
    ctx = FakeContext({f"{method} {path}": ask(method, path) for method, path in (
        ("GET", "/meetings/record"), ("POST", "/meetings/record"), ("GET", "/meetings"))})
    page = MeetModel(ctx)
    ctx.show()
    return ctx, page, opened


def test_the_routes_say_where_both_go(goes, meet):
    ctx, page, _ = meet
    assert page.known and HERE in said(page)
    goes["notes"] = "OpenRouter"
    ctx.hide()
    ctx.show()
    assert page.known and HERE not in said(page) and "The words are sent to OpenRouter" in said(page)


def test_start_is_refused_when_the_audio_goes_elsewhere_now(goes, meet):
    _, page, opened = meet
    goes.update(audio="OpenRouter", notes="OpenRouter")             # after the page was drawn
    press(page, "start")
    assert "has changed" in said(page) and "sent to OpenRouter" in said(page) and not opened


def test_start_is_accepted_when_nothing_changed(meet):
    _, page, opened = meet
    press(page, "start")
    assert opened and "No microphone in a test." in said(page)      # past the check, and then no microphone
