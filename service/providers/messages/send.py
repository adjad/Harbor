"""Carries out send_message on Linux: one text, to one number, through the connected phone.

IMPORTANT rules:
- NotAttempted is raised only before KDE Connect was given the text, and HandOverFailed only
  when D-Bus proves that nothing there took it. Every other failure from then on is unknown,
  and nothing here or above sends it again.
- Right before KDE Connect is given the text, executors.begin() has the last word: once the
  person has been told that nothing was sent, the text can't leave any more.
- "sent" is said only when the phone's own copy of this text comes back as a sent message:
  same number, same words, dated no earlier than the sending, and not among the texts the
  phone held just before. Those are read again right before the send; if that fails, the
  text still goes, and its outcome is left open.
- "delivered" is never said. KDE Connect has no delivery reports.
- The event's number is used as it was approved. Nothing is looked up or guessed here.
- The text goes only to the KDE Connect whose texts were read (its unique bus name). Another
  program holding the name now is refused, and nothing is sent.
"""
from __future__ import annotations

import asyncio
import logging
import time

from service.linux import executors
from service.linux.executors import HandOverFailed, NotAttempted
from service.providers.messages import feed, source
from service.providers.messages.feed import Text
from service.providers.messages.kdeconnect import NeverTaken, Unavailable
from service.providers.messages.numbers import canonical, dialable

log = logging.getLogger(__name__)

MAX_CHARS = 5000
START_WITHIN_S = 12.0       # the caller stops waiting after 45 s: a send that starts late is refused
WAIT_S = 22.0
ASK_AGAIN_S = 6.0           # phones don't always announce their own texts, so they are asked
CLOCK_SLACK_MS = 5_000      # how far the phone's clock may run behind this computer's

KEEP_OPEN_S = 900.0         # how long an unproven send still claims a late copy

_open: list["_Proof"] = []      # sends still waiting for the phone's copy, oldest first


def _words(text: str) -> str:
    return " ".join(text.split())


class _Proof:
    """One text handed to the phone, waiting for the phone's own copy of it."""

    def __init__(self, number: str, text: str, known: list[Text], certain: bool = True):
        self.certain = certain      # every text already on the phone is in `known`
        self.number, self.words = canonical(number), _words(text)
        self.known = {t.key for t in known}
        mine = [t.date_ms for t in known if t.people == (self.number,)]
        self.began = time.monotonic()
        self.after = max([int(time.time() * 1000) - CLOCK_SLACK_MS, *mine])
        self.seen = asyncio.Event()
        self.found: Text | None = None

    def fits(self, text: Text) -> bool:
        return (text.kind in (feed.SENT, feed.FAILED) and not text.group and text.people == (self.number,)
                and text.key not in self.known and text.date_ms >= self.after and _words(text.body) == self.words)


def _take(text: Text) -> None:
    """Give a copy to the oldest send it fits. A second, identical text is never proved by
    the first one's copy arriving late."""
    now = time.monotonic()
    _open[:] = [p for p in _open if now - p.began < KEEP_OPEN_S]
    for proof in _open:
        if proof.fits(text):
            _open.remove(proof)
            for other in _open:
                other.known.add(text.key)       # the same copy announced again proves nothing more
            proof.found = text
            proof.seen.set()
            return


def forget() -> None:
    """Drop the numbers and words of sends still waiting. The phone was disconnected."""
    _open.clear()


def _watch(texts) -> None:
    """Route every announced text to _take, on the event loop. Once per source."""
    if getattr(texts, "_proofs_watched", None) is None:
        loop = asyncio.get_running_loop()
        texts._proofs_watched = texts.watch(lambda text: loop.call_soon_threadsafe(_take, text))


async def send_message(event: dict) -> dict:
    began = time.monotonic()
    texts = source.SOURCE
    phone = source.chosen()
    if phone is None:
        raise NotAttempted(source.OFF)
    body = event.get("text")
    try:
        number = dialable(event.get("to"))
    except ValueError as error:
        raise NotAttempted(str(error)) from None
    if not isinstance(body, str) or not body.strip():
        raise NotAttempted("The text is empty.")
    if len(body) > MAX_CHARS or "\x00" in body:
        raise NotAttempted("That is too long to send as a text.")
    try:
        await asyncio.to_thread(texts.link.check, phone["device"])
    except Unavailable as why:
        raise NotAttempted(str(why)) from None
    except Exception:  # noqa: BLE001 - only the check ran
        raise NotAttempted("Harbor couldn't check your phone, so nothing was sent.") from None
    if not texts.listening:
        raise NotAttempted("Harbor is still reading the texts on your phone. Try again in a moment.")
    _watch(texts)
    try:
        certain = await texts.refresh(phone["device"], canonical(number))
    except Exception as error:  # noqa: BLE001 - only reading was tried
        log.info("phone texts: could not read before a send (%s)", type(error).__name__)
        certain = False

    daemon = texts.owner
    try:
        same = await asyncio.to_thread(texts.same_daemon)
    except Exception:  # noqa: BLE001 - only a question was asked
        same = False
    if not same:
        raise NotAttempted(source.NOT_THE_DAEMON)

    def wanted() -> bool:
        return source.chosen() == phone and time.monotonic() - began <= START_WITHIN_S
    if not wanted():
        raise NotAttempted("Your phone took too long to answer, so nothing was sent.")

    def may_leave() -> bool:            # in to_thread's thread, which keeps this action's context
        if not wanted():
            return False
        executors.begin()
        return True
    proof = _Proof(number, body, texts.texts(), certain)
    _open.append(proof)
    try:
        await asyncio.to_thread(texts.link.send, phone["device"], number, body, may_leave, daemon)
    except (Unavailable, NotAttempted) as why:
        if proof in _open:
            _open.remove(proof)
        raise (HandOverFailed if isinstance(why, NeverTaken) else NotAttempted)(str(why)) from None
    await _wait(texts, phone["device"], proof)
    texts.wake()
    result = {"ok": True, "status": "succeeded", "error": "", "delivery_service": "SMS"}
    if proof.found is None or not proof.certain:
        return {**result, "delivery": "uncertain"}
    if proof.found.kind == feed.FAILED:
        return {**result, "delivery": "failed", "delivery_error": "The phone shows it as not sent."}
    return {**result, "delivery": "sent"}


async def _wait(texts, device: str, proof: _Proof) -> None:
    ends = time.monotonic() + WAIT_S
    while (left := ends - time.monotonic()) > 0 and proof in _open:     # gone after forget()
        try:
            await asyncio.wait_for(proof.seen.wait(), min(left, ASK_AGAIN_S))
            return
        except asyncio.TimeoutError:
            pass
        try:
            # Reads only: the newest text of each conversation comes back as signals.
            await asyncio.to_thread(texts.link.request_all, device)
        except Exception as error:  # noqa: BLE001 - the text is already handed over
            log.info("phone texts: could not ask for the sent copy (%s)", type(error).__name__)
