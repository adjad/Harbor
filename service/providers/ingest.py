"""Where the Linux sources hand their reads to the service: the same functions the Mac
app's posts go through (POST /assistant/sync/calendar and /assistant/sync/notes)."""
from __future__ import annotations


async def ingest_calendar(body: dict) -> dict:
    """One calendar or reminders read. Raises fastapi.HTTPException when it is refused."""
    from service import main
    return await main.assistant_sync_calendar(body)


async def ingest_notes(body: dict) -> dict:
    from service import main
    return await main.assistant_sync_notes(body)
