"""The nine tools of service/linux/features/today.py on Linux: offered with no account
connected, hidden with the learning switch, never sent to a cloud model, and worded for Linux.
Invented data only; nothing is read from or sent to a real account."""
from __future__ import annotations

import asyncio
import re
import time
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

import service.skills.tools  # noqa: F401
import service.tools  # noqa: F401 - registers every built-in tool
from service import hostplatform
from service.agent import loop
from service.assistant.store import AssistantStore
from service.linux import capabilities
from service.linux.features import today
from service.tools import assistant_tools, behavior_tools, everyday, search_coverage
from service.tools.registry import REGISTRY, routable_tool_names

NINE = ("daily_brief", "get_my_day_plan", "get_recent_activity", "collect_task_evidence", "search_coverage",
        "predict_my_day", "my_patterns", "correct_pattern", "describe_me")
ABOUT_THE_PERSON = ("predict_my_day", "my_patterns", "correct_pattern", "describe_me")
MAC_WORDS = re.compile(r"\bMac\b|macOS|Apple|iMessage|System Settings|Full Disk|\bnotch\b")


@pytest.fixture
def linux(monkeypatch):
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setattr(hostplatform, "IS_MACOS", False)
    monkeypatch.setenv("HARBOR_BEHAVIOR", "1")
    before = {name: REGISTRY[name].unavailable_reason for name in hostplatform.MAC_ONLY_TOOLS if name in REGISTRY}
    capabilities.use_features({"today": today})
    hostplatform.hide_mac_only_tools()
    behavior_tools.sync_availability()
    yield
    capabilities.use_features(None)
    for name, reason in before.items():
        REGISTRY[name].unavailable_reason = reason


def test_the_file_declares_its_nine_tools_and_needs_no_account():
    assert tuple(today.TOOLS) == NINE == tuple(today.tools())
    assert not any(today.TOOLS.values()) and not any(today.tools().values())
    assert capabilities.declared_in(Path(today.__file__).read_text(encoding="utf-8")) == today.TOOLS


def test_all_nine_are_offered_and_other_parts_tools_stay_hidden(linux):
    assert {name: REGISTRY[name].unavailable_reason for name in NINE} == dict.fromkeys(NINE, "")
    offered = routable_tool_names()
    assert {name for name in NINE if not REGISTRY[name].internal} <= set(offered)
    assert REGISTRY["view_emails"].unavailable_reason == hostplatform.MAC_ONLY_TOOLS["view_emails"]


def test_the_learning_switch_hides_the_four_and_gives_them_back(linux, monkeypatch):
    monkeypatch.setenv("HARBOR_BEHAVIOR", "0")
    behavior_tools.sync_availability()
    assert all(REGISTRY[name].unavailable_reason == behavior_tools._OFF for name in ABOUT_THE_PERSON)
    assert not set(ABOUT_THE_PERSON) & set(routable_tool_names())
    assert REGISTRY["daily_brief"].unavailable_reason == ""
    capabilities.changed("today")               # another part's news doesn't turn them on behind the switch
    assert all(REGISTRY[name].unavailable_reason == behavior_tools._OFF for name in ABOUT_THE_PERSON)
    monkeypatch.setenv("HARBOR_BEHAVIOR", "1")
    behavior_tools.sync_availability()
    assert not any(REGISTRY[name].unavailable_reason for name in ABOUT_THE_PERSON)


def test_starting_with_learning_off_never_offers_the_four(monkeypatch):
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setattr(hostplatform, "IS_MACOS", False)
    monkeypatch.setenv("HARBOR_BEHAVIOR", "0")
    before = {name: REGISTRY[name].unavailable_reason for name in hostplatform.MAC_ONLY_TOOLS if name in REGISTRY}
    try:
        capabilities.use_features({})
        hostplatform.hide_mac_only_tools()          # as a build without this file had them
        capabilities.use_features({"today": today})
        hostplatform.hide_mac_only_tools()
        behavior_tools.sync_availability()
        assert all(REGISTRY[name].unavailable_reason for name in ABOUT_THE_PERSON)
    finally:
        capabilities.use_features(None)
        for name, reason in before.items():
            REGISTRY[name].unavailable_reason = reason


def test_what_describes_the_person_never_goes_to_a_cloud_model(linux):
    """The limit is the Mac's: the one list of tools whose answers a cloud model may read."""
    assert loop._CLOUD_PUBLIC_READ_TOOLS == {"web_search", "get_weather", "get_stock_price"}
    assert not set(NINE) & loop._CLOUD_PUBLIC_READ_TOOLS


ARGS = {"my_patterns": {"query": "exercise"}, "correct_pattern": {"status": "rejected", "text": "exercise"}}


class FixtureModel:
    """Answers every step with one fixed line."""

    async def ensure_only(self, *_args, **_more):
        pass

    async def stream_events(self, *_args, **_more):
        yield {"kind": "final", "message": {"role": "assistant", "content": "Fixture answer.", "tool_calls": None}}


@pytest.mark.parametrize("cloud", [True, False])
@pytest.mark.parametrize("name", NINE)
def test_a_cloud_turn_refuses_to_run_them(linux, monkeypatch, name, cloud):
    ran, said = [], []

    def func(**_args):
        ran.append(name)
        return "Invented private line"
    monkeypatch.setattr(REGISTRY[name], "func", func)
    monkeypatch.setattr(loop, "audit", lambda *a, **k: None)

    async def emit(event):
        said.append(event)
    approver = type("Approver", (), {"confirm": AsyncMock(return_value=True)})()
    answer = asyncio.run(loop.run_agent(
        FixtureModel(), "fixture-model", [{"role": "user", "content": "What do you know about me?"}], emit, approver,
        direct_calls=[(name, ARGS.get(name, {}))], public_web_synthesis=cloud))
    assert ran == ([] if cloud else [name])     # the same call does run when the answer stays here
    if cloud:
        assert "Invented private line" not in repr((answer, said))


# ---- what they say

def test_coverage_names_what_is_connected_and_what_each_other_one_needs(linux):
    everything = search_coverage.search_coverage()
    assert f"Email: {hostplatform.MAC_ONLY_TOOLS['summarize_emails']}" in everything
    assert not MAC_WORDS.search(everything)


def test_coverage_gives_the_range_once_a_source_works(linux, monkeypatch):
    monkeypatch.setattr(capabilities, "reason", lambda tool: "")
    everything = search_coverage.search_coverage()
    for part in ("about 2 years", "Texts, through your phone: about 1 year", "Your calendar: up to about 1 year back",
                 "500 most recently-edited", "last 30 days"):
        assert part in everything, part
    assert not MAC_WORDS.search(everything)


def test_coverage_on_a_mac_is_unchanged():
    assert not hostplatform.IS_LINUX or pytest.skip("the Mac's wording")
    assert search_coverage.search_coverage().startswith("\n\n".join(search_coverage._COVERAGE.values()))


def test_the_day_brief_answers_with_nothing_connected_and_names_no_apple_app(linux, monkeypatch, tmp_path):
    store = AssistantStore(tmp_path / "assistant.db")
    monkeypatch.setattr(assistant_tools, "assistant_store", store)
    try:
        store.add_manual("Water the plants", time.time() + 3600)
        text = asyncio.run(everyday.daily_brief())
    finally:
        store._db.close()
    assert "Your reminders unknown" in text and "Water the plants" in text and "Calendar unknown" in text
    assert not MAC_WORDS.search(text), MAC_WORDS.search(text)


def test_doctor_says_whether_learning_is_on(monkeypatch):
    monkeypatch.setenv("HARBOR_BEHAVIOR", "1")
    assert [row[1] for row in today.doctor()] == ["ok", "ok"]
    monkeypatch.setenv("HARBOR_BEHAVIOR", "0")
    name, state, text = today.doctor()[1]
    assert (name, state) == (today.ROUTINES, "limited") and text.startswith("Off.")


def test_the_pages_email_requests_are_the_ones_the_service_takes(monkeypatch, tmp_path):
    """The Linux page's own requests, answered by the real routes: shown off, reviewed, on, paused."""
    import sys
    import time
    from pathlib import Path

    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from service.assistant import daily_workspace_api as api
    from service.assistant import day_plan_email, today_api
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "linux"))
    from harbor_shell.logic.day_email import DailyEmail
    from harbor_shell.logic.day_plan import Job

    store = day_plan_email.EmailStore(tmp_path / "state.sqlite3")
    monkeypatch.setattr(api, "email_store", lambda: store)
    monkeypatch.setattr(api, "email_contents", lambda *a: {"subject": "Your plan", "body": "9:00 AM Study", "ready": True})
    own = day_plan_email.SelfIdentity(("ada@mail.example",), time.time(), True, "epoch-1")
    monkeypatch.setattr(api, "self_identity", lambda: own)
    monkeypatch.setattr(day_plan_email, "_policy_allows", lambda _to: True)
    app = FastAPI()
    app.include_router(today_api.router)
    client = TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000))

    class Today:
        day, timezone = "2026-12-11", "America/Los_Angeles"

        def request(self, path, method="GET", body=None):
            answer, job = client.request(method, path, json=body), Job()
            assert answer.status_code == 200, answer.text
            job.finish((None, answer.json()))
            return job

    page = DailyEmail(Today(), lambda: None)
    page.load()
    assert page.status is not None and not page.status.enabled and page.recipient == "ada@mail.example"
    page.review()
    assert page.example.body == "9:00 AM Study"
    # The account is the mail part's to name; until it does, the page must not turn this on.
    if not page.example.account:
        page.turn_on()
        assert not store.settings()["enabled"]
        page.example = replace(page.example, account="ada@mail.example")
    page.turn_on()
    assert page.status.enabled and store.settings()["enabled"] and not page.error
    page.pause()
    assert not page.status.enabled and not store.settings()["enabled"]
    store.close()
