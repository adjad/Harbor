"""Ideate's ideas on disk: one folder per idea, its meta and its conversation.

Layout, under Harbor's data folder (service.paths.MOE_DIR, so HARBOR_HOME moves it):

    ideate/ideas/<id>/meta.json      name, mode, status, times
    ideate/ideas/<id>/events.jsonl   the conversation: what the person said, what Ideate
                                     answered, and how each turn ended

The old coding projects (ideate/projects/) are left where they are and never read.
"""
from __future__ import annotations

import collections
import json
import re
import secrets
import threading
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from service import paths
from service.ideate import config

STATUSES = ("idle", "running", "done", "failed", "cancelled")
ACTIVE = frozenset({"running"})
KINDS = config.KINDS
# user: what the person said. text: one whole reply. done/error/stopped: how a turn ended.
EVENT_KINDS = ("user", "text", "done", "error", "stopped")

_ID = re.compile(r"[a-z0-9]{8}")


class IdeaNotFound(LookupError):
    pass


def ideas_root() -> Path:
    """Read at call time, so a test (or HARBOR_HOME) moving MOE_DIR is followed."""
    return Path(paths.MOE_DIR) / "ideate" / "ideas"


def valid_id(idea_id: str) -> bool:
    return isinstance(idea_id, str) and bool(_ID.fullmatch(idea_id))


def new_id() -> str:
    alphabet = "abcdefghijklmnopqrstuvwxyz0123456789"
    return "".join(secrets.choice(alphabet) for _ in range(8))


_FILLER = frozenset({"a", "an", "the", "please", "can", "you", "could", "would", "i", "want", "me",
                     "brainstorm", "ideas", "idea", "give", "some", "sketch", "out", "refine", "write",
                     "help", "think", "through", "come", "up", "with", "about", "for", "to", "of", "my",
                     "on", "as", "in", "that", "which", "let's", "lets", "new", "few", "draft"})


def display_name(prompt: str, limit: int = 28) -> str:
    """A short, safe title from the prompt: letters, digits, spaces and a little punctuation,
    the first few meaningful words, at most `limit` characters. Never empty."""
    text = unicodedata.normalize("NFKC", str(prompt or ""))
    text = "".join(ch if (ch.isalnum() or ch in " -'") else " " for ch in text)
    words = [w.strip("-'") for w in text.split()]
    words = [w for w in words if w]
    meaningful = [w for w in words if w.lower() not in _FILLER] or words
    name = ""
    for word in meaningful[:5]:
        candidate = (name + " " + word).strip()
        if len(candidate) > limit:
            break
        name = candidate
    if not name and meaningful:
        name = meaningful[0][:limit]
    name = name.strip() or "Untitled idea"
    return name[0].upper() + name[1:]


def cap(text, limit: int) -> str:
    text = "" if text is None else str(text)
    text = text.replace("\x00", "")
    return text if len(text) <= limit else text[: limit - 1] + "…"


@dataclass
class Idea:
    id: str
    root: Path

    @property
    def meta_path(self) -> Path:
        return self.root / "meta.json"

    @property
    def events_path(self) -> Path:
        return self.root / "events.jsonl"


class Store:
    """Ideas and their conversations. Thread-safe; one lock per idea."""

    def __init__(self, root: Path | None = None):
        self._root = root
        self._locks: dict[str, threading.RLock] = {}
        self._guard = threading.Lock()
        self._seq: dict[str, int] = {}
        self._recovered: set[str] = set()

    @property
    def root(self) -> Path:
        return self._root if self._root is not None else ideas_root()

    def lock(self, idea_id: str) -> threading.RLock:
        with self._guard:
            return self._locks.setdefault(idea_id, threading.RLock())

    def idea(self, idea_id: str) -> Idea:
        if not valid_id(idea_id):
            raise IdeaNotFound(idea_id)
        idea = Idea(idea_id, self.root / idea_id)
        if not idea.meta_path.is_file():
            raise IdeaNotFound(idea_id)
        return idea

    def create(self, prompt: str, kind: str, name: str | None = None) -> Idea:
        paths.private_mkdirs(self.root)
        for _ in range(16):
            idea_id = new_id()
            folder = self.root / idea_id
            try:
                folder.mkdir(mode=0o700)
                break
            except FileExistsError:
                continue
        else:
            raise RuntimeError("could not pick an idea id")
        idea = Idea(idea_id, folder)
        now = time.time()
        meta = {"id": idea_id, "name": display_name(name or prompt),
                "kind": kind if kind in KINDS else config.DEFAULT_KIND,
                "status": "idle", "created_at": now, "updated_at": now, "turns": 0}
        self.write_meta(idea, meta)
        idea.events_path.touch(mode=0o600)
        return idea

    def list(self) -> list[dict]:
        rows = []
        if not self.root.is_dir():
            return rows
        for folder in self.root.iterdir():
            if not valid_id(folder.name) or folder.is_symlink():
                continue
            try:
                meta = self.meta(Idea(folder.name, folder))
            except (OSError, ValueError):
                continue
            rows.append(summary(meta))
        rows.sort(key=lambda row: row["updated_at"] or 0, reverse=True)
        return rows

    # meta ---------------------------------------------------------------------------------
    def meta(self, idea: Idea) -> dict:
        with self.lock(idea.id):
            data = json.loads(idea.meta_path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("bad meta")
            return data

    def write_meta(self, idea: Idea, meta: dict) -> None:
        with self.lock(idea.id):
            paths.private_write_bytes(idea.meta_path, json.dumps(meta, sort_keys=True).encode())

    def update(self, idea: Idea, **fields) -> dict:
        with self.lock(idea.id):
            meta = self.meta(idea)
            meta.update(fields)
            meta["updated_at"] = time.time()
            self.write_meta(idea, meta)
            return meta

    def recover(self, idea: Idea, running: bool) -> None:
        """An idea left answering by a service that stopped is failed, once, with a line why."""
        if running or idea.id in self._recovered:
            return
        with self.lock(idea.id):
            self._recovered.add(idea.id)
            meta = self.meta(idea)
            if meta.get("status") in ACTIVE:
                self.append(idea, "error", text="Harbor stopped while Ideate was answering. Try again.")
                self.update(idea, status="failed")

    # events -------------------------------------------------------------------------------
    def _last_seq(self, idea: Idea) -> int:
        if idea.id in self._seq:
            return self._seq[idea.id]
        last = 0
        try:
            with idea.events_path.open(encoding="utf-8") as handle:
                for line in handle:
                    try:
                        last = max(last, int(json.loads(line).get("seq", 0)))
                    except (ValueError, TypeError, AttributeError):
                        continue
        except FileNotFoundError:
            pass
        self._seq[idea.id] = last
        return last

    def append(self, idea: Idea, kind: str, *, text: str = "", mode: str = "") -> dict:
        if kind not in EVENT_KINDS:
            raise ValueError(kind)
        with self.lock(idea.id):
            seq = self._last_seq(idea) + 1
            event = {"seq": seq, "kind": kind, "text": cap(text, config.EVENT_TEXT_CHARS), "ts": time.time()}
            if mode:
                event["mode"] = mode
            paths.private_append_text(idea.events_path, json.dumps(event, ensure_ascii=False) + "\n")
            self._seq[idea.id] = seq
            return event

    def events(self, idea: Idea, after: int = 0, limit: int = config.EVENTS_PER_REPLY) -> list[dict]:
        # From the start (after == 0) the newest `limit` events are returned; after a seq, the
        # next `limit` events follow in order.
        out: collections.deque = collections.deque(maxlen=limit if after <= 0 else None)
        with self.lock(idea.id):
            try:
                with idea.events_path.open(encoding="utf-8") as handle:
                    for line in handle:
                        try:
                            event = json.loads(line)
                        except ValueError:
                            continue
                        if isinstance(event, dict) and int(event.get("seq", 0)) > after:
                            out.append(event)
            except FileNotFoundError:
                return []
        return list(out)[:limit] if after > 0 else list(out)


def summary(meta: dict) -> dict:
    return {key: meta.get(key) for key in ("id", "name", "kind", "status", "created_at", "updated_at")}
