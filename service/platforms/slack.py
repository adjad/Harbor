"""Slack adapter: STUB until the Slack builder replaces this file.

The real one uses the owner's own Slack app: a user token (slack-user, xoxp-)
to read and send as the owner, and for the "ask my Harbor" bot a bot token
(slack-bot, xoxb-) plus an app-level token (slack-app, xapp-) over Socket Mode
(outbound websocket from this process; `websockets` is a runtime dependency).
Tokens come from credentials.read_token_async only.
Contract: service/platforms/base.py and docs/platforms.md.
"""
from __future__ import annotations

from service.platforms.base import (AdapterStatus, Capabilities, CredentialField, PlatformAdapter,
                                    Setup)


class SlackAdapter(PlatformAdapter):
    id = "slack"
    label = "Slack"
    capabilities = Capabilities(can_read=True, can_send=True, has_channels=True, delegate=True)
    setup = Setup(kind="tokens", fields=(
        CredentialField("slack-user", "User token", prefix="xoxp-",
                        help="From your Slack app's OAuth & Permissions page. Reads and sends as you."),
        CredentialField("slack-bot", "Bot token", prefix="xoxb-", optional=True,
                        help="Only for letting people ask Harbor."),
        CredentialField("slack-app", "App-level token", prefix="xapp-", optional=True,
                        help="Socket Mode token with connections:write. Only for the bot."),
    ), steps=(
        "Create a Slack app for your workspace at api.slack.com/apps.",
        "Add the user scopes it needs, install it, and paste the tokens here.",
        "Tokens are saved in your Keychain, never sent anywhere but Slack.",
    ))

    def status(self) -> AdapterStatus:
        return AdapterStatus(detail="Slack isn't available in this build yet.")


ADAPTER = SlackAdapter()
