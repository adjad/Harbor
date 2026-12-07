# Connected apps: WhatsApp, Slack and Discord

WhatsApp is not in Harbor's release builds: it is off in every packaged build
unless the builder turns it on (see [Build switch](#build-switch)). What follows
describes WhatsApp as it works in a build that has it.

Harbor uses WhatsApp, Slack and Discord the way it uses Messages. It can read,
search and summarize them, and it sends only after a confirmed card. The owner
picks which chats Harbor listens to. People the owner allows on Slack and
Discord can also ask a bot when the owner is free ("People can ask Harbor", the
delegate, off by default).

What each app sends and keeps, for users: [PRIVACY.md](../PRIVACY.md). In short:

- Messages Harbor kept are in `~/.moe/platforms/` (90 days, at most 5,000 per
  app), the list of chats to pick from in `~/.moe/platforms/selection.json`,
  the delegate's record in `~/.moe/delegate/`, and tokens in the Keychain
  (`com.harbor.platforms`).
- **Disconnect & erase** removes that app's tokens, kept messages, chat list,
  chat choices and learned names. It does not remove chats in Harbor that quoted
  those messages, the "Learn from my use" log (which can hold messages read to
  answer the owner), memory facts, the action log, or the delegate's record.
- **The delegate's record** is not touched by Disconnect & erase. In Settings ›
  Apps, Clear all under Recent questions empties the question log (the last 300
  questions, each kept for 30 days); notes have their own Clear all and expire
  after 30 days; Remove on a person deletes them and what was waiting for or
  from them. The list of people stays until the owner removes each one.
  `/resetharbor` removes all of it.
- When a cloud model handles a task, messages Harbor read from these apps to
  answer it go to that provider with the other tool results. Known names, email
  addresses, phone numbers and card-like numbers are masked, and keys are removed;
  the rest of the message text is sent as written.
- Slack and Discord also hold their own copies on their servers.

**Platform terms.** WhatsApp has no official API for a person's own account:
Harbor reads the WhatsApp app's private store and sends by opening the chat with
WhatsApp's own link and pressing Return. The project could not show that this
keeps within WhatsApp's [Terms of Service](https://www.whatsapp.com/legal/terms-of-service),
so release builds leave it out (see [Build switch](#build-switch)). Connecting Slack may need the
workspace admin's permission (many workspaces require it), and the employer's
rules apply in a work workspace ([Slack API Terms](https://slack.com/terms-of-service/api)). On
Discord the owner creates the bot, so the owner is its developer under
Discord's [Developer Terms of Service](https://discord.com/developers/docs/policies-and-agreements/developer-terms-of-service)
and [Developer Policy](https://discord.com/developers/docs/policies-and-agreements/developer-policy).

This page describes the shared foundation. Each platform's real network or
database code lives in its own adapter file, so a platform builder edits only
that file (plus, for WhatsApp, its Swift reader and sender) and never the shared ones.

## Layout

| Path | What it is |
| --- | --- |
| `service/platforms/base.py` | The adapter interface and its records |
| `service/platforms/names.py` | Platform names made safe to show (`clean_name`), the card's chat description, names for cloud masking |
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
| `app/Sources/HarborApp/WhatsAppReader.swift`, `WhatsAppSender.swift` | WhatsApp's native reader and sender (Full Disk Access and Accessibility) |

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
    async def list_channels(self) -> list[Channel] | Discovery
    async def start_listener(self, sink) -> None # call sink(ChatMessage) per new message
    async def stop_listener(self) -> None
    def resolve_target(self, to: str) -> tuple[str, str] | str   # (channel_id, display) or a reason
    def describe_target(self, target_id: str) -> str              # the card's/receipt's full description
    async def send(self, target: str, text: str) -> SendResult
    def describe(self) -> dict
```

- `Channel(id, label, kind, group_id="", group_label="")`. `kind` is one of `dm`,
  `group` or `channel`. `group_*` is a Slack workspace or a Discord server.
- `SendResult(status, error="", dispatch_started=True, action_id="", permalink="", display="", extra={}, refused_by_platform=False, wrong_chat="")`.
  `status` is one of `sent`, `delivered`, `handed_over`, `not_sent` or `unknown`.
  See "Send results" below for what each one proves.
- `note_diagnostics(diagnostics: dict)` is optional. Only native readers use it.
  After each `POST /platforms/{id}/sync`, the API passes the app's diagnostics
  to an adapter that defines it. Only string keys with flat values (bool,
  number, short string or null) get through. Treat them as status only, never
  as a credential or an instruction.
- `on_selection_changed(added: list[str])`: after `POST /platforms/{id}/channels`
  picks new chats, the API passes their ids to an adapter that isn't a native
  reader, connected or not. A chat picked again had its messages erased when
  it was unpicked, so the adapter forgets what it had read of it, and if it is
  listening starts reading its recent history now, in a task, instead of at its
  next reconnect. The default does nothing, and a failure there never changes
  the selection.
- The default `resolve_target` matches a selected channel by its id or label.
  The default `send` refuses and sends nothing.

### Describing the chat a send goes to (`describe_target`)

`describe_target(target_id) -> str` is what the `send_chat` card and its
receipt show for a send bound to that exact chat id. It names, from the
platform's own fields:

- the app and the kind of chat (`direct message with`, `group chat`, `channel`);
- the chat's name;
- the workspace or server (`in Garden Club`);
- for WhatsApp, the number (`(+15550100200)`);
- who the message is posted as when that is not the owner
  (`, posted as the bot Helper Bot, not as you`).

The default builds it from the discovered `Channel`
(`names.describe_channel(app_label, channel, number="", posts_as="")`), so a
stub gets a full, safe line and returns `""` for an unknown id. Override it
when the adapter knows more: WhatsApp adds the number; an adapter that posts as
a bot (Discord) must pass `posts_as`. What it returns is cleaned again by the
caller (`names.fit_description`); if it raises or returns nothing, the card
falls back to the default.

Who it posts as is never cut off. `describe_channel` bounds each name on its
own (`names.DESCRIBE_LIMITS`: app 16, chat 100 and workspace 80 as the platforms
store them, number 24, posted as 48), so the whole line always fits `names.DESCRIPTION_LIMIT`. The card and
the receipt bound an adapter's own line with `fit_description`, which keeps
`, posted as X, not as you` whole and shortens only what comes before it.
The kind always comes from `Channel.kind`, never from the name, so a Slack
person called `#general` still reads as a direct message with a person.

### Names from the platforms (`names.py`)

Every chat, workspace, server and person name is chosen by someone else, so
it is untrusted. `names.clean_name(text, limit=80)` removes control and format
characters (the bidi embeddings, overrides and isolates U+202A–202E and
U+2066–2069, LRM/RLM, zero-width characters, tag characters), turns any run
of whitespace into one space, and cuts the result with an ellipsis. It runs at
the store and selection boundary (`Channel.from_dict`, `selection.set_discovered`
for a `Channel` built directly, `ChatMessage.from_dict`, `store.add`,
`store.replace`) and again wherever a name is shown (the card, the receipt,
`view_chats` lines). A name never decides how a row looks: the card, the
`view_chats` line ("Slack DM with Sam") and the notch's row (a kind word and a
"Not found" tag) take the kind from the platform's field.

`names.register(platform, names)` hands every name an adapter resolves (DM
partners, members, mention targets) to cloud masking: `store.sender_names()`,
which `safety/cloud_mask` reads, returns the senders of held messages, the
names of picked one-to-one chats and every registered name. Memory only,
bounded, and dropped with Disconnect & erase.

### Partial discovery (`Discovery`)

`list_channels` may return a plain list (a complete listing) or
`Discovery(channels, complete=True, complete_groups=frozenset())`:

- `complete=True`: every chat the account can see is listed, so one that is
  missing is really gone.
- `complete=False`: some listing failed or was cut short (a rate limit, a
  missing scope, one server that didn't answer). `complete_groups` names the
  workspaces or servers (`group_id`) that were still listed in full.

`selection.set_discovered` merges it. Only what was listed in full can retire a
chat: an unpicked chat missing from that scope leaves the picker. A picked
chat missing from it is never erased silently: it stays picked with its
messages, is marked not found (`selection.missing`, the API's `"missing"`, a
"Not found" tag in the notch), and `send_chat` refuses to send to it. Turning
it off removes it and its messages. If it is listed again, the mark goes.
Outside that scope nothing changes. The native sync's chat list counts as
complete only with `"channels_complete": true` (the WhatsApp reader lists
every chat, so it sends that).
- `connect()` reads its tokens with `credentials.read_token_async(account)`.
  Never log a token, put it in an exception message, or return it.
- A native reader (`capabilities.native_reader`, which is WhatsApp) has no listener.
  The app posts what it reads to `POST /platforms/whatsapp/sync`.
- At service start, `registry.start_all()` (run as a background task) reconnects
  each token platform that has a required token saved. It calls `connect()`
  once, waits at most 30 seconds, and starts the listener if that worked. A
  failure becomes the platform's status ("Open Settings › Apps to connect
  again") and is never retried. Settings' own Connect or Disconnect clears it.

### Send results

| Result | Means | `send_chat` says |
| --- | --- | --- |
| `sent` / `delivered` | The platform confirmed the message | Sent. From a native app (WhatsApp) `sent` means the app accepted it and it may still be queued, so it is said that way and never recorded as a confirmed delivery |
| `handed_over` | Placed in the app; it may still be waiting there | Handed over |
| `not_sent`, `dispatch_started=False` | Nothing left Harbor: the adapter's own checks, or the outbox's proof | Not sent |
| `not_sent`, `refused_by_platform=True` | The platform's API refused this request | Not sent, with the platform's reason |
| `wrong_chat` set (status `unknown`) | It went out, to a different chat than the one approved | Sent to the wrong chat, naming it; never "handed over" |
| anything else | Not proven either way | Outcome unknown; check before retrying |

`refused_by_platform` is for adapters that call the platform's API themselves
(Slack, Discord). An authenticated error response to the request for this
send proves nothing was posted. Examples:

- Slack `ok: false` with an error code (`missing_scope`, `channel_not_found`,
  `not_in_channel`, `restricted_action`).
- A Discord 4xx (403 Missing Permissions, 404 Unknown Channel).
- A final 429 that the adapter does not retry.

Never set it for:

- a timeout, a dropped connection, a 5xx, or a response that can't be read;
- a send where an earlier attempt's outcome is unknown, because a later refusal
  says nothing about that attempt;
- a native reader. `send_chat` ignores the flag for those, so WhatsApp's app
  results keep following `outbox.py`.

The error text is scrubbed of anything that looks like a credential and cut to
200 characters before it is shown. Put the platform's error code in `extra`
(for example `extra["slack_error"]`).

## Store, selection and credentials

```python
# store.py
ChatMessage(platform, channel_id, channel_label, channel_kind, sender_id, sender_name,
            direction, timestamp, text, message_id, url="", unread=None)   # direction "in" | "out"
add(message: ChatMessage) -> bool                       # selected chats only; saved within 2 s
replace(platform, records, *, read_at=None) -> int      # a full read; selected chats only
mark_ready(platform) -> None
mark_unavailable(platform, reason, kind="") -> None     # kind in REASON_KINDS
drop_channels(platform, channel_ids) -> int             # erased now; on disk at once
remove(platform, message_ids) -> int                    # messages deleted on the platform; on disk at once
erase(platform) -> None
messages(platform, channel_id=None) -> list[ChatMessage]
count(platform) -> int
sync_state(platform) -> str                             # syncing | ready | unavailable
unavailable(platform) -> tuple[str, str]                # (reason, kind)
stale(platform) -> dict
sender_names() -> list[str]                             # for cloud masking (see names.register)
flush() -> None
```

"On disk at once": the memory is changed under the lock straight away. Called
on the event loop (a listener's delete), the encode and the write run on a
writer thread started then, never on the loop. Writes are numbered, so an
older snapshot (or one taken before an erase) is never written over a newer
one.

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
channel(platform, channel_id) -> Channel | None
channel_label(platform, channel_id) -> str
missing(platform) -> frozenset[str]                     # picked chats a complete listing no longer shows
is_missing(platform, channel_id) -> bool
set_discovered(platform, channels, *, complete=True, complete_groups=()) -> list[str]
                                                        # channels: list or Discovery; returns newly not-found ids
set_selected(platform, ids, *, revision_number=None) -> dict   # {"selected", "removed", "revision", "applied"}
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
token never crosses the local HTTP API.

**What the Keychain does and doesn't protect.** Like the Study keys, these
items list `/usr/bin/security` as a trusted app, because that is how the
service reads them. So any process running as this macOS user can read every
token with `security find-generic-password -w` without a prompt. They are kept
encrypted in the login keychain (which Time Machine backs up) and never synced
to iCloud, but they are not kept away from other software you run. These tokens act as you: the Slack user token reads and
posts as you in your workspaces, and the Discord bot token acts as your bot.
Disconnect & erase and /resetharbor delete them; revoking them on Slack or
Discord is what makes a copied token useless. The API refuses any credential-shaped
body. `redaction.py` scrubs Slack (`xox?-`, `xapp-`) and Discord bot tokens from
logs and exports.

## HTTP API (native-only: no Origin header, JSON bodies)

| Call | Does |
| --- | --- |
| `GET /platforms` | Each platform's description, status, store state, counts, and whether each token is saved (never the token) |
| `POST /platforms/{id}/connect` | Reconnects with the Keychain tokens |
| `POST /platforms/{id}/disconnect` | Disconnect & erase: stops the listener, erases the messages and the selection, and deletes the Keychain items |
| `GET /platforms/{id}/channels` | Lists the known chats, the selection and the not-found ids. Read only |
| `POST /platforms/{id}/channels/refresh` | Asks the platform for its chats again (a token platform only), then answers like the GET. A partial discovery removes nothing |
| `POST /platforms/{id}/channels` `{"selected": [...], "revision": n}` | Sets the selection. A revision older than the one held is ignored. Either way the reply carries the held `revision` and `selected`, with `"current": true` only when this request's revision is the one held. When the service is ahead, the app re-sends once above the held revision and otherwise adopts the held state (`PlatformSelectionSync.swift`). |
| `POST /platforms/{id}/sync` `{"records", "channels", "channels_complete", "diagnostics"}` | Native readers only. Answers `{"connected": false}` until the platform is turned on. |

Every GET is read only: it changes nothing, starts no request to a platform and
returns no message text. Anything with an effect is a native-only POST.

## Tools

- `view_chats(app, channel, query, period, day, count, unread)`
  - Category `chats_read`, treated as untrusted content.
  - `app` is optional. Without it, one call reads every connected app's picked chats
    and lists them together, newest last. Each line names its app and chat ("Slack DM
    with Jo Park", "WhatsApp group Family"). An app that can't be read now (syncing,
    no Full Disk Access) is said in a note, and the other apps still answer.
  - Ask's system prompt (`agent/loop.py`) tells the model to check `view_chats` too
    when the owner names no channel ("what did Jo say about the launch?"), and to
    say which app and chat an answer came from.
- `send_chat(app, to, text)`
  - Category `chats_send`: always confirmed, never grantable, and never a target
    of act-for-me.
  - The card shows the app, the adapter's full description of the bound chat
    (`describe_target`) and the text; the receipt names the same chat.
  - Before the card, `prepare_send_recipient` settles `to` on one chat with
    `resolve_target`. That chat's id travels in the host-only `resolved_to`, as
    it does for `send_message`, and `send` receives that id.
  - The chat must be one the owner picked. If it is gone or no longer picked
    when the owner taps Send, the result is a proven not-sent. The name is
    never matched again, so the message can't land in a different chat.
  - `resolve_target` must therefore return a picked chat's id.

Both tools stay hidden until a platform connects. Reading searches the picked
chats whenever a question could be answered there; sending goes to a chat app
only when the person names one. `send_chat` is offered only when
(`model_only.chat_send_allowed`):

- the owner's own current or previous prompt names WhatsApp, Slack or Discord; or
- the previous turn actually called `view_chats` or `send_chat` (the stored
  tool digest; it records tool names, not arguments, so it opens the gate for
  whichever app that turn used).

The previous answer's text never counts: an answer that mentions Slack does
not turn "text Sam I'm late" into a Slack send. The same rule applies on every
path that offers tools: `main.py` adds `send_chat` to the decision's forbidden
tools after the model-led, rules and planner decisions; the Ask path passes the
previous prompt and tools to `ask_forbidden_tools`; `stage_warm` applies it to
the staged prompt; and the retrievers' `gated_tool_allowed` admits `send_chat`
only when the current words name the app, even on a continuation
(`context_open`), so the planner menu is at most as wide. The confirm card
stays the safety net.

## Build switch

WhatsApp is off in every packaged build, previews included, unless the builder
turns it on.

**Why.** Under "Acceptable Use Of Our Services", WhatsApp's
[Terms of Service](https://www.whatsapp.com/legal/terms-of-service) bar
"auto-messaging" among impermissible communications, and they bar collecting
information about users, and reaching WhatsApp through automated means, in ways
WhatsApp has not authorised. Harbor's send opens WhatsApp's own link with the
text and presses Return in the WhatsApp app through Accessibility, one message
per approval; that most likely is auto-messaging. Harbor's read of WhatsApp's
local message store (read-only, Full Disk Access) is not expressly barred, but
it is not authorised either. So it cannot be shown that the connection keeps
within the terms, and WhatsApp is not in release builds. This is the project's
reading, not legal advice. A design that most likely complies (no store read;
fill the message through WhatsApp's click-to-chat link and leave Send to the
person) is possible later.

**Turning it on.** `harbor-build preview --with-whatsapp`, or
`harbor-build all --allow-dirty --with-whatsapp` on a tree with uncommitted
changes. Every other command refuses the flag with:

> --with-whatsapp is for preview builds only. A release build never includes
> WhatsApp, because WhatsApp's terms may not allow its automated sending.

`release`, `release-ad-hoc` and `notarize-dry-run` also refuse a candidate whose
build record does not say WhatsApp is off ("Release candidate must record
WhatsApp as off; rebuild without --with-whatsapp"). A builder who turns it on
does so against the reading above and at the risk of the WhatsApp account it is
used with.

**What the build records.** Every Mac bundle has all three, false unless the
flag was given, and structure validation checks that they agree:

- `Contents/Info.plist` › `HarborWhatsAppEnabled` (Boolean), read by the app
  (`BuildFeatures.whatsApp` in `app/Sources/HarborApp/BuildFeatures.swift`).
- `Contents/Resources/backend/service/build_features.json` › `"whatsapp"`
  (true or false), read by the service (`service/build_features.py`,
  `whatsapp_enabled()`). It sits inside the backend's own folder because the
  service reads it while it is being imported, and a packaged backend opens
  nothing else of the bundle then (the build's relocated smoke fails on any
  such read).
- `Contents/Resources/build-info.json` › `"whatsapp"` (true or false), the
  build's record, which the release checks read.

**How the service decides** (`service/build_features.py`):

- In a packaged build, WhatsApp is on only if `build_features.json` beside
  the service's modules has `"whatsapp": true` (a JSON true; `"true"` or `1` do not count). A missing or
  unreadable file, or a missing key, means off, and `HARBOR_WHATSAPP` is
  ignored. A packaged Linux build writes no such file, so it is off. If the
  layout cannot be probed (an error reading the folder), the build counts as
  packaged with an unreadable file, so off; only a folder too
  shallow to be a bundle counts as a source checkout.
- From a source checkout and in tests, WhatsApp is on unless the environment
  has `HARBOR_WHATSAPP=0`.
- The answer is read once, when `service.platforms.base` is first imported:
  `PLATFORM_IDS` and the tool schemas are fixed then, so a change needs a
  service restart.

**How the app decides** (`BuildFeatures.decideWhatsApp`): if the Info.plist has
`HarborWhatsAppEnabled`, its Boolean value decides (a value that is not a
Boolean means off). Without the key, WhatsApp is on only when the Info.plist
also has no `HarborSourceCommit`, which every pipeline bundle has; so a
`swift build` run keeps WhatsApp, as a source checkout does on the service side,
and a pipeline bundle without the key counts as off. The app never reads the
environment for it.

**What an off build does.**

- `PLATFORM_IDS` is `("slack", "discord")`. `GET /platforms` lists only those,
  every `/platforms/whatsapp/*` route answers 404 "No such app.", and sync
  status, the Brief and Day chat sources and auto-add leave WhatsApp out.
- `view_chats` and `send_chat` take only `slack` and `discord`. Every model- and
  person-facing list reads "Slack or Discord" (`chat_app_names()` in
  `service/platforms/base.py`); with the switch on, every string is
  byte-identical to before.
- **When someone asks to send on WhatsApp,** in the default local Ask (the
  model-led path, `service/agent/loop.py`) Harbor says "WhatsApp isn't part of
  this build of Harbor." and sends nothing through another app. The word
  "WhatsApp" no longer offers `send_chat` (`names_chat_app` matches only this
  build's apps). The system prompt's chat paragraph gains one sentence telling
  the model to say exactly that (`left_out_apps_note()`; empty with the switch
  on). `service/safety/intent_guard.py` refuses a send (`send_chat`,
  `send_message`, email, `schedule_send`) only when the request asks to send
  on WhatsApp: WhatsApp as the verb ("WhatsApp Sam ..."), after a word that
  belongs to the send ("message Sam on WhatsApp", "via", "over", "through",
  "in the family WhatsApp group"), or as the thing sent ("send Sam a
  WhatsApp"). It lets the send through when the request also names the app the
  send goes out on ("send it on Slack", "or text him"), when WhatsApp is only
  part of the message ("tell mom I'll call her on WhatsApp tonight", words
  after "saying" or a colon, quoted text), or when the call's own text, body,
  note or subject holds the word. Unclear cases are let through; the send then
  shows its confirm card naming the real app (Messages, Mail or Slack) and
  waits for a yes. A bare "yes" is read with the message before it. The tool
  result says nothing was sent, and the reply's final wording is the model's,
  steered by that result.
- **On other paths there is no stop.** The guard runs only on the model-led
  path. On another path (for example a cloud model without parity routing)
  WhatsApp is simply not offered, and any send still shows its confirm card
  naming the real app. `view_chats` answers that WhatsApp isn't part of this
  build when the model passes `whatsapp` as the app.
- **Known limit: reading.** In a build without WhatsApp, a question such as
  "what did Priya say on WhatsApp?" is answered from the model's instructions
  only (the one sentence above). If the model leaves the app out of
  `view_chats`, the read searches the Slack and Discord chats that are picked.
- The app never creates `WhatsAppReader` (no 60-second poll, no read of
  WhatsApp's store) and ignores a `send_whatsapp` event, so it never opens
  WhatsApp. Settings › Apps has no WhatsApp card, terms note or Full Disk Access
  row, because that page is drawn from `GET /platforms`.

**Data from an earlier build.** When an off build's service starts
(`registry.start_all`), `whatsapp.erase_left_over()` erases what a build with
WhatsApp kept: the flag and stored messages in `~/.moe/platforms/whatsapp`
and their temp files (then the folder, if empty), the `"whatsapp"` entry in
`~/.moe/platforms/selection.json` (Slack and Discord picks stay), the names
learned from it, and the chat quotes auto-add kept for dates it added from
WhatsApp chats. It prints one line to the service log: "[platforms] WhatsApp
isn't part of this build: erased Harbor's copy of its chats." It does so only
when it removed something or the selection still listed WhatsApp; a file
Harbor never wrote that keeps the folder is left alone, with no log line on
each start. As with
Disconnect & erase, chats in Harbor that quoted those messages, the "Learn from
my use" log and memory facts are not touched, and nothing in WhatsApp itself is.

## WhatsApp hooks in the app

These run only when `BuildFeatures.whatsApp` is true.

- `AppDelegate.startNativeSourceReaders` creates and starts `WhatsAppReader`.
- `sync_assistant_sources_now` with `"whatsapp"` calls `whatsAppReader?.sync()`.
- `OverlayModel` handles the `send_whatsapp` event, which is listed in
  `outboundActionTypes`, by calling `WhatsAppSender.send(actionId:to:text:name:)`.
  That call answers `POST /assistant/action_result` with what it saw (below).
- The WhatsApp adapter's `send` asks the app through
  `service.assistant.outbox.request("send_whatsapp", {"to", "text", "name"})`.
  `name` is the chat's name, matched on the open conversation's header.

### What counts as "not sent" from the app

`send_whatsapp` follows the same proof rules as `send_message` in
`service/assistant/outbox.py`. Once the event has reached the app, the app's own
claim that nothing went out proves nothing. A result such as
`{"ok": false, "status": "not_attempted", "dispatch_started": false}` is
reported as **unknown**. The rule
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

## WhatsApp

WhatsApp has no API for a person's own account, so Harbor reads the WhatsApp
Mac app's own store and sends through the app. Harbor itself makes no network
call for WhatsApp, but messages it reads go to a cloud model when one handles
the task (see the top of this page).

**This is unofficial access.** WhatsApp's
[terms](https://www.whatsapp.com/legal/terms-of-service) restrict automated
access, reverse engineering and automated messaging. Reading the private store
and pressing Return in the app may not be permitted, and WhatsApp could
restrict or ban the account. Every send still waits for the
owner's confirmed card. The owner decided on 2026-12-05 to leave WhatsApp out of
release builds (NEW-01, NEW-07 in
[docs/store/OWNER_CHECKLIST.md](store/OWNER_CHECKLIST.md)); see
[Build switch](#build-switch).

**Turning it on.** No token: `POST /platforms/whatsapp/connect` writes a flag
file (`~/.moe/platforms/whatsapp/enabled`, 0600). Disconnect & erase removes it.

**Reading** (`WhatsAppReader.swift`, Full Disk Access):

- Nothing is read until `GET /platforms` says WhatsApp is connected.
- The store is opened with `SQLITE_OPEN_READONLY`, like `chat.db`. It is not
  opened `immutable`, because the store runs in WAL mode and an immutable open
  would miss the newest messages.
- Every needed table and column is probed first. A store with a different
  layout is `unreadable`, and the reason names what is missing.
- Each read posts the chat list (ids, names, kinds, no text). It posts message
  text only for the chats you picked: the others are never queried.
- A failed read posts no chat list, so it can never wipe the selection.
- Failure kinds are the same as Messages': `full_disk_access`, `missing` (not
  installed or never signed in), `transient` (retried once) and `unreadable`.
- It checks every 60 s, but opens the database only when the store files or
  the selection changed, every 5 minutes otherwise, or when the service asks.
- Window: 90 days, 5,000 messages, 4,000 characters each.
- Diagnostics also carry `installed` and `accessibility`.

**Records.**

- `channel_id` is the chat's JID: `<number>@s.whatsapp.net`, `<id>@lid` or
  `<id>@g.us`. `message_id` is `wa-<Z_PK>`.
- A message without text becomes a marker such as `[photo]`. System notices,
  missed calls and group events are left out. Status updates and broadcast
  lists are not chats.
- Read state comes from the chat's unread count. 0 means all read. N means the
  newest N incoming messages are unread. A negative count leaves it unknown.

**Sending** (`WhatsAppSender.swift`, Accessibility):

- The adapter refuses before anything leaves Harbor (`not_sent`,
  `dispatch_started=False`) when:
  - the chat isn't picked;
  - the chat is a group, since WhatsApp's link can't open one exact group;
  - the chat has no number (`@lid`);
  - the text is empty or over 4,000 characters;
  - the last read says WhatsApp is missing, its store can't be read, or Full
    Disk Access is off;
  - the app reported no Accessibility.
- When none of those applies, the app reads the store's newest row. A store it
  can't read opens nothing (`check: "store_unreadable"`), since no row could
  ever confirm the send. Otherwise it opens
  `whatsapp://send?phone=<digits>&text=<text>` in WhatsApp itself.
- It presses Return only after it has seen, through Accessibility, a WhatsApp
  text field holding exactly the text, with WhatsApp frontmost, that field
  focused, no field holding that text before the link, and the open
  conversation's header naming the bound chat (its name, or exactly its
  number: `WhatsAppSender.headerMatches`). A header it can't read, or one that
  names another chat, presses nothing.
- The header is identified, not guessed from a band of text
  (`WhatsAppSender.headerTexts`, pure and covered by the Swift regression):
  - the message list is the outermost list-like element (scroll area, list,
    table, outline, web area, collection, grid) over the compose field's column
    that ends at or above the compose field;
  - header candidates are static text, headings and buttons in that column,
    inside the window, entirely above the message list, and never inside any
    list-like element;
  - only the topmost line of those is read.
  - No message list, or no candidate, means no header: nothing is pressed. So a
    message bubble, which sits inside the list, can never satisfy the check.
- One hard deadline: the whole send ends within 30 s, well under the outbox's
  45 s, and Return is never pressed after 22 s (`WhatsAppSender.Deadline`).
- Just before Return it records the newest row and the time; it then waits
  (up to 10 s, cut to the deadline) for an outgoing row with that text, newer
  than that row and than the press, in ANY chat. A row in another chat is
  provisional: it keeps looking for the target chat's row until the window
  ends (`WhatsAppStore.settle`). It answers with one of these:
  - `delivery: "sent"`: the row is in this chat. WhatsApp accepted it; it may
    still be queued offline, so `send_chat` says exactly that and never
    records a confirmed delivery;
  - `delivery: "wrong_chat"` with `wrong_chat` and `wrong_chat_name`: at the
    end of the window a matching new row exists in another chat and none in
    this one. `send_chat` says plainly it went to the wrong chat,
    naming it, so the owner can delete it there;
  - `delivery: "handed_over"`: the text was in WhatsApp, but no row appeared
    (or Return wasn't pressed because a check failed);
  - `delivery: "uncertain"` (reported as unknown): the text never appeared,
    and nothing was pressed.
- `delivered` is never claimed, because WhatsApp's status numbers are not
  known for certain.
- The app repeats the adapter's checks as `refusal: "checked_before_send"`
  with a `check` code and no `status`. As the section above says, the outbox
  treats these as unknown on purpose.

**Assumed, not verified on a real install.** WhatsApp wasn't installed where
this was built. The following comes from public forensic write-ups of the Mac
and iOS store (both Core Data `ChatStorage.sqlite`):

- The path `~/Library/Group Containers/group.net.whatsapp.WhatsApp.shared/ChatStorage.sqlite`.
- The tables `ZWACHATSESSION` (`Z_PK`, `ZCONTACTJID`, `ZPARTNERNAME`,
  `ZSESSIONTYPE` 0 = one-to-one and 1 = group, `ZUNREADCOUNT`,
  `ZLASTMESSAGEDATE`), `ZWAMESSAGE` (`ZCHATSESSION`, `ZISFROMME`,
  `ZMESSAGEDATE`, `ZTEXT`, `ZMESSAGETYPE`, `ZFROMJID`, `ZGROUPMEMBER`,
  `ZGROUPEVENTTYPE`, `ZMESSAGESTATUS`), `ZWAGROUPMEMBER` and
  `ZWAPROFILEPUSHNAME`.
- Dates in seconds since 2001.
- The media type numbers.
- That the app handles the `whatsapp://send` link this way.
- That its compose field shows its text to Accessibility and sends on Return.
- That the conversation header sits at the top of the conversation pane, over
  the compose field's column and above the message list, as static text, a
  heading or a button holding the chat's name or number, and that the message
  list is exposed as a list-like element (scroll area, list, table, outline,
  web area, collection or grid). If WhatsApp lays it out otherwise, nothing is
  ever pressed.
- That a row in the store means WhatsApp took the message. It may still be
  queued, waiting for the network.

Check all of these on a real install before shipping.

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
  about once a minute. An adapter that never calls it leaves the asker to ask again. Each one
  is checked again as it is handed out (the feature, the app, the question type and the person
  still allowed); one that no longer is is dropped.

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

Nobody, until the owner allows them. A person is the platform's user id in one scope: the
Slack workspace (`slack|T…|U…`), the Discord server (`discord|G…|…`), or `dm` for a Discord
direct message to the bot (`discord|dm|…`). A direct message carries no server, so it needs its
own approval: allowing someone in a server doesn't allow their DMs. The display name is never an
identity; the owner sees it only in quotes after the user id and the workspace or server (its
name when Harbor knows it, else its id).

Someone not allowed yet gets exactly one reply, privately, the first time:

> I'm an automated assistant. I can only answer people my owner has allowed.

It is the same whatever they asked, whatever is switched on, in quiet hours or not, and whether
or not the owner was asked; it names nobody. Then silence until the owner allows them. If their
question was a recognised one, the owner gets a row in Settings › Apps with Once, Always and
Never (one per person a day, 10 a day per workspace or server and 30 a day in all, kept in
`state.json` so a restart doesn't refill them) and a notification (5 an hour; past that, one
summary notification an hour).

Only first contacts use the shared budget: someone already told, or already waiting for the
owner, gets silence without touching it. First contacts are limited to 20 an hour per workspace
or server and 60 an hour in all, so throwaway accounts in one server can't silence another.
A newcomer past those limits isn't told yet (they are on a later first contact) but their
question is still recorded for the owner under the daily caps above.

**People blocked in advance** get exactly the same first contact: the one sentence if they were
never told, then silence, and never a row for the owner. We chose this over silence so that
blocking someone can't be detected by comparing them with a throwaway account (on Discord, `/ask`
would otherwise show a deleted placeholder for one and an edited one for the other). What an
outsider can learn is only whether the bot is on for that app: off (or a damaged record, or a
spent first-contact budget) is silence for everyone. Always answers the waiting question through
`drain()` if it is still current. Once is used up by the first question handled after it, of any
type (the waiting one, if it was still current). Never blocks them: nothing is answered or
delivered to them again, and whatever was waiting for them is dropped. The owner can also add,
ignore and remove people by id in the card; ignoring or removing drops their waiting questions,
meeting requests, "tell me when free" and queued replies. Turning the feature, an app or a type
off drops what was waiting for it.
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
| Free at a time | on (with free times) | "Is 2pm Friday ok for Sam?" · "Sam free for lunch?" → "Sam is free on Friday, Dec 11 at 2:00 PM (EST)." · "Sam is busy today at 12:00 PM (EST)." · "Sam doesn't work today at 7:00 PM (EST)." "Does Sam have 30 minutes today?", "Can we meet tomorrow?", "What does Sam's Thursday look like?" get that day's free times; "Got a minute?" is free now. |
| Ask for a meeting | **off** | "I've asked Sam about 30 minutes tomorrow at 12:00 PM (EST). I'll let you know." then "Sam accepted: …" or "Sam can't make …". Without a time: "Sam is free tomorrow at 12:00 PM (EST). To ask for it, say “book 30 minutes tomorrow at 12:00 PM”." or "Say a day and a time, for example “book 30 minutes on Friday at 2 PM”." Past the caps: "You can't ask Sam for more meetings right now." |
| Cancel or move a meeting they booked | **off** | First "To cancel your meeting with Sam tomorrow at 12:15 PM, reply “yes cancel” within 5 minutes." then, only on exactly "yes cancel" from the same asker within 5 minutes, "I've cancelled your meeting with Sam tomorrow at 12:15 PM." Moving: "I've asked Sam to move your meeting to …" (owner approves), or, for someone who books without asking, "To move your meeting with Sam to Friday, Dec 11 at 4:00 PM (EST), reply “yes move” within 5 minutes." then "Moved: …". Any other next message drops the offer. |
| Booking mentioned, not in the form | with meetings | "To book, say: book 30 minutes Thursday at 2pm. To cancel or move a meeting you booked, say: cancel my meeting, or: move my meeting to Friday at 2pm." Nothing is done. |
| Help | always | "I'm Harbor, Sam's automated assistant. I can help with … I only share free or busy times, never what's on Sam's calendar." |
| Anything else | | "I'm Harbor, Sam's automated assistant. I can only help with …" |

The first reply to someone not allowed, the help reply and the fallback reply say that Harbor is an
automated assistant, so nobody takes it for the owner (see `docs/ai-act.md`).

Every template is in `service/delegate/kinds.py`. `kinds.fill()` accepts only times, days,
durations, the zone abbreviation, the fixed level words, the horizon and the help list, built
by code. No model writes reply text.

### The boundary, in code

- **Reading the calendar.** `service/delegate/freebusy.py` is the only module of the delegate that
  reads the calendar. Its query selects the start, end and all-day flag of active Calendar
  events, and `busy_intervals()` returns `(start, end)` numbers. A test fails if any other
  delegate module imports the calendar store. All-day events never count as busy (Harbor's copy
  of the calendar doesn't know whether one is marked busy); the owner uses "Away today". The
  calendar is "I can't check", never "free", when Harbor hasn't read it, when the last complete
  read is more than 10 minutes old, or when the time asked about is outside the days that read
  covered. Those facts come from `scheduler.calendar_sync_facts()`, which reads five numbers and
  flags in place (available, last read, coverage start and end, complete) and copies nothing else;
  the delegate caches them for 5 seconds. Day blocks Harbor wrote to the calendar are busy: they are read from their record
  (`harbor_events`), keeping only the start and end while parsing. Day plans that were not added
  to the calendar are not seen and don't count as busy. The delegate's own bookings and waiting
  meeting requests count as busy too.
- **Free time** is reported only inside working hours (`service/user_hours.py`), never before
  now and never past the horizon ("I can only help with the next two weeks."). Days are built in
  the owner's zone, so daylight-saving days get their real hours.
- **Outsider text** is read only by `service/delegate/parse.py`: patterns and date arithmetic
  give a type and slots (day, week, time, duration). Text asking what, who or where, for a list or
  details, or talking to the bot about its rules is refused with the fixed line whatever else it
  says. Only a note keeps the asker's words. If no pattern fits and the owner turned on
  "Understand other wording" (off by default), an approved asker's text may go to
  `model_fallback.py`: the `fast` role, only when it is Harbor-managed on this Mac's loopback,
  already loaded, no cloud-only profile is set and no Ask turn is running. The call is cancelled
  after 3 seconds or as soon as an Ask turn starts. The prompt is a fixed
  instruction plus the text; the answer must match the JSON schema in `parse.from_model` (read-only
  types only) or it is dropped. Unknown askers never reach the model.
- **Booking rules (strict by construction).** A message books, cancels or moves only when all
  of these hold, in `parse.acting()`:
  1. there is no question mark anywhere, and it is one clause: no sentence break (`.` `!` `;` `:`,
     a new line), no comma, "and", "but", "then" or "also" after the opening word;
  2. no retraction, hedge or negation word anywhere: jk, kidding, nah, nope, forget it, never mind,
     keep it, wait, actually, maybe, perhaps, or, unless, if, whether, not sure, lol, should,
     might, don't, not, no, never, without and the like;
  3. it is exactly an opening ("please", "ok", "can you", "could we", "I'd like to", "let's"…),
     the verb (book, schedule, set up, arrange, put in, pencil in, block; cancel, call off; move,
     reschedule, push, shift), what to book ("30 minutes", "a call", "an hour", "a quick sync") or
     "my/our/the meeting", and then only day words, time words, "for <duration>", "with <one or
     two words>", "please"/"thanks" (and "to" for a move), with at most one day and one time.
     Anything left over ("is over", "for my book club", "about the plan"), or two days or two
     times ("tomorrow friday", "at 3pm at 4pm"), means it is not a request.
  The day and the time come from that same clause. A message that mentions booking, cancelling
  or moving but fails any test gets the fixed "To book, say: …" reply and nothing happens.
  A request also needs a time: with a day but no time the bot proposes a free time back; with
  neither it asks for a day and a time. Nothing is booked at "now". Auto-accept uses exactly the
  same bar; without auto-accept a clear request goes to the owner. Cancel and move never act from
  one message: the bot says what it would cancel or move (its time only) and acts only on the
  same asker's exact "yes cancel" / "yes move" within 5 minutes (also for auto-accept people);
  any other message drops the offer, and switching the type off or blocking the person drops it.
  Per person: at most 2 meetings waiting, held or booked ahead and 2 new a day; in all: at most
  10 waiting and 10 new a day (counted in `state.json`). One lock covers the free-time check and
  the saved request or slot hold; the native calendar call (up to 45 s) runs after the lock is
  released, with the slot held (busy for everyone else, for at most 2 minutes, so a hold left by
  a crash stops counting on its own) until it succeeds or fails, so the
  owner's Approve never waits behind an automatic booking.
- **Changes.** A meeting is created through Harbor's verified calendar path
  (`attention_calendar.create_calendar`) only after Approve in Settings › Apps, or for a person the
  owner let book without asking, inside the owner's free working hours. The event title is fixed
  words, the app and the asker's user id ("Meeting via Slack (user U100)"); no display name or
  asker text goes into the event. Cancel and move work only
  on events in the delegate's own record of what it booked for that same asker, and the app
  checks the event's id, title and start before changing it. The owner is told of each.
- **Limits.** Per asker, 8 answers per 10 minutes, then one "Please try again in a few minutes."
  and silence; 120 answers an hour in all. People not allowed yet have their own budget (3 per
  10 minutes each; first contacts 20 an hour per workspace or server and 60 in all) and never
  use the allowed people's. New people asking the owner: see "Who may ask". The same question within two minutes
  is answered from the same computation.
- **Record.** `~/.moe/delegate/` (0600, inside the vault): `settings.json`, `state.json` (people,
  waiting questions and requests, bookings, notes, "tell me when free", later replies) and
  `log.json` (the last 300 questions, each kept for 30 days: when, app, user id and name, type,
  what was shared or why not; the asker's text only for a note). People, allowed or blocked, stay
  until the owner removes them (at most 500). Waiting rows expire: questions to the owner after 7
  days (50 at most), meeting requests when their time comes (20 at most), notes after 30 days
  (100 at most), queued replies after 2 days, bookings a day after they start. If `state.json`
  can't be read, the delegate fails closed: it answers and delivers nothing, writes nothing over
  the file, and the card shows the problem with Start over, which moves the damaged file aside
  (`state.damaged-<time>.json`) and starts an empty list. Settings › Apps shows the last 20 with Clear all. Each
  question also writes a `delegate` line (app, type, outcome) to `audit.jsonl`.

### HTTP API (native-only, as `/settings/advanced`)

Every route, `GET /delegate` included, needs the app's own request: no `Origin` header, no
browser `Sec-Fetch-*` headers and `Content-Type: application/json`, so a web page can neither
read the names, notes and log nor change anything. `GET /delegate` only reads. Workspace and
server names shown to the owner go through `service.platforms.names.clean_name`.

| Call | Does |
| --- | --- |
| `GET /delegate` | Settings, people, waiting questions and requests, notes, Recent questions |
| `POST /delegate/settings` | `enabled`, `platforms`, `kinds`, `owner_name`, `horizon_days`, `model_fallback`, `away_today` |
| `POST /delegate/people` | `{"action": "add"\|"block", "platform", "workspace_id", "asker_id", "name"}` or `{"action": "remove"\|"auto_accept", "key", "on"}` |
| `POST /delegate/asks/{id}` | `{"decision": "once"\|"always"\|"never"}` |
| `POST /delegate/requests/{id}` | `{"decision": "approve"\|"decline"}` |
| `POST /delegate/notes/clear`, `POST /delegate/log/clear` | Clear one note (`{"id"}`) or all; clear the log |
| `POST /delegate/state/reset` | Only when `state.json` is damaged (`state_problem` in `GET`): keep it aside and start empty |

The owner's notifications reuse the `urgent_notice` event ("Needs your attention"), which quiet
hours already hold; the card in Settings › Apps (`NotchAppsDelegateSlot.swift`,
`DelegateModel.swift`) is where the owner answers.

## Discord

Harbor connects the owner's own Discord **bot**. It never uses a person's own
account token (a "self-bot"): Discord's terms forbid that. So:

- Harbor sees the server channels the bot can see. It does not see the owner's
  personal DMs or group DMs.
- Everything Harbor sends is posted **by the bot**, not as the owner. The
  confirm card's recipient says so, for example
  `Discord channel #general in Garden Club, posted as the bot Helper Bot, not as you`.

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

The bot is your own Discord application, so you are its developer under
Discord's [Developer Terms of Service](https://discord.com/developers/docs/policies-and-agreements/developer-terms-of-service)
and [Developer Policy](https://discord.com/developers/docs/policies-and-agreements/developer-policy).
Among other things they expect you to tell the people whose messages the bot
reads what it does with them and how to ask for removal. Tell each server's
members that the bot reads the channels you picked, keeps their messages on
your Mac for up to 90 days, and that they can ask you to remove them
(deselecting the channel removes the messages Harbor kept from it; the top of
this page lists the copies that stay elsewhere).

1. Open the [Discord Developer Portal](https://discord.com/developers/applications)
   and create an application. It needs no Interactions Endpoint URL, because
   Harbor receives interactions over the Gateway.
2. On the application's **Bot** page, turn **Public Bot** off and leave
   **Requires OAuth2 Code Grant** off, so only you can add the bot to a server
   (with Public Bot on, anyone who has the application id can add it to their
   own server and use up the bot's shared limits). Turn on **Message Content
   Intent** under Privileged Gateway Intents and save. A bot in fewer than 100
   servers needs only the toggle. The other privileged intents (Presence,
   Server Members) are not needed.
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
  - Connect does no channel discovery, so it fits the 30 s start-up reconnect.
    It registers the `/ask` slash command in the background if it is missing
    (create or overwrite by name, never a bulk overwrite).
- **Channels**: text and announcement channels, plus active threads, listed
  per server (`group_id`/`group_label`). A channel is listed only if the bot
  has View Channels and Read Message History there. The permissions are
  computed from roles and overwrites the way Discord documents it.
  - Labels are `#general` and `#general › plans`. The server is the
    channel's `group_label`, and the shared describe code adds
    `in Garden Club` once.
  - Every name goes through `names.clean_name`: channel names up to 60
    characters, thread and parent names up to 45 each (so a label fits
    `LABEL_LIMIT`), and server names up to 80.
  - Every display name resolved (senders, mentioned people, people who ask
    the bot) goes to `names.register` for cloud masking.
  - `list_channels` returns a `base.Discovery`. `complete_groups` names the
    servers read in full: details, member, channels and active threads.
    - A server that fails (a 403, 404 or 5xx, a timeout, a rate limit, or an
      unreadable answer) or lies past the 100-server scan is left out of
      `complete_groups`, so nothing there is retired. Healthy servers still
      refresh.
    - A failing server list, or a rejected token, changes nothing.
    - A server the bot has left, seen in a complete listing, keeps its picked
      channels and their messages, marked not found, and nothing is sent to
      them.
    - A picked channel missing from its server's listing is looked up
      (`GET /channels/{id}`). A thread Discord archived because it went quiet
      is left out of the active list but still exists, so it stays listed,
      not marked not found. Harbor doesn't post to an archived thread, and
      the refusal says it is archived. Only a 403 or 404 counts as gone; any
      other failure leaves that server out of `complete_groups`.
- **Reading**: Gateway intents `GUILDS | GUILD_MESSAGES | DIRECT_MESSAGES |
  MESSAGE_CONTENT`. Only messages in picked channels are stored, and only
  picked channels' history is fetched.
  - Backfill (50 messages, or everything after the newest held message)
    runs after every new session: at connect, and when a session could not
    be resumed. A resumed session is replayed by Discord, so it needs no
    backfill. It also runs when channels are picked while connected
    (`on_selection_changed`). One runs at a time; a request during a running
    one asks for one more pass after it.
    - Each pass reads every picked channel, however many were picked (a
      server's "All" picks them all at once). Channels picked while
      connected are read first.
    - After a gap it reads forward 100 messages at a time, up to 5 pages. A
      longer gap also gets the newest 50, so what is missing then lies in
      the middle, never at the end.
    - A channel whose history request fails (a 5xx, a timeout, a long rate
      limit) is skipped and the others are still read. The Gateway is live,
      so Discord stays readable, and the status says some recent history
      couldn't be fetched. Only a rejected token stops the backfill.
  - Edits replace the held text, and deletes remove the message.
  - Other bots, webhooks and system messages (joins, pins, boosts) are noise.
    The bot's own posts are kept and labelled "(your bot)". A post that
    `send_chat` made for the owner is stored as the owner's
    (`direction="out"`); the bot's answers to people who ask it are not.
- **Connection**: The token goes only to a checked Gateway URL: `wss://`, a
  `discord.gg` or `discord.com` host, port 443, no credentials, path or
  query. An unchecked URL from `GET /gateway/bot` is replaced by
  `wss://gateway.discord.gg`. An unchecked `resume_gateway_url` is not
  used, and the next connection identifies afresh on the default Gateway.
  The first heartbeat is jittered. A missing ACK closes the
  connection (not with 1000) and resumes. Op 7 resumes. Op 9 `false`
  identifies again after a short random wait.
  - Close codes 4004, 4010–4014 stop for good with a clear status (4004: token;
    4014: Message Content intent). Other closes reconnect with backoff from 1 to
    60 s.
  - Disconnect and shutdown close with 1000.
  - The connection is idle between events, with a heartbeat roughly every 41 s.
    Harbor's save-power setting caps GPU use only, so it does not apply here.
- **Card and receipt**: `describe_target` returns
  `names.describe_channel(..., posts_as="the bot <name>")`, for example
  `Discord channel #general in Garden Club, posted as the bot Helper Bot,
  not as you`.
- **Sending** (`send_chat`) goes only to a picked channel id that
  `resolve_target` returned. A name is resolved to exactly one picked channel
  (`general`, `#general in Garden Club`, a thread's own name), or Harbor refuses
  and lists the matches.
  - Every post sets `allowed_mentions` to `{"parse": []}`: no @everyone,
    @here, role or user pings. A `<@id>` in the text doesn't ping, because
    the card shows it raw, not as a resolved name.
  - `sent` with a `https://discord.com/channels/...` link when Discord returns
    the message.
  - `not_sent` with `dispatch_started=False` when nothing left the Mac: not
    picked, too long (over 2,000 characters), the bot isn't allowed to post,
    no connection, or a rate limit too long to wait.
  - Before posting to a channel not discovered in this launch (just after a
    restart), Harbor looks up that one channel's permissions. If the lookup
    fails, Harbor refuses with `dispatch_started=False` and posts nothing.
  - Discord's own readable 4xx answer to the send (403, 404, 400, or a final
    429 after the retries) is `not_sent` with `refused_by_platform=True`.
  - A timeout, a dropped connection, a 5xx or an unreadable answer after the
    request left is `unknown`.
  - A 429 waits `retry_after` and tries again (Discord did not act on it). The
    only retries are after 429s, so a later refusal never follows an attempt
    with an unknown outcome.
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
  - **Later replies**: while the listener runs, the bot calls
    `delegate.drain("discord")` about once a minute. It sends each item as a
    DM to that asker only (`POST /users/@me/channels`, then the message),
    never in a server channel. An item that can't be delivered (for example,
    the person blocks DMs) is dropped silently. Nothing is drained while the
    bot is disconnected.
- **Privacy**: The token is held in memory only while connected. It is never
  logged, returned or chained into an error. Message text is never logged.
  - An interaction's token sits in the callback and follow-up URL paths
    (`/interactions/{id}/{token}/…`, `/webhooks/{app}/{token}/…`).
    `discord_rest.redact_path` is the one place a path is shown, and
    rate-limit bucket keys use a hash of the token.
  - Log lines: `service/platforms/log_redaction.py` wraps Python's log record
    factory, chaining to whichever factory was there. It is installed when the
    `service.platforms` package is imported, which the service does at start,
    so a Slack-only session is covered too. It rewrites every record made by
    `httpx`, `httpcore` or any child of either (`httpcore.connection`,
    `httpcore.http11`, `httpcore.http2`, …); it works on the record because a
    filter on a parent logger never sees a child logger's records. Scrubbed:
    - the token in an interaction or webhook URL path (`[token]`);
    - the whole value of an `Authorization` or `Proxy-Authorization` header,
      in any written form, including a header dump at TRACE;
    - `Bot <token>` and `Bearer <token>` wherever they appear;
    - query-string secrets: `token`, `*_token`, `ticket` (Slack Socket Mode),
      `*secret`, `*key`, `code`, `sig`, `signature`, `password`;
    - every shape `service/safety/redaction.py` knows, among them Slack
      `xox?-` and `xapp-` tokens and Discord bot tokens.

    The message and its arguments are joined and scrubbed as one line. A
    traceback is formatted at that moment into `exc_text`, scrubbed, and that
    text is what a standard formatter writes; `stack_info` is scrubbed too. A
    record that cannot be checked is replaced by a fixed "withheld" line.
    Limits: only those two libraries' loggers are covered; `record.exc_info`
    still refers to the exception object, so a handler that formats
    tracebacks its own way bypasses this; a secret in a shape not listed
    above is not recognised; and code that later sets its own record factory
    must chain to the existing one.
  - A failed request raises a fixed-text `DiscordError` built outside the
    `except` block, so not even `__context__` refers to httpx's request (its
    URL and Authorization header). Slack's client (`slack_api`) does the same.

## Slack

`service/platforms/slack.py` (with `slack_api.py` for the Web API calls and
`slack_events.py` for message shapes and the flood guard). Everything runs on
the Mac: HTTPS to `slack.com/api` and, with an app-level token, one outbound
Socket Mode websocket. There is no inbound port, relay or Slack SDK.

### Owner setup

Before you start: many workspaces let only an admin approve or install apps,
and the user token below can read every conversation you can see (Harbor keeps
only the chats you pick). Get your
workspace admin's permission first. In a work workspace your employer's rules
on copying work messages and using AI tools apply. The app you create is
covered by Slack's [API Terms of Service](https://slack.com/terms-of-service/api).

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
   - Under **Bot Token Scopes**, add `app_mentions:read`, `chat:write`,
     `im:history` and `im:write`. `im:write` lets the bot open a DM for an
     answer that comes later.
   - Under **Subscribe to bot events**, add `app_mention` and `message.im`.
   - Under **App Home**, turn on the Messages tab and allow people to send
     messages to the app.
   - Reinstall the app, paste the **Bot User OAuth Token** (`xoxb-`), and
     invite the bot to the channels where people may @mention it.
7. Reinstall the app every time you change scopes or events. If a scope is
   missing, Settings › Apps names it.

### Behaviour

- **Connect** checks each token with `auth.test`, and nothing else: at most
  two calls of 10 seconds each, with no retry, so it fits the 30-second budget
  at service start. Chat listing and name lookups happen later, in Settings'
  refresh and in the listener.
  - The account label is the workspace and your user name.
  - Missing scopes are read from Slack's `x-oauth-scopes` header, or from a
    later `missing_scope` error, and named in the status.
  - A bad, revoked or expired token gets a plain sentence. The token itself is
    never shown.
  - The bot token must belong to the same workspace, or it is ignored.
- **Chats** come from `users.conversations`, one type at a time and paginated:
  public and private channels, group DMs and DMs.
  - Labels are bare names, cleaned with `names.clean_name`: `#general`,
    `ana, ben` for a group DM, and `Sam Rivera` for a DM.
  - The kind comes from `Channel.kind` and the workspace from `group_label`.
    `describe_target` builds the card and receipt line with
    `names.describe_channel`, e.g. "Slack direct message with Sam Rivera in
    Example Team". A person called `#general` still reads as a direct message.
  - A request that matches both a picked channel and a picked person (`#general`)
    is refused as ambiguous.
  - Every name resolved through `users.info` is handed to
    `names.register("slack", …)` for cloud masking. That covers DM partners,
    message senders, and people `<@…>`-mentioned in a picked chat.
  - A DM's name takes one `users.info` call. In one listing those calls stop
    after 25 seconds (the notch waits 60 for the whole listing), and a 429
    there is not waited out. A DM left unnamed shows the person's id until
    the next refresh; names already found are kept.
  - Archived chats and deleted users are left out.
  - `list_channels` returns a `Discovery`.
    - It is `complete`, with the workspace in `complete_groups`, only when
      every conversation type was listed in full.
    - A type skipped for a missing scope (which is named in the status), any
      other listing error, more pages than Harbor reads, or the cut at
      `selection.MAX_CHANNELS` makes it partial, so nothing is retired.
    - A token error keeps the old list.
    - A picked chat that a complete listing no longer shows is kept by
      `selection` and marked not found, and `send_chat` refuses it.
  - Past `selection.MAX_CHANNELS` (2,000), every picked chat is kept and the
    rest are cut. The status says how many aren't shown.
  - The owner: the listener resolves the owner's own Slack names in the
    background. `adapter.owner_user_id()` and `adapter.owner_names()` give the
    real name first, then the display name and the handle; the list is `[]`
    until resolved.
    - An incoming `<@owner>` is stored as `@<real name>`.
    - The owner's own messages are stored with `direction="out"`,
      `sender_id` set to the owner's Slack id, and `sender_name` set to "You".
- **Reading** never fetches a chat that isn't picked. Every history call and
  every store write checks `selection.is_selected` first.
  - With an app token, events arrive over Socket Mode. Each envelope is
    acknowledged before any work is done.
  - Each `hello`, on the first connect and after every reconnect, is followed
    by a backfill of the picked chats. It covers 2 days or the time since the
    last read, up to 100 messages a chat, plus the new replies in up to 5
    threads.
  - Chats picked while the listener runs are read at once the same way
    (`on_selection_changed`), not at the next `hello` or poll.
  - Only one read of the picked chats runs at a time. A `hello` during a
    backfill asks for one more pass afterwards, not a second one alongside.
  - History reads (`conversations.history` and `conversations.replies`) are
    capped at 1,200 an hour across all chats. Past that, reading waits for the
    next cycle.
  - A connection counts as good once it has stayed up for 2 minutes after
    `hello`. Only then does a `disconnect` from Slack reconnect at once and a
    drop reset the backoff.
  - A connection that is refused, or drops sooner, counts as a failure.
    Failures reconnect with jittered exponential backoff, up to 5 minutes.
  - After 3 failed connects, or if the app token is refused, Harbor polls
    instead and tries Socket Mode again every 15 minutes.
  - Polling reads the picked chats every 2 minutes, or every 10 minutes on
    battery or while you're away. Those are only known while Save power is on.
  - A read asks only for messages newer than the last one. Every 10 minutes
    (and at the first read) it reads the chat's whole 2-day window again, the
    newest 100 top-level messages: `conversations.history` holds no replies,
    so that is how a new reply in an older thread, or an edit of an older
    message, is found. That pass looks for replies and edits made since the
    previous whole-window read began, not only since the newest message, so
    one that landed before a newer message was polled is still found. A
    thread left out by the 5-thread limit is read by a later pass. A chat
    unpicked and picked again (unpicking erased its messages) is read afresh
    over its whole window.
  - A picked chat Slack refuses to read (one you left, or that was archived
    or deleted, or a missing scope) is skipped and named in the status. The
    other chats are still read, and Slack becomes ready. A rate limit holds
    readiness back until a pass gets through.
  - With Socket Mode up, a timeout or 5xx on one chat's history skips only
    that chat. The others are still read, Slack stays ready, and the status
    says some recent history couldn't be fetched. While polling, or when no
    chat could be read at all, Slack is shown as unreachable.
  - Thread replies count as messages in their channel. Edits replace the
    stored text. Deletes that arrive over Socket Mode remove the message
    (`store.remove`). Polling can't see a delete, so a message deleted while
    Harbor polls stays held.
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
  - A timeout, a dropped connection, a 5xx, or an answer that isn't Slack's
    own readable JSON is `unknown`.
  - Only Slack error codes that prove nothing was posted count as a refusal:
    - `channel_not_found`, `not_in_channel`, `is_archived`, `msg_too_long`,
      `no_text`;
    - `restricted_action` and its `restricted_action_*` variants;
    - `missing_scope`;
    - the token errors: `invalid_auth`, `not_authed`, `account_inactive`,
      `token_revoked`, `token_expired`;
    - `ratelimited`, or a 429 to this send.
  - A refusal is `not_sent` with `refused_by_platform=True` and the code in the
    reason. Sends are never retried, so no earlier attempt can be unknown.
  - Every other `ok: false` is `unknown`, because Slack says it may have
    posted. That includes `fatal_error`, `internal_error`, `request_timeout`,
    `service_unavailable` and codes Harbor doesn't know.
  - Outbound text posts as the card showed it and can't ping a whole channel
    or group. Everything Harbor posts, both your sends and the bot's replies,
    has `&`, `<` and `>` escaped as Slack requires
    (`slack_events.escape_outbound`), so `<!here>`, `<!channel>`,
    `<!everyone>`, `<!subteam^…>`, a link with its own label
    (`<https://…|…>`), a channel link, a date and an entity such as `&lt;`
    post as plain text. It is sent with `parse: "none"` and
    `link_names: false`. Mentions of one person (`<@U…>`) are left as typed.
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
  - `handle()` returns `None` while the delegate is off, and then nothing is
    posted.
  - **Later answers.** While the listener runs with a bot token,
    `service.delegate.drain("slack")` is called about once a minute.
    - Each `Delivery` is sent as a DM from the bot to `asker_id`: it opens the
      DM with `conversations.open`, which needs `im:write`, then posts with
      `chat.postMessage`.
    - It is never posted in the channel where the question was asked.
    - An item is dropped silently if it is for another workspace, for the bot
      or the owner, or empty. It is also dropped when the DM can't be opened
      or posted, or when `im:write` or `chat:write` is missing. Settings ›
      Apps names the missing scope.
    - Nothing is drained while Slack is disconnected or has no bot.
- **Rate limits for history** (checked 2026-12):
  - Slack's May 2025 limit of 1 request a minute and 15 messages applies to
    `conversations.history` and `conversations.replies` in commercially
    distributed apps outside the Marketplace.
  - Slack says internal, customer-built apps aren't affected. The owner's own
    single-workspace app is one, so it keeps Tier 3 (about 50 a minute).
  - The 429 handling covers the case where it doesn't.

## Brief, Day and Needs you

`service/assistant/chat_attention.py` reads the picked chats for the surfaces that
show texts unasked. A chat app counts only while it is connected, has picked
chats and was read in this launch; it is never a daily source, so the Brief
never waits for it.

- A DM is listed when a text would be: an importance reason or a direct
  question, never noise such as sign-in codes or promotions.
- A group or channel message is listed only when it @mentions the owner by name
  (not `@here`, `@channel` or `@everyone`) or replies in a Slack thread the owner
  started or wrote in.
- A WhatsApp group adds nothing yet. WhatsApp stores a mention as the person's
  number or WhatsApp id (`@15550100999`), not a name, and Harbor doesn't know the
  owner's own, so it can't tell a mention of the owner from anyone else's.
  WhatsApp DMs are listed as above.
- It is gone once the owner writes in that chat afterwards, or after a week.
  On Discord Harbor can't tell which account is the owner's (it has only a bot
  token), so there only a reply the owner sent through Harbor (`send_chat`)
  counts.
- Bodies go through `filter_summary_message_rows`, so redaction matches texts.
- The Brief labels each one with its app and chat ("Slack · #design"). Needs you
  shows "a Slack message from Jo" with a button that opens the chat. Only a
  Slack message link (`/archives/<channel>/p<ts>`), a Discord message link
  (`/channels/<server>/<channel>/<message>`) or a `whatsapp://` link is ever
  offered. Swift (`NeedsYouRow.safeChatLink`, `NotchDay.chatLinkPattern`) and
  Python (`chat_attention.safe_url`) use the same pattern and the same
  600-character bound; `tests/test_platforms.py` checks the patterns are equal
  and runs the Swift corpus (`tests/NotchDayChecks.swift`) through Python.
- The Brief reads the chat apps once per render: `_generate_brief` reads them
  once and the card and the full section share that read (`_RENDER_CHATS`).
- `get_recent_activity`, `collect_task_evidence` and `search_coverage` include
  connected chat apps.
- `proactive.sources.collect` does not include them, so triage, cards,
  follow-ups, holds and drafts never read them.

## Acting for the owner (auto-add from picked chats)

Auto-add (`service/proactive/autoadd.py`) can put an event or deadline from a
picked chat on Calendar or Reminders, the same way it does from a text.

- **What it reads.** `sources.chat_items` builds one item per picked chat
  (`source="chats"`, id `chats:<digest>`). It holds only the lines
  `chat_attention.addressed` allows, which is stricter than what Needs you shows:
  - a Slack or WhatsApp DM: every incoming line from a person;
  - a Slack group or channel: only a line whose own mention markup names the
    owner's account id (`ChatMessage.mentions_owner`, set by the Slack adapter
    from `<@id>`, never from a name in the text, so a typed name or a lookalike
    display name counts for nothing). A reply in a thread the owner started or
    wrote in that doesn't mention them is shown in Needs you and the Brief but
    never acted on: the Slack yes (`add_chats`) names only Slack DMs and
    @mentions, and the WhatsApp yes (`add_chats_whatsapp`) only WhatsApp DMs;
  - never a Discord channel (Harbor reads Discord as a bot and does not know the
    owner's Discord id) and never a WhatsApp group (a mention there is the
    person's number, and Harbor doesn't know the owner's own);
  - never an app or a bot: Slack and Discord drop bot, app and webhook messages
    as they read them, and Slackbot and Harbor's own Discord bot are left out
    here too.
  Other people's chatter is never read. The owner's own lines are kept too, so a
  plain "yes" after a date still counts as handled.
- **Who wrote it.** The platform's own sender field (`line_who`), never a name
  in the text. A group plan is named for that sender ("Lee Fox in #design").
- **Its own yes, one per app.** A Slack chat plan needs the action `add_chats`
  and a WhatsApp one `add_chats_whatsapp` (`acting.ACTIONS`); any other app gets
  none, so it is never added. `add_chats_whatsapp` exists only in a build with
  WhatsApp. Until 2026-12-06 `add_chats` also meant WhatsApp in such a build, so a
  yes given where its words named Slack alone would have reached WhatsApp later;
  a yes to `add_chats` saved before the split no longer covers WhatsApp, and the
  person is asked again. A yes given before a key existed does not cover it, and the
  one-kind yes after an add card ("add things like this on its own?",
  `acting.KIND_KEYS["add"]`) never grants it, because that question does not
  name chats. Only a yes whose words list it grants it: the Settings switch, or
  "Yes, these too" on the card that lists new actions. Without it nothing is
  added and no card is made.
- **Never a card, a summary or a reply.** The cycle passes chat items to
  auto-add only (`cycle._chat_candidates`), each `add_only` with the neutral
  reading. They are never triaged, so no model reads them for this. Every other
  rule of `plan_for` applies unchanged: an explicit date in the sender's own
  words, at least 30 minutes ahead, not withheld, secret or sensitive, missed,
  not on Calendar yet, and only a line that arrived after the yes.
- **Undo** removes exactly what was added, as for texts. The "Harbor did this"
  card says where the date came from ("From Jo's Slack message today: …").
- Unpicking a chat erases its messages, so it is gone from `chat_items` at once.
- **What the record keeps.** Each add is recorded in the proactive store
  (`$HARBOR_HOME/proactive/decisions.json`, `auto_added`) for Undo and so it is never added twice: the
  event's title, the dated sentence as a quote of at most 160 characters, the
  sender and chat name ("Lee Fox in #design"), the app, and the times. It is kept
  90 days (`autoadd.KEEP_S`), like a text's. The item's other lines (at most
  300 characters each) live only in memory for the cycle and are never written.
- **Unpicking or erasing scrubs it.** Unpicking a chat (`selection.set_selected`)
  removes the quote, the sender and chat name, and the app from that chat's records
  (`ProactiveStore.forget_chat_quotes`, matched by `sources.chat_item_id`); Disconnect
  & erase (`selection.clear`) does the same for every record from that app, including
  chats the picker no longer lists. What Undo and "never add it twice" need stays:
  the kind, the event's title (it is on your calendar anyway), the times, the
  Calendar or Reminders identifier and the fingerprints. The chat's cards leave the
  Brief; a "Harbor did this" card comes back at the next cycle as "From a chat
  message", with its Undo. A scrub that fails is logged and never blocks unpicking.
- **A cycle that races the unpick.** A cycle reads the chats minutes before it
  writes, so auto-add reads the selection again right before each Calendar or
  Reminders write (a chat unpicked by then is never added) and again before it
  records the outcome (a chat unpicked during the write keeps its outcome, not its
  words). Undo re-reads the record after its await, so it never puts the words
  back. As a backstop, every cycle scrubs any record or card whose chat is not
  picked now (`cycle.sweep_unpicked_chats`), at its start and after it saves its
  cards; a selection that can't be read scrubs nothing.

## Tests

Every test module that touches `MOE_DIR / "platforms"` calls the shared guard
first, before importing anything from `service`:

```python
from tests.platform_test_home import require_isolated_harbor_home
require_isolated_harbor_home()
```

The guard refuses to run, before anything is created or deleted, unless all of
the following hold:

- `HARBOR_HOME` is set and not blank;
- it is inside the system's temporary folders;
- it is not the account's real `~/.moe`, a folder inside it, or a folder that
  contains it. The account's home comes from the password database, so a
  changed `$HOME` doesn't hide it;
- `service.paths` resolved `MOE_DIR` to that same folder.

The repository's `conftest.py` already sets a temporary `HARBOR_HOME` for a
normal pytest run. The guard covers the ways around it: `--noconftest`, another
rootdir, a script, or a runner that builds the environment by hand. The adapter
and delegate test modules use the same two lines.

The build switch is covered by `tests/test_build_features.py` (in the Simulation
QA full manifest): packaged and source decisions, the off build's
`PLATFORM_IDS`, tool enums and wording, and the erase of a left-over copy. The
existing WhatsApp tests run with it on, the source-checkout default. The Swift
side is checked by `tests/QuickSettingsChecks.swift` (`decideWhatsApp` and the
Settings › Apps wording).


Tests never run `swiftc` inside pytest. Swift regressions are Simulation QA
native gates (`scripts/run_simulation_qa.py`), which run under the heavy-job
lock: `native/platform-selection-*` and `native/whatsapp-reader-*` (the
synthetic WhatsApp store, the any-chat probe, the header match and its
identification, the orderings of the post-send wait, the order of checks before
Return, the deadline).
A Python test that can only read Swift source says so in its name or docstring
("source check").

Invented tokens in tests are built at run time from parts, so no token-shaped
string sits in the source.
