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
- It returns `None` until the owner turns it on (see below).
- Later replies: `await service.delegate.drain(platform)` returns
  `Delivery(platform, workspace_id, channel_id, asker_id, thread_id, text, follow_up)` items
  and removes them. Post each one privately to the asker (a DM); drop one that can't be. Call it
  about once a minute. An adapter that never calls it leaves the asker to ask again.

## People can ask Harbor (the delegate)

Other people in a Slack workspace or Discord server can ask the bot when the owner is free.
It runs on the owner's Mac. Privacy comes first: when in doubt it shares less or nothing.

### Switches

Everything is off by default: a master switch, one per app, and one per question type. The
owner also sets the first name the bot uses (needed before it can be turned on), how many days
ahead it talks about (14 by default, at most 28), "Away today", and whether answers about free
time may be posted in the channel (off: only the asker sees them). There is one sharing level,
"Free or busy only". No level reveals what an event is.

### Who may ask

Nobody, until the owner allows them. A person is the platform's user id in that workspace
(`slack|T…|U…`); the display name is only shown to the owner. The first time someone asks a
recognised question, the owner gets a notification and a row in Settings › Apps with Once,
Always and Never, and the asker is told privately that the owner was asked ("…will see it later"
in quiet hours, when the notification waits). Always answers the waiting question through
`drain()` if it is still current; Once answers it and nothing more; Never is silent from then on.
The owner can also add, ignore and remove people by id in the card.

### Question types and replies

| Type | Default | Reply (fixed template) |
| --- | --- | --- |
| Free now / status now | on | "Sam is free right now, until 10:30 AM." · "Sam is free right now." · "Sam is busy until 11:30 AM." · "Sam is outside working hours right now." · "Sam is away today." |
| Free times today or on a day | on | "Sam is free on Thursday, Dec 10: 12:00 PM to 5:00 PM (EST)." · "Sam has no free time left today." · "Sam doesn't work on Saturday, Dec 12." |
| Earliest time to talk | on | "The earliest Sam is free is today at 10:00 AM (EST), for 30 minutes." |
| Working hours and time zone | on | "Sam works 9:00 AM to 5:00 PM, Monday to Friday (EST)." |
| How busy a day or week is | on | "Friday, Dec 11 looks heavy for Sam." (light / moderate / heavy: under 35%, under 70%, else) |
| Around today | on | "Yes, Sam is working today." · "Sam isn't working today." · "Sam is away today." |
| Tell me when free | on | "I'll tell you when Sam is free today." then, through `drain()`, "Sam is free now." One per asker, gone at the end of the working day. |
| Leave a note | on | "I'll pass your note to Sam." Kept as their words (500 characters at most, 3 a day), shown to the owner as data, never acted on. |
| Ask for a meeting | **off** | "I've asked Sam about 30 minutes tomorrow at 12:00 PM (EST). I'll let you know." then "Sam accepted: …" or "Sam can't make …". |
| Cancel or move a meeting they booked | **off** | "I've cancelled your meeting with Sam tomorrow at 12:15 PM." · "I've asked Sam to move your meeting to …" |
| Help | always | "I can help with … I only share free or busy times, never what's on Sam's calendar." |
| Anything else | | "I can only help with …" |

Every template is in `service/delegate/kinds.py`. `kinds.fill()` accepts only times, days,
durations, the zone abbreviation, the fixed level words, the horizon and the help list, built
by code. No model writes reply text.

### The boundary, in code

- **Reading the calendar.** `service/delegate/freebusy.py` is the only module of the delegate that
  reads the calendar. Its query selects the start, end and all-day flag of active Calendar
  events, and `busy_intervals()` returns `(start, end)` numbers. A test fails if any other
  delegate module imports the calendar store. All-day events never count as busy (Harbor's copy
  of the calendar doesn't know whether one is marked busy); the owner uses "Away today". An
  unread calendar is "I can't check", never "free".
- **Free time** is reported only inside working hours (`service/user_hours.py`), never before
  now and never past the horizon ("I can only help with the next two weeks."). Days are built in
  the owner's zone, so daylight-saving days get their real hours.
- **Outsider text** is read only by `service/delegate/parse.py`: patterns and date arithmetic
  give a type and slots (day, week, time, duration). Text asking what, who or where, for a list or
  details, or talking to the bot about its rules is refused with the fixed line whatever else it
  says. Only a note keeps the asker's words. If no pattern fits, an approved asker's text may go
  to `model_fallback.py`: the `fast` role, only when it is Harbor-managed on this Mac's loopback,
  already loaded, no cloud-only profile is set and no Ask turn is running. The prompt is a fixed
  instruction plus the text; the answer must match the JSON schema in `parse.from_model` (read-only
  types only) or it is dropped. Unknown askers never reach the model.
- **Changes.** A meeting is created through Harbor's verified calendar path
  (`attention_calendar.create_calendar`) only after Approve in Settings › Apps, or for a person the
  owner let book without asking, inside the owner's free working hours. Cancel and move work only
  on events in the delegate's own record of what it booked for that same asker, and the app
  checks the event's id, title and start before changing it. The owner is told of each.
- **Limits.** Per asker, 8 answers per 10 minutes, then one "Please try again in a few minutes."
  and silence; 120 answers an hour in all. New people asking the owner: one per person a day, 5
  an hour and 20 a day in all; past that, nothing is posted. The same question within two minutes
  is answered from the same computation.
- **Record.** `~/.moe/delegate/` (0600, inside the vault): `settings.json`, `state.json` (people,
  waiting questions and requests, bookings, notes, "tell me when free", later replies) and
  `log.json` (the last 300 questions: when, app, user id and name, type, what was shared or why
  not; the asker's text only for a note). Settings › Apps shows the last 20 with Clear all. Each
  question also writes a `delegate` line (app, type, outcome) to `audit.jsonl`.

### HTTP API (native-only, as `/settings/advanced`)

| Call | Does |
| --- | --- |
| `GET /delegate` | Settings, people, waiting questions and requests, notes, Recent questions |
| `POST /delegate/settings` | `enabled`, `platforms`, `kinds`, `owner_name`, `horizon_days`, `model_fallback`, `away_today` |
| `POST /delegate/people` | `{"action": "add"\|"block", "platform", "workspace_id", "asker_id", "name"}` or `{"action": "remove"\|"auto_accept", "key", "on"}` |
| `POST /delegate/asks/{id}` | `{"decision": "once"\|"always"\|"never"}` |
| `POST /delegate/requests/{id}` | `{"decision": "approve"\|"decline"}` |
| `POST /delegate/notes/clear`, `POST /delegate/log/clear` | Clear one note (`{"id"}`) or all; clear the log |

The owner's notifications reuse the `urgent_notice` event ("Needs your attention"), which quiet
hours already hold; the card in Settings › Apps (`NotchAppsDelegateSlot.swift`,
`DelegateModel.swift`) is where the owner answers.
