"""Connected chat platforms: WhatsApp, Slack and Discord, used the way Messages is.

  base.py         the adapter interface (PlatformAdapter) and its small records
  registry.py     the registered adapters; tool availability; listeners
  store.py        ChatMessage and one bounded, private store per platform
  selection.py    which channels the owner picked (default: none)
  credentials.py  tokens, read from the login Keychain only
  api.py          the local HTTP API the notch's Apps section uses
  whatsapp.py, slack.py, discord.py   one adapter each (stubs until built)

docs/platforms.md describes the contract for the platform builders.
"""
