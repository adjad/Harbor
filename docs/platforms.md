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
| `POST /platforms/{id}/channels` `{"selected": [...], "revision": n}` | Sets the selection. A revision older than the one held is ignored. Either way the reply carries the held `revision` and `selected`, with `"current": true` only when this request's revision is the one held. When the service is ahead, the app re-sends once above the held revision and otherwise adopts the held state (`PlatformSelectionSync.swift`). |
| `POST /platforms/{id}/sync` `{"records", "channels", "diagnostics"}` | Native readers only. Answers `{"connected": false}` until the platform is turned on. |

## Tools

- `view_chats(app, channel, query, period, day, count, unread)`
  - Category `chats_read`, treated as untrusted content.
- `send_chat(app, to, text)`
  - Category `chats_send`: always confirmed, never grantable, and never a target
    of act-for-me.
  - The card shows the app, the resolved recipient and the text.
  - Before the card, `prepare_send_recipient` settles `to` on one chat with
    `resolve_target`. That chat's id travels in the host-only `resolved_to`, as
    it does for `send_message`, and `send` receives that id.
  - The chat must be one the owner picked. If it is gone or no longer picked
    when the owner taps Send, the result is a proven not-sent. The name is
    never matched again, so the message can't land in a different chat.
  - `resolve_target` must therefore return a picked chat's id.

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

### What counts as "not sent" from the app

`send_whatsapp` follows the same proof rules as `send_message` in
`service/assistant/outbox.py`. Once the event has reached the app, the app's own
claim that nothing went out proves nothing. A result such as
`{"ok": false, "status": "not_attempted", "dispatch_started": false}` is
reported as **unknown**, which is what today's stub sender produces. The rule
is deliberate: a native failure can happen after WhatsApp has already taken
the message, and calling that "not sent" would invite a duplicate send.

Only these count as proof that nothing was sent:

- The app isn't connected, so the event never left the service.
- macOS refused the app's first request to WhatsApp. The app reports this as
  exactly `{"ok": false, "error": "...", "refusal": "automation_denied"}`, with
  no `status` key.

Anything a sender checks before handing the message over, such as an unknown
chat, belongs in the adapter's `send` or `resolve_target`. Return
`SendResult("not_sent", reason, dispatch_started=False)` there, before
`outbox.request`.

## Delegate contract

`await service.delegate.handle(DelegateRequest(platform, workspace_id, channel_id, asker_id,
asker_name, text, private_possible=False, thread_id=""))` returns a
`DelegateReply(text, visibility="private"|"channel", follow_up="")`, or `None` to
post nothing.

- `handle()` never raises.
- An adapter that cannot honour `"private"` posts nothing.
- Today it always answers "Harbor isn't answering questions here yet."
