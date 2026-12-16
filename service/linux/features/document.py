"""The text of the file the window in front shows, for Search.

A PDF viewer often offers no text to accessibility, only the file's address. The shell sends that
address here, gets the text back and searches it like any other page."""
from __future__ import annotations

import asyncio
import os
import stat

from fastapi import APIRouter
from pydantic import BaseModel, Field

AREA = "document"
TOOLS = {}

_MISSING = "Harbor can't find that file any more."
_PRIVATE = "Harbor doesn't read files where passwords, keys or app data are kept."
_SYSTEM = "Harbor doesn't read the system's own files."
# The kernel's and the devices' own files: never a document, and some never end or hold secrets.
_SYSTEM_FOLDERS = ("/proc", "/sys", "/dev")


def _system(path: str) -> bool:
    return any(path == top or path.startswith(top + "/") for top in _SYSTEM_FOLDERS)


class Shown(BaseModel):
    path: str = Field(min_length=1, max_length=4096)


def _private(path: str) -> bool:
    from service.paths import moe_dir
    from service.safety import policy
    # Harbor's data folder may have been moved to a place that isn't hidden (HARBOR_HOME).
    own = {str(moe_dir()), os.path.realpath(moe_dir())}
    if any(path == folder or path.startswith(folder.rstrip("/") + "/") for folder in own):
        return True
    args = {"path": path}
    return bool(policy.credential_path_hit(args, "read_document")
                or policy.private_read_path_hit(args, "read_document"))


def _opened(handle: int) -> str:
    """Where the file that is now open really is, from the kernel: not a name that can change."""
    return os.readlink(f"/proc/self/fd/{handle}")


def _read(path: str) -> tuple[str, bytes]:
    """(name, contents) of an ordinary file, or ValueError with a sentence for the person.
    The path comes from whatever app is in front, so it may be chosen to trick Harbor."""
    from service import documents
    if not path.startswith("/") or "\0" in path:
        raise ValueError(_MISSING)
    real = os.path.realpath(path)
    if _system(os.path.normpath(path)) or _system(real):
        raise ValueError(_SYSTEM)
    if _private(path) or _private(real):
        raise ValueError(_PRIVATE)
    try:
        # Already resolved, so a link here was swapped in since. Non-blocking: a pipe can't hang this.
        handle = os.open(real, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        raise ValueError(_MISSING) from None
    with os.fdopen(handle, "rb") as file:
        # A folder higher up may have been swapped for a link after the check above.
        try:
            opened = _opened(handle)
        except OSError:
            raise ValueError(_MISSING) from None
        if _system(opened):
            raise ValueError(_SYSTEM)
        if _private(opened):
            raise ValueError(_PRIVATE)
        if opened != real:
            raise ValueError(_MISSING)
        if not stat.S_ISREG(os.fstat(handle).st_mode):
            raise ValueError("Harbor can only search an ordinary file.")
        data = file.read(documents.MAX_DOCUMENT_BYTES + 1)
    if len(data) > documents.MAX_DOCUMENT_BYTES:
        raise ValueError("That file is too big for Harbor to search.")
    return os.path.basename(real), data


async def read_shown(body: Shown) -> dict:
    """{"ok", "text", "title", "partial"}, or {"ok": false, "error"}."""
    from service import documents
    try:
        name, data = await asyncio.to_thread(_read, body.path)
        text, cut = await documents.extract_async(name, data, large=True)
    except TimeoutError:
        return {"ok": False, "error": documents.TOO_SLOW}
    except (ValueError, OSError) as error:
        return {"ok": False, "error": str(error) if isinstance(error, ValueError) else _MISSING}
    return {"ok": True, "text": text, "title": name, "partial": cut}


def tools() -> dict[str, str]:
    return {}


def doctor() -> list[tuple[str, str, str]]:
    return []


def routers() -> list[APIRouter]:
    router = APIRouter()
    router.post("/desktop/document")(read_shown)
    return [router]
