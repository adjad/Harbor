"""Study on Linux: courses come from the browser extension, which reads the school pages the
person has open. Nothing is fetched until they press the button."""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException

from service.memory_saver_api import native_only

AREA = "study"
TOOLS = {"study_slides": (), "study_make": ()}
NO_PAGES = "No school page is open. Open your course page in the browser, then try again."
NOT_CONNECTED = "Connect your browser first."

router = APIRouter(prefix="/linux/study")


def tools() -> dict[str, str]:
    # They read slides saved here and write study material here, so they need no browser.
    # study_make says itself when Study has no key.
    return dict.fromkeys(TOOLS, "")


def doctor() -> list[tuple[str, str, str]]:
    return []       # the browser's own row says whether it is connected


def routers() -> list:
    return [router]


def _connected() -> bool:
    from service.setup import connections
    return any(account["state"] == "ok" for kind in connections.listing() if kind["id"] == "browser"
               for account in kind["accounts"])


@router.get("/browser")
async def browser() -> dict:
    """Whether the page offers "Read my open course pages"."""
    return {"connected": await asyncio.to_thread(_connected)}


@router.post("/browser", dependencies=[Depends(native_only)])
async def read_open_pages() -> dict:
    """The same answer as POST /study/import."""
    if not await asyncio.to_thread(_connected):
        raise HTTPException(409, NOT_CONNECTED)
    from service.browser import link
    from service.study import api
    try:
        found = await link.school_pages()
    except link.LinkError as error:
        raise HTTPException(502, str(error)) from None
    pages = [api.Page(url=str(page["url"])[:4000], title=str(page.get("title") or "")[:1000],
                      text=str(page.get("text") or "")[:api.PAGE_CHARS])
             for page in found[:api.MAX_PAGES]]
    if not pages:
        raise HTTPException(409, NO_PAGES)

    async def read():
        return await api.read_in(pages, api._timezone(None))
    return await api._answer(read)()
