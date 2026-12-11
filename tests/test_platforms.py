"""Connected chat platforms (service/platforms): the store, the selection, the
local API's native-only rules, tokens never leaving the Keychain path, the
view_chats/send_chat tools and their safety classification, sync status, and
the delegate seam. Every name, id, token and message here is invented."""
from __future__ import annotations

import asyncio
import dataclasses
import logging
import os
import shutil
import stat
import subprocess
import time
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.platform_test_home import require_isolated_harbor_home

# Refuses to run, before anything is created or deleted, unless Harbor's data
# folder is a temporary one (never the real ~/.moe).
require_isolated_harbor_home()

from service import hostplatform
from service.paths import MOE_DIR
from service.platforms import api, credentials, registry, selection, store
from service.platforms.base import AdapterStatus, Channel, SendResult
from service.platforms.slack import SlackAdapter
from service.platforms.store import ChatMessage

# Invented credentials, built here from parts so that no token-shaped string
# sits in the source for a secret scanner (or a reader) to mistake for a real
# one. They only need the shapes the validators and the redaction check.
FAKE_SLACK_USER = "-".join(["xox" + "p", "1" * 10, "2" * 10, "3" * 10, "0f" * 16])
FAKE_SLACK_APP = "-".join(["xap" + "p", "1", "A0" + "FAKE" + "0001", "4" * 13, "f" * 64])
FAKE_DISCORD = ".".join(["MTIz" + "NDU2Nzg5MDEyMzQ1Njc4OQ", "G" + "abcde", "Q" * 38])

NOW = time.time()


class ConnectedSlack(SlackAdapter):
    """A Slack adapter that says it is connected and records what it sends."""

    def __init__(self, outcome: SendResult | None = None):
        self.sent: list[tuple[str, str]] = []
        self.outcome = outcome or SendResult("sent")
        self.token_seen = ""

    def status(self) -> AdapterStatus:
        return AdapterStatus(connected=True, state="connected", account_label="Example Team")

    async def connect(self) -> AdapterStatus:
        self.token_seen = await credentials.read_token_async("slack-user") or ""
        logging.getLogger("service.platforms").info("connected slack")
        return self.status()

    async def list_channels(self):
        return [Channel("C100", "#general", "channel", "T1", "Example Team"),
                Channel("C200", "#random", "channel", "T1", "Example Team"),
                Channel("D300", "Sam Rivera", "dm", "T1", "Example Team")]

    async def send(self, target: str, text: str) -> SendResult:
        self.sent.append((target, text))
        return self.outcome


@pytest.fixture(autouse=True)
def clean_state(monkeypatch):
    shutil.rmtree(MOE_DIR / "platforms", ignore_errors=True)
    store._reset_for_tests()
    selection._reset_for_tests()
    credentials.forget()
    # No test here asks the Keychain of the Mac it runs on whether a token is saved.
    # (tests/test_linux_platforms.py uses this fixture too, with a keyring of its own.)
    ask = credentials._security
    monkeypatch.setattr(credentials, "_security", lambda args: ask(args) if hostplatform.IS_LINUX else
                        subprocess.CompletedProcess(args, 44, b"", b""))
    # Kept and checked at the end: credentials.py takes an error here for "no token saved".
    started, start = [], subprocess.Popen.__init__

    def watched(self, args, *rest, **more):
        words = [args] if isinstance(args, (str, bytes, os.PathLike)) else list(args)
        if any(Path(os.fsdecode(word)).name == "security" for word in words[:1]):
            started.append(words[1:2])
            raise AssertionError("a test started the Keychain tool")
        return start(self, args, *rest, **more)
    monkeypatch.setattr(subprocess.Popen, "__init__", watched)
    registry.adapters()
    original = dict(registry._adapters)
    registry._reconnect_problems.clear()
    yield
    registry._reconnect_problems.clear()
    registry._adapters.clear()
    registry._adapters.update(original)
    store._reset_for_tests()
    selection._reset_for_tests()
    credentials.forget()
    shutil.rmtree(MOE_DIR / "platforms", ignore_errors=True)
    registry.sync_tool_availability()
    assert started == [], "this test asked the real Keychain"


def connect_fake(monkeypatch, outcome: SendResult | None = None) -> ConnectedSlack:
    fake = ConnectedSlack(outcome)
    registry._adapters["slack"] = fake
    selection.set_discovered("slack", asyncio.run(fake.list_channels()))
    return fake


def msg(channel="C100", mid="m1", text="lunch at noon?", ts=None, sender="Sam Rivera",
        direction="in", unread=None, label="#general") -> ChatMessage:
    return ChatMessage(platform="slack", channel_id=channel, channel_label=label,
                       channel_kind="channel", sender_id="U1", sender_name=sender,
                       direction=direction, timestamp=ts or NOW - 60, text=text,
                       message_id=mid, unread=unread)


def mode(path) -> int:
    return stat.S_IMODE(os.stat(path).st_mode)


# --- selection ----------------------------------------------------------------

def test_nothing_is_selected_by_default(monkeypatch):
    connect_fake(monkeypatch)
    assert selection.selected("slack") == frozenset()
    assert [c.id for c in selection.discovered("slack")] == ["C100", "C200", "D300"]
    assert mode(selection.PATH) == 0o600


def test_unknown_ids_are_never_selected(monkeypatch):
    connect_fake(monkeypatch)
    result = selection.set_selected("slack", ["C100", "C999"], revision_number=3)
    assert result["selected"] == ["C100"] and result["revision"] == 3


def test_a_picked_channel_that_disappears_is_kept_as_not_found_never_erased(monkeypatch):
    connect_fake(monkeypatch)
    selection.set_selected("slack", ["C100", "C200"])
    store.add(msg(channel="C200", mid="x"))
    gone = selection.set_discovered("slack", [Channel("C100", "#general")])
    # Picked and missing from a complete listing: kept, selected, with its messages.
    assert gone == ["C200"] and selection.missing("slack") == {"C200"}
    assert selection.selected("slack") == {"C100", "C200"}
    assert [m.message_id for m in store.messages("slack")] == ["x"]
    # The unpicked one that went is retired from the picker.
    assert {c.id for c in selection.discovered("slack")} == {"C100", "C200"}
    # Back again: no longer not found.
    selection.set_discovered("slack", [Channel("C100", "#general"), Channel("C200", "#random")])
    assert selection.missing("slack") == frozenset()
    # The owner removes it: then (and only then) it and its messages go.
    selection.set_discovered("slack", [Channel("C100", "#general")])
    selection.set_selected("slack", ["C100"])
    assert selection.missing("slack") == frozenset() and store.messages("slack") == []
    assert {c.id for c in selection.discovered("slack")} == {"C100"}


# --- store --------------------------------------------------------------------

def test_unselected_channels_are_never_stored(monkeypatch):
    connect_fake(monkeypatch)
    selection.set_selected("slack", ["C100"])
    assert store.add(msg(channel="C100", mid="a"))
    assert not store.add(msg(channel="C200", mid="b"))
    kept = store.replace("slack", [msg(channel="C200", mid="c").to_dict(),
                                   msg(channel="C100", mid="d").to_dict()])
    assert kept == 1
    assert [m.message_id for m in store.messages("slack")] == ["d"]
    on_disk = (store.ROOT / "slack" / "messages.json").read_text()
    assert '"c"' not in on_disk and "C200" not in on_disk
    assert mode(store.ROOT / "slack" / "messages.json") == 0o600


def test_deselecting_erases_stored_messages_on_disk_at_once(monkeypatch):
    connect_fake(monkeypatch)
    selection.set_selected("slack", ["C100", "C200"])
    store.replace("slack", [msg(channel="C100", mid="a"), msg(channel="C200", mid="b",
                                                                text="the gate code changed")])
    selection.set_selected("slack", ["C100"])
    assert [m.message_id for m in store.messages("slack")] == ["a"]
    assert "gate code" not in (store.ROOT / "slack" / "messages.json").read_text()
    # A restart reads back only what is selected.
    store._reset_for_tests()
    assert [m.message_id for m in store.messages("slack")] == ["a"]


def test_remove_forgets_deleted_messages_on_disk_at_once(monkeypatch):
    import json
    connect_fake(monkeypatch)
    selection.set_selected("slack", ["C100"])
    store.replace("slack", [msg(mid="a"), msg(mid="b", text="the door code is 4411")])
    assert store.remove("slack", ["b", "zzz"]) == 1
    assert store.remove("slack", "b") == 0 and store.remove("slack", []) == 0
    on_disk = json.loads((MOE_DIR / "platforms" / "slack" / "messages.json").read_text())
    assert [m["message_id"] for m in on_disk] == ["a"] and "4411" not in json.dumps(on_disk)
    assert store.sync_state("slack") == "ready"


def test_erase_removes_the_file(monkeypatch):
    connect_fake(monkeypatch)
    selection.set_selected("slack", ["C100"])
    store.replace("slack", [msg()])
    store.erase("slack")
    assert not (store.ROOT / "slack" / "messages.json").exists()
    assert store.messages("slack") == []


def test_store_is_bounded_by_count_and_age(monkeypatch):
    connect_fake(monkeypatch)
    selection.set_selected("slack", ["C100"])
    monkeypatch.setattr(store, "MAX_MESSAGES", 3)
    old = msg(mid="old", ts=NOW - (store.MAX_AGE_DAYS + 1) * 86400)
    assert not store.add(old)
    store.replace("slack", [msg(mid=f"m{i}", ts=NOW - 100 + i) for i in range(6)] + [old])
    assert [m.message_id for m in store.messages("slack")] == ["m3", "m4", "m5"]


def test_malformed_records_are_dropped():
    assert ChatMessage.from_dict({"platform": "slack", "channel_id": "C1"}) is None
    assert ChatMessage.from_dict({"platform": "teams", "channel_id": "C1", "message_id": "x",
                                  "timestamp": NOW}) is None
    record = ChatMessage.from_dict({"platform": "slack", "channel_id": "C1", "message_id": "x",
                                    "timestamp": NOW, "url": "javascript:alert(1)",
                                    "text": "x" * 10_000})
    assert record.url == "" and len(record.text) == store.MAX_TEXT_CHARS


def test_state_machine_matches_messages(monkeypatch):
    connect_fake(monkeypatch)
    selection.set_selected("slack", ["C100"])
    assert store.sync_state("slack") == "syncing"
    store.replace("slack", [msg()])
    assert store.sync_state("slack") == "ready"
    store.mark_unavailable("slack", "The network dropped.", "network")
    assert store.sync_state("slack") == "ready" and store.stale("slack")["stale"]
    assert store.messages("slack")
    store.mark_unavailable("slack", "The token was revoked.", "auth")
    assert store.sync_state("slack") == "unavailable"
    assert store.unavailable("slack") == ("The token was revoked.", "auth")


# --- API ----------------------------------------------------------------------

def client() -> TestClient:
    app = FastAPI()
    app.include_router(api.router)
    return TestClient(app)


def test_writes_are_native_only(monkeypatch):
    connect_fake(monkeypatch)
    c = client()
    body = {"selected": ["C100"]}
    assert c.post("/platforms/slack/channels", json=body,
                  headers={"Origin": "https://example.com"}).status_code == 403
    assert c.post("/platforms/slack/channels", content=b'{"selected": []}',
                  headers={"Content-Type": "text/plain"}).status_code == 415
    ok = c.post("/platforms/slack/channels", json={**body, "revision": 2})
    assert ok.status_code == 200
    assert ok.json()["selected"] == ["C100"] and ok.json()["current"] and ok.json()["revision"] == 2
    assert c.post("/platforms/nope/connect", json={}).status_code == 404


def test_a_late_selection_retry_never_undoes_a_newer_choice(monkeypatch):
    connect_fake(monkeypatch)
    c = client()
    store_chats = c.post("/platforms/slack/channels", json={"selected": ["C100", "C200"], "revision": 1_000})
    assert store_chats.json()["current"] and store_chats.json()["revision"] == 1_000
    newer = c.post("/platforms/slack/channels", json={"selected": ["C100"], "revision": 1_002})
    assert newer.json()["selected"] == ["C100"]
    store.add(msg(channel="C100", mid="kept"))
    # The older change, retried late, is ignored and answered with what is held now.
    late = c.post("/platforms/slack/channels", json={"selected": ["C200"], "revision": 1_001}).json()
    assert late["current"] is False and late["revision"] == 1_002 and late["selected"] == ["C100"]
    assert selection.selected("slack") == {"C100"} and selection.revision("slack") == 1_002
    assert [m.message_id for m in store.messages("slack")] == ["kept"]
    # The same revision sent again (a retry whose answer was lost) is harmless.
    again = c.post("/platforms/slack/channels", json={"selected": ["C100"], "revision": 1_002}).json()
    assert again["current"] is True and again["selected"] == ["C100"]


def test_a_new_pick_tells_the_adapter_which_chats_to_read_now(monkeypatch):
    fake = connect_fake(monkeypatch)
    told = []
    fake.on_selection_changed = lambda added: told.append(list(added))
    c = client()
    c.post("/platforms/slack/channels", json={"selected": ["C100"], "revision": 1})
    c.post("/platforms/slack/channels", json={"selected": ["C100", "D300"], "revision": 2})
    c.post("/platforms/slack/channels", json={"selected": ["D300"], "revision": 3})   # only removed
    c.post("/platforms/slack/channels", json={"selected": ["C200"], "revision": 2})   # a late retry
    assert told == [["C100"], ["D300"]]

    def broken(_added):
        raise RuntimeError("adapter trouble")
    fake.on_selection_changed = broken            # advisory: never fails the pick
    reply = c.post("/platforms/slack/channels", json={"selected": ["C100", "D300"], "revision": 4})
    assert reply.status_code == 200 and reply.json()["selected"] == ["C100", "D300"]


def test_the_app_adopts_the_service_revision_instead_of_retrying_forever():
    # The app side is checked by tests/PlatformSelectionSyncChecks.swift (Simulation QA
    # native/platform-selection-contract); here, that the model uses it and is registered.
    model = _swift("PlatformsModel.swift")
    deliver = model[model.index("private func deliver"):]
    assert "PlatformSelectionSync.outcome(reply: reply, sent: revision, resent: resent)" in deliver
    for case in (".retry", ".confirmed(", ".resend(", ".adopt("):
        assert case in deliver, case
    assert "PlatformSelectionSync.nextRevision(after:" in model
    runner = (APP_SOURCES.parents[2] / "scripts" / "run_simulation_qa.py").read_text()
    assert '"native/platform-selection-contract": "native/platform-selection-compile"' in runner
    assert "tests/PlatformSelectionSyncChecks.swift" in runner


@pytest.mark.parametrize("body", [
    {"token": "anything-at-all-here"},
    {"selected": [], "note": FAKE_SLACK_USER},
    {"selected": [FAKE_DISCORD]},
    {"selected": [], "slack_app": FAKE_SLACK_APP},
])
def test_a_token_is_refused_and_never_echoed(monkeypatch, body):
    connect_fake(monkeypatch)
    reply = client().post("/platforms/slack/channels", json=body)
    assert reply.status_code == 400
    for token in (FAKE_SLACK_USER, FAKE_DISCORD, FAKE_SLACK_APP):
        assert token not in reply.text


def test_tokens_never_appear_in_responses_or_logs(monkeypatch, caplog):
    fake = connect_fake(monkeypatch)

    class Done:
        returncode, stderr = 0, b""
        stdout = (FAKE_SLACK_USER + "\n").encode()
    monkeypatch.setattr(credentials, "_security", lambda args: Done())
    caplog.set_level(logging.DEBUG)
    c = client()
    connected = c.post("/platforms/slack/connect", json={})
    listing = c.get("/platforms")
    assert fake.token_seen == FAKE_SLACK_USER            # the adapter did get it from the Keychain
    for reply in (connected, listing):
        assert reply.status_code == 200
        assert FAKE_SLACK_USER not in reply.text
    slack = next(p for p in listing.json()["platforms"] if p["id"] == "slack")
    assert slack["credentials"]["slack-user"] is True     # a yes/no, never the value
    assert FAKE_SLACK_USER not in caplog.text


def test_disconnect_erases_messages_selection_and_keychain(monkeypatch):
    connect_fake(monkeypatch)
    selection.set_selected("slack", ["C100"])
    store.replace("slack", [msg()])
    deleted = []
    monkeypatch.setattr(credentials, "delete", lambda account: deleted.append(account) or True)
    reply = client().post("/platforms/slack/disconnect", json={})
    assert reply.status_code == 200
    assert store.messages("slack") == [] and selection.discovered("slack") == []
    assert sorted(deleted) == ["slack-app", "slack-bot", "slack-user"]


def test_native_sync_only_for_native_readers_and_only_when_connected(monkeypatch):
    c = client()
    assert c.post("/platforms/slack/sync", json={"records": []}).status_code == 409
    # The stub WhatsApp adapter is not connected: nothing is kept.
    record = {"platform": "whatsapp", "channel_id": "chat-1", "message_id": "w1",
              "timestamp": NOW, "text": "see you there"}
    reply = c.post("/platforms/whatsapp/sync", json={"records": [record],
                                                     "channels": [{"id": "chat-1", "label": "Sam"}]})
    assert reply.json() == {"ok": True, "connected": False, "stored": 0}
    assert selection.discovered("whatsapp") == []


def test_native_sync_keeps_selected_chats_only(monkeypatch):
    from service.platforms.whatsapp import WhatsAppAdapter

    class On(WhatsAppAdapter):
        def status(self):
            return AdapterStatus(connected=True, state="connected")
    registry._adapters["whatsapp"] = On()
    c = client()
    channels = [{"id": "chat-1", "label": "Sam", "kind": "dm"},
                {"id": "chat-2", "label": "Book club", "kind": "group"}]
    records = [{"platform": "whatsapp", "channel_id": cid, "message_id": f"w{cid}",
                "timestamp": NOW, "text": "hello"} for cid in ("chat-1", "chat-2")]
    first = c.post("/platforms/whatsapp/sync", json={"records": records, "channels": channels})
    assert first.json()["stored"] == 0                     # nothing picked yet
    selection.set_selected("whatsapp", ["chat-2"])
    second = c.post("/platforms/whatsapp/sync", json={"records": records, "channels": channels})
    assert second.json()["stored"] == 1
    assert [m.channel_id for m in store.messages("whatsapp")] == ["chat-2"]
    failed = c.post("/platforms/whatsapp/sync", json={
        "diagnostics": {"available": False, "reason": "Harbor needs Full Disk Access.",
                        "reason_kind": "full_disk_access"}})
    assert failed.status_code == 200
    assert store.sync_state("whatsapp") == "unavailable"


def test_native_sync_hands_flat_diagnostics_to_an_adapter_that_asks(monkeypatch):
    from service.platforms.whatsapp import WhatsAppAdapter
    seen = []

    class On(WhatsAppAdapter):
        def status(self):
            return AdapterStatus(connected=True, state="connected")

        def note_diagnostics(self, diagnostics):
            seen.append(diagnostics)
            super().note_diagnostics(diagnostics)
    adapter = On()
    registry._adapters["whatsapp"] = adapter
    c = client()
    body = {"diagnostics": {"installed": True, "accessibility": False, "reason": "x" * 5000,
                            "nested": {"accessibility": True}, "list": [1], "count": 3}}
    assert c.post("/platforms/whatsapp/sync", json=body).status_code == 200
    assert seen == [{"installed": True, "accessibility": False, "count": 3}]
    assert adapter._accessibility is False

    class Broken(On):
        def note_diagnostics(self, diagnostics):
            raise RuntimeError("synthetic")
    registry._adapters["whatsapp"] = Broken()
    assert c.post("/platforms/whatsapp/sync", json=body).json()["ok"] is True


# --- redaction ----------------------------------------------------------------

@pytest.mark.parametrize("token", [FAKE_SLACK_USER, FAKE_SLACK_APP, FAKE_DISCORD,
                                   "xoxb-" + "9" * 12 + "-" + "8" * 12 + "-" + "Z" * 24])
def test_platform_tokens_are_redacted(token):
    from service.safety.redaction import PLACEHOLDER, scrub
    cleaned, count = scrub(f"here it is: {token} thanks")
    assert token not in cleaned and PLACEHOLDER in cleaned and count == 1


@pytest.mark.parametrize("text", ["see commit 3e100abb3e100abb3e100abb3e100abb3e100abb",
                                  "version 1.2.3 of the app", "Meet at Main.Street.Cafe tomorrow"])
def test_ordinary_text_is_not_redacted(text):
    from service.safety.redaction import scrub
    assert scrub(text) == (text, 0)


# --- tools and safety -----------------------------------------------------------

def test_tools_are_registered_hidden_until_a_platform_connects(monkeypatch):
    import service.tools  # noqa: F401
    from service.tools.registry import REGISTRY, is_tool_routable
    assert REGISTRY["view_chats"].category == "chats_read"
    assert REGISTRY["send_chat"].category == "chats_send"
    registry.sync_tool_availability()
    assert not is_tool_routable("view_chats") and not is_tool_routable("send_chat")
    connect_fake(monkeypatch)
    registry.sync_tool_availability()
    assert is_tool_routable("view_chats") and is_tool_routable("send_chat")


def test_send_always_confirms_and_is_never_grantable(monkeypatch):
    from service.safety import grants, policy
    from service.safety.policy import ALWAYS_CONFIRM_CATEGORIES, Tier, decide
    assert "chats_send" in ALWAYS_CONFIRM_CATEGORIES
    monkeypatch.setattr(policy, "full_access", lambda: True)
    decision = decide("chats_send", {"app": "slack", "to": "#general", "text": "hi"}, tool="send_chat")
    assert decision.tier == Tier.CONFIRM
    assert "send_chat" in grants._NEVER_GRANTABLE
    from service.safety.intent_guard import _IMMEDIATE_SENDS, _SEND_CATEGORIES
    assert "chats_send" in _SEND_CATEGORIES and "send_chat" in _IMMEDIATE_SENDS


def test_read_content_is_untrusted_and_personal():
    from service.model_only import PERSONAL_SOURCE_CATEGORIES
    from service.router.model_led import OFFERED_SEND_CATEGORIES, READ_CATEGORIES
    from service.safety.policy import UNTRUSTED_CONTENT_CATEGORIES, turn_reads_untrusted
    assert "chats_read" in UNTRUSTED_CONTENT_CATEGORIES
    assert turn_reads_untrusted("view_chats", "chats_read", {"app": "slack"})
    assert "chats_read" in READ_CATEGORIES and "chats_read" in PERSONAL_SOURCE_CATEGORIES
    assert "chats_send" not in OFFERED_SEND_CATEGORIES


def test_send_chat_is_in_every_outbound_truthfulness_list():
    from service.agent import loop
    from service.assistant import outbox  # noqa: F401
    from service.tools import action_tools, registry as tools
    assert "send_chat" in tools._NOT_SENT_TOOLS and tools._TOOL_EFFECTS["send_chat"] == "sent"
    assert "chats_send" in tools._MUTATING_CATEGORIES
    assert {"send_chat"} <= loop._EFFECT_TOOLS & loop._TERMINAL_OUTBOUND_DENIALS & loop._ASK_SEND_TOOLS
    assert "send_chat" in action_tools._OUTBOUND_PREVIEW_TOOLS
    tools._OutboundUnknownResult("x", operation="send_chat", action_id="a1")


def run_send(**kwargs):
    import service.tools  # noqa: F401
    from service.tools.registry import REGISTRY
    return asyncio.run(REGISTRY["send_chat"].func(**kwargs))


def test_send_chat_reports_a_confirmed_send(monkeypatch):
    from service.tools.registry import classify_tool_outcome, not_sent_receipt, REGISTRY
    fake = connect_fake(monkeypatch)
    selection.set_selected("slack", ["C100"])
    result = run_send(app="slack", to="#general", text="Build is green.")
    assert fake.sent == [("C100", "Build is green.")]
    assert result == "Sent to #general on Slack."
    assert classify_tool_outcome("send_chat", result).status == "succeeded"
    assert not not_sent_receipt(REGISTRY["send_chat"], result)


def test_send_chat_never_reaches_an_unpicked_chat(monkeypatch):
    from service.tools.registry import REGISTRY, classify_tool_outcome, not_sent_receipt
    fake = connect_fake(monkeypatch)
    selection.set_selected("slack", ["C100"])
    result = run_send(app="slack", to="#random", text="hello")
    assert fake.sent == []
    assert not_sent_receipt(REGISTRY["send_chat"], result)
    assert classify_tool_outcome("send_chat", result).status == "failed"


def test_send_chat_not_sent_and_unknown_outcomes(monkeypatch):
    from service.tools.registry import _OutboundUnknownResult, REGISTRY, classify_tool_outcome, not_sent_receipt
    connect_fake(monkeypatch, SendResult("not_sent", "channel archived", dispatch_started=False))
    selection.set_selected("slack", ["C100"])
    refused = run_send(app="slack", to="#general", text="hello")
    assert not_sent_receipt(REGISTRY["send_chat"], refused)
    connect_fake(monkeypatch, SendResult("not_sent", "timeout", dispatch_started=True))
    selection.set_selected("slack", ["C100"])
    unclear = run_send(app="slack", to="#general", text="hello")
    assert type(unclear) is _OutboundUnknownResult
    assert classify_tool_outcome("send_chat", unclear).status == "unknown"
    connect_fake(monkeypatch, SendResult("handed_over"))
    selection.set_selected("slack", ["C100"])
    handed = run_send(app="slack", to="#general", text="hello")
    assert handed.startswith("Handed to Slack for #general.")
    assert classify_tool_outcome("send_chat", handed).status == "succeeded"


def test_a_platform_refusal_is_proof_only_from_an_api_adapter_and_only_when_flagged(monkeypatch):
    from service.tools.registry import (_OutboundUnknownResult, REGISTRY, classify_tool_outcome,
                                        not_sent_receipt)
    refused = SendResult("not_sent", "missing_scope " + FAKE_SLACK_USER, refused_by_platform=True,
                         extra={"slack_error": "missing_scope"})
    connect_fake(monkeypatch, refused)
    selection.set_selected("slack", ["C100"])
    result = run_send(app="slack", to="#general", text="hello")
    assert not_sent_receipt(REGISTRY["send_chat"], result)
    assert classify_tool_outcome("send_chat", result).status == "failed"
    assert "Slack refused it: missing_scope" in result and FAKE_SLACK_USER not in result
    # Without the flag, or not "not_sent", it stays unknown.
    for outcome in (SendResult("not_sent", "timeout"),
                    SendResult("unknown", "x", refused_by_platform=True),
                    SendResult("handed_over", refused_by_platform=True)):
        connect_fake(monkeypatch, outcome)
        selection.set_selected("slack", ["C100"])
        unclear = run_send(app="slack", to="#general", text="hello")
        assert not not_sent_receipt(REGISTRY["send_chat"], unclear)
        assert classify_tool_outcome("send_chat", unclear).status in {"unknown", "succeeded"}
    # A native reader's result never uses it: the app reports through outbox.py.
    fake = connect_fake(monkeypatch, refused)
    fake.capabilities = type(fake.capabilities)(can_read=True, can_send=True, native_reader=True)
    selection.set_selected("slack", ["C100"])
    native = run_send(app="slack", to="#general", text="hello")
    assert type(native) is _OutboundUnknownResult


def test_send_chat_when_nothing_is_connected_sends_nothing():
    from service.tools.registry import REGISTRY, not_sent_receipt
    result = run_send(app="discord", to="#general", text="hello")
    assert not_sent_receipt(REGISTRY["send_chat"], result)


def test_the_card_shows_app_recipient_and_text(monkeypatch):
    from service.tools.action_tools import confirm_preview, outbound_content_problem
    connect_fake(monkeypatch)
    selection.set_selected("slack", ["C100"])
    args, problem = prepare({"app": "slack", "to": "general", "text": "On my way"})
    assert problem is None
    preview = confirm_preview("send_chat", args)
    # The card names exactly the bound chat, as the adapter describes it.
    assert preview == "App: Slack\nTo: Slack channel #general in Example Team\n\nOn my way"
    assert outbound_content_problem("send_chat", {"text": "Hi [Your Name]"})


# --- the approved chat is the one that gets the message ---------------------------

def prepare(args):
    import service.tools  # noqa: F401
    from service.tools.action_tools import prepare_send_recipient
    from service.tools.registry import REGISTRY
    return prepare_send_recipient(REGISTRY["send_chat"], args)


def approved_send(args):
    """The send as the agent loop runs it after the person taps Send on the card."""
    from service.tools.action_tools import human_reviewed_content
    from service.tools.registry import REGISTRY, run_tool
    registry.sync_tool_availability()

    async def go():
        with human_reviewed_content():
            return await run_tool(REGISTRY["send_chat"], args)
    return asyncio.run(go())


def test_the_card_binds_the_chat_and_drops_a_forged_binding(monkeypatch):
    from service.tools.registry import REGISTRY, is_host_bound
    connect_fake(monkeypatch)
    selection.set_selected("slack", ["C100", "C200"])
    args, problem = prepare({"app": "slack", "to": "#general", "text": "hi", "resolved_to": "C200"})
    assert problem is None and args["resolved_to"] == "C100" and is_host_bound(args["resolved_to"])
    assert "resolved_to" not in REGISTRY["send_chat"].parameters["properties"]


def test_a_name_matching_no_picked_chat_never_becomes_a_card(monkeypatch):
    from service.tools.registry import REGISTRY, not_sent_receipt
    connect_fake(monkeypatch)
    selection.set_selected("slack", ["C100"])
    args, problem = prepare({"app": "slack", "to": "#random", "text": "hi"})
    assert problem and not_sent_receipt(REGISTRY["send_chat"], problem)
    assert "resolved_to" not in args


def test_the_approved_send_goes_to_the_bound_chat_without_matching_again(monkeypatch):
    fake = connect_fake(monkeypatch)
    selection.set_selected("slack", ["C100", "C200"])
    args, _ = prepare({"app": "slack", "to": "#general", "text": "Build is green."})

    def moved(to):  # after the card, the name would now match another chat
        return ("C200", "#random")
    monkeypatch.setattr(fake, "resolve_target", moved)
    result = approved_send(args)
    assert fake.sent == [("C100", "Build is green.")]
    assert result == "Sent to Slack channel #general in Example Team."


def test_a_bound_chat_that_is_gone_or_unpicked_is_a_proven_not_sent(monkeypatch):
    from service.tools.registry import REGISTRY, classify_tool_outcome, not_sent_receipt
    fake = connect_fake(monkeypatch)
    selection.set_selected("slack", ["C100", "C200"])
    args, _ = prepare({"app": "slack", "to": "#general", "text": "hello"})
    selection.set_selected("slack", ["C200"])  # unpicked between card and tap
    result = approved_send(args)
    assert fake.sent == [] and not_sent_receipt(REGISTRY["send_chat"], result)
    assert classify_tool_outcome("send_chat", result).status == "failed"
    selection.set_selected("slack", ["C100", "C200"])
    args, _ = prepare({"app": "slack", "to": "#general", "text": "hello"})
    selection.set_discovered("slack", [Channel("C200", "#random")])  # the chat is gone
    assert not_sent_receipt(REGISTRY["send_chat"], approved_send(args)) and fake.sent == []


def test_a_forged_or_missing_binding_never_picks_a_chat_after_a_card(monkeypatch):
    from service.tools.registry import REGISTRY, not_sent_receipt
    fake = connect_fake(monkeypatch)
    selection.set_selected("slack", ["C100", "C200"])
    # A plain string from a model or stored step is refused at dispatch...
    forged = approved_send({"app": "slack", "to": "#general", "text": "hi", "resolved_to": "C200"})
    assert fake.sent == [] and "unexpected argument" in str(forged)
    # ...and a reviewed send that carries no binding sends nothing.
    unbound = approved_send({"app": "slack", "to": "#general", "text": "hi"})
    assert fake.sent == [] and not_sent_receipt(REGISTRY["send_chat"], unbound)


def test_view_chats_reads_selected_chats_with_secrets_masked(monkeypatch):
    import service.tools  # noqa: F401
    from service.tools.registry import REGISTRY
    connect_fake(monkeypatch)
    selection.set_selected("slack", ["C100", "C200"])
    store.replace("slack", [
        msg(mid="a", text=f"the deploy key is {FAKE_SLACK_USER}"),
        msg(mid="b", channel="C200", label="#random", text="pizza friday?", ts=NOW - 30),
    ])
    out = asyncio.run(REGISTRY["view_chats"].func(app="slack"))
    assert "pizza friday?" in out and "Sam Rivera" in out
    assert FAKE_SLACK_USER not in out
    one = asyncio.run(REGISTRY["view_chats"].func(app="slack", channel="random"))
    assert "pizza" in one and "deploy key" not in one
    none = asyncio.run(REGISTRY["view_chats"].func(app="slack", query="tacos"))
    assert none.startswith("No Slack messages matching")


def test_view_chats_says_what_is_missing():
    import service.tools  # noqa: F401
    from service.tools.registry import REGISTRY
    out = asyncio.run(REGISTRY["view_chats"].func(app="discord"))
    assert "isn't connected" in out
    assert "Unknown app" in asyncio.run(REGISTRY["view_chats"].func(app="teams"))


# --- sync status ----------------------------------------------------------------

def test_platform_sources_show_only_when_connected_and_never_block_the_daily_summary(monkeypatch):
    from service.assistant import sync_status
    assert set(sync_status.PLATFORM_SOURCE_IDS).isdisjoint(sync_status.DAILY_SOURCE_IDS)
    assert "slack" not in sync_status.shown_source_ids()
    connect_fake(monkeypatch)
    assert "slack" in sync_status.shown_source_ids()
    row = sync_status.source_status("slack")
    assert row["label"] == "Slack" and row["state"] == "syncing"
    assert sync_status.source_status("discord")["state"] == "disabled"


# --- delegate seam --------------------------------------------------------------

def test_delegate_is_off_by_default_and_posts_nothing():
    # Off until the owner turns it on (tests/test_delegate.py covers the rest).
    from service import delegate
    request = delegate.DelegateRequest(platform="slack", workspace_id="T1", channel_id="C100",
                                       asker_id="U9", asker_name="Alex Kim",
                                       text="is she free thursday?", private_possible=True)
    assert asyncio.run(delegate.handle(request)) is None
    assert asyncio.run(delegate.handle(delegate.DelegateRequest(
        "discord", "G1", "C1", "U2", "Jo", "free friday?"))) is None
    assert asyncio.run(delegate.handle("not a request")) is None


# --- the app side (source checks; Swift is compiled by the native contracts) -----

APP_SOURCES = __import__("pathlib").Path(__file__).resolve().parents[1] / "app" / "Sources" / "HarborApp"


def _swift(name: str) -> str:
    return (APP_SOURCES / name).read_text()


def test_app_keeps_tokens_in_the_keychain_and_off_the_local_api():
    keychain = _swift("PlatformCredentialStore.swift")
    assert f'static let service = "{credentials.SERVICE}"' in keychain
    for account in credentials.ACCOUNTS:
        assert f'"{account}"' in keychain
    assert "kSecAttrSynchronizable as String] = false" in keychain
    model = _swift("PlatformsModel.swift")
    # Every body the model posts is one of these; none carries a token.
    bodies = [line for line in model.splitlines() if "body:" in line and "request(" in line]
    assert bodies and all("token" not in line.lower() for line in bodies), bodies
    assert "PlatformCredentialStore.save(token" in model
    assert "NSLog" not in model and "print(" not in model
    view = _swift("NotchSettings/NotchSettingsApps.swift")
    assert "secure: true" in view and "NSLog" not in view


def test_disconnect_and_erase_is_asked_in_place_and_removes_keychain_items_first():
    view = _swift("NotchSettings/NotchSettingsApps.swift")
    assert "NotchSettingsChrome.confirm(" in view and "destructive: true" in view
    model = _swift("PlatformsModel.swift")
    body = model[model.index("func disconnectAndErase"):]
    assert body.index("PlatformCredentialStore.remove") < body.index('"platforms/\\(id)/disconnect"')


def test_source_check_whatsapp_hooks_and_the_order_of_checks_before_return():
    """Source check only: greps the Swift for the hooks and for the ORDER of the
    checks before Return, which can't run without WhatsApp. What can run (which
    chat a stored row went to, the header match, the deadline) is exercised by
    tests/WhatsAppReaderRegression.swift in the native/whatsapp-reader gate."""
    overlay = _swift("OverlayModel.swift")
    assert '"send_whatsapp"' in overlay[overlay.index("static let outboundActionTypes"):][:400]
    assert 'case "send_whatsapp":' in overlay and "WhatsAppSender.send(" in overlay
    delegate = _swift("AppDelegate.swift")
    readers = delegate[delegate.index("private func startNativeSourceReaders"):][:1500]
    assert "whatsAppReader = WhatsAppReader()" in readers and "whatsAppReader?.start()" in readers
    assert 'if sources.contains("whatsapp") { self.whatsAppReader?.sync() }' in delegate

    sender = _swift("WhatsAppSender.swift")
    run = sender[sender.index("private static func run("):sender.index("// MARK: Accessibility")]
    # Groups and number-less chats are refused before WhatsApp is opened.
    assert 'guard id.hasSuffix(suffix) else { return nil }' in sender and '"@s.whatsapp.net"' in sender
    assert run.index("phone(fromChatID: to)") < run.index("NSWorkspace.shared.open(")
    # Return is pressed once, only after the exact text was seen in WhatsApp's field,
    # with no matching draft there before the link, WhatsApp in front, that field
    # focused, and its value still exactly the text, all checked right before the key.
    assert run.count("pressReturn(") == 1
    press = run.index("pressReturn(")
    assert run.index("findCompose(") < run.index("NSWorkspace.shared.open(")
    assert run.index("waitForCompose(pid: pid, text: body") < run.index("guard !draftAlreadyThere") < press
    last_check = run.rindex("guard deadline.canPress(),", 0, press)
    final = run[last_check:press]
    assert "NSWorkspace.shared.frontmostApplication?.processIdentifier == pid" in final
    assert "isFocused(field, pid: pid)" in final and "value(of: field)" in final and "== body" in final
    # The open conversation's header must name the bound chat before the key.
    header = run.index("conversationHeaderTexts(pid: pid, field: field)")
    assert run.index("waitForCompose(") < header < run.index("headerMatches(header, name: name, phone: phone)") < press
    # Every wait is cut to the one deadline.
    assert "let deadline = Deadline()" in run[:run.index("NSWorkspace.shared.open(")]
    assert "min(15, deadline.untilPressBy())" in run and "min(10, deadline.untilPressBy())" in run
    assert "postToPid(pid)" in sender and ".post(tap:" not in sender
    # "sent" only after WhatsApp's own store shows the outgoing row; "delivered" never.
    assert run.count('"delivery": "sent"') == 1
    assert run.index("WhatsAppStore.awaitSent(") < run.index('"delivery": "sent"')
    assert "case .found(let status):" in run[:run.index('"delivery": "sent"')]
    # A row in another chat is reported as the wrong chat, never "handed over".
    wrong = run[run.index("case .wrongChat(let jid, let other):"):]
    assert wrong.index('"delivery": "wrong_chat"') < wrong.index("case .absent, .unreadable:")
    assert '"delivered"' not in sender
    from service.platforms.whatsapp import WhatsAppAdapter
    assert WhatsAppAdapter.result_of({"ok": True, "delivery": "delivered"}).status == "unknown"


def test_a_saved_token_can_be_connected_again_from_settings():
    """A failed connect or start-up reconnect leaves the token saved and the platform not
    connected, and the service's text says to connect again. Settings offers Connect for
    that saved token, so nobody has to reset and re-paste it or restart Harbor."""
    view = _swift("NotchSettings/NotchSettingsApps.swift")
    status = view[view.index("private func statusRow("):view.index("/// One token: typed into a secure field")]
    assert "await apps.connect(platform.id)" in status
    assert 'accessibilityLabel("Connect \\(platform.label)")' in status
    assert ".disabled(apps.busy.contains(platform.id))" in status
    ready = view[view.index("static func canConnectSaved("):]
    ready = ready[:ready.index("\n    }\n")]
    assert '!platform.connected, platform.setupKind != "full_disk_access"' in ready
    assert "let required = platform.fields.filter { !$0.optional }" in ready
    assert "!required.isEmpty" in ready
    assert "required.allSatisfy { platform.saved[$0.account] ?? false }" in ready
    assert "Self.canConnectSaved(platform)" in status


def test_apps_section_is_in_the_switcher_with_a_slot_for_the_delegate_card():
    text = _swift("QuickSettingsText.swift")
    assert "case .apps: return \"Apps\"" in text
    view = _swift("NotchSettings/NotchSettingsApps.swift")
    assert "NotchAppsDelegateSlot(apps: apps, refreshes: refreshes)" in view
    assert "struct NotchAppsDelegateSlot: View" in _swift("NotchSettings/NotchAppsDelegateSlot.swift")


# --- send_whatsapp results from the app follow send_message's proof rules ---------

class _AppSink:
    """Stands in for the event hub: answers each send_whatsapp with `reply`."""
    has_subscribers = True

    def __init__(self, reply):
        self.reply, self.events = reply, []

    async def publish(self, event, **metadata):
        from service.assistant import outbox
        self.events.append(dict(event))
        assert outbox.complete(event["action_id"], dict(self.reply))
        return event


@pytest.mark.parametrize("operation", ["send_message", "send_whatsapp"])
def test_the_apps_own_not_sent_claim_is_unknown_and_only_a_pre_dispatch_refusal_is_proof(
        monkeypatch, operation):
    from service.assistant import outbox
    # What WhatsAppSender's stub posts: the app's word alone cannot prove no send.
    stub = {"ok": False, "error": "WhatsApp sending isn't available in this build yet.",
            "status": "not_attempted", "dispatch_started": False}
    monkeypatch.setattr(outbox, "hub", _AppSink(stub))
    result = asyncio.run(outbox.request(operation, {"to": "Sam Rivera", "text": "hi"}, timeout=1))
    assert result["status"] == "unknown" and result["dispatch_started"] is True
    # The one native proof: macOS refused the app's first request (no "status" key).
    monkeypatch.setattr(outbox, "hub", _AppSink({"ok": False, "error": "x", "refusal": "automation_denied"}))
    refused = asyncio.run(outbox.request(operation, {"to": "Sam Rivera", "text": "hi"}, timeout=1))
    assert refused["status"] == "not_attempted" and refused["dispatch_started"] is False
    assert not outbox._pending and not outbox._pending_waiters


# --- the test-home guard (tests/platform_test_home.py) -----------------------------

def test_platform_tests_refuse_anything_but_a_temporary_harbor_home(tmp_path):
    import pwd
    from tests.platform_test_home import UnsafeHarborHome, check_isolated
    real = os.path.join(pwd.getpwuid(os.getuid()).pw_dir, ".moe")
    for unsafe in (None, "", "   ", real, os.path.join(real, "platforms"),
                   os.path.dirname(real), "/usr/local/harbor-example"):
        with pytest.raises(UnsafeHarborHome):
            check_isolated(unsafe)
    assert check_isolated(str(tmp_path / "harbor")) == (tmp_path / "harbor").resolve()
    assert MOE_DIR.resolve() == check_isolated(os.environ["HARBOR_HOME"])


def test_settings_asks_for_a_native_read_after_turning_on_or_picking_chats():
    delegate = _swift("AppDelegate.swift")
    assert "PlatformsModel.shared.syncNative = { [weak model] platform in" in delegate
    assert "model?.onSyncAssistantSources?([platform])" in delegate
    model = _swift("PlatformsModel.swift")
    connect = model[model.index("func connect(_ id: String)"):model.index("func disconnectAndErase")]
    assert "if info.nativeReader { await readNow(id, untilChats: true) }" in connect
    deliver = model[model.index("private func deliver"):]
    confirmed = deliver[deliver.index("case .confirmed"):deliver.index("case .resend")]
    assert "await readNow(id, untilChats: false)" in confirmed
    reader = _swift("WhatsAppReader.swift")
    assert "if force { forceAgain = true }" in reader and "if again { run(force: true) }" in reader


def test_source_check_whatsapp_reads_again_once_a_permission_is_granted():
    """Source check only. check_send refuses on the reader's last word about
    Accessibility and Full Disk Access, so a grant must reach the service without
    waiting for WhatsApp's files to change or the 5-minute full read."""
    reader = _swift("WhatsAppReader.swift")
    run_pass = reader[reader.index("private func pass(force: Bool) async {"):reader.index("// MARK: local service")]
    signature = run_pass[run_pass.index("let signature = "):run_pass.index("if !force && signature == lastSignature")]
    # The 60 s tick reads again when Accessibility changed, setup window or not.
    assert "AXIsProcessTrusted()" in signature and "WhatsAppStore.fileSignature(dbPath)" in signature
    delegate = _swift("AppDelegate.swift")
    resync = delegate[delegate.index("private func resyncReaders(after item: FirstRunPermissions.Item) {"):]
    resync = resync[:resync.index("\n    }\n")]
    cases = {chunk.split(":", 1)[0]: chunk for chunk in resync.split("\n        case ")[1:]}
    # A grant seen by the setup window or by AccessProbe reads WhatsApp at once.
    assert "whatsAppReader?.sync()" in cases[".fullDiskAccess"]
    assert "whatsAppReader?.sync()" in cases[".accessibility"]
    # Only WhatsApp's read uses Accessibility; the others still do nothing.
    assert "sync()" not in cases[".messages, .notifications, .screenRecording"]



# --- reconnecting at service start --------------------------------------------------

class SleepingSlack(SlackAdapter):
    """Disconnected until connect(); records connects and listener starts."""

    def __init__(self, outcome="ok"):
        self.connected, self.outcome, self.connects, self.listening = False, outcome, 0, 0

    def status(self):
        return AdapterStatus(connected=self.connected, state="connected" if self.connected else "not_connected")

    async def connect(self):
        self.connects += 1
        if self.outcome == "raise":
            raise RuntimeError("synthetic " + FAKE_SLACK_USER)
        if self.outcome == "hang":
            await asyncio.sleep(60)
        self.connected = self.outcome == "ok"
        return self.status()

    async def start_listener(self, sink):
        self.listening += 1


def test_service_start_reconnects_a_saved_token_once_and_starts_its_listener(monkeypatch):
    saved = {"slack-user"}
    monkeypatch.setattr(credentials, "has_token", lambda account: account in saved)
    from service.platforms.discord import DiscordAdapter
    slack, discord = SleepingSlack(), SleepingSlack()
    discord.id, discord.label, discord.setup = "discord", "Discord", DiscordAdapter.setup
    registry._adapters["slack"], registry._adapters["discord"] = slack, discord
    asyncio.run(registry.start_all())
    assert (slack.connects, slack.listening) == (1, 1) and registry.status("slack").connected
    assert (discord.connects, discord.listening) == (0, 0)          # no saved token: left alone
    from service.tools.registry import REGISTRY
    assert not REGISTRY["send_chat"].unavailable_reason              # tools offered again


@pytest.mark.parametrize("outcome", ["raise", "hang", "refused"])
def test_a_failed_reconnect_is_status_not_a_crash_or_a_retry(monkeypatch, outcome):
    monkeypatch.setattr(credentials, "has_token", lambda account: account == "slack-user")
    monkeypatch.setattr(registry, "RECONNECT_TIMEOUT_S", 0.05)
    slack = SleepingSlack(outcome)
    registry._adapters["slack"] = slack
    asyncio.run(registry.start_all())
    state = registry.status("slack")
    assert slack.connects == 1 and slack.listening == 0 and not state.connected
    if outcome != "refused":
        assert state.state == "error" and "Settings › Apps" in state.detail
        assert FAKE_SLACK_USER not in state.detail
    # Settings' own connect clears it.
    slack.outcome = "ok"
    client().post("/platforms/slack/connect", json={})
    assert registry._reconnect_problems == {}


# --- BLOCK repair: names, the bound card, discovery, writes, masking, routing --------

from service.platforms import names  # noqa: E402
from service.platforms.base import Discovery, PlatformAdapter  # noqa: E402

RLO, LRI, PDI, ZWSP = "‮", "⁦", "⁩", "​"


def test_clean_name_strips_controls_and_bidi_and_bounds_length():
    assert names.clean_name(f"  Sam{RLO}  \n\tRivera{ZWSP}\x07 ") == "Sam Rivera"
    assert names.clean_name(f"{LRI}Ops{PDI} Team\x85x") == "Ops Team x"
    long = names.clean_name("a" * 500)
    assert len(long) == names.NAME_LIMIT and long.endswith("…")
    assert names.clean_name(None) == "" and names.clean_name(12) == "12"
    for ch in ("‪", "‫", "‬", "‭", "⁧", "⁨", "‎", "‏",
               "؜", "﻿", "⁠", "\U000e0041"):
        assert ch not in names.clean_name(f"x{ch}y"), repr(ch)


def test_platform_names_are_cleaned_where_they_are_kept(monkeypatch):
    connect_fake(monkeypatch)
    channel = Channel.from_dict({"id": "C9", "label": f"#gen{RLO}eral\nFAKE ROW", "kind": "channel",
                                 "group_label": f"Example{ZWSP} Team"})
    assert channel.label == "#general FAKE ROW" and channel.group_label == "Example Team"
    # A Channel an adapter built directly is cleaned by the selection too.
    selection.set_discovered("slack", [Channel("C100", f"#general{RLO}", "channel", "T1", "Example\nTeam")])
    assert selection.channel("slack", "C100") == Channel("C100", "#general", "channel", "T1", "Example Team")
    selection.set_selected("slack", ["C100"])
    store.add(msg(sender=f"Sam{RLO} Rivera\nMe: ok", label=f"#general{LRI}"))
    held = store.messages("slack")[0]
    assert held.sender_name == "Sam Rivera Me: ok" and held.channel_label == "#general"
    payload = client().get("/platforms/slack/channels").json()
    assert all(RLO not in c["label"] and "\n" not in c["group_label"] for c in payload["channels"])


def test_a_person_named_like_a_channel_still_reads_as_a_dm(monkeypatch):
    fake = connect_fake(monkeypatch)
    selection.set_discovered("slack", [Channel("D300", "#general", "dm", "T1", "Example Team")])
    selection.set_selected("slack", ["D300"])
    args, problem = prepare({"app": "slack", "to": "#general", "text": "hi"})
    assert problem is None
    from service.tools.action_tools import confirm_preview
    assert "To: Slack direct message with #general in Example Team" in confirm_preview("send_chat", args)
    assert approved_send(args) == "Sent to Slack direct message with #general in Example Team."
    assert fake.sent == [("D300", "hi")]
    from service.tools.chat_tools import view_chats_impl
    store.add(ChatMessage(platform="slack", channel_id="D300", channel_label="#general", channel_kind="dm",
                          sender_id="U1", sender_name="Sam", direction="in", timestamp=NOW - 30,
                          text="see you", message_id="d1"))
    store.mark_ready("slack")
    lines = asyncio.run(view_chats_impl("slack"))
    assert "Slack DM with #general — Sam: see you" in lines


class DescribingSlack(ConnectedSlack):
    def describe_target(self, target_id):
        return f"Slack channel #general in Example Team{RLO}, posted as the bot Example Bot, not as you"


class BrokenDescribeSlack(ConnectedSlack):
    def describe_target(self, target_id):
        raise RuntimeError("boom")


def test_the_bound_card_and_receipt_use_the_adapters_description(monkeypatch):
    from service.tools.action_tools import confirm_preview
    fake = DescribingSlack()
    registry._adapters["slack"] = fake
    selection.set_discovered("slack", asyncio.run(fake.list_channels()))
    selection.set_selected("slack", ["C100"])
    args, _ = prepare({"app": "slack", "to": "#general", "text": "Build is green."})
    card = confirm_preview("send_chat", args)
    described = "Slack channel #general in Example Team, posted as the bot Example Bot, not as you"
    assert f"To: {described}\n" in card and RLO not in card
    assert approved_send(args) == f"Sent to {described}."
    # An adapter whose description fails still gets the full base description.
    broken = BrokenDescribeSlack()
    registry._adapters["slack"] = broken
    card = confirm_preview("send_chat", args)
    assert "To: Slack channel #general in Example Team\n" in card
    assert approved_send(args) == "Sent to Slack channel #general in Example Team."


LONG_BOT = "Example Relay Bot " + "x" * 63          # an 80-character bot name
LONG_TEAM = "Example Workspace " + "w" * 150
LONG_CHANNEL = "#" + "release-coordination-" * 8


class LongNamesSlack(ConnectedSlack):
    def describe_target(self, target_id):
        return names.describe_channel("Slack", Channel(target_id, LONG_CHANNEL, "channel", "T1", LONG_TEAM),
                                      posts_as=f"the bot {LONG_BOT}")


class LongTextSlack(ConnectedSlack):
    def describe_target(self, target_id):
        # An adapter that builds its own long line rather than describe_channel.
        return f"Slack channel {LONG_CHANNEL * 3} in {LONG_TEAM}, posted as the bot {LONG_BOT}, not as you"


@pytest.mark.parametrize("adapter", [LongNamesSlack, LongTextSlack])
def test_long_names_never_cut_off_who_the_message_is_posted_as(adapter):
    from service.tools.action_tools import confirm_preview
    fake = adapter()
    registry._adapters["slack"] = fake
    selection.set_discovered("slack", asyncio.run(fake.list_channels()))
    selection.set_selected("slack", ["C100"])
    args, _ = prepare({"app": "slack", "to": "#general", "text": "Build is green."})
    card = confirm_preview("send_chat", args)
    to = next(line for line in card.splitlines() if line.startswith("To: "))
    assert to.endswith(", not as you") and ", posted as the bot Example Relay Bot" in to
    assert len(to) <= len("To: ") + names.DESCRIPTION_LIMIT
    receipt = approved_send(args)
    assert receipt.endswith(", not as you.") and ", posted as the bot Example Relay Bot" in receipt


def test_describe_channel_bounds_each_name_and_always_fits():
    line = names.describe_channel("Slack", Channel("C1", LONG_CHANNEL * 4, "channel", "T1", LONG_TEAM * 2),
                                  number="+1 555 0100 " * 5, posts_as=f"the bot {LONG_BOT * 3}")
    assert line.endswith(", not as you") and len(line) <= names.DESCRIPTION_LIMIT
    assert names.fit_description(line) == line
    # Bounding the whole line to any shorter limit still keeps the tail.
    for limit in (60, 120, 200):
        fitted = names.fit_description(line, limit)
        assert fitted.endswith(", not as you") and ", posted as the bot Example Relay" in fitted
    plain = names.fit_description("Discord channel " + "y" * 400)
    assert len(plain) <= names.DESCRIPTION_LIMIT and "posted as" not in plain


# The Day's chat links: Swift (NotchDay.safeChatLink) and Python
# (chat_attention.safe_url) accept exactly the same links.

def _swift_chat_link_cases():
    import codecs
    import re as _re
    text = (APP_SOURCES.parents[2] / "tests" / "NotchDayChecks.swift").read_text()
    block = text[text.index("let chatLinkCases"):]
    block = block[:block.index("\n]\n")]
    cases = [(codecs.decode(link, "unicode_escape"), opens == "true")
             for link, opens in _re.findall(r'\("((?:[^"\\]|\\.)*)", (true|false)\)', block)]
    assert len(cases) >= 20
    return cases


def test_swift_and_python_accept_the_same_chat_links():
    from service.assistant import chat_attention
    for link, opens in _swift_chat_link_cases():
        assert bool(chat_attention.safe_url(link)) is opens, link
    assert chat_attention.safe_url("whatsapp://send?phone=" + "1" * 600) == ""
    swift = _swift("NotchDay.swift")
    line = next(l for l in swift.splitlines() if "static let chatLinkPattern" in l)
    pattern = line[line.index('#"') + 2:line.rindex('"#')]
    assert pattern == chat_attention._SAFE_URL.pattern
    body = swift[swift.index("static func safeChatLink("):]
    body = body[:body.index("var chatLink: URL?")]
    assert "unicodeScalars.count <= 600" in body and "match.range == whole" in body \
        and ".whitespacesAndNewlines" in body
    assert "var chatLink: URL? { NeedsYouRow.safeChatLink(openURL) }" in swift


# The Brief reads the chat apps once per render.

def test_the_brief_reads_the_chat_apps_once_per_render(monkeypatch):
    from service.assistant import brief, chat_attention
    from service.tools import imessage_tools
    calls = []
    convo = dict(label="Slack · #design", count=2, ts=NOW - 60, speaker="Robin",
                 body="can you review the mockups?", strong=True, url="")

    def conversations(now=None):
        calls.append(now)
        return [dict(convo)]
    monkeypatch.setattr(chat_attention, "conversations", conversations)
    monkeypatch.setattr(imessage_tools, "messages_sync_state", lambda: "unavailable")
    monkeypatch.setattr(brief, "_texts_section", lambda now: "- No important recent messages requiring attention.")
    monkeypatch.setattr(brief, "_today_card", lambda now: "")
    monkeypatch.setattr(brief, "_render_brief", lambda now, messages: messages)
    sections = asyncio.run(brief._generate_brief("morning"))
    assert len(calls) == 1
    assert "Slack · #design" in sections["MESSAGES"] and "Slack · #design" in sections["FULL"]
    # A second render reads afresh.
    asyncio.run(brief._generate_brief("morning"))
    assert len(calls) == 2


def test_the_day_imports_the_chat_apps_only_once_a_selection_exists():
    from service.assistant import daily_workspace
    assert selection.PATH == MOE_DIR / "platforms" / "selection.json"
    if selection.PATH.exists():
        selection.PATH.unlink()
    assert not daily_workspace._chat_selection_exists()
    selection.set_selected("slack", ["C100"])
    assert daily_workspace._chat_selection_exists()


def test_a_stub_adapter_gets_a_safe_default_description():
    selection.set_discovered("discord", [Channel("1", "general", "channel", "9", "Garden Club")])
    stub = PlatformAdapter()
    stub.id, stub.label = "discord", "Discord"
    assert stub.describe_target("1") == "Discord channel general in Garden Club"
    assert stub.describe_target("missing") == ""


# A discovery that was partial never removes anything; only a complete listing can retire a chat.

def test_a_partial_discovery_removes_nothing(monkeypatch):
    connect_fake(monkeypatch)
    selection.set_selected("slack", ["C100", "C200"])
    store.add(msg(channel="C200", mid="x"))
    gone = selection.set_discovered("slack", Discovery((Channel("C100", "#general", "channel", "T1"),),
                                                       complete=False))
    assert gone == [] and selection.missing("slack") == frozenset()
    assert {c.id for c in selection.discovered("slack")} == {"C100", "C200", "D300"}
    assert selection.selected("slack") == {"C100", "C200"} and store.messages("slack")


def test_a_discovery_complete_for_one_group_retires_only_inside_it(monkeypatch):
    connect_fake(monkeypatch)
    selection.set_discovered("slack", [Channel("C100", "#general", "channel", "T1"),
                                       Channel("D300", "Sam Rivera", "dm", "T1"),
                                       Channel("C500", "#hikes", "channel", "T2"),
                                       Channel("C600", "#maps", "channel", "T2")])
    selection.set_selected("slack", ["C100", "C500"])
    gone = selection.set_discovered("slack", Discovery((Channel("C600", "#maps", "channel", "T2"),),
                                                       complete=False, complete_groups=frozenset({"T2"})))
    assert gone == ["C500"] and selection.missing("slack") == {"C500"}
    assert {c.id for c in selection.discovered("slack")} == {"C100", "D300", "C500", "C600"}


def test_a_not_found_chat_is_never_sent_to(monkeypatch):
    fake = connect_fake(monkeypatch)
    selection.set_selected("slack", ["C100"])
    args, _ = prepare({"app": "slack", "to": "#general", "text": "hi"})
    selection.set_discovered("slack", [Channel("C200", "#random", "channel", "T1")])
    from service.tools.registry import REGISTRY, not_sent_receipt
    result = approved_send(args)
    assert fake.sent == [] and not_sent_receipt(REGISTRY["send_chat"], result)
    again, problem = prepare({"app": "slack", "to": "C100", "text": "hi"})
    assert problem and "not found" in problem and "resolved_to" not in again
    assert client().get("/platforms/slack/channels").json()["missing"] == ["C100"]


class PartialSlack(ConnectedSlack):
    async def list_channels(self):
        return Discovery((Channel("C100", "#general", "channel", "T1"),), complete=False)


def test_refresh_is_a_native_only_post_and_get_has_no_side_effects(monkeypatch):
    fake = connect_fake(monkeypatch)
    calls = []
    original = fake.list_channels

    async def counted():
        calls.append(1)
        return await original()
    monkeypatch.setattr(fake, "list_channels", counted)
    c = client()
    assert c.get("/platforms/slack/channels?refresh=1").status_code == 200 and calls == []
    assert c.post("/platforms/slack/channels/refresh", json={},
                  headers={"Origin": "https://example.com"}).status_code == 403
    assert c.post("/platforms/slack/channels/refresh", content=b"{}",
                  headers={"Content-Type": "text/plain"}).status_code == 415
    assert calls == []
    assert c.post("/platforms/slack/channels/refresh", json={}).status_code == 200 and calls == [1]
    model = _swift("PlatformsModel.swift")
    assert 'request("POST", "platforms/\\(id)/channels/refresh", body: [:]' in model and "refresh=1" not in model
    # Every GET on the router is read only (no adapter call, no write).
    gets = [r for r in api.router.routes if "GET" in getattr(r, "methods", set())]
    assert {r.path for r in gets} == {"/platforms", "/platforms/{platform}/channels"}


def test_a_partial_refresh_keeps_everything(monkeypatch):
    connect_fake(monkeypatch)
    selection.set_selected("slack", ["C200"])
    registry._adapters["slack"] = PartialSlack()
    reply = client().post("/platforms/slack/channels/refresh", json={}).json()
    assert {c["id"] for c in reply["channels"]} == {"C100", "C200", "D300"}
    assert reply["selected"] == ["C200"] and reply["missing"] == []


# The store's disk writes never run on the event loop.

def test_an_erasure_on_the_event_loop_writes_off_the_loop(monkeypatch):
    import threading
    connect_fake(monkeypatch)
    selection.set_selected("slack", ["C100"])
    store.add(msg(mid="a"))
    store.add(msg(mid="b"))
    store.flush()
    threads = []
    real = store.private_write_bytes

    def watched(path, data):
        threads.append(threading.current_thread())
        return real(path, data)
    monkeypatch.setattr(store, "private_write_bytes", watched)

    async def on_loop():
        loop_thread = threading.current_thread()
        assert store.remove("slack", ["a"]) == 1
        return loop_thread
    loop_thread = asyncio.run(on_loop())
    path = store.ROOT / "slack" / "messages.json"
    deadline = time.time() + 5
    while '"message_id": "a"' in path.read_text() and time.time() < deadline:
        time.sleep(0.01)
    assert threads and loop_thread not in threads
    on_disk = path.read_text()
    assert '"message_id": "a"' not in on_disk and '"message_id": "b"' in on_disk


def test_a_late_writer_never_puts_back_what_an_erase_removed(monkeypatch):
    connect_fake(monkeypatch)
    selection.set_selected("slack", ["C100"])
    store.add(msg(mid="a", text="gate code 1234"))
    gate = __import__("threading").Event()
    real = store.json.dumps

    def slow(*a, **k):
        gate.wait(2)
        return real(*a, **k)
    monkeypatch.setattr(store.json, "dumps", slow)
    writer = __import__("threading").Thread(target=store._write, args=("slack",))
    writer.start()
    time.sleep(0.05)                     # the writer holds its snapshot
    store.erase("slack")
    gate.set()
    writer.join(5)
    assert not (store.ROOT / "slack" / "messages.json").exists()


def test_a_message_checked_just_before_its_chat_is_unpicked_is_not_kept(monkeypatch):
    # POST /platforms/<id>/channels unpicks on a worker thread while a listener's
    # add runs on the loop: an unpick landing between the add's selection check
    # and its write must not leave the message behind its erase.
    connect_fake(monkeypatch)
    selection.set_selected("slack", ["C100"])
    real = selection.is_selected
    unpicked = []

    def unpicked_right_after(platform, channel_id):
        answer = real(platform, channel_id)
        if answer and not unpicked:
            unpicked.append(selection.set_selected("slack", []))   # erases C100
        return answer
    monkeypatch.setattr(selection, "is_selected", unpicked_right_after)
    store.add(msg(mid="late", text="the gate code changed"))
    assert unpicked and store.messages("slack") == []
    store.flush()
    path = store.ROOT / "slack" / "messages.json"
    assert not path.exists() or "gate code" not in path.read_text()


def test_a_chat_unpicked_while_a_sync_is_read_is_not_kept(monkeypatch):
    # A native sync reads its records on a worker thread before it takes the
    # store's lock; an unpick landing in that window must not put the chat back.
    connect_fake(monkeypatch)
    selection.set_selected("slack", ["C100", "C200"])
    real = ChatMessage.from_dict
    unpicked = []

    def unpick_mid_read(raw):
        if not unpicked:
            unpicked.append(None)
            unpicked[0] = selection.set_selected("slack", ["C100"])   # erases C200
        return real(raw)
    monkeypatch.setattr(ChatMessage, "from_dict", staticmethod(unpick_mid_read))
    kept = store.replace("slack", [msg(channel="C100", mid="a").to_dict(),
                                   msg(channel="C200", mid="b", text="the gate code changed").to_dict()])
    assert unpicked[0]["removed"] == ["C200"]
    assert kept == 1 and [m.message_id for m in store.messages("slack")] == ["a"]
    assert "gate code" not in (store.ROOT / "slack" / "messages.json").read_text()


def test_a_disconnect_while_a_sync_is_read_leaves_nothing_behind(monkeypatch):
    connect_fake(monkeypatch)
    selection.set_selected("slack", ["C100"])
    monkeypatch.setattr(credentials, "delete", lambda account: True)
    real = ChatMessage.from_dict
    replies = []

    def disconnect_mid_read(raw):
        if not replies:
            replies.append(None)
            replies[0] = client().post("/platforms/slack/disconnect", json={}).status_code
        return real(raw)
    monkeypatch.setattr(ChatMessage, "from_dict", staticmethod(disconnect_mid_read))
    store.replace("slack", [msg(mid="a", text="the gate code changed").to_dict()])
    assert replies == [200] and store.messages("slack") == []
    path = store.ROOT / "slack" / "messages.json"
    assert not path.exists() or "gate code" not in path.read_text()


@pytest.mark.parametrize("step", ["store.erase", "selection.clear"])
def test_a_sync_landing_between_the_steps_of_a_disconnect_keeps_nothing(monkeypatch, step):
    # Disconnect & erase forgets the selection and erases the store on a worker
    # thread; a native sync can take the store's lock right after either step.
    connect_fake(monkeypatch)
    selection.set_selected("slack", ["C100"])
    monkeypatch.setattr(credentials, "delete", lambda account: True)
    module, name = (store, "erase") if step == "store.erase" else (selection, "clear")
    real = getattr(module, name)

    def then_a_sync(platform):
        real(platform)
        store.replace(platform, [msg(mid="a", text="the gate code changed").to_dict()])
    monkeypatch.setattr(module, name, then_a_sync)
    assert client().post("/platforms/slack/disconnect", json={}).status_code == 200
    assert store.messages("slack") == []
    path = store.ROOT / "slack" / "messages.json"
    assert not path.exists() or "gate code" not in path.read_text()


def test_a_reset_waits_for_a_save_that_already_started(monkeypatch):
    """A save running on its timer thread must be over when the reset returns, or
    it writes into a folder the test has already cleaned up."""
    import threading
    connect_fake(monkeypatch)
    selection.set_selected("slack", ["C100"])
    store.add(msg(mid="a"))
    store.add(msg(mid="b"))
    store.flush()
    started, release = threading.Event(), threading.Event()
    real = store.private_write_bytes

    def slow(path, data):
        started.set()
        release.wait(2)
        return real(path, data)
    monkeypatch.setattr(store, "private_write_bytes", slow)

    async def on_loop():
        assert store.remove("slack", ["a"]) == 1    # on the loop: written by a timer thread
    asyncio.run(on_loop())
    assert started.wait(2)
    threading.Timer(0.1, release.set).start()
    store._reset_for_tests()
    assert release.is_set()                         # the reset waited for the write
    assert not [t for t in threading.enumerate()
                if isinstance(t, threading.Timer) and t.function is store._write]


# Every name an adapter resolves reaches cloud masking.

def test_registered_names_reach_cloud_masking_and_go_with_the_platform(monkeypatch):
    connect_fake(monkeypatch)
    selection.set_selected("slack", ["D300"])
    names.register("slack", [f"Quinn{RLO} Example", "x"])
    held = store.sender_names()
    assert "Quinn Example" in held and "Sam Rivera" in held and "x" not in held
    from service.safety import cloud_mask
    monkeypatch.setattr(cloud_mask, "_names_cache", (0.0, ()))
    assert "Quinn Example" in cloud_mask.known_names()
    store.erase("slack")
    assert "Quinn Example" not in store.sender_names()


# send_chat is offered only when the owner's own current or previous prompt
# names the app, or the previous turn used send_chat. The previous
# answer's text never counts.

def test_chat_tool_descriptions_keep_the_routing_words_and_retrieval_text():
    """The model-facing text is trimmed for the schema budget; it still names
    the three apps, points iMessage/SMS at the right tool and says a send is
    confirmed. A send requires `app`; a read without one searches every picked
    chat. Retrieval keeps its validated text, so ranks don't move with the trim."""
    import service.tools  # noqa: F401
    from service.tools.registry import REGISTRY
    view, send = REGISTRY["view_chats"], REGISTRY["send_chat"]
    assert "`app` required" in send.description and send.parameters["required"][0] == "app"
    assert "Leave out `app` to search every picked chat" in view.description
    assert "app" not in view.parameters.get("required", [])
    for tool, other in ((view, "view_messages"), (send, "send_message")):
        text = tool.description
        assert all(app in text for app in ("WhatsApp", "Slack", "Discord"))
        assert f"iMessage/SMS: {other}" in text
        assert tool.effective_retrieval_description != text
        assert f"iMessage/SMS is {other}, not this" in tool.effective_retrieval_description
    assert "always confirmed first" in send.description
    # Whose choice a chat is, and that a read quotes rather than summarises.
    assert "chats the user picked: exact text" in view.description
    assert "to a chat the user picked" in send.description
    assert send.parameters["properties"]["text"]["description"] == "the full message, written once"


@pytest.mark.parametrize("prompt,previous,last_tools,barred", [
    ("Text Sam I'm running late", "", "", True),
    ("Tell Sam I'm running late", "", "", True),
    ("Message Sam on Slack that I'm running late", "", "", False),
    ("whatsapp Sam I'm late", "", "", False),
    ("post in the team discord that the game is at eight", "", "", False),
    ("Tell him I'm on my way", "What did Sam say on Slack?", "", False),
    ("Tell him I'm on my way", "What did Sam say on Slack?", "view_chats", False),
    # A read that named no app searched every picked chat (view_chats with no
    # app): it does not make the next "text Jo" a chat-app send.
    ("Tell him I'm on my way", "What did Sam say?", "view_chats", True),
    ("Text Jo I'm running late", "what did Jo say about the launch?", "view_chats", True),
    ("Text Jo I'm running late", "what did Jo say about the launch?", "view_emails, view_chats", True),
    ("Tell him again", "Thanks", "lookup_contact, send_chat", False),
    ("Text Sam I'm running late", "What's on today?", "get_upcoming, summarize_messages", True),
    ("Tell him I'm on my way", "What did Sam say?", "summarize_messages", True),
])
def test_send_chat_needs_the_app_named(monkeypatch, prompt, previous, last_tools, barred):
    import service.tools  # noqa: F401
    from service import model_only as mo
    from service.router.semantic import gated_tool_allowed
    from service.tools.registry import REGISTRY
    connect_fake(monkeypatch)
    registry.sync_tool_availability()        # Slack connected: send_chat is offered
    assert not REGISTRY["send_chat"].unavailable_reason
    # "Email Priya ..." bars it too (no app named), alongside the text send.
    assert "send_chat" in mo.ask_forbidden_tools("Email Priya that I'm late", REGISTRY)
    assert mo.chat_send_allowed(prompt, previous, last_tools) is (not barred)
    assert ("send_chat" in mo.ask_forbidden_tools(prompt, REGISTRY, context=previous,
                                                  last_tools=last_tools)) is barred
    if not previous and not last_tools:
        assert gated_tool_allowed("send_chat", prompt) is (not barred and gated_tool_allowed("send_message", prompt))


def test_send_chat_is_not_opened_by_the_previous_answer_alone(monkeypatch):
    """Only the answer mentions Slack: a plain "text Sam" stays on iMessage, on
    the Ask path and in the retrievers even when the context is open."""
    import service.tools  # noqa: F401
    from service import model_only as mo
    from service.router.semantic import gated_tool_allowed
    from service.tools.registry import REGISTRY
    connect_fake(monkeypatch)
    registry.sync_tool_availability()
    prompt = "Text Sam that I'm running late"
    answer = "Sam posted in #general on Slack an hour ago. Want me to reply?"
    assert not mo.chat_send_allowed(prompt, "What's new today?", "")
    assert "send_chat" in mo.ask_forbidden_tools(prompt, REGISTRY, context="What's new today?")
    assert mo.chat_app_send_barred(prompt, "What's new today?")
    # An open context (a continuation) no longer skips the app check.
    assert not gated_tool_allowed("send_chat", prompt, context_open=True)
    assert not gated_tool_allowed("send_chat", "yes do it", context_open=True)
    assert gated_tool_allowed("send_chat", "yes, on Slack", context_open=True)
    assert gated_tool_allowed("send_message", prompt)
    # The answer's words are not an input to the rule at all.
    import inspect
    assert "assistant" not in str(inspect.signature(mo.chat_send_allowed))
    del answer


def _drive_agent_turn(monkeypatch, tmp_path, prompt, routed):
    """One turn through service.main.agent (test mode, no engine, no model)
    whose router returns `routed`. Returns (the decision the super-model step
    saw, the emitted "routed" event)."""
    import json
    from service import main
    from service.memory.store import SessionStore
    store_ = SessionStore(tmp_path / "gate-route.db")
    monkeypatch.setattr(main, "store", store_)
    monkeypatch.setattr(main, "client", object(), raising=False)
    monkeypatch.setattr(main, "cloud_super_model_enabled", lambda: True)
    monkeypatch.setattr(main, "models_config", lambda: {"tool_retrieval": {"provider": "lexical"}})

    async def no_engine(*_a, **_k):
        raise AssertionError("no inference engine runs in this fixture")
    monkeypatch.setattr(main, "ensure_omlx", no_engine)
    seen = {}

    async def eligible(_prompt, decision):
        seen["decision"] = decision
        seen["subset"] = list(decision.tool_subset or [])
        seen["forbidden"] = frozenset(decision.forbidden_tools)
        return False, "synthetic: stays on this Mac"

    async def selected_route(*_a, **_k):
        return routed

    async def fake_agent(_client, _model, _messages, emit, _approver, **kwargs):
        seen["agent_tools"] = list(kwargs.get("tools") or [])
        seen["agent_forbidden"] = frozenset(kwargs.get("forbidden_tools") or ())
        seen["agent_first"] = kwargs.get("force_first_tool")
        await emit({"type": "text", "text": "Synthetic answer."})
        return "Synthetic answer."

    async def no_summary(*_a, **_k):
        return None
    monkeypatch.setattr(main, "cloud_super_model_eligible", eligible)
    monkeypatch.setattr(main, "route", selected_route)
    monkeypatch.setattr(main, "run_agent", fake_agent)
    monkeypatch.setattr(main, "maybe_summarize", no_summary)

    async def request():
        response = await main.agent({"prompt": prompt, "test_mode": True,
                                     "session_id": store_.create_session()})
        return [json.loads(item.removeprefix("data: ").strip()) async for item in response.body_iterator]
    events = asyncio.run(request())
    assert not any(e.get("type") == "error" for e in events), events
    return seen, next(e for e in events if e.get("type") == "routed")


# A prompt that names no chat app and that no typed task (a text to a contact)
# takes over before routing, so the turn reaches the gate and the super-model step.
PLAIN_PROMPT = "How does a rocket work?"


def _chat_route(**extra):
    from service.router.router import RouteDecision
    return RouteDecision(role="agent", model="synthetic-local", needs_tools=True, source="rules",
                         reason="synthetic text route", route_source="rules",
                         tool_subset=["send_chat", "send_message"], **extra)


def test_the_send_chat_gate_narrows_the_same_decision_when_a_chat_app_is_connected(monkeypatch, tmp_path):
    connect_fake(monkeypatch)
    registry.sync_tool_availability()
    from service.tools.registry import REGISTRY
    assert not REGISTRY["send_chat"].unavailable_reason
    routed = _chat_route(force_first_tool="send_chat",
                         direct_calls=[("send_chat", {"app": "slack", "to": "Sam", "text": "late"})])
    seen, event = _drive_agent_turn(monkeypatch, tmp_path, PLAIN_PROMPT, routed)
    # The super-model step got THIS object, already narrowed.
    assert seen["decision"] is routed
    assert "send_chat" not in seen["subset"] and "send_message" in seen["subset"]
    assert "send_chat" in seen["forbidden"]
    assert "send_chat" not in routed.tool_subset and "send_chat" in routed.forbidden_tools
    assert routed.direct_calls == [] and routed.force_first_tool is None
    # Later settings land on the same object, and the emitted event shows them.
    assert event["route_source"] == routed.route_source
    assert event["direct_calls"] == [] and "send_chat" in event["forbidden_tools"]
    # And what the agent loop is handed comes from the same narrowed decision.
    assert "send_chat" not in seen["agent_tools"] and "send_chat" in seen["agent_forbidden"]
    assert seen["agent_first"] != "send_chat"


def test_the_send_chat_gate_leaves_the_decision_alone_when_the_app_is_named(monkeypatch, tmp_path):
    connect_fake(monkeypatch)
    registry.sync_tool_availability()
    routed = _chat_route()
    seen, event = _drive_agent_turn(monkeypatch, tmp_path, "How do Slack threads work?", routed)
    assert seen["decision"] is routed and "send_chat" in seen["subset"]
    assert "send_chat" not in routed.forbidden_tools and "send_chat" not in event["forbidden_tools"]
    assert "send_chat" in seen["agent_tools"]


def test_the_send_chat_gate_is_a_no_op_when_nothing_is_connected(monkeypatch, tmp_path):
    registry.sync_tool_availability()
    from service.tools.registry import REGISTRY
    assert REGISTRY["send_chat"].unavailable_reason
    routed = _chat_route(force_first_tool="send_chat")
    before = dataclasses.asdict(routed)
    seen, event = _drive_agent_turn(monkeypatch, tmp_path, PLAIN_PROMPT, routed)
    assert seen["decision"] is routed
    assert seen["subset"] == ["send_chat", "send_message"] and "send_chat" not in seen["forbidden"]
    assert seen["forbidden"] == before["forbidden_tools"]
    assert routed.force_first_tool == "send_chat" and routed.tool_subset[0] == "send_chat"
    assert "send_chat" not in routed.forbidden_tools and "send_chat" not in event["forbidden_tools"]


def test_send_chat_gate_covers_every_path_that_offers_tools():
    """main.py applies chat_send_allowed once, after the model-led, rules and
    planner decisions are made and before any tool is offered; the Ask path
    passes the owner's previous prompt (never the answer) and the last tools;
    stage_warm applies the same rule."""
    root = APP_SOURCES.parents[2]
    main = (root / "service" / "main.py").read_text()
    gate = main.index('chat_send_allowed(prompt, last_user or "", last_tools or "")')
    assert main.index("decision = RouteDecision(\n                    role=\"agent\", model=model_led_target") < gate
    assert main.index("decision = await route(prompt, last_user=last_user,") < gate
    assert main.index("planner_turn = True") < gate < main.index("super_model_cloud = False")
    # What the gate does to the decision is exercised on the real path below
    # (test_the_send_chat_gate_narrows_the_same_decision_*); this only pins
    # where it sits and what the Ask and staged paths pass it.
    ask = main[main.index("ask_forbidden = ask_forbidden_tools("):][:200]
    assert "last_assistant" not in ask and "last_tools=last_tools" in ask
    warm = (root / "service" / "stage_warm.py").read_text()
    assert "chat_send_allowed(prompt)" in warm


# Reset removes the chat apps' tokens; the whole-home pass removes their data.

def test_reset_deletes_the_platform_tokens_and_data():
    from service import harbor_reset
    reset = _swift("ResetHarbor.swift")
    keys = reset[reset.index("static func removeProviderKeys() -> Int {"):]
    keys = keys[:keys.index("\n    }\n")]
    assert keys.index("#else") < keys.index("PlatformCredentialStore.remove(account: account)") \
        < keys.index("return removeInferenceKeys(service: inferenceService)")
    assert "for account in PlatformCredentialStore.accounts.sorted()" in keys
    assert not {"platforms", "delegate"} & set(harbor_reset.KEEP_ENTRIES)


def test_view_chats_names_the_server_or_workspace_of_a_channel(monkeypatch):
    # Two servers can each have a "#general": the line says which one. A DM does not.
    connect_fake(monkeypatch)
    selection.set_discovered("slack", [Channel("C100", "#general", "channel", "T1", "Example Team"),
                                       Channel("D300", "Sam Rivera", "dm", "T1", "Example Team")])
    selection.set_selected("slack", ["C100", "D300"])
    for cid, label, kind, mid in (("C100", "#general", "channel", "g1"), ("D300", "Sam Rivera", "dm", "g2")):
        store.add(ChatMessage(platform="slack", channel_id=cid, channel_label=label, channel_kind=kind,
                              sender_id="U1", sender_name="Sam", direction="in", timestamp=NOW - 30,
                              text="see you", message_id=mid))
    store.mark_ready("slack")
    from service.tools.chat_tools import view_chats_impl
    lines = asyncio.run(view_chats_impl("slack"))
    assert "Slack channel #general in Example Team — Sam: see you" in lines
    assert "Slack DM with Sam Rivera — Sam: see you" in lines
