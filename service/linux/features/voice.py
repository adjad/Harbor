"""Voice on this computer: ask by voice, read aloud, and the downloads they need."""
from __future__ import annotations

import asyncio

AREA = "voice"
TOOLS = {"text_to_speech": ()}


def tools() -> dict[str, str]:
    from service.linux.voice import models, speaking
    return {"text_to_speech": "" if models.voices_ready() or speaking.system_voice() else speaking.NO_VOICE}


def doctor() -> list[tuple[str, str, str]]:
    from service.linux.voice import capture, hearing, models, speaking
    trouble, found = capture.known_problem(), capture.known()
    rows = [("microphone", "missing", str(trouble)) if trouble
            else ("microphone", "ok", f"Harbor can use {found.microphone}." if found
                  else "Harbor checks for a microphone when you ask by voice."),
            ("ask by voice", "ok", "The speech model is downloaded. It runs on this computer.") if models.ears_ready()
            else ("ask by voice", "missing", hearing.NEEDS_MODEL)]
    if models.voices_ready():
        rows.append(("read aloud", "ok", "Harbor's voices are downloaded."))
    elif speaking.system_voice():
        rows.append(("read aloud", "limited",
                     "Harbor uses the system voice. More natural voices can be downloaded in Settings."))
    else:
        rows.append(("read aloud", "missing", speaking.NO_VOICE))
    from service.linux import sandbox
    from service.linux.voice import engine
    state = sandbox.known()[0]
    if engine.running_bare or state == "missing":
        rows.append(("speech sandbox", "limited", engine.UNSANDBOXED))
    elif state == "checking":
        rows.append(("speech sandbox", "limited", sandbox.NOT_YET))
    else:
        rows.append(("speech sandbox", "ok", "Harbor's speech models run in its sandbox, with no network."))
    from service.linux.voice import lock
    if lock.unseen:
        rows.append(("lock screen", "limited", lock.UNSEEN))
    elif lock.unseen is False:
        rows.append(("lock screen", "ok", "Harbor sees when the screen locks, and then stops speaking and listening."))
    from service.linux.voice import ocr, readers
    if not ocr.installed():
        rows.append(("text in pictures", "missing", readers.NO_TESSERACT))
    elif not ocr.ready():
        rows.append(("text in pictures", "missing", ocr.NEEDS_DATA))
    else:
        rows.append(("text in pictures", "ok", "Harbor can read scans and photos of text."))
    return rows


def start(app) -> None:
    from service.linux import capabilities
    from service.linux.voice import capture, downloads, tool
    tool.loop = asyncio.get_running_loop()
    downloads.register()
    capabilities.background(asyncio.to_thread(capture.devices), "look for a microphone")


def routers() -> list:
    from service.linux.voice.api import router
    return [router]
