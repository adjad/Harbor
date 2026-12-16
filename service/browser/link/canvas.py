"""The person's open Canvas pages, read into Study when they press the button there."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse

from service.browser.link import tools
from service.browser.link.listener import LINK, LostAnswer, NotConnected, Refused

NO_PAGES = ("No open page is on a school site you have allowed. Open your Canvas pages, choose Harbor's button in "
            "the browser, then Allow on this site.")

router = APIRouter()


def _from_harbors_window(request: Request) -> None:
    """The rule a chat turn has (turn.py): this reads pages, and the app key alone doesn't
    show that the person asked."""
    from service.local_http import _from_the_app
    if not _from_the_app(request.scope, request.headers):
        raise HTTPException(403, "Open pages can only be read when you ask in Harbor's own window.")


async def school_pages() -> list[dict[str, str]]:
    """The open school pages as Study's import takes them. Raises tools.Stop with a sentence."""
    from service.study.api import MAX_PAGES, PAGE_CHARS
    from service.study.canvas_parse import is_school_url
    pages = []
    if not LINK.sessions:
        raise tools.Stop(tools.NOT_CONNECTED)
    for session in list(LINK.sessions.values()):
        try:
            found = await LINK.ask(session, "school", {}, tools.READ_S)
            for tab in found if isinstance(found, list) else []:
                if len(pages) == MAX_PAGES:
                    return pages
                if not (isinstance(tab, dict) and type(tab.get("tab")) is int and is_school_url(str(tab.get("url")))):
                    continue
                try:
                    page = await tools._read(session, tab["tab"])
                except (tools.Stop, Refused):
                    continue                    # closed, or it went somewhere else
                if is_school_url(page.url):     # where it was when it was read
                    pages.append({"url": page.url, "title": page.title, "text": page.text[:PAGE_CHARS]})
        except (NotConnected, LostAnswer, Refused):
            continue
    if not pages:
        raise tools.Stop(NO_PAGES)
    return pages


@router.post("/browser/link/study", dependencies=[Depends(_from_harbors_window)])
async def read_into_study(request: Request):
    from service.study.api import ImportBody, _answer, import_body
    try:
        pages = await school_pages()
    except tools.Stop as why:
        return JSONResponse({"detail": "no_pages", "message": str(why)}, status_code=409)
    zone = request.query_params.get("timezone")
    return await _answer(import_body)(ImportBody(pages=pages, timezone=zone[:100] if zone else None))
