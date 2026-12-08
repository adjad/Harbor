"""The Emails tab's one-line gist per email (service/proactive/gist.py, cycle._threads).

Invented mail only, a fake model, a scratch proactive store: no Mail, no model, nothing sent.
"""
import asyncio
import json
import os
import re
import tempfile
from datetime import datetime
from zoneinfo import ZoneInfo

_scratch = tempfile.TemporaryDirectory(prefix="harbor-email-gist-")
os.environ.setdefault("HARBOR_HOME", _scratch.name)
os.environ.setdefault("MOE_DIR", _scratch.name)

import pytest

from service.proactive import cycle, gist, sources, triage
from service.proactive.store import ProactiveStore

TZ = "America/Los_Angeles"
NOW = datetime(2026, 10, 23, 10, 0, tzinfo=ZoneInfo(TZ)).timestamp()
ME = "me@example.com"
CAP = gist.HARD_CAP


def mail(mid, sender, address, subject, body, ago_h, **extra):
    return dict(ts=NOW - ago_h * 3600, account="iCloud", account_id="acct-1", sender=sender,
                sender_address=address, to=ME, subject=subject, message_id=mid, body=body, unread=True) | extra


def _item(**extra):
    base = {"id": "mail:x", "source": "mail", "account": ME, "who": "Quill Harbor Books",
            "title": "Your order of Low Tide Letters", "text": "Subject: Your order of Low Tide Letters",
            "lines": ["Your order of Low Tide Letters"], "received_ts": NOW - 3600, "replied": False,
            "person": True, "secret": False}
    return base | extra


def _shape_ok(text):
    """One line, within the cap, no quotes, no markdown, an ellipsis only at the end."""
    assert len(text) <= CAP
    assert "\n" not in text and "  " not in text
    assert not re.search(r"[\"“”`*_#]|\[[^\]]*\]\(", text)
    body = text[:-1] if text.endswith("…") else text
    assert "…" not in body and "..." not in body


# --- the shape -----------------------------------------------------------------


def test_long_input_is_held_to_the_hard_cap():
    long = ("The spring field trip to the Marrow Point tide pools needs every permission form signed and "
            "returned with the gear list and the lunch order and the bus waiver before the week is out")
    out = gist.fit(long)
    _shape_ok(out)
    assert out.endswith("…") and len(out) <= CAP
    # A sentence end inside the cap is preferred to a word cut.
    two = ("Lab 4 moved to Thursday at the north cove. Bring boots, the tide chart, a clipboard and a spare "
           "pencil, and plan to stay until the light goes.")
    assert gist.fit(two) == "Lab 4 moved to Thursday at the north cove."
    # Then a clause boundary, with no ellipsis.
    clause = ("Bring boots and the tide chart and a clipboard to the north cove on Thursday morning, "
              "and plan to stay until the light goes")
    cut = gist.fit(clause)
    assert cut == "Bring boots and the tide chart and a clipboard to the north cove on Thursday morning"
    _shape_ok(cut)


def test_no_quotes_markdown_or_mid_ellipsis():
    out = gist.fit('Marisol said "bring the **kelp** samples… and `#lab` [notes](http://x.example)" today')
    _shape_ok(out)
    assert out == "Marisol said bring the kelp samples"
    assert gist.sanitize("It’s the students’ turn") == "It’s the students turn"


def test_no_sender_prefix_from_a_model_summary():
    who = "Quill Harbor Books"
    assert gist.from_summary("Quill Harbor Books emailed you about the signed copy of Low Tide Letters you "
                             "ordered. It ships Monday.", who) == "The signed copy of Low Tide Letters you ordered."
    assert gist.from_summary("From Quill Harbor Books: your order ships Monday.", who) == "Your order ships Monday."
    out = gist.from_summary("Marisol wants you to bring the tide charts to Thursday's lab.", "Marisol Vent")
    assert out == "Wants you to bring the tide charts to Thursday's lab."
    for text in (out, gist.from_summary("Quill Harbor Books emailed: Your order shipped.", who)):
        assert not re.match(r"(?i)(quill|marisol|from )", text) and "emailed" not in text


# --- model summary or the deterministic fallback --------------------------------


def test_a_real_model_summary_gives_the_gist():
    item = _item()
    result = {"junk": False, "sensitive": False, "title": "Low Tide Letters order",
              "summary": "Quill Harbor Books says your copy of Low Tide Letters ships Monday and asks you to "
                         "confirm the delivery address. Reply by Friday.", "asks_of_me": "Confirm the address"}
    out = gist.thread_gist(item, result)
    assert out == "Says your copy of Low Tide Letters ships Monday and asks you to confirm the delivery address."
    _shape_ok(out)


def test_a_template_summary_falls_back_to_subject_and_first_meaningful_sentence():
    item = _item(who="Intro to Tidepool Ecology", title="Re: Fwd: [tide-101] Field kit pickup · in Courses",
                 lines=["Re: Fwd: [tide-101] Field kit pickup", "Hi all,",
                        "Note: replies to this email will be posted to the course discussion board.",
                        "View this email in your browser",
                        "Kits are ready at the marine lab front desk from Wednesday.",
                        "Thanks,"])
    for result in (triage.neutral_result(item),
                   {"junk": False, "sensitive": False, "title": "", "summary": "Intro to Tidepool Ecology emailed: "
                    "Field kit pickup.", "asks_of_me": ""}):
        out = gist.thread_gist(item, result)
        assert out == "Field kit pickup: Kits are ready at the marine lab front desk from Wednesday."
        _shape_ok(out)
        assert "emailed" not in out and "Note" not in out and "browser" not in out


def test_only_boilerplate_leaves_the_cleaned_subject():
    item = _item(title="[shore-club] Re: Tide table for November", lines=[
        "[shore-club] Re: Tide table for November", "Hello everyone,", "Unsubscribe from this list",
        "You are receiving this because you joined Shore Club.", "> On Monday someone wrote:",
        "https://tides.example.org/nov"])
    assert gist.thread_gist(item, {"title": "", "summary": "", "fallback": True}) == "Tide table for November"


def test_a_body_sentence_with_a_link_phone_or_code_is_dropped_for_the_subject():
    for line in ("Call the front desk at 415 555 0199 to book your kit.",
                 "The slides are at tidepool-notes.com/week4 for review.",
                 "Your verification code is 482913 for the course page.",
                 "Your card was charged [removed] for the kit fee."):
        item = _item(title="Field kit pickup", lines=["Field kit pickup", line,
                                                     "Kits are ready from Wednesday at the lab."])
        out = gist.thread_gist(item, {"title": "", "summary": "", "neutral": True})
        assert out == "Field kit pickup", line


def test_a_body_the_display_redaction_replaced_is_never_used():
    item = _item(title="Kit fee", lines=["Kit fee", "Please review the original request.", "Private details omitted."])
    assert gist.thread_gist(item, {"title": "", "summary": "", "neutral": True}) == "Kit fee"
    # A withheld subject's stand-in ("Sam: new email") gives way to a sentence.
    item = _item(who="Marisol Vent", title="Marisol Vent: new email",
                 lines=["Marisol Vent: new email", "The kelp survey moved to Saturday morning."])
    assert gist.thread_gist(item, {"title": "", "summary": "", "neutral": True}) == \
        "The kelp survey moved to Saturday morning."


def test_a_withheld_or_sensitive_item_never_shows_its_body():
    body = "Your entry code is 7741 and the kit fee is due Friday at the lab desk."
    item = _item(title="Lab door access", secret=True, lines=["Lab door access", body],
                 text="Subject: Lab door access\nFrom Quill Harbor Books · Mon:\n" + body)
    out = gist.thread_gist(item, triage.withheld_result(item))
    assert out == "Details withheld."
    sensitive = gist.thread_gist(_item(lines=["x", "The kit fee is due Friday at the lab desk."]),
                                 {"junk": False, "sensitive": True, "title": "", "summary": "", "asks_of_me": ""})
    assert "kit fee" not in sensitive and "Friday" not in sensitive


def test_the_newest_message_is_preferred():
    text = ("Subject: Kelp survey\nFrom Marisol Vent · Mon Oct 20 9:00 AM:\nCan you count the north transect?\n"
            "From You (the user) · Mon Oct 20 10:00 AM:\nSure.\n"
            "From Marisol Vent · Tue Oct 21 9:00 AM:\nThe survey moved to Saturday morning at low tide.")
    item = _item(who="Marisol Vent", title="Re: Kelp survey", text=text,
                 lines=["Kelp survey", "Can you count the north transect?",
                        "The survey moved to Saturday morning at low tide."])
    out = gist.thread_gist(item, {"title": "", "summary": "", "neutral": True})
    assert out == "Kelp survey: The survey moved to Saturday morning at low tide."


def test_a_long_subject_and_sentence_pick_one_piece():
    item = _item(title="Updated schedule for the autumn shoreline restoration volunteer weekends", lines=[
        "x", "We have moved the second weekend to the north beach because the south access road is closed "
             "for repairs until the end of the month."])
    out = gist.thread_gist(item, {"title": "", "summary": "", "neutral": True})
    _shape_ok(out)
    assert out == "Updated schedule for the autumn shoreline restoration volunteer weekends"


# --- the cycle and the snapshot -------------------------------------------------


ROWS = [
    mail("m-quill", "Quill Harbor Books", "orders@quillharbor.example", "Your order of Low Tide Letters",
         "Hi Sam,\n\nYour signed copy of Low Tide Letters ships Monday. Can you let us know if Tuesday works for "
         "pickup?\n\n"
         "Thanks,\nQuill", 3),
    mail("m-marisol", "Marisol Vent", "marisol@tidepool.example", "Re: Fwd: Lab 4 field notes",
         "Hello,\nNote: replies to this email will be posted to the course forum.\n"
         "Please send your Lab 4 field notes before Thursday's session.", 5),
]


class FakeModel:
    async def __call__(self, system, material, abort, tokens):
        if "ONE email thread or text conversation" in system:
            if "Low Tide Letters" in material:
                return json.dumps({"title": "Low Tide Letters order", "junk": False, "fyi": False,
                                   "sensitive": False, "asks_of_me": "Say if Tuesday works for pickup",
                                   "summary": "Quill Harbor Books says your signed copy of Low Tide Letters "
                                              "ships Monday and asks if Tuesday works for pickup."})
            return json.dumps({"title": "Lab 4 field notes", "junk": False, "fyi": False, "sensitive": False,
                               "asks_of_me": "Send your Lab 4 field notes before Thursday",
                               "summary": "Marisol Vent asks you to send your Lab 4 field notes before Thursday."})
        if "You pick what the user should act on next" in system:
            return json.dumps({"summary": "", "items": []})
        return "Thanks!"


@pytest.fixture
def store(tmp_path):
    cycle._status.update(state="idle", progress={"done": 0, "total": 0}, error="")
    return ProactiveStore(tmp_path / "proactive")


def run(store, model, **kw):
    items = sources.mail_items(ROWS, mine={ME}, now=NOW, tz=TZ, linked=set(), own=ME)
    return asyncio.run(cycle.run_cycle(
        now=NOW, tz=TZ, force=True, reply_fn=model, abort=lambda: False, collect=lambda n, z: list(items),
        schedule_fn=lambda n, z: {"calendar": [], "reminders": []}, store=store, resolve=lambda item: None,
        linked=set(), own=ME, allowed=set(), freeze=lambda ref: {"ok": False}, **kw))


def snap(store):
    return cycle.snapshot(now=NOW, tz=TZ, store=store, schedule_fn=lambda n, z: {"calendar": [], "reminders": []},
                          own=ME, linked=set())


def test_the_snapshot_threads_carry_a_gist_and_the_summary_is_unchanged(store):
    run(store, FakeModel())
    stored = {t["who"]: t for t in store.state()["threads"]}
    view = {t["who"]: t for t in snap(store)["threads"]}
    assert set(view) == {"Quill Harbor Books", "Marisol Vent"}
    for who, thread in view.items():
        _shape_ok(thread["gist"])
        assert thread["gist"] == stored[who]["gist"]
        assert not thread["gist"].casefold().startswith(who.split()[0].casefold())
    assert view["Quill Harbor Books"]["gist"] == ("Says your signed copy of Low Tide Letters ships Monday and asks "
                                                  "if Tuesday works for pickup.")
    assert view["Marisol Vent"]["gist"] == "Asks you to send your Lab 4 field notes before Thursday."
    # The summary is the one triage wrote, byte for byte.
    assert stored["Marisol Vent"]["summary"] == "Marisol Vent asks you to send your Lab 4 field notes before Thursday."


def test_without_a_model_the_gist_is_subject_and_first_sentence(store):
    async def no_model(system, material, abort, tokens):
        return None
    run(store, no_model)
    view = {t["who"]: t for t in snap(store)["threads"]}
    # The summary is still the rule's verbatim ask line; the gist says what the email is about.
    assert view["Quill Harbor Books"]["summary"] == "Can you let us know if Tuesday works for pickup?"
    assert view["Quill Harbor Books"]["gist"] == ("Your order of Low Tide Letters: "
                                                  "Your signed copy of Low Tide Letters ships Monday.")
    # The subject is inside the sentence: the sentence alone.
    assert view["Marisol Vent"]["gist"] == "Please send your Lab 4 field notes before Thursday's session."
    for thread in view.values():
        _shape_ok(thread["gist"])
        assert "Note" not in thread["gist"] and "emailed" not in thread["gist"]


def test_a_light_cycle_keeps_the_model_gist(store):
    run(store, FakeModel())
    before = {t["id"]: t["gist"] for t in store.state()["threads"]}

    async def never(system, material, abort, tokens):
        raise AssertionError("a light cycle makes no model call")
    run(store, never, light=True)
    after = {t["id"]: t.get("gist") for t in store.state()["threads"]}
    assert after == before and all(after.values())


def test_a_stored_thread_without_a_gist_gets_one_at_serve_time(store):
    old = {"id": "thread:mail:old", "source": "mail", "account": ME, "who": "Quill Harbor Books",
           "title": "Re: Your order of Low Tide Letters · in Orders",
           "summary": "Quill Harbor Books emailed you about the signed copy of Low Tide Letters you ordered.",
           "needs_reply": False, "received_ts": NOW - 3600}
    served = cycle._served_thread(old, [])
    assert served["summary"] == old["summary"]
    assert served["gist"] == "The signed copy of Low Tide Letters you ordered."
    template = {**old, "summary": "Quill Harbor Books emailed: Your order of Low Tide Letters."}
    assert cycle._served_thread(template, [])["gist"] == "Your order of Low Tide Letters"
    withheld = {**old, "title": "Details withheld", "summary": "Quill Harbor Books emailed you — details withheld."}
    assert cycle._served_thread(withheld, [])["gist"] == "Details withheld."
    # A thread that has one keeps it; a text gets none.
    assert cycle._served_thread({**old, "gist": "Kept."}, [])["gist"] == "Kept."
    assert "gist" not in cycle._served_thread({**old, "source": "messages"}, [])
    # And through the snapshot.
    store.save_state(as_of=NOW, timezone=TZ, accounts=[ME], cards=[], todos=[], notes=[], threads=[old],
                     summaries={}, judged={}, model=True)
    view = snap(store)
    assert [t["gist"] for t in view["threads"]] == ["The signed copy of Low Tide Letters you ordered."]


def test_answered_marks_keep_the_gist():
    thread = {"id": "thread:mail:a", "received_ts": 10, "replied": False, "gist": "Lab 4 moved to Thursday."}
    kept = cycle._keep_answered([thread], [{"id": "thread:mail:a", "handled": True, "received_ts": 10}])
    assert kept[0]["handled"] and kept[0]["gist"] == "Lab 4 moved to Thursday."
