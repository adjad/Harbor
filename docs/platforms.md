# Connected apps: WhatsApp, Slack and Discord

Harbor uses WhatsApp, Slack and Discord the way it uses Messages. It can read,
search and summarize them, and it sends only after a confirmed card. The owner
picks which chats Harbor listens to. Later, people on Slack and Discord will be
able to ask Harbor questions through a bot (the delegate).

This page describes the shared foundation. Each platform's real network or
database code lives in its own adapter file, so a platform builder edits only
that file (plus the WhatsApp Swift stubs) and never the shared ones.

## Layout

| Path | What it is |
| --- | --- |
| `service/platforms/base.py` | The adapter interface and its records |
| `service/platforms/{whatsapp,slack,discord}.py` | One adapter per platform. Each exposes `ADAPTER`. **Platform builders own these.** |
| `service/platforms/registry.py` | Finds the adapters, reports their status, starts and stops listeners, and shows or hides the chat tools |
| `service/platforms/store.py` | Messages kept per platform: bounded, 0600, atomic, under `~/.moe/platforms/<id>/messages.json` |
| `service/platforms/selection.py` | The chats each platform may be read from (`~/.moe/platforms/selection.json`) |
| `service/platforms/credentials.py` | Reads tokens from the Keychain |
| `service/platforms/api.py` | The native-only HTTP API that Settings › Apps uses |
| `service/tools/chat_tools.py` | `view_chats` |
| `service/tools/action_tools.py` | `send_chat` (with the other outbound tools) |
| `service/delegate/__init__.py` | The "ask my Harbor" seam. **The delegate builder owns this file's `handle()`.** |
| `app/Sources/HarborApp/NotchSettings/NotchSettingsApps.swift` | Settings › Apps, driven by `GET /platforms` |
| `app/Sources/HarborApp/NotchSettings/NotchAppsDelegateSlot.swift` | The "People can ask Harbor" card. **Owned by the delegate builder.** |
| `app/Sources/HarborApp/PlatformsModel.swift`, `PlatformCredentialStore.swift` | The section's state, and the Keychain writes |
| `app/Sources/HarborApp/WhatsAppReader.swift`, `WhatsAppSender.swift` | WhatsApp's native reader and sender. **Stubs owned by the WhatsApp builder.** |

## The adapter interface

```python
class PlatformAdapter:
    id: str                      # "whatsapp" | "slack" | "discord"
    label: str                   # "WhatsApp"
    capabilities: Capabilities   # can_read, can_send, has_channels, delegate, native_reader
    setup: Setup                 # kind "tokens" | "full_disk_access", fields: [CredentialField], steps

    async def connect(self) -> AdapterStatus
    async def disconnect(self) -> None
    def status(self) -> AdapterStatus            # connected, state, detail, account_label
    async def list_channels(self) -> list[Channel]
    async def start_listener(self, sink) -> None # call sink(ChatMessage) per new message
    async def stop_listener(self) -> None
    def resolve_target(self, to: str) -> tuple[str, str] | str   # (channel_id, display) or a reason
    async def send(self, target: str, text: str) -> SendResult
    def describe(self) -> dict
```

- `Channel(id, label, kind, group_id="", group_label="")`. `kind` is one of `dm`,
  `group` or `channel`. `group_*` is a Slack workspace or a Discord server.
- `SendResult(status, error="", dispatch_started=True, action_id="", permalink="", display="", extra={})`.
  `status` is one of `sent`, `delivered`, `handed_over`, `not_sent` or `unknown`.
  - `not_sent` with `dispatch_started=False` is the only result that reads as
    "nothing was sent".
  - Every other result that isn't sent, delivered or handed over is reported as
    unknown, never as a failure.
- The default `resolve_target` matches a selected channel by its id or label.
  The default `send` refuses and sends nothing.
- `connect()` reads its tokens with `credentials.read_token_async(account)`.
  Never log a token, put it in an exception message, or return it.
- A native reader (`capabilities.native_reader`, which is WhatsApp) has no listener.
  The app posts what it reads to `POST /platforms/whatsapp/sync`.

## Store, selection and credentials

```python
# store.py
ChatMessage(platform, channel_id, channel_label, channel_kind, sender_id, sender_name,
            direction, timestamp, text, message_id, url="", unread=None)   # direction "in" | "out"
add(message: ChatMessage) -> bool                       # selected chats only; saved within 2 s
replace(platform, records, *, read_at=None) -> int      # a full read; selected chats only
mark_ready(platform) -> None
mark_unavailable(platform, reason, kind="") -> None     # kind in REASON_KINDS
drop_channels(platform, channel_ids) -> int
erase(platform) -> None
messages(platform, channel_id=None) -> list[ChatMessage]
count(platform) -> int
sync_state(platform) -> str                             # syncing | ready | unavailable
unavailable(platform) -> tuple[str, str]                # (reason, kind)
stale(platform) -> dict
sender_names() -> list[str]
flush() -> None
```

The store keeps at most 5,000 messages and 90 days per platform, and 4,000
characters of text per message. A transient, unreadable or network failure
within 30 minutes of the last good read keeps the old messages and marks them
"not current". It never blanks them.

```python
# selection.py
discovered(platform) -> list[Channel]
selected(platform) -> frozenset[str]
is_selected(platform, channel_id) -> bool
revision(platform) -> int
channel_label(platform, channel_id) -> str
set_discovered(platform, channels) -> list[str]         # ids that are gone; their messages are dropped
set_selected(platform, ids, *, revision_number=None) -> dict   # {"selected", "removed", "revision"}
clear(platform) -> None
```

Nothing is selected by default. Deselecting a chat erases what Harbor kept from it.

```python
# credentials.py: service "com.harbor.platforms"
ACCOUNTS = {"slack-user": "slack", "slack-bot": "slack", "slack-app": "slack", "discord-bot": "discord"}
read_token(account) -> str | None          # blocking; cached 5 minutes
async read_token_async(account) -> str | None
has_token(account) -> bool                 # never reads the secret
forget(account=None) -> None               # drop the in-memory cache
delete(account) -> bool
```

Only the app writes tokens to the Keychain (`PlatformCredentialStore.swift`). The
items are never synchronized, and they trust Harbor and `/usr/bin/security`. A
token never crosses the local HTTP API. The API refuses any credential-shaped
body. `redaction.py` scrubs Slack (`xox?-`, `xapp-`) and Discord bot tokens from
logs and exports.

## HTTP API (native-only: no Origin header, JSON bodies)

| Call | Does |
| --- | --- |
| `GET /platforms` | Each platform's description, status, store state, counts, and whether each token is saved (never the token) |
| `POST /platforms/{id}/connect` | Reconnects with the Keychain tokens |
| `POST /platforms/{id}/disconnect` | Disconnect & erase: stops the listener, erases the messages and the selection, and deletes the Keychain items |
| `GET /platforms/{id}/channels[?refresh=1]` | Lists the known chats and the selection |
| `POST /platforms/{id}/channels` `{"selected": [...], "revision": n}` | Sets the selection. The reply echoes `revision`. |
| `POST /platforms/{id}/sync` `{"records", "channels", "diagnostics"}` | Native readers only. Answers `{"connected": false}` until the platform is turned on. |

## Tools

- `view_chats(app, channel, query, period, day, count, unread)`
  - Category `chats_read`, treated as untrusted content.
- `send_chat(app, to, text)`
  - Category `chats_send`: always confirmed, never grantable, and never a target
    of act-for-me.
  - The card shows the app, the resolved recipient and the text.

Both tools stay hidden until a platform connects. Chat apps are reached only
when the person names one. A bare "yes" never sends to them.

## WhatsApp hooks in the app

- `AppDelegate.startNativeSourceReaders` creates and starts `WhatsAppReader`.
- `sync_assistant_sources_now` with `"whatsapp"` calls `whatsAppReader?.sync()`.
- `OverlayModel` handles the `send_whatsapp` event, which is listed in
  `outboundActionTypes`, by calling `WhatsAppSender.send(actionId:to:text:)`.
  That call answers `POST /assistant/action_result`. Today the stub always
  answers not sent.
- The WhatsApp adapter's `send` asks the app through
  `service.assistant.outbox.request("send_whatsapp", {"to", "text"})`.

## Delegate contract

`await service.delegate.handle(DelegateRequest(platform, workspace_id, channel_id, asker_id,
asker_name, text, private_possible=False, thread_id=""))` returns a
`DelegateReply(text, visibility="private"|"channel", follow_up="")`, or `None` to
post nothing.

- `handle()` never raises.
- An adapter that cannot honour `"private"` posts nothing.
- Today it always answers "Harbor isn't answering questions here yet."

## Discord

Harbor connects the owner's own Discord **bot**. It never uses a person's own
account token (a "self-bot"): Discord's terms forbid that. So:

- Harbor sees the server channels the bot can see. It does not see the owner's
  personal DMs or group DMs.
- Everything Harbor sends is posted **by the bot**, not as the owner. The
  confirm card's recipient says so, for example
  `#general in Garden Club (posted by the bot Helper Bot, not as you)`.

Everything runs on the Mac: HTTPS requests to `discord.com/api/v10` and one
outbound Gateway websocket (v10, JSON). There is no inbound port, no relay and
no Discord library.

| File | What it does |
| --- | --- |
| `service/platforms/discord.py` | The adapter: connect and status, channels, listener, backfill, send |
| `service/platforms/discord_rest.py` | HTTP client: `Bot` auth, rate-limit buckets, 429 waits, errors that say whether a request left |
| `service/platforms/discord_gateway.py` | Gateway session: Hello, heartbeat and zombie detection, Identify, Resume, Reconnect, Invalid Session, close codes, backoff |
| `service/platforms/discord_channels.py` | Servers, text channels and active threads, and the bot's permissions in each |
| `service/platforms/discord_bot.py` | `/ask`, mentions and DMs to the bot, passed to `service.delegate.handle()` |

### Owner setup

1. Open the [Discord Developer Portal](https://discord.com/developers/applications)
   and create an application. It needs no Interactions Endpoint URL, because
   Harbor receives interactions over the Gateway.
2. On the application's **Bot** page, turn on **Message Content Intent** under
   Privileged Gateway Intents and save. A bot in fewer than 100 servers needs
   only the toggle. The other privileged intents (Presence, Server Members) are
   not needed.
3. On the **Bot** page, choose **Reset Token** and copy the token.
4. Under **OAuth2 › URL Generator**:
   - Choose the scopes `bot` and `applications.commands`.
   - Choose the bot permissions View Channels, Send Messages, Send Messages in
     Threads and Read Message History (permissions integer `274877975552`).
   - Open the URL and add the bot to each server Harbor should read.
5. In each channel Harbor should read, make sure the bot's role is allowed
   View Channels and Read Message History. A channel that hides itself from
   the bot is never offered.
6. In Harbor's notch › Settings › Apps › Discord, paste the token. It is saved
   in the login Keychain (service `com.harbor.platforms`, account
   `discord-bot`). Then pick the channels Harbor may read.

### What it does

- **Connect** checks the token (`GET /users/@me`). It then reads the
  application's flags (`GET /applications/@me`) to confirm the Message Content
  intent is on, and counts the servers.
  - Status shows `<bot name> (bot) · N servers`.
  - A bad token, a missing intent, a bot in no server, or channels the bot
    cannot read each get one plain sentence that says what to change and where.
  - Connect also registers the `/ask` slash command if it is missing (create or
    overwrite by name, never a bulk overwrite).
- **Channels**: text and announcement channels, plus active threads, listed
  per server (`group_id`/`group_label`). A channel is listed only if the bot
  has View Channels and Read Message History there. The permissions are
  computed from roles and overwrites the way Discord documents it. Thread
  labels read `#parent › thread`.
- **Reading**: Gateway intents `GUILDS | GUILD_MESSAGES | DIRECT_MESSAGES |
  MESSAGE_CONTENT`. Only messages in picked channels are stored, and only
  picked channels' history is fetched.
  - Backfill (50 messages, or everything after the newest held message)
    runs after every new session: at connect, and when a session could not
    be resumed. A resumed session is replayed by Discord, so it needs no
    backfill.
  - Edits replace the held text, and deletes remove the message.
  - Other bots, webhooks and system messages (joins, pins, boosts) are noise.
    The bot's own posts are kept and labelled "(your bot)".
- **Connection**: The first heartbeat is jittered. A missing ACK closes the
  connection (not with 1000) and resumes. Op 7 resumes. Op 9 `false`
  identifies again after a short random wait.
  - Close codes 4004, 4010–4014 stop for good with a clear status (4004: token;
    4014: Message Content intent). Other closes reconnect with backoff from 1 to
    60 s.
  - Disconnect and shutdown close with 1000.
  - The connection is idle between events, with a heartbeat roughly every 41 s.
    Harbor's save-power setting caps GPU use only, so it does not apply here.
- **Sending** (`send_chat`) goes only to a picked channel id that
  `resolve_target` returned. A name is resolved to exactly one picked channel
  (`general`, `#general in Garden Club`, a thread's own name), or Harbor refuses
  and lists the matches.
  - Every post sets `allowed_mentions`. It is `{"parse": []}` (no
    @everyone, @here or role pings), or `{"users": [...]}` for the `<@id>`
    user mentions written in the confirmed text.
  - `sent` with a `https://discord.com/channels/...` link when Discord returns
    the message.
  - `not_sent` with `dispatch_started=False` when nothing left the Mac: not
    picked, too long (over 2,000 characters), the bot isn't allowed to post,
    no connection, or a rate limit too long to wait.
  - A refusal from Discord is `not_sent` with `dispatch_started=True`.
  - A timeout after the request left is `unknown`.
  - A 429 waits `retry_after` and tries again (Discord did not act on it).
- **The bot ("ask my Harbor")**:
  - **`/ask question:`**: Harbor acknowledges at once with an ephemeral
    deferral (Discord's 3-second deadline). It then calls
    `delegate.handle()` with `private_possible=True`.
    - `private`: Harbor edits the ephemeral reply.
    - `channel`: Harbor posts in the channel. If the bot may not post there,
      it answers privately instead.
    - `None`: Harbor deletes the deferral.
  - **A mention** in a server channel: `private_possible=False`.
    - `channel`: a reply to the mention, which pings only the asker.
    - `private`: Harbor posts nothing anywhere.
    - `None`: nothing.
  - **A DM to the bot**: `private_possible=True`, and the answer goes in that
    DM.
  - The bot ignores itself and other bots. A small per-asker flood guard (5
    questions a minute, one at a time) sits in front of the delegate.
- **Privacy**: The token is held in memory only while connected. It is never
  logged, returned or chained into an error. Message text is never logged.
