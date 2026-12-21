"""App control bound to Harbor: the real driver, the local model and the cards.

Each piece is one of the contract's interfaces (service/screen/contract.py), so the
task loop never imports the app bridge, the model client or the approver:

- `HostDriver` asks the Harbor app to read the front window and to act in it,
  through the backend -> app request bridge (service/assistant/outbox.py).
- `FirstUseDriver` wraps a driver so nothing from an app reaches the loop before
  the person has allowed Harbor to use that app.
- `TurnGate` raises the turn's own confirm cards and progress lines
  (service/screen/turn.py binds the turn).
- `LocalCompleter` is one call to the model already serving the turn, on this Mac
  only: window text never leaves it.
"""
from __future__ import annotations

import logging
import time
import uuid
from typing import Any, Awaitable, Callable

from service.screen.contract import (
    app_label, ERR_BLOCKED, ERR_DISCONNECTED, ERR_FAILED, ERR_NO_WINDOW, ERR_NOT_FOUND, ERR_NOT_PERMITTED,
    ERR_STALE, ERR_TIMEOUT, ERR_USER_ACTIVE, EVENT_ACT, EVENT_END, EVENT_SNAPSHOT, Action, ActResult,
    Card, Completion, Node, ScreenError, Snapshot)
from service.screen.turn import Turn

TOOL = "use_app"
SNAPSHOT_TIMEOUT_S = 25.0
ACT_TIMEOUT_S = 25.0
END_TIMEOUT_S = 5.0
# The reconnect grace for a step: the app's routine reconnect gap (outbox.RECONNECT_GRACE_S).
# `end` never waits for one: a task that is over has nothing left to show.
_END_GRACE_S = 0.0

NEEDS_LOCAL = "App control needs the model on this Mac."
_CODES = frozenset({ERR_NOT_PERMITTED, ERR_BLOCKED, ERR_STALE, ERR_NOT_FOUND, ERR_NO_WINDOW,
                    ERR_FAILED, ERR_TIMEOUT, ERR_DISCONNECTED, ERR_USER_ACTIVE})
_NOT_CONNECTED = "The Harbor app is not connected."


def _one_line(text: Any, limit: int) -> str:
    line = " ".join(str(text or "").split())
    return line if len(line) <= limit else line[:limit - 1].rstrip() + "…"


_log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# The driver: the Harbor app reads and acts
# ---------------------------------------------------------------------------

class HostDriver:
    """The contract's Driver over the app bridge.

    Every request first checks the app is connected (a request the app never
    receives would only time out), then waits for the app's answer through
    /assistant/action_result. The app answers `{"ok": false, "error": <ERR_*>,
    "detail": str}` for anything it refused or could not do."""

    def __init__(self, *, request: Callable[..., Awaitable[dict]] | None = None,
                 connected: Callable[..., Awaitable[bool]] | None = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._request = request
        self._connected = connected
        self._clock = clock

    async def _ask(self, event: str, payload: dict, timeout: float, *, grace: float | None = None) -> dict:
        from service.assistant import outbox
        connected = self._connected or outbox.app_connected
        request = self._request or outbox.request
        if not await connected(grace):
            return {"ok": False, "error": ERR_DISCONNECTED, "detail": _NOT_CONNECTED}
        started = self._clock()
        reply = await request(event, payload, timeout=timeout)
        if not isinstance(reply, dict):
            return {"ok": False, "error": ERR_FAILED, "detail": "The app sent an answer Harbor can't read."}
        if reply.get("ok") is True:
            return reply
        code = reply.get("error")
        if isinstance(code, str) and code in _CODES:
            return {**reply, "detail": str(reply.get("detail") or "")}
        # Not the app's own answer: the bridge gave up waiting, or could not publish.
        said = str(code or "")
        if "didn't respond" in said or self._clock() - started >= timeout - 0.5:
            return {"ok": False, "error": ERR_TIMEOUT, "detail": "The app didn't answer in time."}
        return {"ok": False, "error": ERR_FAILED, "detail": _one_line(said, 200)}

    async def snapshot(self, task_id: str, *, max_nodes: int) -> Snapshot:
        reply = await self._ask(EVENT_SNAPSHOT, {"task_id": task_id, "max_nodes": int(max_nodes)},
                                SNAPSHOT_TIMEOUT_S)
        try:
            return Snapshot.from_wire(reply)
        except ScreenError:
            raise
        except (KeyError, TypeError, ValueError, AttributeError):
            raise ScreenError(ERR_FAILED, "The app sent a window Harbor can't read.") from None

    async def act(self, task_id: str, action: Action, node: Node | None, *,
                  observe: bool, max_nodes: int) -> ActResult:
        payload = {"task_id": task_id, **action.to_wire(node), "observe": bool(observe),
                   "max_nodes": int(max_nodes)}
        reply = await self._ask(EVENT_ACT, payload, ACT_TIMEOUT_S)
        try:
            result = ActResult.from_wire(reply)
        except (KeyError, TypeError, ValueError, AttributeError):
            return ActResult(ok=False, error=ERR_FAILED, detail="The app sent an answer Harbor can't read.")
        if not result.ok and result.error not in _CODES:
            return ActResult(ok=False, error=ERR_FAILED, detail=result.detail, settled_ms=result.settled_ms)
        return result

    async def end(self, task_id: str) -> None:
        """Never raises: a task that is over must not fail on its way out."""
        try:
            await self._ask(EVENT_END, {"task_id": task_id}, END_TIMEOUT_S, grace=_END_GRACE_S)
        except Exception:  # noqa: BLE001
            pass


# ---------------------------------------------------------------------------
# First use of an app
# ---------------------------------------------------------------------------

class FirstUseDriver:
    """Lets nothing from an app through until the person allowed Harbor to use it.

    A window from an app on the never list (service/screen/risk.py) is refused at
    once, with no card and nothing remembered. A window from an app not yet allowed
    is held back and one card asks: "Always allow" remembers the app (a use_app grant
    scoped to its bundle id), "Allow once" covers this task only. A "no", a block the
    person set, or no one to ask, and the loop gets ScreenError(ERR_BLOCKED) instead
    of the window. For an action, the action's own result comes back with no window,
    and the loop's next reading gets that ScreenError."""

    def __init__(self, inner, *, ask: Callable[[Snapshot], Awaitable[bool]]) -> None:
        self._inner = inner
        self._ask = ask
        self._allowed: set[str] = set()
        self._refused: set[str] = set()
        # The app of the task's first accepted reading, and whether the last action was
        # meant to change the app in front (`open`, cmd+tab and the like).
        self._first: str | None = None
        self._switching = False

    async def _refusal(self, snap: Snapshot) -> str | None:
        from service.screen import risk, settings
        # A never-list app is refused before anything else: no card is raised for it
        # and no grant is ever stored, whatever the person might answer.
        if (never := risk.blocked(snap)) is not None:
            return never
        key = snap.bundle_id or snap.app_name
        name = app_label(snap.app_name or snap.bundle_id, 60) or "this app"
        said = f"You didn't allow Harbor to use {name}."
        if key in self._allowed:
            self._first = self._first or key
            return None
        if not key or key in self._refused:
            return said
        verdict = settings.app_verdict(snap.bundle_id) if snap.bundle_id else None
        if verdict == "allow":
            self._allowed.add(key)
            self._first = self._first or key
            return None
        if self._first is not None and key != self._first and not self._switching:
            # Another app came to the front by itself mid-task and is not allowed for good: the task stops there
            # (the loop's own stop, in its words), with no first-use card for an app
            # the person did not ask about. A step meant to switch apps still asks.
            return f"{name} came to the front, so I stopped."
        if verdict != "deny" and await self._ask(snap):
            self._allowed.add(key)
            self._first = self._first or key
            if snap.bundle_id and settings.app_verdict(snap.bundle_id) == "allow":
                settings.remember_name(snap.bundle_id, name)    # "Always allow" was chosen
            return None
        self._refused.add(key)
        return said

    async def snapshot(self, task_id: str, *, max_nodes: int) -> Snapshot:
        snap = await self._inner.snapshot(task_id, max_nodes=max_nodes)
        if (problem := await self._refusal(snap)) is not None:
            raise ScreenError(ERR_BLOCKED, problem)
        return snap

    async def act(self, task_id: str, action: Action, node: Node | None, *,
                  observe: bool, max_nodes: int) -> ActResult:
        from service.screen.loop import _switches_app
        self._switching = _switches_app(action)
        result = await self._inner.act(task_id, action, node, observe=observe, max_nodes=max_nodes)
        if result.snapshot is not None and await self._refusal(result.snapshot) is not None:
            # The action ran: its own result stands. Only the window it left behind is
            # held back; the loop reads again after an answer with no window, and that
            # reading is refused (the app is now refused or never-listed), which ends
            # the task.
            return ActResult(ok=result.ok, error=result.error, detail=result.detail,
                             settled_ms=result.settled_ms)
        return result

    async def end(self, task_id: str) -> None:
        await self._inner.end(task_id)


# ---------------------------------------------------------------------------
# Cards and progress lines
# ---------------------------------------------------------------------------

def _card_id() -> str:
    return f"use_app-{uuid.uuid4().hex[:12]}"


class TurnGate:
    """The contract's Gate over the Ask turn the tool runs in.

    Cards go through the turn's own approver, so they look, time out (300 s) and
    resolve like every other card, and a review run or a picture turn is handled
    there too. With no turn bound nothing can be answered: confirm is False."""

    def __init__(self, turn: Turn | None, *, request: str, switch_on=None) -> None:
        self._turn = turn
        # `request` is the use_app task, which the main model wrote: the cards call it
        # "the task", never "you asked".
        self._request = _one_line(request, 300)
        self._switch_on = switch_on

    async def _confirm(self, action: dict) -> bool:
        approver = getattr(self._turn, "approver", None)
        if approver is None:
            return False
        try:
            return await approver.confirm(action) is True
        except Exception:  # noqa: BLE001 - a card that broke is a "no"
            return False

    async def confirm(self, card: Card) -> bool:
        """One risky step. Never grantable: no standing answer covers the next one."""
        title = _one_line(card.title, 160) or "Do this in the app in front"
        why = _one_line(card.reason, 300)
        preview = "\n".join(line for line in (why, f"The task: “{self._request}”") if line)
        return await self._confirm({
            "id": _card_id(), "tool": TOOL,
            "args": {"app": app_label(card.app_name, 60), "bundle_id": card.bundle_id},
            "reason": title, "preview": preview, "grantable": False})

    async def first_use(self, snap: Snapshot) -> bool:
        """The first card for an app. Its "Always allow" is a grant scoped to the app."""
        name = app_label(snap.app_name or snap.bundle_id, 60) or "this app"
        return await self._confirm({
            "id": _card_id(), "tool": TOOL,
            "args": {"app": name, "bundle_id": snap.bundle_id},
            "reason": f"Let Harbor use {name}?",
            "preview": (f"Harbor will read {name}'s window and press, type and choose menu items there.\n"
                        f"The task: “{self._request}”")})

    async def status(self, text: str) -> None:
        emit = getattr(self._turn, "emit", None)
        line = _one_line(text, 80)
        if emit is None or not line:
            return
        try:
            await emit({"type": "status", "text": line})
        except Exception:  # noqa: BLE001 - a progress line never fails the task
            pass

    def stopped(self) -> bool:
        """True once app control's switch is no longer on (checked before every
        action: one small file read). Stopping an Ask turn cancels its task instead;
        the cancellation reaches the loop wherever it is waiting."""
        if self._switch_on is not None:
            return self._switch_on() is not True
        from service.screen import settings
        try:
            return settings.enabled() is not True
        except Exception:  # noqa: BLE001 - an unreadable switch is an off switch
            return True


# ---------------------------------------------------------------------------
# The local model
# ---------------------------------------------------------------------------

# When the engine refused the per-request grammar: [False], or [the clock time of the
# refusal]. It is not sent again for GRAMMAR_RETRY_S seconds, then tried again (an
# engine update or restart may take it). The task loop's parser checks every reply
# either way.
GRAMMAR_RETRY_S = 300.0
_GRAMMAR_REFUSED: list = [False]


def _grammar_dropped(now: float) -> bool:
    at = _GRAMMAR_REFUSED[0]
    if at is False:
        return False
    if now - at < GRAMMAR_RETRY_S:
        return True
    _GRAMMAR_REFUSED[0] = False
    return False


def _local_client(client) -> bool:
    from service.config.endpoints import is_loopback
    try:
        return getattr(client, "managed", False) is True and is_loopback(client.base_url)
    except (AttributeError, TypeError, ValueError):
        return False


def resolve_model(turn: Turn | None):
    """(client, model id) for app control, or the sentence saying why there is none.

    The local managed engine only, the way voice finds it (service/voice.py): a
    remote-only build, Linux, or an agent role bound anywhere but this Mac's engine
    has none. Inside a turn the turn's own client and model, so no second model is
    loaded; that client must be the local engine too."""
    from service import hostplatform
    if hostplatform.IS_LINUX:
        return NEEDS_LOCAL
    from service.inference.remote_policy import remote_only_profile
    if remote_only_profile() is not None:
        return NEEDS_LOCAL
    try:
        from service.config.endpoints import role_target
        target = role_target("agent")
    except Exception:  # noqa: BLE001 - no usable binding is no local model
        return NEEDS_LOCAL
    if not (target.endpoint.managed and target.endpoint.name == "local"):
        return NEEDS_LOCAL
    if turn is not None and turn.client is not None:
        if not _local_client(turn.client):
            return NEEDS_LOCAL
        return turn.client, turn.model or target.model
    from service.tools.imessage_tools import _c
    return _c(), target.model


def _grammar_refused(exc: BaseException) -> bool:
    """An HTTP 4xx from the engine that names the grammar field."""
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", 0)
    if not isinstance(status, int) or not 400 <= status < 500:
        return False
    try:
        body = str(response.text or "").lower()
    except Exception:  # noqa: BLE001
        return False
    return "structured_outputs" in body or "grammar" in body


class LocalCompleter:
    """The contract's Completer: one non-streaming call, thinking off, temperature 0,
    the step's grammar as the engine's structured-output option.

    The messages hold the numbered reading of another app's window, field values
    included, so the call is never written to "Learn from my use"
    (`record_use=False`, service/inference/omlx_client.py)."""

    def __init__(self, client, model: str, *, clock: Callable[[], float] = time.monotonic) -> None:
        self.client = client
        self.model = model
        self._clock = clock

    async def __call__(self, messages: list[dict[str, str]], *, grammar: str,
                       max_tokens: int) -> Completion:
        extra: dict[str, Any] = {"chat_template_kwargs": {"enable_thinking": False}, "record_use": False}
        started = self._clock()
        if grammar and not _grammar_dropped(started):
            extra["structured_outputs"] = {"grammar": grammar}
        try:
            data = await self.client.chat(self.model, messages, temperature=0,
                                          max_tokens=int(max_tokens), **extra)
        except Exception as exc:
            if "structured_outputs" not in extra or not _grammar_refused(exc):
                raise
            _GRAMMAR_REFUSED[0] = started
            _log.info("app control: the engine refused the reply grammar; going on without it for %d s",
                      int(GRAMMAR_RETRY_S))
            extra.pop("structured_outputs")
            data = await self.client.chat(self.model, messages, temperature=0,
                                          max_tokens=int(max_tokens), **extra)
        choices = data.get("choices") if isinstance(data, dict) else None
        message = choices[0].get("message") if choices and isinstance(choices[0], dict) else None
        text = message.get("content") if isinstance(message, dict) else ""
        usage = data.get("usage") if isinstance(data, dict) else None
        usage = usage if isinstance(usage, dict) else {}
        details = usage.get("prompt_tokens_details")
        details = details if isinstance(details, dict) else {}

        def count(value) -> int:
            return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0

        return Completion(text=str(text or ""), prompt_tokens=count(usage.get("prompt_tokens")),
                          cached_tokens=count(details.get("cached_tokens")),
                          output_tokens=count(usage.get("completion_tokens")),
                          ms=int((self._clock() - started) * 1000))
