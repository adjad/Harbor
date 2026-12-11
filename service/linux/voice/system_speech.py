"""Speaks through speech-dispatcher, Linux's own speech service, over its socket (SSIP).

The `spd-say` program would do for speaking, but not for stopping: its --stop reaches only what
that same connection said (measured: twelve more seconds of talking), and its --cancel also
drops what a screen reader has waiting. On a connection of Harbor's own, CANCEL SELF is silent
within hundredths of a second and touches nobody else.
"""
from __future__ import annotations

import asyncio
import os
import shutil
from pathlib import Path

_ANSWER_S = 5.0
_START_S = 10.0             # speech-dispatcher starts its voices the first time
_ENDED, _CANCELLED = "702", "703"


class SpeechError(Exception):
    """speech-dispatcher isn't there or refused. Holds its three-digit code at most."""


def available() -> bool:
    return shutil.which("spd-say") is not None or shutil.which("speech-dispatcher") is not None


def _socket() -> str:
    address = os.environ.get("SPEECHD_ADDRESS", "")
    if address.startswith("unix_socket:"):
        return address.partition(":")[2]
    folder = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    return str(Path(folder) / "speech-dispatcher" / "speechd.sock")


async def _connect() -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """The speech service, started if it isn't running, as its own library does."""
    try:
        return await asyncio.open_unix_connection(_socket())
    except OSError:
        program = shutil.which("speech-dispatcher")
        if program is None:
            raise SpeechError("missing") from None
    try:
        starter = await asyncio.create_subprocess_exec(
            program, "--spawn", stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL)
        async with asyncio.timeout(_START_S):
            await starter.wait()
            while True:
                try:
                    return await asyncio.open_unix_connection(_socket())
                except OSError:
                    await asyncio.sleep(0.1)
    except (OSError, TimeoutError):
        raise SpeechError("missing") from None


class _Talk:
    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._reader, self._writer = reader, writer
        self.over = ""                      # the event that ended the message

    async def _answer(self) -> list[str]:
        """The next whole answer, "250-one", "250 two" as ["250", "one", "two"]."""
        said: list[str] = []
        while True:
            try:
                line = (await self._reader.readuntil(b"\n")).decode("utf-8", "replace").rstrip("\r\n")
            except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, OSError):
                raise SpeechError("ended") from None
            said.append(line[4:])
            if line[3:4] != "-":
                return [line[:3], *said]

    async def ask(self, command: str) -> list[str]:
        """Send one line and wait for its answer. Events may arrive before it."""
        self._writer.write(command.encode() + b"\r\n")
        try:
            async with asyncio.timeout(_ANSWER_S):
                await self._writer.drain()
                while (answer := await self._answer())[0].startswith("7"):
                    self._note(answer)
        except (OSError, TimeoutError):
            raise SpeechError("silent") from None
        if not answer[0].startswith("2"):
            raise SpeechError(answer[0])
        return answer

    def _note(self, event: list[str]) -> None:
        if event[0] in (_ENDED, _CANCELLED):
            self.over = event[0]

    async def finished(self) -> None:
        while not self.over:
            self._note(await self._answer())

    async def cancel(self) -> None:
        await self.ask("CANCEL SELF")

    def close(self) -> None:
        self._writer.close()


async def say(text: str, *, rate: int = 0, language: str = "") -> None:
    """Say `text` and wait until it was heard. Cancelled, it is quiet before this returns.
    `rate` is speech-dispatcher's, -100 to 100; `language` a two-letter code or ""."""
    talk = _Talk(*await _connect())
    try:
        await talk.ask("SET SELF CLIENT_NAME harbor:harbor:reading")
        await talk.ask("SET SELF NOTIFICATION END ON")
        await talk.ask("SET SELF NOTIFICATION CANCEL ON")
        await talk.ask(f"SET SELF RATE {max(-100, min(100, rate))}")
        if len(language) == 2 and language.isascii() and language.isalpha():
            await talk.ask(f"SET SELF LANGUAGE {language}")
        try:
            await talk.ask("SPEAK")
            # One line of text, so no line of it can be the dot that ends it.
            await talk.ask(" " + " ".join(text.split()) + "\r\n.")
            await talk.finished()
        except asyncio.CancelledError:
            await asyncio.shield(_quiet(talk))
            raise
    finally:
        talk.close()


async def _quiet(talk: _Talk) -> None:
    try:
        await talk.cancel()
    except SpeechError:
        pass
