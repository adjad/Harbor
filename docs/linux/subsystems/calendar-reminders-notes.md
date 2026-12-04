# Calendar, reminders, notes

This page covers how Harbor on Linux reads and writes calendar events, reminders and tasks, and
notes, and how timers and alarms ring. On macOS the app does this through EventKit and AppleScript;
on Linux the service does it directly, through Google, CalDAV, Microsoft Graph, an optional
Evolution Data Server helper, and a folder of Markdown files, with Harbor's own reminder store as
the floor that always works. Cross-cutting decisions (transport, secrets, the shell, packaging) are
in [DESIGN.md](../DESIGN.md) and are not repeated here.

## Today on macOS

Three Swift classes in the app read and write the Apple stores, because macOS ties privacy
permission to the app process. The service never touches EventKit.

- **Reads are pushed.** `app/Sources/HarborApp/CalendarReader.swift` reads events (365 days back,
  30 ahead) and `RemindersWriter.swift` reads incomplete reminders. Both post to the service over
  loopback HTTP: `POST /assistant/sync/calendar` (`source` is `calendar` or `reminders`, with
  `events`, `diagnostics`, `harbor_events`, and `undated` for reminders without a date). Notes go to
  `POST /assistant/sync/notes` as one string (`raw`) of records: `epoch FS title FS folder FS body RS`.
  Calendar and Reminders re-read on a 120 second heartbeat and on EventKit change notifications.
  Notes (`NotesReader.swift`) re-reads once a day, plus on request through the
  `sync_assistant_sources_now` event.
- **The service replaces the whole source on every post.** `service/assistant/store.py`
  (`sync_source`) swaps all `calendar` rows each time. Day only counts Calendar or Reminders as
  ready when `scheduler.record_sync` ran less than 180 seconds ago and `coverage_start` to
  `coverage_end` covers the planned day (`service/assistant/today.py`, `source_health`).
  `find_free_time` and `plan_meeting` fail closed with "Calendar evidence is incomplete or stale"
  when that is not true.
- **Writes go the other way through the outbox.** A tool calls `assistant/outbox.request()`. That
  publishes an event on `GET /assistant/events` (server-sent events). The app claims it
  (`POST /assistant/events/{id}/claim`), validates a closed set of payload keys, runs the EventKit
  write, reads the result back, and posts `/assistant/action_result`. A write succeeds only with a
  matching read-back. An unconfirmed write is `unknown` and is never retried. The service
  validators are `assistant/verified_reminders.py` and the calendar payload and result checks in
  `assistant/store.py`. They are the executable spec for any other executor.
- **Notes writes and timers bypass the app.** `service/tools/notes_write.py` and
  `service/tools/timers_alarms.py` call `osascript` straight from Python.
- **Two non-Apple paths exist.** `service/google_calendar_source.py` reads Google Calendar
  (`calendar.readonly`, plus or minus 7 days, every 300 seconds, rows prefixed `gcal:`, always
  `calendar_writable=false`). Harbor-only reminders (`assistant_store.add_manual`) work with no
  native store and still get lead-time alerts (`service/assistant/reminders.py`).
- **Google Tasks is read and written by `service/google_tasks_source.py`.** It reads each
  switched-on account's task lists every 300 seconds into `~/.moe/google_tasks/tasks.json`, shows
  them in Brief, Day, `get_upcoming` and `search_reminders`, and writes through the reminder tools
  (`add_reminder` with `task_list`, `update_reminder`, `complete_reminder`, `cancel_event`) and the
  Day's Mark done and Cancel. It uses the full `tasks` scope, the date only (no time of day), and
  re-reads a task before every change. It needs no Apple code, so it is pure Python that Linux
  reuses. `workspace-mcp` keeps four Tasks read tools; its Tasks writers are blocked.

The HTTP and event contracts are already neutral. The Apple-specific part is the executor and the
readers behind them.

## Decisions

DESIGN.md section 12 allows four states: works, works with a limit, hidden with a reason, dropped.
A row marked "later" is not built in v1. Under those four states it is dropped for v1 and nothing
about it is shown to the user.

| Feature | macOS today | Linux | State |
|---|---|---|---|
| Provider layer (`service/providers/`) | None; the app is the only provider | Python providers inside the service, merged into one snapshot per source | works |
| Calendar read, Google | `google_calendar_source.py`, read-only | Same file, made a read/write provider; posts through the shared ingest function | works |
| Calendar read, CalDAV | n/a (Apple stores) | `python-caldav` 3.x: Nextcloud, Fastmail, iCloud, Radicale, Baikal | works with a limit |
| Calendar read, Microsoft Graph | n/a | `/me/calendarView` through the account the mail subsystem connects | works with a limit |
| Calendar read, Evolution Data Server | n/a | Helper process on the system Python | hidden when unavailable |
| Calendar read, local `.ics` folder or URL | n/a | vdir folder or read-only `.ics` URL | works |
| Calendar read, KDE Akonadi | n/a | Not read; connect the same account in Harbor | dropped |
| History backfill for behavior learning | EventKit, paged | `history_page(cursor)` on Google, CalDAV, EDS | works with a limit |
| Create event, timed or all-day | EventKit, verified | Same outbox contract; executor in the service | works |
| Move, cancel, delete event | EventKit, verified | Same refusal rules; non-recurring events and single occurrences only; Google, CalDAV, EDS and Graph, but on CalDAV and EDS not events with invitees | works with a limit |
| Open event in the calendar app | `ical://` link | Google link opens in the browser; every other source opens an in-card detail view | works with a limit |
| Day plan written to a calendar | EventKit, opt-in | Same planner in Python; Google, CalDAV, EDS writers | works |
| Reminders read | EventKit | CalDAV VTODO, Google Tasks, EDS task lists, `.ics` VTODO, Harbor-only store | works with a limit |
| Reminders create, update, complete, delete | EventKit, verified, ledger | Same ledger and contract for CalDAV and EDS. Google Tasks keeps its existing in-service contract (`google_tasks_source.py`: re-read before every change, read-back after, bounded writes), dates only | works with a limit |
| Harbor-only reminders and lead-time alerts | App shows them | Service engine unchanged; the shell shows the notification | works |
| Alert from an OS alarm (EKAlarm) | macOS rings it | Harbor always rings its own; a VALARM is written only for other devices | works with a limit |
| Stale reminder Keep/Delete | Uses creation date | Same rules; Google Tasks has no creation date, so never "stale" | works with a limit |
| Notes read | AppleScript, `NoteStore.sqlite` | Markdown folder (Obsidian, Logseq, Nextcloud, plain) | works |
| Notes read, Joplin API and Nextcloud Notes API | n/a | Optional providers | later |
| Notes read, EDS memo lists | n/a | Optional, same helper | later |
| Notes write: create, append, delete | `osascript` | Atomic file writes; delete goes to the freedesktop Trash, written by the service in pure Python | works with a limit |
| Notes "Recently Deleted" (30 days) | Notes.app keeps it | Trash, restored from the file manager | works with a limit |
| Timers, alarms, stopwatch | `osascript` notification | Same engine; notification, card and sound through the shell | works |
| Sleep timer (pause media) | `osascript` to Music, Spotify | MPRIS `Pause` on every player that is playing | works with a limit |
| Alarm that wakes a sleeping laptop | Not offered | Not possible without root. A late alarm follows the Mac's late-ring rule (see "Timers"); a longer-missed one shows as a "missed" card, not a ring | dropped |
| Meeting notes (record, transcribe, summarize) | AVAudioEngine, ScreenCaptureKit, Gemma audio | Service half kept; capture and transcription belong to the voice subsystem | later |
| Day tab, free-time and planning tools | Native syncs feed them | Unchanged Python; only the "fix it" buttons change | works |
| Source access and "connect" prompts | TCC, System Settings links | New `reason_kind` values and one "Connect your calendar, tasks and notes" card | works |
| Todoist | n/a | Not planned for v1 | later |
| `workspace-mcp` as the Tasks path | Four read tools only; writers blocked | Already replaced by `google_tasks_source.py` on macOS; Linux reuses it. The MCP stays optional for Drive and Docs | dropped |
| Series-wide and "this and following" recurring edits | Not offered (every write uses `.thisEvent`) | Refused with a clear message | dropped |
| Calendar and tasks in the Flatpak edition (after v1, reduced, never the primary format; no Snap) | n/a | Network providers and folders work; the EDS helper does not | works with a limit |

## How

### Provider layer and the ingest function

New package `service/providers/` with three protocols (`CalendarProvider`, `TaskProvider`,
`NotesProvider`) and a `ProviderHub` that owns them. DESIGN.md section 3 already puts providers
inside the service; this is the calendar, task and notes half.

1. Pull the bodies of `POST /assistant/sync/calendar` and `POST /assistant/sync/notes` (in
   `service/main.py`) out into plain functions: `ingest_calendar_snapshot(source, events,
   diagnostics, harbor_events, undated)` and `ingest_notes(raw, diagnostics)`. The HTTP routes and
   the hub call the same functions, so `scheduler.record_sync` and
   `google_calendar_source.merge_native_items` behave the same either way. Three producers write the
   `calendar` source today (the app post, `google_calendar_source.store_events`, and the new hub).
   All three go through the one function or freshness diagnostics drift apart.
2. The hub keeps the latest snapshot per provider and account and posts one merged replace-set per
   source. A provider that fails is reported with the existing `partial=True` plus
   `reported_calendars` (a list of calendar name and account pairs), so one dead account does not
   erase the others' events. The same flag stores the receipt as "incomplete"
   (`store._today_sync_receipt`), so while any provider is down Day shows Calendar as not ready,
   `find_free_time` and `plan_meeting` refuse, and behavior learning ignores that snapshot. That
   fails closed on purpose. The "reconnect" prompt for the dead account explains it.
   `coverage_start` is the latest start and `coverage_end` the earliest end among providers that
   answered.
3. Heartbeat: re-post at least every 120 seconds even with no change. Day's limit is 180.
4. Listen for the `sync_assistant_sources_now` event and re-read the sources it names. A notes read
   must start after the request to count as fresh.
5. Event identity: `source_id = "<provider>:<account>:<UID>"`, where UID is the iCalendar UID
   (Google's `iCalUID`). Occurrences of a recurring event share `source_id` and differ by
   `when_ts`, as today. This replaces the title-plus-start de-duplication between the Google rows
   and device rows, and lets the Google, CalDAV and EDS copies of one event collapse. Today the
   Google rows use Google's own event id (`gcal:<email>:<event id>`, and with `singleEvents=true`
   each occurrence has its own id), so this changes the Google row identity and needs a one-time
   migration of stored `gcal:` rows and their notify logs. A write needs the provider's own handle
   (Google event id, CalDAV href), which the UID alone does not give. The hub must keep a map from
   (`source_id`, `when_ts`) to that handle. The store has no column for it today; where it lives is
   not decided (see "Not yet proven").
6. Row shape is unchanged: `source_id, kind, title, context (calendar name), when_ts, end_ts,
   all_day, location, organizer, invitee_count, organizer_is_user, calendar_writable, account,
   url`.

Packages used by the network providers ship in Harbor's own environment, so no distro package is
needed for them: `caldav` (3.x, Python 3.10 or newer; it pulls in its own HTTP library, `niquests`
by default), `icalendar` (7.x), `httpx`, `send2trash` for the Trash fallback, and the service's own
Secret Service client from DESIGN.md section 8. All of these go in the hash-locked environment.

### Google Calendar (read and write)

Keep `service/google_calendar_source.py` as the base.

- **Scopes.** Writing needs `https://www.googleapis.com/auth/calendar.events`; Tasks needs
  `https://www.googleapis.com/auth/tasks`. Keep `calendar.readonly` as well: `calendarList.list`
  (which gives `accessRole` and the calendar names) does not accept `calendar.events`. The current
  consent already asks for `calendar.readonly`, `tasks.readonly` (through
  `google_workspace.WORKSPACE_SCOPES`) and the write scope `tasks`
  (`google_tasks_source.TASKS_SCOPE`, added in `gmail_source._consent_scopes`). Google does not support
  incremental authorization for installed apps, so the consent asks for everything the user picked
  in one go, and adding a scope later is a full new consent that replaces the refresh token. The
  scope sets are offered at connect: read only; plus send; plus calendar, tasks and contacts writes.
  The Tasks scope is already in every consent on macOS; keep it in the Linux sets as it is.
  Connections made before it was added still read tasks and show "Reconnect to add Google Tasks".
- **Flow.** The loopback listener on `127.0.0.1` with PKCE S256 already in
  `service/gmail_source.py` stays. The browser opens through the OpenURI portal when sandboxed,
  otherwise `xdg-open` (the service has no PyGObject, so the shell makes the portal call on the
  service's behalf). Device flow cannot be used; Google's device flow allows only sign-in, Drive
  file and YouTube scopes, not Calendar or Tasks. On a machine with no browser, the fallback is the
  calendar's "secret address in iCal format" as a read-only `.ics` URL.
- **Reading.** `events.list` with `singleEvents=true`, `timeMin` and `timeMax` for the minus 7 to
  plus 30 day window. Poll every 120 seconds (it is 300 today). Do not use `syncToken` for this:
  Google rejects it together with `timeMin`, `timeMax`, `updatedMin` and `orderBy`, and a
  token-only sync would read the whole calendar history. A quiet heartbeat is instead one request
  with the same window plus `updatedMin` set to the last poll; an empty answer means no change, and
  anything else triggers a full read of the window (Google always includes entries deleted since
  `updatedMin`). The current code asks for 250 events a page.
  `calendar_writable` comes from `accessRole` (`owner` or `writer`) per calendar. The `url` field
  keeps `htmlLink`; today the code keeps it only when it starts with
  `https://www.google.com/calendar/`.
- **Writing.** `POST /calendars/{id}/events` with `start.dateTime` plus `timeZone`, or `start.date`
  with an exclusive end date for all-day events, and
  `extendedProperties.private.harborActionId=<action_id>` so a retry after a crash can find an
  earlier insert (`events.list` with `privateExtendedProperty=harborActionId=<id>`). Move is
  `events.update` or `events.patch` with `If-Match` on the etag (Google documents `If-Match` for
  updates and deletes in general, not on the `patch` page; Google recommends get then update);
  cancel is `events.delete`. A move or cancel of an event with invitees sets `sendUpdates=all`
  explicitly, because the confirmation card promises "its N invitees will be notified".
- **Tokens.** Secret Service (jeepney plus the compiled `cryptography` wheel), in the service, through
  the platform layer; where no usable keyring exists, an encrypted file with a passphrase. There is
  no plain-file fallback (DESIGN.md section 8). `config/google_tokens.py` still shells out to `/usr/bin/security`; see
  "Changes to existing code".
- **Expired or revoked tokens** raise `reason_kind = oauth_expired` and a "reconnect Google" prompt.

### CalDAV

`python-caldav` 3.x through its async client (`caldav.aio`; the library's own 3.2.1 documentation
says the async code was added in 3.0 and had not been tested in production, so the sync client in a
worker thread is the fallback). Presets: Nextcloud, Fastmail
(`caldav.fastmail.com`), iCloud (`caldav.icloud.com`, app-specific password required), and generic
Radicale or Baikal. Server discovery by email domain (RFC 6764) is on by default in the library.

- **Read.** `Calendar.search(start, end, event=True, expand=True)` over minus 7 to plus 30 days.
  Expansion is done on the client and works only for closed time ranges, which is all Harbor uses.
  `get_objects_by_sync_token` (RFC 6578 sync-collection) makes an unchanged heartbeat one request;
  the library falls back to a full fetch on servers without it.
- **Declined events.** Port `CalendarEventPolicy` (about 50 lines in `CalendarReader.swift`) to
  Python. A declined or cancelled event is dropped, using `PARTSTAT` of the attendee whose address
  matches the account (`calendar-user-address-set`). The exam/assignment keyword kinds stay
  English-only.
- **Create.** Build a VEVENT with `icalendar`, `UID = harbor-<action_id>@<install>`, `add_event()`.
  Read back by fetching the returned href. Do not use `get_object_by_uid`: the library lists it as
  broken on iCloud. All-day events use `DTSTART;VALUE=DATE` with an exclusive `DTEND`, and the
  23-hour and 25-hour day handling from `AssistantDelivery.allDayCalendarBounds` is rewritten with
  `zoneinfo`.
- **Move and delete.** `PUT` and `DELETE` with `If-Match` on the ETag. A failed `If-Match` maps to
  "changed since I read it". It is never retried. Whether a CalDAV server mails the invitees when
  the organizer changes an event depends on its scheduling support (RFC 6638), which was not
  checked per server. So on CalDAV, v1 refuses to move or cancel an event that has invitees, and
  says why, rather than promise a notification the server may not send.
- **Writable?** From `current-user-privilege-set`. **Organizer?** `ORGANIZER` equals the account
  address.
- **Time zones.** Floating times and Windows zone names from Exchange feeds are normalised with
  `icalendar` and `zoneinfo`. Compare `DUE` and `DTSTART` in UTC.

### Microsoft Graph (events)

DESIGN.md section 6 lists Graph for calendars in v1, so it is a v1 provider here. It shares the
account and sign-in the mail subsystem sets up (auth-code with PKCE on a `http://localhost`
loopback, public client, no secret, scopes `Calendars.ReadWrite` and `offline_access`).

- Read: `GET /me/calendarView?startDateTime=...&endDateTime=...` with a `Prefer: outlook.timezone`
  header. It returns occurrences, exceptions and single instances, so recurring events arrive
  expanded. It reads the user's default calendar only; other calendars need
  `GET /me/calendars/{id}/calendarView`, so list the calendars first. Which time-zone names the
  header accepts (IANA, Windows, or both) is not stated on the page read (see "Not yet proven").
  Without the header, times come back in UTC. Page through `@odata.nextLink`.
- Write: `POST /me/events`, `PATCH /me/events/{id}`, `DELETE`. Same refusal rules as the others.
- Needs an app registration that accepts work, school and personal accounts. Some tenants require
  admin consent.
- Microsoft To Do (`Tasks.ReadWrite`, `createdDateTime`, `dueDateTime` with time zone) would suit
  Harbor's reminder model better than Google Tasks, but DESIGN.md lists it as optional, so it is
  **later**.

### Evolution Data Server helper

For GNOME, where GNOME Online Accounts feeds Evolution Data Server (EDS) with Google, Nextcloud,
Microsoft 365 and CalDAV accounts, and for anyone with Evolution installed.

- A separate process, `harbor-eds-bridge`, run with the system `python3` and PyGObject
  (`gi.require_version("ECal", "2.0")` and `("EDataServer", "1.2")`). It talks to the service as
  newline-delimited JSON over a Unix socket. The service's bundled interpreter never imports `gi`
  (DESIGN.md section 3 on the two interpreters).
- Detection: the helper itself tries `gi.require_version("ECal", "2.0")` and
  `("EDataServer", "1.2")` on the system `python3` and reports the result; and the bus name
  `org.gnome.evolution.dataserver.Sources5` can be activated. Do not look for the typelib by path:
  it is in `/usr/lib/girepository-1.0` on Arch, `/usr/lib64/girepository-1.0` on Fedora and
  `/usr/lib/<triplet>/girepository-1.0` on Debian and Ubuntu (for example
  `/usr/lib/x86_64-linux-gnu/girepository-1.0/ECal-2.0.typelib`), and one glob does not match all.
- Sources: `EDataServer.SourceRegistry.new_sync()`, filtered by the calendar, task-list and
  memo-list extensions.
- Read: `ECal.Client.connect_sync(source, ECal.ClientSourceType.EVENTS, 30, None)`, then
  `get_object_list_as_comps_sync` with an `(occur-in-time-range? ...)` query; instances through
  `ECal.recur_generate_instances_sync`. Live changes arrive through `ECal.ClientView`. Tasks use
  `ECal.ClientSourceType.TASKS` with `(not (is-completed?))`.
- Write: `create_object_sync`, `modify_object_sync`, `remove_object_sync` with
  `ECal.ObjModType.THIS` (one occurrence, with its `RECURRENCE-ID`; a non-recurring event uses
  `ALL` with no recurrence id, as the libecal documentation describes for removal); read back with
  `get_object_sync(uid, rid)`. The `ECal.ObjModType` flag names were taken from the C enum names
  (`E_CAL_OBJ_MOD_THIS`, `_ALL`, `_THIS_AND_FUTURE`, `_THIS_AND_PRIOR`, `_ONLY_THIS`); the
  PyGObject spelling is untested. Like CalDAV, EDS does not get event moves or cancels for events
  with invitees in v1.
- Do not call the raw D-Bus interfaces. Their bus names are versioned (`Sources5`, `Calendar8`,
  `AddressBook9` today) and documented only as private interfaces. Use libecal.
- The user may connect the same Google account in Harbor and in GNOME. The two copies share a UID
  and collapse. Onboarding says so.
- Not in the Flatpak edition (see "By distro").

### Local calendar files

A vdir folder (one `.ics` per item; what `vdirsyncer` writes) is read with a file watcher plus a
heartbeat. A read-only `.ics` URL is fetched with `If-None-Match`. Some of these URLs carry a
secret in the address (Google's "secret address in iCal format" does), so the URL is stored in the
Secret Service like a token, never in a settings file or a log line. Both are read-only unless the
user marks a vdir collection writable, in which case writes are atomic file writes.

### Create, move, cancel: the in-service executor

`OutboxExecutor` lives in `service/providers/` and replaces the Swift `AssistantDelivery`.

- It claims events in process (`store.claim_calendar_action`), checks the closed payload key set
  (for create: `type, action_id, title, when_ts, duration_min, location`, plus `all_day, due_date,
  timezone` for all-day), runs the provider call, reads back, and calls
  `store.complete_calendar_action`. Success needs a matching read-back of title, all-day flag,
  start and end. Provably nothing written is `failed`. Anything else is `unknown` and never
  retried.
- It counts as a connected subscriber, so `outbox.app_connected()` is true on a service with no
  shell running (DESIGN.md section 10). The shell does not claim these event types; it handles
  only notification events.
- Receipts: `~/.moe/assistant-delivery-receipts.json`, mode 0600, 30-day retention, written to a
  temporary file, `fsync`ed and renamed, as the Swift code does. Same path as macOS, because
  `~/.moe` stays the data root in v1.
- The default calendar for new events is the one the user marks "Harbor writes here" in onboarding.
- Refusals, ported from `app/Sources/HarborApp/CalendarMove.swift` to
  `service/providers/calendar_rules.py`: someone else's event, a read-only calendar, an event with
  invitees unless the user is the organizer (an unknown organizer with invitees is refused too), an
  all-day move (an all-day cancel is allowed), a new start that another occurrence already has, and
  an event changed since Harbor read it (title, start or invitee count). The Mac never edits a
  series either: it saves and removes with `.thisEvent` only, so "refuse a series" is the existing
  rule, not a new one. v1 handles a non-recurring event or one occurrence. A single-occurrence
  move writes an override VEVENT with `RECURRENCE-ID`; a single-occurrence cancel adds `EXDATE` or a
  `STATUS:CANCELLED` override. The Mac's read-back (`CalendarMove.mismatch`) compares start, end,
  title, all-day flag, calendar, time zone, notes, URL, location, structured location, attendees,
  alerts and availability, and a move that changes any other field is `unknown`. Linux compares the
  same set with these changes: `availability` becomes `TRANSP`, `alerts` becomes the `VALARM` set,
  and `structuredLocation` is dropped because iCalendar has no equal. A shorter list would let a
  server that rewrote notes or attendees pass as a clean move.
- Result text says "can't be changed from this computer", not "this Mac". There is no fallback
  store for calendar events: a failed write leaves nothing, and the result says so.
- The `calendar_writable=false` rule on `gcal:` rows becomes a per-calendar value from the provider.

### Open an event

A row whose `url` starts with `https` (Google's `htmlLink`) is opened by the shell, not the
service, because the service's interpreter has no PyGObject. The service sends the shell an open-link
request; the shell calls `Gio.AppInfo.launch_default_for_uri`, which uses the OpenURI portal when
sandboxed. Every other
row opens an in-card detail view: title, time, calendar, location, organizer, notes, and a copy
button. A CalDAV account may carry an optional "web calendar URL" template the user types in. No
deep link into GNOME Calendar, Merkuro or Thunderbird is attempted.

### Day plan written to a calendar

Port the planner in `app/Sources/HarborApp/DayCalendarSync.swift` (about 150 lines of logic) to
Python. Writers are the calendar providers' create, update and remove calls. The marker has three
parts, because servers drop fields:

- Google: `extendedProperties.private {harborInstall, harborBlock}`.
- CalDAV and EDS: `X-HARBOR-BLOCK:<install>/<block>`, `URL:harbor-day://block/<install>/<block>`,
  and a first `DESCRIPTION` line `Added by Harbor: harbor-day://block/<install>/<block>`.
- If a server strips all of them, fall back to the title, start, end and calendar match that
  `service/assistant/harbor_events.py` already uses.

Idempotent: find by marker, update in place, remove only events carrying this install's id. The
settings (enabled, calendar id, install id, written event ids) move from the app's `UserDefaults`
to a JSON file under `~/.moe/` the service reads. The file name is not fixed yet.

### Reminders and tasks

DESIGN.md section 6 makes Harbor's own reminder store the default. A new reminder lands there and
fires Harbor's alerts whether or not any account is connected. When the user connects a task list
and picks it as the sync target, the reminder is also written to that list, in this order of
preference for the suggested target: CalDAV VTODO, EDS task list, Google Tasks. Only one target is
active at a time, so one reminder is never written twice.

- **Read.** CalDAV `Calendar.get_todos(include_completed=False)` per VTODO-capable collection;
  Nextcloud is the named CalDAV task server. Baikal has no date-range todo search, so fetch open todos and filter locally. Google
  `GET /tasks/v1/users/@me/lists` and `GET /tasks/v1/lists/{list}/tasks?showCompleted=false&showHidden=false`.
  Row shape and the two timing rules do not change: a timed reminder compares at whole-minute
  resolution (`ts // 60`), and an all-day reminder is a date with no alarm that the store indexes at
  23:59 of that date. For a recurring VTODO, emit only the next open instance. Undated items go in
  `undated` with `created_ts` from `CREATED` (or `DTSTAMP`) and omit it when unknown.
- **Create.** `UID = harbor-<action_id>@<install>`, written to the ledger before the `PUT`. After a
  crash, a GET of the href says present (done), absent after the timeout (failed) or error
  (unknown). VTODO: `SUMMARY`, `DUE` with `TZID` or UTC, or `DUE;VALUE=DATE`, `STATUS:NEEDS-ACTION`.
  Complete: `STATUS:COMPLETED`, `COMPLETED`, `PERCENT-COMPLETE:100`. Delete: `DELETE` with
  `If-Match`.
- **Google Tasks limit.** The API keeps only the date of `due`, has no creation time, and assigns
  its own id. "Remind me at 9" creates the task with a date and keeps the time in Harbor's own
  store, which fires the alert. The writer is `google_tasks_source.py`, unchanged: it does not go
  through the ledger, and `notes` holds only the person's own notes text. The task resource carries
  an `etag`, but Google's Tasks reference does not document `If-Match` on updates, so a guarded
  update is not assumed (see "Not yet proven"). The existing writer re-reads the task just before
  writing and refuses when its title or date changed, bounds each write (10 seconds to take the
  account's lock, the change sent within 15 seconds), and reads the result back. The list call
  returns 20 tasks a page by default (100 at most), so page through it. Only the Harbor-only store
  knows the time of day.
- **EDS.** `create_object_sync` and `modify_object_sync` on the task client.
- **Ledger.** `~/.moe/reminder-action-ledger.json`, 4096 entries, durable write (temporary file,
  `fsync`, rename, set aside a damaged file). The rules come from
  `app/Sources/HarborApp/ReminderActionLedger.swift`; `tests/ReminderActionLedgerChecks.swift` is
  the specification and is ported case for case.
- **Stale ask.** `service/assistant/stale_reminders.py` is unchanged. Unknown age means never
  stale, so a Google-Tasks-only user never gets the Keep/Delete ask for undated items. Using
  Google's `updated` as age was rejected: any edit resets it.

### Alerts for reminders

The engine in `service/assistant/reminders.py` stays. On Linux nothing displays a `VALARM` unless a
calendar daemon (Evolution's alarm notifier, a KDE component, a phone) is running, so Harbor always
fires its own alerts.

- `_native_alarm_covers` must return false. The store method behind it only returns true when a
  native write recorded an alarm; the executor never records one. If it did, the "due" alert would
  be suppressed and nobody would see it.
- Delivery: the service publishes the existing `reminder` event; the shell calls
  `org.freedesktop.Notifications.Notify` (spec 1.3: `expire_timeout=-1`, an actions array; no
  `category` hint, because the spec defines no reminder category, only call, device, email, im,
  network, presence and transfer ones) or the Notification
  portal when sandboxed (its `alarm.ringing` category is for alarms, not reminders), and posts the ack to
  `/assistant/events/{id}/ack`. The shell reads `GetCapabilities` at start and drops actions, sound
  or persistence the server lacks. Expired reminders are acknowledged silently, as
  `AssistantDelivery.expiredReminder` does.
- Always also open the card for a "due" alert, because Do Not Disturb hides banners and some
  compositors (Sway, Hyprland) run no notification server. On stock GNOME on Wayland the card is an
  ordinary window (DESIGN.md section 4, the floor). Mutter's focus-stealing prevention may leave
  it unfocused or behind other windows, with only a "Harbor is ready" notice. That case is "works
  with a limit" and is listed under "Not yet proven".
- Writing a `VALARM` (`TRIGGER:-PT0M`) is per-account and off by default, so the user's phone shows
  the reminder. If they also run an alarm daemon, they get two alerts; the setting says so.
- The label `[Harbor-only; Apple status unverified]` in `service/tools/assistant_tools.py` becomes
  `[Harbor-only]`. `STALE_HARBOR_ONLY_DAYS = 14` is unchanged.

### Notes

The default provider is a folder of Markdown files the user picks, one or more roots: an Obsidian
vault, a Logseq graph, a Nextcloud-synced Notes folder, or any directory.

- **Read.** Walk `*.md`, `*.markdown`, `*.txt`. Skip hidden directories, `.obsidian`, `.git`,
  `.trash`, `node_modules`, and files over 2 MB. Title is the first H1 or the file name; folder is
  the relative directory; epoch is the file's modification time; body has YAML front matter removed.
  Keep the 500 newest. Emit the existing record string, or call `cache_notes` with
  `available`, `reason_kind` and `snapshot_started_at`. Cadence: daily, on request, and a file
  watcher that calls `mark_notes_changed`. With no folder set the source says "choose a notes
  folder", not an error.
- **Create.** Write `<slug>.md` into the default folder: temporary file, `fsync`, rename. Convert
  the model's text to Markdown; no HTML bodies. Read back and check title and body.
- **Append.** Read, append after a blank line, atomic rewrite. If the modification time changed
  between the read and the write, re-read once; if it changed again, refuse. This guards against
  Obsidian, Syncthing and Nextcloud writing at the same moment.
- **Delete.** The service's interpreter has no PyGObject (DESIGN.md section 3), so it cannot call
  `Gio.File.trash()`. It writes the freedesktop Trash layout itself, through `send2trash` (pure
  Python), which also handles files on other mounts (`$topdir/.Trash-<uid>`). For the home
  filesystem that is `~/.local/share/Trash/files` plus a `.trashinfo` in `info/`. Result text:
  "moved to Trash". Never unlink.
- **Wiring.** Replace `_osa` in `service/tools/notes_write.py` with provider calls. Register
  `create_note`, `append_note` and `delete_note` only when a notes provider is set. The
  `notes_write` safety category and the delete confirm card stay (`service/safety/policy.py`).
  Call `mark_notes_changed` after every write.
- **Auto-detect.** Look for directories holding `.obsidian` or a Logseq config under `~`,
  `~/Documents` and `~/Nextcloud`. The exact config file locations for Obsidian and Logseq were not
  checked (see "Not yet proven").

### Timers, alarms and the sleep timer

`service/tools/timers_alarms.py` keeps its engine and `~/.moe/cache/timers.json`. It already
compares wall-clock `time.time()` deadlines in 30-second slices (`_POLL_SECONDS`), which is correct
on Linux: asyncio's clock is `CLOCK_MONOTONIC`, which stands still during suspend. Two calls change.

- `_notify` publishes an SSE event `{type: "timer", title, body, sound: "alarm"}`. The shell shows
  a persistent card and a notification (`urgency=critical`, `expire_timeout=0`, `resident`,
  `suppress-sound`) and plays its own sound, the `alarm-clock-elapsed` entry of the sound theme when
  present, because a notification server's sound support is optional.
- `_pause_media` lists bus names that start with `org.mpris.MediaPlayer2.` and calls
  `org.mpris.MediaPlayer2.Player.Pause` on each whose `PlaybackStatus` is `Playing`.
- Missed alarms: the service detects a suspend gap from the `CLOCK_BOOTTIME` and `CLOCK_MONOTONIC`
  difference on its 30-second tick, and the shell forwards logind's `PrepareForSleep(false)`
  (DESIGN.md section 3). Either one re-checks deadlines at once. The existing engine does not ring
  an alarm that is long past: `_LATE_GRACE` is 300 seconds (60 for a sleep timer), and anything
  older is dropped silently, at startup and on wake alike. That was an owner decision on
  2026-11-10 (an alarm the Mac slept through for hours does not ring on wake), and Linux keeps it.
  An alarm within the grace rings at wake. An older one, or a daily alarm whose time passed, shows
  a "missed at 07:00" card with no sound; this card is new, and the Mac drops those without a
  trace. If the owner wants a ring on wake instead, that is a change to the rule, not a port.
  Harbor does not wake the machine.

### Source access and onboarding

Add these `reason_kind` values to `access_needed.FIXABLE` and `_HOW`, `today.ACCESS_KINDS` and
`assistant/sync_status.py`: `calendar_not_connected`, `oauth_expired`, `caldav_auth_failed`,
`caldav_unreachable`, `eds_unavailable`, `eds_version_mismatch`, `vdir_missing`,
`notes_folder_not_set`, `notes_folder_unreadable`, `notifications_unavailable`. What happens
without matching entries: a kind outside `today.ACCESS_KINDS` shows only the generic sentence ("Harbor
couldn't read your Calendar just now"), and `access_needed.need()` returns an empty string for a
kind outside `FIXABLE`, so no fix prompt appears. Separately, a source that never posts anything
reads as `app_not_reporting` after 125 seconds with the Mac sentence "Quit and reopen Harbor". So
on a Linux install with nothing connected, the hub must post a first report with `available: false`
and one of the kinds above at startup, or Day shows that Mac sentence. The sentences in
`access_needed._HOW` and `today.source_access` name System Settings and need Linux wording. The macOS
authorization integers (0, 1, 2, 4) are not sent on Linux.

A detector, `GET /assistant/providers/detect`, feeds the "Connect your calendar, tasks and notes"
card (DESIGN.md section 11, steps 3 and 4). Everything it checks is local. DESIGN.md step 3 says
Harbor offers detected accounts and does not read them unasked, so the detector only reports that
something exists; it lists EDS accounts or compares them with Harbor's own connection only after the
user taps the card's "Show what I have" button:

1. EDS helper probe passes and `Sources5` is activatable; after the tap, list accounts and flag a
   Google account that matches Harbor's own connection.
2. KDE: `akonadi_control` running or `~/.local/share/akonadi` present. Show "KDE keeps calendars in
   Akonadi, which Harbor cannot read: connect the same account directly".
3. `khal`, `vdirsyncer` or `~/.calendars` folders.
4. Notes folders; Joplin on ports 41184 to 41194 (`GET /ping`).
5. CalDAV hints from the email domain.
6. Notification server capabilities, portal version, MPRIS players, logind.
7. A Secret Service on the session bus.

## By desktop

| | GNOME Wayland | KDE Plasma Wayland | COSMIC | wlroots (Sway, Hyprland, niri) | X11 (Xfce, Cinnamon, MATE, i3) |
|---|---|---|---|---|---|
| Google Calendar and Tasks | works | works | works | works | works |
| CalDAV events and tasks | works | works | works | works | works |
| Microsoft Graph events | works | works | works | works | works |
| EDS helper (events, tasks) | works; GNOME Online Accounts accounts appear | only if EDS is installed | only if installed; not default | only if installed | only if installed |
| KDE Akonadi | n/a | not read; connect the account directly | n/a | n/a | n/a |
| Local `.ics` folder, `.ics` URL | works | works | works | works | works |
| Create, move, cancel (non-recurring, one occurrence) | Google, Graph, CalDAV, EDS | Google, Graph, CalDAV | Google, Graph, CalDAV | Google, Graph, CalDAV | Google, Graph, CalDAV |
| Open event in a calendar app | Google link only | same | same | same | same |
| Harbor-only reminders and alerts | works | works | works | works | works |
| EDS task lists (Endeavour, Evolution) | works | if installed | if installed | if installed | if installed |
| Markdown notes folder | works | works | works | works | works |
| Notes delete to Trash | works | works | works | works (the service writes the Trash layout itself) | works |
| Notification with actions | works | works | likely; not checked | only with mako, dunst or swaync; otherwise the card alone | works with `xfce4-notifyd` and similar |
| Alarm card and Harbor-played sound | works with a limit: stock GNOME may not focus the card | works | works | works | works |
| Sleep timer through MPRIS | works | works | works | works | works |
| Alarm that wakes the machine | no | no | no | no | no |
| Token storage | gnome-keyring | KWallet through its Secret Service; version bugs reported | KeePassXC or the encrypted-file fallback | any Secret Service, else the encrypted file | gnome-keyring if present, else the encrypted file |

### By distro

- **Network providers, vdir and notes folder:** no distro packages. The libraries ship in Harbor's
  own environment.
- **EDS helper (optional, a Recommends, not a Depends):**
  - Debian and Ubuntu: `gir1.2-ecal-2.0`, `gir1.2-edataserver-1.2`, `python3-gi`. Both gir
    packages exist in Debian sid and install the typelib under
    `/usr/lib/x86_64-linux-gnu/girepository-1.0/`.
  - Fedora: `evolution-data-server` and `python3-gobject`. Whether the typelib is in the main
    package or in `evolution-data-server-devel` is not confirmed (a file list for a different
    RPM distribution puts `ECal-2.0.typelib` in the devel package). If it is in `-devel`, the
    Recommends line must name that package.
  - Arch: `evolution-data-server` (ships `ECal-2.0.typelib`) and `python-gobject`.
  - openSUSE: `typelib-1_0-ECal-2_0`, `typelib-1_0-EDataServer-1_2` (the second name follows the
    same pattern and was not seen) and `python3-gobject`. `typelib-1_0-ECal-2_0` is listed as a
    subpackage of `evolution-data-server` on SUSE Package Hub; its presence in Tumbleweed and
    Leap 16 was not checked.
  - EDS versions in the wild (package pages, December 2026): Ubuntu 22.04 3.44, 24.04 3.52,
    26.04 3.56; Debian 13 3.56; Fedora 43 3.58, 44 3.60, 45 3.62; Debian unstable 3.62; Arch
    between 3.60 and 3.62 (its page and a search listing disagreed on the day).
- **Trash:** the service has no PyGObject on any distro, so it always uses `send2trash`.
- **Non-systemd distros (Alpine, Void, Devuan):** Alpine is already out (DESIGN.md section 1). On
  the others the logind sleep hook is skipped; the 30-second poll still corrects deadlines.
- **Flatpak (after v1, reduced edition, never the primary format):** Google, CalDAV, Graph, `.ics` and Harbor-only reminders
  work with `--share=network`. A notes folder or a vdir folder needs `--filesystem=<path>` or the
  file chooser portal, which changes the visible path. Notifications go through the Notification portal. Pausing
  other players needs a wildcard `--talk-name=org.mpris.MediaPlayer2.*`. Flatpak's documentation
  shows a trailing-`.*` talk-name only for `org.gtk.vfs.*`; it does not show one for MPRIS, so this
  is unverified.
  Logind needs `--system-talk-name=org.freedesktop.login1` (GNOME Calendar's manifest uses it).
  The EDS helper does not work: it needs libecal inside the sandbox and talk-names that match the
  host's EDS version, and a mismatch fails silently.
- **Snap:** none is built (DESIGN.md section 9). No usable interface is known for EDS, MPRIS consumption or
  arbitrary notes folders.

## Dropped

- **KDE Akonadi, Merkuro and KOrganizer as a direct source.** Akonadi has no external calendar API
  (only C++ jobs inside a Qt process), and the credentials sit in KWallet. The user connects the
  same account in Harbor; events Harbor writes appear in Merkuro and the Plasma clock after
  Akonadi's next sync.
- **GNOME Clocks for alarms and timers.** No documented third-party interface. Harbor's own engine
  rings, with a card, a notification, a sound and MPRIS pause.
- **GNOME Notes (Bijiben) and Standard Notes.** Bijiben's maintenance is uncertain and it is not a
  shared store; Standard Notes is end-to-end encrypted with no official local API. The user gets the
  Markdown folder, and can export either into it.
- **"Open in Calendar" for non-Google sources.** No cross-desktop event URL scheme was found. The
  user gets the in-card detail view, and Google events open in the browser.
- **Wake-from-suspend alarms.** Needs a root-owned RTC wake service. The user gets a "missed alarm"
  card the moment the machine resumes, and a ring only if the alarm is within the late grace.
- **"Recently Deleted" for notes.** Plain folders have no such list. Deleted notes go to the desktop
  Trash and come back from the file manager.
- **Series-wide and "this and following" recurring edits.** Servers disagree most here (overrides,
  `EXDATE`, scheduling messages), and `python-caldav` documents recurring-event support as broken or
  absent on iCloud. Harbor edits one non-recurring event or one occurrence and refuses the rest with
  a plain message.
- **An OS-level reminder alarm (EKAlarm).** Linux has no universal alarm daemon. Harbor rings its
  own alerts and can write a `VALARM` for other devices.
- **EDS in Flatpak and Snap.** See "By distro". Network providers cover the same accounts.
- **`workspace-mcp` as the Tasks path.** It keeps four read tools, only the model can call it, and it
  downloads from PyPI at first use. Harbor's own `google_tasks_source.py` already replaces it for
  Day, Brief and the reminder tools; the MCP server stays optional for Drive and Docs, with a Linux `uv` binary found on
  `PATH` or in `~/.local/bin` (`find_uvx()` already looks there).
- **iCloud reminders.** `python-caldav` documents that iCloud offers no tasks over CalDAV. iCloud
  calendars work as events only; reminders stay Harbor-only or go to another task provider.

## Changes to existing code

| File | What happens on Linux today | Fix |
|---|---|---|
| `service/main.py` (`/assistant/sync/calendar`, `/assistant/sync/notes`, reminders branch) | The only caller of `scheduler.record_sync`; logic lives inside the route | Extract `ingest_calendar_snapshot` and `ingest_notes`; the routes and `ProviderHub` both call them |
| `service/google_calendar_source.py` | Never calls `record_sync`, so Day and Brief call Calendar "not current" on a Google-only install; rows are read-only; reads plus or minus 7 days every 300 s; no history | Route rows through the ingest function with `coverage_start` and `coverage_end`; make it a read/write provider; poll every 120 s; add `history_page` |
| `service/gmail_source.py` (`CALENDAR_SCOPE`, `CONSENT_SCOPES`) | `CONSENT_SCOPES` is `gmail.readonly` plus `calendar.readonly`; `_consent_scopes()` adds the read-only Workspace scopes (`tasks.readonly`, `contacts.readonly` and others) and the `tasks` write scope | Tiered consent: add `calendar.events` and Gmail send; `tasks` is already there (see "Google Calendar") |
| `service/config/google_tokens.py` | `/usr/bin/security` missing, refresh token and client secret go to `~/.moe/gmail.json` in plain text | Secret Service backend, encrypted-file fallback with a passphrase; no plain-file fallback (DESIGN.md section 10) |
| `service/google_workspace.py` | `BUNDLED_UVX` points inside a macOS bundle; `workspace-mcp` credentials are written under `~/.moe/google_workspace/credentials` | Linux `uv` lookup; keep the MCP optional; keep its credentials out of the plain-file path |
| `service/assistant/outbox.py` | `request()` returns "Harbor app is not connected; Calendar was not changed" when no event subscriber exists | `OutboxExecutor` counts as a subscriber; the gate then applies only to notifications |
| `service/assistant/reminders.py` (`_native_alarm_covers`) | Would suppress the "due" alert if a provider recorded an alarm | Return false on Linux; no provider records alarm coverage |
| `service/assistant/today.py` (`ACCESS_KINDS`), `service/tools/access_needed.py`, `service/assistant/sync_status.py` | Only Apple vocabulary; an unknown kind shows a generic sentence and no fix prompt; a source that never reports reads `app_not_reporting` after 125 s with "Quit and reopen Harbor" | Add the Linux `reason_kind` values and their sentences; post a first "not connected" report at startup |
| `service/tools/notes_write.py` | `_osa` runs `osascript` unguarded; `FileNotFoundError` escapes `create_note` | Provider calls; register the tools only when a notes provider is set |
| `service/tools/timers_alarms.py` (`_notify`, `_pause_media`) | Both call `osascript`; the exceptions are swallowed, so timers fail silently | SSE `timer` event and MPRIS, as above |
| `service/tools/assistant_tools.py` | `add_calendar_event` and `add_reminder` text says "macOS Calendar", "Apple Reminders", "this Mac" and "Apple status unverified"; line 1712 says "can't be changed from this Mac" | Wording generated from the active provider names; the tuned model was trained on the Mac wording, so re-run the routing and corpus tests (`tests/test_outbound_shell_gate.py`) |
| `service/meetings.py` | Service half is portable; audio goes to an Apple-only model path | Unchanged here; the capture and transcription adapter belong to the voice subsystem |
| `service/calendar_planning.py`, `calendar_time_intent.py`, `tasks/reminder_batch.py` | Import only the standard library and other `service/tasks` and `utterance_shape` modules (read, not run). None of the three uses `strftime` with `%-I` or `%-d`; those are in `assistant/brief.py`, `assistant/store.py`, `assistant/checkin.py`, `assistant/day_agenda.py` and `vision.py`, which work on glibc and are not part of this subsystem's port | Ship unchanged |
| Behavior learning consumers | The Mac store holds 365 days of past events; the Linux routine window is minus 7 to plus 30 | Check that no Day, Brief or behavior consumer reads the store for past rows beyond 7 days; history stays on the paged `behavior/history` path |

## Tests

Layer numbers are the rows of the table in DESIGN.md section 12.

| What | Layer |
|---|---|
| The Swift checks `CalendarMoveChecks`, `DayCalendarSyncChecks`, `ReminderActionLedgerChecks` and `CalendarReaderChecks` (the declined/cancelled and keyword rules) export their cases as JSON; the Python ports (`calendar_rules.py`, the Day planner, the ledger, the event policy) must match | 1 |
| Existing tests for `verified_reminders.py`, the outbox, `stale_reminders.py`, `find_free_time`, `plan_meeting` and `reminder_batch` run on Linux, each classified in the manifest | 2 |
| Freshness: a Google-only fixture reaches "ready" in Day after one provider post; a post with no `coverage_start` makes `find_free_time` refuse | 2 |
| Multi-provider merge: two providers post; one fails with `partial=True`; the other's events survive | 2 |
| Two timing rules: a timed reminder matches at whole-minute resolution; an all-day reminder indexes at 23:59 and never alarms; the 23-hour and 25-hour day bounds are correct under `zoneinfo` | 2 |
| Executor outcomes: succeeded, failed, unknown; an unknown create is never retried and blocks the fallback; a crash between ledger write and `PUT` recovers by UID | 2, 3 |
| `_native_alarm_covers` is false for every provider | 2 |
| CalDAV against Radicale (and Baikal if it can run in CI): discovery, search with expansion, sync-token and full-fetch fallback, event create with read-back, `If-Match` conflict, VTODO create, complete and delete, a declined event dropped | 3 |
| Google and Graph against recorded-response fakes (no live account): all-day end date, `extendedProperties` marker, `syncToken` poll, token expiry to `oauth_expired` | 3 |
| EDS helper against a private session bus with a real EDS in a container, and a fake bus for unit tests: source listing, read, `ClientView` change, create, modify, remove | 3, 5 |
| Notifications and MPRIS under `python-dbusmock`: reminder notification with and without the `actions` capability, no server running (card only), sleep timer pauses only players that are `Playing`; a suspend-gap simulation produces "missed at ... rang at wake" | 3 |
| Notes folder: front matter stripped, size and hidden-directory exclusions, 500-newest cap, atomic create, append refused after a changed modification time, delete lands in the Trash | 2 |
| The card shows "connect a calendar" when nothing is connected, and the in-card detail view opens for a CalDAV row | 4 |
| Package install in each distro container: `harbor doctor` reports the EDS helper as present or absent with the right package name | 5 |
| Real accounts, by hand before a release: Google, Nextcloud, Fastmail, iCloud and Microsoft; recurring-event move and cancel refusals; Do Not Disturb with a due reminder | 7 |

## Not yet proven

Needs a real machine or a real account:

- The EDS helper on Ubuntu 24.04 (EDS 3.52), 26.04 (3.56), Fedora 44 (3.60) and Arch (3.60 to
  3.62): `python3-gi` and the ECal 2.0 overrides with `ICalGLib` components, `ClientView` signal
  delivery, the PyGObject spelling of the `ECal.ObjModType` flags, and whether Fedora's main
  `evolution-data-server` package or only `-devel` carries `ECal-2.0.typelib`.
- Whether the Notification portal's `alarm.ringing` category (it exists in portal version 2) and
  sound render on GNOME 50 or 51 and Plasma 6, and whether COSMIC's notification server supports
  actions and persistence.
- Whether a due-reminder or alarm card opens in front and focused on stock GNOME on Wayland, where
  the card is an ordinary window and Mutter may only show a "ready" notice.
- `python-caldav` behaviour. The method names (`get_todos`, `add_todo`, `get_objects_by_sync_token`,
  `search` with `expand`) were read in the 3.2.0 documentation; PyPI lists 3.7.0 as the current
  release, and the async client's own documentation says it was not production-tested. Behaviour
  with real Nextcloud, Radicale, Baikal, Fastmail and iCloud accounts: recurrence overrides, VTODO
  date-range search, `If-Match`, and whether each server emails invitees on an organizer's change
  (RFC 6638). iCloud app-specific passwords are reported to fail with 401 even when fresh.
- Whether Fastmail serves VTODO over CalDAV. (The CalDAV URL `https://caldav.fastmail.com/dav/` is
  in python-caldav's documentation.)
- Google's sensitivity class for `calendar.events` and `tasks`, the unverified-app warning, and the
  test-user limits for a Harbor-owned client id compared with a user-supplied one. Treat both as
  sensitive until checked.
- Whether Google's Tasks API accepts `If-Match` with the task `etag` (the reference does not
  document it), and whether `events.patch` honours `If-Match` (documented for updates in general).
- Which time-zone names the Graph `Prefer: outlook.timezone` header accepts.
- Whether any Day, Brief or behavior consumer needs more than 7 days of past events in the store.
- Where the provider's own event handle (Google event id, CalDAV href) is stored, since the
  commitments store has no column for it.
- Duplicate alerts when the user also runs an alarm daemon or has a phone showing the `VALARM`
  Harbor wrote. The default (off) comes from reasoning, not measurement.
- Obsidian trash behaviour, and the config file locations that list Obsidian vaults and Logseq
  graphs. Obsidian's help page says global settings live in `~/.config/obsidian/` but names no
  file; the Logseq locations were not read.
- Joplin: Joplin's page says an app can request the token programmatically; the exact call was not
  read. Whether end-to-end encryption or the sync target hides note bodies from the local API is
  also open. From memory, the local API answers only while the user has turned on Joplin's web clipper service.
- Flatpak: the wildcard MPRIS talk-name, logind system-talk, and background autostart through the
  Background portal. Snap: any usable interface.
- Meeting transcription quality and speed on a CPU-only laptop, and whether an audio-capable local
  model exists for Linux. This is the voice subsystem's question.
- Microsoft To Do and Todoist as later providers (Todoist's current API was not read).
- The name and place of the Day-plan settings file (today in the app's `UserDefaults`), which
  depends on how the shell stores its own settings.

Claims below rest on a search result or memory, not a page that was fetched in full. They appear
above as fact only where listed here:

- Search snippet only: KDE Plasma 6 `ksecretd` with version-specific regressions; Endeavour needs
  `evolution-data-server` 3.45 or newer; Standard Notes' zero-knowledge design; Bijiben's
  maintainer shortage; EDS's raw D-Bus interfaces being private (the bus names `Sources5`,
  `Calendar8` and `AddressBook9` are confirmed in GNOME Calendar's manifest, but not that they are
  private); gnome-calendar issue 491 (a Flatpak shows no events when the host EDS version differs;
  the snippet is for EDS 3.32 and 3.34, and no fix was seen); the iCloud CalDAV address and
  app-password requirement; GNOME Clocks having no documented interface and needing a wake
  service; Outlook.com and Exchange Online not supporting CalDAV.
- Memory only: no stable cross-desktop deep link into calendar apps (an absence, not proof); the
  name `typelib-1_0-EDataServer-1_2`; Astral publishing Linux `uv` builds for x86-64 and aarch64;
  PipeWire being the default on current distros; notification servers on Xfce, Cinnamon and MATE;
  COSMIC's notification server; the khal, vdirsyncer and `~/.calendars` paths in the detector;
  Mutter's focus-stealing behaviour for a new window; and the macOS meeting-notes inventory.

## Sources

Fetched and confirmed:

- python-caldav on PyPI (3.7.0, Python 3.10 or newer, async client): https://pypi.org/project/caldav/
- python-caldav limits per server (Google untested, iCloud no tasks and `get_object_by_uid` broken,
  Baikal date-range todo search): https://caldav.readthedocs.io/v3.2.0/about.html
- python-caldav `search`, `get_objects_by_sync_token`, `get_todos`, `add_todo`:
  https://caldav.readthedocs.io/v3.2.0/caldav/collection.html
- icalendar 7.x: https://pypi.org/pypi/icalendar/json
- libecal (Client, ClientView, Component, instance generation):
  https://gnome.pages.gitlab.gnome.org/evolution-data-server/libecal/
- EDS backend factory (events, tasks, memos):
  https://raw.githubusercontent.com/GNOME/evolution-data-server/master/src/calendar/libedata-cal/e-cal-backend-factory.c
- GNOME Calendar Flatpak manifest (bundled EDS, talk-names, `login1`):
  https://raw.githubusercontent.com/flathub/org.gnome.Calendar/master/org.gnome.Calendar.json and
  https://github.com/flathub/org.gnome.Calendar
- `gir1.2-ecal-2.0` in Debian: https://packages.debian.org/sid/gir1.2-ecal-2.0
- Arch `evolution-data-server` file list: https://archlinux.org/packages/extra/x86_64/evolution-data-server/files/
- Fedora EDS versions: https://packages.fedoraproject.org/pkgs/evolution-data-server/evolution-data-server/
- Google OAuth for installed apps (loopback, PKCE, no incremental authorization):
  https://developers.google.com/identity/protocols/oauth2/native-app
- Google device flow scope list: https://developers.google.com/identity/protocols/oauth2/limited-input-device
- Google Calendar `events.insert` (scopes, `start.date`, `extendedProperties.private`,
  `sendUpdates`): https://developers.google.com/workspace/calendar/api/v3/reference/events/insert
- Google Calendar `events.list` (`syncToken` cannot be combined with `timeMin`, `timeMax`,
  `updatedMin`, `orderBy`), `calendarList.list` scopes, `events.patch`, and conditional updates:
  https://developers.google.com/workspace/calendar/api/v3/reference/events/list ,
  https://developers.google.com/workspace/calendar/api/v3/reference/calendarList/list ,
  https://developers.google.com/workspace/calendar/api/guides/version-resources
- Notification categories and hints, sound naming (`alarm-clock-elapsed`), Flatpak sandbox
  permissions, python-caldav 3.2.0 `about` and `collection` pages, PyPI JSON for `caldav` and
  `icalendar`, Debian file lists for `gir1.2-ecal-2.0` and `gir1.2-edataserver-1.2`, Ubuntu package
  search for `evolution-data-server`, Microsoft Graph `calendarView`:
  https://specifications.freedesktop.org/notification/latest/categories.html ,
  http://specifications.freedesktop.org/sound-naming/latest/ ,
  https://docs.flatpak.org/en/latest/sandbox-permissions.html ,
  https://packages.debian.org/sid/amd64/gir1.2-ecal-2.0/filelist ,
  https://learn.microsoft.com/en-us/graph/api/user-list-calendarview?view=graph-rest-1.0
- Google Tasks REST: https://developers.google.com/tasks/reference/rest and
  https://developers.google.com/workspace/tasks/reference/rest/v1/tasks
- Planify (Todoist, Nextcloud, CalDAV): https://flathub.org/apps/io.github.alainm23.planify
- Desktop Notifications spec 1.3: http://specifications.freedesktop.org/notification/latest/
- Notification portal, version 2: https://flatpak.github.io/xdg-desktop-portal/docs/doc-org.freedesktop.portal.Notification.html
- GNOME Shell notification behaviour: https://blogs.gnome.org/shell-dev/?p=3094
- Background portal: https://flatpak.github.io/xdg-desktop-portal/docs/doc-org.freedesktop.portal.Background.html
- Secret portal: https://flatpak.github.io/xdg-desktop-portal/docs/doc-org.freedesktop.portal.Secret.html
- `clock_gettime` (monotonic clock stops in suspend): https://www.man7.org/linux/man-pages/man2/clock_gettime.2.html
- logind `PrepareForSleep`: https://www.freedesktop.org/software/systemd/man/latest/org.freedesktop.login1.html
- MPRIS: https://specifications.freedesktop.org/mpris/latest/
- vdir format: https://vdirsyncer.pimutils.org/en/stable/vdir.html
- Obsidian data storage: https://obsidian.md/help/data-storage
- Joplin Data API: https://joplinapp.org/help/api/references/rest_api/
- Nextcloud Notes API v1: https://github.com/nextcloud/notes/blob/main/docs/api/v1.md
- Microsoft Graph To Do task: https://learn.microsoft.com/en-us/graph/api/resources/todotask?view=graph-rest-1.0
- Create To Do task (delegated permissions): https://learn.microsoft.com/en-us/graph/api/todotasklist-post-tasks?view=graph-rest-1.0
- List events: https://learn.microsoft.com/en-us/graph/api/user-list-events?view=graph-rest-1.0
- Microsoft identity auth-code flow: https://learn.microsoft.com/en-us/entra/identity-platform/v2-oauth2-auth-code-flow

Read from the repository at `afe1e35`: `service/assistant/outbox.py`,
`service/assistant/verified_reminders.py`, `service/assistant/today.py`,
`service/assistant/scheduler.py`, `service/assistant/reminders.py`,
`service/google_calendar_source.py`, `service/tools/notes_write.py`,
`service/tools/timers_alarms.py`, `app/Sources/HarborApp/CalendarMove.swift`,
`app/Sources/HarborApp/ReminderActionLedger.swift`, `app/Sources/HarborApp/DayCalendarSync.swift`.

## Alternatives considered

- **One provider only (Google or CalDAV).** Leaves Outlook-only, Nextcloud-only and offline users
  with nothing. CalDAV cannot do Google well (the library says Google is untested); the Google API
  alone loses the self-hosting audience.
- **A single Swift provider in the Linux UI.** DESIGN.md puts providers in the service so they run
  with no shell, and the validators and ledger are Python already.
- **EDS as the only backend.** Absent or fragile on KDE, COSMIC, wlroots and Flatpak. It is an
  accelerator, not the base.
- **Microsoft Graph deferred to a later release (the research's choice).** It needs an Entra app
  registration and consent handling, and Outlook.com and Exchange Online are not reachable over
  CalDAV, so Graph is the only direct path. DESIGN.md section 6 puts Graph calendars in v1, so
  Graph events are v1 here and To Do is later.
- **Receipts, ledger and Day-plan settings under `~/.local/state/harbor` and `~/.config/harbor`
  (the research's choice).** DESIGN.md section 8 keeps `~/.moe` as the data root in v1 because the
  security code checks its owner and mode and the vault mounts over it. The files stay under
  `~/.moe`; only logs and sockets move.
- **Service posts notifications and subscribes to logind itself (the research's choice).**
  DESIGN.md section 3 relays notifications through the shell and detects sleep with the clock
  difference plus the shell's logind signal. The service-side notification path would only serve a
  headless mode, which is later.
- **A `0600` file as the last-resort token store, and the `keyring` package (the research's
  choice).** DESIGN.md section 8 uses a pure-Python Secret Service client and an encrypted file
  with a passphrase; it never falls back to a plain file.
- **`Gio.Notification` for delivery.** It picks the portal or the freedesktop interface itself.
  DESIGN.md names the two interfaces directly so the shell can check capabilities and set
  `category`, `resident` and `expire_timeout`; kept as the fallback if that proves fragile.
- **Raw D-Bus to EDS, or reading Evolution's cache files.** Private, versioned, and with no change
  notification.
- **`gnome-calendar` or `korganizer` command lines.** No stable create-event command; no read-back.
- **Writing events as `.ics` into a vdir only.** Kept as a provider, but nothing syncs unless the
  user runs a syncer.
- **Series edits in v1.** Highest chance of silent data loss across servers; wait for soak time.
- **Refusing all moves in v1.** Cancel and Move are a headline Day feature, and non-recurring events
  without invitees are the safe majority.
- **Todoist in v1.** Proprietary account; its API was not read.
- **Reading Planify's or Errands' databases.** Private, sandboxed storage.
- **The Obsidian Local REST API plugin.** Needs Obsidian running with a plugin and a self-signed
  certificate; reading the folder works with Obsidian closed.
- **Hard-deleting notes.** No recovery.
- **Google Tasks as the default list.** It cannot store a time of day. CalDAV VTODO and EDS can.
- **Only Harbor-only reminders.** Valid and kept as the floor, but nothing reaches the user's phone.
- **`systemd-run` timers instead of the existing engine.** They cannot wake the machine without
  privileges, duplicate the JSON-persisted engine, and need systemd.
- **`notify-send` for delivery.** Absent in Flatpak, no action callbacks.
