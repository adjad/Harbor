"""Persistent assistant delivery with an in-process wakeup channel.

Subscribe before taking the pending snapshot. Both replay and live delivery
carry the same immutable event id, so that boundary cannot lose or duplicate
an event within one connection. Action-request callers explicitly choose the
transient bridge for non-replayable outbound effects.
"""
from __future__ import annotations

import asyncio
import time
import threading
import json
import logging
from typing import Callable

from service import quiet_hold

# The server ends each app event stream on a timer (events(rotate_after=...))
# and the app re-subscribes 3s later (OverlayModel.startAssistant). A
# subscriber gone for less than this is treated as reconnecting, not absent.
RECONNECT_WINDOW_S = 60.0


class Hub:
    def __init__(self, store=None) -> None:
        self._store = store
        self._subs: set[asyncio.Queue] = set()
        # Each subscriber's queue belongs to the loop it subscribed on.
        self._sub_loops: dict[asyncio.Queue, asyncio.AbstractEventLoop] = {}
        self._waiters: set[asyncio.Future] = set()
        self._last_unsubscribed: float | None = None
        # The service's own listeners (listen): never subscribers.
        self._listeners: dict[str, list[tuple[asyncio.AbstractEventLoop, Callable[[dict], None]]]] = {}
        self._owner_loop = None
        self._owner_thread = None

    @property
    def store(self):
        if self._store is not None:
            return self._store
        from service.assistant.store import assistant_store
        return assistant_store

    @property
    def has_subscribers(self) -> bool:
        return bool(self._subs)

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue()
        self._subs.add(q)
        try:
            self._sub_loops[q] = asyncio.get_running_loop()
        except RuntimeError:
            pass
        for waiter in self._waiters:
            if not waiter.done():
                waiter.set_result(True)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._sub_loops.pop(q, None)
        if q in self._subs:
            self._subs.discard(q)
            if not self._subs:
                self._last_unsubscribed = time.monotonic()

    def listen(self, event_type: str, callback: Callable[[dict], None]) -> Callable[[], None]:
        """Call `callback(event)` on this loop for every event of that type published here,
        saved or not, until the returned function is called. For the Linux service's own
        sources, which the Mac app asks over its stream. A listener is not a subscriber:
        has_subscribers means the app. Committed nudges don't come this way."""
        entry = (asyncio.get_running_loop(), callback)
        self._listeners.setdefault(event_type, []).append(entry)

        def stop() -> None:
            if entry in (rows := self._listeners.get(event_type, [])):
                rows.remove(entry)
        return stop

    def _tell_listeners(self, event: dict) -> None:
        def tell(callback) -> None:
            try:
                callback(dict(event))
            except (Exception, SystemExit):  # noqa: BLE001 - never breaks the publisher or the next one
                logging.getLogger(__name__).exception("a listener for %s failed", event.get("type"))
        for loop, callback in list(self._listeners.get(event.get("type"), ())):
            try:
                loop.call_soon_threadsafe(tell, callback)
            except RuntimeError:
                pass        # its loop closed

    async def wait_for_subscriber(self, timeout: float) -> bool:
        """True once the app is subscribed, waiting only across a reconnect.

        Without a subscriber that left within RECONNECT_WINDOW_S, the app is
        not running (or never connected) and this returns False at once.
        """
        if self._subs:
            return True
        if (self._last_unsubscribed is None
                or time.monotonic() - self._last_unsubscribed > RECONNECT_WINDOW_S):
            return False
        waiter = asyncio.get_running_loop().create_future()
        self._waiters.add(waiter)
        try:
            await asyncio.wait_for(waiter, timeout)
        except asyncio.TimeoutError:
            pass
        finally:
            self._waiters.discard(waiter)
        return bool(self._subs)

    async def publish(self, event: dict, *, dedupe_key: str | None = None,
                      target: dict | None = None, durable: bool = True,
                      expires_at: float | None = None) -> dict:
        return self.publish_sync(event,dedupe_key=dedupe_key,target=target,
                                 durable=durable,expires_at=expires_at)

    def publish_sync(self, event: dict, *, dedupe_key: str | None = None,
                      target: dict | None = None, durable: bool = True,
                      expires_at: float | None = None) -> dict:
        # The legacy Void bridge cannot return verified results. Refuse its
        # commands so callers cannot bypass the claimed Reminders protocol.
        if event.get('type') in {'create_apple_reminder', 'update_apple_reminder',
                                 'delete_apple_reminder'}:
            raise ValueError('legacy Reminders effect has no verified receipt')
        if durable:
            row = (self.store.event(event['event_id']) if event.get('event_id') else
                   self.store.enqueue_event(event, dedupe_key=dedupe_key,
                                            target=target, expires_at=expires_at))
            if row is None:
                raise ValueError('unknown event id')
            event = {**row['payload'], 'event_id': row['id']}
            if row['state'] != 'pending':
                return event
        self._fan_out(event)
        return event

    def _fan_out(self, event: dict) -> None:
        """Queue `event` for every subscriber, from any thread.

        asyncio.Queue is not thread-safe: from another thread, put_nowait does
        not reliably wake the stream waiting in get(), so the put is handed to
        the queue's own loop. On that loop it happens at once, as before."""
        self._tell_listeners(event)
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        for q in list(self._subs):
            loop = self._sub_loops.get(q)
            if loop is None or loop is running or loop.is_closed():
                q.put_nowait(event)
            else:
                try:
                    loop.call_soon_threadsafe(q.put_nowait, event)
                except RuntimeError:
                    pass   # the loop closed meanwhile: its stream is gone, replay delivers a durable event

    def prepare_nudge_delivery(self, store):
        """Bind the actual store and loop before any publication lease."""
        from service.assistant.store import AssistantStore, CommittedNudge
        if type(self) is not Hub or type(store) is not AssistantStore or self.store is not store:
            raise ValueError("Nudge delivery needs the actual matching Hub and Store")
        loop = asyncio.get_running_loop()
        if self._owner_loop is not None and self._owner_loop is not loop:
            if not self._owner_loop.is_closed() or self._subs or self._waiters:
                raise ValueError("Hub belongs to another event loop")
        if any(type(q) is not asyncio.Queue or q._loop not in (None,loop) for q in self._subs):
            raise ValueError("Hub subscriber belongs to another loop")
        self._store,self._receipt_type = store,CommittedNudge
        self._owner_loop,self._owner_thread = loop,threading.get_ident()
        return loop

    def publish_committed_sync(self, lease, receipt, runtime, loop):
        """Fan out only a fixed writer's committed canonical row, with no await."""
        if (self._owner_loop is not loop or asyncio.get_running_loop() is not loop
                or self._owner_thread!=threading.get_ident() or type(receipt) is not self._receipt_type):
            raise ValueError("Exact prepared delivery loop and receipt required")
        self._store.validate_committed_nudge(lease,receipt,runtime)
        event = {**json.loads(receipt.payload),"event_id":receipt.event_id}
        if receipt.pending:
            for q in list(self._subs):
                q.put_nowait(event)
            if event.get("auto_performed"):
                for q in list(self._subs):
                    q.put_nowait({"type":"changed"})
        return event

    async def events(self, rotate_after: float | None = None):
        """Replay pending events, then stream live ones.

        With `rotate_after`, the SERVER ends the stream after that many
        seconds so failed deliveries are retried on a fresh replay. The server
        must be the side that rotates: when the app cut the stream itself it
        stopped reading while this queue was still subscribed, and a transient
        outbound send published in that window was silently lost. Rotation
        unsubscribes first (new publishers then see no subscriber and wait for
        the reconnect) and hands over whatever was already queued.
        """
        q = self.subscribe()
        seen: set[str] = set()
        deadline = None if rotate_after is None else time.monotonic() + rotate_after

        def deliverable(event: dict) -> bool:
            event_id = event.get('event_id')
            if event_id:
                # Quiet hours: left pending, so a later stream's replay delivers it.
                if quiet_hold.held(event, self.store):
                    return False
                if quiet_hold.stale(event):
                    self.store.acknowledge_event(event_id, event['type'])
                    return False
                if event_id in seen or not self.store.event_attempt(event_id):
                    return False
                seen.add(event_id)
            return True

        try:
            for row in self.store.pending_events():
                q.put_nowait({**row['payload'], 'event_id': row['id']})
            while True:
                wait = 15.0
                if deadline is not None:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    wait = min(wait, remaining)
                try:
                    event = await asyncio.wait_for(q.get(), timeout=wait)
                except asyncio.TimeoutError:
                    if deadline is not None and time.monotonic() >= deadline:
                        break
                    yield {"type": "heartbeat"}
                    continue
                if deliverable(event):
                    yield event
            self.unsubscribe(q)
            while not q.empty():
                event = q.get_nowait()
                if deliverable(event):
                    yield event
        finally:
            self.unsubscribe(q)

hub = Hub()
