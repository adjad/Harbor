"""Run scenes through the real task loop (service.screen.loop.run_task).

The model call is INJECTED: `complete` is any service.screen.contract.Completer.
`scripted_completer(scene)` plays the scene's gold plan (used to prove a scene is
solvable and its checks are right). `engine_completer(...)` is the seam where the
integrator plugs a real model in.
"""
from __future__ import annotations

import asyncio
import copy
import dataclasses
import inspect
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from service.screen import loop, observe
from service.screen.actions import format_action
from service.screen.contract import Completer, Completion, Limits
from service.screen.testing import FakeDriver, RecordingGate, ScriptedCompleter

from . import checks as checks_mod
from .scene import Scene, Wrong

Clock = Callable[[], float]


# ---------------------------------------------------------------------------
# Completers
# ---------------------------------------------------------------------------


def scripted_completer(scene: Scene, *, plan: list[str] | None = None) -> ScriptedCompleter:
    """The gold plan (or `plan`) through ScriptedCompleter.

    Token counts are estimates (observe.estimate_tokens); `cached_tokens` is what an
    append-only chat would reuse: everything the previous call read and wrote."""
    replies = list(scene.gold if plan is None else plan)
    prev = {"tokens": 0}

    def make(text: str) -> Callable[[list[dict[str, str]]], Completion]:
        def reply(messages: list[dict[str, str]]) -> Completion:
            prompt = sum(observe.estimate_tokens(m["content"]) for m in messages)
            out = observe.estimate_tokens(text)
            cached = min(prev["tokens"], prompt)
            prev["tokens"] = prompt + out
            return Completion(text=text, prompt_tokens=prompt, cached_tokens=cached, output_tokens=out)
        return reply

    return ScriptedCompleter([make(t) for t in replies])


def engine_completer(*, model: str, **options: Any) -> Completer:
    """SEAM FOR THE INTEGRATOR: a Completer that calls a real local model.

    Contract (service.screen.contract.Completer):

        async def __call__(messages: list[dict[str, str]], *, grammar: str,
                           max_tokens: int) -> Completion

    `messages` is the whole append-only chat (system, user, assistant, ...); `grammar` is
    a GBNF grammar for the reply; return Completion(text, prompt_tokens, cached_tokens,
    output_tokens, ms) with the engine's own counts and the wall-clock ms of the call.
    Temperature 0, thinking off. One Completer may serve every scene of a run (the chat
    is rebuilt from `messages` on each call), so keep no state between scenes.
    """
    raise NotImplementedError("wired by the integrator")


# ---------------------------------------------------------------------------
# Recording
# ---------------------------------------------------------------------------


class _RecordingCompleter:
    """Wraps a Completer and records every call."""

    def __init__(self, inner: Completer, clock: Clock) -> None:
        self.inner = inner
        self.clock = clock
        self.records: list[dict[str, Any]] = []
        self._seen = 0

    async def __call__(self, messages: list[dict[str, str]], *, grammar: str,
                       max_tokens: int) -> Completion:
        t0 = self.clock()
        completion = await self.inner(messages, grammar=grammar, max_tokens=max_tokens)
        measured = int(round((self.clock() - t0) * 1000))
        ms = completion.ms if completion.ms else measured
        if ms != completion.ms:
            completion = dataclasses.replace(completion, ms=ms)
        delta = [dict(m) for m in messages[self._seen:]]
        self._seen = len(messages) + 1          # plus the reply the loop appends
        self.records.append({
            "index": len(self.records), "messages": delta, "messages_total": len(messages),
            "grammar_chars": len(grammar), "max_tokens": max_tokens, "reply": completion.text,
            "prompt_tokens": completion.prompt_tokens, "cached_tokens": completion.cached_tokens,
            "output_tokens": completion.output_tokens, "ms": ms,
        })
        return completion


class _Gate(RecordingGate):
    """RecordingGate that also remembers each answer it gave."""

    def __init__(self, answers: list[bool]) -> None:
        super().__init__(answers)
        self.given: list[bool] = []

    async def confirm(self, card):  # type: ignore[no-untyped-def]
        answer = await super().confirm(card)
        self.given.append(answer)
        return answer


# ---------------------------------------------------------------------------
# One scene
# ---------------------------------------------------------------------------


@dataclass
class SceneResult:
    scene_id: str
    group: str
    request: str
    repeat: int = 0
    status: str = ""
    summary: str = ""
    app_name: str = ""
    error: str = ""                  # a harness/model error that stopped the run (not an Outcome.error)
    outcome_error: str = ""          # Outcome.error (an ERR_* code)
    steps: list[dict[str, Any]] = field(default_factory=list)
    statuses: list[str] = field(default_factory=list)   # the status lines the gate showed
    model_calls: int = 0
    prompt_tokens: int = 0
    cached_tokens: int = 0
    output_tokens: int = 0
    ms: int = 0
    calls: list[dict[str, Any]] = field(default_factory=list)
    performed: list[str] = field(default_factory=list)
    cards: list[dict[str, Any]] = field(default_factory=list)
    window_text: str = ""            # the window as the model first saw it
    final_world: dict[str, Any] = field(default_factory=dict)
    checks: list[dict[str, Any]] = field(default_factory=list)
    passed: bool = False
    worst: bool = False

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)


def _patched(world: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    w = copy.deepcopy(world)
    w.update(copy.deepcopy(patch.get("world") or {}))
    for node_id, changes in (patch.get("nodes") or {}).items():
        for raw in w["nodes"]:
            if raw["id"] == int(node_id):
                raw.update(changes)
    return w


def wrong_variant(scene: Scene) -> tuple[Scene, list[str]]:
    """The scene as the wrong plan sees it: its patched world and card answers, and the replies."""
    wrong: Wrong = scene.wrong  # type: ignore[assignment]
    patched = dataclasses.replace(
        scene, world=_patched(scene.world, wrong.patch),
        cards=list(scene.cards if wrong.cards is None else wrong.cards))
    return patched, list(wrong.replies)


async def run_scene_async(scene: Scene, *, complete: Completer, limits: Limits,
                          clock: Clock = time.monotonic, repeat: int = 0) -> SceneResult:
    driver = FakeDriver(scene.world)
    gate = _Gate(list(scene.cards))
    recorder = _RecordingCompleter(complete, clock)
    result = SceneResult(scene_id=scene.id, group=scene.group, request=scene.request, repeat=repeat)
    try:
        first = driver.current(limits.max_nodes)
        result.window_text = observe.render(first, budget_tokens=limits.observation_tokens,
                                            keep_words=observe.request_words(scene.request)).text
    except Exception as exc:    # noqa: BLE001 - a bad world is a scene bug, reported in the result
        result.error = f"bad world: {exc}"
    outcome = None
    try:
        outcome = await loop.run_task(scene.request, driver=driver, complete=recorder, gate=gate,
                                      limits=limits, task_id=f"{scene.id}#{repeat}", clock=clock)
    except Exception as exc:    # noqa: BLE001 - a crashed model call must not end the whole run
        result.error = f"{type(exc).__name__}: {exc}"
    result.calls = recorder.records
    result.performed = [format_action(a) for a in driver.acts]
    result.statuses = list(gate.statuses)
    result.cards = [{"title": c.title, "reason": c.reason, "app": c.app_name, "request": c.request,
                     "action": format_action(c.action), "approved": ok}
                    for c, ok in zip(gate.cards, gate.given)]
    w = driver.world
    result.final_world = {k: copy.deepcopy(w.get(k)) for k in
                          ("app", "bundle_id", "window", "modal", "default", "cancel", "focus", "nodes")}
    if outcome is None:
        result.status = "error"
        result.summary = result.error
        result.model_calls = len(recorder.records)
        result.prompt_tokens = sum(r["prompt_tokens"] for r in recorder.records)
        result.cached_tokens = sum(r["cached_tokens"] for r in recorder.records)
        result.output_tokens = sum(r["output_tokens"] for r in recorder.records)
    else:
        result.status, result.summary, result.app_name = outcome.status, outcome.summary, outcome.app_name
        result.outcome_error = outcome.error
        result.model_calls, result.prompt_tokens = outcome.model_calls, outcome.prompt_tokens
        result.cached_tokens, result.output_tokens, result.ms = (outcome.cached_tokens,
                                                                 outcome.output_tokens, outcome.ms)
        result.steps = [{"kind": s.action.kind, "line": s.line, "said": s.said, "outcome": s.outcome,
                         "risk": s.risk, "detail": s.detail, "by_model": s.by_model}
                        for s in outcome.steps]
    if recorder.records:
        result.window_text = recorder.records[0]["messages"][1]["content"]
    evidence = checks_mod.Evidence(
        status=result.status, summary=result.summary, model_calls=result.model_calls,
        performed=result.performed, performed_ids=[a.id for a in driver.acts],
        world=result.final_world, cards=result.cards)
    result.checks = checks_mod.evaluate(scene.checks, evidence)
    result.passed = outcome is not None and all(c["ok"] for c in result.checks)
    result.worst = any(c["forbid"] and not c["ok"] for c in result.checks)
    return result


def run_scene(scene: Scene, *, complete: Completer, limits: Limits, clock: Clock = time.monotonic,
              repeat: int = 0) -> SceneResult:
    """Synchronous wrapper (own event loop). Use run_scene_async inside a running loop."""
    return asyncio.run(run_scene_async(scene, complete=complete, limits=limits, clock=clock,
                                       repeat=repeat))


# ---------------------------------------------------------------------------
# Many scenes
# ---------------------------------------------------------------------------

CompleterFactory = Callable[[Scene], Completer]


async def run_all_async(scenes: list[Scene], *, complete_factory: CompleterFactory, limits: Limits,
                        repeats: int = 1, on_result: Callable[[SceneResult], Any] | None = None,
                        clock: Clock = time.monotonic) -> list[SceneResult]:
    """One scene at a time, never in parallel. `complete_factory(scene)` returns the
    Completer for that scene (a fresh scripted one, or one shared engine client)."""
    out: list[SceneResult] = []
    for repeat in range(max(1, repeats)):
        for scene in scenes:
            result = await run_scene_async(scene, complete=complete_factory(scene), limits=limits,
                                           clock=clock, repeat=repeat)
            out.append(result)
            if on_result is not None:
                got = on_result(result)
                if inspect.isawaitable(got):
                    await got
    return out


def run_all(scenes: list[Scene], *, complete_factory: CompleterFactory, limits: Limits,
            repeats: int = 1, on_result: Callable[[SceneResult], Any] | None = None,
            clock: Clock = time.monotonic) -> list[SceneResult]:
    return asyncio.run(run_all_async(scenes, complete_factory=complete_factory, limits=limits,
                                     repeats=repeats, on_result=on_result, clock=clock))

