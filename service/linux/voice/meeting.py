"""Records a meeting on Linux and feeds it, window by window, to service/meetings.py.

On a Mac the app records and sends windows; here the service does, so closing Harbor's
window never loses a meeting. The same rules hold: the microphone, and the computer's own
sound only when asked for; windows of at most 25 s; three hours at most; no sound on disk;
Harbor itself says nothing aloud meanwhile. It stops when nothing can show that it is
recording (sign.out_of_sight), and what was heard by then is kept. It also stops, sending
nothing, when the audio would go to a provider the person was not told of at the start; and
its notes are not written, the transcript staying here, when they would be written by one.
A recording goes on when the screen locks, as on a Mac: computers lock themselves in the
middle of a meeting nobody is typing in. A notification says so, and the sign is sent again
when the screen unlocks. It stops instead when it had only just begun, or when nothing has
shown its sign, or when the notification can't be shown: the person may not know of it.
None starts while the screen is locked.
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field

from service import meetings, meetings_api, voice
from service.linux import capabilities
from service.linux.voice import audio, capture, lock, sign, speaking

log = logging.getLogger(__name__)

WINDOW_S = 25.0
_WAITING_WINDOWS = 40           # about 16 minutes behind; older sound is then counted as missed
_REOPEN = 3                     # times a microphone that stopped is opened again
_REOPEN_S = 2.0
_SAVES = 3                      # tries to save one window before it is counted as missed
_SAVE_AGAIN_S = 2.0
_QUIT_S = 0.6                   # for the last words when Harbor quits; its tasks get 1 s in all
_HEARD_CHARS = 400
_JUST_BEGUN_S = 10.0            # "a few seconds", and the few it can take to learn of a lock
_NOTICE = "meeting-recording"

LIMIT = "Harbor listens for three hours at most, so it stopped and wrote the notes."
UNSEEN = "Harbor couldn't show that it was recording, so it stopped. What it heard is saved."
MIC_LOST = "The microphone stopped, so Harbor stopped recording. What it heard is saved."
NO_SYSTEM = "Harbor couldn't record this computer's own sound, so it is listening to the microphone only."
NOT_SAVED = "Harbor couldn't save part of this meeting. Check that the disk isn't full."
LOCKED = "Harbor doesn't start recording while the screen is locked, or while it can't check that."
LOCKED_AT_ONCE = ("Harbor stopped recording because the screen locked before you could be sure to see that it was "
                  "recording. What it heard is saved.")
UNTOLD = ("Harbor stopped recording when the screen locked, because it couldn't show a notification that it was "
          "still recording. What it heard is saved.")
STILL = ("Harbor is still recording your meeting",
         "The screen locked, and the recording goes on until you stop it, for three hours at most.")
MOVED = "Harbor stopped recording because where the audio goes has changed. What it heard is saved."
PROBLEM = "Harbor stopped recording because of a problem. What it heard is saved."
ALREADY = "A meeting is already being recorded. Stop it first."
LAST_WORDS = "Harbor is still working out the last words of the meeting before. Try again in a moment."
IN_ASK = "Harbor is listening to a question. Try again when it is done."


@dataclass
class Session:
    id: str
    destination: str | None = None  # who hears the audio, as it was at the start; None: nobody else
    notes_to: str | None = None     # who reads the transcript for the notes, as it was at the start
    stopping: asyncio.Event = field(default_factory=asyncio.Event)
    began: float = field(default_factory=time.monotonic)
    state: str = "recording"
    seconds: float = 0.0
    level: float = 0.0
    system: bool = False
    heard: str = ""
    missed_s: float = 0.0
    detail: str = ""
    heard_out: bool = False         # every window is done; only the notes are still being written
    unheard: dict[int, float] = field(default_factory=dict)     # seq -> seconds, not in the transcript
    task: asyncio.Task | None = None


_now: Session | None = None


def status() -> dict:
    """GET /meetings/record. Where the words go is read afresh, whatever the state."""
    return _progress() | {"audio_destination": meetings_api.audio_destination(),
                          "notes_destination": meetings_api.notes_destination()}


def _progress() -> dict:
    s = _now
    if s is None:
        return {"state": "idle", "id": "", "seconds": 0.0, "level": 0.0, "mic": False, "system": False,
                "heard": "", "missed_s": 0.0, "detail": ""}
    recording = s.state == "recording"
    return {"state": s.state, "id": s.id, "seconds": round(s.seconds, 1), "level": s.level if recording else 0.0,
            "mic": recording, "system": s.system and recording, "heard": s.heard,
            "missed_s": round(s.missed_s, 1), "detail": s.detail}


_UNSAID = object()


async def start(title: str = "", system_audio: bool = False, told: object = _UNSAID) -> dict:
    """Begin recording. Raises MeetingError, VoiceUnavailable or CaptureError with a sentence.
    `told` is where the person was told the audio goes; SentElsewhere when that is not so."""
    global _now
    if await lock.locked():
        raise meetings.MeetingError(LOCKED)
    destination, notes_to = meetings_api.audio_destination(), meetings_api.notes_destination()
    if told is not _UNSAID and told != destination:
        raise meetings.SentElsewhere(meetings.DESTINATION_CHANGED)
    if _now is not None and _now.state == "writing" and not _now.heard_out:
        raise meetings.MeetingError(LAST_WORDS)
    if not sign.can_show():
        raise meetings.MeetingError(sign.NOT_SHOWN)
    if not sign.claim("meeting"):
        raise meetings.MeetingError(IN_ASK if sign.claimed == "ask" else ALREADY)
    microphone = capture.Recorder()
    try:
        await speaking.stop()
        if await lock.locked():                         # again, last before the microphone opens
            raise meetings.MeetingError(LOCKED)
        sign.record("meeting", system=system_audio)     # before the microphone opens
        await microphone.__aenter__()
        await microphone.read()                         # it really delivers sound
        made = await meetings.start(title)
    except BaseException:
        try:
            await microphone.close()
        finally:
            sign.release()
        raise
    session = _now = Session(made["id"], destination, notes_to)
    meetings.recorded_here.add(session.id)
    # Cancelled when Harbor quits; _run then keeps what it can.
    session.task = capabilities.background(_run(session, microphone, system_audio), "record a meeting")
    return status()


async def stop() -> dict:
    """Stop recording and write the notes. Returns at once; ask status() until it is idle."""
    if _now is not None and _now.state == "recording":
        _now.stopping.set()
    return status()


async def _run(session: Session, microphone: capture.Recorder, system_audio: bool) -> None:
    windows: asyncio.Queue[tuple[int, bytes] | None] = asyncio.Queue()
    hearing = asyncio.create_task(_hear(session, windows), name="hear a meeting")
    hearing.add_done_callback(lambda _done: session.stopping.set())     # never record what nothing hears
    locking = asyncio.create_task(_mind_the_lock(session), name="a meeting and the lock")
    locking.add_done_callback(lambda _done: session.stopping.set())     # nor without minding the lock
    try:
        try:
            await _record(session, microphone, system_audio, windows)
        finally:
            locking.cancel()
            sign.release()
            session.state = "writing"
            windows.put_nowait(None)
            await asyncio.wait({locking})               # its notification is taken away, also when Harbor quits
        await asyncio.wait({hearing})                   # cancelling this leaves `hearing` at work
        hearing.result()
        for seq, seconds in list(session.unheard.items()):
            await meetings.add_missed(session.id, seq, seconds)
            del session.unheard[seq]
        session.heard_out = True
        written = await meetings.finish(session.id, notes_allowed=lambda: _notes_as_told(session))
        if written.get("error") == meetings.NOTES_MOVED:
            session.detail = session.detail or meetings.NOTES_MOVED
    except asyncio.CancelledError:                      # Harbor is quitting
        await asyncio.wait({hearing}, timeout=_QUIT_S)
        raise
    except meetings.MeetingError as error:          # deleted meanwhile, or already being written
        session.detail = session.detail or str(error)
    except Exception as error:  # noqa: BLE001 - the transcript so far is on disk
        log.warning("voice: a meeting ended early (%s)", type(error).__name__)
        session.detail = session.detail or PROBLEM
    finally:
        hearing.cancel()
        await asyncio.gather(hearing, return_exceptions=True)
        if not session.heard_out:
            await _keep(session, windows)
        meetings.recorded_here.discard(session.id)
        session.state = "idle"


async def _mind_the_lock(session: Session) -> None:
    """Ends only when the recording must. Cancelled with it, it takes its notification away."""
    noticed = False
    try:
        while True:
            locked_at = await lock.until_locked()
            # `shown` catches a window that went away between the start and the lock: the sign was sent, but
            # nothing has drawn it since, so the person may never have seen that it records.
            if not sign.shown or locked_at - session.began < _JUST_BEGUN_S:
                session.detail = LOCKED_AT_ONCE
                return
            noticed = True
            if not await _notice(True):
                session.detail = UNTOLD
                return
            await lock.until_unlocked()
            sign.show_again()
    except Exception as error:  # noqa: BLE001 - the recording then stops
        log.warning("voice: could not mind the lock (%s)", type(error).__name__)
        session.detail = session.detail or PROBLEM
    finally:
        if noticed:
            await asyncio.shield(_notice(False))     # also when Harbor quits, before it is gone


async def _notice(show: bool) -> bool:
    """True once the desktop took it. Nothing of the meeting is in it: a locked screen may show it to anyone."""
    try:
        from service.linux import notify
        if not show:
            await notify.close(_NOTICE)
            return True
        if await notify.send(*STILL, key=_NOTICE):
            return True
        log.info("voice: the desktop didn't show that a meeting is still recorded")
    except Exception as error:  # noqa: BLE001 - not shown: the recording then stops
        log.warning("voice: could not notify about a recording (%s)", type(error).__name__)
    return False


async def _keep(session: Session, windows: asyncio.Queue) -> None:
    """The recording ended without its notes: say in the meeting what is missing from it."""
    while not windows.empty():
        if (window := windows.get_nowait()) is not None:
            session.unheard[window[0]] = audio.seconds(window[1])
    try:
        await meetings.cut_short(session.id, session.unheard)
    except (meetings.MeetingError, OSError) as error:       # deleted, or the disk is still full
        log.warning("voice: a meeting could not be closed (%s)", type(error).__name__)


async def _record(session: Session, microphone: capture.Recorder, system_audio: bool,
                  windows: asyncio.Queue) -> None:
    sound, call, recent = bytearray(), bytearray(), bytearray()
    seq, reopened = 0, 0
    listening = asyncio.create_task(_listen_to_computer(session, call)) if system_audio else None

    def cut(longest: float | None) -> None:
        """Hand over a window: at a quiet place near `longest` seconds, or all there is."""
        nonlocal seq
        at = len(sound) if longest is None else audio.quiet_cut(bytes(sound), longest)
        window = bytes(sound[:at])
        del sound[:at]
        # The call's latest sound lines up with the microphone's latest.
        rest = len(sound)
        ending = len(call) - rest
        other = bytes(call[max(0, ending - at):ending]) if ending > 0 else b""
        del call[:max(0, ending)]
        if window:
            windows.put_nowait((seq, audio.mix(window, other)))
            seq += 1
    try:
        while not session.stopping.is_set():
            try:
                frame = await microphone.read()
            except capture.CaptureError:
                await microphone.close()
                if reopened >= _REOPEN:
                    session.detail = MIC_LOST
                    break
                reopened += 1
                try:
                    await asyncio.wait_for(session.stopping.wait(), _REOPEN_S)
                    break
                except TimeoutError:
                    pass
                microphone = capture.Recorder()
                try:
                    await microphone.__aenter__()
                except capture.CaptureError:
                    pass                            # read() then fails, and this comes round again
                continue
            sound += frame
            recent += frame
            session.seconds += audio.seconds(frame)
            if len(recent) >= audio.FRAME_BYTES * 5:
                session.level = round(audio.meter(audio.level(bytes(recent))), 3)
                recent.clear()
                if sign.out_of_sight():
                    session.detail = UNSEEN
                    break
            if session.seconds >= meetings.MAX_MEETING_S - 1:
                session.detail = LIMIT
                break
            if len(sound) >= WINDOW_S * audio.BYTES_PER_SECOND:
                cut(WINDOW_S)
                reopened = 0
    finally:
        try:
            await microphone.close()
        finally:
            cut(None)
            if listening is not None:
                listening.cancel()
                await asyncio.gather(listening, return_exceptions=True)


async def _listen_to_computer(session: Session, call: bytearray) -> None:
    """The computer's own sound into `call`. Without it the meeting goes on with the microphone."""
    keep = int((WINDOW_S + 5) * audio.BYTES_PER_SECOND)
    try:
        async with capture.Recorder(system=True) as computer:
            call += await computer.read()
            session.system = True
            while True:
                call += await computer.read()
                if len(call) > keep:
                    del call[:len(call) - keep]
    except capture.CaptureError:
        session.system = False
        session.detail = NO_SYSTEM
        sign.microphone_only()


def _as_told(session: Session) -> bool:
    """The audio stays here, or goes where it went at the start."""
    return meetings_api.audio_destination() in (None, session.destination)


def _notes_as_told(session: Session) -> bool:
    """The notes are written here, or by whom they would have been at the start."""
    return meetings_api.notes_destination() in (None, session.notes_to)


async def _hear(session: Session, windows: asyncio.Queue) -> None:
    while (window := await windows.get()) is not None:
        seq, pcm = window
        behind = windows.qsize() > _WAITING_WINDOWS
        session.unheard[seq] = audio.seconds(pcm)
        for attempt in range(_SAVES):
            try:
                result = await (meetings.add_missed(session.id, seq, audio.seconds(pcm)) if behind
                                else meetings.add_window(session.id, seq, audio.wav(pcm),
                                                          allowed=lambda: _as_told(session)))
                break
            except meetings.SentElsewhere:
                session.detail = MOVED
                session.stopping.set()
                result = None
                break
            except OSError as error:
                log.warning("voice: a meeting could not be saved (%s)", type(error).__name__)
                if attempt + 1 < _SAVES:
                    await asyncio.sleep(_SAVE_AGAIN_S)
        else:
            session.detail = NOT_SAVED
            session.missed_s += audio.seconds(pcm)
            continue
        if result is None:                              # counted as missed when the recording ends
            session.missed_s += audio.seconds(pcm)
            continue
        del session.unheard[seq]
        session.missed_s = result["missed_s"] + sum(session.unheard.values())
        if result["text"]:
            session.heard = (session.heard + " " + result["text"]).strip()[-_HEARD_CHARS:]
