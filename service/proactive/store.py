"""Persistent state for the proactive engine, under $HARBOR_HOME/proactive.

Three private JSON files, each written atomically with 0600 permissions:

- ``triage.json``: the per-item checkpoint. Keyed by item id, holding the
  content hash it was read at and the validated triage result, so an item is
  never sent to the model twice for the same content.
- ``state.json``: the last cycle's output (cards, model to-dos, threads, day
  summary) plus the judge's input key and when it ran.
- ``decisions.json``: what the user did — dismissed cards, done to-dos, fired
  cards — keyed so that nothing they finished or waved away resurfaces —
  and ``auto_added``: each auto-add's outcome by fingerprint, holding the
  native identifier Undo deletes (autoadd.py).

Nothing here calls a model or a native source.
"""
from __future__ import annotations

import json
import os
import threading
import time
import traceback
from contextlib import contextmanager
from pathlib import Path

_DONE_SHOWN_S = 24 * 3600
_KEEP_S = 14 * 86400
_AUTO_KEEP_S = 90 * 86400
# Inside triage_batch(), checkpoints are written at most this many puts or
# seconds apart, and once more when the batch ends.
_TRIAGE_FLUSH_PUTS = 20
_TRIAGE_FLUSH_S = 30.0


def base_dir() -> Path:
    from service.paths import moe_dir
    return moe_dir() / "proactive"


class ProactiveStore:
    def __init__(self, base: Path | None = None):
        self.base = Path(base) if base is not None else base_dir()
        self._lock = threading.RLock()
        self._cache: dict[str, dict] = {}
        self._triage_batching = 0
        self._triage_unwritten = 0
        self._triage_written_at = 0.0
        self._triage_last_at = 0.0

    def _mutating(self) -> bool:
        """Whether this thread holds the lock: a writer, which gets the live
        dicts it changes and then _write()s. Every other caller (the Today
        endpoint reads from a worker thread) gets a copy that cannot change
        while it iterates."""
        owned = getattr(self._lock, "_is_owned", None)
        return bool(owned and owned())

    # --- files ---------------------------------------------------------------

    def _read(self, name: str) -> dict:
        """The file's contents, cached. A missing file starts empty. A corrupt one is moved
        aside first (so it is kept, not overwritten). Any other read failure (a transient
        OSError) is NOT cached: the caller gets an empty dict, the next call retries, and
        _write refuses to replace the file with that empty dict."""
        with self._lock:
            if name not in self._cache:
                path = self.base / name
                try:
                    data = json.loads(path.read_text())
                except FileNotFoundError:
                    data = {}
                except ValueError:
                    data = None
                except OSError:
                    traceback.print_exc()
                    return {}
                if not isinstance(data, dict):
                    try:
                        path.replace(path.with_name(f"{path.name}.corrupt-{int(time.time())}"))
                    except OSError:
                        traceback.print_exc()
                        return {}
                    data = {}
                self._cache[name] = data
            return self._cache[name]

    def _write(self, name: str) -> None:
        with self._lock:
            data = self._read(name)
            if name not in self._cache:
                print(f"proactive store: {name} could not be read; not overwriting it")
                return
            try:
                self.base.mkdir(mode=0o700, parents=True, exist_ok=True)
                path = self.base / name
                tmp = path.with_suffix(".tmp")
                # Private from the first byte: these files describe mail and texts.
                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "w") as handle:
                    handle.write(json.dumps(data, default=str))
                os.chmod(tmp, 0o600)
                tmp.replace(path)
            except OSError:
                traceback.print_exc()

    # --- triage checkpoint ---------------------------------------------------

    def triage_get(self, item_id: str, content_hash: str) -> dict | None:
        """The checkpointed entry for this exact content, or None."""
        entry = self._read("triage.json").get(item_id)
        if isinstance(entry, dict) and entry.get("hash") == content_hash:
            return entry
        return None

    def triage_put(self, item_id: str, content_hash: str, result: dict | None, *,
                   status: str, account: str = "", now: float | None = None) -> dict:
        with self._lock:
            data = self._read("triage.json")
            old = data.get(item_id) if isinstance(data.get(item_id), dict) else {}
            attempts = (old.get("attempts", 0) + 1) if old.get("hash") == content_hash and status == "failed" else (
                1 if status == "failed" else 0)
            entry = {"hash": content_hash, "status": status, "result": result, "account": account,
                     "at": time.time() if now is None else now, "attempts": attempts}
            data[item_id] = entry
            self._triage_last_at = entry["at"]
            self._triage_unwritten += 1
            if (not self._triage_batching or self._triage_unwritten >= _TRIAGE_FLUSH_PUTS
                    or time.monotonic() - self._triage_written_at >= _TRIAGE_FLUSH_S):
                self._triage_flush()
            return entry

    @contextmanager
    def triage_batch(self):
        """A cycle's run of triage_put calls: one write per _TRIAGE_FLUSH_PUTS puts
        or _TRIAGE_FLUSH_S seconds, and the rest when the batch ends however it ends."""
        with self._lock:
            if not self._triage_batching:
                self._triage_written_at = time.monotonic()
            self._triage_batching += 1
        try:
            yield
        finally:
            with self._lock:
                self._triage_batching -= 1
                if not self._triage_batching and self._triage_unwritten:
                    self._triage_flush()

    def _triage_flush(self) -> None:
        data = self._read("triage.json")
        # Nothing older than 14 days is kept: sources are read 7 days back.
        cutoff = self._triage_last_at - _KEEP_S
        for key in [k for k, v in data.items() if float((v or {}).get("at") or 0) < cutoff]:
            data.pop(key, None)
        # Bounded: the oldest checkpoints go first.
        if len(data) > 2000:
            for key in sorted(data, key=lambda k: data[k].get("at", 0))[:len(data) - 2000]:
                data.pop(key, None)
        self._write("triage.json")
        self._triage_unwritten = 0
        self._triage_written_at = time.monotonic()

    # --- cycle output ---------------------------------------------------------

    def state(self) -> dict:
        mutating = self._mutating()
        with self._lock:
            data = self._read("state.json")
            # Writers replace the values they change, so a shallow copy is a stable view.
            return data if mutating else dict(data)

    def save_state(self, **values) -> None:
        with self._lock:
            self._read("state.json").update(values)
            self._write("state.json")

    def card(self, card_id: str) -> dict | None:
        for card in self.state().get("cards") or []:
            if card.get("id") == card_id:
                return card
        return None

    def update_card(self, card: dict) -> None:
        with self._lock:
            state = self.state()
            state["cards"] = [card if c.get("id") == card["id"] else c for c in state.get("cards") or []]
            self._write("state.json")

    def remove_card(self, card_id: str) -> None:
        with self._lock:
            state = self.state()
            state["cards"] = [c for c in state.get("cards") or [] if c.get("id") != card_id]
            self._write("state.json")

    # --- decisions --------------------------------------------------------------

    def decisions(self) -> dict:
        mutating = self._mutating()
        with self._lock:
            data = self._read("decisions.json")
            for key in ("dismissed", "done", "fired", "suppressed", "unknown", "unknown_threads"):
                if not isinstance(data.get(key), dict):
                    data[key] = {}
            if mutating:
                return data
            # Writers add to these maps in place: copy each one level down.
            return {k: dict(v) if isinstance(v, dict) else v for k, v in data.items()}

    def prune(self, now: float | None = None) -> None:
        """Forget decisions older than 14 days; their sources are long out of the window."""
        now = time.time() if now is None else now
        with self._lock:
            data = self.decisions()
            def stamp(v):
                return float(v.get("at") or 0) if isinstance(v, dict) else float(v or 0)
            for key in ("dismissed", "fired", "suppressed", "done", "unknown", "unknown_threads"):
                data[key] = {k: v for k, v in data[key].items() if now - stamp(v) < _KEEP_S}
            if isinstance(data.get("held_asks"), dict):
                data["held_asks"] = {k: v for k, v in data["held_asks"].items() if now - stamp(v) < _KEEP_S}
            # Auto-add fingerprints outlive every source window many times over.
            data["auto_added"] = {k: v for k, v in self.auto_added().items() if now - stamp(v) < _AUTO_KEEP_S}
            self._write("decisions.json")

    # --- auto-add (autoadd.py) -------------------------------------------------

    def auto_added(self) -> dict[str, dict]:
        """Every auto-add outcome by fingerprint: added (with the native
        identifier Undo deletes), undone, unknown, failed or blocked."""
        data = self._read("decisions.json")
        if not isinstance(data.get("auto_added"), dict):
            data["auto_added"] = {}
        return data["auto_added"]

    def auto_add_put(self, fingerprint: str, entry: dict) -> None:
        with self._lock:
            self.auto_added()[fingerprint] = dict(entry)
            self._write("decisions.json")

    def auto_add_drop(self, fingerprint: str) -> None:
        """Forget one outcome: only for an in-flight mark whose write then did nothing."""
        with self._lock:
            if self.auto_added().pop(fingerprint, None) is not None:
                self._write("decisions.json")

    def auto_added_since(self, since: float) -> int:
        """Writes dispatched since `since` that may have landed (the daily cap)."""
        with self._lock:
            return sum(1 for v in self.auto_added().values()
                       if isinstance(v, dict) and v.get("status") in ("added", "undone", "unknown", "undo_unknown")
                       and float(v.get("at") or 0) >= since)

    def suppressed_fingerprints(self) -> set[str]:
        """Source fingerprints (item id + content hash) the user already handled:
        a dismissed or fired card, a done to-do. An item built only from these
        never comes back."""
        with self._lock:
            return set(self.decisions()["suppressed"])

    @staticmethod
    def _hold_asks(data: dict, asks, now: float) -> None:
        """Asks handled through a card (dismissed or fired): un-checking the
        to-do for the same ask must not bring them back."""
        if not isinstance(data.get("held_asks"), dict):
            data["held_asks"] = {}
        for ask in asks or []:
            if isinstance(ask, str) and ask:
                data["held_asks"][ask] = now

    def _suppress(self, fingerprints, now: float) -> None:
        data = self.decisions()
        for fp in fingerprints or []:
            if isinstance(fp, str) and fp:
                data["suppressed"][fp] = now

    def mark_handled(self, fingerprints, asks=(), now: float | None = None) -> None:
        """The user already did this outside Harbor, before it got a card: it stays
        away like a dismissed card, until a new message changes the conversation."""
        now = time.time() if now is None else now
        with self._lock:
            data = self.decisions()
            self._suppress(fingerprints, now)
            self._suppress(asks, now)
            self._hold_asks(data, asks, now)
            self._write("decisions.json")

    def mark_unknown(self, card: dict, now: float | None = None) -> None:
        """A send whose outcome is unknown: the card stays locked, across cycles
        and restarts, until it is dismissed or its to-do marked handled."""
        with self._lock:
            at = time.time() if now is None else now
            data = self.decisions()
            data["unknown"][card["id"]] = {"at": at, "todo_id": card.get("todo_id")}
            # The whole conversation too, for an hour: a fresh card for the same
            # chat must not offer the send again while it may have gone out.
            for ref in _card_refs(card):
                data["unknown_threads"][ref] = at
            self._write("decisions.json")

    def unknown_cards(self) -> set[str]:
        with self._lock:
            return set(self.decisions()["unknown"])

    def locked(self, card: dict, now: float | None = None) -> bool:
        """The card, or its conversation within the last hour, had an unknown send."""
        now = time.time() if now is None else now
        with self._lock:
            data = self.decisions()
            if card.get("id") in data["unknown"]:
                return True
            return any(now - float(data["unknown_threads"].get(ref) or 0) < THREAD_LOCK_S
                       for ref in _card_refs(card) if ref in data["unknown_threads"])

    def dismiss_card(self, card: dict, now: float | None = None) -> None:
        now = time.time() if now is None else now
        with self._lock:
            data = self.decisions()
            data["unknown"].pop(card["id"], None)
            for ref in _card_refs(card):
                data["unknown_threads"].pop(ref, None)
            data["dismissed"][card["id"]] = now
            self._suppress(card.get("fingerprints"), now)
            self._suppress(card.get("asks"), now)       # the ask itself, not only the content hash it had
            self._hold_asks(data, card.get("asks"), now)
            self._write("decisions.json")
        self.remove_card(card["id"])

    def record_fire(self, card: dict, result: dict, now: float | None = None) -> None:
        """Called only after a verified success: the card goes, its to-do is done."""
        now = time.time() if now is None else now
        with self._lock:
            data = self.decisions()
            data["fired"][card["id"]] = {"at": now, "method": (card.get("action") or {}).get("method"),
                                         "status": result.get("status", "succeeded")}
            self._suppress(card.get("fingerprints"), now)
            self._suppress(card.get("asks"), now)
            self._hold_asks(data, card.get("asks"), now)
            if card.get("todo_id") and (card.get("action") or {}).get("method") == "block_time":
                # Time is held for it; the work itself isn't done.
                data.setdefault("added_to_day", {})[card["todo_id"]] = {"at": now,
                                                                       "task_id": result.get("task_id") or ""}
            elif card.get("todo_id"):
                data["done"][card["todo_id"]] = {"at": now, "todo": _todo_snapshot(card)}
            self._write("decisions.json")
        self.remove_card(card["id"])

    def set_todo_done(self, todo: dict, done: bool, now: float | None = None) -> None:
        now = time.time() if now is None else now
        with self._lock:
            data = self.decisions()
            if done:
                data["done"][todo["id"]] = {"at": now, "todo": {**todo, "done": True}}
                data["unknown"] = {k: v for k, v in data["unknown"].items()
                                   if not (isinstance(v, dict) and v.get("todo_id") == todo["id"])}
                self._suppress(todo.get("fingerprints"), now)
                self._suppress(todo.get("asks"), now)
            else:
                data["done"].pop(todo["id"], None)
                for fp in todo.get("fingerprints") or []:
                    data["suppressed"].pop(fp, None)
                # An ask also dismissed or fired through its card stays handled.
                held = data.get("held_asks") if isinstance(data.get("held_asks"), dict) else {}
                for ask in todo.get("asks") or []:
                    if ask not in held:
                        data["suppressed"].pop(ask, None)
            self._write("decisions.json")

    def done_todos(self, now: float | None = None) -> dict[str, dict]:
        """To-dos marked done in the last day, shown checked; older ones drop off.
        So does a mark for an earlier ask in a conversation whose stored to-do
        is now about a new one (someone wrote again): that to-do is open."""
        from service.proactive.stable import done_covers
        now = time.time() if now is None else now
        asks = {t.get("id"): t.get("asks") for t in self.state().get("todos") or [] if isinstance(t, dict)}
        out = {}
        for todo_id, entry in self.decisions()["done"].items():
            if isinstance(entry, dict) and now - float(entry.get("at") or 0) < _DONE_SHOWN_S \
                    and done_covers(entry, asks.get(todo_id)):
                out[todo_id] = entry
        return out

    # The newest cleared rows kept; older ones lapse.
    _CLEARED_KEPT = 500

    def clear_item(self, item_id: str, fingerprint: str, now: float | None = None, *,
                   ask: str | None = None) -> None:
        """Hide one to-do or thread from the Brief while it still reads
        ``fingerprint`` (cycle.item_fingerprint). Only this record changes:
        nothing in Reminders, Mail or Messages, and no to-do is checked off.

        ``ask`` (stable.ask_key) names what the row was about: a conversation
        and its latest incoming message. The row stays hidden while that ask
        stands even if its wording is rewritten by the next cycle, and the same
        ask never comes back as a card or a to-do; a new message is a new ask."""
        now = time.time() if now is None else now
        with self._lock:
            data = self._read("decisions.json")
            cleared = data.get("cleared") if isinstance(data.get("cleared"), dict) else {}
            cleared[item_id] = {"fp": fingerprint, "at": now, **({"ask": ask} if ask else {})}
            if ask:
                self._suppress([ask], now)
            if len(cleared) > self._CLEARED_KEPT:
                newest = sorted(cleared.items(), key=lambda kv: -float((kv[1] or {}).get("at") or 0))
                cleared = dict(newest[:self._CLEARED_KEPT])
            data["cleared"] = cleared
            self._write("decisions.json")

    def cleared(self) -> dict[str, str]:
        """{item id: fingerprint} for every row cleared from the Brief."""
        with self._lock:
            value = self._read("decisions.json").get("cleared")
            if not isinstance(value, dict):
                return {}
            return {k: v["fp"] for k, v in value.items() if isinstance(v, dict) and isinstance(v.get("fp"), str)}

    def cleared_asks(self) -> set[str]:
        """The asks (stable.ask_key) of every row cleared from the Brief."""
        with self._lock:
            value = self._read("decisions.json").get("cleared")
            if not isinstance(value, dict):
                return set()
            return {v["ask"] for v in value.values() if isinstance(v, dict) and isinstance(v.get("ask"), str)}

    def is_done(self, todo_id: str) -> bool:
        with self._lock:
            return todo_id in self.decisions()["done"]

    def adopt_note_marks(self, notes) -> int:
        """Once, after an update: a Notes to-do's id was its line number and is now its
        words (sources.note_items). A done mark, a Clear or a handled fingerprint kept
        under the old id moves to the new one, but only when it is provably about the
        same words: the old fingerprint carries the line's content hash, a done mark's
        stored to-do carries that fingerprint, a Clear carries the row's text. A mark
        whose line now reads differently stays where it was and hides nothing.
        A note's reference (notes_tools.raw_notes_snapshot) hashes the whole note and
        its place in the list, so this only finds marks while the notes are unchanged
        since the mark: after any edit or reorder the to-do shows again, once.
        Returns how many marks moved."""
        from service.proactive.cycle import item_fingerprint
        from service.proactive.prepare import todo_id
        moved = 0
        with self._lock:
            data = self.decisions()
            cleared = data.get("cleared") if isinstance(data.get("cleared"), dict) else {}
            for note in notes or []:
                legacy, new, digest = note.get("legacy_id"), note.get("id"), note.get("hash")
                if not (isinstance(legacy, str) and legacy and isinstance(new, str) and new
                        and legacy != new and isinstance(digest, str) and digest):
                    continue
                old_fp, new_fp = f"{legacy}:{digest}", f"{new}:{digest}"
                if old_fp in data["suppressed"] and new_fp not in data["suppressed"]:
                    data["suppressed"][new_fp] = data["suppressed"].pop(old_fp)
                    moved += 1
                old_todo, new_todo = todo_id(legacy), todo_id(new)
                entry = data["done"].get(old_todo)
                todo = entry.get("todo") if isinstance(entry, dict) else None
                if isinstance(todo, dict) and new_todo not in data["done"] \
                        and old_fp in (todo.get("fingerprints") or []):
                    data["done"][new_todo] = {**entry, "todo": {**todo, "id": new_todo, "fingerprints": [
                        new_fp if fp == old_fp else fp for fp in todo.get("fingerprints") or []]}}
                    del data["done"][old_todo]
                    moved += 1
                row = cleared.get(old_todo)
                if isinstance(row, dict) and new_todo not in cleared \
                        and row.get("fp") == item_fingerprint(note.get("title"), None):
                    cleared[new_todo] = cleared.pop(old_todo)
                    data["cleared"] = cleared
                    moved += 1
            if moved:
                self._write("decisions.json")
        return moved

    def mark_added_to_day(self, todo_id: str, task_id: str, now: float | None = None) -> None:
        with self._lock:
            # What the mark covers: the to-do's ask now, not the next one in its conversation.
            asks = next((t.get("asks") for t in self.state().get("todos") or []
                         if isinstance(t, dict) and t.get("id") == todo_id), None)
            data = self._read("decisions.json")
            data.setdefault("added_to_day", {})[todo_id] = {"at": time.time() if now is None else now,
                                                            "task_id": task_id, "asks": list(asks or [])}
            self._write("decisions.json")

    def added_to_day(self) -> dict:
        with self._lock:
            value = self._read("decisions.json").get("added_to_day")
            return dict(value) if isinstance(value, dict) else {}

    def erase_account(self, account: str) -> None:
        """Forget every proactive record for one account (a linked account's
        Disconnect & erase): cards, to-dos, threads, summaries, triage
        checkpoints and done/added records. A cycle already running drops
        that account's results instead of saving them (erased_at)."""
        account = (account or "").strip().casefold()
        if not account or account == OWNER:
            return                       # the owner's own data is never erased through a linked account
        def mine(x) -> bool:
            # Texts, Notes and Reminders are the owner's even when an older
            # build tagged them with an address that matches this account.
            if not isinstance(x, dict) or str(x.get("account") or "").casefold() != account:
                return False
            kind = str(((x.get("sources") or [{}])[0] or {}).get("kind") or "") if "sources" in x \
                else str(x.get("source") or x.get("kind") or "")
            return kind not in _OWNER_ONLY
        with self._lock:
            state = self.state()
            for key in ("cards", "todos", "threads", "notes"):
                state[key] = [x for x in state.get(key) or [] if not mine(x)]
            state["accounts"] = [a for a in state.get("accounts") or [] if str(a).casefold() != account]
            if isinstance(state.get("seen"), dict):     # who wrote it, and what they named
                state["seen"] = {k: v for k, v in state["seen"].items() if not mine(v)}
            for key in ("summaries", "judged"):
                if isinstance(state.get(key), dict):
                    state[key] = {k: v for k, v in state[key].items() if str(k).casefold() != account}
            self._write("state.json")
            triage = self._read("triage.json")
            for key in [k for k, v in triage.items() if mine(v)]:
                triage.pop(key, None)
            self._write("triage.json")
            data = self.decisions()
            data["done"] = {k: v for k, v in data["done"].items() if not mine((v or {}).get("todo"))}
            # Auto-add records keep only their fingerprint and outcome (so an
            # erased account's item is still never re-added): no words, no who.
            for key, record in list(self.auto_added().items()):
                if isinstance(record, dict) and str(record.get("account") or "").casefold() == account \
                        and record.get("source") not in _OWNER_ONLY:
                    data["auto_added"][key] = {k: record[k] for k in ("status", "at", "attempts", "fingerprint")
                                               if k in record}
            data.setdefault("erased_at", {})[account] = time.time()
            self._write("decisions.json")

    def forget_chat_quotes(self, item_ids, *, app: str | None = None) -> int:
        """A picked chat unpicked, or its app disconnected and erased: forget the chat's
        words everywhere auto-add kept them. Its records (and, with `app`, every record from
        that app) lose the quote, who wrote it and the app; what Undo and "never add it
        twice" need stays (kind, title, times, the native identifier, fingerprints). Its
        cards leave the Brief; a done card comes back at the next cycle, built from the
        scrubbed record. Returns how many records were scrubbed."""
        ids = {str(i) for i in item_ids or () if str(i).startswith("chats:")}
        app = (app or "").strip().casefold()
        def from_chat(item_id, record_app="") -> bool:
            return str(item_id) in ids or bool(app and str(item_id).startswith("chats:")
                                                and str(record_app or "").strip().casefold() == app)
        with self._lock:
            records = self.auto_added()
            scrubbed = 0
            for key, record in list(records.items()):
                if isinstance(record, dict) and from_chat(record.get("item_id"), record.get("app")) \
                        and any(k in record for k in CHAT_WORDS):
                    records[key] = {k: v for k, v in record.items() if k not in CHAT_WORDS}
                    ids.add(str(record.get("item_id")))
                    scrubbed += 1
            if scrubbed:
                self._write("decisions.json")
            def chat_card(card) -> bool:
                return isinstance(card, dict) and any(_bare_ref(r) in ids for r in _card_refs(card))
            state = self.state()
            cards = state.get("cards") or []
            kept = [c for c in cards if not chat_card(c)]
            if len(kept) != len(cards):
                state["cards"] = kept
                self._write("state.json")
            return scrubbed

    def forget_unpicked_chat_quotes(self, picked) -> int:
        """The backstop, at each cycle: scrub every chat record and card whose chat is not in
        `picked` (sources.picked_chat_ids) now, whatever wrote it after the unpick."""
        picked = {str(i) for i in picked or ()}
        with self._lock:
            ids = {str(r.get("item_id")) for r in self.auto_added().values()
                   if isinstance(r, dict) and str(r.get("item_id") or "").startswith("chats:")}
            ids |= {ref for c in self.state().get("cards") or [] if isinstance(c, dict)
                    for ref in map(_bare_ref, _card_refs(c)) if ref.startswith("chats:")}
            return self.forget_chat_quotes(ids - picked)

    def erased_accounts(self) -> set[str]:
        with self._lock:
            return {str(a).casefold() for a in (self._read("decisions.json").get("erased_at") or {})}

    def erased_since(self, account: str, started: float) -> bool:
        value = (self._read("decisions.json").get("erased_at") or {}).get((account or "").casefold())
        return isinstance(value, (int, float)) and value >= started


THREAD_LOCK_S = 3600
OWNER = "me"                             # sources.OWN: the owner's bucket
_OWNER_ONLY = ("messages", "notes", "reminders")  # cycle._OWNER_ONLY
CHAT_WORDS = ("quote", "who", "app")    # what an auto-add record keeps of a picked chat's message


def _bare_ref(ref: str) -> str:
    """A card's source ref without the prefix its kind of card adds ("autoadd:", "acted:")."""
    for prefix in ("autoadd:", "acted:"):
        if ref.startswith(prefix):
            return ref[len(prefix):]
    return ref


def _card_refs(card: dict) -> list[str]:
    return [str(s.get("ref")) for s in card.get("sources") or [] if isinstance(s, dict) and s.get("ref")]


def _todo_snapshot(card: dict) -> dict:
    source = (card.get("sources") or [{}])[0]
    return {"id": card.get("todo_id"), "title": card.get("title"), "source": source.get("kind"),
            "account": card.get("account"), "who": source.get("who", ""), "quote": source.get("quote", ""),
            "due_ts": None, "due_label": "", "kind": "task", "done": True, "card_id": None,
            # What the mark covers: the card's ask, not every later one in the conversation.
            "fingerprints": list(card.get("fingerprints") or []), "asks": list(card.get("asks") or [])}


_store: ProactiveStore | None = None


def store() -> ProactiveStore:
    global _store
    if _store is None:
        _store = ProactiveStore()
    return _store


def erase_account(account: str) -> None:
    """Sync entry point for W4's Disconnect & erase."""
    store().erase_account(account)
