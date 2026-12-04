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

## Slack

`service/platforms/slack.py` (with `slack_api.py` for the Web API calls and
`slack_events.py` for message shapes and the flood guard). Everything runs on
the Mac: HTTPS to `slack.com/api` and, with an app-level token, one outbound
Socket Mode websocket. There is no inbound port, relay or Slack SDK.

### Owner setup

1. Go to api.slack.com/apps, choose **Create New App › From scratch**, and pick
   your workspace. Keep the app in your own workspace. Don't distribute it.
2. Under **OAuth & Permissions › User Token Scopes**, add:
   `channels:read`, `groups:read`, `im:read`, `mpim:read`,
   `channels:history`, `groups:history`, `im:history`, `mpim:history`,
   `users:read` and `chat:write`.
3. Click **Install to Workspace**, then paste the **User OAuth Token**
   (`xoxp-`) in Harbor › Settings › Apps › Slack. That's enough to read by
   polling and to send as you.
4. For live messages, open **Socket Mode**, turn it on, and create an
   app-level token with `connections:write` (`xapp-`). Paste it as the
   app-level token.
5. Under **Event Subscriptions**, turn events on (Socket Mode needs no request
   URL). Under **Subscribe to events on behalf of users**, add
   `message.channels`, `message.groups`, `message.im` and `message.mpim`.
6. Optional: let people ask Harbor.
   - Under **Bot Token Scopes**, add `app_mentions:read`, `chat:write` and
     `im:history`.
   - Under **Subscribe to bot events**, add `app_mention` and `message.im`.
   - Under **App Home**, turn on the Messages tab and allow people to send
     messages to the app.
   - Reinstall the app, paste the **Bot User OAuth Token** (`xoxb-`), and
     invite the bot to the channels where people may @mention it.
7. Reinstall the app every time you change scopes or events. If a scope is
   missing, Settings › Apps names it.

### Behaviour

- **Connect** checks each token with `auth.test`.
  - The account label is the workspace and your user name.
  - Missing scopes are read from Slack's `x-oauth-scopes` header, or from a
    later `missing_scope` error, and named in the status.
  - A bad, revoked or expired token gets a plain sentence. The token itself is
    never shown.
  - The bot token must belong to the same workspace, or it is ignored.
- **Chats** come from `users.conversations`, one type at a time and paginated:
  public and private channels, group DMs and DMs.
  - DMs are labelled with the person's name from `users.info`.
  - Archived chats and deleted users are left out.
  - If a type's scope is missing, that type is skipped and the scope is named.
    Any other failure keeps the old list, because a partial list would
    deselect chats.
- **Reading** never fetches a chat that isn't picked. Every history call and
  every store write checks `selection.is_selected` first.
  - With an app token, events arrive over Socket Mode. Each envelope is
    acknowledged before any work is done.
  - Each `hello`, on the first connect and after every reconnect, is followed
    by a backfill of the picked chats. It covers 2 days or the time since the
    last read, up to 100 messages a chat, plus the new replies in up to 5
    threads.
  - A `disconnect` from Slack reconnects at once. Other drops reconnect with
    jittered exponential backoff, up to 5 minutes.
  - After 3 failed connects, or if the app token is refused, Harbor polls
    instead and tries Socket Mode again every 15 minutes.
  - Polling reads the picked chats every 2 minutes, or every 10 minutes on
    battery or while you're away. Those are only known while Save power is on.
  - Thread replies count as messages in their channel. Edits replace the
    stored text. Deletes remove the message.
  - Bot messages and system subtypes (joins, topics, pins and so on) are
    skipped.
  - Redelivered events are dropped by `event_id`.
- **Rate limits**
  - A 429 or `ratelimited` answer is waited out using `Retry-After`, up to 60
    seconds for a read.
  - Longer waits block that method until the window passes.
  - Sends are never retried.
- **Sending** uses `chat.postMessage` with the user token, so the message is
  yours.
  - `resolve_target` returns a picked chat only. A person is matched by name or
    handle among picked DMs.
  - A single word such as "Sam" also matches first names. Two matches are
    refused.
  - `send` refuses any id that isn't picked.
  - The result is `sent`, with Slack's permalink, only when Slack returns the
    message `ts`.
  - It is `not_sent` with `dispatch_started=False` only when nothing left the
    Mac: offline, not picked, a known missing `chat:write`, or a rate-limit
    window still open.
  - A timeout after the request left is `unknown`.
  - A refusal from Slack, such as `not_in_channel`, is `not_sent` with
    `dispatch_started=True`. `send_chat` reports that as unknown.
- **The bot**
  - An `app_mention`, or a `message.im` in a DM with the bot (checked with the
    bot token's `conversations.info`), becomes a `DelegateRequest`. The bot's
    mention is stripped from the text.
  - `private_possible` is true when the bot token has `chat:write`.
  - `thread_id` is the thread, or the mention's own `ts` in a channel.
  - A `"private"` reply goes to the asker only, by `chat.postEphemeral` in a
    channel or into the DM itself. A `"channel"` reply is posted in the thread.
  - If a private reply isn't possible or the ephemeral post fails, nothing is
    posted. `None` posts nothing.
  - The bot's own messages and other bots' messages are ignored.
  - A flood guard runs before the delegate: 4 questions per asker and 20 in
    total per minute, with at most 2 answered at a time. Anything past it is
    dropped without a reply.
  - Bot conversations are stored only if that chat is picked.
- **Rate limits for history** (checked 2026-12):
  - Slack's May 2025 limit of 1 request a minute and 15 messages applies to
    `conversations.history` and `conversations.replies` in commercially
    distributed apps outside the Marketplace.
  - Slack says internal, customer-built apps aren't affected. The owner's own
    single-workspace app is one, so it keeps Tier 3 (about 50 a minute).
  - The 429 handling covers the case where it doesn't.
