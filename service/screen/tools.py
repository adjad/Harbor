"""`use_app`: the one tool the main model calls for app control.

It takes the person's own words for what to do in the app in front and runs one
task (service/screen/loop.py) with the real driver, the local model and the turn's
cards. Its result is short, because the main model reads it and then writes the
answer, and holds no window text beyond a control's label.

Hidden from the model while the switch is off (settings.sync_availability), and it
refuses if called anyway. Registered here, outside service/tools, like Study's Ask
tools.

It also refuses, before any window is read:
- a turn that was not asked on this Mac (a paired phone, or anything outside an
  /agent turn): service/screen/turn.py, REMOTE_REFUSAL;
- a Mac whose preferred language is not English (the confirm words in
  service/screen/risk.py are English): ENGLISH_ONLY. Unknown counts as not English.

Nothing the inner model wrote reaches this result but an `ask` question, made safe
by loop.safe_question and marked as app control's own question.
"""
from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any

from service.screen import host, settings
from service.screen.contract import Action, Outcome, Step, limits_for
from service.screen.turn import REMOTE_REFUSAL, on_this_mac, person_said
from service.screen.turn import current as current_turn
from service.tools.registry import not_done, register

ENGLISH_ONLY = "App control works only with the Mac set to English for now."
ASKED_BY_HELPER = "[asked by app control, not by the user]"
# The Mac's first preferred language: a successful read is kept for LANGUAGE_TTL_S
# seconds ({"value": ..., "at": ...}), so a change of language is seen within a minute.
LANGUAGE_TTL_S = 60.0
_LANGUAGE: dict[str, Any] = {}
_clock = time.monotonic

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
    from service.safety.audit import audit
    audit("use_app_task", tool=TOOL, task_id=task_id, app=_one_line(outcome.app_name, 60),
          status=outcome.status, error=outcome.error, request_chars=len(request),
          model_calls=outcome.model_calls, prompt_tokens=outcome.prompt_tokens,
          cached_tokens=outcome.cached_tokens, output_tokens=outcome.output_tokens, ms=outcome.ms,
          steps=[{"line": step_line(s.action), "outcome": s.outcome, "risk": s.risk,
                  "by_model": s.by_model} for s in outcome.steps])


def _acted(steps: list[Step]) -> int:
    """Steps the app carried out, or may have: an action it refused was still sent."""
    return sum(1 for s in steps if s.outcome in ("ok", "failed"))


# The lead of a result whose task Harbor's code ended after one step that worked. The
# registry counts it as a step that ran (so nothing retries it) without it ever saying
# the request is finished.
STEP_LEAD = "One step taken: "


def result_text(outcome: Outcome) -> str:
    """The short line the main model reads. "Done: " and "Needs an answer: " are the
    only successes (registry.classify_tool_outcome); everything else is a failure in
    parentheses, marked not-done when nothing reached the app."""
    app = _one_line(outcome.app_name, 60)
    summary = _one_line(outcome.summary, 200).rstrip(".")
    acted = _acted(outcome.steps)
    if outcome.status == "done" and outcome.ended_by_code:
        # Code ended the task after one step: never "Done", so the main model can't
        # read it as the request being finished (registry.classify_tool_outcome).
        body = summary or "I took one step"
        if app and app.lower() not in body.lower():
            body += f" in {app}"
        return f"{STEP_LEAD}{body}. I have not checked that the request is finished."
    if outcome.status == "done":
        body = summary or "; ".join(_one_line(s.said, 60) for s in outcome.steps if s.outcome == "ok")
        body = body or "nothing needed doing"
        if app and app.lower() not in body.lower():
            body += f" in {app}"
        return f"Done: {body}."
    if outcome.status == "ask":
        # The inner model wrote the question after reading the window: one safe line,
        # marked as its own. "Needs an answer: " stays first (registry.classify_tool_outcome).
        from service.screen.loop import safe_question
        question = safe_question(outcome.summary) if outcome.summary.strip() else "What should Harbor do next?"
        said = f"Needs an answer: {ASKED_BY_HELPER} {question}"
        if acted:
            return f"{said} ({acted} step(s) already ran.)"
        return not_done(said, question=question)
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
    if not on_this_mac():
        return REMOTE_REFUSAL
    return ""


def mac_language() -> str:
    """The Mac's first preferred language ("en-GB"), or "" when it can't be read.

    Read the way Harbor already reads the Mac's locale (service/assistant/brief.py):
    the global preferences file, AppleLanguages first, else AppleLocale. A successful
    read is kept for a minute; its age is checked on each call (no thread, no timer)."""
    now = _clock()
    if _LANGUAGE and now - _LANGUAGE["at"] < LANGUAGE_TTL_S:
        return _LANGUAGE["value"]
    _LANGUAGE.clear()
    value = ""
    try:
        import plistlib
        from pathlib import Path
        with (Path.home() / "Library/Preferences/.GlobalPreferences.plist").open("rb") as f:
            prefs = plistlib.load(f)
        languages = prefs.get("AppleLanguages") if isinstance(prefs, dict) else None
        if isinstance(languages, list) and languages and isinstance(languages[0], str):
            value = languages[0]
        elif isinstance(prefs, dict) and isinstance(prefs.get("AppleLocale"), str):
            value = prefs["AppleLocale"]
    except Exception:  # noqa: BLE001 - unreadable is unknown, and unknown is not English
        value = ""
    value = value.strip()
    if value:
        _LANGUAGE.update(value=value, at=now)
    return value


def english_mac(language: str | None = None) -> bool:
    lang = (mac_language() if language is None else language or "").strip().lower()
    return lang == "en" or lang.startswith(("en-", "en_"))


async def run(task: Any, *, run_task=None, driver=None, completer=None, language: str | None = None) -> str:
    """One app-control task for the turn bound now (service/screen/turn.py).
    `run_task`, `driver`, `completer` and `language` (the Mac's preferred
    language) stand in for the real ones in tests."""
    if (why := _refusal()):
        return not_done(f"({why})")
    if not english_mac(language):
        return not_done(f"({ENGLISH_ONLY})")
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
    # Filled in by the task as it goes, so a task that is cancelled or breaks is
    # still audited with the steps it performed.
    progress = Outcome(status="stopped", summary="")
    try:
        # Text typed and apps opened without a card must be in the task AND in the
        # person's own message for the turn (service/screen/risk.py from_request).
        with person_said(turn.prompt if turn is not None else ""):
            outcome = await run_task(request, driver=wrapped, complete=completer, gate=gate,
                                     limits=limits_for(getattr(completer, "model", "")), task_id=task_id,
                                     outcome=progress)
    except asyncio.CancelledError:
        progress.status, progress.summary, progress.error = "stopped", "Stopped", "cancelled"
        progress.ms = int((time.monotonic() - started) * 1000)
        _audit(task_id, request, progress)
        raise
    except Exception as exc:  # noqa: BLE001 - the loop broke; the app may hold the task
        await wrapped.end(task_id)
        outcome = progress
        outcome.status, outcome.summary, outcome.error = "failed", "", type(exc).__name__
        outcome.ms = int((time.monotonic() - started) * 1000)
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
