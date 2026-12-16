"""Optional downloads: the speech models, the voices and the text-reading data.

Nothing is fetched until the person asks for it. Every file is pinned by size and SHA-256
(service/linux/voice/models.py) and reaches its final name only after both match, so a
file that is there with the right size is one Harbor checked. A download that stops goes
on from where it was.

Only the file's address and "Harbor" as the client name are sent: no account, token, cookie
or computer name.
"""
from __future__ import annotations

import asyncio
import errno
import hashlib
import logging
import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import httpx

from service import paths

log = logging.getLogger(__name__)

_CHUNK = 1 << 18
_SPARE_BYTES = 512 * 1024 * 1024          # left free after a download
_TRIES = 4
_TIMEOUT = httpx.Timeout(30.0, connect=15.0)
_HOPS = 6                       # Hugging Face and GitHub send a file on from one or two places
_HEADERS = {"User-Agent": "Harbor"}
NO_ROOM = "There isn't enough free space for this download."
NO_NETWORK = "The download stopped. Check your connection and try again."
WRONG_FILE = "A downloaded file wasn't the one Harbor expects, so it was deleted. Try again later."


@dataclass(frozen=True)
class File:
    name: str           # under the pack's folder
    size: int
    sha256: str
    url: str


@dataclass(frozen=True)
class Pack:
    """Files downloaded and removed together."""
    id: str             # the folder, so a new version of a pack gets a new id
    files: tuple[File, ...]
    shared_folder: bool = False     # the folder holds other things too: remove only our files

    @property
    def folder(self) -> Path:
        return paths.moe_dir() / "models" / self.id

    @property
    def size(self) -> int:
        return sum(file.size for file in self.files)

    @property
    def ready(self) -> bool:
        return all(_has(self.folder / file.name, file.size) for file in self.files)

    def path(self, name: str) -> Path:
        return self.folder / name


class DownloadError(Exception):
    """The message is a sentence for the person."""


def _has(path: Path, size: int) -> bool:
    try:
        return path.is_file() and path.stat().st_size == size
    except OSError:
        return False


class Download:
    """One pack's state, and the task that fetches it."""

    def __init__(self, pack: Callable[[], Pack], *, changed: Callable[[], None] = lambda: None,
                 client: Callable[[], httpx.AsyncClient] | None = None) -> None:
        self._pack, self._changed, self._client = pack, changed, client or self._plain_client
        self._task: asyncio.Task | None = None
        self._got = 0
        self.problem = ""

    @staticmethod
    def _plain_client() -> httpx.AsyncClient:
        # Redirects are followed by _pull, which looks at each one before it is asked.
        return httpx.AsyncClient(timeout=_TIMEOUT, follow_redirects=False, headers=_HEADERS)

    @property
    def pack(self) -> Pack:
        return self._pack()

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    @property
    def state(self) -> str:
        if self.running:
            return "getting"
        if self.pack.ready:
            return "ready"
        return "failed" if self.problem else "absent"

    @property
    def progress(self) -> float | None:
        return min(1.0, self._got / self.pack.size) if self.running else None

    async def get(self) -> None:
        """Start it and return."""
        if self.running or self.pack.ready:
            return
        self.problem, self._got = "", 0
        self._task = asyncio.create_task(self._run(self.pack), name=f"download {self.pack.id}")

    async def stop(self) -> None:
        """Stop, keeping what has arrived for the next time."""
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def remove(self) -> None:
        await self.stop()
        self.problem = ""
        await asyncio.to_thread(_remove, self.pack)
        self._changed()

    async def wait(self) -> None:
        """Until a running download ends, however it does."""
        if self._task is not None:
            await asyncio.gather(self._task, return_exceptions=True)

    async def _run(self, pack: Pack) -> None:
        try:
            await asyncio.to_thread(_make_room, pack)
            async with self._client() as client:
                done = 0
                for file in pack.files:
                    target = pack.path(file.name)
                    if not _has(target, file.size):
                        await self._fetch(client, file, target, done)
                    done += file.size
                    self._got = done
            log.info("voice: %s downloaded", pack.id)
        except DownloadError as error:
            self.problem = str(error)
        except OSError as error:
            log.warning("voice: %s could not be written (%s)", pack.id, type(error).__name__)
            self.problem = NO_ROOM if error.errno == errno.ENOSPC else "Harbor couldn't save this download."
        except Exception as error:  # noqa: BLE001 - shown as failed, so it can be tried again
            log.warning("voice: %s stopped (%s)", pack.id, type(error).__name__)
            self.problem = NO_NETWORK
        self._changed()

    async def _fetch(self, client: httpx.AsyncClient, file: File, target: Path, before: int) -> None:
        part = target.with_name(target.name + ".part")
        for attempt in range(_TRIES):
            try:
                await self._pull(client, file, part, before)
            except (httpx.HTTPError, httpx.InvalidURL) as error:
                log.info("voice: a download was interrupted (%s)", type(error).__name__)
                if attempt + 1 < _TRIES:
                    await asyncio.sleep(2 ** attempt)
                continue
            if _has(part, file.size):
                break
        else:
            raise DownloadError(NO_NETWORK)
        if await asyncio.to_thread(_digest, part) != file.sha256:
            part.unlink(missing_ok=True)
            raise DownloadError(WRONG_FILE)
        os.replace(part, target)

    async def _pull(self, client: httpx.AsyncClient, file: File, part: Path, before: int) -> None:
        have = part.stat().st_size if part.is_file() else 0
        if have == file.size:
            return
        if have > file.size:
            part.unlink()
            have = 0
        headers = {"Accept-Encoding": "identity"} | ({"Range": f"bytes={have}-"} if have else {})
        url = httpx.URL(file.url)
        for _hop in range(_HOPS):
            if url.scheme != "https":
                raise httpx.UnsupportedProtocol("not https")
            async with client.stream("GET", url, headers=headers) as reply:
                if reply.is_redirect and "location" in reply.headers:
                    url = reply.url.join(reply.headers["location"])
                    continue
                await self._save(reply, file, part, have, before)
                return
        raise httpx.TooManyRedirects("too many redirects")

    async def _save(self, reply: httpx.Response, file: File, part: Path, have: int, before: int) -> None:
        reply.raise_for_status()
        if have and reply.status_code != 206:       # the server sends it from the start
            have = 0
        descriptor = os.open(part, os.O_WRONLY | os.O_CREAT | (os.O_APPEND if have else os.O_TRUNC), 0o600)
        with open(descriptor, "wb") as out:
            async for chunk in reply.aiter_bytes(_CHUNK):
                have += len(chunk)
                if have > file.size:                # never more than the pinned size on disk
                    out.close()
                    part.unlink(missing_ok=True)
                    raise DownloadError(WRONG_FILE)
                await asyncio.to_thread(out.write, chunk)
                self._got = before + have


def _digest(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def _arrived(target: Path, size: int) -> int:
    """Bytes of an unfinished file that a resumed download goes on from."""
    part = target.with_name(target.name + ".part")
    have = part.stat().st_size if part.is_file() else 0
    return have if have <= size else 0


def _make_room(pack: Pack) -> None:
    paths.private_mkdirs(pack.folder)
    for file in pack.files:
        paths.private_mkdirs(pack.path(file.name).parent)
    missing = sum(file.size - _arrived(pack.path(file.name), file.size)
                  for file in pack.files if not _has(pack.path(file.name), file.size))
    if shutil.disk_usage(pack.folder).free < missing + _SPARE_BYTES:
        raise DownloadError(NO_ROOM)


def _remove(pack: Pack) -> None:
    if not pack.shared_folder:
        shutil.rmtree(pack.folder, ignore_errors=True)
        return
    for file in pack.files:
        target = pack.path(file.name)
        target.unlink(missing_ok=True)
        target.with_name(target.name + ".part").unlink(missing_ok=True)
