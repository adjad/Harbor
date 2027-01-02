"""Picked WhatsApp/Slack/Discord chats in Ask's search and in acting for the owner.

- view_chats without `app` searches every connected app's picked chats at once,
  each line naming its app and chat; an unpicked chat never appears.
- sources.chat_items gives auto-add only the lines written to the owner (a DM's
  incoming lines, a group line that @mentions them), from picked chats only.
- auto-add acts on them only under each app's own yes ("add_chats" for Slack,
  "add_chats_whatsapp" for WhatsApp), and never makes a card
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

from service.assistant import chat_attention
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
    registry.sync_tool_availability()          # the chat tools hidden again, as before the test
    selection._reset_for_tests()
    shutil.rmtree(MOE_DIR / "platforms", ignore_errors=True)


def msg(platform, channel, kind, label, text, *, ago=600, sender="Jo Park", direction="in",
        mentions_owner=None, sender_id=None, url=""):
    return ChatMessage(platform=platform, channel_id=channel, channel_label=label, channel_kind=kind,
                       sender_id=sender_id or "U" + sender[:3].upper(), sender_name=sender, direction=direction,
                       timestamp=NOW - ago, text=text, message_id=f"{channel}:{NOW - ago:.6f}", url=url,
                       mentions_owner=mentions_owner)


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
    assert "Settings › Accounts" in out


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


def test_an_app_that_could_not_be_read_is_never_named_as_searched():
    # "No WhatsApp or Slack messages ... were found" right after "Can't read WhatsApp"
    # told the model nothing in WhatsApp mentioned it.
    connect([slack("See you soon")], [whatsapp("ok")])
    store.mark_unavailable("whatsapp", "Full Disk Access is off", "full_disk_access")
    out = view(query="invoice")
    assert out == ("(Can't read WhatsApp: Full Disk Access is off.)\n\n"
                   "No Slack messages matching 'invoice' were found in the chats you picked.")


def test_when_no_app_could_be_read_only_the_reasons_are_given():
    connect([slack("See you soon")], [whatsapp("ok")])
    store.mark_unavailable("whatsapp", "Full Disk Access is off", "full_disk_access")
    store.mark_unavailable("slack", "the token was revoked", "auth")
    out = view(query="invoice")
    assert out == ("(Can't read WhatsApp: Full Disk Access is off.)\n"
                   "(Can't read Slack: the token was revoked.)")


@pytest.mark.parametrize("args", [{"period": "blorp"}, {"day": "blorp"}])
def test_a_period_or_day_it_cant_read_is_said_once_and_nothing_is_called_searched(args):
    connect([slack("See you soon")], [whatsapp("ok")])
    out = view(query="invoice", **args)
    one = view(app="slack", query="invoice", **args)
    assert out == one and "blorp" in out and "were found" not in out


# -- what auto-add may read --------------------------------------------------------------------

def test_chat_items_hold_only_lines_written_to_the_owner_from_picked_chats():
    connect([slack(f"Can you come to the design meeting {WHEN}?", ago=900),
             slack("Standup notes are in the doc", channel="C100", sender="Ari Moss", ago=800),
             slack(f"@Robin Vale can you join the planning session {WHEN}?", channel="C100", sender="Lee Fox",
                   ago=700, mentions_owner=True),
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
    connect([slack(f"@Robin Vale can you join the planning session {WHEN}?", channel="C100", sender="Lee Fox",
                   mentions_owner=True)], None)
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
    assert all("add_chats" not in keys for keys in acting.KIND_KEYS.values())   # no inline yes grants it
    plan = {"source": "chats"}
    chat = lambda app: {"ref": {"kind": "chat", "platform": app, "channel_id": "x"}}   # noqa: E731
    assert autoadd._action_of(chat("slack"), plan) == autoadd.ACTION_CHATS == "add_chats"
    assert autoadd._action_of(chat("whatsapp"), plan) == autoadd.ACTION_CHATS_WHATSAPP == acting.CHATS_WHATSAPP
    # Any other app, or none named, needs a yes no one can give: never added.
    for item in (chat("discord"), chat(""), {}, {"ref": "slack"}, {"platform": "slack"}):
        assert autoadd._action_of(item, plan) == "" and "" not in acting.ACTIONS


def test_the_cycle_reads_chats_only_through_its_reader_and_never_fails_on_one():
    good = {"id": "chats:1", "source": "chats"}
    assert cycle._read_chats(lambda now, own: [good, {"id": "x", "source": "mail"}], NOW, "me") == [good]
    assert cycle._read_chats(None, NOW, "me") == []

    def broken(now, own):
        raise RuntimeError("boom")
    assert cycle._read_chats(broken, NOW, "me") == []
    [candidate] = cycle._chat_candidates([good])
    assert candidate["add_only"] and not candidate["result"]["sensitive"]


# -- who may put something on the owner's calendar ---------------------------------------------

def test_a_typed_name_or_a_lookalike_is_not_a_mention_of_the_owner(tmp_path):
    # Slack stores <@owner-id> and a typed "@Robin Vale" as the same text; only the first
    # carries mentions_owner (the adapter reads it from the id, tests/test_platform_slack.py).
    connect([slack(f"@Robin Vale dinner {WHEN}?", channel="C100", sender="Robin Va1e", mentions_owner=False),
             slack(f"@Robin Vale lunch {WHEN}?", channel="C100", sender="Lee Fox", ago=500)], None)
    assert sources.chat_items(NOW) == []
    _out, writers, _ = step(tmp_path, sources.chat_items(NOW))
    assert writers.calls == []


def test_apps_and_bots_never_reach_auto_add():
    found = chat_attention.addressed([
        slack(f"Reminder: dinner {WHEN}", sender="Slackbot", sender_id="USLACKBOT"),
        msg("discord", "900", "channel", "#general", f"@Robin Vale dinner {WHEN}",
            sender="Helper (your bot)", mentions_owner=True),
    ])
    assert found == set()


def test_discord_channels_and_whatsapp_groups_are_never_read_for_acting():
    # Harbor reads Discord as a bot (no owner id); WhatsApp group mentions carry no account id.
    found = chat_attention.addressed([
        msg("discord", "900", "channel", "#general", f"@Robin Vale dinner {WHEN}?", sender="Ari Moss",
            mentions_owner=True),
        msg("whatsapp", "1203@g.us", "group", "Family", f"@Robin Vale dinner {WHEN}?", sender="Pat Ray"),
    ])
    assert found == set()


def test_slack_dms_whatsapp_dms_and_id_mentions_are_read_but_not_a_reply_in_the_owners_thread():
    # The add_chats yes names a direct message and a message that @mentions the owner. A reply in a
    # thread the owner started, from anyone in the channel, names neither: it is shown, never acted on.
    root = f"{NOW - 900:.6f}"
    thread = f"https://example-team.slack.com/archives/C100/p1?thread_ts={root}&cid=C100"
    records = [
        slack(f"Dinner {WHEN}?", ago=800),
        whatsapp(f"Dinner {WHEN}?", ago=700),
        slack(f"<owner> lunch {WHEN}?", channel="C100", sender="Lee Fox", ago=600, mentions_owner=True),
        slack("Draft is up", channel="C100", sender="Robin Vale", direction="out", ago=900),
        slack(f"Review session {WHEN}?", channel="C100", sender="Ari Moss", ago=500, url=thread),
        slack(f"Team lunch {WHEN}", channel="C100", sender="Ari Moss", ago=400),
        slack(f"<owner> and the review {WHEN}?", channel="C100", sender="Lee Fox", ago=300, url=thread,
              mentions_owner=True),
    ]
    records[3] = ChatMessage(**{**records[3].to_dict(), "message_id": f"C100:{root}"})
    found = chat_attention.addressed(records)
    assert found == {records[0].message_id, records[1].message_id, records[2].message_id, records[6].message_id}


def test_an_unmentioned_reply_in_the_owners_thread_adds_nothing(tmp_path):
    root = f"{NOW - 900:.6f}"
    thread = f"https://example-team.slack.com/archives/C100/p1?thread_ts={root}&cid=C100"
    own = slack("Who is running the planning session?", channel="C100", sender="Robin Vale",
                direction="out", ago=900)
    own = ChatMessage(**{**own.to_dict(), "message_id": f"C100:{root}"})
    connect([own, slack(f"The planning session is {WHEN}, see you there", channel="C100",
                        sender="Ari Moss", ago=500, url=thread)], None)
    out, writers, _ = step(tmp_path, sources.chat_items(NOW))
    assert writers.calls == [] and out["added"] == []
    # Still shown in Needs you and the Brief, which only show.
    assert [i.sender for i in chat_attention.items(NOW)] == ["Ari Moss"]


def test_the_chats_yes_names_only_what_auto_add_reads():
    # acting.ACTIONS is what a yes is given to: "add_chats" names a Slack DM and a Slack message
    # that @mentions the owner, the WhatsApp key a WhatsApp DM, and nothing addressed() never reads.
    words = acting.ACTIONS["add_chats"]
    assert "Slack direct message" in words and "WhatsApp" not in words
    assert "Slack group or channel message" in words and "@mentions you" in words
    assert "Discord" not in words and "Discord" not in acting.SHORT["add_chats"]
    if acting.CHATS_WHATSAPP in acting.ACTIONS:
        assert "WhatsApp direct message" in acting.ACTIONS[acting.CHATS_WHATSAPP]
        assert "Discord" not in acting.ACTIONS[acting.CHATS_WHATSAPP] + acting.SHORT[acting.CHATS_WHATSAPP]
    from service import harbor_about
    from unittest import mock
    with mock.patch.object(harbor_about, "_auto_add_chats", return_value=(True, True)):
        full, _short = harbor_about._auto_add_lines()
    assert "Discord" not in full and "@mentions you" in full


# -- each chat app under its own yes (the real gate, a stored yes) -----------------------------

@pytest.fixture
def gate(tmp_path, monkeypatch):
    """acting's own file in this test's folder; `gate(*keys)` stores a yes naming those keys."""
    import json
    path = tmp_path / "gate" / acting.FILE
    path.parent.mkdir()
    monkeypatch.setattr(acting, "_path", lambda: path)
    monkeypatch.setattr(acting, "_born", lambda: 0.0)          # the made-up clock (NOW), as in test_acting
    monkeypatch.setattr(acting, "_revoked", False)
    said = NOW - 3600

    def give(*keys):
        path.write_text(json.dumps({"enabled": True, "enabled_at": said, "asked": True,
                                    "covers": {key: said for key in keys}}))
    return give


def real_step(tmp_path, items):
    """autoadd.step with the real gate (acting.enabled, acting.allows) and fake writers."""
    writers, proactive = Writers(), ProactiveStore(tmp_path / "proactive")
    out = asyncio.run(autoadd.step(cycle._chat_candidates(items), {"calendar": [], "reminders": []},
                                   now=NOW, tz=TZ, store=proactive, abort=lambda: False,
                                   writers=writers.table(), existing=lambda n: []))
    return out, [plan["app"] for _, plan in writers.calls]


def both_dms():
    later = AHEAD + timedelta(days=1)                # another day: the two are not one event
    connect([slack(f"Can you come to the design meeting {WHEN}?", ago=900)],
            [whatsapp(f"Dinner at mine {later:%a %b} {later.day} at 7pm?", ago=300)])
    return sources.chat_items(NOW)


def needs_whatsapp():
    if acting.CHATS_WHATSAPP not in acting.ACTIONS:
        pytest.skip("a build without WhatsApp")


def test_a_yes_to_add_chats_adds_from_slack_and_never_from_whatsapp(tmp_path, gate):
    needs_whatsapp()
    gate("add", "add_more", "add_chats", "hold", "follow_up")     # every key there was before the split
    out, apps = real_step(tmp_path, both_dms())
    assert apps == ["Slack"]
    assert out["tap"] == []                                        # a chat never becomes a card
    assert acting.pending() == [acting.CHATS_WHATSAPP]             # asked again, for WhatsApp only


def test_a_yes_naming_the_whatsapp_key_adds_from_whatsapp(tmp_path, gate):
    needs_whatsapp()
    gate("add", "add_more", "add_chats", acting.CHATS_WHATSAPP)
    _out, apps = real_step(tmp_path, both_dms())
    assert sorted(apps) == ["Slack", "WhatsApp"]


def test_the_whatsapp_yes_alone_never_reaches_slack(tmp_path, gate):
    needs_whatsapp()
    gate("add", acting.CHATS_WHATSAPP)
    _out, apps = real_step(tmp_path, both_dms())
    assert apps == ["WhatsApp"]


def test_about_says_for_each_app_only_what_its_yes_covers(gate):
    needs_whatsapp()
    from service import harbor_about
    gate("add", "add_chats")
    full, short = harbor_about._auto_add_lines(reply=False, hold=False)
    assert "a Slack direct message, or a Slack message that @mentions you, in a chat you picked" in full
    assert "WhatsApp" not in full and "or a picked chat" in short
    gate("add", acting.CHATS_WHATSAPP)
    full, short = harbor_about._auto_add_lines(reply=False, hold=False)
    assert "a WhatsApp direct message in a chat you picked" in full
    assert "Slack" not in full and "@mentions" not in full and "or a picked chat" in short
    gate("add", "add_chats", acting.CHATS_WHATSAPP)
    full, _short = harbor_about._auto_add_lines(reply=False, hold=False)
    assert "a WhatsApp or Slack direct message, or a Slack message that @mentions you, in a chat you picked" in full
    gate("add")
    full, short = harbor_about._auto_add_lines(reply=False, hold=False)
    assert "Slack" not in full and "WhatsApp" not in full and "picked chat" not in short
    # "How much do you do on your own?": each app's line under its own label, the other not agreed yet.
    gate("add", "add_more", "add_chats", "hold", "follow_up")
    text = harbor_about.acting()
    assert f"- **Picked Slack chats**: {acting.ACTIONS['add_chats']}" in text
    assert "Picked WhatsApp chats**:" not in text
    assert "- **Not agreed yet**: picked WhatsApp chats." in text


# -- Ask: the same masking and own-source handling as Messages ---------------------------------

def test_a_view_chats_result_is_masked_for_a_cloud_model_like_a_text(monkeypatch):
    from service.safety import cloud_mask
    connect([slack("Call me at +1 555 010 0199 about the launch", sender="Jo Park")], None)
    out = view(query="launch")
    assert "Jo Park" in out
    monkeypatch.setattr(cloud_mask, "_names_cache", (0.0, ()))
    masker = cloud_mask.Masker()
    masker.seed_known_names()
    masked = masker.mask(out)
    assert "Jo Park" not in masked and "555 010 0199" not in masked
    assert masker.unmask(masked) == out


_MESSAGES_READS = {"view_messages", "summarize_messages"}
_MAIL_READS = {"view_emails", "summarize_emails"}
_CHANNEL_LESS = _MESSAGES_READS | _MAIL_READS | {"view_chats"}


@pytest.mark.parametrize("prompt,expected", [
    ("What did Jo say?", _CHANNEL_LESS),
    ("What did my boss say?", _CHANNEL_LESS),
    ("What did Jo write?", _CHANNEL_LESS),
    ("What did Jo send me?", _CHANNEL_LESS),
    ("What did my mom say yesterday?", _CHANNEL_LESS),
    ("what has my wife sent", _CHANNEL_LESS),
    ("What did I send yesterday?", _CHANNEL_LESS),
    # A named channel keeps only its own reads, as before.
    ("What did Jo text me?", _MESSAGES_READS),
    ("What did my mom text me?", _MESSAGES_READS),
    ("Did my boss message me?", _MESSAGES_READS),
    ("What messages did I send yesterday?", _MESSAGES_READS),
    ("What did Jo email me?", _MAIL_READS),
    ("Did Jo email me back?", _MAIL_READS),
    ("What emails did I send yesterday?", _MAIL_READS),
])
def test_a_history_question_that_names_no_channel_also_reads_the_picked_chats(prompt, expected):
    # Ask tells the model to check view_chats when the owner names no channel, but the
    # history guard kept only the Messages and Mail reads, so "What did Jo say?" could
    # never read the Slack DM Jo wrote in.
    from service.router.router import routing_guard_contract
    from service.tools.registry import REGISTRY
    connect([slack("The launch moved to Thursday")], None)
    registry.sync_tool_availability()
    for model_led in (False, True):
        forbidden, bindings = routing_guard_contract(prompt, model_led=model_led)
        assert set(REGISTRY) - forbidden == expected and not bindings, model_led


def test_with_no_chat_app_connected_a_history_question_keeps_messages_and_mail_only():
    from service.router.router import routing_guard_contract
    from service.tools.registry import REGISTRY
    registry.sync_tool_availability()
    for model_led in (False, True):
        forbidden, _ = routing_guard_contract("What did Jo say?", model_led=model_led)
        assert set(REGISTRY) - forbidden == _MESSAGES_READS | _MAIL_READS, model_led


@pytest.mark.parametrize("prompt", [
    "What did Jo say yesterday?", "What did Jo say this morning?", "what did jo park say today",
])
def test_a_dated_question_about_someone_in_a_picked_chat_reads_chats_not_the_web(prompt):
    # A time word made "What did Jo say yesterday?" look like news, and only a saved
    # contact proved otherwise, so a Slack coworker's words went to a web search.
    from service.router.router import routing_guard_contract
    from service.tools.registry import REGISTRY
    connect([slack("The launch moved to Thursday")], [whatsapp("ok")])
    registry.sync_tool_availability()
    for model_led in (False, True):
        forbidden, bindings = routing_guard_contract(prompt, model_led=model_led)
        assert set(REGISTRY) - forbidden == _CHANNEL_LESS and not bindings, model_led


@pytest.mark.parametrize("prompt,connected", [
    ("What did Jo say yesterday?", False),            # no chat app: an unknown name stays public
    ("What did Pat say yesterday?", True),            # Pat Ray's chat was found but never picked
    ("What did Trump say yesterday?", True),
    ("What did the senator say yesterday?", True),
])
def test_a_name_in_no_picked_chat_keeps_the_web_reading(prompt, connected):
    from service.router.router import routing_guard_contract
    from service.tools.registry import REGISTRY
    if connected:
        connect([slack("The launch moved to Thursday")], [whatsapp("ok")])
        registry.sync_tool_availability()
    for model_led in (False, True):
        forbidden, bindings = routing_guard_contract(prompt, model_led=model_led)
        assert set(REGISTRY) - forbidden == {"web_search"}, model_led
        assert bindings == {"web_search": {"query": prompt}}


CHAT_APP_DENIALS = [
    "What did Sam say about the trip? Don't check my WhatsApp.",
    "Summarize what the team said today without checking Discord",
    "Don't check my Slack, what did my boss say?",
    "Never read my Discord",
    "Avoid checking my slack and whatsapp",
    "What did Pat say about dinner, without reading my WhatsApp",
    "Don't check Slack.",
    "Tell Sam I'll be late and don't check Slack",
]


@pytest.mark.parametrize("prompt", CHAT_APP_DENIALS)
def test_a_chat_app_the_owner_excludes_is_not_read_and_messages_stay_open(prompt):
    # "Don't check my WhatsApp" was dropped as a policy clause yet forbade nothing, so
    # view_chats still read the app the owner had just excluded. It closes view_chats and
    # the aggregate and opaque reads around it, and leaves iMessage reads open.
    from service.router.router import _private_read_policy, routing_guard_contract
    assert "view_chats" in _private_read_policy(prompt)[1]
    for model_led in (False, True):
        forbidden, _ = routing_guard_contract(prompt, model_led=model_led)
        assert {"view_chats", "daily_brief", "get_recent_activity", "collect_task_evidence",
                "run_shell", "run_applescript", "http_request", "use_skill"} <= forbidden, model_led
        assert not {"view_messages", "summarize_messages"} & forbidden, model_led


@pytest.mark.parametrize("prompt", [
    "What needs my attention today? Don't check my Slack.",
    "What should I do tomorrow? Don't read my WhatsApp.",
    'What should I do tomorrow? My email says "project-alpha". Search the web for events. '
    "Do not read Discord.",
])
def test_a_priority_read_leaves_out_chats_the_owner_excluded(monkeypatch, prompt):
    # collect_task_evidence reads the picked chat apps with Messages and has no flag of its
    # own for them, so excluding a chat app also leaves Messages out of that one read.
    from unittest.mock import AsyncMock
    from service.router import router
    monkeypatch.setattr(router, "_semantic_core", AsyncMock(return_value=[]))
    decision = asyncio.run(router.route(prompt))
    args = decision.tool_argument_bindings["collect_task_evidence"]
    assert args["include_messages"] is False and args["include_email"] is True
    assert ("collect_task_evidence", args) in decision.direct_calls


@pytest.mark.parametrize("prompt,chats,messages", [
    ("What did Sam say? Don't check my messages.", True, True),
    ("What did Sam say? Don't read my messages or WhatsApp", True, True),
    ("What did my boss say? Don't check my email.", False, False),
    ("What did Jo say on Slack?", False, False),
    ("Text Sam: don't check Slack during the meeting", False, False),
    ("Send Sam a WhatsApp saying don't check Discord", False, False),
    ("Remind me to check Slack at 5", False, False),
    ("I never check Slack on weekends, what did Jo say?", False, False),
])
def test_other_source_rules_and_dictated_words_keep_their_chat_result(prompt, chats, messages):
    from service.router.router import routing_guard_contract
    for model_led in (False, True):
        forbidden, _ = routing_guard_contract(prompt, model_led=model_led)
        assert ("view_chats" in forbidden, "view_messages" in forbidden) == (chats, messages), model_led


def test_view_chats_is_an_own_source_read_only_while_a_chat_app_is_connected():
    from service.agent.loop import _ASK_OWN_SOURCE_READS
    from service.platforms import registry as platforms
    from service.tools.registry import tool_schemas
    assert "view_chats" in _ASK_OWN_SOURCE_READS
    platforms.sync_tool_availability()
    offered = {s["function"]["name"] for s in tool_schemas(list(_ASK_OWN_SOURCE_READS))}
    assert "view_chats" not in offered                 # nothing connected
    connect([slack("hello")], None)
    platforms.sync_tool_availability()
    offered = {s["function"]["name"] for s in tool_schemas(list(_ASK_OWN_SOURCE_READS))}
    assert "view_chats" in offered
