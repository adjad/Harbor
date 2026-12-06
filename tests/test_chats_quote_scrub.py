"""Unpicking a chat, or Disconnect & erase, scrubs what auto-add kept from it.

An auto-add record from a picked chat holds a short quote, who wrote it and
the app. When the chat is unpicked (selection.set_selected) or its app is
disconnected and erased (selection.clear), those go; what Undo and "never add
it twice" need stays, and the chat's cards leave the Brief.

Fake writers only: no native code, no live model. Every name, id and message
here is invented.
"""
from __future__ import annotations

import asyncio

import pytest

from tests.platform_test_home import require_isolated_harbor_home

require_isolated_harbor_home()

from service.proactive import autoadd, cycle, sources
from service.proactive import store as proactive_store_mod
from service.proactive.store import ProactiveStore
from service.platforms import selection
from tests.test_chats_act_and_search import (NOW, TZ, WHEN, Writers, clean_state, connect,  # noqa: F401
                                             slack, whatsapp)

SAID = "Can you come to the design meeting"


@pytest.fixture
def proactive(tmp_path, monkeypatch):
    held = ProactiveStore(tmp_path / "proactive")
    monkeypatch.setattr(proactive_store_mod, "_store", held)
    return held


def add(proactive, items):
    writers = Writers()
    out = asyncio.run(autoadd.step(cycle._chat_candidates(items), {"calendar": [], "reminders": []},
                                   now=NOW, tz=TZ, store=proactive, abort=lambda: False,
                                   writers=writers.table(), existing=lambda n: [], is_enabled=lambda: True,
                                   allows=lambda arrived, action="add": True))
    return out, writers


def records(proactive):
    return [dict(r) for r in proactive.auto_added().values()]


def words(proactive) -> str:
    return repr(records(proactive)) + repr(proactive.state().get("cards"))


def both_apps(proactive):
    # Two different hours: a second event named for an hour just added in the same pass is
    # taken as already on the calendar.
    connect([slack(f"{SAID} {WHEN}?")], [whatsapp(f"Lunch {WHEN.replace('3pm', '12pm')}?")])
    out, writers = add(proactive, sources.chat_items(NOW))
    assert len(writers.calls) == 2 and "Jo Park" in words(proactive) and "Sam Lake" in words(proactive)
    return out


def test_unpicking_a_chat_scrubs_its_quote_who_and_app_and_keeps_what_undo_needs(proactive):
    both_apps(proactive)
    slack_item = sources.chat_item_id("slack", "D300")
    selection.set_selected("slack", ["C100"])
    [scrubbed] = [r for r in records(proactive) if r["item_id"] == slack_item]
    assert not {"quote", "who", "app"} & set(scrubbed)
    assert scrubbed["status"] == "added" and scrubbed["source_id"] and scrubbed["title"]
    assert scrubbed["fingerprint"] and scrubbed["start_ts"]
    assert "design meeting" not in repr(scrubbed).replace(scrubbed["title"], "") and "Jo Park" not in words(proactive)
    # The other app's chat is untouched.
    [kept] = [r for r in records(proactive) if r["item_id"] != slack_item]
    assert kept["who"] == "Sam Lake" and kept["app"] == "WhatsApp" and kept["quote"]


def test_the_done_card_still_offers_undo_but_no_longer_quotes_the_chat(proactive):
    both_apps(proactive)
    selection.set_selected("slack", ["C100"])
    cards = {c["sources"][0]["ref"]: c for c in autoadd.done_cards(proactive, NOW)}
    card = cards["autoadd:" + sources.chat_item_id("slack", "D300")]
    assert card["body"].startswith("From a chat message.") and "“" not in card["body"]
    assert card["action"]["method"] == "undo_add" and not card["sources"][0]["who"]


def test_unpicking_removes_the_chats_cards_from_the_brief(proactive):
    item = sources.chat_item_id("slack", "D300")
    other = sources.chat_item_id("whatsapp", "15550000001@s.whatsapp.net")
    proactive.save_state(cards=[{"id": "card:a", "auto_add_tap": True, "sources": [{"ref": item, "quote": "x"}]},
                                {"id": "card:b", "auto_added": True, "sources": [{"ref": "autoadd:" + item}]},
                                {"id": "card:c", "sources": [{"ref": other}]},
                                {"id": "card:d", "sources": [{"ref": "mail:abc"}]}])
    connect([], None)
    selection.set_selected("slack", ["C100"])
    assert [c["id"] for c in proactive.state()["cards"]] == ["card:c", "card:d"]


def test_an_unpicked_chat_picked_again_is_never_added_twice(proactive):
    connect([slack(f"{SAID} {WHEN}?")], None)
    add(proactive, sources.chat_items(NOW))
    selection.set_selected("slack", ["C100"])
    connect([slack(f"{SAID} {WHEN}?")], None)                 # picked again, the same message read again
    out, writers = add(proactive, sources.chat_items(NOW))
    assert writers.calls == [] and out["added"] == []


def test_disconnect_and_erase_scrubs_every_record_from_that_app_only(proactive):
    both_apps(proactive)
    # A record from a Slack chat the list no longer shows: matched by its app.
    proactive.auto_add_put("old", {"item_id": sources.chat_item_id("slack", "D999"), "source": "chats",
                                   "app": "Slack", "who": "Lee Fox", "quote": "Retro on Friday",
                                   "status": "added", "kind": "reminder", "title": "Retro", "at": NOW})
    selection.clear("slack")
    slack_rows = [r for r in records(proactive) if r.get("source") == "chats" and "who" not in r]
    assert len(slack_rows) == 2 and "Lee Fox" not in words(proactive) and "Jo Park" not in words(proactive)
    assert all(r["title"] and r["status"] == "added" for r in slack_rows)
    assert "Sam Lake" in words(proactive)


def test_a_mail_record_with_the_same_app_word_is_never_touched(proactive):
    proactive.auto_add_put("m", {"item_id": "mail:abc", "source": "mail", "app": "Slack", "who": "Kit Moss",
                                 "quote": "Standup moved", "status": "added", "at": NOW})
    connect([], None)
    selection.clear("slack")
    assert proactive.auto_added()["m"]["who"] == "Kit Moss"


def test_a_failing_scrub_never_blocks_unpicking(proactive, monkeypatch):
    def broken(*a, **k):
        raise RuntimeError("boom")
    monkeypatch.setattr(ProactiveStore, "forget_chat_quotes", broken)
    connect([], None)
    assert selection.set_selected("slack", ["C100"])["applied"]
    assert selection.selected("slack") == frozenset({"C100"})


# -- a cycle or an undo that races the unpick ------------------------------------------------------

def test_a_chat_unpicked_after_it_was_read_is_never_added(proactive):
    connect([slack(f"{SAID} {WHEN}?")], None)
    items = sources.chat_items(NOW)
    selection.set_selected("slack", ["C100"])                  # while the cycle is still running
    out, writers = add(proactive, items)
    assert writers.calls == [] and records(proactive) == [] and out["added"] == []


class Unpicking(Writers):
    async def calendar(self, plan):
        selection.set_selected("slack", ["C100"])              # the owner unpicks while Calendar answers
        return await super().calendar(plan)


def test_a_chat_unpicked_while_calendar_answers_keeps_the_outcome_but_not_its_words(proactive):
    connect([slack(f"{SAID} {WHEN}?")], None)
    writers = Unpicking()
    asyncio.run(autoadd.step(cycle._chat_candidates(sources.chat_items(NOW)), {"calendar": [], "reminders": []},
                             now=NOW, tz=TZ, store=proactive, abort=lambda: False, writers=writers.table(),
                             existing=lambda n: [], is_enabled=lambda: True, allows=lambda arrived, action="add": True))
    [record] = records(proactive)
    assert record["status"] == "added" and record["source_id"] and not {"quote", "who", "app"} & set(record)
    connect([slack(f"{SAID} {WHEN}?")], None)                 # picked again: still never added twice
    _, again = add(proactive, sources.chat_items(NOW))
    assert again.calls == []


def test_a_chat_unpicked_during_undo_is_not_given_its_words_back(proactive):
    connect([slack(f"{SAID} {WHEN}?")], None)
    add(proactive, sources.chat_items(NOW))
    [card] = autoadd.done_cards(proactive, NOW)

    async def undoer(record):
        selection.set_selected("slack", ["C100"])
        return {"ok": True, "status": "succeeded"}
    result = asyncio.run(autoadd.undo(card, proactive, undoers={"calendar": undoer}, now=NOW))
    [record] = records(proactive)
    assert result["ok"] and record["status"] == "undone" and not {"quote", "who", "app"} & set(record)


def test_each_cycle_sweeps_records_and_cards_from_chats_not_picked(proactive):
    both_apps(proactive)
    gone = sources.chat_item_id("slack", "C200")                 # never picked: a record that raced in
    proactive.auto_add_put("late", {"item_id": gone, "source": "chats", "app": "Slack", "who": "Lee Fox",
                                    "quote": "Retro on Friday", "status": "added", "at": NOW})
    proactive.save_state(cards=[{"id": "card:x", "sources": [{"ref": "acted:" + gone}]},
                                {"id": "card:y", "sources": [{"ref": "autoadd:" + sources.chat_item_id("slack", "D300")}]}])
    cycle.sweep_unpicked_chats(proactive)
    assert "Lee Fox" not in words(proactive) and "Jo Park" in words(proactive) and "Sam Lake" in words(proactive)
    assert [c["id"] for c in proactive.state()["cards"]] == ["card:y"]


def test_a_sweep_that_cant_read_the_selection_scrubs_nothing(proactive, monkeypatch):
    both_apps(proactive)
    monkeypatch.setattr(sources, "picked_chat_ids", lambda: None)
    cycle.sweep_unpicked_chats(proactive)
    assert "Jo Park" in words(proactive)


def test_an_acted_card_from_an_unpicked_chat_leaves_the_brief(proactive):
    item = sources.chat_item_id("slack", "D300")
    proactive.save_state(cards=[{"id": "card:a", "sources": [{"ref": "acted:" + item}]}])
    connect([], None)
    selection.set_selected("slack", ["C100"])
    assert proactive.state()["cards"] == []


def test_the_same_channel_id_on_two_apps_is_scrubbed_only_on_the_app_unpicked(proactive):
    for pid, who in (("slack", "Jo Park"), ("discord", "Kit Moss")):
        proactive.auto_add_put(pid, {"item_id": sources.chat_item_id(pid, "C100"), "source": "chats",
                                     "app": pid.title(), "who": who, "quote": "Demo day", "status": "added", "at": NOW})
    connect([], None)                                            # Slack's C100 and D300 picked
    selection.set_selected("slack", ["D300"])
    assert "who" not in proactive.auto_added()["slack"]
    assert proactive.auto_added()["discord"]["who"] == "Kit Moss"
