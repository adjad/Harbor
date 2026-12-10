"""Brief cards stay put, and a dismissed one stays gone.

Reported on rc2: "one moment I see three cards, the next 2, another moment 4",
and a dismissed card or a cleared Needs you row coming back. The causes:

- every cycle re-ranked from scratch and a small model does not rank the same
  way twice, so the shown set flipped between runs;
- a dismissal was keyed by the item's content hash, which moves without any
  new message (a text conversation's window slides, a mail body arrives after
  its subject, the sent-mail list arrives late);
- a cycle writes back the cards it read when it started, so a card dismissed
  while it ran was written back;
- clearing a to-do or a thread did not touch the card for the same ask;
- a Needs you text row was named by the first text listed, which changes when
  an older one ages out.

Fake model, fixture sources, scratch store; no live service, no network.
"""
import asyncio
import os
import re
import tempfile

_scratch = tempfile.TemporaryDirectory(prefix="harbor-card-stability-")
os.environ.setdefault("HARBOR_HOME", _scratch.name)
os.environ.setdefault("MOE_DIR", _scratch.name)

import pytest  # noqa: E402

from service.assistant.daily_workspace import needs_you  # noqa: E402
from service.proactive import cycle, sources, stable  # noqa: E402
from service.proactive.store import ProactiveStore  # noqa: E402
from tests.test_proactive_engine import (ADDRESSES, ME, JUDGE, NOW, SCHEDULE, TZ,  # noqa: E402
                                         FakeModel, fake_freeze, mail)

ADDRESSES["m-sam2"] = "sam@example.com"      # fake_freeze looks a message id up here
SAM_BODY = "Hey! Let's go to a coffee chat this week, I'd love to hear about your project."


def sam_rows(body=SAM_BODY, ago_h=20):
    return [mail("m-sam", "Sam Lee", "sam@example.com", "Coffee chat?", body, ago_h)]


def mom_texts(extra_before=(), newest=NOW - 7200):
    return [*extra_before, (newest, "Mom", "Mom: let's talk tmrw")]


def items_for(rows=None, texts=None):
    return (sources.mail_items(rows if rows is not None else sam_rows(), mine={ME}, now=NOW, tz=TZ,
                               linked={JUDGE}, own=ME)
            + sources.text_items(texts if texts is not None else mom_texts(), now=NOW, own=ME))


class Counting(FakeModel):
    """FakeModel that counts each stage and can leave Sam out of the judge's answer."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.calls = {"triage": 0, "judge": 0, "draft": 0}
        self.skip_sam_after = None            # judge call number after which Sam is dropped
        self.during_judge = None              # a callback run while the judge "thinks"

    async def __call__(self, system, material, abort, tokens):
        if "ONE email thread or text conversation" in system:
            self.calls["triage"] += 1
        elif "You pick what the user should act on next" in system:
            self.calls["judge"] += 1
            if self.during_judge is not None:
                self.during_judge()
        elif "You write a short reply" in system:
            self.calls["draft"] += 1
        return await super().__call__(system, material, abort, tokens)

    def _judge(self, material):
        out = super()._judge(material)
        if self.skip_sam_after is not None and self.calls["judge"] > self.skip_sam_after:
            out["items"] = [i for i in out["items"] if "coffee" not in i["title"].casefold()]
        return out


@pytest.fixture
def store(tmp_path):
    cycle._status.update(state="idle", progress={"done": 0, "total": 0}, error="")
    return ProactiveStore(tmp_path / "proactive")


def run(store, model, items, *, now=NOW, force=False, resolve=None, **kw):
    return asyncio.run(cycle.run_cycle(
        now=now, tz=TZ, force=force, reply_fn=model, abort=lambda: False,
        collect=lambda n, z: list(items), schedule_fn=lambda n, z: SCHEDULE, store=store,
        resolve=resolve or (lambda item: "+15551234567" if item.get("title") == "Mom" else None),
        linked={JUDGE}, own=ME, allowed=set(), freeze=fake_freeze, **kw))


def cards(store):
    return store.state().get("cards") or []


def who(store):
    return sorted(c["sources"][0]["who"] for c in cards(store))


def reopen(store):
    """A backend restart: the same files, a fresh process."""
    return ProactiveStore(store.base)


# --- churn ------------------------------------------------------------------------------------


def test_same_inputs_two_cycles_same_cards(store):
    model = Counting()
    run(store, model, items_for(), force=True)
    first = [(c["id"], c["title"], c["action"]["draft"]) for c in cards(store)]
    assert len(first) == 2
    run(store, model, items_for(), force=True)
    assert [(c["id"], c["title"], c["action"]["draft"]) for c in cards(store)] == first


PEOPLE = ["Ann", "Ben", "Cam", "Dee", "Eli", "Fay"]


class Reshuffling(Counting):
    """Answers every cycle with a different idea of who is most urgent."""

    def _judge(self, material):
        lines = re.findall(r"- \[(S\d+)\] (.+)", material)
        ordered = lines if self.calls["judge"] % 2 else list(reversed(lines))
        items = [{"title": "Reply", "action": "reply", "why": "", "due": "", "sources": [sid],
                  "urgency": "high" if n == 0 else "medium"} for n, (sid, _line) in enumerate(ordered)]
        return {"summary": "", "items": items}


def six_people(order=PEOPLE):
    return [(NOW - 600 * (n + 1), name, f"{name}: can you call me tonight?") for n, name in enumerate(order)]


def anyone(item):
    return "+1555000" + str(sum(map(ord, item.get("title") or "")) % 10000).zfill(4)


def test_the_shown_set_does_not_reshuffle_when_the_model_ranks_differently(store):
    """Six people wait, five cards fit; the model changes its mind each cycle."""
    model = Reshuffling()
    items = items_for(rows=[], texts=six_people())
    run(store, model, items, force=True, resolve=anyone)
    first = [c["id"] for c in cards(store)]
    assert len(first) == 5
    for later in range(3):
        run(store, model, items, force=True, resolve=anyone, now=NOW + 60 * (later + 1))
        assert [c["id"] for c in cards(store)] == first, "the cards were reshuffled by a new ranking"


def test_new_cards_are_added_after_the_ones_already_shown(store):
    model = Counting()
    run(store, model, items_for(texts=[]), force=True)
    before = [c["id"] for c in cards(store)]
    assert len(before) == 1
    run(store, model, items_for(), force=True)
    after = [c["id"] for c in cards(store)]
    assert after[0] == before[0] and len(after) == 2


def test_card_id_does_not_move_when_only_the_content_hash_does(store):
    model = Counting()
    run(store, model, items_for(), force=True)
    sam = next(c for c in cards(store) if c["sources"][0]["who"] == "Sam Lee")
    # The mail body arrives after the subject: a different hash, the same ask.
    changed = items_for(rows=sam_rows(SAM_BODY + " Also bring the poster."))
    assert changed[0]["hash"] != next(i for i in items_for() if i["id"] == changed[0]["id"])["hash"]
    run(store, model, changed, force=True)
    again = next(c for c in cards(store) if c["sources"][0]["who"] == "Sam Lee")
    assert again["id"] == sam["id"]
    assert len(cards(store)) == 2


def test_an_unchanged_brief_is_not_judged_or_drafted_again(store):
    model = Counting()
    run(store, model, items_for())
    assert model.calls["judge"] == 1 and model.calls["draft"] == 2
    shown = [(c["id"], c["action"]["draft"]) for c in cards(store)]
    # Half an hour on, nothing new: the judge's reply is checked against now, not asked again.
    run(store, model, items_for(), now=NOW + 31 * 60)
    assert model.calls["judge"] == 1, "the model was asked to rank an unchanged Brief"
    assert model.calls["draft"] == 2, "a reply that was already written was written again"
    assert [(c["id"], c["action"]["draft"]) for c in cards(store)] == shown


class LeavesBeforeADraft(Counting):
    """Answers until `gone`; then a reply's words come back as None, as when the model is
    unloaded after the judge answered and before a card's reply is drafted."""
    gone = False

    async def __call__(self, system, material, abort, tokens):
        if self.gone and "You write a short reply" in system:
            self.calls["draft"] += 1
            return None
        return await super().__call__(system, material, abort, tokens)


def test_the_model_leaving_before_a_draft_keeps_the_drafts_already_shown(store, monkeypatch):
    from service import mail_mark
    monkeypatch.setattr(mail_mark, "enabled", lambda: True)  # the drafted-by-Harbor line, turned on
    model = LeavesBeforeADraft()
    texts_to = lambda item: "+15551234567"  # noqa: E731
    run(store, model, items_for(), resolve=texts_to)
    first = store.state()
    # Sam's is mail the model wrote, so it carries the drafted-by-Harbor line (service/mail_mark.py);
    # Mom's is a text and never does.
    from service.mail_mark import mark_drafted_body
    mail = mark_drafted_body(model.draft)
    assert mail.endswith("\n\nDrafted with Harbor, an AI assistant.")

    def drafts():
        return {c["sources"][0]["who"]: (c["action"].get("draft_source"), c["action"]["draft"])
                for c in cards(store)}
    assert drafts() == {"Mom": ("model", model.draft), "Sam Lee": ("model", mail)}
    # Ann writes; the judge answers, then the model is gone before her reply is drafted.
    model.gone = True
    with_ann = items_for(texts=mom_texts(extra_before=[(NOW - 900, "Ann", "Ann: can you call me tonight?")]))
    result = run(store, model, with_ann, now=NOW + 60, resolve=texts_to)
    shown = drafts()
    assert shown["Mom"] == ("model", model.draft) and shown["Sam Lee"] == ("model", mail), \
        "the model's drafts already shown were replaced by templates"
    assert shown["Ann"][0] == "template"
    # Not a Brief the model wrote: the build stays due.
    state = store.state()
    assert result["model"] is False and state["model"] is False
    assert state["model_as_of"] == first["model_as_of"] and state["build_at"] == first["build_at"]
    # The model is back two minutes on: Ann's reply is drafted, and only hers.
    model.gone = False
    written = model.calls["draft"]
    result = run(store, model, with_ann, now=NOW + 180, resolve=texts_to)
    assert result["model"] is True and model.calls["draft"] == written + 1
    assert drafts() == {"Mom": ("model", model.draft), "Sam Lee": ("model", mail),
                        "Ann": ("model", model.draft)}


def test_new_mail_still_reaches_the_model(store):
    model = Counting()
    run(store, model, items_for(texts=[]))
    assert model.calls["judge"] == 1
    run(store, model, items_for(), now=NOW + 31 * 60)
    assert model.calls["judge"] == 2
    assert who(store) == ["Mom", "Sam Lee"]


def test_a_source_that_drops_out_of_one_read_keeps_its_card_for_a_while(store):
    model = Counting()
    run(store, model, items_for(), force=True)
    assert len(cards(store)) == 2
    run(store, model, [], force=True, now=NOW + 3600)                 # the read came back empty
    assert len(cards(store)) == 2
    run(store, model, items_for(), force=True, now=NOW + 7200)        # and it is back
    assert len(cards(store)) == 2
    run(store, model, [], force=True, now=NOW + 7200 + 3 * 3600)      # gone for good
    run(store, model, [], force=True, now=NOW + 7200 + 3 * 3600 + 60)
    assert cards(store) == []


def test_a_card_is_dropped_once_its_source_reads_as_withheld(store):
    model = Counting()
    run(store, model, items_for(), force=True)
    run(store, model, items_for(rows=sam_rows("Please confirm your SSN 123-45-6789 today.")), force=True)
    assert "Sam Lee" not in who(store)


# --- dismissal --------------------------------------------------------------------------------


def dismiss(store, name):
    card = next(c for c in cards(store) if c["sources"][0]["who"] == name)
    store.dismiss_card(card)
    return card


def test_a_dismissed_card_stays_gone_across_cycles_a_reload_and_a_moved_hash(store):
    model = Counting()
    run(store, model, items_for(), force=True)
    dismissed = dismiss(store, "Sam Lee")
    assert who(store) == ["Mom"]
    run(store, model, items_for(), force=True)
    assert who(store) == ["Mom"]
    store = reopen(store)                                          # a backend restart
    run(store, model, items_for(), force=True)
    assert who(store) == ["Mom"]
    # The hash moves with no new message; the dismissal does not.
    moved = items_for(rows=sam_rows(SAM_BODY + " Also bring the poster."))
    run(store, model, moved, force=True)
    assert who(store) == ["Mom"]
    assert dismissed["asks"] and dismissed["asks"][0] in store.suppressed_fingerprints()
    view = cycle.snapshot(now=NOW, tz=TZ, store=store, schedule_fn=lambda n, z: SCHEDULE, own=ME, linked={JUDGE})
    assert [c["sources"][0]["who"] for c in view["cards"]] == ["Mom"]
    assert all("Sam" not in t["title"] for t in view["todos"])


def test_a_new_message_in_a_dismissed_thread_is_a_new_card(store):
    model = Counting()
    run(store, model, items_for(), force=True)
    dismiss(store, "Sam Lee")
    store = reopen(store)
    newer = [*sam_rows(), mail("m-sam2", "Sam Lee", "sam@example.com", "Re: Coffee chat?",
                               "Actually, could we do a coffee chat on Thursday instead?", 1)]
    run(store, model, items_for(rows=newer), force=True)
    assert "Sam Lee" in who(store)


def test_a_dismissed_text_card_survives_the_window_sliding(store):
    """A text conversation's hash covers its last lines in a 4 day window: it
    moves when an old line ages out, with no new text."""
    older = (NOW - 3 * 86400, "Mom", "Me: ok mom")
    before = items_for(texts=mom_texts(extra_before=[older]))
    after = items_for(texts=mom_texts())
    mom_before = next(i for i in before if i["source"] == "messages")
    mom_after = next(i for i in after if i["source"] == "messages")
    assert mom_before["hash"] != mom_after["hash"] and mom_before["id"] == mom_after["id"]
    model = Counting()
    run(store, model, before, force=True)
    dismiss(store, "Mom")
    store = reopen(store)
    run(store, model, after, force=True)
    assert "Mom" not in who(store)
    run(store, model, items_for(texts=mom_texts(newest=NOW - 600)), force=True)   # she writes again
    assert "Mom" in who(store)


def test_a_card_dismissed_while_a_cycle_runs_is_not_written_back(store):
    model = Counting()
    run(store, model, items_for(), force=True)
    sam = next(c for c in cards(store) if c["sources"][0]["who"] == "Sam Lee")

    async def tap_lands_late(*_args, **_kw):
        store.dismiss_card(sam)              # after the cycle chose its cards, before it saves them
        return {"tap": [], "items": set()}

    run(store, model, items_for(), force=True, autoadd_fn=tap_lands_late)
    assert "Sam Lee" not in who(store)


def test_clearing_a_todo_or_thread_takes_the_card_for_that_ask_with_it(store):
    model = Counting()
    run(store, model, items_for(), force=True)
    state = store.state()
    sam_todo = next(t for t in state["todos"] if t["who"] == "Sam Lee")
    sam_thread = next(t for t in state["threads"] if t["who"] == "Sam Lee")
    mom_thread = next(t for t in state["threads"] if t["who"] == "Mom")
    assert sam_todo["asks"] and sam_thread["asks"] == sam_todo["asks"]
    # Sam is cleared from the to-do list, Mom from Needs attention.
    store.clear_item(sam_todo["id"], "fp-sam", ask=sam_todo["asks"][0])
    store.clear_item(mom_thread["id"], "fp-mom", ask=mom_thread["asks"][0])
    store = reopen(store)

    def view():
        return cycle.snapshot(now=NOW, tz=TZ, store=store, schedule_fn=lambda n, z: SCHEDULE, own=ME, linked={JUDGE})

    seen = view()
    assert seen["cards"] == [], "a cleared ask came back as a card"
    for name in ("Sam Lee", "Mom"):
        assert not [t for t in seen["todos"] if t["who"] == name]
        assert not [t for t in seen["threads"] if t["who"] == name]
    # And through the next cycle, which words its to-dos its own way.
    run(store, model, items_for(), force=True)
    assert who(store) == []
    assert view()["cards"] == [] and not [t for t in view()["todos"] if t["who"] in ("Sam Lee", "Mom")]
    # A new message from Sam is a new ask.
    newer = [*sam_rows(), mail("m-sam2", "Sam Lee", "sam@example.com", "Re: Coffee chat?",
                               "Actually, could we do a coffee chat on Thursday instead?", 1)]
    run(store, model, items_for(rows=newer), force=True)
    assert who(store) == ["Sam Lee"]


def test_the_public_view_does_not_carry_internal_keys(store):
    run(store, Counting(), items_for(), force=True)
    view = cycle.snapshot(now=NOW, tz=TZ, store=store, schedule_fn=lambda n, z: SCHEDULE, own=ME, linked={JUDGE})
    for row in view["cards"] + view["todos"] + view["threads"]:
        assert not {"asks", "seen_at", "fingerprints"} & set(row)


# --- Needs you (the daily workspace) ----------------------------------------------------------


def text_row(ts, ident, sender="Mom"):
    return dict(id=ident, source="messages", title=f"{sender}: hi", due_ts=None, sender=sender, person=True,
                received_ts=ts, reason="Important conversation context")


def pick(items, dismissed=None):
    return needs_you(items, now=NOW, day_end=NOW + 86400, dismissed=dismissed)


def test_a_cleared_text_row_stays_cleared_when_an_older_text_ages_out():
    both = [text_row(NOW - 3600, "messages:aaaa"), text_row(NOW - 600, "messages:zzzz")]
    row = pick(both)["items"][0]
    assert row["text"] == "2 texts from Mom" and row["id"] == "messages:zzzz"
    cleared = {row["id"]: row["fingerprint"]}
    assert pick(both, cleared)["items"] == []
    # The older text leaves the window: one text now, no news.
    assert pick([text_row(NOW - 600, "messages:zzzz")], cleared)["items"] == []
    # The other order, too: the first one listed is not the row's name.
    assert pick(list(reversed(both)), cleared)["items"] == []


def test_a_new_text_brings_a_cleared_row_back():
    row = pick([text_row(NOW - 3600, "messages:aaaa")])["items"][0]
    cleared = {row["id"]: row["fingerprint"]}
    again = pick([text_row(NOW - 3600, "messages:aaaa"), text_row(NOW - 300, "messages:bbbb")], cleared)
    assert again["items"] and again["items"][0]["text"] == "2 texts from Mom"


def test_ask_key_names_the_conversation_and_its_latest_incoming_message():
    item = dict(id="messages:abc", received_ts=1000.9, hash="h1")
    assert stable.ask_key(item) == "ask:messages:abc@1000"
    assert stable.ask_key({**item, "hash": "h2"}) == stable.ask_key(item)
    assert stable.ask_key({**item, "received_ts": 2000}) != stable.ask_key(item)
    assert stable.ask_key({"id": "x"}) is None and stable.ask_key(None) is None


# --- through the routes the app calls ---------------------------------------------------------


@pytest.fixture()
def client(store, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from service.proactive import api
    from service.proactive import store as store_mod
    monkeypatch.setattr(store_mod, "_store", store)
    real = cycle.snapshot
    monkeypatch.setattr(cycle, "snapshot", lambda account=None, **_: real(
        now=NOW, tz=TZ, store=store, own=ME, linked={JUDGE}, account=account, schedule_fn=lambda n, z: SCHEDULE))
    app = FastAPI()
    app.include_router(api.router)
    return TestClient(app)


def test_the_clear_and_dismiss_routes_make_the_ask_permanent(store, client):
    model = Counting()
    run(store, model, items_for(), force=True)
    view = cycle.snapshot()
    sam_card = next(c for c in view["cards"] if c["sources"][0]["who"] == "Sam Lee")
    mom_thread = next(t for t in view["threads"] if t["who"] == "Mom")
    assert client.post(f"/assistant/proactive/cards/{sam_card['id']}/dismiss", json={}).status_code == 200
    assert client.post(f"/assistant/proactive/threads/{mom_thread['id']}/clear",
                       json={"fingerprint": mom_thread["fingerprint"]}).status_code == 200
    for _ in range(2):                                          # a cycle, then a restart and a cycle
        run(store, model, items_for(), force=True)
        store = reopen(store)
    after = cycle.snapshot()
    assert after["cards"] == []
    assert not [t for t in after["todos"] if t["who"] in ("Sam Lee", "Mom")]
    assert not [t for t in after["threads"] if t["who"] == "Mom"]
    # A dismissed card is not a verdict on the thread: that has its own x.
    assert [t["who"] for t in after["threads"]] == ["Sam Lee"]


def test_unchecking_a_to_do_keeps_an_ask_that_was_also_dismissed_as_a_card(store):
    model = Counting()
    run(store, model, items_for(), force=True)
    sam_card = next(c for c in cards(store) if c["sources"][0]["who"] == "Sam Lee")
    sam = next(t for t in store.state()["todos"] if t["who"] == "Sam Lee")
    store.set_todo_done(sam, True)
    store.dismiss_card(sam_card)
    store = reopen(store)
    store.set_todo_done(sam, False)
    # The hash has moved since, so only the ask can keep the card away.
    run(store, model, items_for(rows=sam_rows(SAM_BODY + " Also bring the poster.")), force=True)
    assert "Sam Lee" not in who(store)


def test_a_reply_card_is_dropped_when_the_fresh_read_can_no_longer_reply(store):
    model = Counting()
    run(store, model, items_for(), force=True)
    assert "Sam Lee" in who(store)

    def unsendable(ref):                  # Mail can't send now: the card could only open it
        return {"ok": True, "can_send": False, "open_url": "message://x", "open_label": "Open in Mail"}

    asyncio.run(cycle.run_cycle(
        now=NOW, tz=TZ, force=True, reply_fn=model, abort=lambda: False,
        collect=lambda n, z: list(items_for()), schedule_fn=lambda n, z: SCHEDULE, store=store,
        resolve=lambda item: None, linked={JUDGE}, own=ME, allowed=set(), freeze=unsendable))
    sam = [c for c in cards(store) if c["sources"][0]["who"] == "Sam Lee"]
    assert all(c["action"]["method"] not in ("email_reply", "text_reply") for c in sam)


def test_unchecking_a_to_do_that_was_done_brings_it_back(store):
    model = Counting()
    run(store, model, items_for(), force=True)
    sam = next(t for t in store.state()["todos"] if t["who"] == "Sam Lee")
    store.set_todo_done(sam, True)
    run(store, model, items_for(), force=True)
    assert "Sam Lee" not in who(store)
    store.set_todo_done(sam, False)
    run(store, model, items_for(), force=True)
    assert "Sam Lee" in who(store)


MOM_FIRST = (NOW - 7200, "Mom", "Mom: let's talk tmrw")
MOM_AGAIN = (NOW - 600, "Mom", "Mom: can you bring the charger on saturday?")


def brief(store, now=NOW):
    return cycle.snapshot(now=now, tz=TZ, store=store, schedule_fn=lambda n, z: SCHEDULE, own=ME, linked={JUDGE})


def moms(view):
    return ([(t["done"], t["title"]) for t in view["todos"] if t["who"] == "Mom"],
            [c["id"] for c in view["cards"] if c["sources"][0]["who"] == "Mom"])


@pytest.mark.parametrize("handled_by", ["checked off", "reply sent"])
def test_a_new_ask_in_a_conversation_whose_to_do_was_done_is_open_with_its_card(store, handled_by):
    """A to-do is named by its conversation; a done mark covers the ask it was
    about. When the same person writes again, the new ask is not shown checked
    and its card is not hidden."""
    model = Counting()
    run(store, model, items_for(rows=[], texts=[MOM_FIRST]), force=True, now=NOW - 3600)
    todo = next(t for t in store.state()["todos"] if t["who"] == "Mom")
    card = next(c for c in cards(store) if c["sources"][0]["who"] == "Mom")
    if handled_by == "checked off":
        store.set_todo_done(todo, True, now=NOW - 3000)
    else:
        store.record_fire(card, {"status": "succeeded"}, now=NOW - 3000)
    store = reopen(store)
    assert moms(brief(store, NOW - 2900)) == ([(True, todo["title"])], [])
    run(store, model, items_for(rows=[], texts=[MOM_FIRST, MOM_AGAIN]), force=True)
    new = next(t for t in store.state()["todos"] if t["who"] == "Mom")
    assert new["id"] == todo["id"] and new["asks"] != todo["asks"]
    done, shown = moms(brief(store))
    assert done == [(False, new["title"])], "the new ask arrived already checked off"
    assert shown and shown == [c["id"] for c in cards(store) if c["sources"][0]["who"] == "Mom"]
    # The next cycle keeps the card the user saw: it is carried, not dropped and rebuilt.
    seen = next(c for c in cards(store) if c["id"] == shown[0])["seen_at"]
    run(store, model, items_for(rows=[], texts=[MOM_FIRST, MOM_AGAIN]), force=True, now=NOW + 60)
    assert [c["id"] for c in cards(store) if c["sources"][0]["who"] == "Mom"] == shown
    assert moms(brief(store, NOW + 60)) == ([(False, new["title"])], shown)
    assert seen == NOW and next(c for c in cards(store) if c["id"] == shown[0])["seen_at"] == NOW + 60
    # Checking the new ask off covers it.
    store.set_todo_done(new, True, now=NOW + 120)
    assert moms(brief(store, NOW + 180)) == ([(True, new["title"])], [])


def test_a_done_record_from_an_older_build_still_checks_its_to_do_off(store):
    """Stored before a done mark named its asks: it covers its to-do by id, as before."""
    model = Counting()
    run(store, model, items_for(rows=[], texts=[MOM_FIRST]), force=True)
    todo = next(t for t in store.state()["todos"] if t["who"] == "Mom")
    with store._lock:
        data = store.decisions()
        data["done"][todo["id"]] = {"at": NOW, "todo": {k: v for k, v in todo.items()
                                                        if k not in ("asks", "fingerprints")}}
        store._write("decisions.json")
    store = reopen(store)
    assert moms(brief(store)) == ([(True, todo["title"])], [])
    old = next(c for c in cards(store) if c["sources"][0]["who"] == "Mom")
    kept = stable.carry([old], [], items={}, withheld=set(), gone=set(), suppressed=set(),
                        done_todos=store.decisions()["done"], now=NOW, since=NOW, limit=5)
    assert kept == []


def test_carry_drops_a_card_only_for_the_ask_its_to_do_was_done_for():
    old = {"id": "card:a", "todo_id": "todo:a", "asks": ["ask:messages:a@200"], "seen_at": NOW,
           "sources": [{"kind": "messages", "ref": "messages:a", "who": "Ann"}],
           "action": {"method": "text_reply", "draft": "Sure."}}
    item = {"id": "messages:a", "source": "messages", "received_ts": 200}

    def keep(done):
        return [c["id"] for c in stable.carry([old], [], items={"messages:a": item}, withheld=set(), gone=set(),
                                              suppressed=set(), done_todos=done, now=NOW, since=NOW, limit=5)]
    assert keep({}) == ["card:a"]
    assert keep({"todo:a": {"at": NOW, "todo": {"asks": ["ask:messages:a@100"]}}}) == ["card:a"]
    assert keep({"todo:a": {"at": NOW, "todo": {"asks": ["ask:messages:a@200"]}}}) == []
    assert keep({"todo:a": {"at": NOW, "todo": {"title": "Reply to Ann"}}}) == []      # an older build's record
    assert keep({"todo:a": {"at": NOW}}) == []
    assert keep({"todo:a"}) == []                                                     # ids only, as before


def test_each_served_to_do_names_the_ask_it_is_about(store):
    """The app holds its own check-off and Add to Day for the ask they were made on
    (BriefTodoMark): a to-do is named by its conversation, so each served to-do says
    which ask it is about now, and someone writing again changes it. A rule-built
    to-do is about no ask."""
    model = Counting()
    run(store, model, items_for(rows=[], texts=[MOM_FIRST]), force=True, now=NOW - 3600)
    stored = next(t for t in store.state()["todos"] if t["who"] == "Mom")
    first = next(t for t in brief(store, NOW - 3500)["todos"] if t["who"] == "Mom")
    assert stored["asks"] and first["ask"] == stored["asks"][0]
    assert not {"asks", "fingerprints"} & set(first)
    store.set_todo_done({**stored}, True, now=NOW - 3000)
    assert [t["ask"] for t in brief(store, NOW - 2900)["todos"] if t["who"] == "Mom"] == [first["ask"]]
    run(store, model, items_for(rows=[], texts=[MOM_FIRST, MOM_AGAIN]), force=True)
    again = next(t for t in brief(store)["todos"] if t["who"] == "Mom")
    assert again["id"] == first["id"] and again["ask"] and again["ask"] != first["ask"] and not again["done"]
    rules = [t for t in brief(store)["todos"] if t["source"] == "reminders"]
    assert rules and all(t["ask"] == "" for t in rules)


def test_an_add_to_day_covers_only_the_ask_it_was_made_for(store):
    """Added to Day is kept by to-do id, and a to-do is named by its conversation:
    the mark covers the ask it was made for, not the next one the same person asks."""
    model = Counting()
    run(store, model, items_for(rows=[], texts=[MOM_FIRST]), force=True, now=NOW - 3600)
    todo = next(t for t in store.state()["todos"] if t["who"] == "Mom")
    store.mark_added_to_day(todo["id"], "task-1", now=NOW - 3000)
    store = reopen(store)

    def added(now=NOW):
        return [t["added_to_day"] for t in brief(store, now)["todos"] if t["who"] == "Mom"]
    assert added(NOW - 2900) == [True]
    run(store, model, items_for(rows=[], texts=[MOM_FIRST, MOM_AGAIN]), force=True)
    assert added() == [False], "the new ask arrived already added to Day"
    store.mark_added_to_day(todo["id"], "task-2", now=NOW + 60)
    assert added(NOW + 120) == [True]


class DayTasks:
    """The Day plan's task table, as executor.add_to_day and the to-do route use it."""

    def __init__(self):
        self.tasks = {}
        self.made = 0

    def today_save_task(self, values):
        self.made += 1
        task = {**values, "id": f"task-{self.made}"}
        self.tasks[task["id"]] = task
        return task

    def today_task(self, task_id):
        return self.tasks.get(task_id)


def test_add_to_day_again_for_the_same_ask_answers_with_the_task_it_made(store, client, monkeypatch):
    """A second Add to Day for an ask already added (a Brief that relaunched before it read
    added_to_day, a double tap) answers with the task it made, not a copy on the Day plan.
    Someone writing again is a new ask, and a task deleted from Day can be added again."""
    from service.assistant import store as assistant_store_mod
    day = DayTasks()
    monkeypatch.setattr(assistant_store_mod, "assistant_store", day)
    model = Counting()
    run(store, model, items_for(rows=[], texts=[MOM_FIRST]), force=True)
    todo = next(t for t in cycle.snapshot()["todos"] if t["who"] == "Mom")
    path = f"/assistant/proactive/todos/{todo['id']}"
    first = client.post(path, json={"add_to_day": True}).json()
    again = client.post(path, json={"add_to_day": True}).json()
    assert first["ok"] is True and again["ok"] is True and again["task_id"] == first["task_id"]
    assert list(day.tasks) == [first["task_id"]]
    assert [t["added_to_day"] for t in cycle.snapshot()["todos"] if t["who"] == "Mom"] == [True]
    # Deleted from Day since: added again.
    del day.tasks[first["task_id"]]
    readded = client.post(path, json={"add_to_day": True}).json()
    assert readded["ok"] is True and readded["task_id"] != first["task_id"] and list(day.tasks) == [readded["task_id"]]
    # Mom writes again: a new ask, not yet added.
    run(store, model, items_for(rows=[], texts=[MOM_FIRST, MOM_AGAIN]), force=True)
    assert [t["added_to_day"] for t in cycle.snapshot()["todos"] if t["who"] == "Mom"] == [False]
    newer = client.post(path, json={"add_to_day": True}).json()
    assert newer["ok"] is True and newer["task_id"] not in (first["task_id"], readded["task_id"])
    assert len(day.tasks) == 2


def test_a_reply_whose_calendar_hold_fails_says_so_in_its_result(store):
    """"Text back & add to calendar?": the reply went out, the hold didn't. The send
    stands (ok, the card goes) and the result's event says the hold failed: the app
    reads it to say so on the card instead of Done (ProactiveOutcome.eventFailed)."""
    from service.proactive import executor
    run(store, Counting(), items_for(rows=[], texts=[MOM_FIRST]), force=True)
    card = next(c for c in cards(store) if c["action"]["method"] == "text_reply")
    store.update_card({**card, "action": {**card["action"], "event": {"title": "Talk", "start": NOW + 86400}}})

    async def sent(card, words):
        return {"ok": True, "status": "succeeded"}

    async def refused(card):
        return {"ok": False, "status": "blocked"}

    result = asyncio.run(executor.fire(card["id"], card["action"]["draft"], store=store,
                                       methods={"text_reply": sent, "calendar_event": refused}))
    assert result["ok"] is True and result["event"] == {"ok": False, "status": "blocked"}
    assert store.card(card["id"]) is None


def test_an_add_to_day_record_from_an_older_build_still_covers_its_to_do(store):
    """Stored before an Add to Day mark named its asks: it covers its to-do by id, as before."""
    model = Counting()
    run(store, model, items_for(rows=[], texts=[MOM_FIRST]), force=True, now=NOW - 3600)
    todo = next(t for t in store.state()["todos"] if t["who"] == "Mom")
    with store._lock:
        data = store.decisions()
        data.setdefault("added_to_day", {})[todo["id"]] = {"at": NOW - 3000, "task_id": "task-1"}
        store._write("decisions.json")
    run(store, model, items_for(rows=[], texts=[MOM_FIRST, MOM_AGAIN]), force=True)
    assert [t["added_to_day"] for t in brief(reopen(store))["todos"] if t["who"] == "Mom"] == [True]


def test_standing_reply_cards_do_not_starve_a_new_ask(store):
    """Five reply cards already fill the Brief; someone new writes. The new ask gets a card
    (the standing ones are not reshuffled among themselves), and the card left out stays a to-do."""
    model = Reshuffling()
    five = [(NOW - 7200 - 600 * n, name, f"{name}: can you call me tonight?") for n, name in enumerate(PEOPLE[:5])]
    run(store, model, items_for(rows=[], texts=five), force=True, resolve=anyone, now=NOW - 3600)
    first = [c["id"] for c in cards(store)]
    assert len(first) == 5
    newcomer = (NOW - 300, "Quinn", "Quinn: can you call me tonight?")
    run(store, model, items_for(rows=[], texts=five + [newcomer]), force=True, resolve=anyone)
    shown = cards(store)
    assert len(shown) == 5 and "Quinn" in {c["sources"][0]["who"] for c in shown}
    assert [c["id"] for c in shown if c["id"] in first] == [i for i in first if i in {c["id"] for c in shown}]
    assert len(set(first) & {c["id"] for c in shown}) == 4


def test_a_new_ask_keeps_its_slot_when_light_cycles_ran_since_the_last_build(store):
    """Light cycles between builds stamp the state's as_of but never build cards: an ask
    that arrived after the last build is still new to the cards at the next one."""
    model = Reshuffling()
    five = [(NOW - 7200 - 600 * n, name, f"{name}: can you call me tonight?") for n, name in enumerate(PEOPLE[:5])]
    run(store, model, items_for(rows=[], texts=five), force=True, resolve=anyone, now=NOW - 3600)
    assert len(cards(store)) == 5
    newcomer = (NOW - 1800, "Quinn", "Quinn: can you call me tonight?")
    with_quinn = items_for(rows=[], texts=five + [newcomer])
    run(store, model, with_quinn, resolve=anyone, now=NOW - 60, light=True)
    assert store.state()["as_of"] == NOW - 60
    run(store, model, with_quinn, force=True, resolve=anyone)
    shown = cards(store)
    assert len(shown) == 5 and "Quinn" in {c["sources"][0]["who"] for c in shown}
