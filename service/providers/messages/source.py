"""Reads the connected phone's texts and publishes them to the same cache the Mac app fills.

One task, only while a phone is connected in Harbor. Each round checks the phone, asks it
for the newest text of every conversation, then loads the recent past of those that changed.
KDE Connect announces new texts as signals, so a round also starts soon after one.

What KDE Connect holds is in its memory only, and it announces just the newest text of a
conversation. Older ones are read by asking it to repeat what it holds (KdeConnect.page).
It also never repeats a text whose state changed, so one read on the phone later can stay
unread here until KDE Connect restarts; an answered conversation is counted as read.
"""
from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from dataclasses import replace
from typing import Callable

from service import paths
from service.providers.messages import feed
from service.providers.messages.feed import Text
from service.providers.messages.kdeconnect import WHY, KdeConnect, Unavailable, parse

log = logging.getLogger(__name__)

ROUND_S = 240.0             # a publication expires after 600 s, so never longer than half that
SETTLE_S = 2.0              # quiet time after a signal before reading
THREADS = 300
DEEP_THREADS, DEEP, SHALLOW, AGAIN = 25, 200, 50, 30
LOAD_WAIT_S = 8.0

OFF = "No phone is connected for texts. Connect one in Harbor's Settings."
STARTING = "Harbor is still reading the texts on your phone."
FAILED = "Harbor couldn't read the texts on your phone. It will try again in a few minutes."


def _settings_path():
    return paths.moe_dir() / "phone_texts.json"


def chosen() -> dict[str, str] | None:
    """The phone the person connected: {"device", "name"}, or None."""
    try:
        value = json.loads(_settings_path().read_text(encoding="utf-8"))
        device, name = value["device"], value["name"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return {"device": device, "name": name} if isinstance(device, str) and isinstance(name, str) and device else None


def choose(device: str, name: str) -> None:
    paths.private_write_bytes(_settings_path(), json.dumps({"device": device, "name": name}).encode())


class Source:
    def __init__(self, link: KdeConnect | None = None):
        self.link = link or KdeConnect()
        self.state: tuple[str, str] = ("off", OFF)      # (ok | working | a failure kind, sentence)
        self._lock = threading.Lock()
        self._texts: dict[tuple[int, int, int], Text] = {}
        self._held: dict[int, int] = {}         # thread -> how many texts KDE Connect holds
        self._loaded: dict[int, tuple] = {}     # thread -> its newest text when last loaded
        self._more: set[int] = set()            # threads that hold more than was read
        self._owner = ""
        self._watchers: list[Callable[[Text], None]] = []
        self._file_watchers: list[Callable[[str, str], None]] = []
        self._task: asyncio.Task | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._wake = asyncio.Event()
        self._stop_listening = None
        self._heard = 0.0

    # -- on and off ------------------------------------------------------------------

    def start(self) -> None:
        """Begin reading the chosen phone. Does nothing when none is chosen."""
        phone = chosen()
        if phone is None or (self._task is not None and not self._task.done()):
            return
        self._loop = asyncio.get_running_loop()
        self._wake = asyncio.Event()
        self._set("working", STARTING)
        self._task = self._loop.create_task(self._run(phone["device"]), name="phone texts")

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self._quiet()
        self._forget()

    async def disconnect(self) -> None:
        """Stop, forget the phone and erase the texts read from it."""
        from service.tools import cache_store, imessage_tools
        _settings_path().unlink(missing_ok=True)
        await self.stop()
        self._set("off", OFF)
        await asyncio.to_thread(imessage_tools.cache_messages, "", False, OFF, "not_paired")
        await asyncio.to_thread(cache_store.save, "messages", "")

    def _quiet(self) -> None:
        stop, self._stop_listening = self._stop_listening, None
        if stop is not None:
            stop()

    def _forget(self) -> None:
        with self._lock:
            for held in (self._texts, self._held, self._loaded, self._more):
                held.clear()
            self._owner = ""

    def _set(self, kind: str, detail: str) -> None:
        changed = self.state[0] != kind
        self.state = (kind, detail)
        if changed:
            from service.linux import capabilities
            capabilities.changed("messages")

    # -- what others ask -------------------------------------------------------------

    @property
    def listening(self) -> bool:
        """Whether the phone's own copy of a text would be heard now."""
        return bool(self._owner) and self._stop_listening is not None

    def texts(self) -> list[Text]:
        with self._lock:
            return list(self._texts.values())

    def watch(self, seen: Callable[[Text], None]) -> Callable[[], None]:
        """Call `seen` for each text as KDE Connect announces it, on the bus's own thread."""
        self._watchers.append(seen)
        return lambda: self._watchers.remove(seen) if seen in self._watchers else None

    def watch_files(self, seen: Callable[[str, str], None]) -> Callable[[], None]:
        self._file_watchers.append(seen)
        return lambda: self._file_watchers.remove(seen) if seen in self._file_watchers else None

    def wake(self) -> None:
        if self._loop is not None and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._wake.set)

    # -- signals ---------------------------------------------------------------------

    def heard(self, sender: str, member: str, values: tuple) -> None:
        """One signal. Any program of this user can send one, so only KDE Connect's count."""
        if not self._owner or sender != self._owner:
            return
        if member in ("conversationCreated", "conversationUpdated") and values:
            text = parse(values[0])
            if text is None:
                return
            new = self._keep(text)
            for seen in list(self._watchers):
                seen(text)
            if new and time.monotonic() - self._heard > 1:
                self._heard = time.monotonic()
                self.wake()
        elif member == "conversationLoaded" and len(values) >= 2:
            with self._lock:
                self._held[int(values[0])] = int(values[1])
        elif member == "attachmentReceived" and len(values) >= 2:
            for seen in list(self._file_watchers):
                seen(str(values[0]), str(values[1]))

    def _keep(self, text: Text) -> bool:
        with self._lock:
            new = text.key not in self._texts
            self._texts[text.key] = text
            return new

    # -- reading ---------------------------------------------------------------------

    async def _run(self, device: str) -> None:
        while True:
            try:
                await self._round(device)
            except Unavailable as why:
                await self._publish_failure(why.kind, str(why))
            except asyncio.CancelledError:
                raise
            except Exception as error:  # noqa: BLE001 - the next round tries again
                log.warning("phone texts: a read failed (%s)", type(error).__name__)
                await self._publish_failure("unreadable", FAILED)
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), ROUND_S)
                await asyncio.sleep(SETTLE_S)
            except asyncio.TimeoutError:
                pass

    async def _round(self, device: str) -> None:
        link = self.link
        await asyncio.to_thread(link.check, device)
        owner = await asyncio.to_thread(link.owner)
        if owner != self._owner:
            self._quiet()
            self._forget()
            self._owner = owner
            self._stop_listening = link.listen(device, self.heard)
            await asyncio.sleep(0.2)            # the subscription is made on its own thread
        await asyncio.to_thread(link.request_all, device)
        await asyncio.sleep(SETTLE_S)
        for text in await asyncio.to_thread(link.newest, device):
            self._keep(text)
        first = not self._loaded
        if first:
            await self._publish()
        if await self._load(device) or not first:
            await self._publish()

    def _newest(self) -> list[Text]:
        """Each conversation's newest text, newest first."""
        newest: dict[int, Text] = {}
        for text in self.texts():
            if text.thread not in newest or text.key[1:][::-1] > newest[text.thread].key[1:][::-1]:
                newest[text.thread] = text
        return sorted(newest.values(), key=lambda t: t.date_ms, reverse=True)

    async def _load(self, device: str) -> bool:
        cutoff = (time.time() - feed.WINDOW_DAYS * 86400) * 1000
        loaded = False
        for place, top in enumerate(self._newest()[:THREADS]):
            if top.date_ms < cutoff or len(self._texts) >= feed.RECORD_LIMIT:
                break
            if self._loaded.get(top.thread) == top.key:
                continue
            before = top.thread in self._loaded
            want = AGAIN if before else DEEP if place < DEEP_THREADS else SHALLOW
            held = await self._load_thread(device, top.thread, want)
            if held is None:
                self._more.add(top.thread)
                continue
            if not before:
                (self._more.add if held >= want else self._more.discard)(top.thread)
            self._loaded[top.thread] = top.key
            loaded = True
        return loaded

    async def _load_thread(self, device: str, thread: int, want: int) -> int | None:
        """How many texts KDE Connect now holds of it, or None when the phone didn't answer."""
        with self._lock:
            self._held.pop(thread, None)
        await asyncio.to_thread(self.link.request, device, thread, want)
        if not await self._until(lambda: thread in self._held, LOAD_WAIT_S):
            return None
        count = min(self._held[thread], want)
        if count:
            await asyncio.to_thread(self.link.page, device, thread, count)
            await self._until(lambda: sum(t.thread == thread for t in self.texts()) >= count, LOAD_WAIT_S / 2)
        return self._held.get(thread, 0)

    @staticmethod
    async def _until(done: Callable[[], bool], seconds: float) -> bool:
        ends = time.monotonic() + seconds
        while not done():
            if time.monotonic() >= ends:
                return False
            await asyncio.sleep(0.05)
        return True

    # -- publishing ------------------------------------------------------------------

    def lines(self) -> str:
        texts = self.texts()
        answered: dict[int, int] = {}
        for text in texts:
            if not text.incoming and text.kind != feed.DRAFT:
                answered[text.thread] = max(answered.get(text.thread, 0), text.date_ms)
        texts = [replace(t, read=True) if t.incoming and not t.read and answered.get(t.thread, 0) > t.date_ms else t
                 for t in texts]
        return feed.build(texts, unread_threads_left=len(self._more))

    async def _publish(self) -> None:
        from service.tools.imessage_tools import cache_messages

        def write() -> None:
            cache_messages(self.lines(), True, defer_lane_hash=True)
        await asyncio.to_thread(write)
        self._set("ok", "")

    async def _publish_failure(self, kind: str, reason: str) -> None:
        from service.tools.imessage_tools import cache_messages
        self._set(kind, reason)
        await asyncio.to_thread(cache_messages, "", False, reason, kind)


SOURCE = Source()


async def can_text_now() -> bool:
    """Whether a text could be handed to the phone at this moment. For unattended sends,
    which wait while it can't."""
    phone = chosen()
    if phone is None or not SOURCE.listening:
        return False
    try:
        await asyncio.wait_for(asyncio.to_thread(SOURCE.link.check, phone["device"]), 10.0)
    except Exception:  # noqa: BLE001 - no answer is no
        return False
    return True


def why_not() -> str:
    """"" when texts work or may come back by themselves, else why they can't."""
    return "" if chosen() else OFF


__all__ = ["OFF", "SOURCE", "Source", "WHY", "can_text_now", "choose", "chosen", "why_not"]
