"""HTTP surface for the notes folders: what is chosen, choose one, forget one."""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from service.providers.notes import folder

router = APIRouter()


class RootBody(BaseModel):
    root: str
    create: bool = False


def _changed() -> None:
    try:
        from service.linux.features import notes as feature
        feature.invalidate()
    except Exception:  # noqa: BLE001 - the feature module may not be loaded
        pass
    try:
        from service.linux import capabilities
        capabilities.changed("notes")
    except ImportError:
        pass
    except Exception:  # noqa: BLE001 - telling the capability layer must never fail the request
        pass


def _summary() -> dict:
    from service.tools import notes_tools
    settings = folder.load_settings()
    if not settings["roots"]:
        state, reason = "not_set", folder.NOT_SET_SENTENCE
    else:
        state = notes_tools.notes_sync_state()
        reason = notes_tools.notes_unavailable()[0] if state == "unavailable" else ""
    return {"roots": settings["roots"], "default": settings["default"],
            "count": len(notes_tools.parsed_notes()), "state": state, "reason": reason,
            "suggestions": folder.suggestions()}


async def changed() -> None:
    """After a folder was chosen or forgotten: the tools follow it, and it is read again."""
    _changed()
    await _publish()


async def _publish() -> None:
    try:
        await asyncio.to_thread(folder.read_and_publish)
    except Exception:  # noqa: BLE001 - the choice is saved either way
        pass


@router.get("/providers/notes")
async def get_notes_provider() -> dict:
    return await asyncio.to_thread(_summary)


@router.post("/providers/notes")
async def choose_notes_folder(body: RootBody) -> dict:
    try:
        await asyncio.to_thread(folder.add_root, body.root, body.create)
    except folder.NotesFolderError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    await changed()
    return await asyncio.to_thread(_summary)


@router.delete("/providers/notes")
async def forget_notes_folder(body: RootBody) -> dict:
    removed = await asyncio.to_thread(folder.remove_root, body.root)
    if not removed:
        raise HTTPException(status_code=404, detail="That folder isn't one of your notes folders.")
    await changed()
    return await asyncio.to_thread(_summary)
