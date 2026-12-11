"""Resumable download of a pinned file, checked by size and SHA-256.

Only URLs the lock names are fetched. A file is moved into place only after its
size and digest match; a mismatch deletes the partial download and fails. One
process at a time downloads a given file; a second one waits for it.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable, Iterable

from .lock import Asset

CHUNK = 1 << 20
READ_TIMEOUT = 60
# Files checked by this process whose stamp could not be written (a read-only folder).
_checked: dict[Path, dict] = {}


class FetchError(RuntimeError):
    """`kind` says what went wrong, for a page to act on: "offline" (the server can't be
    reached or stopped answering; trying again may work), "refused" (it won't give this
    file), "damaged" (what arrived isn't the pinned file) or "other"."""

    def __init__(self, message: str, kind: str = "other"):
        super().__init__(message)
        self.kind = kind


def _status_kind(status: int) -> str:
    return "offline" if status in (408, 429) or status >= 500 else "refused"


class _HttpsOnlyRedirects(urllib.request.HTTPRedirectHandler):
    # Release and model hosts redirect to their CDNs; never to plain HTTP.
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.startswith("https://"):
            raise FetchError(f"refusing a redirect to a non-HTTPS address: {newurl}", "refused")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _default_urlopen(request, timeout):
    return urllib.request.build_opener(_HttpsOnlyRedirects).open(request, timeout=timeout)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as source:
        for block in iter(lambda: source.read(CHUNK), b""):
            digest.update(block)
    return digest.hexdigest()


def _stamp_path(dest: Path) -> Path:
    return dest.with_name(dest.name + ".verified")


def _stamp(dest: Path) -> dict:
    info = dest.stat()
    return {"size": info.st_size, "mtime_ns": info.st_mtime_ns, "ino": info.st_ino}


def stamped(dest: Path, asset: Asset) -> bool:
    """True when an earlier full check of this very file is on record, so it need not be read again."""
    try:
        return json.loads(_stamp_path(dest).read_text()) == {**_stamp(dest), "sha256": asset.sha256}
    except (OSError, ValueError):
        return False


def verified(dest: Path, asset: Asset, *, full: bool = False, remember: bool = True) -> bool:
    """True when `dest` is the pinned file. Hashing 3 GB takes a while, so after one
    full check a stamp (size, mtime, inode and digest) stands in for it until the
    file changes; `full` always hashes. With `remember` off nothing is written."""
    try:
        if dest.is_symlink() or not dest.is_file() or dest.stat().st_size != asset.size:
            return False
        if not full and stamped(dest, asset):
            return True
        stamp = {**_stamp(dest), "sha256": asset.sha256}
        if not full and _checked.get(dest) == stamp:
            return True
        if sha256_file(dest) != asset.sha256:
            return False
        if not remember:
            return True
        try:
            _stamp_path(dest).write_text(json.dumps(stamp))
        except OSError:
            _checked[dest] = stamp      # read-only or shared model directory: the file is still good
        return True
    except OSError:
        return False


def fetch(asset: Asset, dest: Path, *, allowed: Iterable[str],
          urlopen: Callable | None = None,
          progress: Callable[[int, int], None] | None = None,
          waiting: Callable[[], None] | None = None) -> Path:
    """`waiting` is called when another process is already downloading `dest`, before
    this one waits for it to finish."""
    if asset.url not in frozenset(allowed):
        raise FetchError(f"refusing a download that engine.lock.json does not name: {asset.url}", "refused")
    dest = Path(dest)
    if verified(dest, asset):
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd = _lock_download(dest, waiting)
    try:
        # The process that held the lock may have finished the file meanwhile.
        if verified(dest, asset):
            return dest
        return _fetch_locked(asset, dest, urlopen, progress)
    finally:
        os.close(fd)


def _lock_download(dest: Path, waiting: Callable[[], None] | None) -> int:
    """Two processes appending to one .partial file ruin it, so the download runs under
    an exclusive lock on <model>.lock. The lock file stays behind (empty): removing it
    while another process waits on it would let a third lock a new file at the same
    path, and both would download at once."""
    fd = os.open(dest.with_name(dest.name + ".lock"),
                 os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if waiting:
                waiting()
            fcntl.flock(fd, fcntl.LOCK_EX)
    except BaseException:
        os.close(fd)
        raise
    return fd


def _fetch_locked(asset: Asset, dest: Path, urlopen: Callable | None,
                  progress: Callable[[int, int], None] | None) -> Path:
    partial = dest.with_name(dest.name + ".partial")
    have = partial.stat().st_size if partial.exists() else 0
    if have > asset.size:
        partial.unlink()
        have = 0
    if have < asset.size:
        _download(asset, partial, have, urlopen or _default_urlopen, progress)
    size = partial.stat().st_size
    if size != asset.size:
        # Short: the connection ended early; the next run resumes from here.
        raise FetchError(f"{asset.name}: expected {asset.size} bytes, got {size} (run it again to resume)", "offline")
    digest = sha256_file(partial)
    if digest != asset.sha256:
        partial.unlink(missing_ok=True)
        raise FetchError(f"{asset.name}: SHA-256 mismatch (expected {asset.sha256}, got {digest})", "damaged")
    os.replace(partial, dest)
    _stamp_path(dest).write_text(json.dumps({**_stamp(dest), "sha256": asset.sha256}))
    return dest


def _download(asset: Asset, partial: Path, have: int, urlopen: Callable,
              progress: Callable[[int, int], None] | None) -> None:
    headers = {"User-Agent": "harbor-linux"}
    if have:
        headers["Range"] = f"bytes={have}-"
    request = urllib.request.Request(asset.url, headers=headers)
    try:
        response = urlopen(request, READ_TIMEOUT)
    except urllib.error.HTTPError as error:
        if error.code == 416 and have:
            # It has nothing past `have`, and the pinned file does: kept, this part would end
            # every later try the same way.
            partial.unlink(missing_ok=True)
            raise FetchError(f"{asset.name}: the server has less than the pinned {asset.size} bytes",
                             "damaged") from None
        raise FetchError(f"{asset.name}: HTTP {error.code}", _status_kind(error.code)) from None
    except (urllib.error.URLError, OSError) as error:
        raise FetchError(f"{asset.name}: {error}", "offline") from None
    with response:
        status = getattr(response, "status", 200)
        mode = "ab"
        if status == 206:
            match = re.match(r"bytes (\d+)-", response.headers.get("Content-Range", ""))
            if not match or int(match.group(1)) != have:
                # A server that does this does it every time: the next try starts over.
                partial.unlink(missing_ok=True)
                raise FetchError(f"{asset.name}: the server resumed at the wrong offset", "damaged")
        elif status == 200:
            mode, have = "wb", 0          # no resume support: start over
        else:
            raise FetchError(f"{asset.name}: HTTP {status}", _status_kind(status))
        with open(partial, mode) as sink:
            while True:
                try:
                    block = response.read(CHUNK)
                except OSError as error:
                    raise FetchError(f"{asset.name}: {error} (run it again to resume)", "offline") from None
                if not block:
                    break
                have += len(block)
                if have > asset.size:
                    sink.close()
                    partial.unlink(missing_ok=True)
                    raise FetchError(f"{asset.name}: more data than the pinned {asset.size} bytes", "damaged")
                sink.write(block)
                if progress:
                    progress(have, asset.size)
