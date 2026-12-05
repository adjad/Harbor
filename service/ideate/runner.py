"""Ideate's turns: one reply at a time from Harbor's own chat model, streamed to the tab.

A turn runs as a task on the service's event loop:
1. the person's words go into the idea's conversation (a `user` event, with the mode);
2. the conversation (the newest turns that fit config.HISTORY_CHARS) goes to the model with
   Ideate's creative system prompt and the mode's paragraph;
3. the reply grows in memory (`draft`), where every poll of the tab reads it, so the words
   appear as they come;
4. the whole reply is written as one `text` event, then `done`. A model error writes `error`;
   Stop keeps what was written so far and writes `stopped`.

One turn at a time across all ideas: the engine serves one request at a time, and Ask shares
the same model.

The model call itself is not made here. main.py hands in `stream` (Harbor's general model,
as /chat calls it) and `model_info` with configure(); tests hand in stand-ins.
"""
from __future__ import annotations

import asyncio
import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Awaitable, Callable

from service.ideate import config, store
from service.inference import throughput
from service.inference.inference_errors import (EngineGuardUnavailableError, ModelMemoryLimitError,
                                                ModelNotDownloadedError)

log = logging.getLogger(__name__)

# (messages, max_tokens=, thinking=) -> typed events {"kind": "content"|"reasoning", "text"}.
Stream = Callable[..., AsyncIterator[dict[str, Any]]]
# () -> {"available": bool, "reason": str, "model": str, "on_device": bool}
ModelInfo = Callable[[], Awaitable[dict[str, Any]]]


class Busy(RuntimeError):
    pass


class Unavailable(RuntimeError):
    pass


class NotFound(LookupError):
    pass


async def _no_stream(messages, **_kwargs):
    raise Unavailable("Harbor's model isn't ready yet. Try again in a moment.")
    yield {}  # pragma: no cover - makes this an async generator


async def _no_model() -> dict[str, Any]:
    return {"available": False, "reason": "Harbor's model isn't ready yet. Try again in a moment.",
            "model": "", "on_device": True}


@dataclass
class Run:
    idea: store.Idea
    kind: str
    draft: str = ""
    thinking: bool = False
    task: asyncio.Task | None = None
    # When the last token (or the start) was. The watchdog allows first_limit before the first
    # one (the model may be loading, and a slower chip reads the prompt slower) and
    # config.STALL_S between tokens after it.
    last_token: float = field(default_factory=time.monotonic)
    got_token: bool = False
    stalled: bool = False
    # The wait allowed for the first token on this Mac (first_token_limit); None until the
    # conversation is built, when config.FIRST_TOKEN_S applies.
    first_limit: float | None = None


def first_token_limit(messages: list[dict[str, str]]) -> float:
    """How long the first token may take on this Mac: config.FIRST_TOKEN_S, or longer when
    reading this conversation would take a slower chip longer (throughput.local_timeout, the
    rule Harbor's other model calls follow). Never shorter."""
    chars = sum(len(m.get("content") or "") for m in messages)
    try:
        return throughput.local_timeout(config.FIRST_TOKEN_S, prompt_chars=chars)
    except Exception:  # noqa: BLE001 - a speed estimate never stops a turn
        return config.FIRST_TOKEN_S


def messages_for(events: list[dict], kind: str, limit: int = config.HISTORY_CHARS) -> list[dict[str, str]]:
    """The chat the model sees: Ideate's system prompt and mode, then the conversation.

    Same-role neighbours are joined (a turn that failed leaves two `user` events in a row, and
    Gemma's template wants the roles to alternate). Only the newest turns that fit `limit`
    characters are kept, plus the very first prompt, which says what the idea is."""
    turns: list[dict[str, str]] = []
    for event in events:
        role = {"user": "user", "text": "assistant"}.get(event.get("kind"))
        text = str(event.get("text") or "").strip()
        if role is None or not text:
            continue
        if turns and turns[-1]["role"] == role:
            turns[-1]["content"] += "\n\n" + text
        else:
            turns.append({"role": role, "content": text})
    while turns and turns[0]["role"] != "user":
        turns.pop(0)
    kept: list[dict[str, str]] = []
    used = 0
    for turn in reversed(turns[1:]):
        used += len(turn["content"])
        if used > limit and kept:
            break
        kept.insert(0, turn)
    if turns:
        first = turns[0]
        if kept and kept[0]["role"] == "user":
            # The first prompt is folded into the oldest kept user turn, so roles still alternate.
            if kept[0] is not first:
                kept[0] = {"role": "user",
                           "content": f"(Where this started: {first['content'][:1200]})\n\n{kept[0]['content']}"}
        else:
            kept.insert(0, {"role": "user", "content": first["content"][:limit]})
    system = config.SYSTEM_PROMPT + "\n\n" + config.KIND_PROMPTS.get(kind, config.KIND_PROMPTS[config.DEFAULT_KIND])
    return [{"role": "system", "content": system}, *kept]


class Manager:
    def __init__(self, store_: store.Store | None = None, *, stream: Stream | None = None,
                 model_info: ModelInfo | None = None):
        self.store = store_ or store.Store()
        self.stream: Stream = stream or _no_stream
        self.model_info: ModelInfo = model_info or _no_model
        self.active: Run | None = None
        # A turn being set up (the claim is taken before the first await, so two requests
        # that overlap can never both start one): "" until the idea is known, then its id.
        self._claim: str | None = None
        # Held by _finish while it writes a reply and clears the draft, and by view() while
        # it reads the events and the draft, so a poll never sees the reply twice or not at all.
        self._record = threading.Lock()

    def busy_with(self) -> str | None:
        if self._claim is not None:
            return self._claim or "starting"
        run = self.active
        if run is None or run.task is None or run.task.done():
            return None
        return run.idea.id

    # ------------------------------------------------------------------------- turns ----
    async def start_new(self, prompt: str, kind: str, name: str | None = None) -> store.Idea:
        self._take_claim("")
        try:
            if kind not in store.KINDS:
                kind = config.DEFAULT_KIND
            idea = await asyncio.to_thread(self.store.create, prompt, kind, name)
            self._claim = idea.id
            await self._begin(idea, prompt, kind)
            return idea
        finally:
            self._claim = None

    async def message(self, idea_id: str, text: str, kind: str | None = None) -> None:
        idea = self._idea(idea_id)
        self._take_claim(idea_id)
        try:
            meta = await asyncio.to_thread(self.store.meta, idea)
            mode = kind if kind in store.KINDS else meta.get("kind")
            if mode not in store.KINDS:
                mode = config.DEFAULT_KIND
            if mode != meta.get("kind"):
                await asyncio.to_thread(self.store.update, idea, kind=mode)
            await self._begin(idea, text, mode)
        finally:
            self._claim = None

    async def cancel(self, idea_id: str) -> None:
        self._idea(idea_id)
        run = self.active
        if run is None or run.idea.id != idea_id or run.task is None or run.task.done():
            return
        run.task.cancel()
        # The task writes what it had and `stopped`; wait a moment so the reply shows it.
        await asyncio.wait({run.task}, timeout=2.0)

    def _take_claim(self, idea_id: str) -> None:
        # Synchronous, on the event loop: nothing else runs between the check and the claim.
        if self.busy_with() is not None:
            raise Busy(config.BUSY_LINE)
        self._claim = idea_id

    def _idea(self, idea_id: str) -> store.Idea:
        try:
            return self.store.idea(idea_id)
        except store.IdeaNotFound:
            raise NotFound(idea_id) from None

    async def _begin(self, idea: store.Idea, text: str, kind: str) -> None:
        def record() -> None:
            self.store.append(idea, "user", text=text, mode=kind)
            meta = self.store.meta(idea)
            self.store.update(idea, status="running", turns=int(meta.get("turns") or 0) + 1)
        await asyncio.to_thread(record)
        run = Run(idea=idea, kind=kind)
        self.active = run
        run.task = asyncio.get_running_loop().create_task(self._turn(run), name=f"ideate-{idea.id}")

    async def _turn(self, run: Run) -> None:
        idea = run.idea
        # The stream is read with a plain `async for`, all in this one task: the engine
        # client's HTTP stream must open and close in the task that reads it. A watchdog
        # task stops the turn when no token has come for config.STALL_S.
        watchdog = asyncio.get_running_loop().create_task(self._watch(run))
        try:
            events = await asyncio.to_thread(self.store.events, idea, 0, 10_000)
            messages = messages_for(events, run.kind)
            # Off the loop: the first estimate reads the chip name with sysctl.
            run.first_limit = await asyncio.to_thread(first_token_limit, messages)
            stream = self.stream(messages, max_tokens=config.MAX_OUTPUT_TOKENS, thinking=config.THINKING)
            try:
                async for event in stream:
                    run.last_token = time.monotonic()
                    run.got_token = True
                    kind = event.get("kind")
                    if kind == "content":
                        run.draft += event.get("text") or ""
                        run.thinking = False
                    elif kind == "reasoning" and not run.draft:
                        run.thinking = True
            finally:
                await stream.aclose()
        except asyncio.CancelledError:
            if run.stalled:
                # The watchdog stopped it: a failure with a line why, not the person's Stop.
                await asyncio.to_thread(self._finish, run, "error", config.STALL_ERROR)
                return
            await asyncio.to_thread(self._finish, run, "stopped", "")
            raise
        except Unavailable as exc:
            await asyncio.to_thread(self._finish, run, "error", str(exc))
            return
        except Exception as exc:  # noqa: BLE001 - any model failure ends the turn with one line
            log.warning("ideate turn failed: %s", type(exc).__name__)
            await asyncio.to_thread(self._finish, run, "error", _plain_error(exc))
            return
        finally:
            watchdog.cancel()
        if not run.draft.strip():
            await asyncio.to_thread(self._finish, run, "error",
                                    "Harbor's model didn't say anything that time. Try again.")
            return
        await asyncio.to_thread(self._finish, run, "done", "")

    @staticmethod
    async def _watch(run: Run) -> None:
        tick = max(0.01, min(1.0, config.STALL_S / 4))
        while True:
            await asyncio.sleep(tick)
            first = run.first_limit if run.first_limit is not None else config.FIRST_TOKEN_S
            limit = config.STALL_S if run.got_token else max(config.STALL_S, first)
            if time.monotonic() - run.last_token > limit:
                run.stalled = True
                if run.task is not None:
                    run.task.cancel()
                return

    def _finish(self, run: Run, how: str, line: str) -> None:
        with self._record:
            self._finish_locked(run, how, line)

    def _finish_locked(self, run: Run, how: str, line: str) -> None:
        idea = run.idea
        try:
            reply = run.draft.strip()
            if reply:
                self.store.append(idea, "text", text=reply, mode=run.kind)
            if how == "done":
                self.store.append(idea, "done")
                status = "done"
            elif how == "stopped":
                self.store.append(idea, "stopped")
                status = "cancelled"
            else:
                self.store.append(idea, "error", text=line)
                status = "failed"
            self.store.update(idea, status=status)
        except (OSError, ValueError) as exc:
            log.warning("ideate could not record the end of a turn: %s", type(exc).__name__)
        finally:
            if self.active is run:
                self.active = None
                # Read by view() while the turn is still the active one; cleared after.
                run.draft = ""

    # -------------------------------------------------------------------------- views ----
    def view(self, idea_id: str, after: int = 0) -> dict:
        idea = self._idea(idea_id)
        with self._record:
            run = self.active
            running = run is not None and run.idea.id == idea_id and run.task is not None and not run.task.done()
            # A turn being set up for this idea is not one a stopped service left behind.
            self.store.recover(idea, running or self._claim == idea_id)
            meta = self.store.meta(idea)
            out = store.summary(meta)
            out["events"] = self.store.events(idea, after)
            out["draft"] = run.draft if running else ""
            out["thinking"] = bool(running and run.thinking)
        return out


def _plain_error(exc: Exception) -> str:
    # The engine's own load refusals already say what to do (quit some apps, wait for the
    # download); only its refusal of one too-big request means this conversation is too long.
    if isinstance(exc, (EngineGuardUnavailableError, ModelNotDownloadedError)):
        return str(exc)
    if isinstance(exc, ModelMemoryLimitError):
        from service.inference.omlx_client import REQUEST_MEMORY_MESSAGE
        if str(exc) != REQUEST_MEMORY_MESSAGE:
            return str(exc)
    text = str(exc).lower()
    if any(word in text for word in ("memory", "prefill", "context", "too long", "too large", "507")):
        return "This conversation got too long for Harbor's model. Start a new idea from the last reply."
    if "connect" in text or "refused" in text or "timeout" in text:
        return "Harbor's model isn't answering. Try again in a moment."
    return config.MODEL_ERROR


_manager: Manager | None = None


def manager() -> Manager:
    global _manager
    if _manager is None:
        _manager = Manager()
    return _manager


def configure(*, stream: Stream, model_info: ModelInfo) -> None:
    """main.py: how Ideate reaches Harbor's model."""
    current = manager()
    current.stream = stream
    current.model_info = model_info
