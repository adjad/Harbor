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
RETRY_S = 60.0              # after a round that failed
SETTLE_S = 2.0              # quiet time after a signal before reading
THREADS = 300
DEEP_THREADS, DEEP, SHALLOW, AGAIN = 25, 200, 50, 30
LOAD_WAIT_S = 8.0
SILENT = 3                  # conversations in a row without an answer end a round
REFRESH_S = 4.0

OFF = "No phone is connected for texts. Connect one in Harbor's Settings."
NOT_THE_DAEMON = ("KDE Connect changed since Harbor last read your texts, so nothing was sent. "
                  "Try again in a minute.")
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
        self._read_once = False                 # every conversation's newest text is known
        self._unpublished = False               # a new text came after the last feed was built
        self._switching = asyncio.Lock()        # one connect or disconnect at a time
        self._watchers: list[Callable[[Text], None]] = []
        self._file_watchers: list[Callable[[str, str], None]] = []
        self._task: asyncio.Task | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._wake = asyncio.Event()
        self._stop_listening = None

    # -- on and off ------------------------------------------------------------------

    def start(self) -> None:
        """Begin reading the chosen phone. Does nothing when none is chosen."""
        phone = chosen()
        if phone is None or (self._task is not None and not self._task.done()):
            return
        self._loop = asyncio.get_running_loop()
        self._wake = asyncio.Event()
        self._set("working", STARTING)
        from service.linux import capabilities
        self._task = capabilities.background(self._run(phone["device"]), "phone-texts")

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self._quiet()
        self._forget()

    async def connect(self, device: str, name: str) -> None:
        """Read this phone from now on, in place of any other."""
        async with self._switching:
            if (chosen() or {}).get("device") != device:
                await self.stop()
            choose(device, name)
            self.start()

    async def disconnect(self) -> None:
        """Stop, forget the phone and erase the texts read from it."""
        from service.providers.messages import send
        from service.tools import cache_store, imessage_tools
        # At once, before any wait: a send checks it at the last moment.
        _settings_path().unlink(missing_ok=True)
        async with self._switching:
            _settings_path().unlink(missing_ok=True)
            await self.stop()
            send.forget()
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
            self._owner, self._read_once, self._unpublished = "", False, False

    def _set(self, kind: str, detail: str) -> None:
        changed = self.state[0] != kind
        self.state = (kind, detail)
        if changed:
            from service.linux import capabilities
            capabilities.changed("messages")

    # -- what others ask -------------------------------------------------------------

    @property
    def listening(self) -> bool:
        """Whether what the phone held was read, and its copy of a new text would be heard."""
        return self._read_once and bool(self._owner) and self._stop_listening is not None

    @property
    def owner(self) -> str:
        """The bus name of the KDE Connect whose texts were read, or "" before that."""
        return self._owner

    def same_daemon(self) -> bool:
        """Whether KDE Connect's name still belongs to the program whose texts were read.
        After the daemon stops, any program of this user could take the name. Blocking."""
        return bool(self._owner) and self.link.owner() == self._owner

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
            new = self._keep(text, sender)
            if new is None:
                return
            for seen in list(self._watchers):
                seen(text)
            if new:
                self.wake()
        elif member == "conversationLoaded" and len(values) >= 2:
            with self._lock:
                self._held[int(values[0])] = int(values[1])
        elif member == "attachmentReceived" and len(values) >= 2:
            for seen in list(self._file_watchers):
                seen(str(values[0]), str(values[1]))

    def _keep(self, text: Text, owner: str) -> bool | None:
        """Whether it is new; None when the phone was let go while the text was on its way."""
        with self._lock:
            if not owner or owner != self._owner:
                return None
            new = text.key not in self._texts
            self._texts[text.key] = text
            self._unpublished = self._unpublished or new
            return new

    # -- reading ---------------------------------------------------------------------

    async def _run(self, device: str) -> None:
        while True:
            self._wake.clear()          # before the round: a text that comes during it counts
            worked = False
            try:
                await self._round(device)
                worked = True
            except Unavailable as why:
                await self._publish_failure(why.kind, str(why))
            except asyncio.CancelledError:
                raise
            except Exception as error:  # noqa: BLE001 - the next round tries again
                log.warning("phone texts: a read failed (%s)", type(error).__name__)
                await self._publish_failure("unreadable", FAILED)
            if worked and not self._unpublished:
                self._wake.clear()      # what was heard is already in the feed
            try:
                await asyncio.wait_for(self._wake.wait(), ROUND_S if worked else RETRY_S)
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
            self._keep(text, self._owner)
        self._read_once = True          # enough to send: a send reads its own conversation again
        first = not self._loaded
        if first:
            await self._publish()
        loaded = await self._load(device)
        if loaded or not first:
            await self._publish()

    async def refresh(self, device: str, person: str) -> bool:
        """Read one person's newest texts again, so that everything already on the phone is
        known. False when the phone didn't answer in time, so that may not be so."""
        mine = [t for t in self._newest() if t.people == (person,) and not t.group]
        if not mine:
            # No conversation was found by the last full reading. One begun since then
            # announces itself, and asking for all of them brings back any that did not.
            # KDE Connect says nothing when that finds nothing new, so another conversation
            # is asked for after it: its answer shows that the phone is there and reached it.
            await asyncio.to_thread(self.link.request_all, device)
            others = self._newest()
            if not others or await self._load_thread(device, others[0].thread, 1, REFRESH_S) is None:
                return False
            await asyncio.sleep(min(SETTLE_S, REFRESH_S))
            mine = [t for t in self._newest() if t.people == (person,) and not t.group]
        for top in mine:
            if await self._load_thread(device, top.thread, AGAIN, REFRESH_S) is None:
                return False
        return True

    def _newest(self) -> list[Text]:
        """Each conversation's newest text, newest first."""
        newest: dict[int, Text] = {}
        for text in self.texts():
            if text.thread not in newest or text.key[1:][::-1] > newest[text.thread].key[1:][::-1]:
                newest[text.thread] = text
        return sorted(newest.values(), key=lambda t: t.date_ms, reverse=True)

    async def _load(self, device: str) -> bool:
        cutoff = (time.time() - feed.WINDOW_DAYS * 86400) * 1000
        loaded, silent = False, 0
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
                silent += 1
                if silent == SILENT:
                    # The phone has most likely gone: say so now, not after every conversation.
                    await asyncio.to_thread(self.link.check, device)
                    break
                continue
            silent = 0
            if not before:
                (self._more.add if held >= want else self._more.discard)(top.thread)
            self._loaded[top.thread] = top.key
            loaded = True
        return loaded

    async def _load_thread(self, device: str, thread: int, want: int, wait: float | None = None) -> int | None:
        """How many texts KDE Connect now holds of it, or None when the phone didn't answer."""
        wait = LOAD_WAIT_S if wait is None else wait
        with self._lock:
            self._held.pop(thread, None)
        await asyncio.to_thread(self.link.request, device, thread, want)
        if not await self._until(lambda: thread in self._held, wait):
            return None
        count = min(self._held[thread], want)
        if count:
            await asyncio.to_thread(self.link.page, device, thread, count)
            await self._until(lambda: sum(t.thread == thread for t in self.texts()) >= count, wait / 2)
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
        with self._lock:
            texts, self._unpublished = list(self._texts.values()), False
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
        await self._save(write)
        self._set("ok", "")

    async def _save(self, write: Callable[[], None]) -> None:
        writing = asyncio.get_running_loop().run_in_executor(None, write)
        try:
            await asyncio.shield(writing)
        except asyncio.CancelledError:
            # Cancelling doesn't stop the thread. Whoever erases the texts waits for this
            # task, so it must not end before the save has.
            await asyncio.wait({writing})
            raise

    async def _publish_failure(self, kind: str, reason: str) -> None:
        from service.tools.imessage_tools import cache_messages
        self._set(kind, reason)
        await self._save(lambda: cache_messages("", False, reason, kind))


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


def could_send() -> bool:
    """Whether a send could be handed over now, from what Harbor already knows: a phone is
    connected and its texts are being read. It never asks the phone (can_text_now does)."""
    return chosen() is not None and SOURCE.listening


def why_not() -> str:
    """"" when texts work or may come back by themselves, else why they can't."""
    return "" if chosen() else OFF


__all__ = ["NOT_THE_DAEMON", "OFF", "SOURCE", "Source", "WHY", "can_text_now", "choose", "chosen", "could_send", "why_not"]
