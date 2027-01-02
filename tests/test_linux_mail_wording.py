"""What the mail tools say on Linux (and that a Mac's words stay as they were).

Every scenario runs twice: as Linux, where no sentence may point at Apple Mail, the Mac app or a
Mac settings page, and as a Mac, where the sentence must be byte for byte what it always was.
Nothing is sent, nothing is read from a real account; every address is invented.
"""
from __future__ import annotations

import re
import sys
from types import SimpleNamespace

import pytest

from service import hostplatform
from service.providers.mail import wording

BANNED = re.compile(
    r"Apple|Mail\.app|in Mail|Check Mail|\bMail\b|Mail[’']s|the Mac|this Mac|notch|Harbor app|"
    r"isn[’']t connected|Settings\s*[›▸>]|System Settings|Full Disk|Automation|Internet Accounts")


def platform(monkeypatch, linux: bool) -> None:
    monkeypatch.setattr(hostplatform, "IS_LINUX", linux)


class Recorder:
    """Stands in for the app bridge and the hub: it records a call and answers as asked."""

    def __init__(self, answer=None):
        self.answer, self.calls = answer or {"ok": True}, []

    async def request(self, operation, payload, **_):
        self.calls.append(operation)
        return dict(self.answer)

    async def publish(self, event):
        self.calls.append(event["type"] if isinstance(event, dict) else event)


def _sender() -> dict:
    """The account an approved card named (Linux)."""
    from service.tools.registry import host_bound_arg
    return {"sent_from": host_bound_arg("sam@example.org")} if hostplatform.IS_LINUX else {}


def _sealed() -> dict:
    """The email an approved forward card showed (Linux)."""
    import json

    from service.tools.registry import host_bound_arg
    if not hostplatform.IS_LINUX:
        return {}
    return {"expected_forward": host_bound_arg(json.dumps(
        {"message_id": "<m1@example.org>", "provider_id": "7", "account": "sam@example.org", "from": "sam@example.org",
         "to": ["b@example.org"], "subject": "Hi", "sender": "Lee <lee@example.org>", "date": "", "files": [],
         "fingerprint": "0" * 64}))}


# --- scenarios: each returns one text -------------------------------------------------------------

async def s_send_unknown(mp):
    from service.tools import action_tools as A
    mp.setattr(A, "app_request", Recorder({"ok": False, "status": "unknown"}).request)
    return str(await A.send_email("a@example.org", "Hello", "Plain words.", **_sender()))


async def s_forward_unknown(mp):
    from service.tools import action_tools as A
    mp.setattr(A, "app_request", Recorder({"ok": False, "status": "unknown"}).request)
    return str(await A.forward_email("<m1@example.org>", "b@example.org", **_sealed()))


async def s_forward_unconfirmed(mp):
    from service.tools import action_tools as A
    mp.setattr(A, "app_request", Recorder({"ok": True, "status": "succeeded"}).request)
    return str(await A.forward_email("<m1@example.org>", "b@example.org", **_sealed()))


def _envelope(body="Thanks."):
    return {"message_id": "<m1@example.org>", "account": "a@example.org", "account_id": "a@example.org",
            "from": "a@example.org", "to": ["b@example.org"], "cc": [], "bcc": [], "subject": "Re: Hi",
            "content": body}


async def s_reply_unknown(mp):
    from service.tools import action_tools as A
    mp.setattr(A, "app_request", Recorder({"ok": False, "status": "unknown"}).request)
    return str(await A.reply_to_email("<m1@example.org>", "Thanks.", account="a@example.org",
                                      expected_reply=_envelope()))


async def s_reply_unconfirmed(mp):
    from service.tools import action_tools as A
    mp.setattr(A, "app_request", Recorder({"ok": True, "status": "succeeded"}).request)
    return str(await A.reply_to_email("<m1@example.org>", "Thanks.", account="a@example.org",
                                      expected_reply=_envelope()))


async def s_reply_unverified(mp):
    from service.tools import action_tools as A
    mp.setattr(A, "app_request", Recorder({"ok": False}).request)
    text, problem = await A.prepare_reply_args({"message_id": "<m1@example.org>", "body": "Thanks."})
    return problem


async def s_draft_done(mp):
    from service.tools import action_tools as A
    mp.setattr(A, "app_request", Recorder().request)
    return await A.draft_email("a@example.org", "Hello", "Plain words.")


def _no_identity(mp, want_email=True):
    from service.memory import identity
    from service.tools import self_send
    mp.setattr(self_send, "named_self", lambda: True)
    mp.setattr(identity, "user_emails", lambda: [])


async def s_own_address_note(mp):
    from service.tools import action_tools as A
    _no_identity(mp)
    return str(A._resolve_recipient("me", want_email=True)[1])


async def s_own_address_question(mp):
    from service.tools import action_tools as A
    _no_identity(mp)
    return A._resolve_recipient("me", want_email=True)[1].question


async def s_forward_card(mp):
    from service.tools import action_tools as A
    mp.setattr(A, "_forwarded_email_lines", lambda _mid: [])
    return A.confirm_preview("forward_email", {"message_id": "<m1@example.org>", "to": "b@example.org",
                                              "note": "See below."})


def _cold(mp):
    from service.tools import email_tools as E
    mp.setattr(E, "_external_accounts", {})
    mp.setattr(E, "_email_available", None)
    mp.setattr(E, "_email_reason", "")
    mp.setattr(E, "_email_reason_kind", "")
    mp.setattr(E, "_headers_sync_generation", 0)
    return E


async def s_no_inbox_never_synced(mp):
    return _cold(mp)._no_inbox_message()


async def s_no_inbox_account_unread(mp):
    E = _cold(mp)
    mp.setattr(E, "_external_accounts", {"a@example.org": {"headers": None}})
    return E._no_inbox_message()


async def s_syncing(mp):
    return _cold(mp).email_syncing_message()


async def s_unread_note(mp):
    E = _cold(mp)
    return E._unread_rows([(0, "x", "y", "z", None)])[1]


async def s_freshness(mp):
    E = _cold(mp)
    mp.setattr(E, "_external_accounts", {"a@example.org": {"headers_error": "the server said no"}})
    return E.email_freshness_warning()


async def s_unknown_account(mp):
    E = _cold(mp)
    return E._raw_account_scope([{"account": "a@example.org", "account_id": ""}], "nobody@example.org")[1]


async def s_beyond_reach(mp):
    E = _cold(mp)
    from service import gmail_source
    mp.setattr(gmail_source, "connected_accounts", lambda cfg=None: {"a@example.org": {}})
    mp.setattr(E, "native_email_accounts", lambda: [{"id": "1", "name": "Home"}])
    return E._beyond_reach_text()


async def s_beyond_archive_down(mp):
    E = _cold(mp)
    from service import gmail_source
    from service.mail_memory import bridge
    mp.setattr(gmail_source, "connected_accounts", lambda cfg=None: {})
    mp.setattr(E, "native_email_accounts", lambda: [{"id": "1", "name": "Home"}])

    async def down(*_a, **_k):
        raise bridge.BridgeError("app_not_connected")
    mp.setattr(bridge, "read_archive", down)
    return " | ".join((await E._search_beyond_inbox("invoice", None, None, None))[2])


async def s_sent_none(mp):
    E = _cold(mp)
    from service import gmail_source
    from service.mail_memory import bridge
    mp.setattr(gmail_source, "connected_accounts", lambda cfg=None: {})

    async def down(_days):
        raise bridge.BridgeError("app_not_connected")
    mp.setattr(bridge, "read_sent", down)
    return await E.sent_emails_view()


async def s_sent_with_account(mp):
    E = _cold(mp)
    from service import gmail_source
    from service.mail_memory import bridge
    mp.setattr(gmail_source, "connected_accounts", lambda cfg=None: {"a@example.org": {}})
    mp.setattr(gmail_source, "sent_rows", lambda: [])

    async def down(_days):
        raise bridge.BridgeError("app_not_connected")
    mp.setattr(bridge, "read_sent", down)
    return await E.sent_emails_view()


async def s_attach_none_connected(mp):
    from service import gmail_source, mail_attachments as M

    async def apple(*_a):
        return [], False
    mp.setattr(gmail_source, "connected_accounts", lambda cfg=None: {})
    mp.setattr(M, "_search_apple", apple)
    found = await M._find_core("invoice", None, None, None, None, 5, "mail", 10, True)
    return " ".join(found.notes)


async def s_attach_not_connected_fetch(mp):
    from service import mail_attachments as M
    f = SimpleNamespace(nested=False, data=None, source="mail", has_local=False, on_disk=False, has_gmail=False)
    try:
        await M._fetch(SimpleNamespace(gmail_accounts=[]), SimpleNamespace(), f)
    except M._Unreadable as error:
        return str(error)
    return ""


async def s_attach_text_not_sent(mp):
    from service import mail_attachments as M
    f = SimpleNamespace(has_messages=True, on_disk=False)
    try:
        await M._fetch_messages(SimpleNamespace(), f)
    except M._Unreadable as error:
        return str(error)
    return ""


async def s_attach_text_gone(mp):
    from service import mail_attachments as M
    try:
        await M._fetch_messages(SimpleNamespace(), SimpleNamespace(has_messages=False, on_disk=False))
    except M._Unreadable as error:
        return str(error)
    return ""


async def s_attach_availability(mp):
    from service import mail_attachments as M
    return " | ".join(M._availability(SimpleNamespace(source=s, has_local=False, on_disk=d, has_gmail=g))
                      for s, d, g in (("messages", True, False), ("messages", False, False),
                                      ("mail", False, True), ("mail", False, False)))


async def s_attach_local_only(mp):
    from service import mail_attachments as M
    return M._local_only()


def _reply_api(mp):
    from service.assistant import email_reply_api as R
    mp.setattr(R, "_native_accounts", lambda: [])
    mp.setattr(R, "_external_accounts", lambda: {})
    return R


async def s_reply_cannot_send(mp):
    R = _reply_api(mp)
    view = R._envelope_view({"message_id": "<m1@example.org>", "account": "a@example.org", "account_id": ""},
                            {"sender": "Bo <b@example.org>", "sender_address": "b@example.org", "subject": "Hi"})
    return f"{view['reason']} | {view['open_label']!r} | {view['open_url']!r}"


async def s_reply_unsure_sender(mp):
    R = _reply_api(mp)
    mp.setattr(R, "send_identity", lambda _ref: ("a@example.org", "a@example.org"))
    mp.setattr(R, "_predicted_envelope", lambda *_a: None)
    view = R._envelope_view({"message_id": "<m1@example.org>", "account": "a@example.org", "account_id": ""},
                            {"sender": "Bo <b@example.org>", "sender_address": "b@example.org", "subject": "Hi"})
    return f"{view['reason']} | {view['open_label']!r}"


async def s_reply_send_unknown(mp):
    R = _reply_api(mp)
    env = {"message_id": "<m1@example.org>", "account": "a@example.org", "account_id": "a@example.org",
           "to": ["b@example.org"], "cc": [], "bcc": [], "subject": "Re: Hi"}
    token = R.seal_envelope(env, verified=False)

    async def prepared(_args):
        return {"expected_reply": dict(env)}, ""

    async def sent(_prepared):
        return "(error: TimeoutError)"
    mp.setattr(R, "_prepare", prepared)
    mp.setattr(R, "_reply", sent)
    mp.setattr(R, "_policy_denies", lambda _args: "")
    mp.setattr(R, "_audit_attempt", lambda *_a, **_k: None)
    result = await R.send_reviewed_reply(token, "Thanks.")
    assert result["status"] == "unknown"
    return result["result"]


async def s_reply_spent(mp):
    R = _reply_api(mp)
    env = {"message_id": "<m1@example.org>", "account": "a@example.org", "account_id": "a@example.org",
           "to": ["b@example.org"], "cc": [], "bcc": [], "subject": "Re: Hi"}
    token = R.seal_envelope(env, verified=False)
    mp.setattr(R, "_audit_attempt", lambda *_a, **_k: None)
    R._spent[R.open_envelope(token)[0]["nonce"]] = R.open_envelope(token)[0]["exp"]
    return (await R.send_reviewed_reply(token, "Thanks."))["result"]


SCENARIOS = {name[2:]: fn for name, fn in globals().items() if name.startswith("s_") and callable(fn)}

# The Mac's exact sentence for each scenario that has one. These are what the tools said before.
MAC = {
    "send_unknown": "Email outcome unknown — sending was not confirmed. Check Mail before trying again; "
                    "do not retry automatically.",
    "forward_unknown": "Forward outcome unknown — sending was not confirmed. Check Mail before trying again; "
                       "do not retry automatically.",
    "forward_unconfirmed": "Forward outcome unknown — Mail did not confirm this forward. Check Mail before "
                           "trying again; do not retry automatically.",
    "reply_unknown": "Reply outcome unknown — sending was not confirmed. Check Mail before trying again; "
                     "do not retry automatically.",
    "reply_unconfirmed": "Reply outcome unknown — the bridge did not confirm the approved reply. Check Mail "
                         "before trying again; do not retry automatically.",
    "reply_unverified": "I couldn’t verify the outgoing reply in Mail. Nothing was sent. Refresh the email or "
                        "choose its account and try again.",
    "draft_done": "Draft opened in Mail to a@example.org — nothing has been sent. Tell the user to review it "
                  "and hit send.",
    "own_address_note": "(NOT sent — the user asked to send this to themselves, but Harbor knows no email "
                        "address of theirs: it has no phone number for them, and their own address comes only "
                        "from the accounts set up in Mail, where none has synced yet. Ask the user which "
                        "address to use — don't guess, and don't look their name up as a contact.)",
    "own_address_question": "I don't know your own email address: Harbor takes it from the accounts set up in "
                            "Mail, and none has synced yet. What address should I use?",
    "forward_card": "Forward message <m1@example.org>\n"
                    "(Harbor couldn't find this email in the mail it has read, so it can't show the subject "
                    "or sender.)\nTo: b@example.org\n\nNote:\nSee below.\n\n"
                    "With a note, Mail sends this forward as plain text: the original's formatting isn't kept, "
                    "and an email with attachments can't be forwarded with a note.",
    "no_inbox_never_synced": "(No inbox data yet — Mail may still be syncing after launch. Try again in a "
                             "moment. If it keeps saying this, grant Harbor Automation access in System "
                             "Settings ▸ Privacy & Security ▸ Automation ▸ Harbor ▸ Mail.)",
    "no_inbox_account_unread": "I couldn’t refresh email from Google. No verified provider snapshot is "
                               "available. a@example.org: Gmail cache is stale or unverified; last successful "
                               "refresh unknown. a current Google refresh has not completed.",
    "syncing": "Harbor is still syncing your email after launch, so I’m holding off on the mail summary "
               "rather than showing you an incomplete one. Try again in a moment.",
    "unread_note": "(Read/unread status isn't in the mail cache yet — it arrives on the next Mail sync, "
                   "usually within 5 minutes. Tell the user you can't check unread just yet rather than "
                   "saying they have none.)",
    "freshness": "a@example.org: Gmail cache is stale or unverified; last successful refresh unknown. "
                 "the server said no.",
    "unknown_account": "(error: no cached email account matches 'nobody@example.org'. Choose an account from "
                       "the synced Mail data; no other account was searched.)",
    "beyond_reach": ", plus Gmail's All Mail (archived mail included) and the sender and subject of Apple "
                    "Mail's Archive and other folders",
    "beyond_archive_down": "Apple Mail's Archive couldn't be searched just now",
    "sent_none": "I couldn't read your sent mail: the Harbor app isn't connected right now. No Gmail account "
                 "is linked in Settings › Accounts to read it from instead.",
    "sent_with_account": "No sent mail in the last 8 days from a@example.org. Apple Mail's Sent mailbox wasn't "
                         "read: the Harbor app isn't connected right now.",
    "attach_none_connected": "Gmail isn't connected, so only Apple Mail's copies were searched.",
    "attach_not_connected_fetch": "Gmail isn't connected.",
    "attach_text_not_sent": "Messages hasn't downloaded it to this Mac. Open the conversation in Messages to "
                            "download it.",
    "attach_text_gone": "Messages no longer has it.",
    "attach_availability": "saved on this Mac | not downloaded by Messages | in Gmail | not downloaded",
    "attach_local_only": "Harbor reads attachments only with a model running on this Mac, and Ask isn't using "
                         "one right now, so nothing was opened.",
    "reply_cannot_send": "Harbor can't send from this account. | 'Open in Mail' | 'message://%3Cm1@example.org%3E'",
    "reply_unsure_sender": "Harbor couldn't tell who this email is really from, so it won't reply for you. "
                           "Open it in Mail. | 'Open in Mail'",
    "reply_send_unknown": "Mail didn't confirm the reply. Check Mail before trying again.",
    "reply_spent": "This reply was already sent (or attempted). Check Mail before sending again.",
}

# Harbor files the Sent copy itself for many accounts, so an empty Sent mailbox proves nothing.
MAY = "It may have gone out even if your Sent mail doesn't show it."

# What Linux says instead, as the words that must be in it.
LINUX = {
    "send_unknown": ["unknown", "Check your Sent mail before trying again; do not retry automatically.", MAY],
    "forward_unknown": ["unknown", "Check your Sent mail before trying again; do not retry automatically.", MAY],
    "forward_unconfirmed": ["unknown", "was not confirmed", "do not retry automatically", MAY],
    "reply_unknown": ["unknown", "Check your Sent mail before trying again; do not retry automatically.", MAY],
    "reply_unconfirmed": ["unknown", "was not confirmed", "Check your Sent mail", "do not retry automatically", MAY],
    "reply_unverified": ["Nothing was sent"],
    "draft_done": ["nothing has been sent", "open in their own mail app"],
    "own_address_note": ["Harbor's Settings, under Accounts"],
    "own_address_question": ["Harbor's Settings, under Accounts"],
    "forward_card": ["keeps its formatting and attachments"],
    "no_inbox_never_synced": ["No email account is connected", "Harbor's Settings, under Accounts"],
    "no_inbox_account_unread": ["I couldn’t refresh your email"],
    "syncing": ["No email account is connected"],
    "unread_note": ["next mail sync"],
    "freshness": ["stale or unverified"],
    "unknown_account": ["Choose one of the connected accounts"],
    "beyond_reach": ["archived mail in your connected accounts"],
    "sent_none": ["No email account is connected"],
    "attach_none_connected": ["No email account is connected"],
    "attach_not_connected_fetch": ["No email account is connected", "Harbor's Settings, under Accounts"],
    "attach_text_not_sent": ["The phone didn't send it; check that it is in reach."],
    "attach_text_gone": ["Harbor no longer has that text."],
    "attach_availability": ["saved on this computer"],
    "attach_local_only": ["on this computer"],
    "reply_cannot_send": ["Harbor can't send from this account.", "'' | ''"],
    "reply_send_unknown": ["Check your Sent mail before trying again.", MAY],
    "reply_spent": ["Check your Sent mail before sending again.", MAY],
}

# Linux says nothing at all (an empty list) or the same words as a Mac, by design.
SAME_ON_LINUX = {"reply_unsure_sender", "beyond_archive_down", "sent_with_account"}


@pytest.mark.parametrize("name", sorted(MAC))
async def test_a_mac_says_what_it_always_said(monkeypatch, name):
    platform(monkeypatch, False)
    assert await SCENARIOS[name](monkeypatch) == MAC[name]


@pytest.mark.parametrize("name", sorted(LINUX))
async def test_linux_says_its_own_words(monkeypatch, name):
    platform(monkeypatch, True)
    text = await SCENARIOS[name](monkeypatch)
    for words in LINUX[name]:
        assert words in text, text


async def test_sweep_no_banned_word_on_linux_in_any_case(monkeypatch):
    platform(monkeypatch, True)
    said = {}
    for name, scenario in SCENARIOS.items():
        with monkeypatch.context() as inner:
            said[name] = await scenario(inner)
    bad = {name: text for name, text in said.items() if BANNED.search(str(text))}
    assert not bad, bad
    assert all(isinstance(text, str) for text in said.values())


async def test_every_scenario_has_a_mac_sentence():
    assert set(SCENARIOS) == set(MAC)


# --- behaviour that is not a sentence ----------------------------------------------------------

async def test_an_unknown_send_stays_unknown_and_is_not_called_nothing_sent(monkeypatch):
    from service.tools import registry as R
    platform(monkeypatch, True)
    from service.tools import action_tools as A
    mp = Recorder({"ok": False, "status": "unknown"})
    monkeypatch.setattr(A, "app_request", mp.request)
    result = await A.send_email("a@example.org", "Hello", "Plain words.", **_sender())
    assert type(result) is R._OutboundUnknownResult
    assert "NOT sent" not in result and "nothing was sent" not in result.lower()
    assert mp.calls == ["send_email"]


async def test_a_proven_refusal_still_says_nothing_was_sent_on_linux(monkeypatch):
    from service.tools import action_tools as A
    from service.tools import registry as R
    platform(monkeypatch, True)
    refusal = {"ok": False, "status": "not_attempted", "dispatch_started": False, "error": "No account can send."}
    monkeypatch.setattr(A, "app_request", Recorder(refusal).request)
    result = await A.send_email("a@example.org", "Hello", "Plain words.", **_sender())
    assert type(result) is R._NotSentResult and "NOT sent" in result and "No account can send." in result


async def test_linux_never_asks_the_app_to_sync(monkeypatch):
    from service import gmail_source
    from service.assistant.hub import hub
    E = _cold(monkeypatch)
    platform(monkeypatch, True)
    hubbed = Recorder()
    monkeypatch.setattr(hub, "publish", hubbed.publish)

    async def refreshed(**_k):
        hubbed.calls.append("provider refresh")
    monkeypatch.setattr(gmail_source, "connected_accounts", lambda cfg=None: {})
    monkeypatch.setattr(gmail_source, "refresh_if_stale", refreshed)
    await E._ensure_email_cache(want_raw=True, timeout_seconds=0)
    await E._ensure_email_cache(timeout_seconds=0)
    await E.ensure_reply_source(0)
    assert hubbed.calls == ["provider refresh", "provider refresh"]


async def test_a_mac_still_asks_the_app_to_sync(monkeypatch):
    from service import gmail_source
    from service.assistant.hub import hub
    E = _cold(monkeypatch)
    platform(monkeypatch, False)
    hubbed = Recorder()
    monkeypatch.setattr(hub, "publish", hubbed.publish)

    async def refreshed(**_k):
        return None
    monkeypatch.setattr(gmail_source, "connected_accounts", lambda cfg=None: {})
    monkeypatch.setattr(gmail_source, "refresh_if_stale", refreshed)
    await E._ensure_email_cache(want_raw=True, timeout_seconds=0)
    assert hubbed.calls == ["sync_emails_now"]


async def test_linux_reaches_for_no_apple_source(monkeypatch):
    from service import gmail_source, mail_attachments as M
    from service.assistant.hub import hub
    from service.mail_memory import bridge
    E = _cold(monkeypatch)
    platform(monkeypatch, True)
    called = []

    async def boom(*_a, **_k):
        called.append("bridge")
        raise AssertionError("the Apple source was asked")
    for name in ("read_sent", "read_archive", "read_attachment_index"):
        monkeypatch.setattr(bridge, name, boom)
    monkeypatch.setattr(M, "_search_apple", boom)
    monkeypatch.setattr(hub, "publish", boom)
    monkeypatch.setattr(E, "native_email_accounts", lambda: [{"id": "1", "name": "Home"}])
    monkeypatch.setattr(gmail_source, "connected_accounts", lambda cfg=None: {"a@example.org": {}})
    monkeypatch.setattr(gmail_source, "sent_rows", lambda: [])
    monkeypatch.setattr(gmail_source, "search_all_mail", lambda *_a, **_k: _empty())
    monkeypatch.setattr(gmail_source, "search_attachments", lambda *_a, **_k: _empty())
    sent = await E.sent_emails_view()
    beyond = await E._search_beyond_inbox("invoice", None, None, None)
    found = await M._find_core("invoice", None, None, None, None, 5, "mail", 10, True)
    rows = await M.annotate_rows([{"message_id": "<m@example.org>", "body": "x"}])
    assert called == [] and beyond == ([], [], []) and found.notes == [] and rows[0]["body"] == "x"
    assert "Apple" not in sent


async def _empty():
    return []


async def test_text_in_a_picture_is_read_by_the_service_on_linux(monkeypatch):
    """By Harbor's own reader, with no app to wait for; and not at all in a build without one."""
    from service import documents
    from service import mail_attachments as M
    from service.assistant import outbox
    platform(monkeypatch, True)
    page = "data:image/jpeg;base64,/9j/2Q=="

    async def child(*_a, **_k):
        return {"images": [page], "pages": 1}

    async def read(_jpeg, timeout):
        return "Invented invoice number 4471, due on the third of next month", 0.9

    async def never(*_a, **_k):
        raise AssertionError("Linux has no app to wait for")
    monkeypatch.setattr(documents, "run_attachment_child", child)
    monkeypatch.setattr(outbox, "app_connected", never)
    monkeypatch.setattr(M.bridge, "recognize_text", read)
    monkeypatch.setattr(M, "_ocr_resting_until", 0.0)
    ctx = SimpleNamespace(background=False, resting=False, remaining=lambda: 60.0)
    monkeypatch.setattr(M.bridge, "can_recognize", lambda: True)
    assert "4471" in (await M._recognised(ctx, "scan.jpg", b"x", paged=False)).text
    monkeypatch.setattr(M.bridge, "can_recognize", lambda: False)
    assert await M._recognised(ctx, "scan.jpg", b"x", paged=False) is None


async def test_the_linux_text_reader_is_used_only_when_set_up_and_its_errors_are_ours(monkeypatch):
    """A stand-in with the shape of service/linux/voice/ocr.py, which another part ships."""
    import types
    from service import mail_attachments as M
    platform(monkeypatch, True)

    class OcrError(Exception):
        pass
    state = {"ready": True, "fail": ""}

    async def recognize(jpeg, timeout=20.0):
        if state["fail"]:
            raise OcrError(state["fail"])
        return "Invented words", 0.9
    ocr = types.ModuleType("service.linux.voice.ocr")
    ocr.OcrError, ocr.recognize, ocr.ready = OcrError, recognize, lambda: state["ready"]
    voice = types.ModuleType("service.linux.voice")
    voice.ocr, voice.__path__ = ocr, []
    monkeypatch.setitem(sys.modules, "service.linux.voice", voice)
    monkeypatch.setitem(sys.modules, "service.linux.voice.ocr", ocr)
    assert M.bridge.can_recognize()
    assert await M.bridge.recognize_text(b"\xff\xd8\xffx", 5.0) == ("Invented words", 0.9)
    state["ready"] = False
    assert not M.bridge.can_recognize()
    for code in ("not_installed", "not_downloaded", "recognize_timeout"):
        state["fail"] = code
        with pytest.raises(M.bridge.BridgeError) as caught:
            await M.bridge.recognize_text(b"\xff\xd8\xffx", 5.0)
        assert str(caught.value) == code


def test_replies_go_from_the_persons_own_accounts_on_linux(monkeypatch):
    from service.assistant import email_reply_api as R
    from service.providers.mail import accounts
    from service.providers.mail.base import READ, SEND, Account
    platform(monkeypatch, True)
    both = frozenset({READ, SEND})
    known = {a.address: a for a in (Account("a@example.test", "imap", both), Account("r@example.test", "imap", frozenset({READ})),
                                    Account("x@example.test", "imap", both, auth_expired=True),
                                    Account("g@example.test", "google", both))}
    monkeypatch.setattr(accounts, "everyone", lambda: known)
    monkeypatch.setattr(accounts, "google", lambda: {"g@example.test": known["g@example.test"]})
    assert R.send_identity({"account": "A@example.test"}) == ("a@example.test", "a@example.test")
    assert [R.send_identity({"account": a}) for a in ("r@example.test", "x@example.test", "gone@example.test")] == [None] * 3
    assert R._is_gmail_link("g@example.test") and not R._is_gmail_link("a@example.test")


def test_nothing_connected_is_not_still_syncing_on_linux(monkeypatch):
    from service.tools import email_tools as E
    platform(monkeypatch, True)
    for name, value in (("_external_accounts", {}), ("_email_available", None), ("_email_sync_pending", False),
                        ("_headers_sync_generation", 0)):
        monkeypatch.setattr(E, name, value)
    assert E.email_sync_state() == "unavailable"


async def test_text_message_reasons_on_linux(monkeypatch):
    from service import mail_attachments as M
    from service.mail_memory import bridge
    platform(monkeypatch, True)
    why = {key: M._messages_problem(bridge.BridgeError(key))
           for key in ("not_on_disk", "unreadable", "not_found", "no_messages_db")}
    assert why == {"not_on_disk": "the phone didn't send it; check that it is in reach",
                   "unreadable": "the copy from the phone couldn't be read",
                   "not_found": "Harbor no longer has that text",
                   "no_messages_db": "no phone is connected for texts"}
    platform(monkeypatch, False)
    assert M._messages_problem(bridge.BridgeError("not_found")) == "Messages no longer has it"


# --- the words the model reads about the tools ---------------------------------------------------

def test_tool_descriptions_change_only_on_linux(monkeypatch):
    import service.tools  # noqa: F401 - registers the tools
    from service.tools import short_descriptions
    from service.tools.registry import REGISTRY
    before = {name: REGISTRY[name].description for name in wording.LINUX_DESCRIPTIONS}
    short_before = dict(short_descriptions.SHORT)
    argument = REGISTRY["reply_to_email"].parameters["properties"]["account"]["description"]
    platform(monkeypatch, False)
    assert wording.apply() == [] and {n: REGISTRY[n].description for n in before} == before
    platform(monkeypatch, True)
    try:
        assert set(wording.apply()) == set(before)
        said = [REGISTRY[name].description for name in before] + [short_descriptions.SHORT["draft_email"],
                short_descriptions.SHORT["summarize_emails"],
                REGISTRY["reply_to_email"].parameters["properties"]["account"]["description"]]
        for text in said:
            assert not BANNED.search(text), text
        assert wording.apply() == []                      # a second call changes nothing
    finally:
        wording.restore()
    assert {n: REGISTRY[n].description for n in before} == before
    assert dict(short_descriptions.SHORT) == short_before
    assert REGISTRY["reply_to_email"].parameters["properties"]["account"]["description"] == argument
