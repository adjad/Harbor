# Mail

This page covers how Harbor on Linux reads, remembers, replies to and sends email. It is the
detail behind the Mail rows of [DESIGN.md](../DESIGN.md) sections 6 and 10.
In one line: Harbor talks to the mail provider directly (Gmail API, Microsoft Graph, IMAP and
SMTP), holds its own credentials, sends from inside the service with no shell needed, and reads
no other mail app's storage.

Status: proposed, not built. Items marked "(NP n)" point to the numbered list in
[Not yet proven](#not-yet-proven).

## Today on macOS

Two read paths meet in one Python cache.

- **Apple Mail path, owned by the Swift app.** macOS privacy grants (Automation, Full Disk
  Access) belong to the app, not the Python child. `app/Sources/HarborApp/MailReader.swift`
  scripts Mail through `NSAppleScript` every 5 minutes (headers, 200 per account), 15 minutes
  (raw bodies) and 30 minutes (two-year history). When Mail is closed,
  `MailDBReader.swift` reads Mail's `Envelope Index` SQLite file and `Accounts4.sqlite`.
  `MailRecache.swift` opens Mail hidden to refetch. `MailMemoryReader.swift` answers the
  service's `mail_memory_read` hub events from the index and the `.emlx` files. Results go to
  `POST /assistant/sync/emails` as control-character-separated records.
- **Gmail path, pure Python.** `service/gmail_source.py` uses a Desktop OAuth client, a
  `127.0.0.1:<random port>` redirect, PKCE and Gmail and Calendar read scopes plus one write scope
  (Google Tasks), then fills the same three caches through `cache_external_emails` in
  `service/tools/email_tools.py`. Gmail alone feeds Brief, summaries, search and attachments, with
  no Mail app.
- **Sending and mailbox changes go one way.** Tools call `outbox.request()`
  (`service/assistant/outbox.py`), which publishes a hub event on the `/assistant/events`
  stream. `OverlayModel.swift` hands it to `OutboundSender.swift`, which runs AppleScript
  (`MailReplyScript.swift`) and posts `/assistant/action_result`. With no subscriber the
  result is `not_attempted`.
- **Gmail is read-only today.** There is no Gmail send, reply, forward, archive or flag path.
  A Gmail-only account gets `can_send: false` from
  `service/assistant/email_reply_api.py::_envelope_view`, and the Brief offers "Open in Gmail".
- **Safety, all plain Python, all kept.** `email_send`, `scheduled_send` and `messages_send`
  are always-confirm in `service/safety/policy.py`. Brief replies carry an HMAC-sealed,
  single-use, 30-minute envelope. Scheduled sends are claimed before sending and a crash becomes
  `unknown`, never a resend (`service/assistant/outbound_queue.py`, `scheduler.py`).
- **Mail memory** (`service/mail_memory/`, the 90-day walk behind reminder suggestions and
  profile facts) has only the Apple Mail source. A Gmail-only Mac user gets none of it.

## Decisions

State is one of: works, works with a limit, hidden when unavailable, later, dropped.

| Feature | macOS today | Linux | State |
|---|---|---|---|
| Read Gmail (headers, history, bodies, sent, folders, spam) | Gmail API, plus Apple Mail | Same `gmail_source.py` code, sync started whatever the inference profile | works |
| Connect Google | Loopback OAuth, `NSWorkspace.open` | Same flow; browser opened by OpenURI portal, then `xdg-open`, then `gio open`, then show-URL | works with a limit (headless needs a paste step, NP 1) |
| Google consent choice | Read scopes for Gmail and Calendar, plus the Tasks write scope | Three scope sets offered at connect time: read only; plus send; plus calendar, tasks and contacts writes | works with a limit (restricted scope, 7-day tokens in testing mode) |
| Microsoft accounts (Outlook.com, Microsoft 365) | Through Apple Mail | New Graph provider, Harbor's own OAuth | works with a limit (work tenants may block an unverified app, NP 8) |
| IMAP and SMTP accounts (Fastmail, iCloud, Yahoo, Proton Bridge, self-hosted) | Through Apple Mail | New stdlib provider, app password or XOAUTH2 | works with a limit (polling only, app passwords needed) |
| Read Apple Mail's own storage (AppleScript, index, recache, history merge) | `MailReader`, `MailDBReader`, `MailRecache`, `MailHistoryMerge` | Not ported | dropped |
| Read another mail app's storage or tokens (GNOME Online Accounts, Evolution, Akonadi, Thunderbird) | n/a | Not read | dropped |
| Local Maildir reader (mbsync, offlineimap) | n/a | Read-only reader on a user-chosen folder | later |
| Prefill add-account form from GNOME Online Accounts (non-secret fields) | n/a | Optional, native GNOME installs only | later |
| Token and password storage | Keychain via `/usr/bin/security` | Secret Service, else a passphrase-encrypted file; never a plain file | works with a limit (no keyring on bare sessions) |
| Sync loop | Started only for local-engine or parity profiles | One loop for all providers, always on | works |
| Mail memory | Apple Mail only | Rebuilt on the providers, same `read_index`/`read_body` contract | works with a limit (stands down in cloud-only mode, as today; idle gating may read "never away"; Accept needs the reminders subsystem) |
| Sent-mail read and archive search for Ask (`read_sent`, `read_archive` on the same bridge) | Apple Mail through the hub | Same bridge functions, served by the providers | works with a limit (see "Mail memory") |
| Attachments: list, fetch, read | Gmail, plus Apple Mail copies | Gmail, Graph, IMAP legs; reader child in `harbor-jail` | works with a limit (HEIC, AVIF, RAW and audio attachments need a `sips` and `afconvert` replacement from the voice-vision subsystem) |
| Attachment reading with no working sandbox | Runs unsandboxed off the Mac | Refused | hidden when unavailable |
| OCR of image attachments | Apple Vision | Vision-model fallback, Tesseract where the OCR subsystem provides it | works with a limit |
| Send new email | Apple Mail AppleScript | In-service executor: Gmail API, Graph, SMTP | works |
| Send, reply, forward on an account without send permission | n/a | Tools return `not_attempted`, reason `scope_missing`, with an "Allow sending" card | hidden when unavailable |
| Scheduled sends, daily self-plan email | Needs the app connected | Fire from the service; window and `missed` rules unchanged | works |
| Reply in thread, Brief composer | Mail builds a compose window and Harbor checks it | Harbor builds the envelope; provider read-back is the receipt | works |
| Forward | Mail forward, receipt checked | MIME built in Python; read-back receipt | works |
| Draft email | Mail compose window | Email portal, `xdg-email`, else a Harbor draft card | works with a limit (needs a mail handler for the portal route) |
| Triage (archive, read, flag) on Microsoft and IMAP accounts | Apple Mail | Graph `PATCH` and move; IMAP `STORE` and `UID MOVE` | works |
| Triage on a Gmail API account | Apple Mail only | Needs `gmail.modify`, which is not one of the three consent choices | later |
| Send confirmation, own-address guard, three result states | Python policy | Unchanged | works |
| Account registry, default sender, From choice | Apple Mail account ids | One registry across providers | works with a limit (aliases entered by hand) |
| Google Workspace MCP helper (`workspace-mcp` through `uvx`) | `BUNDLED_UVX` in the app bundle | Bundled `uvx`, pinned package | works with a limit (first enable downloads from PyPI) |
| Sender hardening, authentication results, digests, summaries, search | Python | Unchanged, plus a per-provider trust table | works with a limit (non-Google mail is "unauthenticated" until measured) |
| Recipient lookup by name | Apple Contacts | Provider contacts, then sent-mail correspondents, then vCard or CardDAV | works with a limit |
| Deep link to a message | `message://` | Webmail `https` links; none for generic IMAP | works with a limit |
| Permission and diagnostic copy | Automation, Full Disk Access wording | New reason kinds, no OS settings links | works |

## How

### Provider layout

Per [DESIGN.md](../DESIGN.md) section 3, providers live under `service/providers/`. Mail gets
`service/providers/mail/` with one protocol and three implementations:

```
service/providers/mail/
  base.py       Provider protocol, Account record, capability flags
  gmail.py      today's service/gmail_source.py, moved behind the protocol
  graph.py      new, httpx
  imap.py       new, stdlib imaplib and smtplib run through asyncio.to_thread
  maildir.py    later
  executor.py   MailExecutor: send, reply, forward, triage
  identity.py   account registry, sender choice
```

The protocol: `sync_headers`, `sync_history`, `sync_raw`, `sync_folders`, `sync_junk` (each ends
in `cache_external_emails(account, headers, history, raw, folders, junk)`); `sync_sent`, which
does not: Gmail keeps sent headers in a module dict that `sent_rows()` returns (rows of `ts`,
`to`, `subject`, `message_id`, `in_reply_to`, `account`), and the proactive "already answered"
check reads that, so every provider needs the same `sent_rows()` shape; `fetch_raw(message_id)`;
`attachment_parts`, `attachment_bytes`; the mail-memory reads in "Mail memory" below;
`find_contacts(query)`; `send(envelope)`; `triage(op)`; and `capabilities` (`read`, `send`,
`modify`, `contacts`).

Every provider writes through `cache_external_emails()` and reuses `header_line()` and
`raw_record()` from `gmail_source.py`, so `email_tools._compose_source()` merges rows as it does
today. `/assistant/sync/emails` stays only as an ingress for a later Maildir reader. Each provider
fills the message's To header: the proactive announcement rule (`service/proactive/announce.py`)
reads it through `to_header` to tell crowd mail that asks nothing from mail to the person, and
skips that signal when it is empty.

Two traps in that path. `cache_external_emails()` returns at once for an account that is not in
`email_tools._external_accounts`, and only `gmail_source.run()` fills that dict today, from
`gmail_source.connected_accounts()`. And `configure_external_accounts()` replaces the whole dict
on each call, so two provider loops that each pass only their own accounts would wipe each
other's. One registry has to call it once with every provider's accounts.

An account is `{id, address, kind: gmail|graph|imap|maildir, capabilities, scopes_granted,
default_sender}`. Identity addresses come from the provider (Gmail profile, Graph `/me`, the
IMAP login plus aliases the user types). The Mail-account picker and `mail_account_id` are
hidden on Linux. `send_identity()` returns the account itself when its capabilities include
`send`.

### Sync loop

In `service/main.py` (the block at lines 525 to 560), start the mail sync task on Linux whatever
the inference profile. It idles when no account is connected. Cadences and limits are today's:
headers 300 s, raw 900 s, history 1800 s, sent 120 s; 200 headers, 50 raw bodies plus the past
week up to 150, 2000 history rows, 730 days. Those are the local-profile numbers. When
`cloud_everything_active()` is true, which is the likely first Linux setup, `gmail_source`
uses larger ones (200 raw bodies, 30 days up to 600, 10,000 history rows over 3650 days, a
200,000-character body cap), with at most 150 and 200 fetches per pass; the other providers need
their own cloud-mode numbers. New: back off on HTTP 429 and 5xx using `Retry-After`, one lock
per provider (today it is one per account and part), and a "connected but stale" state in
diagnostics. On battery (UPower `OnBattery`) the headers cadence doubles.

### Gmail: connect and consent

The backend flow in `gmail_source.begin_authorization` stays: Desktop client, PKCE S256, `state`
check, `access_type=offline`, `prompt=consent`, listener on `127.0.0.1` port 0, redirect
`http://127.0.0.1:<port>`. The build writes `service/google_oauth_client.json` from
`HARBOR_GOOGLE_OAUTH_CLIENT` into the Linux payload as it does for the Mac bundle.

`CONSENT_SCOPES` (currently a tuple at `service/gmail_source.py:98`) becomes a function of the
choice made at connect time, because adding a scope later is a full new consent that replaces the
refresh token:

What the loopback answer does and doesn't protect. The address of the consent page carries `state`
and the code challenge, and `xdg-open` puts that address on a command line, which other users of
the same computer may be able to read (`/proc/<pid>/cmdline`). With it, another user or program
can end a sign-in that is open, or answer it with a code for their own Google account, made for
the same challenge; Harbor would then connect that account, and shows its address. They can't
get the person's token or read their mail: the verifier never leaves Harbor, and a caught code is
worth nothing without it. Until a connection shows the right `state`, it changes nothing.

Ending a sign-in at Google ends more than that one. Google's revoke call takes back everything the
person granted to the Google project, for all of its clients, so it also signs them out of Harbor
on a Mac that uses the same project. Nothing Google answers shows whether there is such a sign-in.
So Harbor asks Google to end one only when the person disconnects or resets Harbor. A sign-in that
fails half-way is not ended: its token is dropped, and the person is told that Google may list
Harbor and that removing it there disconnects their other computers too. If Harbor stops, or the
store fails, after the token was stored and before `gmail.json` names the account, the token is
listed under `unused_in_store` and deleted on the next start, again without asking Google. The
confirmations before Disconnect and Reset say that the other computers are signed out too
(`disconnect_note` and `reset_note` in the status, with Harbor's built-in Google app).

| Choice | Gmail scopes | Other scopes |
|---|---|---|
| Read | `https://www.googleapis.com/auth/gmail.readonly` | Read-only calendar, Drive, Contacts and Tasks, and changing Google Tasks; never Docs, Sheets, Slides or Chat |
| Read and send | `gmail.readonly`, `gmail.send` | Same |
| Read, send, and calendar, tasks and contacts writes | `gmail.readonly`, `gmail.send` | Same, with the calendar, tasks and contacts write scopes that the calendar and contacts subsystems need |

`gmail.send` is a sensitive scope; `gmail.readonly` is restricted. Granted scopes are stored per
account in `gmail.json` (the status already reports `workspace_declined`). Each executor checks
them before it acts. A missing scope returns `not_attempted`, reason `scope_missing_send`, and
the card offers "Allow sending", which restarts the whole consent (a full new consent replaces
the refresh token; `login_hint` and the generation fencing in `_finish()` already exist).
Submit Google's verification with the send scope in the first review, since adding a restricted
scope later may trigger reassessment (NP 5).

Until the built-in client is verified, three routes work: the built-in client in testing mode
(100 test users, refresh token dies after 7 days; the code already marks `auth_expired` and emits
`google_signin_expired`), the user's own Cloud client (Settings, Google, Advanced, which exists),
and IMAP with an app password, which needs no verification. The connect screen says which
applies.

### Opening the browser

`POST /assistant/gmail/connect` still returns `{auth_url}`. The shell checks the host is
`accounts.google.com` (as `NotchConnectGoogle.swift` does) and opens it in this order:

1. `org.freedesktop.portal.OpenURI.OpenURI(parent_window, uri, options)` with the activation
   token the shell holds.
2. `xdg-open <url>`, then `gio open <url>`, when no portal answers.
3. If no display variable is set, or both fail: show the URL with a Copy button and a field
   "paste the address of the page you land on". That field would feed `_finish()` (NP 1). It
   is new code, not a hook that exists: the PKCE verifier, `state` and redirect live in the
   closure of `begin_authorization`'s `handle()`, and `_pending_flow` keeps only the listener.
   They must be stored on the flow and a `complete_from_pasted_url()` added. The listener also
   times out after 300 s by default. Google's device-code flow cannot replace it: its scope list
   has no Gmail scope.

Do not use a custom URI scheme or an embedded web view; Google rejects both.

### Microsoft Graph

Authorize at `https://login.microsoftonline.com/common/oauth2/v2.0/authorize` (use `/consumers`
or `/organizations` to narrow), PKCE, redirect `http://127.0.0.1:<port>`, scopes
`offline_access User.Read Mail.ReadWrite Mail.Send Contacts.Read`. Entra app registration:
"personal accounts and any organizational directory", public client. Microsoft's redirect-URI
page says the Azure portal box rejects an `http` redirect on `127.0.0.1`, so that one has to be
added through the app manifest (`replyUrlsWithType`); `http://localhost` is accepted and
`[::1]` is not supported. That page says the port is ignored when matching "localhost redirect
URIs" and does not say the same for `127.0.0.1` (NP 8): register `http://localhost` and
send `http://localhost:<port>` unless a test shows `127.0.0.1` matches on any port.

| Need | Call (base `https://graph.microsoft.com/v1.0`) |
|---|---|
| Incremental read | `GET /me/mailFolders/{id}/messages/delta` per folder (delta is per folder; `$select` must be on the first call; its `Prefer` header is documented as `odata.maxpagesize` only, so ask for body text with a separate `GET` carrying `Prefer: outlook.body-content-type`). It also returns `@removed` and read-state events, which the cache must handle. Least privilege `Mail.ReadBasic`. |
| Raw MIME | `GET /me/messages/{id}/$value` |
| Send, new mail | `POST /me/messages` (draft), read the draft back, compare to the approved envelope, `POST /me/messages/{id}/send`. Not `POST /me/sendMail`, which returns 202 with no id and so gives no receipt. |
| Reply, reply all, forward | `createReply`, `createReplyAll`, `createForward`, then the same read-back and send |
| Triage | `PATCH` `isRead` and `flag`; `POST /move` to the `archive` well-known folder |
| Attachments | `GET /me/messages/{id}/attachments/{aid}/$value` |
| Contacts | `GET /me/contacts` |

Headless sign-in can use Microsoft's device-code flow, which needs no redirect (the app
registration must allow public client flows). The IMAP route is the fallback: scopes
`https://outlook.office.com/IMAP.AccessAsUser.All` and `https://outlook.office.com/SMTP.Send`,
XOAUTH2. Hosts differ by account type: `outlook.office365.com:993` for IMAP on both, and
`smtp.office365.com:587` for SMTP on Microsoft 365 but `smtp-mail.outlook.com:587` for
Outlook.com (Microsoft's Outlook.com settings page). Outlook.com users must also switch IMAP on
in their web settings. Exchange Online will turn SMTP AUTH Basic off by default for existing
tenants at the end of December 2026, and admins can switch it back on, so it is a fallback, not
the plan. Work and school tenants may block an unverified multi-tenant app at consent;
publisher verification needs a Partner account (NP 8).

### IMAP and SMTP

Stdlib only, run with `asyncio.to_thread`.

- **Add account:** address, then a preset by domain (iCloud `imap.mail.me.com:993` and
  `smtp.mail.me.com:587`, which need an app-specific password; Yahoo; Fastmail; Proton Bridge
  on `127.0.0.1` with its default ports 1143 for IMAP and 1025 for SMTP, both STARTTLS unless
  the user switched Bridge to SSL), else autoconfig
  (`/.well-known/autoconfig/mail/config-v1.1.xml` on the domain, then Mozilla's ISP database),
  else manual host and port.
- **TLS:** `imaplib.IMAP4_SSL(host, 993, ssl_context=ssl.create_default_context())`. Always pass
  the context; the default does not verify certificates. STARTTLS on 143 only when the server
  offers it. Proton Bridge uses a self-signed certificate and, by default, plain connection plus
  `STARTTLS` on 1143 and 1025, so that preset uses `IMAP4` then `starttls()` (and `SMTP` then
  `starttls()`) with a context that checks the pinned fingerprint instead of the chain.
- **Auth:** `LOGIN` with the stored app password, or `authenticate("XOAUTH2", callback)`.
- **Folders:** RFC 6154 SPECIAL-USE (`\Sent`, `\Junk`, `\Archive`, `\Trash`), then localized
  names.
- **Headers:** `SEARCH SINCE`, then `UID FETCH ... BODY.PEEK[HEADER.FIELDS (...)]`. Track
  `UIDVALIDITY` and the highest UID per folder; a changed `UIDVALIDITY` resets that folder.
  Bodies with `BODY.PEEK[]`, capped as `raw_record` expects.
- **No IDLE.** The service bundles CPython 3.13 (DESIGN.md section 9) and `imaplib.idle()` is
  3.14 and later, so v1 polls on the cadences above. Freshness is up to 5 minutes, as on the Mac.
- **Send:** `smtplib.SMTP(host, 587)` with STARTTLS, or `SMTP_SSL(host, 465)`. Then `IMAP APPEND`
  the message to `\Sent`, because iCloud, Fastmail and Proton Bridge do not file it themselves
  (NP 6). Offer SMTP only through the account's own provider; a foreign host breaks SPF and
  DKIM alignment and lands in spam.
- **Triage:** `STORE` for `\Seen` and `\Flagged`; `UID MOVE` (RFC 6851) to `\Archive`, else
  `COPY` plus `\Deleted` plus `EXPUNGE`. Archive on a Gmail account reached over IMAP moves the
  message to All Mail, which is close to, not the same as, removing the Inbox label.

Google app passwords need 2-Step Verification and may not be available for work or school
accounts, accounts with only security keys, or Advanced Protection. Microsoft ended Basic
authentication for Outlook.com on 16 September 2024, so a Microsoft IMAP or SMTP account has to
use XOAUTH2; whether an app password still works there is not confirmed (the Outlook.com
settings page still mentions one; NP 8).

### Token and password storage

`service/config/google_tokens.py` stops calling `/usr/bin/security`. The same adapter stores
Microsoft refresh tokens and IMAP passwords. The backend belongs to the credentials subsystem
([security-credentials-vault](security-credentials-vault.md)); what Mail needs from it:

1. Secret Service item with attributes `{application: harbor, account: google:<sha256(email)>}`
   (today's Keychain service is `com.harbor.google` and the account name is the same
   `google:<sha256 of the lowercased address>`, so the `fingerprint` and
   `refresh_token_store` markers in `gmail.json` carry over).
   A locked collection or a missing bus name falls to step 2 after a timeout, with an
   "unlock failed" state, not a hang.
2. An encrypted file unlocked by a passphrase asked at launch (DESIGN.md section 8).
3. No plain-file step. If neither works, sign-in is refused and the card says why.

Today only the refresh token goes to Keychain; `client_secret` is always in `gmail.json`, on the
Mac too, and the Workspace helper keeps its own copies under `~/.moe/mcp.json` and
`~/.moe/google_workspace/credentials`. This design moves all of them into the same store,
which is new work, not a Linux-only repair. Keep the
`fcntl` lock on `~/.moe/gmail.json.lock`. Check the `MOVE_HOLD_S` retry logic against Secret
Service, since it assumes Keychain moves (NP 3).

### The send executor

`service/providers/mail/executor.py` answers `send_email`, `reply_to_email`,
`prepare_email_reply`, `forward_email`, `mark_email_read`, `archive_email` and `flag_email`
in-process and returns the same `/assistant/action_result` shape. In `outbox._request`, route
these types to it before the `app_connected()` check when the account is Harbor-held. The shell
keeps only `draft_email`. Scheduled sends therefore fire with the card closed.

- **MIME:** stdlib `email.message.EmailMessage`, UTF-8, plain text plus a minimal HTML part,
  `Message-ID` of the form `<uuid@host>`.
- **Gmail:** `POST https://gmail.googleapis.com/gmail/v1/users/me/messages/send` with
  `{"raw": <base64url of the RFC 5322 message>, "threadId": ...}`. Accepted scopes include
  `gmail.send`.
- **Graph:** draft, read back, send (above).
- **SMTP:** as above.
- **`send_email` gains an `account` argument** (default: the user's chosen sender).
  `_own_address_guard` (`service/tools/action_tools.py:348`) checks every connected identity and
  the aliases the user entered.

Result states keep their meaning. `not_attempted` only when nothing could have reached the
server:

| Transport | `succeeded` | `not_attempted` | `unknown` |
|---|---|---|---|
| Gmail API | HTTP 200 with a message id | No token, scope missing, refresh failed, HTTP 4xx rejection | Timeout, reset or 5xx after the request body began |
| Graph | 202 from `/send` after a verified draft | Same list; draft differs from the approved envelope | Timeout or 5xx after `/send` began |
| SMTP | 250 after `DATA` | Connect or AUTH failure, 5xx before `DATA`, no `\Sent` target when required | Any error after `DATA` began |

Never retry. Claim before sending and treat a crashed claim as `unknown`, as
`outbound_queue.py` does. For SMTP the card says "send status unconfirmed, check Sent" because
that window is wider than on the Mac. Refusal copy: "not connected", "scope missing",
"sign-in expired"; `outbox._automation_refusal` and its System Settings wording go.

### Reply, forward and the receipt

`email_reply_api.py` (draft, sealed envelope, `confirm` status, audit log) is unchanged. The
native "prepare" step that asked Mail to build and discard a window becomes a pure function.

- **Reply envelope:** `From` is the chosen identity; `To` is `Reply-To`, else `From`; `Cc` for
  reply-all; `Subject` is `Re: ` added once; `In-Reply-To` is the original `Message-ID`;
  `References` is the original `References` plus that id; `threadId` for Gmail. Gmail threads
  only when `threadId`, `References` and `In-Reply-To` and the subject all line up.
- **One forward, one email:** `action_tools.settle_send` fetches the original before the card (`executor.prepare_forward`)
  and seals the mailbox's own id, the account and a fingerprint. `forward_email` fetches that id again and compares. It
  never searches by `Message-ID` after the card, because anyone can send a second email with the same one. Different
  emails with one `Message-ID` get no card.
- **Nothing starts late:** `Commit.begin()` also asks the action's `executors.Start`. Once `outbox.request` has answered,
  nothing can start, and the answer is "nothing was done" instead of `unknown`. A send that hasn't started after 40 s stops and says nothing was sent.
- **Domains:** IDNA 2008, and only a name that converts back to exactly what was shown (`domains.py`).
- **Check on send:** the sealed envelope is what is sent, so "send equals approved" is a
  comparison of two values in Python.
- **Receipt:** after send, read back `From`, `To`, `Cc`, `Subject` and the thread (Gmail
  `messages.get` with `format=metadata`; Graph the draft; IMAP the appended copy). A mismatch is
  `unknown` and is never resent (NP 7).
- **Forward:** fetch the original with `fetch_raw`, build `Fwd: ...` with the original as a
  `message/rfc822` part by default, or inline with attachments copied (a setting). The Mac limit
  "a note drops attachments" does not apply. Pre-send reasons `not_found`, `recipients_changed`,
  `identity_changed` (`outbox._PRE_SEND_CHECKS`, which also has `lost_original` and
  `note_drops_attachments`; the last two are Mail behaviours and go) become `not_attempted` from
  Python. Add a size
  check that returns `not_attempted` before sending too large a message.
- **Open links:** `open_url()` returns the Gmail web link as today, Graph's `webLink` for
  Microsoft, and nothing for generic IMAP (the card shows Copy reply).
  `service/proactive/executor.py::_own_open_url` moves from two accepted shapes to an `https`
  host allowlist: `mail.google.com/mail/u/`, `outlook.live.com/`, `outlook.office.com/`,
  `outlook.office365.com/`. Everything else is still dropped.

### Draft email

The shell receives the existing `draft_email` event and calls
`org.freedesktop.portal.Email.ComposeEmail(parent_window, options)` with `addresses`, `cc`,
`bcc`, `subject`, `body`, optional `attachment_fds` and `activation_token`. Without a portal,
run `xdg-email --subject S --body B --cc C to`. If no `mailto:` handler is registered or the
body is too long for a URL, show Harbor's draft card with Copy and "Send from Harbor", which goes
through the normal always-confirm send. `draft_email` stays outside the confirm set and has no
outbound state: Harbor cannot tell whether the user sent it. No server-side drafts for Gmail
(`gmail.compose` is a second restricted scope); Graph drafts need no extra scope and are an
option later.

### Mail memory

Reimplement `service/mail_memory/bridge.py` in Python over the providers, no hub round trip.
`runner`, `extract`, `importance`, `store` and `profile_facts` stay. The contract is unchanged:
`read_index(days, timeout)` returns `(rows, capped)` with rows of `{rowid, account, box
("inbox" or "sent"), ts, sent_ts, message_id, conversation_id, subject, sender, sender_name,
bulk, category (0 to 3, or -1), rfc_message_id}`, so providers need a stable integer `rowid`
(IMAP: a per-account counter keyed on folder, `UIDVALIDITY` and UID). `read_body(rowid,
timeout)` returns `(raw bytes or None, reason)`; the 262,144-byte cap is today applied in the
Swift reader (`MailMemoryReader.maxBodyBytes`), so the Python side must apply it.

The same module also serves callers outside mail memory, and none of this is Gmail-only:
`read_sent(days)` (at most 31 days; `tools/email_tools.py`, `proactive/sources.py`),
`read_archive(terms, since, until, limit)` (mail outside Inbox and Sent, for `view_emails`
searches; at most 5 terms and 50 rows), `read_attachment_index` and `read_attachment`
(`mail_attachments.py`, `attachment_index.py`), `read_message_attachment_*` (Messages, in the
messages subsystem) and `recognize_text`. `personal_style.py`, `behavior_runtime.py` and
`proactive/draft_context.py` call `read_index` and `read_body`. Each needs a provider-backed
implementation or an explicit "not available" state; for Gmail, `gmail_source.search_all_mail`
and `find_by_rfc_id` already exist.

- Gmail: `users.messages.list` with `q=after:<epoch>` and the Promotions, Social and Forums
  exclusions, then `messages.get(format=raw)`, paced under the per-user quota.
- IMAP: `UID SEARCH SINCE`, `BODY.PEEK[]`. Graph: delta, then `/$value`.
- The walk is paced and resumable; the "mail profile facts never go to the cloud" rule is
  unchanged.
- **Power and idle:** `runner._power()` returns three values: on AC, battery percent, and Low
  Power Mode. On Linux: `OnBattery` on `org.freedesktop.UPower` (a daemon property); the
  percent from the `Percentage` property of the battery device, or of UPower's display
  device (there is no `PercentageLow` property); Low Power Mode from power-profiles-daemon's
  `ActiveProfile == "power-saver"` (system bus name `org.freedesktop.UPower.PowerProfiles` since
  version 0.20, else `net.hadess.PowerProfiles`). With none of these, AC and not low, as today.
  `runner._hid_idle_s()` takes idle from the shell, which owns the Wayland connection (see
  [activity-power-notifications](activity-power-notifications.md)). The walk only asks "idle at
  least `AWAY_AFTER_S` (600 s)?", so a threshold source is enough: `ext-idle-notify-v1` reports
  only `idled` and `resumed` for a timeout the client picks, never a number of seconds, so the
  shell registers one 600-second notification and reports 600 or more while it is idle. Sources,
  in order: GNOME's Mutter IdleMonitor (`org.gnome.Mutter.IdleMonitor`, `GetIdletime`, session
  bus, milliseconds; Mutter does not implement `ext-idle-notify-v1`), `ext-idle-notify-v1` on KDE,
  COSMIC and wlroots compositors, XScreenSaver on X11, then logind `IdleHint`, then "never
  away" (NP 9). Quiet hours still apply when idle is unknown.
- **Cloud-only stand-down:** `runner._stand_down()` refuses to run in a cloud-only profile
  unless cloud parity is on, and refuses any engine that is not Harbor's own managed one or on
  a loopback address (`config.endpoints.is_loopback` does not accept a Unix-socket URL, so the
  Linux engine must be flagged `managed`). Mail memory therefore does not run in cloud mode (M0). That keeps "mail profile facts never go to the cloud" true.
- `dates.month_first()` reads `locale.nl_langinfo(D_FMT)` for `LC_TIME` instead of running
  `defaults read`. Python only reads the user's locale after `locale.setlocale(LC_TIME, "")`,
  and the bundled interpreter may find no generated locale for the user's language, in which case
  it falls back to `C` (month first). The code must call `setlocale` and treat that fallback as
  "unknown" (NP 11).
- Accept writes `add_reminder`; it works only when the reminders subsystem exists
  ([calendar-reminders-notes](calendar-reminders-notes.md)).

### Attachments

`mail_attachments._fetch` becomes `provider.attachment_bytes(...)`, then an error. The "Mail
saved copy" leg is removed. IMAP: `BODYSTRUCTURE`, then `UID FETCH BODY.PEEK[<part>]`. Graph:
the `$value` call above. The 32 MB cap stays.

The reader child (`service/attachment_child.py`, launched from `service/documents.py`) runs
under `harbor-jail` ([system-tools](system-tools.md)): no network, read-only runtime, private
`tmpfs`, the one input file passed as an open descriptor, new session, dies with its parent.
`_self_test` must assert the child cannot read `$HOME` and cannot open a socket. That second
assertion holds under form A (bubblewrap, where unprivileged user namespaces work) with a new
network namespace. Form B (where bubblewrap cannot start) is Landlock for files plus a seccomp
filter that refuses creating or connecting AF_UNIX sockets and any other family the profile does
not allow, with `no_new_privs`. Landlock alone would not do: it limits TCP bind and connect from
ABI 4, UDP only from ABI 10, and never the creation of a socket. Form B is new and unproven (M6
exit test, NP 10). Where neither form works, attachment reading is refused and the tool is hidden
with a reason, never a silent unsandboxed run. Ubuntu 24.04 and later restrict unprivileged user
namespaces through AppArmor. The plan was for the `.deb` to install the profile that lets form A
run (the per-user archive cannot), naming the path `harbor-jail` runs `bwrap` from. **As built:**
no package carries an AppArmor profile yet (`SHIP_APPARMOR_PROFILE = False` in
`linux/packaging/build_packages.py`). Where the system's own profile lets bubblewrap start, as on
Ubuntu 26.04 on real hardware, the reader runs under form A; otherwise under form B.

OCR: `bridge.recognize_text(jpeg)` returns `(text, confidence)`, and `("", 0.0)` means "found no
text". It must not do that for "no OCR here". The Linux stub raises `BridgeError("recognize_failed")`,
which makes `mail_attachments` give up on OCR for that file and fall to the vision model, as it
does when the Mac app is not connected. If Tesseract ships, it replaces the stub and the
confidence floor (`_OCR_MIN_CONFIDENCE`) is re-tuned.

### Sender and authentication hardening

`service/mail_auth.py::authenticated` gains a table `provider -> trusted authserv-id patterns`:
Gmail `mx.google.com` (existing); Exchange Online and others only after real captures (NP 4);
generic IMAP trusted only when the authserv-id equals the account's own incoming domain and its
server added the header. Otherwise "unauthenticated", and sender-identity hardening stays
strict. This is safe but stricter than on a Mac with Gmail.

### Recipient lookup

`_resolve_recipient` (`service/tools/action_tools.py:808`) asks, in order: provider contacts
(`find_contacts`: Google People API with the `contacts.readonly` scope, asked for from then on; Graph
`Contacts.Read`), then Harbor's own correspondents (name, address, count, last seen) built from
the cached sent headers, then an imported `.vcf` or a CardDAV URL (`PROPFIND` and `REPORT` with
httpx; Fastmail, iCloud, Nextcloud). It still refuses ambiguous matches, and the confirmation
card shows the resolved address. The contacts store itself belongs to
[messages-contacts-phone](messages-contacts-phone.md).

### Workspace helper

`service/google_workspace.py::BUNDLED_UVX` resolves, in order: `<payload>/bin/uvx` (DESIGN.md
section 9 ships it), `$XDG_DATA_HOME/harbor/bin/uvx`, then `PATH`. Today the code accepts
only the `Contents/Resources/bin/uvx` layout and then `~/.local/bin`, `/opt/homebrew/bin` and
`/usr/local/bin`. `UV_CACHE_DIR`, `UV_TOOL_DIR` and `UV_PYTHON_INSTALL_DIR` stay under
`~/.moe/uv` (`google_workspace.UV_HOME`), because DESIGN.md section 8 keeps `~/.moe` as the
data root; keep the Python 3.12 pin and `workspace-mcp==2.2.0`. Error copy loses `brew install uv`. Its tools stay confirm-tier
(`mcp_action`) and are not a send path: they carry no Harbor envelope or receipt.

### Diagnostics copy

Same `diagnostics{available, reason, reason_kind, read_source}` contract. New `reason_kind`:
`not_connected`, `signin_expired`, `scope_missing_send`, `scope_missing_modify`,
`secret_store_locked`, `secret_store_unavailable`, `imap_auth_failed` (with an "app password
needed" hint per preset), `provider_rate_limited`, `sandbox_unavailable`. New `read_source`:
`gmail_api`, `graph`, `imap`, `maildir`. Removed: `mail_automation`, `full_disk_access`,
`mail_closed`, `mail_recaching`, every `x-apple.systempreferences` link and "Open Mail and let it
refresh". Actions: Connect, Reconnect, "Open provider security page" through OpenURI. Linux has
no per-app mail permission dialog to point at, so each message says what to do in full.

## By desktop

Everything except the browser hand-off, the secret store, the compose handoff and idle detection
is HTTPS, IMAP or SMTP from the service, and does not vary by desktop.

| Feature | GNOME Wayland | KDE Plasma Wayland | COSMIC | wlroots (Sway, Hyprland, niri, labwc) | X11 (Xfce, Cinnamon, MATE, i3) |
|---|---|---|---|---|---|
| Gmail, Graph, IMAP read and sync | works | works | works | works | works |
| Sign-in browser hand-off | works | works | works | works if `xdg-open` is present, else show-URL | works |
| Token store: Secret Service | works (gnome-keyring, or oo7 where the distro has moved to it; oo7 first-run problems reported, NP 3) | works (KWallet's Secret Service interface on; recent regressions reported, NP 3) | partial (default provider unconfirmed) | partial (only if the user installed one) | partial (gnome-keyring on Cinnamon and MATE; optional on Xfce) |
| Token store fallback: passphrase file | works | works | works | works | works |
| Send, reply, forward, receipt | works | works | works | works | works |
| Triage (Graph, IMAP) | works | works | works | works | works |
| Draft through Email portal or `xdg-email` | works with a `mailto:` handler | works with a `mailto:` handler | partial (depends on handler) | partial (often no handler; Harbor card) | works with a `mailto:` handler |
| Mail memory idle gating | Mutter IdleMonitor, UPower | `ext-idle-notify-v1` via shell | `ext-idle-notify-v1` via shell (listed for COSMIC; untested here) | `ext-idle-notify-v1` via shell (Wayfire lists only version 1) | XScreenSaver |
| Attachment reading in `harbor-jail` | works (Ubuntu 24.04 and later: form A with the `.deb`'s AppArmor profile, form B from the per-user archive) | works | works | works | works |
| Contacts lookup (provider and sent mail) | works | works | works | works | works |
| Maildir reader (later) | works | works | works | works | works |
| GNOME Online Accounts prefill (later) | works, native installs | n/a | n/a | n/a | partial (Cinnamon, MATE if installed) |
| Read a mail app's own store | none | none | none | none | none |

### By distro

Package names are from memory (NP 11); check them on each distro in the packaging matrix.

- **Ubuntu, Debian, Mint, Pop!_OS:** `xdg-utils`, `gnome-keyring`, `bubblewrap`, `upower`.
  Ubuntu 24.04 and later restrict unprivileged user namespaces through AppArmor; as built, no
  package installs a profile that lets `bwrap` run, so form B is used where the system's own
  profile does not let it start (see "Attachments"). Thunderbird is the default mail handler on Ubuntu.
- **Fedora, RHEL family:** `xdg-utils`, `gnome-keyring`, `bubblewrap`, `upower`. Evolution is the
  Workstation default mail handler. Fedora accepted a change targeted at Fedora 45 that
  replaces GNOME Keyring with the `oo7` Secret Service provider on the Fedora desktops that use
  it; whether it shipped as planned is not checked here (NP 3).
- **Arch, Manjaro:** `xdg-utils` is often missing on minimal window-manager installs, so the
  show-URL path must work. No keyring by default; the user installs `gnome-keyring` or `kwallet`.
- **openSUSE:** `gnome-keyring` on GNOME, KWallet on KDE.
- **Maildir users:** `isync` (mbsync) or `offlineimap`, if the Maildir reader ships.
- **Proton Mail:** the user installs Proton's Bridge (DEB, RPM, PKGBUILD); it needs a paid plan
  and a keyring.
- **Flatpak (after v1, a reduced edition):** needs `--share=network`; open URLs only through OpenURI; reaching the Secret
  Service by bus name needs `--talk-name=org.freedesktop.secrets` (not on Flatpak's
  sandbox-permissions page; NP 15); bubblewrap cannot run inside the sandbox (DESIGN.md section
  9), so attachment reading is hidden there unless Landlock plus a seccomp filter turns out to
  work inside it (NP 10).

## Dropped

| Feature | Reason | What the user gets |
|---|---|---|
| AppleScript reader, Envelope Index reader, `MailRecache`, `MailHistoryMerge` | Tied to Apple Mail's scripting, schema and Full Disk Access; Linux has no equivalent third parties may use | Provider sync (Gmail, Graph, IMAP) writes the caches directly. There is no "mail closed" state. |
| Reading GNOME Online Accounts, Evolution, Akonadi or Thunderbird stores or tokens | No stable external mail API in any of them; private and changing schemas; per desktop; Online Accounts tokens are minted for GNOME's client with wider scope than Harbor asks for, and reaching them from a Flatpak punches a hole in the sandbox | Harbor's own accounts. The four mail apps still work as compose handlers through the Email portal. |
| `message://` deep links, Automation and Full Disk Access copy, `mail_automation`, `full_disk_access`, `mail_closed`, `mail_recaching` | No Linux meaning | New reason kinds; webmail links |
| Apple Vision OCR through the bridge | Swift only | Vision-model fallback; Tesseract where the OCR subsystem ships it |
| Dependence on a hub subscriber to send | Scheduled sends would stop when the shell is closed | In-service executor; the shell handles only `draft_email` |
| Gmail over IMAP with `mail.google.com` scope | The broadest restricted scope; Gmail API covers the need with narrower ones | Gmail API with the scopes above |
| Gmail triage through `gmail.modify` in v1 | A second restricted scope, and not one of the three consent choices in DESIGN.md section 6 | Triage works on Microsoft and IMAP accounts; Gmail users can open the message in Gmail. Revisit with the choice list (see Alternatives considered). |

## Alternatives considered

- **Consent choice with `gmail.modify` (research option).** Research proposed three tiers: read;
  read plus send; and a third tier of `gmail.modify` for triage, with send as the default.
  DESIGN.md section 6 fixes the third choice as "read, send, and calendar, tasks and contacts writes". Not chosen: it
  disagrees with the design, and `gmail.modify` is a second restricted scope that widens
  verification. Gmail triage is therefore "later".
- **Plain-file or portal-keyed token fallback (research option).** Research ended its chain
  with the Secret portal's master key encrypting a local file, then a plain file with a
  warning. Secrets are never kept in a plain file; the fallback is a passphrase-encrypted file. Not chosen. The portal-keyed file is worth reconsidering for the
  Flatpak flavour, where the keyring bus name is not reachable by default.
- **Graph as a later phase (research option).** Research put Graph after Gmail and IMAP.
  DESIGN.md M4 ships Gmail, Graph and IMAP together. Not chosen. The risk is Entra publisher
  verification, not code.
- **Reading GNOME Online Accounts tokens.** Zero-prompt sign-in on GNOME, but GNOME-only,
  over-scoped, sandbox-hostile, and it ties Harbor to GNOME's client verification.
- **Linux shell as the executor, mirroring the Swift app.** Sends stop when the shell is not
  running, and MIME logic would live in the UI language.
- **`workspace-mcp` send tools.** Generic confirm card, no envelope or receipt.
- **`xdg-email` or `mailto:` only.** Compose, not send.
- **`aiosmtplib` and `aioimaplib`.** One more dependency per package format for little gain;
  `imaplib` with a thread covers XOAUTH2 through `authenticate()`.
- **JMAP for Fastmail.** A better protocol, but a handful of providers. Later.
- **Provider-native forward.** Gmail has none; building MIME for all providers gives one
  behaviour.
- **Parse Thunderbird, notmuch or mu stores.** No stable API; needs a running indexer. A Maildir
  reader is the only local-files path.
- **`firejail` for the attachment reader.** Setuid and an extra dependency; DESIGN.md chose
  `harbor-jail` (bubblewrap, or Landlock plus seccomp). Research also suggested `flatpak-spawn
  --sandbox` for Flatpak; not chosen because DESIGN.md treats Flatpak as a reduced edition.
- **Run the sync only with a local engine (today).** Silently no Gmail sync on a cloud-mode
  Linux install, which is the likely first configuration.

## Changes to existing code

[DESIGN.md](../DESIGN.md) section 10 already lists `config/google_tokens.py`, `assistant/outbox.py`,
`mail_memory/bridge.py`, `mail_auth.py`, `attachment_save.py` and `main.py`. Mail-specific
detail for those, and the rest:

| File | What is wrong or unsafe on Linux | Fix |
|---|---|---|
| `service/main.py` (525 to 560) | `gmail_source.run()` starts only for a local-engine profile or cloud parity. A Linux cloud-mode build gets no Gmail sync, silently. | Start the provider sync loop unconditionally on Linux. |
| `service/config/google_tokens.py`, `service/gmail_source.py` (255 to 640) | `/usr/bin/security` missing, so refresh tokens stay in `~/.moe/gmail.json` (and in the Workspace helper's `~/.moe/mcp.json` and `~/.moe/google_workspace/credentials`); the client secret is in `gmail.json` on every platform; `token_storage` says `file` and the UI does not warn. | Secret Service, then passphrase file, never plain. Move all three copies. Surface storage state in Settings. |
| `service/gmail_source.py` (`CONSENT_SCOPES`, line 98) | Fixed Gmail and Calendar read scopes, plus the Tasks write scope added in `_consent_scopes()`; no mail send path anywhere. | Scope set chosen at connect time; per-account granted scopes stored and checked. |
| `service/assistant/outbox.py` | Returns `not_attempted` when no hub subscriber exists; `_automation_refusal` names System Settings and Automation. | Route mail event types to `MailExecutor` before `app_connected()`; new refusal strings. |
| `service/tools/action_tools.py` | `send_email` has no `account` argument; Mail picked the default account. `_own_address_guard` knows only some identities. | Add `account`; guard checks all identities and user-entered aliases. |
| `service/assistant/email_reply_api.py` | `send_identity()` allows only Mail-bound accounts; Gmail-only returns `can_send: false`. | Return any account whose capabilities include `send`; drop `mail_account_id` semantics. |
| `service/proactive/executor.py` (`_own_open_url`) | Accepts only `message://%3C` and `https://mail.google.com/mail/u/`; any other link becomes an empty string. | `https` host allowlist above. |
| `service/mail_auth.py` | Trusts only Gmail's `mx.google.com`. | Per-provider table; generic IMAP defaults to unauthenticated. |
| `service/mail_memory/bridge.py`, `runner.py`, `dates.py` | Bridge needs a hub subscriber and the Swift reader. `_power` and `_hid_idle_s` call `pmset` and `ioreg`, and fall back to "AC, never idle". `month_first` runs `defaults`, falling back to US order. | Provider-backed bridge; UPower and shell idle; `locale.nl_langinfo`. |
| `service/mail_attachments.py` (`_fetch`), `service/documents.py` (`CHILD_SANDBOX`, `_self_test`) | Apple-copy leg fails with `app_not_connected`; off macOS the reader child runs unsandboxed. | Provider leg; `harbor-jail`; refuse when no sandbox. |
| `service/attachment_save.py` (`_set_quarantine`) | No-op off macOS; DESIGN.md section 10 says saved attachments are then deleted. | Record origin in `user.xdg.origin.url` and verify the folder, as in section 10. |
| `service/google_workspace.py` | `BUNDLED_UVX` assumes `Contents/Resources/backend`; error says `brew install uv`. | Linux resolver and copy, as above. |
| `service/tools/email_tools.py` (`_no_inbox_message`, `email_freshness_warning`, `_open_mail_hint`), `service/tools/access_needed.py` | Say "grant Harbor Automation access in System Settings" and "Open Mail and let it refresh"; wait paths publish `sync_emails_now`, which only the Mac app handles. | New reason kinds; no `sync_emails_now` wait on Linux. |
| `service/tools/action_tools.py` (`_resolve_recipient`) | Depends on Apple Contacts synced from the app; with none, every name fails. | Provider contacts, sent correspondents, vCard or CardDAV. |
| `service/assistant/scheduler.py`, `outbound_queue.py` | Delivery depends on `app_connected()`. | In-process executor; queue semantics unchanged. |
| `service/local_http.py` (`browser_request_problem`, `app_key_problem`), `service/main.py` (`_require_native_google_removal`), and per-router `_native_only` in `advanced_settings_api.py`, `meetings_api.py`, `power_api.py` and others | `browser_request_problem` refuses any request whose single `Host` header is not a loopback name, even from a non-browser; the two native guards refuse an `Origin` header or a body that is not JSON. | The GTK shell sends `Host: 127.0.0.1` (or `localhost`) over the Unix socket, no `Origin`, and `application/json` on removals. Keep all the guards. |

## Tests

Layers are those in [DESIGN.md](../DESIGN.md) section 12. Mail tests already in the tree
(`tests/test_gmail_source.py`, `test_email_reply_api.py`, `test_mail_auth.py`,
`test_mail_memory.py`, `test_mail_attachments.py`, `test_outbound_queue_secure_delete.py`,
`test_google_tokens_keychain.py`, `test_attachment_child.py`) are each classified once in the
layer 2 manifest as run, skip or port.

| Layer | What proves it |
|---|---|
| 2. Service suite on Linux | Run `test_email_reply_api.py`, `test_mail_auth.py`, `test_mail_memory.py`, `test_gmail_source.py`. Port `test_google_tokens_keychain.py` to Secret Service. New: one test per transport (Gmail, Graph, SMTP) for each of the three result states in the table above; reply envelope headers (`In-Reply-To`, `References`, subject, reply-all) against real header samples; `_own_open_url` allowlist; scope-missing returns `not_attempted`; sync loop starts on Linux in cloud mode; `UIDVALIDITY` reset; no plain-file token path exists. |
| 3. Fakes for the desktop | `python-dbusmock` for Secret Service (including locked collection and absent bus name), UPower, the notification server, and the Email and OpenURI portals. Dovecot for IMAP and a local SMTP sink for send. Fake Gmail and Graph endpoints with recorded fixtures for read, send, read-back and 429 handling. |
| 4. Shell under real compositors | The shell's `draft_email` path: portal call, then `xdg-email`, then the Harbor card when no handler is registered. Browser hand-off chain with `xdg-open` removed. |
| 5. Distro matrix | `harbor doctor` reports keyring, `xdg-open`, `bwrap` or Landlock, and mail handler per distro; a fixture account syncs and answers a cloud-mode Ask. Ubuntu 24.04 attachment-sandbox case. |
| 7. Real hardware | Manual: sign in to a real Gmail testing-mode client with each of the three consent choices; send, reply and forward from each provider to a test mailbox and confirm threading; locked keyring on KDE, GNOME and a bare Sway session; COSMIC secret provider; idle gating on GNOME and COSMIC; Proton Bridge; the headless paste fallback. |

## Not yet proven

Open questions that need a real machine or an outside decision:

1. **Headless Google sign-in.** Whether pasting the redirect address of a failed loopback page
   completes the code exchange on current Google consent. Not verified, and the paste handler
   does not exist yet (see "Opening the browser"). Google offers no device flow for Gmail
   scopes (confirmed).
2. **Secret Service on bare sessions.** A locked keyring, or Sway or Hyprland autostart before
   gnome-keyring unlocks; how the timeout and "unlock failed" state behave.
3. **KWallet, COSMIC, oo7.** `ksecretd` on Plasma 6.x (hangs and failures reported after
   KDE Frameworks 6.14, from KDE bug reports); COSMIC's actual default secret provider (no
   primary source found; the Arch wiki says COSMIC ships none, a third-party piece says oo7);
   whether Fedora 45 shipped the oo7 change as planned and whether GNOME 51 made oo7 its
   default (the Arch wiki says so; not checked against GNOME), and one report that oo7 did not
   create a keyring on first run; whether the `MOVE_HOLD_S` logic holds against Secret Service.
4. **`Authentication-Results` authserv-ids** for Exchange Online, Outlook.com, iCloud, Yahoo and
   Fastmail need real captures before `mail_auth` trusts any of them.
5. **Google verification.** Whether the CASA assessment applies to a built-in client when mail
   stays on the device but may be sent to a cloud model the user configured (Google's page does
   not exempt local-only apps); whether `gmail.send` alone shows the restricted-scope warnings
   once `gmail.readonly` is also requested; whether adding it to an already verified app
   triggers reassessment. Needs a pre-review or a support ticket.
6. **IMAP presets.** Whether iCloud, Fastmail and Proton Bridge file sent mail themselves (the
   plan appends to `\Sent` on the belief they do not); Proton Bridge reachable from a Flatpak
   or Snap on the host's `127.0.0.1`; per-preset quirks and throttling.
7. **Receipt read-back.** The read-back design is Harbor's own and untested against real
   servers. It does not detect a server-side rewrite, such as an Exchange transport rule. The
   Graph calls `message: send` (202, saved to Sent Items), `createReply` family,
   `createForward` (201 with the draft) and `sendMail` (202, no id) were read on Microsoft's
   pages; the read-back that follows them was not tried.
8. **Microsoft consent.** How many work tenants block an unverified multi-tenant Graph app;
   whether a Partner account is obtainable; whether a loopback redirect on `127.0.0.1` ignores
   the port the way `localhost` does (the page says only `localhost` does); whether an app
   password still works for Outlook.com IMAP and SMTP (Basic authentication ended there on 16
   September 2024, from Microsoft's support pages).
9. **Idle source** for mail memory. Mutter does not implement `ext-idle-notify-v1` and COSMIC
   does, per the Wayland protocol registry (a third-party list; not tested). Not checked: that
   the `org.gnome.Mutter.IdleMonitor` call works for a service that is not the shell, and from
   a Flatpak. The fallback is "never away".
10. **Attachment sandbox.** That form B (Landlock plus a seccomp filter refusing AF_UNIX and other
    families, with `no_new_privs`) blocks network and local sockets for the attachment child on
    the kernels Harbor supports (Landlock TCP rules need ABI 4, UDP ABI 10); that it works inside
    Flatpak (Flatpak's seccomp policy was not found); that the `.deb`'s AppArmor profile lets
    form A run on 24.04 for `harbor-jail`. The M6 exit test covers form B.
11. **From memory, unverified.** Package names and defaults in "By distro", including which
    mail client each distro registers and the `isync` and `offlineimap` names; `smtplib`
    XOAUTH2 through `auth()`; the Snap interface names; which desktops register a `mailto:`
    handler and whether the Email portal degrades cleanly with none; whether `uv` is in distro
    repositories (bundling avoids it); whether the bundled interpreter finds a generated locale
    for the user's language, which `month_first()` needs.
12. **Search-snippet claims, not fetched:** Akonadi does not expose PIM data on D-Bus; EDS and
    Camel API churn and prefixed Flatpak bus names; Geary's Flatpak talk-names for Online
    Accounts; libsecret's portal-keyed file; `aiosmtplib` XOAUTH2; Snap `xdg-open` behaviour
    and `QDesktopServices` failures; Thunderbird native messaging in confined builds.
13. **Python version.** The plan to skip IMAP IDLE rests on DESIGN.md pinning CPython 3.13.
14. **Mail memory Accept** depends on the reminders replacement, which is another subsystem.
15. **Flatpak.** Whether `jeepney`-based Secret Service access works inside the sandbox with
    `--talk-name=org.freedesktop.secrets` (Flatpak's permissions page does not mention it), and
    whether a Secret portal backend exists on KDE, COSMIC and wlroots. The Secret portal gives
    each app one master secret through a file descriptor, not a keyring, so using it means
    encrypting Harbor's own token file with that secret.
16. **Mail memory and cloud mode.** Whether the user wants mail memory to stay off in
    cloud-only mode (it is off today by design), and how the Linux engine, which listens on a
    Unix socket, is marked as "this machine" for `_on_this_mac`.

## Sources

Fetched and confirmed:

- https://developers.google.com/identity/protocols/oauth2/native-app (loopback redirect, PKCE,
  no custom schemes, no incremental authorization for installed apps)
- https://developers.google.com/identity/protocols/oauth2/limited-input-device (device flow
  excludes Gmail scopes)
- https://developers.google.com/workspace/gmail/api/auth/scopes (which Gmail scopes are
  sensitive and which are restricted)
- https://developers.google.com/identity/protocols/oauth2/production-readiness/restricted-scope-verification
- https://support.google.com/cloud/answer/15549945 (testing mode: 100 users, 7-day tokens)
- https://developers.google.com/workspace/gmail/api/guides/sending
- https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.messages/send
- https://developers.google.com/workspace/gmail/api/guides/threads
- https://support.google.com/accounts/answer/185833 (app passwords)
- https://learn.microsoft.com/en-us/graph/api/user-sendmail
- https://learn.microsoft.com/en-us/graph/api/message-createreply
- https://learn.microsoft.com/en-us/graph/api/message-send
- https://learn.microsoft.com/en-us/graph/api/message-createforward
- https://learn.microsoft.com/en-us/graph/api/message-delta
- https://learn.microsoft.com/en-us/entra/identity-platform/reply-url (loopback rules: `localhost`
  port ignored, `127.0.0.1` over `http` only through the manifest, `[::1]` unsupported)
- https://upower.freedesktop.org/docs/UPower.html (daemon properties: `OnBattery`, no
  `PercentageLow`)
- https://wayland.app/protocols/ext-idle-notify-v1 (threshold notifications only; which
  compositors list it)
- https://learn.microsoft.com/en-us/entra/identity-platform/publisher-verification-overview
- https://learn.microsoft.com/en-us/exchange/client-developer/legacy-protocols/how-to-authenticate-an-imap-pop-smtp-application-by-using-oauth
- https://techcommunity.microsoft.com/blog/exchange/updated-exchange-online-smtp-auth-basic-authentication-deprecation-timeline/4489835
- https://blog.thunderbird.net/2026/09/thunderbird-desktop-new-protocol-support-microsoft-graph-api/
- https://docs.python.org/3/library/imaplib.html (`authenticate` callable, default context does
  not verify, `idle()` from 3.14)
- https://support.apple.com/en-us/102525 (iCloud Mail servers, app-specific password)
- https://flatpak.github.io/xdg-desktop-portal/docs/doc-org.freedesktop.portal.OpenURI.html
- https://flatpak.github.io/xdg-desktop-portal/docs/doc-org.freedesktop.portal.Email.html
- https://flatpak.github.io/xdg-desktop-portal/docs/doc-org.freedesktop.portal.Secret.html
- https://docs.flatpak.org/en/latest/sandbox-permissions.html (read; it does not mention the
  Secret Service talk-name or nested sandboxes, so it supports neither claim)
- https://fedoraproject.org/wiki/Changes/oo7_Secrets_Service_Provider
- https://wiki.gnome.org/Apps/Evolution/Mail_in_EDS
- https://gnome.pages.gitlab.gnome.org/gnome-online-accounts/iface.Mail.html
- https://github.com/GNOME/gnome-online-accounts/blob/master/src/goabackend/goagoogleprovider.c
- https://github.com/GNOME/gnome-online-accounts/blob/master/src/goabackend/goamsgraphprovider.c
- https://wiki.gnome.org/Design/OS/OnlineAccounts
- https://discussion.fedoraproject.org/t/fedora-44-gnome-50-google-online-accounts-oauth-callback-fails/201650
- https://webextension-api.thunderbird.net/en/latest/
- https://docs.astral.sh/uv/getting-started/installation/
