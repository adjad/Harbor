"""GET /linux/capabilities: what works on this computer, for the shell and `harbor doctor`."""
from __future__ import annotations

import asyncio

from fastapi import APIRouter

from service.linux import capabilities

router = APIRouter(prefix="/linux")


def _report() -> dict:
    states = capabilities.states()
    return {"tools": {name: {"available": not why, "reason": why} for name, why in sorted(states.items())},
            "checks": [{"name": name, "state": state, "text": text} for name, state, text in capabilities.doctor()]}


@router.get("/capabilities")
async def linux_capabilities() -> dict:
    """`tools`: every tool a feature file names. `checks`: the rows of `harbor doctor`."""
    return await asyncio.to_thread(_report)
