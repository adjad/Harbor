"""Ask's small rules, with no display and no service: what ↑ brings back, which prompts wait,
what a slash command is, and what Ask says when something did not go through.

The Mac app has the same rules in AskRecall, PromptQueue, NotchCommand, AgentSend and
HarborClient.approval*; tests/test_linux_pages_ask.py holds both to the same cases.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Sequence


# ---- prompts and what is attached to them

@dataclass(frozen=True)
class Attachment:
    """Kept in memory for one question, never written anywhere. `fields` go into the /agent body."""

    kind: str
    """"image", "screen", "document" or "clip"."""
    name: str
    label: str
    fields: dict[str, Any] = field(compare=False, repr=False)

    @property
    def marker(self) -> str:
        return f"[{self.kind}]"

    @property
    def question(self) -> str:
        """What Ask asks when the box is empty."""
        return {"clip": "What happens in this clip?", "document": "Summarize this document.",
                "screen": "Explain what's on my screen."}.get(self.kind, "What's in this image?")


MARKERS = ("[image]", "[screen]", "[clip]", "[document]")
SERVICE_MARKERS = ("[image attached]", "[document attached]", "[video clip attached]", "[screen capture attached]")


@dataclass(frozen=True)
class Prompt:
    text: str
    attachment: Attachment | None = None
    by_voice: bool = False

    @property
    def shown(self) -> str:
        """The line in the chat: the attachment itself is not kept, only that there was one."""
        return f"{self.text} {self.attachment.marker}" if self.attachment else self.text


def without_marker(text: str) -> str:
    for marker in MARKERS:
        if text.endswith(" " + marker):
            return text[:-len(marker) - 1]
    return text


def ends_with_marker(text: str) -> bool:
    return without_marker(text) != text


class Queue:
    """One question at a time. Others wait behind it, in order.

    A question the service never ran goes back in the box, and those behind it wait for it."""

    def __init__(self) -> None:
        self.active: int | None = None
        self.held = False
        self._prompt: Prompt | None = None
        self._waiting: list[Prompt] = []
        self._next = 0

    def __len__(self) -> int:
        return len(self._waiting)

    @property
    def label(self) -> str:
        if not self._waiting:
            return ""
        return f"{len(self)} waiting for your message" if self.active is None and self.held else f"{len(self)} queued"

    def _begin(self, prompt: Prompt) -> tuple[int, Prompt]:
        self._next += 1
        self.active, self._prompt = self._next, prompt
        return self._next, prompt

    def submit(self, prompt: Prompt) -> tuple[int, Prompt] | None:
        if self.active is not None:
            self._waiting.append(prompt)
            return None
        self.held = False
        return self._begin(prompt)

    def resume(self) -> tuple[int, Prompt] | None:
        if self.active is not None or not self._waiting:
            return None
        self.held = False
        return self._begin(self._waiting.pop(0))

    def complete(self, turn: int) -> tuple[int, Prompt] | None:
        if self.active != turn:
            return None
        self.active = None
        if not self._waiting or self.held:
            return None
        return self._begin(self._waiting.pop(0))

    def drop(self, turn: int) -> Prompt | None:
        """Takes the question back; the ones behind it wait."""
        if self.active != turn:
            return None
        self.active, self.held = None, bool(self._waiting)
        return self._prompt

    def drop_to_front(self, turn: int) -> bool:
        prompt = self.drop(turn)
        if prompt is None:
            return False
        self._waiting.insert(0, prompt)
        self.held = True
        return True

    def reset(self) -> None:
        self.active, self.held = None, False
        self._waiting.clear()


# ---- ↑ and ↓ in the box

class Recall:
    """↑ in an empty box steps back through this chat's questions, ↓ forward again. Nothing is
    kept: they are read from the open chat each time."""

    LIMIT = 50
    SUMMARY = "Daily summary"       # a chat the Brief starts; nobody typed it

    def __init__(self) -> None:
        self.entries: list[str] = []
        self.index: int | None = None

    @classmethod
    def history(cls, questions: Sequence[str]) -> list[str]:
        """The chat's questions, newest first."""
        turns = list(questions)
        if turns and turns[0].strip() == cls.SUMMARY:
            turns.pop(0)
        found: list[str] = []
        for raw in reversed(turns):
            text = without_marker(raw.strip()).strip()
            if text in SERVICE_MARKERS:
                continue
            for marker in SERVICE_MARKERS:
                if text.endswith("\n" + marker):
                    text = text[:-len(marker) - 1].strip()
                    break
            if text and (not found or found[-1] != text):
                found.append(text)
                if len(found) == cls.LIMIT:
                    break
        return found

    def step(self, key: str, box: str, history: Callable[[], list[str]]) -> str | None:
        """The new text for the box, or None when the key is the box's own. The same text back
        means: keep the key, change nothing."""
        i = self.index
        if i is not None and i < len(self.entries) and self.entries[i] == box:
            if key == "up":
                if i + 1 < len(self.entries):
                    self.index = i + 1
                return self.entries[self.index]
            if i == 0:
                self.end()
                return ""
            self.index = i - 1
            return self.entries[i - 1]
        self.end()
        if key != "up" or box:
            return None
        found = history()
        if not found:
            return None
        self.entries, self.index = found, 0
        return found[0]

    def end(self) -> None:
        self.entries, self.index = [], None


# ---- slash commands

@dataclass(frozen=True)
class Command:
    name: str
    summary: str
    page: str = ""
    """The page it opens; the command is offered only when that page is here."""
    exact: bool = False
    """Runs only when typed in full, so a shorter word never stands in for it."""

    @property
    def title(self) -> str:
        return "/" + self.name


COMMANDS = (
    Command("today", "Open your day", "day"),
    Command("memory", "Open Memory", "learned"),
    Command("research", "Research your next prompt", "research"),
    Command("settings", "Settings", "settings"),
    Command("new", "Start a new chat"),
    Command("about", "Tell Harbor about yourself", "setup"),
    Command("resetharbor", "Erase Harbor's data and start over (keeps the model)", "settings", exact=True),
    Command("screen", "Explain what's on my screen", exact=True),
)


def command_word(text: str) -> str | None:
    found = re.fullmatch(r"/([A-Za-z]*)", text.strip())
    return found[1].lower() if found else None


def suggestions(text: str, commands: Iterable[Command] = COMMANDS) -> list[Command]:
    word = command_word(text)
    return [] if word is None else [c for c in commands if c.name.startswith(word)]


def match(text: str, commands: Iterable[Command] = COMMANDS) -> Command | None:
    word = command_word(text)
    if not word:
        return None
    commands = list(commands)
    for command in commands:
        if command.name == word:
            return command
    near = [c for c in commands if not c.exact and c.name.startswith(word)]
    return near[0] if len(near) == 1 else None


def route_prefix(text: str) -> tuple[str, str] | None:
    """("ideate" or "ask", the rest) for "/ideate x", "/ask x" and "ask: x"."""
    trimmed = text.strip()
    for word in ("ideate", "ask"):
        found = re.match(rf"/{word}(?:\s+|$)", trimmed, re.IGNORECASE)
        if found:
            return word, trimmed[found.end():].strip()
    if trimmed[:4].lower() == "ask:":
        return "ask", trimmed[4:].strip()
    return None


# ---- the questions under an empty Ask

STARTERS = ("What can you do?", "What's on my calendar today?", "Any emails I need to reply to?",
            "Is my data private?", "How do I use Harbor?")
_READS = {"What's on my calendar today?": "calendar", "Any emails I need to reply to?": "email"}


def starters(unreadable: set[str] | None) -> list[str]:
    """The general ones, without those about a source Harbor can't read. None: not known yet."""
    blocked = {"calendar", "email"} if unreadable is None else unreadable
    return [s for s in STARTERS if _READS.get(s) not in blocked][:4]


def suggested(body: Any) -> tuple[list[str], list[str]] | None:
    """(prompts, sources being read again) from /assistant/ask/suggestions, or None."""
    if not isinstance(body, dict) or not isinstance(body.get("prompts"), list):
        return None
    prompts: list[str] = []
    for raw in body["prompts"]:
        text = " ".join(raw.split()) if isinstance(raw, str) else ""
        # A prompt from the service is never a command.
        if text and len(text) <= 120 and not text.startswith("/") \
                and text.lower() not in (p.lower() for p in prompts):
            prompts.append(text)
    nudged = body.get("nudged")
    return prompts[:4], [n for n in nudged if isinstance(n, str)] if isinstance(nudged, list) else []


def greeting(name: str) -> str:
    first = name.split()
    return f"Hi, {first[0]}." if first else ""


# ---- what Ask says

def put_back_notice(why: str, *, unsent: bool, waiting: int, place: str = "box", set_aside: int = 1) -> str:
    """For a question that did not go through: why, where it is now, and what waits behind it."""
    why = why if unsent and why else "Harbor didn't answer."
    if place == "queued":
        return why + " That message is first in line; it sends after the one in the box (or press Return on an empty box)."
    if place == "aside":
        more = ""
        if set_aside > 1:
            more = f" {set_aside - 1} earlier set-aside message{' stays' if set_aside == 2 else 's stay'} behind it."
        return (why + " It may have started on that message, so it won't be sent again by itself."
                " Press Return on an empty box to bring it back." + more)
    text = why + " Your message is back in the box. Press Return to send it again."
    if waiting:
        text += f" {waiting} queued message{'' if waiting == 1 else 's'} will follow it."
    return text


def not_ready(code: str, message: str) -> str | None:
    """"setup" or "starting" when a turn failed only because the model isn't up; nothing ran."""
    if code == "setup_needed":
        return "setup"
    if code in ("model_loading", "engine_starting"):
        return "starting"
    text = message.lower()
    if "isn't downloaded" in text or "finish setup" in text:
        return "setup"
    if any(w in text for w in ("trying to restart it", "did not become ready", "still loading", "still starting")):
        return "starting"
    return None


def not_ready_notice(kind: str, will_retry: bool) -> str:
    if kind == "setup":
        return ("Harbor's AI model isn't set up yet. Finish setup, or choose a model in Settings. "
                "Then press Return: your question is waiting in the box.")
    if will_retry:
        return "Harbor's AI is still starting up. Your question is in the box, and I'll send it again in a few seconds."
    return "Harbor's AI is still starting up. Your question is back in the box; press Return in a moment."


def always_line(tool: str, scope: str) -> str:
    """What "Always allow" would cover. Nobody can agree to a limit they can't see."""
    name = tool.replace("_", " ").strip() or "this"
    return f"Always allow applies to {name} on {scope}." if scope else f"Always allow applies to every {name} action."


# The answer to an approval card. An Allow whose reply was lost may still run the action, so it is
# never called failed, and what Ask says about it never claims that nothing happened.
MAY_HAVE_RUN = ("Harbor's service didn't answer in time. Your answer may already have been taken, so the "
                "action may have run. Check before asking again.")
EARLIER_ALLOW = ("Your earlier Allow may already have gone through, so the action may have run. "
                 "Check before asking again.")
DECLINE_SLOW = "Harbor's service was slow to answer, but nothing was done."
NO_REPLY = ("Harbor's service didn't answer. Your Allow may still go through, so the action may run. "
            "Check before answering again.")


def approval_outcome(status: int, body: Any) -> str:
    """"delivered", "ended" (nothing was waiting for it), "lost" (refused) or "no_reply"."""
    if status == 0:
        return "no_reply"
    if 200 <= status < 300 and isinstance(body, dict):
        if body.get("ok") is True:
            return "delivered"
        if body.get("ok") is False:
            return "ended"
    return "lost"


def approval_gone(allowed: bool, earlier_allow: bool, retried: bool) -> str:
    """The line when the service says nothing is waiting for the card any more. `retried`: an
    earlier try of this same answer got no reply, so it may be the one that was taken."""
    if earlier_allow and not allowed:
        return EARLIER_ALLOW
    if not (retried or earlier_allow):
        return "That request had already ended, so nothing was done."
    return MAY_HAVE_RUN if allowed or earlier_allow else DECLINE_SLOW


DRAFT_MAY_HAVE_SENT = "It may have gone out. Check the conversation before sending again."


def draft_outcome(status: int, body: Any) -> tuple[str, str]:
    """("sent", "failed" or "unknown", the line for the card). Unknown is never offered again."""
    if status == 0 or not isinstance(body, dict):
        return "unknown", "Harbor's message service didn't answer. " + DRAFT_MAY_HAVE_SENT
    if body.get("status") == "unknown":
        return "unknown", "The text wasn't confirmed. " + DRAFT_MAY_HAVE_SENT
    said = body.get("result")
    said = said if isinstance(said, str) and said else "The message was not sent."
    if status == 200 and body.get("ok") is True:
        return "sent", "Handed over; delivery isn't confirmed yet." if said.startswith("Handed to") else "Sent"
    return "failed", said
