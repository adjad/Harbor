"""Discord adapter: STUB until the Discord builder replaces this file.

The real one connects a bot (discord-bot token) over the Gateway (outbound
websocket from this process; `websockets` is a runtime dependency). Server
channels only; replies come from the bot, not the owner's account.
Tokens come from credentials.read_token_async only.
Contract: service/platforms/base.py and docs/platforms.md.
"""
from __future__ import annotations

from service.platforms.base import (AdapterStatus, Capabilities, CredentialField, PlatformAdapter,
                                    Setup)


class DiscordAdapter(PlatformAdapter):
    id = "discord"
    label = "Discord"
    capabilities = Capabilities(can_read=True, can_send=True, has_channels=True, delegate=True)
    setup = Setup(kind="tokens", fields=(
        CredentialField("discord-bot", "Bot token",
                        help="From the Discord Developer Portal › your app › Bot."),
    ), steps=(
        "Create an application and a bot in the Discord Developer Portal.",
        "Turn on the Message Content intent and invite the bot to your server.",
        "Paste the bot token here; it is saved in your Keychain. Replies come from the bot.",
    ))

    def status(self) -> AdapterStatus:
        return AdapterStatus(detail="Discord isn't available in this build yet.")


ADAPTER = DiscordAdapter()
