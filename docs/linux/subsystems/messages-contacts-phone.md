# Messages, contacts, phone link

This file covers how Harbor on Linux reads and sends texts, knows who people are, and talks to a
phone. Cross-cutting decisions (transport, platform layer, packaging, the four states) are in
[DESIGN.md](../DESIGN.md); this file does not repeat them.

Outcome: Linux gets SMS through an Android phone paired over KDE Connect, contacts from the
accounts and files the user already has, and the phone gateway unchanged. iMessage and iPhone texts
do not exist on Linux, and nothing here pretends otherwise.

## Today on macOS

The Swift app is the only holder of every text and contact capability. The Python service parses
and uses the data but never touches Apple's stores.

- **Reading texts.** `app/Sources/HarborApp/MessagesReader.swift` opens
  `~/Library/Messages/chat.db` read-only (needs Full Disk Access) every 300 seconds, plus retries at
  3, 8 and 15 seconds after start. It scans up to 365 days and 20000 rows, and emits up to 10000
  V3 records in 16 MB. It builds two text formats: V2 lines
  (`V2 | epoch | U/R | chat:N | context | who: text`) and V3 JSON records (chat GUID, message GUID,
  direction, service), led by one V3 `coverage` record. It posts them to
  `POST /assistant/sync/messages` (`service/main.py`, `assistant_sync_messages`), and
  `service/tools/imessage_tools.py` caches them with `cache_messages`.
- **Contacts.** `app/Sources/HarborApp/ContactsReader.swift` reads `CNContactStore` and pushes a
  full snapshot (handle to name, aliases, relations, shared handles, birthdays) to the same
  endpoint, with a revision number that never decreases, every 6 hours and on change.
  `apply_contacts_sync` in `imessage_tools.py` validates it. An empty snapshot is authoritative.
- **Sending.** `send_message` in `service/tools/action_tools.py` calls the outbox
  (`service/assistant/outbox.py`), which publishes a hub event. The Swift app
  (`OutboundSender.swift`) runs AppleScript against Messages, chooses iMessage or SMS from the last
  working service in `chat.db`, then reads the row back to report delivered, sent, failed or
  uncertain. The result returns through `POST /assistant/action_result`.
- **Text me.** `service/text_me.py` texts the person's own phone for chosen reminders, exam and
  assignment deadlines, meetings and the few urgent mail notices. It sends through the same
  `outbox.request("send_message")` bridge, so on macOS that is Messages through the Swift app, to a
  phone number or iMessage address the person saved in Settings > Brief > Text me. The final gate
  re-reads the settings and refuses any other recipient, View-only mode, a policy DENY and an app
  that is not connected. At most one text per item and 12 in any 24 hours; a result that is not
  clearly sent or clearly not attempted is recorded as unknown and never sent again. Its routes
  (`service/text_me_api.py`) refuse a request with an `Origin` header and any body that is not
  `application/json`, so only the app's own request can change its settings.
- **Contact writes.** `service/tools/contacts_tools.py` calls `osascript` against Contacts.app
  directly from the Python service. This is the one Mac dependency that is not in the Swift app.
- **Consumers.** About 45 modules read the cached feed through the public functions of
  `imessage_tools.py`: Ask, Brief, Day, the attention runner ("Caught for You"), auto-add, urgent
  notice, handled detection, the writing profile. They are plain Python.
- **Trust tiers.** An iMessage from a saved contact counts as a verified sender. SMS, RCS and
  group texts are the lower tier, because an SMS sender can be forged
  (`service/proactive/sources.py` `_SERVICES`, `service/proactive/acting.py`, `autoadd.py`).
- **Phone gateway.** `service/phone_gateway/` is a separate Python process bound only to the
  Tailscale IPv4 address. The iPhone app (`ios/`) is a client of it. Nothing starts it for the
  user; it is run by hand.
- **Air and mini nodes.** `air/` is a second-Mac summariser with no consumer in this repository.
  `mini/` is a remote inference node whose jobs are all disabled. Neither touches texts or contacts.

## Decisions

| Feature | macOS today | Linux | State |
|---|---|---|---|
| Read texts | `chat.db` read by Swift, posted to the service | KDE Connect SMS over session D-Bus, read in the service, same V2/V3 shape | works with a limit |
| Send text | AppleScript, `chat.db` read-back | KDE Connect `sendSms`, confirmed by the new outgoing row | works with a limit |
| iMessage, iPhone texts | Messages.app | None exists | dropped |
| Text delivery state | `delivered` from `chat.db` | `sent` or `uncertain` only | works with a limit |
| Tapback "handled" detection | Reads reactions | Off for SMS | dropped |
| Message parsing, digest, Ask tools | Pure Python | Unchanged | works |
| Signal | Not present | After v1: `signal-cli` linked device, user-installed, off by default, x86-64 only | after v1 |
| Matrix, Beeper | Not present | Not in v1; possible connectors after it | dropped |
| Telegram, WhatsApp, Google Messages web | Not present | Not built | dropped |
| Contacts read | CNContactStore | Google People, Microsoft Graph, CardDAV or vCard folder, phone contacts from KDE Connect; Evolution Data Server when present | works with a limit |
| Contacts write | `osascript` | Harbor vCard store by default; Evolution Data Server when it is the source | works with a limit |
| Birthdays, `contact_dates` | From the snapshot | Same, from the snapshot | works |
| Texted files and OCR | `~/Library/Messages/Attachments`, Vision | KDE Connect attachment fetch on demand, Tesseract | works with a limit |
| Trust tiers per channel | iMessage vs SMS | SMS stays the lower tier (`add_more`). Signal also starts in `add_more`; moving it to `add` needs new consent wording and a new yes | works |
| Caught for You | Same logic, EventKit effects | Same logic; effects go to the calendar and reminder providers | works with a limit |
| Permission setup (FDA, Contacts, Automation) | TCC screens | "Phone link and sources" page | works |
| Text tools with no paired phone | n/a | Hidden with a reason | hidden with a reason |
| Text me (own-phone texts for reminders and deadlines) | Messages through the Swift app, to a number or iMessage address | KDE Connect SMS to the person's own number, when a phone is paired and the person turned it on; phone numbers only. With no paired phone the setting is shown as unavailable with the reason | works with a limit |
| Phone gateway | Python, by hand | Same code, `systemd --user` unit, Python QR. Needs Tailscale and the service's own phone socket (`service/linux/phone_socket.py`), open only while a phone is paired; never a port | works with a limit |
| iPhone app against a Linux host | n/a | Same app and gateway routes; the hello field `mac_name` and the pair link keep their names | works with a limit |
| Android client of the gateway | None | None in this repository | dropped |
| Accuracy check tool | Reads `chat.db` | Not built | dropped |
| Air node | Second-Mac summariser | Not built | dropped |
| Mini node | Mac-only provisioning | Not in v1 | dropped |

## How

### The message source layer

A new package, `service/providers/messages/`, holds one source per channel. Each source runs as an
asyncio task in the service. It produces the existing V2 and V3 lines and calls
`imessage_tools.cache_messages(lines, available, reason, kind)` directly, the same function the HTTP
endpoint calls. No GUI subscriber is needed. This follows
[DESIGN.md](../DESIGN.md) section 3, "Why the OS integration lives in the service".

Rules every source follows, taken from how the consumers parse the feed:

- Conversation ids match `(chat|handle|message):[1-9][0-9]*` and are stable integers.
- Chat GUIDs keep Apple's shape: `SMS;-;+15551234567` for one-to-one, `SMS;+;chat<threadID>` for
  groups. `chat_handle` in `sources.py` parses this shape.
- The service value is one of `iMessage`, `SMS`, `RCS`. SMS uses `SMS`; `RCS` only if the phone
  reports it. Two places check this list: `_SERVICES` in `proactive/sources.py` and a separate
  tuple in `structured_messages_snapshot` (`imessage_tools.py`, line 618). Any other value becomes
  `""` there, and a text with no known service is never added automatically.
- The V3 block comes first in the feed, and its first line is one `coverage` record with the integer
  fields `attempted`, `emitted`, `skipped`, `truncated`, `limit`, `byte_limit`, `window_days`,
  `row_limit` and the boolean `reached_row_limit`. A source with no coverage line has no structured
  feed: no chat GUID, no service, no reply handle, no trust tier. Each record carries `source`
  (`kind: "messages"`, `message_guid` equal to `record.guid`, `chat_guid` equal to
  `record.conversation`, `navigation_url: null`, `service`) and a `coverage` of `text` and `links`,
  each `complete` or `partial`.
- V2 and V3 rows are joined only by timestamp rounded to 1 ms
  (`proactive/sources.py`, `text_records`). Two messages in the same millisecond in different chats
  lose their reply handle. The source bumps a colliding timestamp by 1 ms and writes the same
  already-rounded value into both formats.
- Line breaks of every kind (LF, CR, VT, FF, NEL, U+2028, U+2029 and the file, group and record
  separators) are flattened to spaces. Pipes in the message text are kept (V2 splits on `" | "`
  with at most five splits), but a pipe in the chat label or sender field would shift the text, so
  the Mac reader writes `¦` there. The Linux sources do the same.
- Publish at start and at least every 5 minutes, even if nothing changed. The service treats a
  cache restored from disk as not ready until a live publication arrives in this launch, and a
  publication expires after 600 seconds (`_sync_completed` in `imessage_tools.py`).
- Phone numbers are normalised to E.164 with the `phonenumbers` library (Apache-2.0) and a region
  setting. The Mac's rule that ten bare digits mean `+1` is wrong outside North America; see
  "Changes to existing code".

### KDE Connect SMS: read

Library: `jeepney` through `service/linux/bus.py`, on the session bus. Bus name
`org.kde.kdeconnect`. The daemon object is `/modules/kdeconnect`
(`org.kde.kdeconnect.daemon.devices(onlyReachable, onlyPaired)` lists device ids). A device is
`/modules/kdeconnect/devices/<id>` (`org.kde.kdeconnect.device`: `isPaired()`, `loadedPlugins()`,
`setPluginEnabled(name, enabled)`, `requestPairing()`; `isReachable` is a property). The SMS
interface is on the plugin object `/modules/kdeconnect/devices/<id>/sms`
(`org.kde.kdeconnect.device.sms`). The `org.kde.kdeconnect.device.conversations` interface is on
the device object itself (read in the upstream source; the code looks at both).

The daemon announces only the newest text of a conversation. It keeps the older ones silently and
says how many with `conversationLoaded`, after which `conversations.requestConversation(id, 0, n)`
has it announce them. Asking for more than it holds makes a daemon thread wait without limit. It
never announces a known text again when its state changes.

1. List devices. Pick the one that is paired, reachable, and has the SMS plugin loaded (its plugin
   id is expected to be `kdeconnect_sms`; read it from `loadedPlugins()`).
2. Ask for threads with `org.kde.kdeconnect.device.sms.requestAllConversations()`. In the upstream
   master source the `conversations` interface also has `requestAllConversationThreads()`, which
   only calls the first method, so the two names are two entry points, not two versions. Older
   releases may lack the second one. Introspect and call whichever exists.
3. Listen for signals on `org.kde.kdeconnect.device.conversations`: `conversationCreated`,
   `conversationUpdated`, `conversationLoaded(qint64, quint64)`, `attachmentReceived`.
   `conversationRemoved` is declared but master never emits it, so a deleted thread is not
   reported; treat it as unreliable. The payload is a `QDBusVariant` holding a `ConversationMessage`
   struct. Read its signature from introspection at run time. Do not hard-code the layout.
4. For depth, call `sms.requestConversation(conversationID, rangeStartTimestamp, numberToRequest)`
   per thread until the budget used on the Mac is met: 365 days, 10000 records, 16 MB. The second
   argument is a timestamp, not an index; zero or less means no limit. The `conversations`
   interface has a different `requestConversation(id, start, end)` that takes message indexes. Do
   not mix them up.
5. Convert each message to V2 and V3 and publish.

How the daemon behaves, from its source: conversations are cached in memory in `kdeconnectd`.
`conversationUpdated` fires when an existing thread gets a new newest message, and also while a
`requestConversation` call is loading messages; `conversationCreated` fires for new threads.
`conversationLoaded` fires once per thread after each batch, even if nothing new was added. History
is therefore only what the phone returns after a request. The first run, and every daemon restart,
needs a full request again.

Failure kinds. Add these `reason_kind` values: `not_paired`, `kdeconnect_missing`, `phone_offline`,
`permission_missing` (Android SMS permission not granted), `unreadable_rcs`. `cache_messages`
discards any kind that is not in `_READ_FAILURE_KINDS`, so each must be added there. Add
`phone_offline` to `_TRANSIENT_READ_FAILURE_KINDS` as well: the service then keeps the last good
read on show as stale for `_STALE_GRACE_SECONDS` (30 minutes) and clears it afterwards. No timer of
Harbor's own is needed. `full_disk_access` is the only kind with a fixed sentence; the rest pass
their own reason text.

Limits the user is told about:

- Android only. There is no path to texts on an iPhone.
- The phone must be on, on the same network (or added by IP, which can be a Tailscale address), and
  the KDE Connect app must be alive. Android battery managers kill background apps on some phones;
  the KDE page does not mention this, so it is general Android behaviour, not a KDE Connect fact.
- The Android app version matters. KDE bug 515573: Android 1.35.1 ignored the conversation request
  and the desktop waited forever; fixed in 1.35.2. Setup shows the phone app version and warns on
  known-bad ones.
- Firewall: TCP and UDP 1714 to 1764 must be open (KDE's page names both protocols for this
  range). Setup shows the `ufw` or `firewalld` command.
- RCS threads are readable only if the phone grants `READ_RESTRICTED_MESSAGES` through `adb`
  (`adb shell appops set --uid org.kde.kdeconnect_tp READ_RESTRICTED_MESSAGES allow`, then
  force-stop the app). KDE's page says Android limits which apps can read end-to-end encrypted RCS.
  A 2026 report says Android 17 restricts it to a few apps; that is not verified. Harbor says "RCS
  threads may be missing" in setup.
- The KDE bug tracker shows unreliable sync: bug 503944, a duplicate of 476747, reports that
  messages sent after the connection dropped vanish with no error. This is why a send is never
  reported as sent without a read-back.

### KDE Connect SMS: send

The executor lives in the service, not in a separate agent. It sits behind `outbox.request()` (an
in-process handler for `send_message` where the hub publish happens today), so the outbox still
stamps the result. The action tools read the stamped shape: `ok`, `status` (`succeeded`,
`not_attempted` or `unknown`; anything else counts as unknown), `dispatch_started`, `action_id`,
`error`, plus the native fields `delivery`, `delivery_service`, `delivery_error`. The outbox
timeout is 45 seconds, so the read-back wait must stay well under it.

1. Resolve the channel for the recipient. SMS goes to KDE Connect. (After v1, a Signal recipient goes to
   `signal-cli` when that is set up.)
2. Normalise the number with `phonenumbers`. `numbers.dialable()` refuses anything under seven
   digits (short codes and emergency numbers) and, where `phonenumbers` knows them, premium-rate
   and short numbers. A number written locally, with no `+` or `00`, is checked for premium-rate and
   short numbers only when the locale (`LC_ALL`, `LC_TELEPHONE` or `LANG`) gives a country;
   otherwise only the seven-digit rule applies to it. The card shows the number exactly as
   `dialable()` returns it. A contact name is settled on one number before the card
   (`resolved_to`), and the approved text goes to that number even if the contact changes.
3. Check, before calling anything that sends: the device is paired, `isReachable` is true and the
   SMS plugin is loaded. If not, return `not_attempted` with refusal `phone_unavailable`.
4. Call `org.kde.kdeconnect.device.sms.sendSms(addresses, text, attachmentUrls, subID)` with
   `[to]`, the text, `[]` and `-1`. Upstream declares it as `QVariantList, QString, QVariantList,
   qint64`, so the D-Bus signature is `avsavx`. Each address is a variant holding the
   struct `(s)`: a plain string is accepted and arrives as an empty address.
   `subID` is set only when the phone has several SIMs and the user chose a default. Check the
   signature by introspection before first use; the method is on the `sms` interface, not on
   `conversations`.
   Right before this call, read that person's newest texts again, so that what is already on the
   phone is known and cannot be taken for the new one. The call goes to the unique bus name of the
   daemon whose texts were read, and is refused when `org.kde.kdeconnect` now belongs to another
   program: after the daemon stops, any program of the user could take the name. The name counts
   only while the process holding it (`GetConnectionUnixProcessID`, then `/proc/<pid>/exe`) is
   `kdeconnectd`; otherwise Harbor treats KDE Connect as not running. This stops a stray program,
   not one that runs a copy named `kdeconnectd`.
5. Watch `conversationUpdated` and `conversationCreated` for about 22 seconds for a new outgoing
   message with the same text to that number, dated no earlier than the sending. That is the closest thing to the `chat.db`
   read-back. Whether the phone pushes its own sent message back to the desktop is not proven.

`sendSms` returns nothing. KDE Connect raises no D-Bus error when the phone is unreachable or the
packet is lost (bug 429303, bug 509132), so step 3 is the only place "not sent" can be proven.
A phone that drops after step 3 gives `uncertain`.

Outcomes:

| Result | Reported as |
|---|---|
| Outgoing row appears on the phone | `sent` |
| Call returned, nothing appeared in time | `uncertain`; never retried |
| The step 3 check failed, or the D-Bus call failed with an error naming a missing service, object or method | `not_attempted`, refusal code `phone_unavailable`; nothing was dispatched |
| Any other failure | `unknown`; never retried |

`delivered` is never reported for SMS. KDE Connect gets no delivery reports (bug 451375 is open).
The rule that outbound messages are not replayed is unchanged, so a flaky send shows as `uncertain`
and the user decides.

The approval card, the Brief draft Send button, scheduled sends (`service/assistant/scheduler.py`)
and Text me all use the same request and need no change beyond wording.

### Text me

Text me is an outbound SMS like any other: `text_me.py` calls `outbox.request("send_message")`,
which on Linux reaches the KDE Connect executor above, and it keeps the same consent tier (its own
switch in Settings stands for the confirmation, and View-only mode or a policy DENY still refuses).
The service code is unchanged apart from four points:

- The handle is a phone number only. `normalize_handle()` rejects an email address on Linux, since
  iMessage does not exist there, and `suggested_handle()` (which looks for an Apple ID address)
  returns nothing.
- The final gate's `outbox.app_connected` check is answered by the executor's readiness (paired,
  reachable, SMS plugin loaded), not by a connected app, so a closed card does not hold every text
  until it expires.
- The setting is shown only as available when a phone is paired. Without one, Settings > Brief >
  Text me says it needs the phone link and why, and nothing is queued. The help text says "through
  your paired Android phone", not "through Messages on this Mac".
- The routes keep their rule that only the app's own request may change the settings: the shell
  sends no `Origin` header over the Unix socket, and the browser-extension listener must keep
  refusing them (a page or extension carries an `Origin` and gets 403).

The claim-once queue, the daily cap of 12 and the rule that an unknown result is never sent again
are plain Python and unchanged. A step 3 failure is recorded as not attempted, and the desktop
notification stays the main alert.

GSConnect is not supported: Messages need the KDE Connect daemon (`kdeconnectd`). See
"Alternatives considered" below.

### Alternatives considered

| Option | Why not chosen |
|---|---|
| A separate native agent that subscribes to `/assistant/events` for sends, as the Swift app does | The research proposed it as a way to keep the Mac contract unchanged. [DESIGN.md](../DESIGN.md) section 3 moves executors into the service so headless installs and scheduled sends work with no subscriber. The hub event contract is kept; the executor is in-process. |
| GSConnect D-Bus as the reader, or as a send-only fallback (`sendSms (ss)`, no read-back), on GNOME | Ruled out: GSConnect is not supported and Messages need `kdeconnectd`. GSConnect holds threads in memory inside `gnome-shell` and exposes SMS as actions (`sms`, `uriSms`, `replySms`, `sendMessage`, `sendSms`, `shareSms`). No documented way to read threads from outside the shell was found. Usable for sending only. |
| `kdeconnect-cli --send-sms` | It calls `conversations.sendWithoutConversation`, ignores attachments, and has returned success when the phone could not send (bug 509132, fixed by merge requests in a release that was not named). No read-back, and an extra process. Calling D-Bus directly gives Harbor the same call and its own reachability check. |
| Google Messages for web, `libgm`, `mautrix-gmessages` | No official API. Needs a Matrix server and an AGPL bridge. Fragile. |
| `adb` or a Harbor Android app with the SMS role | Developer mode on the phone, or a Play Store app with restricted SMS permission. Far more scope than reusing KDE Connect. |

### Signal (after v1; optional, off by default)

DESIGN section 1 puts Signal outside v1. This section records the design for when it is added.

User installs `signal-cli` (GPL-3.0, called as a separate process, never linked). Latest release at
the time of research: 0.14.10 (published 2026-11-07). It needs a Java runtime, version 25 or newer.
The release page also lists a `Linux-native` archive; it was not checked whether that build needs
no Java or which CPU it targets.

- Link: `signal-cli link -n Harbor` prints an `sgnl://linkdevice` URI. Harbor draws it as a QR code
  with `segno`. The phone's Signal app scans it. The `link` process must keep running until it
  exits on its own. Afterwards one `signal-cli receive` run fetches contacts and groups from the
  main device.
- Run: `signal-cli daemon --dbus` on the session bus, name `org.asamk.Signal`, or `--socket` for
  JSON-RPC. The object path is `/org/asamk/Signal` for one account; with several accounts it is
  `/org/asamk/Signal/_<number>`.
- Receive: signals `MessageReceived(timestamp, sender, groupId, message, attachments)` and
  `SyncMessageReceived`. Send: `sendMessage(message, attachments, recipient)` returns a timestamp;
  `sendGroupMessage(message, attachments, groupId)`. `ReceiptReceived(timestamp, sender)` matches
  that timestamp, so Signal has a real `delivered` state.
- Emit V2 and V3 with service `Signal` and GUID `Signal;-;<e164-or-aci>`. Add `Signal` to
  `_SERVICES` in `service/proactive/sources.py` and to the second tuple in
  `structured_messages_snapshot` (see "The message source layer"). A sender known only by its
  account id (ACI) has no phone number to match against a saved contact, so it is never verified.
- Trust: a Signal one-to-one is end-to-end authenticated, but the existing "add" consent is worded
  for a one-to-one iMessage (`service/proactive/acting.py`), and `_action_of` in
  `service/proactive/autoadd.py` returns `add` only when the service is exactly `iMessage`. Signal
  therefore starts in `add_more`, like SMS. Moving it to `add` is a consent change: new wording in
  `acting.py`, a branch in `_action_of`, and a fresh yes from the user. Signal groups stay in
  `add_more`.
- x86-64 only for v1. The `signal-cli` README says the bundled `libsignal-client` natives cover
  x86-64 Linux with a recent enough glibc; it does not mention aarch64, so none is promised.
- The `signal-cli` README says releases older than about three months may stop working. Harbor
  needs an update check and a "signal-cli too old" state.
- A linked device may see only messages from the time of linking.

### Other chat networks

Matrix (the user's own homeserver) and the Beeper Desktop local API are not built in v1 and are
possible connectors after it. Each would carry its own consent screen and an explicit trust rule per room or sender.
Telegram and WhatsApp are not built; reasons under "Dropped".

### Contacts: read

Every source produces the existing snapshot and calls `apply_contacts_sync` in-process, on a 6 hour
schedule and on change. Sources are unioned and de-duplicated by normalised handle. Setup lists what
it found and lets the user tick sources.

1. **Google People API**, from the Google sign-in Harbor already holds. `contacts.readonly` is
   already in the scopes (`service/google_workspace.py`), but no People call exists yet. Request:
   `GET https://people.googleapis.com/v1/people/me/connections` with
   `personFields=names,phoneNumbers,emailAddresses,birthdays,relations,nicknames`,
   `pageSize=1000` (the maximum; the default is 100), `requestSyncToken=true`. The token comes
   back on the last page only. Later runs send the `syncToken` with the same other parameters.
   Tokens expire 7 days after the full sync; on `EXPIRED_SYNC_TOKEN` do a full sync. Microsoft Graph
   contacts (`GET /me/contacts`, scope `Contacts.Read`, which [mail.md](mail.md) already requests)
   are read by this layer with the mail provider's token. [mail.md](mail.md) also has a
   `find_contacts` lookup for recipients; both must use one People client and one Graph client so
   there is one set of rows, and the snapshot is the only store.
2. **CardDAV** (Nextcloud, Fastmail, iCloud, self-hosted), and a **vCard folder** in the `vdirsyncer`
   and `khard` layout, or a one-off `.vcf` import. Parse with a pure-Python vCard parser. Handle
   folded lines and grouped properties. Read the vCard version from each card; Android's export
   version and encoding are not verified (see "Not yet proven").
3. **Phone contacts from KDE Connect.** The KDE Connect contacts plugin writes one vCard per contact
   under `~/.local/share/kpeoplevcard/kdeconnect-<device id>/` (the base folder is from search
   results; the per-device subfolder is from the plugin source). Read the base folder recursively.
   Sync is phone to desktop only, and the plugin deletes local files the phone no longer reports,
   so Harbor never writes there.
4. **Evolution Data Server (optional).** Read through GObject introspection (`EDataServer`,
   `EBookContacts`, `EBook`): `ESourceRegistry`, then `EBookClient.connect_sync` per source and
   `get_contacts_sync` with a match-all query; `EBookClientView` for change notices. Use
   `EContact` fields for name, telephone, email, birthday, related names and nickname. This covers
   books that GNOME Online Accounts feeds to EDS. Do not hard-code D-Bus names; they carry a version
   suffix. Because the service runs on its own bundled Python, which cannot import the system
   typelibs, this source runs as a small helper on the system `python3` (as the calendar provider's
   EDS helper does) and returns JSON. If the helper or the typelibs are missing, the source is
   hidden.

Snapshot rules that must hold (they are checked by `apply_contacts_sync`): a positive integer
revision that rises with every push (a lower one, and one equal to the last applied, is silently
ignored; the last applied revision is stored on disk and survives a restart, so a counter that
restarts at 1 would be ignored until it passes the stored value; use the stored value plus one);
`contacts_enabled` and `contacts_available` booleans, both present whenever a revision is sent;
`contacts` as `dict[str, str]`; aliases, relations and shared handles as `dict[str, list[str]]`;
birthdays as `MM-DD` to a list of names. An empty snapshot clears everything, so it is sent only
when every enabled source answered and was truly empty. A transient failure never sends an empty
snapshot. The service starts each launch with contacts privacy "not current", so the first
snapshot must be pushed at start.

Mail senders and recipients are not turned into contacts in v1; [mail.md](mail.md) keeps its own
correspondent list for recipient lookup.

Disambiguation labels such as `Chris (...0142)` are made in `ContactsReader.swift` today. Reimplement
`resolveHandles` in Python in the contacts layer.

### Contacts: write

`service/tools/contacts_tools.py` gets a `ContactsBackend` interface (`create`, `add_phone`,
`add_email`) and drops its `_osa()` calls.

- **Default: Harbor's vCard store**, `~/.local/share/harbor/contacts/*.vcf`, mode 0600, vCard 3.0.
  The vCard-folder read source includes it, so reads round-trip.
- **Evolution Data Server**, when it is the source: `EBookClient.add_contact_sync` and
  `modify_contact_sync` on the user's default writable book, through the same helper.
- **Google People write** (`createContact`, `updateContact`) only if the user chose the Google
  scope set that includes contacts writes. Scope sets are offered at connect: read only; plus send;
  plus calendar, tasks and contacts writes. Adding a scope later is a full new consent that replaces
  the refresh token, so a person on a smaller set who wants contact writes re-consents. Until then
  the Harbor vCard store is the write target.

`add_phone` and `add_email` today find a person by `every person whose name contains ...` and
refuse when none or several match. The backend searches only the store it can write. A person who
exists only in Google, CardDAV or the phone's vCards is therefore "not found", and the existing
answer ("Should I create a new one?") would make a second card with the same name. On Linux the
backend must say which read-only source holds the match and that Harbor cannot edit it, and return
`not_done` with no write.

The receipt keeps its text, "create only makes the card", and the `messages_write` confirmation
category. When the card went to Harbor's own store, the receipt adds: "Saved in Harbor only. It will
not appear in your phone or other apps." Contacts written there are not visible elsewhere. That is
stated, not hidden.

### Texted files and OCR

On the Mac this is the `message_attachments` and `message_attachment` requests of
`MailMemoryReader.swift`, which read `~/Library/Messages/Attachments` by the path in `chat.db`. The
cached text feed has no part ids: V2 and V3 carry only a marker line such as `[attachment: photo]`.
The Linux message source therefore keeps its own index of message GUID to `(partID, uniqueIdentifier,
MIME type)`, taken from the `ConversationMessage` struct (layout not yet read; see "Not yet
proven"). On request ("find the PDF Sam texted me"): look the ids up in that index, call
`sms.getAttachment(partID, uniqueIdentifier)` (it checks KDE Connect's own cache folder first and
only then asks the phone; `sms.requestAttachment` always asks the phone), wait up to a timeout for
`conversations.attachmentReceived(path, name)`, then hand the file to `service/mail_attachments.py`.
Whether `attachmentReceived` also fires for a cache hit was not checked. The no-symlink-inside-root
rule applies to the cache root Harbor chooses. Attachments are not fetched ahead of time (battery,
Wi-Fi, privacy).

KDE Connect saves each fetched file in its own cache folder and sets no size limit there, so a large
video someone texted is downloaded whole, and kept, when it is asked for. Harbor limits only what it
reads: it refuses a file over `attachments.MAX_BYTES` and never copies one out of that folder. The
folder belongs to KDE Connect; Harbor neither caps nor clears it.

OCR: Tesseract inside the sandboxed reader, per [DESIGN.md](../DESIGN.md) section 6, or the local
vision model. Attachments in RCS threads are not visible.

### Setup page: "Phone link and sources"

Replaces the Full Disk Access, Contacts and Automation screens and `PrivacyNames.swift`. Each check
has a `reason_kind` and a fixable action. Each fixable kind is added to `FIXABLE` and given a
sentence in `_HOW` in `service/tools/access_needed.py`; today both hold only Mac kinds, and a kind
missing from `FIXABLE` is silently ignored:

| Kind | Meaning | Action shown |
|---|---|---|
| `kdeconnect_missing` | Daemon not installed | The install command for this distro's package manager (shown, not run) |
| `not_paired` | No paired device | Open the KDE Connect app or settings, or "add device by IP" |
| `plugin_disabled` | `sms` plugin off | Enable it over D-Bus |
| `permission_missing` | Phone has not granted SMS permission | Instruction for the phone; optional `adb` line for restricted messages |
| `firewall` | Ports closed | `ufw` or `firewalld` command |
| `signal_link` | `signal-cli` not linked | QR code |
| region | No region set | Region picker for phone number matching |

The "open settings" shortcut differs by desktop: `kcmshell6 kdeconnect` on Plasma 6, and the
`kdeconnect-app` window elsewhere (Harbor can also call `requestPairing()` itself). GNOME has no
KDE Connect panel in `gnome-control-center`, so on GNOME setup uses `kdeconnect-app`. GSConnect is
not supported; if it is running, setup asks the user to turn it off. The indicator (`kdeconnect-indicator`) needs an AppIndicator host, which stock GNOME
lacks.

### Trust tiers

SMS stays the lower tier (`add_more`). With SMS as the only channel, most text-derived auto-adds
land in that tier, so they will be rarer than on a Mac. That is accepted; treating forgeable SMS
senders as verified is not. Signal also starts in `add_more` (see "Signal"). Follow-ups for texts
stay off (`TEXTS_ENABLED = False` in `service/proactive/followups.py`).

### Phone gateway

The code runs on Linux with three swaps and a service unit.

- `service/phone_gateway/tailscale.py`: `find_binary` already tries `PATH` first, so a normal
  install in `/usr/bin` is found. Its fallback list holds only Mac paths; add `/usr/bin/tailscale`
  and `/usr/sbin/tailscale` there for a `systemd` unit whose `PATH` is short. It already asks the
  daemon with `tailscale ip -4` and `tailscale status --json`.
- `service/phone_gateway/__main__.py`: the host name already falls back to `socket.gethostname()`
  when `scutil` is missing (the call raises no error, it is caught). Try `hostnamectl --pretty`
  first on Linux.
- `service/phone_gateway/qr.py`: replace the Swift CoreImage script with `segno` (BSD, pure Python,
  no dependencies). Keep `render_halfblocks` for terminals. The pairing screen also draws the code as
  an image. Today the code shells out to `xcrun swift`, and without it only the link is printed.
- Unit: `~/.config/systemd/user/harbor-phone-gateway.service` runs
  `python -m service.phone_gateway serve` with `Restart=on-failure`. The unit holds no secrets. The
  link key is a per-launch token: each `serve` run creates it in
  `$XDG_RUNTIME_DIR/harbor/phone_gateway/gateway-link.key` (mode 0600, directory 0700) and removes
  it when it stops, so the file exists only while the gateway runs.
- On a Mac the gateway reaches the service over `http://127.0.0.1:8765` (`DEFAULT_BACKEND`), with
  the `X-Harbor-Gateway-Key` header. On Linux it never uses a port. [DESIGN.md](../DESIGN.md)
  section 3 keeps that port for developers, so a program of another account could listen there
  and be handed the link key and the phone's questions. It uses the service's own phone socket,
  apart from the card's (foundation, `service/linux/phone_socket.py`): `phone_socket.path()`, which
  is `$XDG_RUNTIME_DIR/harbor-phone/phone.sock`, or `$XDG_STATE_HOME/harbor/phone/phone.sock` when
  the first folder isn't private or isn't there. The service opens it only while
  `local_port.set_wanted("phone", True)` holds, which the phone area asks for exactly while a phone
  is paired (`connection.keep_port`). Harbor asks when a phone is paired or removed in Settings,
  and looks every 2 seconds for the rest (`connection.watch_port`): a phone removed with the
  gateway's own `revoke` in a terminal, and a code that ran out with no phone scanning it, close
  the socket at the next look, before the sweep removes that pairing. The service makes the
  folders 0700 and the socket 0600, refuses another account's program, and never treats a
  connection on it as the card's.
- `backend.default_backend()` is that path on Linux, and any other `--backend` is refused there.
  Before every request the gateway checks the folders and the socket with `phone_socket.problem()`
  and takes a missing folder or socket for "Harbor isn't running". After connecting, before a byte
  is sent, it asks the kernel who is at the other end (`phone_socket.peer_uid`, `SO_PEERCRED`) and
  hangs up unless it is this person, so a socket swapped in between the check and the connection
  is never handed the link key. The unit carries `XDG_RUNTIME_DIR` and `XDG_STATE_HOME` as the
  service saw them, so both look in the same place. The service must also be running: the unit
  does not start it, and without it the gateway's hello answers `backend.reachable: false`.
- Reset Harbor stops and removes the unit (the `phone` area's `forget()`); the paired phones go
  with Harbor's own folder. `harbor doctor` has a "phone app" row saying how many phones are paired.
- A phone unused for 90 days stays paired and keeps the socket open, as on a Mac: its token is
  refused (`store.idle_expired`) and Settings shows it as needing to be paired again, but it is
  removed only when the person removes it.
- The gateway still refuses any bind address outside Tailscale's `100.64.0.0/10`. The pairing URL
  `harbor-pair://v1?host&ip&port&token&mac` and the rule that an approval answers once are
  unchanged. In the URL, `host` is already the MagicDNS name and `mac` is the computer name. The
  hello payload field is `mac_name`; it gets a neutral `host_name` twin, and `mac_name` stays
  because the iPhone app decodes it.
- The safety policy and skill sandbox keep denying agent access to `~/.moe/phone_gateway`.

If Tailscale is missing, stopped or logged out, the gateway fails closed. The setup page says which.
Whether a normal user can run `tailscale ip -4` without `tailscale set --operator` is not verified.
Tailscale's own documentation says only that managing the daemon as a non-root user needs the
operator setting; a third-party guide says `tailscale status` works without it. Binding to the
Tailscale address also assumes a TUN interface; in userspace-networking mode no interface carries
the address (not verified).

### Caught for You

The decision code in `service/attention/` is unchanged. Its effects use the calendar and reminder
providers from [calendar-reminders-notes.md](calendar-reminders-notes.md). `Undo` and read-back need
those providers to return durable ids. The Swift view `CaughtForYou.swift` is rebuilt in the Linux
shell. The time-zone fix is under "Changes to existing code".

## By desktop

Everything here runs in the service or in a background process, so no feature depends on the
compositor. The only desktop-specific parts are how `kdeconnectd` is started and which contact
source exists.

| Feature | GNOME Wayland | KDE Plasma Wayland | COSMIC | wlroots (Sway, Hyprland, niri) | X11 (Xfce, Cinnamon, MATE, i3) |
|---|---|---|---|---|---|
| SMS read | Works if the distro `kdeconnect` package is installed (GSConnect is not supported and must not be running) | Works, native | Works; user autostarts `kdeconnectd` | Works; user autostarts it | Works; indicator autostart |
| SMS send | Works (needs `kdeconnectd`) | Works | Works | Works | Works |
| RCS | Not readable without the `adb` grant | Same | Same | Same | Same |
| iMessage, iPhone texts | Not possible | Not possible | Not possible | Not possible | Not possible |
| Signal (x86-64) | Works | Works | Works | Works | Works |
| Contacts: Evolution Data Server | Works (present with GNOME Online Accounts) | Usually absent | Absent unless installed | Absent unless installed | Only if Evolution or EDS is installed |
| Contacts: phone vCards (KDE Connect) | Works | Works | Works | Works | Works |
| Contacts: Google People, CardDAV, vCard folder | Works | Works | Works | Works | Works |
| Contacts write | EDS, or Harbor store | Harbor store | Harbor store | Harbor store | EDS if present, else Harbor store |
| Attachments and OCR | Works | Works | Works | Works | Works |
| Phone gateway | Works | Works | Works | Works | Works |

`kdeconnectd` runs without a window. Upstream ships a D-Bus service file for the name
`org.kde.kdeconnect`, so Harbor's first call to that name starts it. A phone can only find the
desktop while the daemon runs, so outside KDE it still needs an autostart entry. On Sway, Hyprland
and niri the user adds a line to the compositor config, which setup shows. Whether it starts cleanly
and survives suspend on each of these is not proven.

### By distro

| Item | Debian, Ubuntu, Mint, Pop!_OS | Fedora | Arch, Manjaro | openSUSE |
|---|---|---|---|---|
| KDE Connect daemon | `kdeconnect` | `kde-connect` | `kdeconnect` | `kdeconnect-kde` (the openSUSE page lists Tumbleweed and Leap 15.6; it said no official package for Leap 16.0) |
| EDS introspection data | `gir1.2-ebook-1.2`, `gir1.2-ebookcontacts-1.2`, `gir1.2-edataserver-1.2` | `evolution-data-server` (unverified) | `evolution-data-server` (the three typelibs are in its file list) | `typelib-1_0-EBook-1_2` for Tumbleweed (the openSUSE page lists no Leap 16.0 package; the EBookContacts and EDataServer typelib names were not checked) |
| Tesseract | `tesseract-ocr` | `tesseract` (unverified) | `tesseract` (unverified) | `tesseract-ocr` (unverified) |
| Java for `signal-cli` | A Java 25 runtime is not in every release; check | Same | Same | Same |

KDE Connect versions seen (Repology snapshot): Debian 12 22.12.3, Debian 13 25.04.2, Ubuntu 24.04
23.08.5, Ubuntu 26.04 25.12.3, Fedora 43 26.04.3 in updates (25.08.2 at release), Arch 26.08.3. The
research could not say which release changed which SMS method; the SMS plugin with multi-SIM
`subID` support dates from 2020, so even 22.12 probably has the interfaces. Harbor must introspect
and degrade rather than assume. A user whose distro package misbehaves can install a newer KDE
Connect (Flathub or Snap) only if the Flatpak or Snap daemon can be reached over D-Bus, which is
not proven (see below); otherwise they use Signal only.

Packaging for [DESIGN.md](../DESIGN.md) section 9: the `.deb`, `.rpm` and Arch packages list
`kdeconnect` and `tesseract` as recommendations, not hard dependencies, and `phonenumbers`, `segno`
and `dbus-fast` go into the locked service environment. The Flatpak edition (after v1, reduced) cannot run package
managers (setup shows the command), and calling a host `kdeconnectd` or EDS from inside it needs
bus-name grants that were not verified; in that flavour favour Google People and CardDAV, which need
no D-Bus. Whether Snap strict confinement can reach these bus names was not checked; assume it
cannot until tested.

## Dropped

| Feature | Reason | What the user gets instead |
|---|---|---|
| iMessage, tapbacks, `chat.db` fields (`date_edited`, `balloon_bundle_id`) | iMessage has no third-party access outside Apple platforms | SMS through an Android phone; Signal if the user sets it up |
| "Handled by reaction" for SMS | SMS has no reactions | Off. Signal reactions could feed it after v1. |
| A `delivered` state for SMS | KDE Connect gives no delivery reports | `sent` when the outgoing row is seen, otherwise `uncertain` |
| `PrivacyNames.swift`, Full Disk Access and Automation screens | macOS permission model | The "Phone link and sources" page |
| `service/proactive/accuracy_check.py` | Developer diagnostic bound to `chat.db` and Mail's index | Replay tests against a fake D-Bus daemon. The module is not gated today; see "Changes to existing code". |
| Telegram | Its API terms bar using platform data to train, fine-tune or deploy AI or ML models, and bar acting for users without their knowledge | None |
| WhatsApp (`whatsmeow`, `mautrix-whatsapp`) | WhatsApp says linking to unofficial clients breaks its terms and can ban the account; the official API is for business accounts | None |
| Google Messages for web | No public API; only through unofficial bridges | SMS through KDE Connect |
| KDE Akonadi and KPeople as contact sources | KPeople has no D-Bus API and an unstable backend interface; no stable third-party surface for Akonadi was found | Phone vCards from KDE Connect, Google, CardDAV, vCard folder |
| Air node (`air/`) | Nothing in this repository consumes its output; every edge is Apple-only | None. A second always-on host would use the mini protocol later. |
| Mini node on Linux (`mini/`, `service/nodes.py`) | Not in v1; it may return. All jobs are disabled. The service refuses secrets in the environment, so a `systemd` `EnvironmentFile` will not work, and no Linux launcher implements the stdin credential pipe yet. Changing that rule needs an independent security review. | Nothing in v1 |

## Changes to existing code

These are the places where current behaviour is wrong or unsafe on Linux.

| Where | Today | Fix |
|---|---|---|
| `service/tools/imessage_tools.py` `FULL_DISK_ACCESS_REASON`, `_READ_FAILURE_KINDS`, `_TRANSIENT_READ_FAILURE_KINDS` | One fixed Mac sentence; reason kinds are Mac kinds, and `cache_messages` turns any kind outside `_READ_FAILURE_KINDS` into `""` | Add the new kinds to `_READ_FAILURE_KINDS` (and `phone_offline` to the transient set) and channel-aware wording keyed by `reason_kind`. Keep `_c()`, the shared model client other modules import. Do not replace the module. |
| `service/tools/imessage_tools.py:1707` | Regex matches placeholders ending `open Messages` | Emit the same placeholder from every adapter, or extend the regex in the same change. Changing one without the other breaks unreadable-message handling. |
| `service/tools/imessage_tools.py:68` `_norm_handle`, and the Swift twin | Ten bare digits become `+1` | Normalise with `phonenumbers` and a region setting. Wrong region silently breaks name matching. |
| `service/tools/imessage_tools.py` comment near the feed limits | Describes old limits (2000 records, 4 MB, a separate Intel reader) | Correct to 10000 records, 16 MB, 365 days. |
| `service/main.py` `assistant_sync_messages` | Only entry point for the feed | Keep it for tests and the Mac. Linux sources call `cache_messages` and `apply_contacts_sync` directly. |
| `service/text_me.py` (`normalize_handle`, `suggested_handle`, `_app_connected`) | Accepts an iMessage address; suggests an Apple ID address; the flush sends nothing while no app is subscribed | Phone numbers only on Linux; no suggestion; readiness from the KDE Connect executor (as in "Text me") |
| `service/assistant/outbox.py:32,35,190,199` | Only `automation_denied` (checked with `"status" not in result`) proves "not sent"; no subscriber returns "Harbor app is not connected" | Add refusal `phone_unavailable` beside it, or have the executor return `not_attempted` itself. Linux sends go to the in-service executor behind `request()`, so the not-connected path is not reached for texts. |
| `service/tools/action_tools.py` `send_message` | Wording names Automation, Text Message Forwarding, "Send as Text Message" | Channel-aware strings. The tuned model saw the Mac wording, so changed descriptions are re-benchmarked (DESIGN.md section 10). |
| `service/proactive/sources.py:1413` `_SERVICES`, and the tuple at `service/tools/imessage_tools.py:618` | `iMessage`, `SMS`, `RCS` only, in two places | Add `Signal` in both when that source ships. Record the trust decision for every new value in `acting.py` and `autoadd.py` (`_action_of` returns `add` only for `iMessage`; Signal stays `add_more` until the consent is reworded). |
| `service/proactive/sources.py` `text_records` | Joins V2 and V3 by timestamp to 1 ms; ambiguity drops the reply handle | Sources emit unique timestamps. A longer-term fix is a shared key in both formats. |
| `service/tools/contacts_tools.py` | `osascript` from the Python service, no error handling around the call | `ContactsBackend` interface as above. On Linux today this fails with `FileNotFoundError`. |
| `service/tools/access_needed.py` | `FIXABLE` and `_HOW` hold only Mac kinds; any other kind is ignored | Add the kinds in the setup table to both. |
| `service/attention/detectors.py:100` `local_timezone` | Acts only if `$TZ` or `/etc/localtime` points into a zoneinfo directory and agrees with the clock; otherwise silently does nothing | Add `timedatectl show -p Timezone --value` and `/etc/timezone` as fallbacks, validated against the clock. Keep the refusal to guess UTC. Say why it refused. (Also listed in DESIGN.md section 10.) |
| `service/phone_gateway/qr.py`, `__main__.py`, `tailscale.py` | `xcrun swift`, `scutil`, Mac binary paths | As in "Phone gateway". |
| `service/phone_gateway/app.py` hello payload | Field named `mac_name` (the pair link has `mac`) | Add `host_name`; keep `mac_name` and `mac`. |
| `service/phone_gateway/app.py` `DEFAULT_BACKEND` | `http://127.0.0.1:8765` over TCP | Never a port on Linux: the service's own phone socket (`backend.default_backend()`), with the other end's uid checked before anything is sent. |
| `service/proactive/accuracy_check.py` | Opens `chat.db` and Mail's index; not gated | Gate on `sys.platform == "darwin"`. |
| `app/Sources/HarborApp/CaughtForYou.swift`, `MessagesReader.swift`, `ContactsReader.swift`, `OutboundSender.swift` | Mac-only | Not ported. Behaviour is rebuilt in Python and GTK. Pure logic that overlaps (handle disambiguation, delivery outcomes) is covered by shared vectors. |

## Tests

Layers are those in [DESIGN.md](../DESIGN.md) section 12.

| Layer | What proves it |
|---|---|
| 1. Shared vectors | Export the Swift `resolveHandles` disambiguation cases and the delivery-outcome mapping as JSON; the Python ports must match. Add vectors for the V2 line grammar and the V3 record shape so a source cannot drift from what `text_records` expects. |
| 2. Service suite | Classify every existing test in `imessage_tools`, `contacts_tools`, `proactive/sources`, the outbox and `tests/test_phone_gateway.py` in the manifest. Add tests that: unique timestamps per chat; conversation-id regex; empty snapshot never sent on transient failure; revision rises with every push and survives a restart; the V3 coverage line is first and every record's `source` ids match; a pipe in a chat label does not shift the V2 fields; `phone_unavailable` is treated as not sent and nothing else is; a send is never retried; SMS stays in the lower trust tier; `local_timezone` fallbacks; `_norm_handle` with several regions. `scripts/harbor_testdata.py` already builds feed fixtures. |
| 3. Desktop fakes | `python-dbusmock` fake of `org.kde.kdeconnect` with two or three shapes of the SMS interface (old and new method names, different struct layouts). Cases: not paired, phone drops, thread update, send with and without an outgoing row, attachment arrival. A fake `org.asamk.Signal`. Radicale as a CardDAV server for contacts. A fake EDS helper returning JSON. |
| 4. Shell under compositors | Only the "Phone link and sources" page: it renders each `reason_kind` state and the pairing QR. |
| 5. Distro matrix | `harbor doctor` reports KDE Connect package and version, `kdeconnectd` presence, EDS typelibs and Tailscale state in each container. The phone-gateway unit starts and fails closed with no Tailscale. |
| 6. Engine | Not involved. |
| 7. Real hardware | A manual run with a real Android phone on at least two KDE Connect versions (one is Ubuntu 24.04's 23.08.5): pair, read a thread, send, receive an attachment, lose and regain the phone, restart the daemon. Run on GNOME, KDE and one wlroots compositor. Also one iPhone against the gateway over a real Tailscale network. |

## Not yet proven

These need a real machine, or rest on evidence that was not fetched from a source.

Open questions:

- The exact SMS method names and the message struct layout per KDE Connect release. The master
  source has `sms.requestAllConversations()` and `conversations.requestAllConversationThreads()`
  side by side; which older releases have the second is not known. The struct fields (read flag,
  type enum, attachment parts, sub id) were not fetched, and the `ConversationMessage` D-Bus
  signature was not read. Needs introspection on 23.08, 25.04, 25.12 and 26.08 with a real phone.
- Whether the phone pushes the sent message back after `sendSms` (the read-back in "send" depends
  on it), whether a newer release reports send failures to the desktop (bug 509132 was fixed by
  merge requests in an unnamed release). If a phone announces its copy first as waiting to go out,
  the daemon never announces that it was sent, and Harbor reports the outcome as not confirmed.
- Whether an SMS the phone sends to its own number arrives and alerts the person (Text me depends
  on it), on the phones and carriers tried.
- The plugin id string (`kdeconnect_sms`) and whether Android's vCard export is version 2.1 or 3.0
  and uses quoted-printable text.
- GSConnect is not supported (Messages need `kdeconnectd`). The research found GSConnect can send but
  exposes no documented way to read threads, which is consistent. GNOME users install the distro
  `kdeconnect` package. Unproven: whether a running GSConnect conflicts with `kdeconnectd` (both use
  ports 1714 to 1764), so setup asks the user to turn it off.
- Whether `kdeconnectd` runs cleanly headless, autostarts, and survives suspend and network changes on
  COSMIC, Sway, Hyprland and niri.
- Flatpak: whether `--talk-name=org.kde.kdeconnect` is enough to reach a host daemon, and which EDS
  bus names (`Sources<N>`, `AddressBook<N>`) must be granted. No working example was found.
- Which phones and Android versions return SMS history and the read flag reliably. Behaviour with
  Google Messages as the default app, RCS on, and two SIMs (`subID`).
- How long a first sync takes for 365 days and 10000 records, and how much history `kdeconnectd` can
  return.
- Whether a normal user can read the Tailscale address without `tailscale set --operator`, and which
  arm64 Tailscale packages exist per distro.
- `signal-cli` on aarch64; a Java 25 runtime on Ubuntu 24.04 and Debian 13; Signal's terms for linked
  unofficial clients; whether a linked device receives history.
- Whether the service's bundled Python and a system-Python EDS helper work together on every distro.
- Whether Google's full `contacts` scope needs extra app verification, and whether contacts read
  through the existing client already passed it.
- Whether Harbor's Google sign-in works from a Linux desktop with no Mac app (loopback redirect and
  browser hand-off). The People source depends on it.

Claims whose evidence was a search snippet or memory, not a fetched source. Treat each as unverified:

- Android 17 limits on encrypted RCS (KDE's page says only that Android limits which apps can read
  it). KDE bug 464654 is about sends to RCS contacts going out as plain SMS or MMS, not about
  replies.
- GSConnect and `kdeconnectd` conflict on shared ports (from memory; the GSConnect wiki names the
  range 1716 to 1764, the same protocol range).
- KDE Connect's Flatpak file-permission problems (bug 457992).
- Signal's lack of a ban policy for linked unofficial clients (anecdotal only).
- Beeper Desktop API details: port 23373, `/v0/mcp`, version 4.1.169 or newer. The page fetched
  confirms read and write of messages, and that Beeper Desktop must be running.
- `matrix-nio` needing `libolm`, and `libolm` being deprecated for `vodozemac`; `mautrix-gmessages`
  being listed as stable.
- That there is no Contacts portal in `xdg-desktop-portal`.
- EDS bus names being version-suffixed, and the Flatpak grant for them.
- The Fedora EDS package and the three openSUSE typelib names beyond `EBook`, and the Tesseract
  packages on Fedora, Arch and openSUSE.
- That Google Messages for web has no public API.
- That KPeople has no D-Bus API, and that Android battery managers kill the KDE Connect app.
- Claims about this repository, since checked against the code: that `accuracy_check.py`
  is the only Python code that opens `chat.db` (true), that nothing in `service/` or `app/` consumes
  the Air node (true). The iPhone app does include a Contacts permission request
  (`ios/App/PlatformServices.swift`) but no contact lookup and no Messages access. Behaviour was
  not run.
- Confirmed against fetched pages: the KDE `sms` and `conversations` interface
  signatures, `kdeconnect-cli` using `sendWithoutConversation`, the contacts plugin's per-device
  subfolder and one-way sync, `getAttachment` checking the cache first, the Telegram terms
  (sections 1.4 and 1.5), WhatsApp's FAQ on unofficial apps, the People API limits, the Signal D-Bus
  signatures, `signal-cli` 0.14.10 and its Java 25 requirement.

## Sources

Fetched and confirmed:

- KDE Connect SMS plugin object path and attachments: https://raw.githubusercontent.com/KDE/kdeconnect-kde/master/plugins/sms/smsplugin.cpp
- KDE Connect daemon and device D-Bus interfaces: https://raw.githubusercontent.com/KDE/kdeconnect-kde/master/core/daemon.h and https://raw.githubusercontent.com/KDE/kdeconnect-kde/master/core/device.h
- KDE Connect contacts plugin: https://raw.githubusercontent.com/KDE/kdeconnect-kde/master/plugins/contacts/contactsplugin.cpp
- KDE bugs 451375, 464654, 503944, 509132, 515573: https://bugs.kde.org/show_bug.cgi?id=509132 (and the same URL with each number)
- WhatsApp on unofficial apps: https://faq.whatsapp.com/1217634902127718
- Tailscale operator setting: https://tailscale.com/docs/reference/troubleshooting/linux/linux-operator-permission
- `signal-cli` daemon options: https://raw.githubusercontent.com/AsamK/signal-cli/master/man/signal-cli.1.adoc
- Arch `evolution-data-server` file list: https://archlinux.org/packages/extra/x86_64/evolution-data-server/files/
- openSUSE `kdeconnect-kde`: https://software.opensuse.org/package/kdeconnect-kde
- KDE Connect SMS interface: https://raw.githubusercontent.com/KDE/kdeconnect-kde/master/plugins/sms/smsplugin.h
- Conversation signals: https://raw.githubusercontent.com/KDE/kdeconnect-kde/master/plugins/sms/conversationsdbusinterface.h
- Conversation cache behaviour and `replyToConversation`: https://raw.githubusercontent.com/KDE/kdeconnect-kde/master/plugins/sms/conversationsdbusinterface.cpp
- `kdeconnect-cli` source: https://raw.githubusercontent.com/KDE/kdeconnect-kde/master/cli/kdeconnect-cli.cpp
- KDE Connect user guide (ports, add by IP, RCS grant): https://userbase.kde.org/KDEConnect
- KDE Connect downloads: https://kdeconnect.kde.org/download.html
- KDE Connect versions per distro: https://repology.org/project/kdeconnect/versions
- Third-party SMS client note, August 2026: https://mail.kde.org/pipermail/kdeconnect/2026-August/007845.html
- KDE bug 506123: https://bugs.kde.org/show_bug.cgi?id=506123
- GSConnect SMS plugin source: https://raw.githubusercontent.com/GSConnect/gnome-shell-extension-gsconnect/main/src/service/plugins/sms.js
- GSConnect help (contacts cache): https://github.com/GSConnect/gnome-shell-extension-gsconnect/wiki/Help
- `signal-cli`: https://github.com/AsamK/signal-cli
- `signal-cli` latest release: https://api.github.com/repos/AsamK/signal-cli/releases/latest
- `signal-cli` D-Bus manual: https://raw.githubusercontent.com/AsamK/signal-cli/master/man/signal-cli-dbus.5.adoc
- `signal-cli` linking: https://github.com/AsamK/signal-cli/wiki/Linking-other-devices-(Provisioning)
- Telegram API terms: https://core.telegram.org/api/terms
- TDLib: https://github.com/tdlib/td
- WhatsApp Cloud API overview: https://developers.facebook.com/docs/whatsapp/cloud-api/overview
- `mautrix-whatsapp`: https://github.com/mautrix/whatsapp
- Beeper Desktop API: https://developers.beeper.com/desktop-api
- Google People API, `connections.list`: https://developers.google.com/people/api/rest/v1/people.connections/list
- Google People API overview (write methods): https://developers.google.com/people/api/rest
- libebook documentation: https://gnome.pages.gitlab.gnome.org/evolution-data-server/libebook/
- Debian `gir1.2-ebook-1.2`: https://packages.debian.org/sid/gir1.2-ebook-1.2
- Evolution Data Server versions per distro: https://repology.org/project/evolution-data-server/versions
- GNOME Online Accounts: https://gnome.pages.gitlab.gnome.org/gnome-online-accounts/
- KPeople: https://github.com/KDE/kpeople
- Tailscale on Linux: https://tailscale.com/kb/1031/install-linux
- `dbus-fast`: https://pypi.org/pypi/dbus-fast/json
- `phonenumbers`: https://pypi.org/pypi/phonenumbers/json
- `segno`: https://pypi.org/pypi/segno/json
