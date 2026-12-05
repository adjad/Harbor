"""Picked WhatsApp/Slack/Discord chats in Ask's search and in acting for the owner.

- view_chats without `app` searches every connected app's picked chats at once,
  each line naming its app and chat; an unpicked chat never appears.
- sources.chat_items gives auto-add only the lines written to the owner (a DM's
  incoming lines, a group line that @mentions them), from picked chats only.
- auto-add acts on them only under the "add_chats" yes, and never makes a card
  for one it may not add.

Fake writers only: no native code, no live model. Every name, id, link and
message here is invented.
"""
from __future__ import annotations

import asyncio
import shutil
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from tests.platform_test_home import require_isolated_harbor_home

# Refuses to run, before anything is created or deleted, unless Harbor's data
# folder is a temporary one (never the real ~/.moe).
require_isolated_harbor_home()

from service.memory import identity
from service.paths import MOE_DIR
from service.platforms import registry, selection, store
from service.platforms.base import AdapterStatus, Channel
from service.platforms.slack import SlackAdapter
from service.platforms.store import ChatMessage
from service.platforms.whatsapp import WhatsAppAdapter
from service.proactive import acting, autoadd, cycle, sources
from service.proactive.store import ProactiveStore
from service.tools import chat_tools, imessage_tools

TZ = "America/Los_Angeles"
ZONE = ZoneInfo(TZ)
NOW = time.time()
OWNER = "Robin Vale"
AHEAD = datetime.fromtimestamp(NOW, ZONE) + timedelta(days=6)
WHEN = f"{AHEAD:%a %b} {AHEAD.day} at 3pm"          # an explicit date, six days out
START = datetime(AHEAD.year, AHEAD.month, AHEAD.day, 15, tzinfo=ZONE).timestamp()


class Slack(SlackAdapter):
    def status(self) -> AdapterStatus:
        return AdapterStatus(connected=True, state="connected", account_label="Example Team")


class WhatsApp(WhatsAppAdapter):
    def status(self) -> AdapterStatus:
        return AdapterStatus(connected=True, state="connected")


SLACK = [Channel("C100", "#design", "channel", "T1", "Example Team"),
         Channel("C200", "#random", "channel", "T1", "Example Team"),
         Channel("D300", "Jo Park", "dm", "T1", "Example Team")]
WHATSAPP = [Channel("15550000001@s.whatsapp.net", "Sam Lake", "dm"),
            Channel("15550000002@s.whatsapp.net", "Pat Ray", "dm")]


@pytest.fixture(autouse=True)
def clean_state(monkeypatch):
    shutil.rmtree(MOE_DIR / "platforms", ignore_errors=True)
    store._reset_for_tests()
    selection._reset_for_tests()
    registry.adapters()
    original = dict(registry._adapters)
    monkeypatch.setattr(identity, "user_name", lambda: OWNER)
    monkeypatch.setattr(identity, "_preferred_name", lambda: "")
    monkeypatch.setattr(imessage_tools, "messages_sync_state", lambda: "ready")
    yield
    registry._adapters.clear()
    registry._adapters.update(original)
    store._reset_for_tests()
    selection._reset_for_tests()
    shutil.rmtree(MOE_DIR / "platforms", ignore_errors=True)


def msg(platform, channel, kind, label, text, *, ago=600, sender="Jo Park", direction="in"):
    return ChatMessage(platform=platform, channel_id=channel, channel_label=label, channel_kind=kind,
                       sender_id="U" + sender[:3], sender_name=sender, direction=direction,
                       timestamp=NOW - ago, text=text, message_id=f"{channel}:{NOW - ago:.6f}")


def slack(text, channel="D300", **kw):
    label, kind = {c.id: (c.label, c.kind) for c in SLACK}[channel]
    return msg("slack", channel, kind, label, text, **kw)


def whatsapp(text, channel="15550000001@s.whatsapp.net", sender="Sam Lake", **kw):
    label = {c.id: c.label for c in WHATSAPP}[channel]
    return msg("whatsapp", channel, "dm", label, text, sender=sender, **kw)


def connect(slack_records=(), whatsapp_records=(), *, slack_picked=("C100", "D300"),
            whatsapp_picked=("15550000001@s.whatsapp.net",)):
    if slack_records is not None:
        registry._adapters["slack"] = Slack()
        selection.set_discovered("slack", SLACK)
        selection.set_selected("slack", list(slack_picked))
        store.replace("slack", list(slack_records))
    if whatsapp_records is not None:
        registry._adapters["whatsapp"] = WhatsApp()
        selection.set_discovered("whatsapp", WHATSAPP)
        selection.set_selected("whatsapp", list(whatsapp_picked))
        store.replace("whatsapp", list(whatsapp_records))


def view(**kw) -> str:
    return asyncio.run(chat_tools.view_chats_impl(**kw))


# -- Ask: one search across every picked chat --------------------------------------------------

def test_without_an_app_one_read_searches_every_picked_chat_and_names_each():
    connect([slack("The launch moved to Thursday", ago=900),
             slack("Lunch anyone?", channel="C200", sender="Ari Moss", ago=800)],
            [whatsapp("Did the launch go well?", ago=300),
             whatsapp("launch party is at mine", channel="15550000002@s.whatsapp.net", sender="Pat Ray")])
    out = view(query="launch")
    lines = out.splitlines()
    assert len(lines) == 2, out
    assert "Slack DM with Jo Park — Jo Park: The launch moved to Thursday" in lines[0]
    assert "WhatsApp DM with Sam Lake — Sam Lake: Did the launch go well?" in lines[1]   # newest last
    # Unpicked chats (#random, Pat Ray) were never stored, so they can't be found.
    assert "Pat Ray" not in out and "Lunch" not in out


def test_the_tool_no_longer_requires_an_app_but_still_takes_one():
    connect([slack("The launch moved to Thursday")], [whatsapp("Did the launch go well?")])
    from service.tools.registry import REGISTRY
    assert "app" not in REGISTRY["view_chats"].parameters.get("required", [])
    only = view(app="whatsapp", query="launch")
    assert "WhatsApp" in only and "Slack" not in only


def test_without_an_app_and_nothing_picked_it_says_where_to_pick():
    out = view(query="launch")
    assert "No WhatsApp, Slack or Discord chats are connected and picked" in out
    assert "Settings › Apps" in out


def test_one_app_that_cant_be_read_is_said_and_the_others_still_answer():
    connect([slack("The launch moved to Thursday")], [whatsapp("Did the launch go well?")])
    store.mark_unavailable("whatsapp", "Full Disk Access is off", "full_disk_access")
    out = view(query="launch")
    assert "Can't read WhatsApp" in out
    assert "Slack DM with Jo Park — Jo Park: The launch moved to Thursday" in out


def test_without_an_app_nothing_matching_says_so_for_the_apps_searched():
    connect([slack("See you soon")], [whatsapp("ok")])
    out = view(query="invoice")
    assert out == "No WhatsApp or Slack messages matching 'invoice' were found in the chats you picked."


# -- what auto-add may read --------------------------------------------------------------------

def test_chat_items_hold_only_lines_written_to_the_owner_from_picked_chats():
    connect([slack(f"Can you come to the design meeting {WHEN}?", ago=900),
             slack("Standup notes are in the doc", channel="C100", sender="Ari Moss", ago=800),
             slack(f"@Robin can you join the planning session {WHEN}?", channel="C100", sender="Lee Fox", ago=700),
             slack("Pizza Friday!", channel="C200", sender="Ari Moss", ago=600)],
            [whatsapp(f"Dinner {WHEN}?"),
             whatsapp(f"Party {WHEN}", channel="15550000002@s.whatsapp.net", sender="Pat Ray")])
    items = {i["title"]: i for i in sources.chat_items(NOW)}
    assert set(items) == {"Jo Park", "#design", "Sam Lake"}            # #random and Pat Ray: never picked
    design = items["#design"]
    assert design["group"] and design["line_who"] == ["Lee Fox"]       # chatter not addressed to the owner is left out
    assert "Standup" not in design["text"] and "Standup" not in str(design["lines"])
    dm = items["Jo Park"]
    assert dm["source"] == "chats" and dm["id"].startswith("chats:") and not dm["group"]
    assert dm["app"] == "Slack" and dm["ref"] == {"kind": "chat", "platform": "slack", "channel_id": "D300",
                                                  "label": "Jo Park"}
    assert items["Sam Lake"]["app"] == "WhatsApp"


def test_a_chat_the_owner_answered_is_replied_and_codes_mark_it_secret():
    connect([slack(f"Review {WHEN}?", ago=900), slack("yes see you there", sender="Robin Vale",
                                                     direction="out", ago=800)],
            [whatsapp("Your verification code is 482913, use it to sign in to the portal", ago=300),
             whatsapp(f"Dinner {WHEN}? my code for the gate is 4471", ago=200)])
    items = {i["title"]: i for i in sources.chat_items(NOW)}
    assert items["Jo Park"]["replied"] and items["Jo Park"]["user_wrote"]
    assert "482913" not in items["Sam Lake"]["text"]                  # sign-in codes are noise, never read


def test_unpicking_a_chat_removes_it_from_what_auto_add_reads():
    connect([slack(f"Review {WHEN}?")], None)
    assert [i["title"] for i in sources.chat_items(NOW)] == ["Jo Park"]
    selection.set_selected("slack", ["C100"])
    assert sources.chat_items(NOW) == []
    assert store.messages("slack", "D300") == []


def test_nothing_is_read_while_no_chat_app_is_connected():
    assert sources.chat_items(NOW) == []


# -- auto-add from a picked chat ---------------------------------------------------------------

class Writers:
    def __init__(self):
        self.calls = []

    async def calendar(self, plan):
        self.calls.append(("calendar", dict(plan)))
        return {"ok": True, "status": "succeeded", "source_id": f"EK-{len(self.calls)}"}

    async def reminder(self, plan):
        self.calls.append(("reminder", dict(plan)))
        return {"ok": True, "status": "succeeded", "source_id": f"EK-{len(self.calls)}", "title": plan["title"]}

    def table(self):
        return {"calendar": self.calendar, "reminder": self.reminder}


def step(tmp_path, items, *, covered=("add", "add_more", "add_chats")):
    writers, proactive = Writers(), ProactiveStore(tmp_path / "proactive")
    out = asyncio.run(autoadd.step(cycle._chat_candidates(items), {"calendar": [], "reminders": []},
                                   now=NOW, tz=TZ, store=proactive, abort=lambda: False,
                                   writers=writers.table(), existing=lambda n: [], is_enabled=lambda: True,
                                   allows=lambda arrived, action="add": action in covered))
    return out, writers, proactive


def test_a_dated_dm_in_a_picked_chat_is_added_under_its_own_yes(tmp_path):
    connect([slack(f"Can you come to the design meeting {WHEN}?")], None)
    out, writers, proactive = step(tmp_path, sources.chat_items(NOW))
    assert [k for k, _ in writers.calls] == ["calendar"]
    plan = writers.calls[0][1]
    assert plan["start_ts"] == START and plan["source"] == "chats" and plan["app"] == "Slack"
    [card] = autoadd.done_cards(proactive, NOW)
    assert "From Jo's Slack message" in card["body"] and card["sources"][0]["kind"] == "chats"
    assert out["added"] and not out["tap"]


def test_without_the_chats_yes_nothing_is_added_and_no_card_is_made(tmp_path):
    connect([slack(f"Can you come to the design meeting {WHEN}?")], None)
    out, writers, _ = step(tmp_path, sources.chat_items(NOW), covered=("add", "add_more"))
    assert writers.calls == [] and out["tap"] == [] and out["added"] == []


def test_a_group_line_is_named_for_the_platforms_sender(tmp_path):
    connect([slack(f"@Robin can you join the planning session {WHEN}?", channel="C100", sender="Lee Fox")], None)
    out, writers, _ = step(tmp_path, sources.chat_items(NOW))
    [(_, plan)] = writers.calls
    assert plan["who"] == "Lee Fox in #design"


def test_a_chat_marked_secret_is_never_acted_on(tmp_path):
    # `secret` comes from the raw lines (sources._raw_secret, as for texts); set here directly.
    connect([slack(f"Dinner {WHEN}?")], None)
    [item] = sources.chat_items(NOW)
    item = {**item, "secret": True}
    out, writers, _ = step(tmp_path, [item])
    assert writers.calls == []
    assert autoadd.plan_for(item, {"sensitive": False}, now=NOW, tz=TZ) == (None, "withheld")


def test_only_items_chat_items_built_are_planned():
    fake = {"id": "day:1", "source": "chats", "title": "x", "received_ts": NOW}
    assert autoadd.plan_for(fake, {"sensitive": False}, now=NOW, tz=TZ) == (None, "not a picked chat")


def test_add_chats_is_its_own_consent_key_with_a_short_line():
    assert "add_chats" in acting.ACTIONS and "add_chats" in acting.SHORT
    assert "add_chats" in acting.KIND_KEYS["add"]
    plan = {"source": "chats"}
    assert autoadd._action_of({}, plan) == autoadd.ACTION_CHATS == "add_chats"


def test_the_cycle_reads_chats_only_through_its_reader_and_never_fails_on_one():
    good = {"id": "chats:1", "source": "chats"}
    assert cycle._read_chats(lambda now, own: [good, {"id": "x", "source": "mail"}], NOW, "me") == [good]
    assert cycle._read_chats(None, NOW, "me") == []

    def broken(now, own):
        raise RuntimeError("boom")
    assert cycle._read_chats(broken, NOW, "me") == []
    [candidate] = cycle._chat_candidates([good])
    assert candidate["add_only"] and not candidate["result"]["sensitive"]
