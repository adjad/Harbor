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
import hashlib
import logging
import time

from service.providers.mail import accounts, compose, parse
from service.providers.mail.base import (MOST_COPIES, SEND, SUCCEEDED, Account, Commit, MailError, MessageGone,
                                         Outgoing, Provider, SendResult, not_attempted, unknown)

SEND_TIMEOUT_S = 60.0
PREPARE_TIMEOUT_S = 20.0
# No send starts later than this after it was asked for. Under outbox.DEFAULT_TIMEOUT_S, so a send
# that didn't start is answered with "nothing was sent" while somebody is still listening.
START_WITHIN_S = 40.0
# Fetching the email a forward's card is about, before there is a card.
FORWARD_PREPARE_S = 40.0

SENDS = ("send_email", "reply_to_email", "forward_email")
_log = logging.getLogger(__name__)

_STOPPED = "Harbor couldn't send this email, so nothing was sent."
_NO_SENDER = "No connected email account can send. Connect one, or allow sending, in Settings."
_WHICH_SENDER = "Several of your email accounts can send. Choose which one sends new mail in Settings."
_NOT_FOUND = "Harbor couldn't find that email (it may have been moved or deleted), so nothing was sent."
_NO_ACCOUNT = "Harbor couldn't tell which account this email should go out from, so nothing was sent."
_TWINS = ("Your mailbox has different emails that carry the same ID, so Harbor can't be sure which one you mean, "
          "and nothing was sent.")
_FORWARD_CHANGED = "That email isn't the one you approved any more, so nothing was sent. Ask for the forward again."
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
        return {**_no(result.error or "Nothing was sent.", result.reason),
                **({"never_left": True} if result.never_left else {})}
    return {"ok": False, "status": "unknown", "dispatch_started": True, "error": result.error or unknown().error}


def _keep(task: asyncio.Task) -> None:
    _left.add(task)

    def done(finished: asyncio.Task) -> None:
        _left.discard(finished)
        if not finished.cancelled():
            finished.exception()          # read, so it is never reported as unhandled
    task.add_done_callback(done)


class Request:
    """Whether one send may still start: until START_WITHIN_S after it was asked for, and never
    once whoever asked has been answered (executors.Start decides that race). A person who was
    told nothing was sent, and sends again, must not end up with two."""

    def __init__(self):
        from service.linux import executors
        self.start = executors.start()
        self.end = time.monotonic() + START_WITHIN_S

    def left(self, most: float) -> float:
        return max(0.0, min(most, self.end - time.monotonic()))

    def wanted(self) -> bool:
        return time.monotonic() < self.end and self.start.begin()


def _stopped(commit: Commit, request: Request | None) -> bool:
    """Give this send up, for whoever else could still start it too. True is proof that it hadn't
    started and never will; anything else is unknown."""
    here = commit.abandon()
    everywhere = request is None or request.start.give_up()
    return here and everywhere


async def deliver(provider: Provider, outgoing: Outgoing, *, timeout: float | None = None,
                  request: Request | None = None) -> SendResult:
    """Hand one message to its provider, once, and say what is known about the outcome."""
    commit = Commit(request.wanted if request else None)
    most = SEND_TIMEOUT_S if timeout is None else timeout
    until = time.monotonic() + most
    task = asyncio.ensure_future(provider.send(outgoing, commit))
    _keep(task)
    try:
        if request is not None:
            await asyncio.wait({task}, timeout=request.left(most))
            if not task.done() and _stopped(commit, request):
                return not_attempted("Your mail server didn't answer in time, so nothing was sent.", "timeout")
        result = await asyncio.wait_for(asyncio.shield(task), max(0.0, until - time.monotonic()))
    except asyncio.CancelledError:
        _stopped(commit, request)         # the caller reports a stopped send as unknown
        raise
    except (TimeoutError, asyncio.TimeoutError):
        if _stopped(commit, request):
            return not_attempted("Your mail server didn't answer in time, so nothing was sent.", "timeout")
        return unknown()
    except Exception:  # noqa: BLE001 - whatever went wrong, only `commit` knows if it left
        if _stopped(commit, request):
            return not_attempted("Harbor couldn't send this email, so nothing was sent.", "failed")
        return unknown()
    if result.status == SUCCEEDED and not commit.begun:
        return unknown()                  # a provider that skipped the line proves nothing
    if result.status == "not_attempted" and not _stopped(commit, request) and not result.never_left:
        # A refusal after the line isn't proof: the server had the email.
        return unknown()
    return result


# --- finding the account and the message ---------------------------------------------------

def _sender(payload: dict) -> Account | dict:
    """The account this new email was approved to go out from, or the refusal to return. There is
    no falling back to a default here: what no card named doesn't go."""
    wanted = str(payload.get("account") or "").strip().lower()
    if not wanted:
        return _no(_NO_ACCOUNT, "no_account")
    account = next((a for a in accounts.everyone().values() if wanted in (i.lower() for i in a.identities)), None)
    if account is None:
        return _no("That sending address isn't connected, so nothing was sent.", "not_connected")
    return _can_send(account) or account


def new_mail_sender() -> Account | str:
    """The account a new email would go from now, for its card, or the sentence why there is none."""
    account = accounts.default_sender()
    if account is None:
        able = [a for a in accounts.everyone().values() if SEND in a.capabilities and not a.auth_expired]
        return (_WHICH_SENDER if able else _NO_SENDER) + " Nothing was sent."
    refusal = _can_send(account)
    return refusal["error"] if refusal else account


def _can_send(account: Account) -> dict | None:
    if account.auth_expired:
        return _no(f"The sign-in for {account.address} has expired. Reconnect it in Settings. Nothing was sent.",
                   "signin_expired")
    if SEND not in account.capabilities:
        return _no(f"Harbor isn't allowed to send from {account.address}. Allow sending in Settings. Nothing was sent.",
                   "scope_missing_send")
    return None


def holders(message_id: str) -> list[str]:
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
        names = holders(message_id) or sorted(everyone)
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
    request = Request()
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
    result = await deliver(provider, outgoing, request=request)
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
    request = Request()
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
    result = await deliver(provider, outgoing, request=request)
    if result.status == SUCCEEDED:
        _refresh(provider, "sent")
    return _answer(result, accepted=True, reply=approved)


def _fingerprint(provider: Provider, raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest() if provider.exact_raw else compose.content_digest(raw)


async def _one_copy(provider: Provider, message_id: str) -> tuple[str, bytes] | None:
    """(the provider's id, the bytes) of the one email with this Message-ID in this mailbox, or
    None. MailError when there are several that say different things."""
    ids = await provider.copies(message_id)
    if len(ids) > MOST_COPIES:
        raise MailError(_TWINS, "ambiguous")
    found: list[tuple[str, bytes]] = []
    for one in ids:
        try:
            found.append((one, await provider.raw(one, compose.MAX_SEND_BYTES)))
        except MessageGone:
            continue
    said = {await asyncio.to_thread(compose.content_digest, raw) for _id, raw in found} if len(found) > 1 else set()
    if len(said) > 1:
        raise MailError(_TWINS, "ambiguous")
    return found[0] if found else None


FORWARD_FIELDS = ("message_id", "account", "from", "provider_id", "fingerprint", "subject", "sender", "date")


def valid_forward(value: object) -> dict | None:
    """What prepare_forward made, or None for anything else."""
    if not isinstance(value, dict) or any(not isinstance(value.get(k), str) for k in FORWARD_FIELDS):
        return None
    if any(not value[k].strip() for k in FORWARD_FIELDS[:5]):
        return None
    if any(not isinstance(value.get(k), list) or any(not isinstance(v, str) for v in value[k]) for k in ("to", "files")):
        return None
    return {k: value[k] for k in (*FORWARD_FIELDS, "to", "files")} if value["to"] else None


async def _prepare_forward(message_id: str, to: list[str], note: str) -> dict:
    everyone = accounts.everyone()
    names = holders(message_id) or sorted(everyone)
    found: list[tuple[Account, Provider, str, bytes]] = []
    problem: MailError | None = None
    for name in names:
        try:
            provider = accounts.provider(name)
            copy = await _one_copy(provider, message_id)
        except MailError as exc:
            if exc.kind == "ambiguous":
                raise
            problem = exc
            continue
        if copy is not None:
            found.append((everyone[name], provider, *copy))
    if problem is not None and len(names) > 1:
        raise problem                       # "only one has it" isn't known
    if len(found) > 1:
        raise MailError(_AMBIGUOUS, "ambiguous")
    if not found:
        raise problem or MessageGone(_NOT_FOUND)
    account, provider, provider_id, raw = found[0]
    if refusal := _can_send(account):
        raise MailError(refusal["error"], "refused")
    original = await asyncio.to_thread(parse.gmail_shape, raw, id=provider_id, ts=0.0)
    # Built once now, so what can't be forwarded never gets a card.
    built = await asyncio.to_thread(compose.forward, account, original, raw, to=to, note=note)
    await asyncio.to_thread(compose.wire_bytes, built)          # its size as it would go out
    return {"message_id": message_id, "account": account.address, "from": compose.sender_identity(account, original),
            "provider_id": provider_id, "fingerprint": await asyncio.to_thread(_fingerprint, provider, raw),
            "subject": compose.decoded(original, "Subject"), "sender": compose.decoded(original, "From"),
            "date": compose.decoded(original, "Date"), "to": to, "files": compose.file_names(original)}


async def prepare_forward(message_id: str, to: list[str], note: str = "") -> dict | str:
    """The exact email a forward would carry, for its card, or the sentence why there is none. The
    email is fetched and fingerprinted here, and forward_email sends that one or nothing."""
    try:
        return await asyncio.wait_for(_prepare_forward(message_id, to, note), FORWARD_PREPARE_S)
    except (compose.ComposeError, MailError) as exc:
        text = str(exc)
        return text if "othing was sent" in text else f"{text.rstrip('.')}. Nothing was sent."
    except (TimeoutError, asyncio.TimeoutError):
        return "Your mail server didn't hand over that email in time, so nothing was sent."


async def forward_email(payload: dict) -> dict:
    request = Request()
    approved = valid_forward(payload.get("expected_forward"))
    to = [str(a) for a in payload.get("to") or []]
    if approved is None or approved["message_id"] != payload.get("message_id") or approved["to"] != to:
        return _no("This forward was never approved, so nothing was sent.", "mismatch")
    account = accounts.everyone().get(approved["account"])
    if account is None:
        return _no("That account isn't connected, so nothing was sent.", "not_connected")
    if refusal := _can_send(account):
        return refusal
    try:
        provider = accounts.provider(account.address)
        # The very message the card was made from, by the mailbox's own id: never looked up by
        # Message-ID again, which anyone can put on another email.
        raw = await asyncio.wait_for(provider.raw(approved["provider_id"], compose.MAX_SEND_BYTES),
                                     request.left(PREPARE_TIMEOUT_S * 2))
        if await asyncio.to_thread(_fingerprint, provider, raw) != approved["fingerprint"]:
            return _no(_FORWARD_CHANGED, "changed")
        original = await asyncio.to_thread(parse.gmail_shape, raw, id=approved["provider_id"], ts=0.0)
        outgoing = await asyncio.to_thread(compose.forward, account, original, raw, to=to,
                                           note=str(payload.get("body") or ""))
        problem = await asyncio.to_thread(_checked, outgoing, to=to, cc=[], sender=approved["from"],
                                          subject=compose.forward_subject(approved["subject"]))
        if problem:
            return _no(problem, "recipients_changed")
    except MessageGone:
        return _no("That email was moved or deleted since you approved this, so nothing was sent. "
                   "Ask for the forward again.", "not_found")
    except (TimeoutError, asyncio.TimeoutError):
        return _no("Your mail server didn't hand over the original in time, so nothing was sent.", "timeout")
    except compose.ComposeError as exc:
        return _no(str(exc), "compose")
    except MailError as exc:
        return _no(f"{str(exc).rstrip('.')}. Nothing was sent.", exc.kind)
    result = await deliver(provider, outgoing, request=request)
    if result.status == SUCCEEDED:
        _refresh(provider, "sent")
    return _answer(result, forward={"message_id": approved["message_id"], "to": to})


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
        from service.linux import executors
        try:
            result = await handler(event)
        except executors.NotAttempted:
            raise
        except Exception as exc:  # noqa: BLE001 - before begin() it is proof; after it, unknown
            # A send that never began is never unknown. give_up() also stops anything this
            # left behind from beginning later; when it says False, the email may have gone.
            if executors.start().give_up():
                _log.warning("%s stopped before it began, so nothing was sent: %s", event.get("type"),
                             executors.where(exc))
                raise executors.NotAttempted(_STOPPED) from exc
            raise
        if result.get("status") == "not_attempted":
            # After begin() a plain NotAttempted counts as unknown (executors.py).
            raise (executors.HandOverFailed if result.get("never_left") else executors.NotAttempted)(result["error"])
        return result
    return run


def register(checks: dict | None = None) -> None:
    """Make these the Linux executors. `checks` gives a kind its can_run, which says whether an
    account could do it now (service/linux/features/mail.py)."""
    from service.linux import executors
    checks = checks or {}
    for kind, handler in HANDLERS.items():
        if kind in SENDS:                 # each one's provider calls commit.begin(), which asks begin()
            executors.register(kind, for_outbox(handler), calls_begin=True, can_run=checks.get(kind))
        else:
            executors.register(kind, handler, can_run=checks.get(kind))
