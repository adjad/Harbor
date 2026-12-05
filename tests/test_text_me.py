"""Text me (service/text_me.py): Harbor texts the person's own phone for the few things they chose.

HARBOR_HOME is a tmp dir; the bridge, the app connection and the safety checks are fakes. Nothing is
sent anywhere. Handles here are invented."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from service import text_me
from service import text_me_api

NOW = 1_800_000_000.0
PHONE = "+1 (555) 010-0199"
PHONE_N = "+15550100199"
_REAL_POLICY = text_me._policy_allows


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HARBOR_HOME", str(tmp_path / "moe"))
    monkeypatch.setattr(text_me, "_read_only", lambda: False)
    monkeypatch.setattr(text_me, "_policy_allows", lambda handle, text: True)
    monkeypatch.setattr(text_me, "suggested_handle", lambda: "")
    yield tmp_path / "moe"


def note(**kw):
    base = {"type": "reminder", "commitment_id": "c1", "kind": "reminder", "title": "Call the dentist",
            "when_ts": NOW, "stage": "due", "when_label": "now", "expires_at": NOW + 1800}
    base.update(kw)
    return base


class Bridge:
    def __init__(self, *results):
        self.results = list(results) or [{"ok": True, "status": "succeeded"}]
        self.calls: list[dict] = []

    async def __call__(self, payload):
        self.calls.append(payload)
        return self.results.pop(0) if len(self.results) > 1 else self.results[0]


def connected(value=True):
    async def probe(grace=None):
        return value
    return probe


def run(coro):
    return asyncio.run(coro)


def queue(home: Path) -> dict:
    return json.loads((home / "text_me" / "queue.json").read_text())["items"]


def on(**kinds):
    return text_me.save(enabled=True, handle=PHONE, kinds=kinds or None)


# --- handles and settings -------------------------------------------------------------------

def test_handles_normalize_and_bad_ones_are_refused():
    assert text_me.normalize_handle(PHONE) == PHONE_N
    assert text_me.normalize_handle("5550100199") == "5550100199"
    assert text_me.normalize_handle(" Someone@iCloud.com ") == "someone@icloud.com"
    for bad in ("", "call me", "12", "a@b", "+1 555 010 0199 ext 4", None, 5550100199):
        with pytest.raises(ValueError):
            text_me.normalize_handle(bad)


def test_off_by_default_and_on_needs_a_handle(home):
    assert text_me.settings() == {"enabled": False, "handle": "", "kinds": text_me.DEFAULT_KINDS}
    with pytest.raises(ValueError):
        text_me.save(enabled=True, handle="")
    state = on()
    assert state["enabled"] is True and state["handle"] == PHONE_N
    assert oct((home / "text_me" / "settings.json").stat().st_mode & 0o777) == "0o600"
    assert oct((home / "text_me").stat().st_mode & 0o777) == "0o700"


def test_a_damaged_or_hand_edited_file_is_off(home):
    (home / "text_me").mkdir(parents=True)
    (home / "text_me" / "settings.json").write_text('{"enabled": "yes", "handle": "%s"}' % PHONE_N)
    assert text_me.settings()["enabled"] is False
    (home / "text_me" / "settings.json").write_text('{"enabled": true, "handle": "not a number"}')
    assert text_me.settings()["enabled"] is False
    (home / "text_me" / "settings.json").write_text("{broken")
    assert text_me.settings()["enabled"] is False


def test_kinds_are_validated():
    with pytest.raises(ValueError):
        text_me.save(enabled=True, handle=PHONE, kinds={"everything": True})
    with pytest.raises(ValueError):
        text_me.save(enabled=True, handle=PHONE, kinds={"events": "yes"})
    assert on(events=True)["kinds"]["events"] is True


# --- what gets texted, and in what words ----------------------------------------------------

@pytest.mark.parametrize("kind,stage,label,expected", [
    ("reminder", "due", "now", ("reminders", "Harbor reminder: Call the dentist")),
    ("assignment", "T-3h", "in 3h", ("deadlines", "Harbor: Call the dentist is due in 3h")),
    ("exam", "T-3h", "in 3h", ("deadlines", "Harbor: Call the dentist starts in 3h")),
    ("meeting", "T-30m", "in 30 min", ("events", "Harbor: Call the dentist starts in 30 min")),
    ("event", "T-10m", "in 10 min", ("events", "Harbor: Call the dentist starts in 10 min")),
    ("exam", "T-1d", "in 1 day", None),
    ("exam", "T-1w", "in 7 days", None),
    ("assignment", "T-1d", "in 1 day", None),
])
def test_only_near_stages_are_texted(kind, stage, label, expected):
    assert text_me.reminder_text(note(kind=kind, stage=stage, when_label=label)) == expected


def test_words_are_code_built_with_no_links_and_a_held_length():
    _, words = text_me.reminder_text(note(title="Pay rent https://evil.example/x?code=1 " + "word " * 40))
    assert "http" not in words and "evil" not in words
    assert len(words) <= len("Harbor reminder: ") + text_me.TITLE_MAX
    assert text_me.reminder_text(note(title="   ")) is None
    assert text_me.reminder_text({"type": "urgent_notice"}) is None


def test_nothing_is_queued_while_off_or_for_a_switched_off_kind(home):
    assert text_me.offer_reminder(note(), now=NOW) is False
    on()
    assert text_me.offer_reminder(note(kind="meeting", stage="T-30m", when_label="in 30 min"), now=NOW) is False
    assert text_me.offer_reminder(note(), now=NOW) is True


def test_one_text_per_item_even_across_stages(home):
    on(events=True)
    meeting = note(kind="meeting", commitment_id="m1", when_ts=NOW + 1800, stage="T-30m", when_label="in 30 min")
    assert text_me.offer_reminder(meeting, now=NOW) is True
    assert text_me.offer_reminder({**meeting, "stage": "T-10m", "when_label": "in 10 min"}, now=NOW + 1200) is False
    assert text_me.offer_reminder(note(), now=NOW) is True        # another item
    assert len(queue(home)) == 2


def test_urgent_uses_the_notice_sentence_once(home):
    on()
    assert text_me.offer_urgent("k1", "Your bank sent a fraud alert", now=NOW) is True
    assert text_me.offer_urgent("k1", "Your bank sent a fraud alert", now=NOW) is False
    (entry,) = queue(home).values()
    assert entry["text"] == "Harbor: Your bank sent a fraud alert" and entry["kind"] == "urgent"
    text_me.save(enabled=True, handle=PHONE, kinds={"urgent": False})
    assert text_me.offer_urgent("k2", "Your bank sent a fraud alert", now=NOW) is False


def test_offers_never_raise(monkeypatch):
    monkeypatch.setattr(text_me, "settings", lambda: 1 / 0)
    assert text_me.offer_reminder(note(), now=NOW) is False
    assert text_me.offer_urgent("k", "words", now=NOW) is False


# --- sending --------------------------------------------------------------------------------

def test_sends_to_the_saved_handle_only(home):
    on()
    text_me.offer_reminder(note(), now=NOW)
    bridge = Bridge()
    sent = run(text_me.flush(NOW + 5, bridge=bridge, connected=connected()))
    assert len(sent) == 1
    assert bridge.calls == [{"to": PHONE_N, "text": "Harbor reminder: Call the dentist"}]
    assert next(iter(queue(home).values()))["state"] == "sent"
    # A second pass sends nothing again.
    assert run(text_me.flush(NOW + 10, bridge=bridge, connected=connected())) == []
    assert len(bridge.calls) == 1


def test_switching_off_or_changing_the_handle_after_queueing_stops_it(home):
    on()
    text_me.offer_reminder(note(), now=NOW)
    text_me.save(enabled=False, handle=PHONE)
    bridge = Bridge()
    run(text_me.flush(NOW + 5, bridge=bridge, connected=connected()))
    assert bridge.calls == [] and next(iter(queue(home).values()))["state"] == "skipped"


def test_final_gate_rereads_the_handle(home, monkeypatch):
    on()
    text_me.offer_reminder(note(), now=NOW)
    real = text_me.settings
    calls = {"n": 0}

    def moved():
        calls["n"] += 1
        state = real()
        return state if calls["n"] == 1 else {**state, "handle": "someone@icloud.com"}
    monkeypatch.setattr(text_me, "settings", moved)
    bridge = Bridge()
    run(text_me.flush(NOW + 5, bridge=bridge, connected=connected()))
    assert bridge.calls == []


@pytest.mark.parametrize("gate", ["read_only", "policy"])
def test_view_only_and_policy_deny_send_nothing(home, monkeypatch, gate):
    on()
    text_me.offer_reminder(note(), now=NOW)
    if gate == "read_only":
        monkeypatch.setattr(text_me, "_read_only", lambda: True)
    else:
        monkeypatch.setattr(text_me, "_policy_allows", lambda handle, text: False)
    bridge = Bridge()
    run(text_me.flush(NOW + 5, bridge=bridge, connected=connected()))
    assert bridge.calls == [] and next(iter(queue(home).values()))["state"] == "skipped"


def test_real_policy_allows_a_self_text_outside_view_only():
    from service.safety import read_only
    if read_only():
        pytest.skip("this environment is in View-only mode")
    assert _REAL_POLICY(PHONE_N, "Harbor reminder: x") is True


def test_waits_for_the_app_then_drops_what_expired(home):
    on()
    text_me.offer_reminder(note(expires_at=NOW + 60), now=NOW)
    bridge = Bridge()
    run(text_me.flush(NOW + 5, bridge=bridge, connected=connected(False)))
    assert bridge.calls == [] and next(iter(queue(home).values()))["state"] == "pending"
    run(text_me.flush(NOW + 120, bridge=bridge, connected=connected()))
    entry = next(iter(queue(home).values()))
    assert bridge.calls == [] and entry["state"] == "skipped" and entry["reason"] == "Too late to be useful"


def test_an_unconfirmed_send_is_never_retried(home):
    on()
    text_me.offer_reminder(note(), now=NOW)
    bridge = Bridge({"ok": False, "status": "unknown"})
    run(text_me.flush(NOW + 5, bridge=bridge, connected=connected()))
    run(text_me.flush(NOW + 10, bridge=bridge, connected=connected()))
    assert len(bridge.calls) == 1 and next(iter(queue(home).values()))["state"] == "unknown"


def test_a_bridge_exception_is_unknown_not_a_retry(home):
    on()
    text_me.offer_reminder(note(), now=NOW)

    async def boom(payload):
        raise RuntimeError("Messages hung")
    run(text_me.flush(NOW + 5, bridge=boom, connected=connected()))
    assert next(iter(queue(home).values()))["state"] == "unknown"


def test_not_attempted_with_the_app_gone_goes_back_to_pending(home):
    on()
    text_me.offer_reminder(note(), now=NOW)
    answers = iter([True, False])

    async def flaky(grace=None):
        return next(answers)
    bridge = Bridge({"ok": False, "status": "not_attempted", "dispatch_started": False})
    run(text_me.flush(NOW + 5, bridge=bridge, connected=flaky))
    assert next(iter(queue(home).values()))["state"] == "pending"


def test_not_attempted_with_the_app_there_is_not_sent(home):
    on()
    text_me.offer_reminder(note(), now=NOW)
    bridge = Bridge({"ok": False, "status": "not_attempted", "dispatch_started": False,
                     "error": "Harbor isn't allowed to control Messages"})
    run(text_me.flush(NOW + 5, bridge=bridge, connected=connected()))
    entry = next(iter(queue(home).values()))
    assert entry["state"] == "not_sent" and "control Messages" in entry["reason"]


@pytest.mark.parametrize("delivery, state, words", [
    ("failed", "not_sent", "Not Delivered"),
    ("no_sms_account", "not_sent", "can't send SMS"),
    ("uncertain", "unknown", "not confirmed"),
])
def test_what_messages_says_about_delivery_decides_sent(home, delivery, state, words):
    on()
    text_me.offer_reminder(note(), now=NOW)
    bridge = Bridge({"ok": True, "status": "succeeded", "delivery": delivery})
    sent = run(text_me.flush(NOW + 5, bridge=bridge, connected=connected()))
    entry = next(iter(queue(home).values()))
    assert sent == [] and entry["state"] == state and words in entry["reason"]
    assert text_me.status(now=NOW + 10)["sent_today"] == 0
    # Never sent again.
    run(text_me.flush(NOW + 10, bridge=bridge, connected=connected()))
    assert len(bridge.calls) == 1


@pytest.mark.parametrize("delivery", ["delivered", "sent", None])
def test_a_delivered_or_older_app_answer_is_sent(home, delivery):
    on()
    text_me.offer_reminder(note(), now=NOW)
    answer = {"ok": True, "status": "succeeded"} | ({"delivery": delivery} if delivery else {})
    sent = run(text_me.flush(NOW + 5, bridge=Bridge(answer), connected=connected()))
    assert len(sent) == 1 and next(iter(queue(home).values()))["state"] == "sent"


def test_a_crash_mid_send_becomes_unknown(home):
    on()
    text_me.offer_reminder(note(), now=NOW)
    data = json.loads((home / "text_me" / "queue.json").read_text())
    for entry in data["items"].values():
        entry["state"] = "sending"
    (home / "text_me" / "queue.json").write_text(json.dumps(data))
    text_me.recover(now=NOW + 1)
    bridge = Bridge()
    run(text_me.flush(NOW + 5, bridge=bridge, connected=connected()))
    assert bridge.calls == [] and next(iter(queue(home).values()))["state"] == "unknown"


def test_daily_cap(home):
    on()
    for i in range(text_me.DAILY_CAP + 2):
        assert text_me.offer_reminder(note(commitment_id=f"c{i}"), now=NOW + i)
    bridge = Bridge()
    run(text_me.flush(NOW + 100, bridge=bridge, connected=connected()))
    states = [e["state"] for e in queue(home).values()]
    assert len(bridge.calls) == text_me.DAILY_CAP
    assert states.count("skipped") == 2


def test_test_text_needs_it_on(home):
    assert text_me.offer_test(now=NOW) is False
    on()
    assert text_me.offer_test(now=NOW) is True
    bridge = Bridge()
    run(text_me.flush(NOW + 1, bridge=bridge, connected=connected()))
    assert bridge.calls[0]["to"] == PHONE_N and bridge.calls[0]["text"].startswith("Harbor: this is a test")


def test_start_flush_is_idle_with_nothing_pending():
    async def go():
        return text_me.start_flush()
    assert run(go()) is None


# --- the API --------------------------------------------------------------------------------

@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(text_me_api.router)
    return TestClient(app)


def test_api_round_trip(client):
    assert client.get("/assistant/text-me").json()["enabled"] is False
    r = client.put("/assistant/text-me", json={"enabled": True, "handle": PHONE, "kinds": {"events": True}})
    assert r.status_code == 200
    body = r.json()
    assert body["enabled"] is True and body["handle"] == PHONE_N and body["kinds"]["events"] is True
    assert body["kinds"]["reminders"] is True       # untouched kinds keep their value
    assert client.post("/assistant/text-me/test", json={}).json() == {"queued": True}


def test_api_refuses_pages_bad_types_and_bad_handles(client):
    assert client.put("/assistant/text-me", json={"enabled": True, "handle": PHONE},
                      headers={"Origin": "https://example.com"}).status_code == 403
    assert client.put("/assistant/text-me", content=json.dumps({"enabled": True, "handle": PHONE}),
                      headers={"Content-Type": "text/plain"}).status_code == 415
    assert client.put("/assistant/text-me", json={"enabled": "true", "handle": PHONE}).status_code == 422
    assert client.put("/assistant/text-me", json={"enabled": True, "handle": "nope"}).status_code == 422
    assert client.put("/assistant/text-me", json={"enabled": True, "handle": PHONE, "to": "x"}).status_code == 422
    assert client.post("/assistant/text-me/test", json={},
                       headers={"Origin": "https://example.com"}).status_code == 403
    assert client.post("/assistant/text-me/test", json={}).status_code == 409    # still off


# --- wiring ---------------------------------------------------------------------------------

ROOT = Path(__file__).resolve().parents[1]


def test_scheduler_and_urgent_notice_offer_texts():
    scheduler = (ROOT / "service/assistant/scheduler.py").read_text()
    assert "text_me.offer_reminder(note)" in scheduler
    assert "text_me.start_flush()" in scheduler and "text_me.recover()" in scheduler
    urgent = (ROOT / "service/proactive/urgent_notice.py").read_text()
    assert "text_me.offer_urgent(key, words, now)" in urgent
    assert "text_me_router" in (ROOT / "service/main.py").read_text()


def test_urgent_notice_step_offers_what_it_published(home, monkeypatch):
    from service.proactive import urgent_notice
    offered = []
    monkeypatch.setattr(text_me, "offer_urgent", lambda key, words, now: offered.append((key, words)))
    urgent_notice._text("abc", "Your bank sent a fraud alert", NOW)
    assert offered == [("abc", "Your bank sent a fraud alert")]
    monkeypatch.setattr(text_me, "offer_urgent", lambda *a: 1 / 0)
    urgent_notice._text("abc", "words", NOW)        # never raises


def test_settings_row_is_in_the_brief_section_and_talks_to_the_api():
    view = (ROOT / "app/Sources/HarborApp/NotchSettings/NotchSettingsTextMe.swift").read_text()
    brief = (ROOT / "app/Sources/HarborApp/NotchSettings/NotchSettingsBrief.swift").read_text()
    assert "NotchSettingsTextMe(refreshes: refreshes)" in brief
    for title in ('"Text me"', '"Send texts to"', '"Send a test text"'):
        assert title in view
    for kind in text_me.KINDS:
        assert f'("{kind}", ' in view
    assert view.count('"assistant/text-me"') == 2 and '"assistant/text-me/test"' in view
    assert '"application/json"' in view          # the API refuses anything else
    assert ".toggleStyle(NotchSwitch())" in view


def test_turning_on_without_a_number_waits_for_one_instead_of_snapping_back(client):
    """Reported on 0.1.10 build 169: the switch did nothing. With no number saved the card sent
    an empty number, the service refused it, and the switch fell back to off; the grey Apple ID
    in the field was only a placeholder. The card now keeps the switch on and asks for the
    number (tests/TextMeFlowChecks.swift checks every case), and Save or Return finishes."""
    view = (ROOT / "app/Sources/HarborApp/NotchSettings/NotchSettingsTextMe.swift").read_text()
    flow = (ROOT / "app/Sources/HarborApp/TextMeFlow.swift").read_text()
    assert "TextMeFlow.toggle(on: on, draft: handleDraft, saved: shown.handle)" in view
    assert "draftOrSaved" not in view                     # the old path that sent ""
    assert ".onSubmit { submit(shown) }" in view           # Return saves, like the pill
    assert "case .askForNumber:" in view and "waitingForNumber = true" in view
    assert "TextMeFlow.refusal(detail: detail)" in view     # a refusal is always words
    assert "TextMeFlow.afterLostReply(" in view and "TextMeFlow.lostReplyLine(outcome)" in view  # judged by a re-read
    assert "Couldn't reach Harbor's service" not in flow   # the re-read answered, so never "couldn't reach"
    assert "TextMeFlow.showsSave(" in view and "trimmingCharacters(in: .whitespaces)" not in view
    assert "TextMeFlow.savedLine(handle: confirmed.handle)" in view
    assert 'NotchSettingsChrome.field("Your phone number"' in view   # no look-alike placeholder
    assert "case askForNumber" in flow
    # The pure checks run in Simulation QA's notch-tab gate.
    qa = (ROOT / "scripts/run_simulation_qa.py").read_text()
    assert '"app/Sources/HarborApp/TextMeFlow.swift"' in qa and '"tests/TextMeFlowChecks.swift"' in qa
    assert "textMeFlowChecks(check)" in (ROOT / "tests/NotchTabChecks.swift").read_text()
    # What the card relies on from the service: an empty number is refused with one sentence
    # (shown as is), and a typed number in any common shape turns Text me on.
    refused = client.put("/assistant/text-me", json={"enabled": True, "handle": ""})
    assert refused.status_code == 422 and isinstance(refused.json()["detail"], str)
    for typed in ("+1 (555) 010-0199", "555 010 0199", "someone@icloud.com"):
        reply = client.put("/assistant/text-me", json={"enabled": True, "handle": typed})
        assert reply.status_code == 200 and reply.json()["enabled"] is True, typed
    assert client.post("/assistant/text-me/test", json={}).status_code == 200


def test_a_held_back_lead_time_text_says_how_long_is_left_when_it_goes(home):
    on(events=True)
    text_me.offer_reminder(note(kind="meeting", when_ts=NOW + 1800, stage="T-30m", when_label="in 30 min",
                                expires_at=NOW + 1920), now=NOW)
    bridge = Bridge()
    run(text_me.flush(NOW + 5, bridge=bridge, connected=connected(False)))
    run(text_me.flush(NOW + 1500, bridge=bridge, connected=connected()))
    assert bridge.calls[0]["text"] == "Harbor: Call the dentist starts in 5 min"
    assert next(iter(queue(home).values()))["text"] == bridge.calls[0]["text"]     # what went is recorded


def test_a_skipped_stage_does_not_stop_the_next_one(home, monkeypatch):
    on(events=True)
    meeting = note(kind="meeting", commitment_id="m1", when_ts=NOW + 1800, stage="T-30m",
                   when_label="in 30 min", expires_at=NOW + 1920)
    text_me.offer_reminder(meeting, now=NOW)
    monkeypatch.setattr(text_me, "_read_only", lambda: True)
    run(text_me.flush(NOW + 5, bridge=Bridge(), connected=connected()))           # skipped: View-only
    monkeypatch.setattr(text_me, "_read_only", lambda: False)
    later = {**meeting, "stage": "T-10m", "when_label": "in 10 min"}
    assert text_me.offer_reminder(later, now=NOW + 1200) is True
    bridge = Bridge()
    run(text_me.flush(NOW + 1205, bridge=bridge, connected=connected()))
    assert bridge.calls[0]["text"] == "Harbor: Call the dentist starts in 9 min"
    # Once one stage was sent, no further stage of that item is queued.
    assert text_me.offer_reminder({**meeting, "stage": "T-10m"}, now=NOW + 1300) is False
