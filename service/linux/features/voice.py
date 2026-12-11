"""Voice on this computer: ask by voice, read aloud, and the downloads they need."""
from __future__ import annotations

import asyncio

AREA = "voice"


def tools() -> dict[str, str]:
    from service.linux.voice import models, speaking
    return {"text_to_speech": "" if models.voices_ready() or speaking.system_voice() else speaking.NO_VOICE}


def doctor() -> list[tuple]:
    from service.linux.voice import capture, hearing, models, speaking
    trouble = capture.problem()
    rows = [("microphone", "missing", str(trouble)) if trouble
            else ("microphone", "ok", f"Harbor can use {capture.devices().microphone}."),
            ("ask by voice", "ok", "The speech model is downloaded. It runs on this computer.") if models.ears_ready()
            else ("ask by voice", "missing", hearing.NEEDS_MODEL)]
    if models.voices_ready():
        rows.append(("read aloud", "ok", "Harbor's voices are downloaded."))
    elif speaking.system_voice():
        rows.append(("read aloud", "limited",
                     "Harbor uses the system voice. More natural voices can be downloaded in Settings."))
    else:
        rows.append(("read aloud", "missing", speaking.NO_VOICE))
    from service.linux.voice import ocr, readers
    if not ocr.installed():
        rows.append(("text in pictures", "missing", readers.NO_TESSERACT, ("tesseract",)))
    elif not ocr.ready():
        rows.append(("text in pictures", "missing", ocr.NEEDS_DATA))
    else:
        rows.append(("text in pictures", "ok", "Harbor can read scans and photos of text."))
    return rows


def start(app) -> None:
    from service.linux.voice import downloads, tool
    tool.loop = asyncio.get_running_loop()
    downloads.register()


def routers() -> list:
    from service.linux.voice.api import router
    return [router]
