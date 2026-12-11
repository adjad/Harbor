"""Mail actions, done inside the service on Linux (the Mac app does them through Mail).

Each handler takes the payload service/assistant/outbox.py would have published and returns
the final answer in the outbox's own words:

  {"ok": True,  "status": "succeeded",     "dispatch_started": True,  ...receipt}
  {"ok": False, "status": "not_attempted", "dispatch_started": False, "error": sentence}
  {"ok": False, "status": "unknown",       "dispatch_started": True,  "error": sentence}

`not_attempted` is only ever said with proof (providers/mail/base.py, `Commit`). A send that
times out, is cancelled or fails in a way nobody planned for after that point is `unknown`,
and no handler sends anything twice.
"""
from __future__ import annotations

import asyncio

from service.providers.mail import accounts, compose
from service.providers.mail.base import (SEND, SUCCEEDED, Account, Commit, MailError, MessageGone, Outgoing, Provider,
                                         SendResult, not_attempted, unknown)

SEND_TIMEOUT_S = 60.0
PREPARE_TIMEOUT_S = 20.0

SENDS = ("send_email", "reply_to_email", "forward_email")

_NO_SENDER = "No connected email account can send. Connect one, or allow sending, in Settings."
_WHICH_SENDER = "Several of your email accounts can send. Choose which one sends new mail in Settings."
_NOT_FOUND = "Harbor couldn't find that email (it may have been moved or deleted), so nothing was sent."
_AMBIGUOUS = ("That email is in more than one of your accounts, so Harbor couldn't tell which one should send, "
              "and nothing was sent.")

# Sends whose caller stopped waiting: held so the running thread's task is never collected.
_left: set[asyncio.Task] = set()


def _no(error: str, reason: str = "") -> dict:
    return {"ok": False, "status": "not_attempted", "dispatch_started": False, "error": error,
            **({"reason": reason} if reason else {})}


def _answer(result: SendResult, **receipt) -> dict:
    if result.status == SUCCEEDED:
        return {"ok": True, "status": "succeeded", "dispatch_started": True, **receipt}
    if result.status == "not_attempted":
        return _no(result.error or "Nothing was sent.", result.reason)
    return {"ok": False, "status": "unknown", "dispatch_started": True, "error": result.error or unknown().error}


def _keep(task: asyncio.Task) -> None:
    _left.add(task)

    def done(finished: asyncio.Task) -> None:
        _left.discard(finished)
        if not finished.cancelled():
            finished.exception()          # read, so it is never reported as unhandled
    task.add_done_callback(done)


async def deliver(provider: Provider, outgoing: Outgoing, *, timeout: float | None = None) -> SendResult:
    """Hand one message to its provider, once, and say what is known about the outcome."""
    commit = Commit()
    task = asyncio.ensure_future(provider.send(outgoing, commit))
    _keep(task)
    try:
        result = await asyncio.wait_for(asyncio.shield(task), SEND_TIMEOUT_S if timeout is None else timeout)
    except asyncio.CancelledError:
        commit.abandon()                  # the caller reports a stopped send as unknown
        raise
    except (TimeoutError, asyncio.TimeoutError):
        if commit.abandon():
            return not_attempted("Your mail server didn't answer in time, so nothing was sent.", "timeout")
        return unknown()
    except Exception:  # noqa: BLE001 - whatever went wrong, only `commit` knows if it left
        if commit.abandon():
            return not_attempted("Harbor couldn't send this email, so nothing was sent.", "failed")
        return unknown()
    if result.status == SUCCEEDED and not commit.begun:
        return unknown()                  # a provider that skipped the line proves nothing
    return result


# --- finding the account and the message ---------------------------------------------------

def _sender(payload: dict) -> Account | dict:
    """The account new mail goes from, or the refusal to return."""
    wanted = str(payload.get("account") or "").strip().lower()
    everyone = accounts.everyone()
    if wanted:
        account = next((a for a in everyone.values() if wanted in (i.lower() for i in a.identities)), None)
        if account is None:
            return _no("That sending address isn't connected, so nothing was sent.", "not_connected")
    else:
        account = accounts.default_sender()
        if account is None:
            able = [a for a in everyone.values() if SEND in a.capabilities and not a.auth_expired]
            return _no((_WHICH_SENDER if able else _NO_SENDER) + " Nothing was sent.",
                       "choose_sender" if able else "scope_missing_send")
    return _can_send(account) or account


def new_mail_sender() -> Account | str:
    """The account a new email would go from now, for its card, or the sentence why there is none."""
    account = _sender({})
    return account["error"] if isinstance(account, dict) else account


def _can_send(account: Account) -> dict | None:
    if account.auth_expired:
        return _no(f"The sign-in for {account.address} has expired. Reconnect it in Settings. Nothing was sent.",
                   "signin_expired")
    if SEND not in account.capabilities:
        return _no(f"Harbor isn't allowed to send from {account.address}. Allow sending in Settings. Nothing was sent.",
                   "scope_missing_send")
    return None


def _holders(message_id: str) -> list[str]:
    """Connected accounts whose cached mail holds this Message-ID."""
    from service.tools import email_tools
    wanted = email_tools._norm_mid(message_id)
    everyone = accounts.everyone()
    rows = [*email_tools.header_rows(), *email_tools._parse_raw()]
    return sorted({str(r.get("account") or "").lower() for r in rows
                   if email_tools._norm_mid(str(r.get("message_id") or "")) == wanted} & set(everyone))


async def _find(message_id: str, account: str = "") -> tuple[Account, Provider, dict]:
    """The message and the account it is in. MailError with a sentence when it can't be told."""
    everyone = accounts.everyone()
    account = str(account or "").strip().lower()
    if account:
        if account not in everyone:
            raise MailError("That account isn't connected.", "not_connected")
        names = [account]
    else:
        names = _holders(message_id) or sorted(everyone)
    found: list[tuple[Account, Provider, dict]] = []
    problem: MailError | None = None
    for name in names:
        try:
            provider = accounts.provider(name)
            message = await provider.find(message_id)
        except MailError as exc:
            problem = exc
            continue
        if message is not None:
            found.append((everyone[name], provider, message))
    if problem is not None and len(names) > 1 and not account:
        # One account couldn't be read, so "only one has it" isn't known.
        raise problem
    if len(found) > 1:
        raise MailError(_AMBIGUOUS, "ambiguous")
    if not found:
        raise problem or MessageGone(_NOT_FOUND)
    return found[0]


async def _found(payload: dict) -> tuple[Account, Provider, dict] | dict:
    try:
        return await asyncio.wait_for(_find(str(payload.get("message_id") or ""), str(payload.get("account") or "")),
                                      PREPARE_TIMEOUT_S)
    except MailError as exc:
        text = str(exc)
        return _no(text if text.endswith("sent.") else f"{text.rstrip('.')}. Nothing was sent.", exc.kind)
    except (TimeoutError, asyncio.TimeoutError):
        return _no("Your mail server didn't answer in time, so nothing was sent.", "timeout")


def _refresh(provider: Provider, part: str) -> None:
    """Read the changed part again soon. Best effort, after the answer is settled."""
    async def later() -> None:
        try:
            await provider.sync(part)
        except Exception:  # noqa: BLE001 - the sync loop gets there anyway
            pass
    _keep(asyncio.ensure_future(later()))


def _checked(outgoing: Outgoing, *, to: list[str], cc: list[str], subject: str, sender: str) -> str:
    """"" when the finished message says exactly what was approved."""
    data = compose.wire_bytes(outgoing)
    wanted = {compose.wire_address(a) for a in (*to, *cc)}
    if set(outgoing.recipients) != wanted or not compose.same_as_approved(
            data, sender=sender, to=to, cc=cc, subject=subject):
        return "The finished email didn't match what you approved, so nothing was sent."
    return ""


# --- handlers --------------------------------------------------------------------------------

async def send_email(payload: dict) -> dict:
    account = _sender(payload)
    if isinstance(account, dict):
        return account
    to, cc = [str(a) for a in payload.get("to") or []], [str(a) for a in payload.get("cc") or []]
    subject = str(payload.get("subject") or "")
    wanted = str(payload.get("account") or "").strip().lower()
    sender = next((i for i in account.identities if i.lower() == wanted), account.address)
    try:
        outgoing = compose.new_mail(account, to=to, cc=cc, subject=subject, body=str(payload.get("body") or ""),
                                    sender=sender)
        if problem := _checked(outgoing, to=to, cc=cc, subject=subject, sender=sender):
            return _no(problem, "mismatch")
        provider = accounts.provider(account.address)
    except (compose.ComposeError, MailError) as exc:
        return _no(str(exc), "compose")
    result = await deliver(provider, outgoing)
    if result.status == SUCCEEDED:
        _refresh(provider, "sent")
    return _answer(result, account=account.address, message_id=str(outgoing.message["Message-ID"]))


async def prepare_email_reply(payload: dict) -> dict:
    """The envelope a reply would go out with. Sends nothing."""
    found = await _found(payload)
    if isinstance(found, dict):
        return found
    account, _provider, original = found
    if refusal := _can_send(account):
        return refusal
    if (wanted := str(payload.get("account_id") or "").lower()) and wanted != account.address:
        return _no("That email is in a different account. Nothing was sent.", "identity_changed")
    try:
        envelope = compose.reply_envelope(account, original, str(payload.get("body") or ""),
                                          reply_all=payload.get("reply_all") is True,
                                          message_id=str(payload.get("message_id") or ""))
    except compose.ComposeError as exc:
        return _no(str(exc), "compose")
    return {"ok": True, "reply": envelope}


async def reply_to_email(payload: dict) -> dict:
    from service.tasks.reply_contract import envelope_matches, validate_envelope
    approved = validate_envelope(payload.get("expected_reply"))
    if approved is None or approved["message_id"] != payload.get("message_id") or approved["content"] != payload.get("body"):
        return _no("This reply was never approved, so nothing was sent.", "mismatch")
    found = await _found({"message_id": approved["message_id"], "account": approved["account"]})
    if isinstance(found, dict):
        return found
    account, provider, original = found
    if refusal := _can_send(account):
        return refusal
    try:
        # Worked out again from the message as it is now: anything that moved since the
        # person approved stops the reply here.
        fresh = compose.reply_envelope(account, original, approved["content"], message_id=approved["message_id"],
                                       reply_all=payload.get("reply_all") is True)
        if not envelope_matches(fresh, approved):
            return _no("That email or its recipients changed since you approved this reply, so nothing was sent.",
                       "recipients_changed")
        outgoing = compose.reply(account, approved, original)
        if problem := _checked(outgoing, to=approved["to"], cc=approved["cc"], subject=approved["subject"],
                               sender=approved["from"]):
            return _no(problem, "mismatch")
    except compose.ComposeError as exc:
        return _no(str(exc), "compose")
    result = await deliver(provider, outgoing)
    if result.status == SUCCEEDED:
        _refresh(provider, "sent")
    return _answer(result, accepted=True, reply=approved)


async def forward_email(payload: dict) -> dict:
    found = await _found(payload)
    if isinstance(found, dict):
        return found
    account, provider, original = found
    if refusal := _can_send(account):
        return refusal
    to = [str(a) for a in payload.get("to") or []]
    try:
        raw = await asyncio.wait_for(provider.raw(str(original.get("id") or ""), compose.MAX_SEND_BYTES),
                                     PREPARE_TIMEOUT_S * 2)
        outgoing = await asyncio.to_thread(compose.forward, account, original, raw, to=to,
                                           note=str(payload.get("body") or ""))
        problem = await asyncio.to_thread(_checked, outgoing, to=to, cc=[], subject=str(outgoing.message["Subject"]),
                                          sender=compose._sender_identity(account, original))
        if problem:
            return _no(problem, "recipients_changed")
    except (TimeoutError, asyncio.TimeoutError):
        return _no("Your mail server didn't hand over the original in time, so nothing was sent.", "timeout")
    except compose.ComposeError as exc:
        return _no(str(exc), "compose")
    except MailError as exc:
        return _no(f"{str(exc).rstrip('.')}. Nothing was sent.", exc.kind)
    result = await deliver(provider, outgoing)
    if result.status == SUCCEEDED:
        _refresh(provider, "sent")
    return _answer(result, forward={"message_id": str(payload.get("message_id") or ""), "to": to})


async def _triage(payload: dict, operation: str, on: bool) -> dict:
    try:
        account, provider, _message = await asyncio.wait_for(
            _find(str(payload.get("message_id") or ""), str(payload.get("account") or "")), PREPARE_TIMEOUT_S)
        await asyncio.wait_for(provider.triage(str(payload.get("message_id") or ""), operation, on), SEND_TIMEOUT_S)
    except MailError as exc:
        return {"ok": False, "error": str(exc).replace(", and nothing was sent", "").replace(", so nothing was sent", "")}
    except (TimeoutError, asyncio.TimeoutError):
        return {"ok": False, "error": "Your mail server didn't answer in time. Check the email before trying again."}
    _refresh(provider, "headers")
    return {"ok": True, "account": account.address}


async def archive_email(payload: dict) -> dict:
    return await _triage(payload, "archive", True)


async def mark_email_read(payload: dict) -> dict:
    return await _triage(payload, "read", payload.get("read") is True)


async def flag_email(payload: dict) -> dict:
    return await _triage(payload, "flag", payload.get("flagged") is True)


HANDLERS = {"send_email": send_email, "prepare_email_reply": prepare_email_reply, "reply_to_email": reply_to_email,
            "forward_email": forward_email, "archive_email": archive_email, "mark_email_read": mark_email_read,
            "flag_email": flag_email}


def for_outbox(handler):
    """`handler` as service/linux/executors.py runs it. There a returned dict can't prove
    that nothing was sent; only raising NotAttempted can, so each refusal is raised."""
    async def run(event: dict) -> dict:
        result = await handler(event)
        if result.get("status") == "not_attempted":
            from service.linux import executors
            raise executors.NotAttempted(result["error"])
        return result
    return run


def register() -> None:
    from service.linux import executors
    for kind, handler in HANDLERS.items():
        executors.register(kind, for_outbox(handler) if kind in SENDS else handler)
