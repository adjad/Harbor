"""Picked WhatsApp/Slack/Discord chats on the Brief, the Day, Needs you and the
cross-app reads (service/assistant/chat_attention.py and its callers), and the
boundaries: unpicked chats never appear, redaction matches texts on and off this
Mac, nothing changes while no chat app is connected, and the act-for-me path
reads them only through sources.chat_items. Every name, id, link and message here is invented."""
from __future__ import annotations

import asyncio
import json
import shutil
import time
from zoneinfo import ZoneInfo
from datetime import datetime

import pytest

from tests.platform_test_home import require_isolated_harbor_home

# Refuses to run, before anything is created or deleted, unless Harbor's data
# folder is a temporary one (never the real ~/.moe).
require_isolated_harbor_home()

from service.assistant import brief, chat_attention, daily_workspace
from service.memory import identity
from service.paths import MOE_DIR
from service.platforms import registry, selection, store
from service.platforms.base import AdapterStatus, Channel
from service.platforms.slack import SlackAdapter
from service.platforms.store import ChatMessage
from service.platforms.whatsapp import WhatsAppAdapter
from service.tools import imessage_tools

NOW = time.time()
OWNER = "Robin Vale"
LINK = "https://example-team.slack.com/archives/C100/p1700000000000100"
WA_LINK = "whatsapp://send?phone=15550000001"


class Connected(SlackAdapter):
    def status(self) -> AdapterStatus:
        return AdapterStatus(connected=True, state="connected", account_label="Example Team")


class ConnectedWhatsApp(WhatsAppAdapter):
    def status(self) -> AdapterStatus:
        return AdapterStatus(connected=True, state="connected")


SLACK_CHANNELS = [Channel("C100", "#design", "channel", "T1", "Example Team"),
                  Channel("C200", "#random", "channel", "T1", "Example Team"),
                  Channel("D300", "Jo Park", "dm", "T1", "Example Team"),
                  Channel("D400", "Kim Ode", "dm", "T1", "Example Team")]


@pytest.fixture(autouse=True)
def clean_state(monkeypatch):
    shutil.rmtree(MOE_DIR / "platforms", ignore_errors=True)
    store._reset_for_tests()
    selection._reset_for_tests()
    registry.adapters()
    original = dict(registry._adapters)
    monkeypatch.setattr(identity, "user_name", lambda: OWNER)
    monkeypatch.setattr(identity, "_preferred_name", lambda: "")
    # Texts are out of the way: these tests are about the chat apps.
    monkeypatch.setattr(imessage_tools, "messages_sync_state", lambda: "ready")
    monkeypatch.setattr(imessage_tools, "recent_priority_message_rows", lambda **_: [])
    yield
    registry._adapters.clear()
    registry._adapters.update(original)
    store._reset_for_tests()
    selection._reset_for_tests()
    shutil.rmtree(MOE_DIR / "platforms", ignore_errors=True)


def msg(channel, text, *, ago=600, sender="Jo Park", direction="in", kind=None, mid=None, url="",
        platform="slack", label=None):
    labels = {c.id: (c.label, c.kind) for c in SLACK_CHANNELS}
    label_, kind_ = labels.get(channel, (label or channel, kind or "dm"))
    return ChatMessage(platform=platform, channel_id=channel, channel_label=label or label_,
                       channel_kind=kind or kind_, sender_id="U" + sender[:3], sender_name=sender,
                       direction=direction, timestamp=NOW - ago, text=text,
                       message_id=mid or f"{channel}:{NOW - ago:.6f}", url=url)


def connect_slack(records, picked=("C100", "D300", "D400")):
    registry._adapters["slack"] = Connected()
    selection.set_discovered("slack", SLACK_CHANNELS)
    selection.set_selected("slack", list(picked))
    store.replace("slack", records)


def contexts():
    return [item.context for item in chat_attention.items(NOW)]


# -- inclusion rules -------------------------------------------------------------

def test_dm_question_in_channel_chatter_out_mention_in():
    connect_slack([
        msg("D300", "Can you review the onboarding deck before Friday?", url=LINK),
        msg("C100", "Can someone check the build?", sender="Ari Moss", ago=500),
        msg("C100", "The new palette is live, looks great", sender="Ari Moss", ago=400),
        msg("C100", "@Robin could you sign off on the mockups?", sender="Lee Fox", ago=300),
    ])
    found = chat_attention.items(NOW)
    assert [(i.context, i.sender) for i in found] == [("Slack · #design", "Lee Fox"),
                                                       ("Slack · Jo Park", "Jo Park")]
    assert found[1].url == LINK and found[0].reason in {"direct_request", "mention"}


def test_broadcast_mentions_and_other_people_are_not_the_owner():
    connect_slack([
        msg("C100", "@here please review the release notes", sender="Ari Moss", ago=400),
        msg("C100", "@Sam please review the release notes", sender="Ari Moss", ago=300),
    ])
    assert contexts() == []


def test_thread_reply_to_the_owner_counts_other_threads_do_not():
    root = f"{NOW - 900:.6f}"
    thread_url = f"https://example-team.slack.com/archives/C100/p1?thread_ts={root}&cid=C100"
    other_url = "https://example-team.slack.com/archives/C100/p2?thread_ts=1600000000.000001&cid=C100"
    connect_slack([
        msg("C100", "Draft is up for comments", sender="You", direction="out", ago=900, mid=f"C100:{root}"),
        msg("C100", "Looks good, one question on the header", sender="Lee Fox", ago=300, url=thread_url),
        msg("C100", "Anyone tried the new linter?", sender="Ari Moss", ago=200, url=other_url),
    ])
    found = chat_attention.items(NOW)
    assert [(i.sender, i.reason) for i in found] == [("Lee Fox", "thread_reply")]


@pytest.mark.parametrize("chatter", [299, 450, 1200])
def test_a_busy_channel_never_pushes_an_unanswered_dm_out(chatter):
    dm = msg("D300", "Can you review the budget sheet before Friday?", ago=2 * 86400, url=LINK)
    noise = [msg("C100", f"Lunch spot idea number {n}", sender="Ari Moss", ago=80000 - n * 50)
             for n in range(chatter)]
    connect_slack([dm, *noise])
    assert [(i.context, i.reason) for i in chat_attention.items(NOW)] == [("Slack · Jo Park", "direct_request")]


def test_noise_and_sign_in_codes_never_listed():
    connect_slack([
        msg("D300", "Your verification code is 482913. It expires in 10 minutes.", ago=300),
        msg("D400", "50% off everything this weekend only! Shop now", sender="Kim Ode", ago=200),
    ])
    assert contexts() == []


def test_replied_chat_is_cleared_and_old_messages_age_out():
    connect_slack([
        msg("D300", "Can you send me the invoice?", ago=900),
        msg("D300", "Sent it a minute ago", sender="You", direction="out", ago=600),
        msg("D400", "Could you confirm the venue?", sender="Kim Ode", ago=8 * 86400),
    ])
    assert contexts() == []


def test_unpicked_chats_never_appear_anywhere():
    connect_slack([msg("C200", "@Robin can you review this?", sender="Ari Moss")], picked=("C100", "D300"))
    assert store.messages("slack") == []          # the store refused it
    # Even a record that slipped into the store is not read for an unpicked chat.
    store._store("slack").messages["slip"] = msg("C200", "@Robin can you review this?", sender="Ari Moss",
                                                 mid="slip")
    assert contexts() == []
    assert "#random" not in brief._messages_section(NOW)
    assert chat_attention.day_evidence(NOW)["records"] == []


# -- Brief -----------------------------------------------------------------------

def test_brief_lists_chats_labelled_by_app_and_chat():
    connect_slack([msg("D300", "Can you review the onboarding deck before Friday?"),
                   msg("C100", "@Robin could you sign off on the mockups?", sender="Lee Fox", ago=300)])
    section = brief._messages_section(NOW)
    assert "**Slack · Jo Park**" in section and "**Slack · #design**" in section
    assert "Lee Fox: “@Robin could you sign off on the mockups?”" in section
    assert "No important recent messages" not in section
    card = brief._messages_card(NOW)
    assert "Slack · #design" in card


def test_whatsapp_dm_label_and_link():
    registry._adapters["whatsapp"] = ConnectedWhatsApp()
    selection.set_discovered("whatsapp", [Channel("15550000001@s.whatsapp.net", "Jo", "dm")])
    selection.set_selected("whatsapp", ["15550000001@s.whatsapp.net"])
    store.replace("whatsapp", [msg("15550000001@s.whatsapp.net", "Are you free to call tonight?", sender="Jo",
                                   platform="whatsapp", label="Jo", kind="dm", url=WA_LINK, mid="wa-1")])
    found = chat_attention.items(NOW)
    assert [(i.context, i.url) for i in found] == [("WhatsApp · Jo", WA_LINK)]


# -- Day and Needs you -----------------------------------------------------------

ZONE = "UTC"


def _state(day, now=NOW):
    return dict(tasks=[], commitments=[], preferences=dict(start_minute=540, end_minute=1200, not_before=None),
                sources={s: dict(available=True, last_sync=now, snapshot_started_at=now,
                                 diagnostics=dict(coverage_start=now - 86400, coverage_end=now + 86400))
                         for s in ("calendar", "reminders")})


# 10:00 UTC on a fixed weekday, inside the 9:00-20:00 working day above, so a
# review block always has room. The wall clock made the day's plan empty after
# 20:00 UTC (12:00 Pacific) and the ranking checks fail every afternoon.
PLAN_NOW = datetime(2026, 3, 4, 10, 0, tzinfo=ZoneInfo(ZONE)).timestamp()


def test_day_and_needs_you_carry_the_chat_with_its_open_link():
    connect_slack([msg("D300", "Can you review the onboarding deck before Friday?", url=LINK),
                   msg("D300", "Also, did you see my note?", ago=500, url=LINK)])
    day = datetime.fromtimestamp(NOW, ZoneInfo(ZONE)).date().isoformat()
    evidence = {"chats": chat_attention.day_evidence(NOW)}
    workspace = daily_workspace.assess(day, ZONE, _state(day), evidence, now=NOW)
    chats = [i for i in workspace["attention"] if i["source"] == "chats"]
    assert len(chats) == 2 and all(i["url"] == LINK and i["app"] == "Slack" for i in chats)
    assert any(c["source"] == "chats" and c["ready"] for c in workspace["source_coverage"])
    needs = [i for i in workspace["needs_you"]["items"] if i["kind"] == "chat"]
    assert needs == [dict(needs[0], text="2 Slack messages from Jo Park", url=LINK)]
    assert len(needs[0]["fingerprint"]) == 24 and needs[0]["id"].startswith("chats:")


def _chat_and_mail_evidence(chats, emails, now=NOW):
    chat_records = [dict(id=f"chats:c{n}", title=f"Can you check item {n}?", quote=f"Can you check item {n}?",
                         reference=f"slack:C100:m{n}", received_ts=now - 600 - n, sender=f"Sam Lee{n}",
                         person=True, replied=False, app="Slack", chat="#proj7", url="",
                         review_reason="Needs you in Slack; review the original before choosing an action.")
                    for n in range(chats)]
    mail_records = [dict(id=f"email:e{n}", title=f"Budget question {n}", quote=f"Could you send the budget {n}?",
                         reference=f"mail:e{n}", received_ts=now - 3600 - n, sender=f"Dana Fox{n}",
                         person=True, replied=False, review_reason="A person wrote to you; review the reply.")
                    for n in range(emails)]
    return {"chats": dict(ready=True, records=chat_records), "email": dict(ready=True, records=mail_records)}


@pytest.mark.parametrize("chats", [8, 90])
def test_chats_rank_after_mail_in_the_day_and_needs_you(chats):
    day = datetime.fromtimestamp(PLAN_NOW, ZoneInfo(ZONE)).date().isoformat()
    workspace = daily_workspace.assess(day, ZONE, _state(day, PLAN_NOW), _chat_and_mail_evidence(chats, 5, PLAN_NOW),
                                       now=PLAN_NOW)
    sources = [i["source"] for i in workspace["attention"]]
    assert sources[:5] == ["email"] * 5 and set(sources[5:]) == {"chats"}
    assert [i["kind"] for i in workspace["needs_you"]["items"]][:4] == ["mail"] * 4
    # The review block's first members are the emails, not eight Slack messages.
    reviews = [b for b in workspace["proposed_plan"]["blocks"] if b.get("members")]
    assert len(reviews) == 1
    assert all(m["sender"].startswith("Dana Fox") for m in reviews[0]["members"][:5])


def test_day_has_no_chat_row_when_nothing_is_connected():
    assert chat_attention.platforms() == ()
    assert chat_attention.day_evidence(NOW) is None
    day = datetime.fromtimestamp(NOW, ZoneInfo(ZONE)).date().isoformat()
    workspace = daily_workspace.assess(day, ZONE, _state(day), {}, now=NOW)
    assert all(c["source"] != "chats" for c in workspace["source_coverage"])


def test_an_unsafe_link_is_never_offered():
    connect_slack([msg("D300", "Can you review this?", url="https://example.com/phish")])
    assert chat_attention.items(NOW)[0].url == ""
    assert chat_attention.safe_url("javascript:alert(1)") == ""
    assert chat_attention.safe_url("https://discord.com/channels/1/2/3") == "https://discord.com/channels/1/2/3"


# -- nothing connected -----------------------------------------------------------

def test_disconnected_or_unread_platforms_add_nothing(monkeypatch):
    # Picked chats with messages, but the app is not connected: nothing at all.
    selection.set_discovered("slack", SLACK_CHANNELS)
    selection.set_selected("slack", ["D300"])
    store.replace("slack", [msg("D300", "Can you review the onboarding deck?")])
    assert chat_attention.items(NOW) == []
    assert brief._messages_section(NOW) == "- No important recent messages requiring attention."
    assert brief._messages_card(NOW) == ""
    # Connected but not read in this launch: nothing either, and nobody waits.
    registry._adapters["slack"] = Connected()
    store._reset_for_tests()
    assert store.sync_state("slack") == "syncing"
    assert chat_attention.items(NOW) == []


def test_nothing_picked_never_asks_an_adapter(monkeypatch):
    called = []
    monkeypatch.setattr(registry, "status", lambda pid: called.append(pid) or AdapterStatus())
    assert chat_attention.platforms() == ()
    assert called == []


def test_recent_activity_task_evidence_and_coverage_include_connected_chats():
    from service.tools import recent_tools, search_coverage, task_evidence
    assert recent_tools._chat_rows(NOW - 3600) == []
    assert "Slack" not in search_coverage.search_coverage()
    connect_slack([msg("D300", "Lunch tomorrow? my pin is 4821", ago=300)])
    rows = recent_tools._chat_rows(NOW - 3600)
    assert [r["source"] for r in rows] == ["SLACK"] and rows[0]["line"].startswith("Jo Park — ")
    assert "Slack: only the chats you picked" in search_coverage.search_coverage()
    result = json.loads(asyncio.run(task_evidence.collect_task_evidence(
        include_calendar=False, include_reminders=False, include_email=False, include_notes=False)))
    assert [r["chat"] for r in result["sources"]["chats"]["records"]] == ["Jo Park"]


# -- privacy ---------------------------------------------------------------------

@pytest.mark.parametrize("on_device", [True, False])
def test_redaction_matches_texts_on_and_off_this_mac(monkeypatch, on_device):
    from service.proactive import sources
    monkeypatch.setattr(sources, "reading_on_device", lambda: on_device)
    body = "Can you log in for me? The password is hunter2-blue and code 739104"
    connect_slack([msg("D300", body)])
    found = chat_attention.items(NOW)
    expected = imessage_tools.filter_summary_message_rows([(NOW - 600, "Slack · Jo Park", f"Jo Park: {body}")])
    assert [i.text for i in found] == [row[2] for row in expected]
    assert "hunter2-blue" not in found[0].text and "739104" not in found[0].text


def test_sender_names_reach_cloud_masking():
    from service.safety import cloud_mask
    connect_slack([msg("D300", "Can you review the onboarding deck?")])
    chat_attention.items(NOW)
    assert "Jo Park" in cloud_mask._name_sources()


# -- never the act-for-me path ---------------------------------------------------

def test_chat_items_reach_acting_only_through_chat_items(monkeypatch):
    """collect() (triage, cards, follow-ups) never reads chats; auto-add takes a chat item
    only as sources.chat_items builds it (tests/test_chats_act_and_search.py)."""
    from service.proactive import autoadd, sources
    connect_slack([msg("D300", "Can you come to the review on Friday at 3 PM?", url=LINK)])
    assert chat_attention.items(NOW)        # it does need the owner...
    collected = sources.collect(now=NOW, tz=ZONE, sent=[], since=NOW - 3600)
    assert all(item.get("source") in {"mail", "messages", "notes"} for item in collected)
    assert not any("Jo Park" in json.dumps(item, default=str) for item in collected)
    # ...and a Day item about one is refused by auto-add: it was not built by chat_items.
    day = datetime.fromtimestamp(NOW, ZoneInfo(ZONE)).date().isoformat()
    workspace = daily_workspace.assess(day, ZONE, _state(day), {"chats": chat_attention.day_evidence(NOW)}, now=NOW)
    for item in workspace["attention"]:
        plan, why = autoadd.plan_for(item, {"sensitive": False}, now=NOW, tz=ZONE)
        assert plan is None and why in ("not mail, texts or picked chats", "not a picked chat")


def test_a_mention_by_the_owners_name_on_that_app_counts():
    # The owner's workspace name can differ from the Mac's: the adapter supplies it.
    class Named(Connected):
        def owner_names(self):
            return ["Ro Quill", "rq"]

    connect_slack([msg("C100", "@Ro Quill could you sign off on the mockups?", sender="Lee Fox", ago=300)])
    assert contexts() == []                      # not the Mac name, and no adapter name yet
    registry._adapters["slack"] = Named()
    assert contexts() == ["Slack · #design"]
