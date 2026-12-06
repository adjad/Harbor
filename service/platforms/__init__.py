"""Connected chat platforms: WhatsApp, Slack and Discord, used the way Messages is.

  base.py         the adapter interface (PlatformAdapter) and its small records
  registry.py     the registered adapters; tool availability; listeners
  store.py        ChatMessage and one bounded, private store per platform
  selection.py    which channels the owner picked (default: none)
  credentials.py  tokens, read from the login Keychain only
  api.py          the local HTTP API the notch's Apps section uses
  log_redaction.py  tokens kept out of what httpx and httpcore log
  whatsapp.py, slack.py, discord.py   one adapter each (stubs until built)

docs/platforms.md describes the contract for the platform builders.
"""

# Installed with the package, so it is in place when the service starts
# (service/main.py imports service.platforms.api) and for a Slack-only session,
# not only once the Discord client is first imported.
from service.platforms import log_redaction as _log_redaction  # noqa: E402

_log_redaction.install()
