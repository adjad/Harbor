"""Slack and Discord on Linux (service/platforms). The chat tools are offered wherever the
service runs (capabilities.EVERYWHERE) and wait for a connected app themselves, so this area
declares none. It serves the one route a Mac doesn't have, where Harbor's window saves the
person's own tokens in the keyring, and says in `harbor doctor` that WhatsApp isn't there.
Doctor must only look: this file imports nothing that opens a store or the keyring."""
from __future__ import annotations

AREA = "chats"
TOOLS = {}


def tools() -> dict[str, str]:
    return {}


def doctor() -> list[tuple[str, str, str]]:
    from service.platforms.base import NO_WHATSAPP
    return [("WhatsApp", "missing", NO_WHATSAPP + ".")]


def routers() -> list:
    from service.platforms import api
    return [api.linux_router]
