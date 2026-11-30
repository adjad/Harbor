"""Important mail and texts are never filtered out by triage.

A false positive costs a glance; a silently dropped real message breaks trust. A model
error, a timeout or an odd reply must never turn into "nothing needs you", a benign
"code" must not hide a conversation, and a real secret hides only the content, never
that someone wrote. Real junk is still dropped.

Stub model replies and fixture rows only; nothing native, nothing live.
"""
import asyncio
import json
import os
import tempfile
from datetime import datetime
from zoneinfo import ZoneInfo

_scratch = tempfile.TemporaryDirectory(prefix="harbor-triage-keeps-")
os.environ.setdefault("HARBOR_HOME", _scratch.name)
os.environ.setdefault("MOE_DIR", _scratch.name)

import pytest

from service.proactive import cycle, judge, sources, triage
from service.proactive.store import ProactiveStore

TZ = "America/Los_Angeles"
NOW = datetime(2026, 10, 23, 10, 0, tzinfo=ZoneInfo(TZ)).timestamp()
ME = "rowan@example.com"


@pytest.fixture(autouse=True)
def user(monkeypatch):
    monkeypatch.setattr(triage, "user_names", lambda: ["Rowan Vale", "Rowan"])
    import service.memory.identity as identity
    monkeypatch.setattr(identity, "user_name", lambda: "Rowan Vale")
    monkeypatch.setattr(identity, "user_emails", lambda: [ME])


@pytest.fixture
def store(tmp_path):
    cycle._status.update(state="idle", progress={"done": 0, "total": 0}, error="")
    return ProactiveStore(tmp_path / "proactive")


def mail(mid, sender, address, subject, body, ago_h=2, **extra):
    return dict(ts=NOW - ago_h * 3600, account=ME, account_id="acct-1", sender=sender,
                sender_address=address, to=ME, subject=subject, message_id=mid, body=body, unread=True) | extra


def mail_item(*rows):
    return sources.mail_items(list(rows), mine={ME}, now=NOW, tz=TZ, linked=set(), own=ME)


def text_item(label, line, ago_s=3600):
    return sources.text_items([(NOW - ago_s, label, f"{label}: {line}")], now=NOW, own=ME)


def item(text, *, source="messages", who="Juno", title="Juno", person=True, **extra):
    return {"id": f"{source}:x", "source": source, "who": who, "title": title, "text": text,
            "lines": [text.partition(": ")[2] or text], "person": person, "account": ME, "hash": "h"} | extra


def replying(reply):
    async def model(system, material, abort, tokens):
        return reply
    return model


def triaged(it, reply):
    return asyncio.run(triage.triage_item(it, replying(reply) if not callable(reply) else reply, lambda: False))


def run(store, items, model, *, now=NOW, light=False):
    return asyncio.run(cycle.run_cycle(
        now=now, tz=TZ, force=True, reply_fn=model, abort=lambda: False, collect=lambda n, z: list(items),
        schedule_fn=lambda n, z: {"calendar": [], "reminders": []}, store=store, resolve=lambda i: None,
        linked=set(), own=ME, allowed={"Rowan", "Vale"}, freeze=lambda ref: None, light=light))


def snap(store):
    return cycle.snapshot(now=NOW, tz=TZ, store=store, own=ME, linked=set(),
                          schedule_fn=lambda n, z: {"calendar": [], "reminders": []})


class Model:
    """A triage reply chosen per test; the judge picks nothing."""

    def __init__(self, triage_reply):
        self.triage_reply = triage_reply
        self.seen = []

    async def __call__(self, system, material, abort, tokens):
        self.seen.append(material)
        if "ONE email thread or text conversation" in system:
            if isinstance(self.triage_reply, Exception):
                raise self.triage_reply
            return self.triage_reply if isinstance(self.triage_reply, str) else json.dumps(self.triage_reply)
        if "You pick what the user should act on next" in system:
            return json.dumps({"summary": "", "items": []})
        return "ok"


# --- failures keep the item ----------------------------------------------------------------------

PLEASE_CALL = mail("<p1@x>", "Dana Reyes", "dana@example.org", "Lease question",
                   "Hi, please call me at 415-555-0142 about the lease when you can.")


@pytest.mark.parametrize("reply", [
    "this is not json at all",
    '{"title": "Lease", "summary": "Dana',
    TimeoutError("model timed out"),
])
def test_a_failed_triage_keeps_a_persons_mail_visible(store, reply):
    [it] = mail_item(PLEASE_CALL)
    run(store, [it], Model(reply))
    threads = snap(store)["threads"]
    [thread] = [t for t in threads if t["who"] == "Dana Reyes"]
    assert thread["title"] == "Lease question"
    assert thread["summary"] == "Dana Reyes emailed: Lease question."
    assert store.triage_get(it["id"], cycle._tkey(it))["status"] == "failed"


def test_string_booleans_and_trailing_prose_are_read():
    it = item("Juno: did you see the game last night", who="Juno")
    reply = ('Sure! {"title": "The game", "summary": "Juno asks about the game.", "junk": "False", '
             '"sensitive": "false", "asks_of_me": ""} Hope that helps.')
    state, result = triaged(it, reply)
    assert state == "ok" and result["junk"] is False and result["sensitive"] is False


def test_an_ungrounded_summary_keeps_the_item_with_a_code_sentence():
    it = item("Subject: Lease question\nFrom Dana Reyes: please call me about the lease", source="mail",
              who="Dana Reyes", title="Lease question")
    reply = json.dumps({"title": "Lease question", "summary": "Dana wants $900 by Monday from Carlos.",
                        "junk": True, "sensitive": False, "asks_of_me": ""})
    state, result = triaged(it, reply)
    assert state == "ok" and result["junk"] is False
    assert result["summary"] == "Dana Reyes emailed: Lease question." and "Carlos" not in json.dumps(result)


def test_a_failed_reading_is_retried_with_backoff_and_stays_visible(store):
    [it] = mail_item(PLEASE_CALL)
    model = Model("garbage")
    run(store, [it], model)
    calls = lambda: sum(1 for m in model.seen if "Lease question" in m and "<<<ITEM" in m)  # noqa: E731
    assert calls() == 1
    run(store, [it], model)                       # the first retry is due at once
    assert calls() == 2
    run(store, [it], model, now=NOW + 600)        # the next waits an hour
    assert calls() == 2
    assert any(t["who"] == "Dana Reyes" for t in snap(store)["threads"])
    entry = store.triage_get(it["id"], cycle._tkey(it))
    assert cycle.retry_due(entry, float(entry["at"]) + 3600)
    assert not cycle.retry_due({**entry, "attempts": len(cycle.RETRY_AFTER_S) + 1}, NOW + 10 ** 7)


def test_real_junk_is_still_dropped(store):
    [it] = mail_item(mail("<j1@x>", "Morgan at Shop", "morgan@shop.example", "Your weekend picks",
                          "Hi Rowan, here are this weekend's picks for you."))
    run(store, [it], Model({"title": "Weekend picks", "summary": "Morgan at Shop shares weekend picks.",
                            "junk": True, "sensitive": False, "asks_of_me": ""}))
    assert not snap(store)["threads"]


# --- fyi: worth knowing, nothing asked ---------------------------------------------------------


def test_an_fyi_verdict_is_a_thread_and_never_a_card(store):
    [it] = text_item("Grandma", "Grandpa's in the hospital, he's stable now")
    run(store, [it], Model({"title": "Grandpa in the hospital", "summary": "Grandma says Grandpa is stable now.",
                            "junk": False, "fyi": True, "sensitive": False, "asks_of_me": ""}))
    view = snap(store)
    [thread] = view["threads"]
    assert thread["who"] == "Grandma" and thread["attention"] == "fyi"
    assert not view["cards"]


def test_a_notice_from_a_person_is_not_junked_by_the_model():
    it = item("Lee: Water shut off tomorrow 9-12 for the repair", who="Lee")
    state, result = triaged(it, json.dumps({"title": "Water shut off", "summary": "Lee says water is off tomorrow.",
                                            "junk": True, "sensitive": False, "asks_of_me": ""}))
    assert state == "ok" and result["junk"] is False and result["fyi"] is True


def test_a_recalled_notice_is_never_junked_by_the_code_rule():
    it = item("Subject: Appointment rescheduled\nYour appointment was rescheduled to Thu.", source="mail",
              who="Clinic", title="Appointment rescheduled", person=False, recall="notice")
    _, result = triaged(it, json.dumps({"title": "Appointment rescheduled",
                                        "summary": "Your appointment was rescheduled to Thu.",
                                        "junk": False, "sensitive": False, "asks_of_me": ""}))
    assert result["junk"] is False
    # Junked by the model: the code's sentence stands in, and it stays.
    _, junked = triaged(it, json.dumps({"title": "Appointment rescheduled", "summary": "A notice.",
                                        "junk": True, "sensitive": False, "asks_of_me": ""}))
    assert junked["junk"] is False and junked["summary"] == "Clinic emailed: Appointment rescheduled."


def test_organization_mail_with_nothing_to_know_is_still_junk():
    it = item("Subject: Big sale\nEverything is half price this weekend.", source="mail",
              who="Shop", title="Big sale", person=False)
    _, result = triaged(it, json.dumps({"title": "Big sale", "summary": "Everything is half price this weekend.",
                                        "junk": False, "sensitive": False, "asks_of_me": ""}))
    assert result["junk"] is True


# --- codes -----------------------------------------------------------------------------------------


@pytest.mark.parametrize("text", [
    "Party at 1420 Elm St, dress code casual",
    "Ship it to postal code 94107 please",
    "The new zip code 10027 starts Monday",
])
def test_benign_code_wording_is_not_a_secret(text):
    assert triage.raw_secret(text) is False


@pytest.mark.parametrize("text", [
    "Your verification code is 482913",
    "482913 is your login code",
    "OTP 4829 for your bank",
    "sign-in code: 739104",
])
def test_a_real_one_time_code_is_a_secret(text):
    assert triage.raw_secret(text) is True


def test_a_benign_code_text_reaches_triage(store):
    [it] = text_item("Juno", "Party at 1420 Elm St, dress code casual. Coming?")
    assert it["secret"] is False and not triage.withheld(it)
    model = Model({"title": "Party", "summary": "Juno invites you to a party.", "junk": False,
                   "sensitive": False, "asks_of_me": "Go to the party"})
    run(store, [it], model)
    assert any("dress code casual" in m for m in model.seen)
    assert any(t["who"] == "Juno" for t in snap(store)["threads"])


def test_a_real_one_time_code_is_withheld_but_still_shown(store):
    [it] = text_item("Juno", "my login code is 739104, can you read it back to me?")
    assert triage.withheld(it)
    model = Model({"title": "x", "summary": "x", "junk": False, "sensitive": False, "asks_of_me": ""})
    run(store, [it], model)
    assert not any("739104" in m for m in model.seen)
    view = snap(store)
    [thread] = view["threads"]
    assert thread["who"] == "Juno" and thread["summary"] == "Juno texted you — details withheld."
    assert "739104" not in json.dumps(view) and not view["cards"]


# --- light cycles ----------------------------------------------------------------------------------


def test_a_light_cycle_shows_a_persons_text_by_rule(store):
    [it] = text_item("Sky", "Did you land? Is everything ok")

    async def no_call(*a):
        raise AssertionError("a light cycle makes no model call")
    run(store, [it], no_call, light=True)
    [thread] = snap(store)["threads"]
    assert thread["who"] == "Sky" and thread["summary"] == "Texts with Sky."


# --- already planned -------------------------------------------------------------------------------


def _event(title, when):
    return {"id": "c1", "title": title, "when_ts": when, "all_day": False, "account": ME}


def test_a_reschedule_ask_is_not_already_planned():
    sched = {"calendar": [_event("Dentist appointment", NOW + 86400)], "reminders": []}
    assert judge._schedule_duplicate("Reschedule your dentist appointment", sched) is False
    assert judge._schedule_duplicate("Dentist appointment", sched) is True


def test_a_planned_entry_on_another_day_is_not_a_duplicate():
    sched = {"calendar": [_event("Dentist appointment", NOW + 86400)], "reminders": []}
    assert judge._schedule_duplicate("Dentist appointment", sched, NOW + 5 * 86400, TZ) is False
    assert judge._schedule_duplicate("Dentist appointment", sched, NOW + 86400 + 600, TZ) is True


# --- caps leave a trace --------------------------------------------------------------------------


def test_threads_cut_by_the_cap_are_counted(store):
    items = [text_item(f"Friend{n}", "see you", ago_s=600 + n)[0] for n in range(cycle.MAX_THREADS + 3)]
    for n, it in enumerate(items):
        it["id"] = f"messages:f{n}"
    run(store, items, Model({"title": "Hello", "summary": "A friend says hi.", "junk": False,
                             "sensitive": False, "asks_of_me": "", "fyi": True}))
    stats = snap(store)["stats"]
    assert stats["cut"]["threads"] == 3 and isinstance(stats["filtered"], int)


def test_extra_sources_stats_pass_through():
    row = {"mail": 2, "texts": 1, "notes": 0, "filtered": 4, "cut": {"mail": 5},
           "filtered_rows": [{"id": "a", "source": "mail", "sender": "Shop", "title": "Sale", "ts": 1.0}]}
    out = cycle._looked_stats(row)
    assert out["filtered"] == 4 and out["cut"] == {"mail": 5} and out["filtered_rows"][0]["id"] == "a"
    listed = cycle._looked_stats({"mail": 1, "filtered": [{"id": "b", "ts": 2.0}]})
    assert listed["filtered"] == 1 and listed["filtered_rows"] == [{"id": "b", "ts": 2.0}]


def test_a_withheld_email_shows_its_sender_and_no_content(store):
    [it] = mail_item(mail("<w1@x>", "Dana Reyes", "dana@example.org", "Your benefits form",
                          "Please confirm your SSN 123-45-6789 on the benefits form today."))
    assert triage.withheld(it)
    model = Model({"title": "x", "summary": "x", "junk": False, "sensitive": False, "asks_of_me": ""})
    run(store, [it], model)
    assert not any("123-45-6789" in m for m in model.seen)
    view = snap(store)
    [thread] = view["threads"]
    assert thread["who"] == "Dana Reyes" and thread["summary"] == "Dana Reyes emailed you — details withheld."
    assert "benefits" not in json.dumps(view).casefold() and not view["cards"]


# --- rescued automated items, the reminders cap, direct asks in a group ---------------------------


def _bank(**extra):
    return item("Bank: Did you make a $482 charge at Acme? Reply YES or NO", who="Bank", title="Bank",
                person=False, important="fraud_or_charge", **extra)


def test_an_important_automated_text_is_never_junked_and_its_ask_stands():
    _, asked = triaged(_bank(), json.dumps({"title": "Charge check", "summary": "Bank asks about a $482 charge.",
                                            "junk": False, "sensitive": False,
                                            "asks_of_me": "Reply YES or NO about the $482 charge"}))
    assert asked["junk"] is False and asked["asks_of_me"] and not asked.get("fyi")
    _, junked = triaged(_bank(), json.dumps({"title": "Charge check", "summary": "Bank asks about a charge.",
                                             "junk": True, "sensitive": False, "asks_of_me": ""}))
    assert junked["junk"] is False and junked["summary"] == "Bank texted about charge check."
    assert "Reply YES or NO" in junked["asks_of_me"]          # the rule keeps its reply line as the ask
    # A failed reading keeps its reply line as the ask.
    state, failed = triaged(_bank(), "not json")
    assert state == "failed" and failed["junk"] is False and "Reply YES or NO" in failed["asks_of_me"]


def test_the_reminders_cap_is_recorded_under_cut(store, monkeypatch):
    def fake_schedule(now, tz, *, own, linked, counts=None):
        sources.note_cut(counts, own, "reminders", 4)
        return {"calendar": [], "reminders": []}
    monkeypatch.setattr(cycle, "_default_schedule", fake_schedule)

    async def no_autoadd(*a, **k):
        return {}
    [it] = text_item("Juno", "see you")
    asyncio.run(cycle.run_cycle(
        now=NOW, tz=TZ, force=True, reply_fn=Model({"title": "Hi", "summary": "Juno says see you.", "junk": False,
                                                    "sensitive": False, "asks_of_me": ""}),
        abort=lambda: False, collect=lambda n, z: [it], store=store, resolve=lambda i: None, linked=set(), own=ME,
        allowed=set(), freeze=lambda ref: None, deadline_fn=lambda *a: [], autoadd_fn=no_autoadd))
    stats = snap(store)["stats"]
    assert stats["cut"]["reminders"] == 4 and stats["read_breakdown"]["texts"] == 1


def _group(line, **extra):
    return {"id": "messages:g", "source": "messages", "group": True, "person": True, "replied": False,
            "who": "Kit in Climbing", "lines": [line], "pending": [], "received_ts": NOW - 600,
            "unread": True, "text": line} | extra


def test_a_direct_ask_in_a_group_needs_a_reply_but_chatter_does_not():
    assert cycle.needs_reply(_group("Rowan can you bring the rope Saturday?"), {}, NOW) is True
    assert cycle.needs_reply(_group("could you grab ice on the way?"), {}, NOW) is True
    assert cycle.needs_reply(_group("anyone up for pizza?"), {}, NOW) is False
    assert cycle.needs_reply(_group("lol that was great"), {}, NOW) is False


def test_a_group_ask_ranks_below_one_to_one_conversations():
    threads = [{"id": "g", "attention": "reply", "group": True, "received_ts": NOW},
               {"id": "p", "attention": "reply", "group": False, "received_ts": NOW - 5000},
               {"id": "f", "attention": "fyi", "received_ts": NOW}]
    assert [t["id"] for t in cycle.order_threads(threads)] == ["p", "g", "f"]
