"""The WhatsApp adapter (service/platforms/whatsapp.py), its sync path, its send
results, and the native reader against a synthetic SQLite store
(tests/WhatsAppReaderRegression.swift). Every name, number, chat id and message
here is invented. Nothing opens WhatsApp, reads its real store, or sends."""
from __future__ import annotations

import asyncio
import shutil
import time
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.platform_test_home import require_isolated_harbor_home

# Refuses to run, before anything is created or deleted, unless Harbor's data
# folder is a temporary one (never the real ~/.moe).
require_isolated_harbor_home()

from service.paths import MOE_DIR
from service.platforms import api, registry, selection, store
from service.platforms import whatsapp as W
from service.platforms.base import SendResult

ROOT = Path(__file__).resolve().parents[1]
NOW = time.time()
ROBIN = "15550100001@s.whatsapp.net"
UNNAMED = "15550100002@s.whatsapp.net"
GROUP = "120363000000000001@g.us"
LID = "99990000000001@lid"
CHANNELS = [{"id": ROBIN, "label": "Robin Example", "kind": "dm"},
            {"id": UNNAMED, "label": "+15550100002", "kind": "dm"},
            {"id": GROUP, "label": "Book Club Example", "kind": "group"},
            {"id": LID, "label": "Lee Sample", "kind": "dm"}]


@pytest.fixture(autouse=True)
def clean_state():
    shutil.rmtree(MOE_DIR / "platforms", ignore_errors=True)
    store._reset_for_tests()
    selection._reset_for_tests()
    registry.adapters()
    original = dict(registry._adapters)
    registry._adapters["whatsapp"] = W.WhatsAppAdapter()
    yield
    registry._adapters.clear()
    registry._adapters.update(original)
    store._reset_for_tests()
    selection._reset_for_tests()
    shutil.rmtree(MOE_DIR / "platforms", ignore_errors=True)
    registry.sync_tool_availability()


def adapter() -> W.WhatsAppAdapter:
    return registry._adapters["whatsapp"]


def client() -> TestClient:
    app = FastAPI()
    app.include_router(api.router)
    return TestClient(app)


def record(chat: str, mid: str, text: str, **extra) -> dict:
    return {"platform": "whatsapp", "channel_id": chat, "message_id": mid, "timestamp": NOW - 60,
            "text": text, "channel_label": "Robin Example", "channel_kind": "dm",
            "direction": "in", "sender_name": "Robin Example", **extra}


def turn_on_and_pick(*ids: str) -> None:
    asyncio.run(adapter().connect())
    reply = client().post("/platforms/whatsapp/sync", json={"records": [], "channels": CHANNELS})
    assert reply.json()["connected"] is True
    selection.set_selected("whatsapp", list(ids))


# --- connection -----------------------------------------------------------------

def test_off_until_turned_on_and_off_again_after_disconnect():
    a = adapter()
    assert a.capabilities.native_reader and a.setup.kind == "full_disk_access"
    assert not a.status().connected
    reply = client().post("/platforms/whatsapp/sync", json={"records": [record(ROBIN, "w1", "hi")],
                                                            "channels": CHANNELS})
    assert reply.json() == {"ok": True, "connected": False, "stored": 0}
    connected = client().post("/platforms/whatsapp/connect", json={})
    assert connected.json()["ok"] is True and a.status().connected
    flag = MOE_DIR / "platforms" / "whatsapp" / "enabled"
    assert flag.is_file() and (flag.stat().st_mode & 0o777) == 0o600
    assert a.status().detail == "Reading WhatsApp on this Mac."
    assert "whatsapp" in registry.connected_ids()
    client().post("/platforms/whatsapp/disconnect", json={})
    assert not a.status().connected and not flag.exists()
    assert selection.discovered("whatsapp") == [] and store.count("whatsapp") == 0


def test_status_names_full_disk_access_when_the_read_was_refused():
    from service import hostplatform
    asyncio.run(adapter().connect())
    client().post("/platforms/whatsapp/sync", json={"diagnostics": {
        "available": False, "reason": "Harbor needs Full Disk Access to read WhatsApp.",
        "reason_kind": "full_disk_access"}})
    assert store.sync_state("whatsapp") == "unavailable"
    assert adapter().status().connected
    assert hostplatform.files_access_name() in adapter().status().detail


# --- sync -------------------------------------------------------------------------

def test_sync_keeps_picked_chats_only_and_a_failed_read_keeps_the_chat_list():
    turn_on_and_pick(ROBIN)
    records = [record(ROBIN, "w1", "Are we still on for lunch?", unread=True),
               record(GROUP, "w2", "Chapter five tonight", channel_kind="group"),
               record("15550100007@s.whatsapp.net", "w3", "unpicked text")]
    reply = client().post("/platforms/whatsapp/sync", json={"records": records, "channels": CHANNELS})
    assert reply.json()["stored"] == 1
    assert [m.text for m in store.messages("whatsapp")] == ["Are we still on for lunch?"]
    assert store.messages("whatsapp")[0].unread is True
    assert asyncio.run(adapter().list_channels())[0].id == ROBIN
    # A failure posts no chat list: the picked chats and their messages stay.
    client().post("/platforms/whatsapp/sync", json={"diagnostics": {
        "available": False, "reason": "WhatsApp was busy.", "reason_kind": "transient"}})
    assert selection.selected("whatsapp") == frozenset({ROBIN})
    assert store.count("whatsapp") == 1 and store.stale("whatsapp")["stale"] is True


def test_view_chats_reads_the_synced_chat():
    import service.tools  # noqa: F401
    from service.tools.registry import REGISTRY
    turn_on_and_pick(ROBIN)
    client().post("/platforms/whatsapp/sync", json={
        "records": [record(ROBIN, "w1", "See you at the north entrance")], "channels": CHANNELS})

    async def no_wait(*_a, **_k):
        return None
    import service.assistant.sync_status as sync_status
    original = sync_status.ensure_sources
    sync_status.ensure_sources = no_wait
    try:
        out = asyncio.run(REGISTRY["view_chats"].func(app="whatsapp", channel="Robin"))
    finally:
        sync_status.ensure_sources = original
    assert "WhatsApp DM with Robin Example" in out and "See you at the north entrance" in out


# --- resolving and refusing ---------------------------------------------------------

def test_resolve_target_by_name_number_and_only_picked_chats():
    turn_on_and_pick(ROBIN, UNNAMED, GROUP)
    a = adapter()
    assert a.resolve_target("robin example") == (ROBIN, "Robin Example")
    assert a.resolve_target("+1 555 010 0001") == (ROBIN, "Robin Example")
    assert a.resolve_target("555-010-0002") == (UNNAMED, "+15550100002")
    assert isinstance(a.resolve_target("Lee Sample"), str)          # not picked
    assert isinstance(a.resolve_target("+44 5550100001"), str)      # a different number


@pytest.mark.parametrize("target,text,words", [
    (GROUP, "hello", "groups"),
    (LID, "hello", "phone number"),
    ("15550100007@s.whatsapp.net", "hello", "picked"),
    (ROBIN, "x" * (W.MAX_SEND_CHARS + 1), "longer"),
    (ROBIN, "   ", "empty"),
])
def test_send_refuses_before_anything_leaves(monkeypatch, target, text, words):
    turn_on_and_pick(ROBIN, GROUP, LID)
    called = []

    async def request(*a, **k):
        called.append(a)
        return {"ok": True, "delivery": "sent"}
    monkeypatch.setattr("service.assistant.outbox.request", request)
    result = asyncio.run(adapter().send(target, text))
    assert result.status == "not_sent" and result.dispatch_started is False
    assert words in result.error and called == []


def test_send_refuses_when_the_app_said_whatsapp_or_accessibility_is_missing(monkeypatch):
    turn_on_and_pick(ROBIN)
    called = []

    async def request(*a, **k):
        called.append(a)
        return {"ok": True, "delivery": "sent"}
    monkeypatch.setattr("service.assistant.outbox.request", request)
    from service import hostplatform
    a = adapter()
    a.note_diagnostics({"installed": True, "accessibility": False})
    refused = asyncio.run(a.send(ROBIN, "On my way"))
    assert refused.status == "not_sent" and not refused.dispatch_started
    assert hostplatform.accessibility_pane_name() in refused.error
    a.note_diagnostics({"installed": False, "accessibility": True})
    assert "isn't installed" in asyncio.run(a.send(ROBIN, "On my way")).error
    client().post("/platforms/whatsapp/sync", json={"diagnostics": {
        "available": False, "reason": "WhatsApp's chats weren't found.", "reason_kind": "missing"}})
    a.note_diagnostics({"installed": "yes?"})                       # odd values are ignored
    assert "isn't installed" in asyncio.run(a.send(ROBIN, "On my way")).error
    client().post("/platforms/whatsapp/sync", json={"diagnostics": {
        "available": False, "reason": "Harbor needs Full Disk Access to read WhatsApp.",
        "reason_kind": "full_disk_access"}})
    no_fda = asyncio.run(a.send(ROBIN, "On my way"))
    assert no_fda.status == "not_sent" and not no_fda.dispatch_started
    assert hostplatform.files_access_name() in no_fda.error
    assert called == []


def test_send_refuses_when_whatsapps_store_could_not_be_read(monkeypatch):
    """A store Harbor can't read (a layout it doesn't recognise, say) means the sent
    row could never be looked for: refused before anything leaves Harbor, as without
    Full Disk Access, never pressed and reported "handed over"."""
    turn_on_and_pick(ROBIN)
    called = []

    async def request(*a, **k):
        called.append(a)
        return {"ok": True, "status": "succeeded", "delivery": "handed_over"}
    monkeypatch.setattr("service.assistant.outbox.request", request)
    store._reset_for_tests()   # Harbor restarted, and no read since has worked
    client().post("/platforms/whatsapp/sync", json={"diagnostics": {
        "available": False, "reason_kind": "unreadable",
        "reason": "WhatsApp's store has a layout Harbor doesn't recognise (no ZWAMESSAGE.ZTEXT)."}})
    refused = asyncio.run(adapter().send(ROBIN, "On my way"))
    assert refused.status == "not_sent" and refused.dispatch_started is False
    assert "Nothing was sent" in refused.error and called == []
    # Read again: the send goes to the app.
    client().post("/platforms/whatsapp/sync", json={"records": [], "channels": CHANNELS})
    assert asyncio.run(adapter().send(ROBIN, "On my way")).status == "handed_over" and len(called) == 1


def test_source_check_the_app_opens_nothing_when_whatsapps_store_cant_be_read():
    """Source check only (greps WhatsAppSender.swift; the order is also checked by the
    Swift regression). The adapter's refusal above goes by the last read; the app reads
    the store's newest row itself before it opens WhatsApp, and an unreadable store
    refuses there, so Return is never pressed for a send no row could ever confirm."""
    sender = (ROOT / "app/Sources/HarborApp/WhatsAppSender.swift").read_text()
    run = sender[sender.index("private static func run("):sender.index("// MARK: Accessibility")]
    guard = "guard let baseline = WhatsAppStore.newestMessageKey(path: storePath) else {"
    opened = run.index("NSWorkspace.shared.open(")
    assert guard in run and run.index(guard) < opened
    assert "return refuse(actionId, .storeUnreadable)" in run[run.index(guard):opened]
    assert 'case storeUnreadable = "store_unreadable"' in sender
    assert "guard let pressKey" not in run


# --- results ----------------------------------------------------------------------

@pytest.mark.parametrize("answer,status,dispatched", [
    ({"ok": True, "status": "succeeded", "delivery": "sent", "delivery_status": 0}, "sent", True),
    ({"ok": True, "status": "succeeded", "delivery": "handed_over"}, "handed_over", True),
    ({"ok": True, "status": "succeeded", "delivery": "uncertain"}, "unknown", True),
    ({"ok": True, "status": "succeeded"}, "unknown", True),
    ({"ok": True, "status": "succeeded", "delivery": "delivered"}, "unknown", True),
    ({"ok": False, "status": "not_attempted", "dispatch_started": False, "error": "app not connected"},
     "not_sent", False),
    # A refusal the outbox did not turn into proof stays unknown.
    ({"ok": False, "status": "unknown", "dispatch_started": True, "action_id": "a1"}, "unknown", True),
    ({"ok": False, "status": "not_attempted", "dispatch_started": True}, "unknown", True),
    (None, "unknown", True),
])
def test_result_never_claims_more_than_the_outbox_proved(answer, status, dispatched):
    result = W.WhatsAppAdapter.result_of(answer, "Robin Example")
    assert result.status == status and result.dispatch_started is dispatched


def test_send_asks_the_app_with_the_chat_id_and_text(monkeypatch):
    turn_on_and_pick(ROBIN)
    seen = []

    async def request(event_type, payload, *a, **k):
        seen.append((event_type, payload))
        return {"ok": True, "status": "succeeded", "delivery": "sent", "action_id": "a1"}
    monkeypatch.setattr("service.assistant.outbox.request", request)
    result = asyncio.run(adapter().send(ROBIN, "On my way"))
    # `name` is matched on the open conversation's header before Return.
    assert seen == [("send_whatsapp", {"to": ROBIN, "text": "On my way", "name": "Robin Example"})]
    assert result == SendResult("sent", action_id="a1", display="Robin Example",
                                extra={"delivery": "sent"})


def test_send_chat_receipts(monkeypatch):
    import service.tools  # noqa: F401
    from service.tools.registry import (REGISTRY, _OutboundUnknownResult, classify_tool_outcome,
                                        not_sent_receipt)
    turn_on_and_pick(ROBIN, GROUP)
    answers = []

    async def request(event_type, payload, *a, **k):
        return answers.pop(0)
    monkeypatch.setattr("service.assistant.outbox.request", request)

    def run(**kw):
        return asyncio.run(REGISTRY["send_chat"].func(**kw))
    answers.append({"ok": True, "status": "succeeded", "delivery": "sent"})
    sent = run(app="whatsapp", to="Robin Example", text="On my way")
    # A stored row is WhatsApp accepting it, maybe still queued: said so, and not
    # recorded as a confirmed delivery.
    assert sent.startswith("Sent to Robin Example on WhatsApp: WhatsApp accepted it as an outgoing "
                           "message, but it may still be waiting to go out.")
    assert "delivered" not in sent.split(".")[0]
    answers.append({"ok": True, "status": "succeeded", "delivery": "handed_over"})
    handed = run(app="whatsapp", to="Robin Example", text="On my way")
    assert handed.startswith("Handed to WhatsApp for Robin Example.")
    answers.append({"ok": False, "status": "unknown", "dispatch_started": True, "action_id": "a2"})
    unclear = run(app="whatsapp", to="Robin Example", text="On my way")
    assert type(unclear) is _OutboundUnknownResult
    group = run(app="whatsapp", to="Book Club Example", text="Chapter six next week")
    assert not_sent_receipt(REGISTRY["send_chat"], group) and "groups" in group
    assert answers == []


def test_app_refusal_shape_follows_the_outbox_proof_path():
    """Partly a source check (greps WhatsAppSender.swift for the refusal shape);
    the outbox side is exercised. The app's own refusals (a second line of defence: the adapter refuses the
    same cases first) carry a fixed code and no status. outbox.py reports them as
    unknown on purpose, never as sent and never as proven not sent."""
    from service.assistant import outbox
    sender = (ROOT / "app/Sources/HarborApp/WhatsAppSender.swift").read_text()
    assert '"refusal": checkedBeforeSend, "check": check.rawValue' in sender
    assert '"status"' not in sender.split("private static func post")[1]
    assert outbox._CHECKED_BEFORE_SEND == W_CHECKED == "checked_before_send"
    shaped = {"ok": False, "error": "x", "refusal": "checked_before_send", "check": "accessibility"}
    assert outbox._automation_refusal("send_whatsapp", shaped) is None
    # Never a send proven by text alone.
    assert outbox._pre_send_refusal("send_whatsapp", {**shaped, "status": "not_attempted"}) is None


W_CHECKED = "checked_before_send"


def test_source_check_reader_reads_nothing_before_whatsapp_is_turned_on_and_only_picked_text():
    """Source check only (greps WhatsAppReader.swift). That only picked chats'
    messages are read is exercised by the native gate's synthetic store."""
    reader = (ROOT / "app/Sources/HarborApp/WhatsAppReader.swift").read_text()
    body = reader[reader.index("private func pass(force: Bool)"):]
    body = body[:body.index("// MARK: local service")]
    assert body.index("guard state.connected") < body.index("WhatsAppStore.read(")
    assert "SQLITE_OPEN_READONLY" in reader and "immutable=1" not in reader.replace("`immutable=1`", "")
    assert "let picked = chats.filter { selected.contains($0.id) }" in reader
    assert "readMessages(db, chats: picked" in reader


# --- the native reader on a synthetic store ------------------------------------------

def test_the_native_reader_regression_runs_as_a_native_gate_not_in_pytest():
    """Source check only. The Swift regression (tests/WhatsAppReaderRegression.swift:
    the synthetic store, the any-chat probe, the header match, the deadline) is
    compiled and run by Simulation QA's native gate, which holds the heavy-job
    lock; pytest never runs swiftc."""
    runner = (ROOT / "scripts" / "run_simulation_qa.py").read_text()
    assert '"native/whatsapp-reader-contract": "native/whatsapp-reader-compile"' in runner
    compile_step = runner[runner.index('"native/whatsapp-reader-compile",\n'):]
    compile_step = compile_step[:compile_step.index('("native/whatsapp-reader-contract"')]
    for source in ("app/Sources/HarborApp/WhatsAppReader.swift", "app/Sources/HarborApp/WhatsAppSender.swift",
                   "app/Sources/HarborApp/ResultPost.swift", "tests/WhatsAppReaderRegression.swift"):
        assert source in compile_step, source
    assert "senderRules()" in (ROOT / "tests" / "WhatsAppReaderRegression.swift").read_text()


# --- BLOCK repair: the bound card, wrong chats, honest "sent", partial chat lists ----

def _prepare_and_approve(args, answer, monkeypatch):
    import service.tools  # noqa: F401
    from service.tools.action_tools import confirm_preview, human_reviewed_content, prepare_send_recipient
    from service.tools.registry import REGISTRY, run_tool
    registry.sync_tool_availability()
    bound, problem = prepare_send_recipient(REGISTRY["send_chat"], args)
    assert problem is None
    card = confirm_preview("send_chat", bound)
    asked = []

    async def request(event_type, payload, *a, **k):
        asked.append(payload)
        return dict(answer)
    monkeypatch.setattr("service.assistant.outbox.request", request)

    async def go():
        with human_reviewed_content():
            return await run_tool(REGISTRY["send_chat"], bound)
    return card, asyncio.run(go()), asked


def test_the_bound_card_and_receipt_name_the_whatsapp_chat_and_number(monkeypatch):
    turn_on_and_pick(ROBIN)
    card, result, asked = _prepare_and_approve(
        {"app": "whatsapp", "to": "Robin Example", "text": "On my way"},
        {"ok": True, "status": "succeeded", "delivery": "sent", "action_id": "a1"}, monkeypatch)
    described = "WhatsApp direct message with Robin Example (+15550100001)"
    assert f"To: {described}\n" in card
    assert asked == [{"to": ROBIN, "text": "On my way", "name": "Robin Example"}]
    assert result.startswith(f"Sent to {described}: WhatsApp accepted it")


def test_an_accepted_whatsapp_send_is_not_recorded_as_a_confirmed_delivery(monkeypatch):
    from service.tools import action_tools
    turn_on_and_pick(ROBIN)
    states = []
    real = action_tools._note_verified_send
    monkeypatch.setattr(action_tools, "_note_verified_send", lambda what: states.append(what) or real(what))
    _card, result, _ = _prepare_and_approve(
        {"app": "whatsapp", "to": "Robin Example", "text": "On my way"},
        {"ok": True, "status": "succeeded", "delivery": "sent", "action_id": "a1"}, monkeypatch)
    assert states == [] and "may still be waiting to go out" in result
    assert "Don't tell the user it was delivered" in result


def test_a_send_that_landed_in_another_chat_is_reported_as_the_wrong_chat(monkeypatch):
    from service.tools.registry import _OutboundUnknownResult, classify_tool_outcome
    turn_on_and_pick(ROBIN)
    _card, result, _ = _prepare_and_approve(
        {"app": "whatsapp", "to": "Robin Example", "text": "On my way"},
        {"ok": True, "status": "succeeded", "delivery": "wrong_chat", "action_id": "a1",
         "wrong_chat": "15550100009@s.whatsapp.net", "wrong_chat_name": "Quinn‮ Sample"}, monkeypatch)
    assert type(result) is _OutboundUnknownResult
    assert result.startswith("WRONG CHAT: the WhatsApp message was sent to WhatsApp chat Quinn Sample "
                             "+15550100009, NOT to WhatsApp direct message with Robin Example")
    assert "handed" not in result.lower() and "‮" not in result
    assert classify_tool_outcome("send_chat", result).status == "unknown"
    # A picked chat it landed in is named by its full description.
    result = W.WhatsAppAdapter.result_of({"ok": True, "delivery": "wrong_chat", "wrong_chat": UNNAMED,
                                          "wrong_chat_name": "x"}, "Robin Example")
    assert result.status == "unknown" and result.wrong_chat.startswith("WhatsApp direct message with +15550100002")


def test_a_sync_without_a_complete_chat_list_marks_nothing_missing():
    turn_on_and_pick(ROBIN)
    client().post("/platforms/whatsapp/sync", json={"records": [], "channels": CHANNELS[1:]})
    assert selection.missing("whatsapp") == frozenset() and selection.selected("whatsapp") == {ROBIN}
    client().post("/platforms/whatsapp/sync", json={"records": [], "channels": CHANNELS[1:],
                                                    "channels_complete": True})
    assert selection.missing("whatsapp") == {ROBIN} and selection.selected("whatsapp") == {ROBIN}
