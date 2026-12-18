"""`use_app`: the one tool the main model calls for app control.

It takes the person's own words for what to do in the app in front and runs one
task (service/screen/loop.py) with the real driver, the local model and the turn's
cards. Its result is short, because the main model reads it and then writes the
answer, and holds no window text beyond a control's label.

Hidden from the model while the switch is off (settings.sync_availability), and it
refuses if called anyway. Registered here, outside service/tools, like Study's Ask
tools.
"""
from __future__ import annotations

import time
import uuid
from typing import Any

from service.screen import host, settings
from service.screen.contract import Action, Outcome, Step, limits_for
from service.screen.turn import current as current_turn
from service.tools.registry import not_done, register

TOOL = "use_app"
DESCRIPTION = ("Press buttons, type into fields and choose menu items in the app in front of the user "
               "(\"click Export\"). task: what to do, in the user's words.")
_MAX_TASK = 500


def _one_line(text: Any, limit: int) -> str:
    line = " ".join(str(text or "").split())
    return line if len(line) <= limit else line[:limit - 1].rstrip() + "…"


def step_line(action: Action) -> str:
    """An action as the audit log keeps it: never typed text, only its length."""
    kind = action.kind
    if kind == "press":
        return f"press {action.id}"
    if kind == "set":
        return f"set {action.id} ({len(action.text)} characters)"
    if kind == "key":
        return f"key {_one_line(action.combo, 40)}"
    if kind == "menu":
        return "menu " + _one_line(" > ".join(action.path), 120)
    if kind == "scroll":
        return f"scroll {action.id if action.id is not None else 'window'} {action.direction} {action.amount}"
    if kind == "open":
        return "open " + _one_line(action.app, 60)
    return str(kind)


def _audit(task_id: str, request: str, outcome: Outcome) -> None:
    from service.safety import audit
    audit.audit("use_app_task", tool=TOOL, task_id=task_id, app=_one_line(outcome.app_name, 60),
                status=outcome.status, error=outcome.error, request_chars=len(request),
                model_calls=outcome.model_calls, prompt_tokens=outcome.prompt_tokens,
                cached_tokens=outcome.cached_tokens, output_tokens=outcome.output_tokens, ms=outcome.ms,
                steps=[{"line": step_line(s.action), "outcome": s.outcome, "risk": s.risk,
                        "by_model": s.by_model} for s in outcome.steps])


def _acted(steps: list[Step]) -> int:
    """Steps the app carried out, or may have: an action it refused was still sent."""
    return sum(1 for s in steps if s.outcome in ("ok", "failed"))


def result_text(outcome: Outcome) -> str:
    """The short line the main model reads. "Done: " and "Needs an answer: " are the
    only successes (registry.classify_tool_outcome); everything else is a failure in
    parentheses, marked not-done when nothing reached the app."""
    app = _one_line(outcome.app_name, 60)
    summary = _one_line(outcome.summary, 200).rstrip(".")
    acted = _acted(outcome.steps)
    if outcome.status == "done":
        body = summary or "; ".join(_one_line(s.said, 60) for s in outcome.steps if s.outcome == "ok")
        body = body or "nothing needed doing"
        if app and app.lower() not in body.lower():
            body += f" in {app}"
        return f"Done: {body}."
    if outcome.status == "ask":
        question = _one_line(outcome.summary, 200) or "What should Harbor do next?"
        if acted:
            return f"Needs an answer: {question} ({acted} step(s) already ran.)"
        return not_done(f"Needs an answer: {question}", question=question)
    where = f" in {app}" if app else ""
    if outcome.status == "stopped":
        text = f"stopped{where}: {summary or 'you stopped it'}"
    elif outcome.status == "unavailable":
        text = f"could not use the app{where}: {summary or 'nothing was tried'}"
    else:
        text = f"could not finish{where}: {summary or 'it did not work'}"
    if acted:
        return f"({text}; {acted} step(s) ran first.)"
    return not_done(f"({text}.)")


def _refusal() -> str:
    """Why use_app does nothing at all right now, or ""."""
    from service import hostplatform
    from service.safety import policy
    if hostplatform.IS_LINUX:
        return hostplatform.MAC_ONLY_TOOLS.get(TOOL, host.NEEDS_LOCAL)
    if not settings.enabled():
        return settings.OFF_REASON
    if policy.read_only():
        return "View-only mode is on, so Harbor won't use apps."
    if policy.review_only() or policy.picture_turn():
        return "Harbor doesn't use apps in this kind of request."
    return ""


async def run(task: Any, *, run_task=None, driver=None, completer=None) -> str:
    """One app-control task for the turn bound now (service/screen/turn.py).
    `run_task`, `driver` and `completer` stand in for the real ones in tests."""
    if (why := _refusal()):
        return not_done(f"({why})")
    request = _one_line(task, _MAX_TASK)
    if not request:
        return not_done("(say what to do in the app in front)",
                        question="What should Harbor do in the app in front?")
    turn = current_turn()
    if completer is None:
        resolved = host.resolve_model(turn)
        if isinstance(resolved, str):
            return not_done(f"({resolved})")
        completer = host.LocalCompleter(*resolved)
    if run_task is None:
        from service.screen.loop import run_task
    gate = host.TurnGate(turn, request=request)
    wrapped = host.FirstUseDriver(driver if driver is not None else host.HostDriver(), ask=gate.first_use)
    task_id = uuid.uuid4().hex[:16]
    started = time.monotonic()
    try:
        outcome = await run_task(request, driver=wrapped, complete=completer, gate=gate,
                                 limits=limits_for(getattr(completer, "model", "")), task_id=task_id)
    except Exception as exc:  # noqa: BLE001 - the loop broke; the app may hold the task
        await wrapped.end(task_id)
        outcome = Outcome(status="failed", summary="", error=type(exc).__name__,
                          ms=int((time.monotonic() - started) * 1000))
        _audit(task_id, request, outcome)
        # Unknown how far it got: a plain failure, never marked not-done.
        return "(could not finish: app control stopped with an error. Check the app before trying again.)"
    _audit(task_id, request, outcome)
    return result_text(outcome)


@register(TOOL, DESCRIPTION,
          {"type": "object", "properties": {"task": {"type": "string"}}, "required": ["task"]},
          "screen_control",
          ["click the export button", "press the button in this app", "pick a menu item in this app",
           "type hello in the search field"],
          unavailable_reason=settings.unavailable_reason())
async def use_app(task: str) -> str:
    return await run(task)
