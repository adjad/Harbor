"""Downloads of the pinned files, one at a time, in the background.

The shell's `fetch` does the work: only addresses the lock names, resumed from where
they stopped, checked by size and SHA-256, moved into place only when they match.
This adds what a page needs: progress, cancel, a free-space check and retries.
"""
from __future__ import annotations

import errno
import fcntl
import logging
import os
import shutil
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import layout

log = logging.getLogger(__name__)

RETRIES = 5
STOP_S = 15.0                   # for a download to notice that it was stopped
SPARE_BYTES = 2 * 2**30         # never fill the disk


class Cancelled(Exception):
    pass


class DownloadError(RuntimeError):
    """`reason`: "offline", "full", "damaged", "refused" or "other"."""

    def __init__(self, message: str, reason: str):
        super().__init__(message)
        self.reason = reason


_NO_SPACE = (errno.ENOSPC, errno.EDQUOT)


@dataclass
class Job:
    id: str
    label: str
    files: list                     # [(asset, destination)]
    after: Callable[[], None] | None = None     # runs once every file is here (unpacking)
    state: str = "waiting"          # waiting, downloading, checking, done, failed, cancelled
    done_bytes: int = 0
    error: str = ""
    reason: str = ""                # why it failed, in one word (DownloadError)
    retrying: bool = False          # waiting before another try
    cancel: threading.Event = field(default_factory=threading.Event)

    @property
    def total_bytes(self) -> int:
        return sum(asset.size for asset, _ in self.files)

    def active(self) -> bool:
        return self.state in ("waiting", "downloading", "checking")

    def view(self) -> dict:
        return {"id": self.id, "label": self.label, "state": self.state, "done_bytes": self.done_bytes,
                "total_bytes": self.total_bytes, "error": self.error, "reason": self.reason,
                "retrying": self.retrying}


_WHY = {
    "offline": "The download didn't finish. Check your connection, then try again; it carries on from where it stopped.",
    "damaged": "What arrived isn't the file Harbor expects, so it wasn't kept. Try again.",
    "refused": "The server wouldn't give Harbor this file. Updating Harbor may fix it.",
}


def free_bytes(folder: Path) -> int:
    """Free space where `folder` is or will be."""
    while not folder.exists():
        folder = folder.parent
    return shutil.disk_usage(folder).free


def _missing_bytes(files) -> int:
    missing = 0
    for asset, dest in files:
        if dest.exists() and dest.stat().st_size == asset.size:
            continue
        part = dest.with_name(dest.name + ".partial")
        missing += asset.size - (part.stat().st_size if part.exists() else 0)
    return max(0, missing)


class Downloads:
    def __init__(self, *, fetch=None, finished: Callable[[Job], None] = lambda job: None,
                 sleep: Callable[[float], None] = time.sleep):
        self._fetch, self._finished, self._sleep = fetch, finished, sleep
        self._lock = threading.Lock()
        self._jobs: dict[str, Job] = {}
        self._order: list[str] = []
        self._now: Job | None = None            # the one the worker is on
        self._worker: threading.Thread | None = None

    def start(self, job: Job) -> Job:
        """Queue it; a second request for one already under way returns that one. One that is
        being stopped is not under way: this one then follows it and carries on from there."""
        with self._lock:
            held = self._jobs.get(job.id)
            if held is not None and held.active() and not held.cancel.is_set():
                return held
            self._jobs[job.id] = job
            self._order.append(job.id)
            if self._worker is None:
                self._worker = threading.Thread(target=self._run, name="engine-downloads", daemon=True)
                self._worker.start()
            return job

    def cancel(self, job_id: str) -> bool:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or not job.active():
                return False
            job.cancel.set()
            if job.state == "waiting":
                job.state = "cancelled"
            return True

    def stop(self, job_id: str, timeout: float = STOP_S) -> bool:
        """Cancel it and wait until nothing is written any more. False: it still is."""
        self.cancel(job_id)
        end = time.monotonic() + timeout
        while (now := self._now) is not None and now.id == job_id:
            if time.monotonic() >= end:
                return False
            time.sleep(0.02)
        return True

    def cancel_all(self) -> None:
        for job_id in list(self._jobs):
            self.cancel(job_id)

    def view(self) -> list[dict]:
        with self._lock:
            return [job.view() for job in self._jobs.values()]

    def active(self) -> bool:
        with self._lock:
            return any(job.active() for job in self._jobs.values())

    def _run(self) -> None:
        while True:
            with self._lock:
                if not self._order:
                    self._worker = None
                    return
                job = self._jobs[self._order.pop(0)]
                if not job.active():
                    continue
                self._now = job
            try:
                self._download(job)
            finally:
                self._now = None
            if job.state == "done":
                try:
                    self._finished(job)
                except Exception:  # noqa: BLE001 - the file is here; the next download must still run
                    log.exception("after the download of %s", job.id)

    def _download(self, job: Job) -> None:
        fetch = self._fetch or layout.shell("fetch")
        try:
            job.state = "downloading"
            folder = job.files[0][1].parent
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            need = _missing_bytes(job.files)
            free = shutil.disk_usage(folder).free
            if need + SPARE_BYTES > free:
                raise DownloadError(f"This needs {(need + SPARE_BYTES) / 1e9:.1f} GB of free space and the disk has "
                              f"{free / 1e9:.1f} GB. Free some space, then try again.", "full")
            before = 0
            for asset, dest in job.files:
                self._one(fetch, job, asset, dest, before)
                before += asset.size
                job.done_bytes = before
            if job.after is not None:
                job.state = "checking"
                job.after()
            job.state = "done"
        except Cancelled:
            job.state = "cancelled"         # the partial file stays, so a retry carries on
        except Exception as error:  # noqa: BLE001 - shown to the person, never raised in a thread
            full = isinstance(error, OSError) and error.errno in _NO_SPACE
            job.reason = "full" if full else getattr(error, "reason", "") if isinstance(error, DownloadError) else "other"
            job.error = ("The disk is full. Free some space, then try again; it carries on from where it stopped."
                         if full else str(error) or "The download didn't finish. Try again.")
            job.state = "failed"

    def _one(self, fetch, job: Job, asset, dest: Path, before: int) -> None:
        reached = [0]

        def progress(done: int, total: int) -> None:
            if job.cancel.is_set():
                raise Cancelled
            reached[0] = done
            job.done_bytes = before + done
            job.state = "checking" if done >= total else "downloading"

        failures = 0
        while True:
            start = reached[0]
            try:
                if job.cancel.is_set():
                    raise Cancelled
                fetch.fetch(asset, dest, allowed=layout.lock().allowed_urls(), progress=progress)
                return
            except fetch.FetchError as error:
                # A connection that got further has earned a fresh set of tries.
                failures = 1 if reached[0] > start else failures + 1
                if failures >= RETRIES or error.kind in ("damaged", "refused"):
                    raise DownloadError(_WHY.get(error.kind, _WHY["offline"]) + f" ({error})", error.kind) from None
                job.retrying = True
                try:
                    for _ in range(min(2 ** failures, 30) * 4):
                        if job.cancel.is_set():
                            raise Cancelled from None
                        self._sleep(0.25)
                finally:
                    job.retrying = False


def _being_downloaded(dest: Path) -> bool:
    """By anyone, `harbor setup` in a terminal included: fetch holds <file>.lock meanwhile."""
    try:
        fd = os.open(dest.with_name(dest.name + ".lock"), os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return False
    except BlockingIOError:
        return True
    finally:
        os.close(fd)


def remove(files) -> int:
    """Delete exactly these files and their leftovers; returns the bytes freed."""
    if any(_being_downloaded(dest) for _, dest in files):
        raise RuntimeError("This model is being downloaded. Stop the download, then try again.")
    freed = 0
    for asset, dest in files:
        for path in (dest, dest.with_name(dest.name + ".partial"), dest.with_name(dest.name + ".verified")):
            try:
                size = os.lstat(path).st_size
                path.unlink()
                freed += size
            except FileNotFoundError:
                pass
    return freed
