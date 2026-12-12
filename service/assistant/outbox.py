"""Native action bridge. Outbound communications remain transient and never
replay. Calendar actions have persistent identities, exclusive native claims,
and receipts reconciled before the waiting tool reports success."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import uuid
import time
from typing import Callable

from service.assistant.hub import hub
from service.linux import executors

_log = logging.getLogger(__name__)

# Long enough for the app to run an AppleScript against a cold Mail.app (which
# `tell application "Mail"` may have to launch first), short enough that a
# non-responding app doesn't hold the whole agent turn open.
DEFAULT_TIMEOUT_S = 45.0

# How long an action waits for the app to finish re-subscribing to its event
# stream. The app's routine reconnect gap is a 3s back-off plus connect time;
# an action approved inside that gap used to fail as "not connected".
RECONNECT_GRACE_S = 8.0

# What reaches another person, and what changes Calendar or Reminders. On Linux only an
# executor (service/linux/executors.py) may do either; the shell is never asked to.
OUTBOUND = frozenset({"send_email", "send_message", "forward_email", "reply_to_email",
                      # send_chat's WhatsApp adapter, sent by the app (WhatsAppSender.swift).
                      "send_whatsapp"})
_CALENDAR = frozenset({"create_calendar_event", "delete_calendar_event", "move_calendar_event",
                       "cancel_calendar_event"})
_REMINDERS = frozenset({"create_reminder", "update_reminder", "complete_reminder", "delete_reminder"})
NATIVE = _CALENDAR | _REMINDERS

_pending: dict[str, asyncio.Future] = {}
_pending_waiters: dict[str, int] = {}

# The one native failure taken as proof that nothing was sent: macOS refused
# the Apple Event (TCC -1743) before Mail or Messages saw it, which the app
# reports as this fixed code. Error text is never read for it, and every other
# native failure of a send stays "unknown".
_AUTOMATION_DENIED = "automation_denied"


def _automation_refusal(event_type: str, result) -> str | None:
    """Host-written guidance when macOS refused to let Harbor control the sending
    app, else None. Nothing from the native error text is passed on."""
    if not (isinstance(result, dict) and result.get("ok") is False and "status" not in result
            and type(result.get("refusal")) is str and result["refusal"] == _AUTOMATION_DENIED):
        return None
    app = {"send_message": "Messages", "send_whatsapp": "WhatsApp"}.get(event_type, "Mail")
    if app == "Mail":
        try:
            # Ask shows its own "Allow…" button for this kind under the reply.
            from service.tools import access_needed
            access_needed.need("email", "mail_automation")
        except Exception:  # noqa: BLE001 — the button is a convenience, never the outcome
            pass
    return (f"Harbor isn't allowed to control {app}, so nothing was sent. Turn on {app} for Harbor in "
            "System Settings > Privacy & Security > Automation, then try again.")


# A forward stops at one of its own checks before Mail's `send`
# (MailActionScript.preSendCheck): the app names which, never Mail's text, and
# the words below are written here. Nothing was sent, so the result is
# not_attempted rather than unknown. Every other failure stays unknown.
_CHECKED_BEFORE_SEND = "checked_before_send"
_PRE_SEND_CHECKS = {
    "not_found": "Harbor couldn't find that email in Mail's inbox (it may have been moved), so nothing was sent.",
    "lost_original": "Mail didn't keep the original email in the forward, so nothing was sent.",
    "recipients_changed": "Mail changed the forward's recipients, so nothing was sent.",
    "identity_changed": "Mail picked a sending address outside the email's account, so nothing was sent.",
    "note_drops_attachments": ("Mail drops an email's attachments when a note is added to the forward, "
                               "so nothing was sent. Forward it without a note to keep them."),
    "ambiguous": ("That email is in more than one of your Mail accounts' inboxes, so Harbor couldn't tell "
                  "which account should forward it, and nothing was sent."),
}


def _pre_send_refusal(event_type: str, result) -> str | None:
    if not (event_type == "forward_email" and isinstance(result, dict) and result.get("ok") is False
            and "status" not in result and result.get("refusal") == _CHECKED_BEFORE_SEND):
        return None
    check = result.get("check")
    return _PRE_SEND_CHECKS.get(check) if type(check) is str else None


def _reminder_base_action_id(event_type: str, payload: dict) -> str | None:
    try:
        semantic = json.dumps({"type": event_type, "payload": payload},
                              sort_keys=True, allow_nan=False)
    except (TypeError, ValueError):
        return None
    return "reminder:" + hashlib.sha256(semantic.encode()).hexdigest()[:32]


def _generation(base_action_id: str, row: dict) -> int:
    identifier = row["payload"]["action_id"]
    if identifier == base_action_id:
        return 0
    suffix = identifier.removeprefix(base_action_id + ":")
    return int(suffix) if suffix.isdecimal() else -1


def reminder_create_fallback_allowed(payload: dict) -> bool:
    """True only when no native create for this exact reminder may exist.

    A Harbor-only fallback must never twin a native item, so any earlier
    generation that is unclaimed, claimed without a receipt, unknown, or
    succeeded and still present blocks it. Only a verified pre-write failure
    or a create retired by a later verified complete/delete allows it.
    """
    base_action_id = _reminder_base_action_id("create_reminder", payload)
    if base_action_id is None:
        return False
    try:
        attempts = hub.store.reminder_actions_by_prefix(base_action_id)
    except Exception:  # noqa: BLE001
        return False
    if not attempts:
        return True
    previous = max(attempts, key=lambda row: _generation(base_action_id, row))
    result = previous["result"]
    if not result:
        return False
    if result.get("status") == "failed":
        return True
    if result.get("status") == "succeeded":
        try:
            return hub.store.reminder_create_retry_state(previous) == "retired"
        except Exception:  # noqa: BLE001
            return False
    return False


async def app_connected(grace: float | None = None, *, via=None) -> bool:
    """True when the app is subscribed, allowing for its routine reconnect.

    On Linux also when this service carries out actions itself, and never after a wait: no
    app is about to reconnect. request() still refuses an action that has no executor; ask
    executors.available(kind) about one of them."""
    channel = hub if via is None else via
    if channel.has_subscribers:
        return True
    if executors.in_service():
        return executors.available()
    wait = getattr(channel, "wait_for_subscriber", None)
    if wait is None:
        return False
    return await wait(RECONNECT_GRACE_S if grace is None else grace)


async def request(event_type: str, payload: dict,
                  timeout: float = DEFAULT_TIMEOUT_S, *, idempotency_key: str | None = None,
                  before_dispatch: Callable[[], str | None] | None = None) -> dict:
    from service import diagnostics
    standalone = diagnostics.current_id() is None
    with diagnostics.span("native") as trace:
        trace.event("requested", component="native", native_operation=event_type)
        result = (await _request(event_type, payload, timeout) if idempotency_key is None and before_dispatch is None else
                  await _request(event_type, payload, timeout, idempotency_key=idempotency_key,
                                 before_dispatch=before_dispatch))
        outcome = "succeeded" if result.get("ok") is True else "unknown" if result.get("status") == "unknown" else "failed"
        trace.event("result", component="native", ok=result.get("ok") is True, native_outcome=outcome)
        if standalone and outcome != "succeeded":
            trace.finish("unknown" if outcome == "unknown" else "failed")
        return result


async def _request(event_type: str, payload: dict,
                   timeout: float = DEFAULT_TIMEOUT_S, *, idempotency_key: str | None = None,
                   before_dispatch: Callable[[], str | None] | None = None) -> dict:
    """Ask the app to do something and wait for its result.

    Returns {"ok": bool, "error": str, ...}. Cancellation propagates.
    """
    calendar = event_type in _CALENDAR
    reminder = event_type in _REMINDERS
    native = calendar or reminder
    outbound = event_type in OUTBOUND
    in_service = executors.handler(event_type)      # always None on a Mac
    if in_service is None and (native or outbound) and executors.in_service():
        return {"ok": False, "status": "not_attempted" if outbound else "failed",
                **({"dispatch_started": False} if outbound else {}), "error": executors.NOTHING_SET_UP}
    capture_id = None
    if idempotency_key is not None:
        # Only the private capture path supplies a durable semantic key. A key
        # can never be repurposed for another payload, even across restarts.
        if (event_type != "create_calendar_event" or not isinstance(idempotency_key, str)
                or not idempotency_key.startswith("capture:") or len(idempotency_key) > 200):
            return {"ok": False, "status": "failed", "error": "Invalid Calendar capture identity"}
        capture_id = "calendar-capture:" + hashlib.sha256(idempotency_key.encode()).hexdigest()
        try:
            # Every generation of this capture, newest last. Like a reminder, a verified
            # pre-write failure (access denied, expired before execution) is tried again
            # under the next generation; a success or an unknown outcome never is.
            attempts = hub.store.reminder_actions_by_prefix(capture_id)
            previous = max(attempts, key=lambda row: _generation(capture_id, row)) if attempts else None
            expected = hub.store.calendar_payload(event_type, {
                "type": event_type, "action_id": previous["payload"]["action_id"] if previous else capture_id,
                **payload})
            if previous:
                if previous["payload"] != expected:
                    return {"ok": False, "status": "failed", "error": "Calendar capture identity changed"}
                if previous["result"] and previous["result"].get("status") != "failed":
                    return previous["result"]
                if previous["claim_token"] and not previous["result"]:
                    return {"ok": False, "status": "unknown", "error": "Prior Calendar capture is unconfirmed"}
                capture_id = (capture_id + ":" + str(_generation(capture_id, previous) + 1) if previous["result"]
                              else previous["payload"]["action_id"])
        except Exception:
            return {"ok": False, "status": "failed", "error": "Calendar capture claim store is unavailable"}
    if outbound:
        # Only the host can prove a send never reached publication. Native
        # error text (or an echoed status) cannot supply that proof afterward.
        if in_service is None and not await app_connected():
            return {"ok": False, "status": "not_attempted", "dispatch_started": False,
                    "error": "Harbor app is not connected; nothing was sent"}
        try:
            if not isinstance(payload, dict) or {"type", "action_id"} & payload.keys():
                raise ValueError("invalid outbound payload")
            json.dumps(payload, allow_nan=False)
        except (TypeError, ValueError, OverflowError):
            return {"ok": False, "status": "not_attempted", "dispatch_started": False,
                    "error": "Invalid outbound action payload; nothing was sent"}
    if native and in_service is None and not await app_connected():
        return {"ok": False, "error": ("Harbor app is not connected; Calendar was not changed"
                                        if calendar else "Harbor app is not connected; Reminders was not changed")}
    if reminder:
        # Stable across process restart and a user's immediate retry. An
        # uncertain native write must keep its original action identity; a
        # fresh random ID could otherwise create a second Reminders item.
        base_action_id = _reminder_base_action_id(event_type, payload)
        if base_action_id is None:
            return {"ok": False, "error": "Invalid reminder action payload"}
        try:
            attempts = hub.store.reminder_actions_by_prefix(base_action_id)
        except Exception:  # noqa: BLE001
            return {"ok": False, "error": "Reminder claim store is unavailable; nothing was sent"}
        def generation(row: dict) -> int:
            return _generation(base_action_id, row)
        previous = max(attempts, key=generation) if attempts else None
        if previous:
            if previous["result"] and previous["result"]["status"] == "succeeded":
                if event_type == "create_reminder":
                    try:
                        current = hub.store.reminder_create_retry_state(previous)
                    except Exception:  # noqa: BLE001
                        return {"ok": False, "error": "Reminder state is unavailable; nothing was sent"}
                    if current == "present":
                        return previous["result"]
                    if current != "retired":
                        return {"ok": False, "error":
                                "Prior reminder state is uncertain; check it before creating again"}
                    action_id = base_action_id + ":" + str(generation(previous) + 1)
                elif event_type == "update_reminder":
                    try:
                        current = hub.store.reminder_update_state(payload)
                    except Exception:  # noqa: BLE001
                        return {"ok": False, "error": "Reminder state is unavailable; nothing was sent"}
                    if current == "desired":
                        return previous["result"]
                    if current != "expected":
                        return {"ok": False, "error":
                                "Exact reminder state changed; refresh it before another update"}
                    action_id = base_action_id + ":" + str(generation(previous) + 1)
                elif event_type in {"complete_reminder", "delete_reminder"}:
                    try:
                        current = hub.store.reminder_terminal_retry_state(event_type, payload)
                    except Exception:  # noqa: BLE001
                        return {"ok": False, "error": "Reminder state is unavailable; nothing was sent"}
                    if current == "desired":
                        return previous["result"]
                    if current != "expected":
                        return {"ok": False, "error":
                                "Exact reminder state changed; refresh it before retrying"}
                    action_id = base_action_id + ":" + str(generation(previous) + 1)
                else:
                    return previous["result"]
            elif previous["result"] and previous["result"]["status"] == "unknown":
                return previous["result"]
            running_here = in_service is not None and previous["payload"]["action_id"] in _pending
            if previous["claim_token"] and not previous["result"] and not running_here:
                return {"ok": False, "status": "unknown",
                        "action_id": previous["payload"]["action_id"],
                        "error": "Prior native outcome is unknown; reconcile the exact item before retrying"}
            if previous["result"] and previous["result"]["status"] == "failed":
                # A verified pre-write failure can be tried after the user
                # fixes access or the stale target. Unknown is never retried.
                action_id = base_action_id + ":" + str(generation(previous) + 1)
            elif previous["result"] is None:
                action_id = previous["payload"]["action_id"]
        else:
            action_id = base_action_id
    else:
        action_id = capture_id or uuid.uuid4().hex[:12]
    fut = _pending.get(action_id)
    first_waiter = fut is None
    if fut is None:
        fut = asyncio.get_running_loop().create_future()
        _pending[action_id] = fut
    _pending_waiters[action_id] = _pending_waiters.get(action_id, 0) + 1
    dispatch_started = False
    try:
        if before_dispatch is not None:
            # The app may have spent seconds reconnecting since authorization.
            # No await separates this renewed check from synchronous publication.
            reason = before_dispatch()
            if reason:
                return {"ok": False, "status": "blocked", "error": reason}
        event = {"type": event_type, "action_id": action_id, **payload}
        if native and first_waiter and in_service is not None:
            row = hub.store.enqueue_event(
                event, dedupe_key="action:" + action_id,
                # in_service: never replayed to a shell that connects (store.pending_events).
                target={"type": "calendar" if calendar else "verified_reminder", "in_service": True},
                expires_at=time.time() + timeout)
            executors.run(_execute_native(row, action_id), event_type, action_id)
        elif native and first_waiter:
            await hub.publish(event, dedupe_key="action:" + action_id,
                              target={"type": "calendar" if calendar else "verified_reminder"},
                              expires_at=time.time() + timeout)
        elif not native:
            # Replaying a send after an uncertain result can send it twice.
            # Set this BEFORE publication: fanout can reach one subscriber
            # and then raise while attempting another.
            dispatch_started = True
            if in_service is not None:
                executors.run(_execute_transient(event), event_type, action_id)
            else:
                await hub.publish(event, durable=False)
        result = await asyncio.wait_for(asyncio.shield(fut), timeout)
        if outbound:
            # Stamp host identity/state after reading the native payload. A
            # generic native failure cannot prove an external send did not run.
            if (not isinstance(result, dict) or result.get("ok") is not True
                    or ("status" in result and result["status"] != "succeeded")):
                refused = (_executor_refusal(result) if in_service is not None else
                           _automation_refusal(event_type, result) or _pre_send_refusal(event_type, result))
                if refused:
                    # The event reached the app, but macOS stopped the app's
                    # first request to Mail or Messages, or the forward stopped
                    # at one of its own checks before `send`: no send began.
                    return {"ok": False, "status": "not_attempted", "dispatch_started": False,
                            "action_id": action_id, "error": refused}
                return {"ok": False, "status": "unknown", "dispatch_started": dispatch_started,
                        "action_id": action_id,
                        "error": "Outbound result was not confirmed; check the sending app before retrying"}
            return {**result, "ok": True, "status": "succeeded",
                    "dispatch_started": dispatch_started, "action_id": action_id}
        return result
    except asyncio.TimeoutError:
        if in_service is not None and _pending_waiters[action_id] == 1 and executors.give_up(action_id):
            # The executor had not begun and now can't: proof, not a guess.
            return {"ok": False, "action_id": action_id, "error": executors.TOO_LATE,
                    **({"status": "not_attempted", "dispatch_started": False} if outbound else {"status": "failed"})}
        if outbound:
            return {"ok": False, "status": "unknown", "dispatch_started": dispatch_started,
                    "action_id": action_id,
                    "error": "Outbound result was not confirmed; check the sending app before retrying"}
        if native:
            return {"ok": False, "status": "unknown", "action_id": action_id,
                    "error": "Native result was not confirmed; reconcile the exact item before retrying"}
        return {"ok": False,
                "error": ("the Harbor app didn't respond — it may not be running, "
                          "or this build of the app doesn't support this action yet")}
    except Exception as e:  # noqa: BLE001
        if outbound:
            return {"ok": False, "status": "unknown" if dispatch_started else "not_attempted",
                    "dispatch_started": dispatch_started, "action_id": action_id,
                    "error": ("Outbound result was not confirmed; check the sending app before retrying"
                              if dispatch_started else "Outbound publication did not start; nothing was sent")}
        if native:
            return {"ok": False, "status": "unknown", "action_id": action_id,
                    "error": f"Native action state is unknown: {e}"}
        return {"ok": False, "error": str(e)}
    finally:
        _pending_waiters[action_id] -= 1
        if _pending_waiters[action_id] == 0:
            _pending_waiters.pop(action_id, None)
            _pending.pop(action_id, None)
            if in_service is not None:
                executors.give_up(action_id)        # nobody is told any more, so nothing may start


# --- carried out by this service (Linux) -----------------------------------------------


class _NotAttempted(dict):
    """An executor's proof that nothing was sent. The type is the proof: a result dict,
    whatever it says, can't claim it."""


def _executor_refusal(result) -> str | None:
    return result["error"] if type(result) is _NotAttempted else None


async def _execute_transient(event: dict) -> None:
    """An action with no saved identity: a send, a draft, opening something."""
    result: dict = {"ok": False, "error": "Harbor stopped before this finished"}
    try:
        result = await executors.call(event["type"], event)
    except executors.NotAttempted as refused:
        result = _NotAttempted(ok=False, error=str(refused).strip() or executors.NOTHING_SET_UP)
    except Exception as exc:  # noqa: BLE001 - it may have happened; the caller reports unknown
        _log.error("the %s executor failed: %s", event["type"], executors.where(exc))
        result = {"ok": False, "error": f"It stopped with an error ({type(exc).__name__})"}
    finally:
        complete(event["action_id"], result)


async def _execute_native(row: dict, action_id: str) -> None:
    """A Calendar or Reminders change: claimed once, carried out, and its receipt saved
    through the same store calls as the Mac app's (service/main.py). Cut off before its
    receipt, it stays claimed, which is what makes the next request for it say unknown."""
    kind = row["kind"]
    unknown = {"ok": False, "status": "unknown",
               "error": "The change was not confirmed; check the exact item before retrying"}
    result = unknown
    try:
        claim = hub.store.claim_calendar_action(row["id"], kind, action_id, row["payload"],
                                               expired_error=executors.TOO_LATE)
        if not claim["execute"]:
            result = claim.get("result") or unknown
            return
        try:
            result = hub.store.calendar_result(
                kind, await executors.call(kind, claim["payload"]), claim["payload"])
        except executors.NotAttempted as refused:
            result = {"ok": False, "status": "failed",
                      "error": str(refused).strip() or executors.NOTHING_SET_UP}
        except Exception as exc:  # noqa: BLE001 - it may have been written
            _log.error("the %s executor failed: %s", kind, executors.where(exc))
        hub.store.complete_calendar_action(row["id"], kind, claim["claim_token"], result)
    except Exception as exc:  # noqa: BLE001 - no claim or no saved receipt: never reported as done
        _log.error("the %s action could not be recorded: %s", kind, executors.where(exc))
        result = unknown
    else:
        try:
            hub.store.acknowledge_event(row["id"], kind)
        except Exception as exc:  # noqa: BLE001 - the receipt is saved, so the result stands
            _log.error("a finished %s action stayed open: %s", kind, executors.where(exc))
    finally:
        complete(action_id, result)


def complete(action_id: str, result: dict) -> bool:
    """Resolve a pending request. Returns False if nothing was waiting on it
    (already timed out, or an id the backend never issued)."""
    fut = _pending.get(action_id)
    if fut and not fut.done():
        fut.set_result(result)
        return True
    return False
