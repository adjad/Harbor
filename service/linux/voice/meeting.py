"""Records a meeting on Linux and feeds it, window by window, to service/meetings.py.

On a Mac the app records and sends windows; here the service does, so closing Harbor's
window never loses a meeting. The same rules hold: the microphone, and the computer's own
sound only when asked for; windows of at most 25 s; three hours at most; no sound on disk;
Harbor itself says nothing aloud meanwhile. It stops when nothing can show that it is
recording (sign.out_of_sight), and what was heard by then is kept.
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field

from service import meetings, voice
from service.linux.voice import audio, capture, sign, speaking

log = logging.getLogger(__name__)

WINDOW_S = 25.0
_WAITING_WINDOWS = 40           # about 16 minutes behind; older sound is then counted as missed
_REOPEN = 3                     # times a microphone that stopped is opened again
_REOPEN_S = 2.0
_HEARD_CHARS = 400

LIMIT = "Harbor listens for three hours at most, so it stopped and wrote the notes."
UNSEEN = "Harbor couldn't show that it was recording, so it stopped. What it heard is saved."
MIC_LOST = "The microphone stopped, so Harbor stopped recording. What it heard is saved."
NO_SYSTEM = "Harbor couldn't record this computer's own sound, so it is listening to the microphone only."
IN_ASK = "Harbor is listening to a question. Try again when it is done."


@dataclass
class Session:
    id: str
    stopping: asyncio.Event = field(default_factory=asyncio.Event)
    state: str = "recording"
    seconds: float = 0.0
    level: float = 0.0
    system: bool = False
    heard: str = ""
    missed_s: float = 0.0
    detail: str = ""
    task: asyncio.Task | None = None


_now: Session | None = None
_starting = False


def status() -> dict:
    """GET /meetings/record."""
    s = _now
    if s is None:
        return {"state": "idle", "id": "", "seconds": 0.0, "level": 0.0, "mic": False, "system": False,
                "heard": "", "missed_s": 0.0, "detail": ""}
    recording = s.state == "recording"
    return {"state": s.state, "id": s.id, "seconds": round(s.seconds, 1), "level": s.level if recording else 0.0,
            "mic": recording, "system": s.system and recording, "heard": s.heard,
            "missed_s": round(s.missed_s, 1), "detail": s.detail}


async def start(title: str = "", system_audio: bool = False) -> dict:
    """Begin recording. Raises MeetingError, VoiceUnavailable or CaptureError with a sentence."""
    global _now, _starting
    if _starting or (_now is not None and _now.state != "idle"):
        raise meetings.MeetingError("A meeting is already being recorded. Stop it first.")
    if sign.recording is not None:
        raise meetings.MeetingError(IN_ASK)
    if not sign.can_show():
        raise meetings.MeetingError(sign.NOT_SHOWN)
    _starting = True
    try:
        await speaking.stop()
        microphone = capture.Recorder()
        await microphone.__aenter__()
        try:
            await microphone.read()                     # it really delivers sound
            made = await meetings.start(title)
        except BaseException:
            await microphone.close()
            raise
        session = _now = Session(made["id"])
        sign.record("meeting", system=system_audio)
        session.task = asyncio.create_task(_run(session, microphone, system_audio), name="record a meeting")
        return status()
    finally:
        _starting = False


async def stop() -> dict:
    """Stop recording and write the notes. Returns at once; ask status() until it is idle."""
    if _now is not None and _now.state == "recording":
        _now.stopping.set()
    return status()


async def _run(session: Session, microphone: capture.Recorder, system_audio: bool) -> None:
    windows: asyncio.Queue[tuple[int, bytes] | None] = asyncio.Queue()
    hearing = asyncio.create_task(_hear(session, windows), name="hear a meeting")
    try:
        try:
            await _record(session, microphone, system_audio, windows)
        finally:
            sign.record_over()
            session.state = "writing"
        windows.put_nowait(None)
        await hearing
        await meetings.finish(session.id)
    except meetings.MeetingError as error:          # deleted meanwhile, or already being written
        session.detail = session.detail or str(error)
    except Exception as error:  # noqa: BLE001 - the transcript so far is on disk
        log.warning("voice: a meeting ended early (%s)", type(error).__name__)
        session.detail = session.detail or "Harbor stopped recording because of a problem. What it heard is saved."
    finally:
        hearing.cancel()
        await asyncio.gather(hearing, return_exceptions=True)
        session.state = "idle"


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
                await asyncio.sleep(_REOPEN_S)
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
        await microphone.close()
        if listening is not None:
            listening.cancel()
            await asyncio.gather(listening, return_exceptions=True)
    cut(None)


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
        sign.record("meeting", system=False)


async def _hear(session: Session, windows: asyncio.Queue) -> None:
    while (window := await windows.get()) is not None:
        seq, pcm = window
        behind = windows.qsize() > _WAITING_WINDOWS
        result = await (meetings.add_missed(session.id, seq, audio.seconds(pcm)) if behind
                        else meetings.add_window(session.id, seq, audio.wav(pcm)))
        session.missed_s = result["missed_s"]
        if result["text"]:
            session.heard = (session.heard + " " + result["text"]).strip()[-_HEARD_CHARS:]
