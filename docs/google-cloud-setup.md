# Google Cloud setup for Connect Google

This guide is for whoever owns Harbor's Google sign-in: the developer who ships the tester builds, or
anyone who wants to use their own Google Cloud project instead.

A packaged build can carry a built-in Desktop OAuth client supplied at build time with
`HARBOR_GOOGLE_OAUTH_CLIENT_ID` (public Desktop PKCE `S256` client ID, **zero `client_secret` required**)
or `HARBOR_GOOGLE_OAUTH_CLIENT` / `--google-oauth-client` JSON (see [build-release.md](build-release.md)).
Packaged builds with a built-in client render a single 1-click **Continue with Google** button using
an RFC 8252 loopback redirect (`http://127.0.0.1:<port>/callback`) and PKCE `S256`, without requiring
users to touch Google Cloud Console.

A build with no built-in client (such as a source checkout), or anyone who prefers their own Google Cloud
project, can configure a **Desktop app** OAuth client once (sections 1 to 8) and paste it into
**Settings ▸ Privacy ▸ Advanced ▸ Use your own OAuth client (Advanced / Self-Hosted)**. Harbor always
prefers your own client over the built-in one. Allow about 15 minutes.

### Incremental scopes

Built-in 1-click sign-in requests **minimal read-only Gmail and Calendar scopes first**
(`gmail.readonly` and `calendar.readonly`, with `include_granted_scopes=true`). Additional scopes —
Google Drive, Docs, Sheets, Slides, Chat, Contacts, Google Tasks, or Gmail sending — are requested
incrementally only when you enable those features. The persistent dual-copy Google Limited Use latch
in `service/inference/use_log.py` (`google.json` + `.google-linked-once`) triggers identically for
built-in PKCE OAuth sign-ins and self-hosted BYO OAuth sign-ins.

If the built-in client belongs to a Google Cloud project in **Testing** mode, only Google accounts on
its **Test users** list can sign in (sections 3 to 5 below), testers see an "unverified app" warning,
and their sign-in expires every 7 days.

Harbor uses the scopes below (`service/gmail_source.py` `_consent_scopes`, `service/google_workspace.py`
`WORKSPACE_SCOPES`, `service/google_tasks_source.py` `TASKS_SCOPE`). On the Mac, initial sign-in is
read-only (`gmail.readonly`, `calendar.readonly`), and all optional scopes are read-only except `tasks`:

| Scope (after `https://www.googleapis.com/auth/`) | Google API to enable | Needed |
| --- | --- | --- |
| `gmail.readonly` | Gmail API | Required. Google calls it a **restricted** scope. |
| `calendar.readonly` | Google Calendar API | Optional. Brief and Day read the past 7 and next 7 days, from the primary and selected calendars. |
| `drive.readonly` | Google Drive API | Optional. Google calls it a **restricted** scope. |
| `documents.readonly` | Google Docs API | Optional. |
| `spreadsheets.readonly` | Google Sheets API | Optional. |
| `presentations.readonly` | Google Slides API | Optional. |
| `chat.messages.readonly`, `chat.spaces.readonly` | Google Chat API | Optional. Google calls `chat.messages.readonly` a **restricted** scope. |
| `tasks.readonly` | Google Tasks API | Optional. |
| `contacts.readonly` | People API | Optional. |
| `tasks` | Google Tasks API | Optional. Lets Harbor add, complete, edit and delete Google Tasks, on the same confirm rules as reminders. |

**Linux (not released yet).** Every Linux sign-in asks for six scopes from the table: `gmail.readonly`,
`calendar.readonly`, `drive.readonly`, `contacts.readonly`, `tasks.readonly` and `tasks`. It doesn't ask for
Docs, Sheets, Slides or Chat, because only the Google tools helper uses those, and it is off on Linux. The
Mac still asks for them, so the project keeps those scopes and their APIs.

The Linux build can also ask for three scopes that change things. The Mac app never asks for them:

| Scope | Google API to enable | What it allows |
| --- | --- | --- |
| `gmail.send` | Gmail API | Send an email, reply or forward you asked for and confirmed. It can't read, change or delete mail. |
| `calendar.events` | Google Calendar API | Add, move and cancel events you asked for and confirmed, and write Day's blocks if you turn that on. |
| `contacts` | People API | Add a contact, or add a phone number or email address to one, when you asked for it and confirmed. Harbor never deletes a contact or replaces a detail. |

Whoever signs in chooses one of four: those six alone, sending mail too, changing the calendar too, or all
three. They can untick any of them on Google's screen. Without them Harbor reads as before and says which
permission a change needs. No new API, client or redirect address is needed. Add all three in one go (section 4), so people sign in again only once.

On the Mac, apart from Google Tasks, nothing here can send, edit or delete anything in Google. The Google tools
helper (workspace-mcp) can ask for more on its own consent screen when a request needs it, for example
to send a Gmail message or edit a Drive file; nothing is added unless the person approves it there, and
Harbor's approval card still comes before the action. The person signing in can untick any scope
except Gmail on Google's consent screen: Harbor refuses a sign-in without Gmail, and otherwise connects
with whatever was granted (Settings then offers **Reconnect** to add the rest).

To take the built-in client out of Testing mode through Google's verification (scope
justifications, Limited Use statement, demo video, security assessment), follow
[store/google-oauth-verification.md](store/google-oauth-verification.md).

Google's console moves things around often. The names below match the "Google Auth Platform" layout
(Overview / Branding / Audience / Clients / Data Access / Verification Center). Where I'm unsure of a
label it says *(unverified)*.

---

## 1. Create a project

1. Open <https://console.cloud.google.com/> and sign in with the account that will own the app (yours).
2. Click the project picker at the top left, next to "Google Cloud", then **New project**.
3. Name it `Harbor`. Leave Organization as is, or "No organization" for a personal account. Click **Create**.
4. Make sure the picker now shows **Harbor** before you go on.

## 2. Enable the APIs

The project needs one API for each scope in the table above. For the built-in tester client, enable all
nine:

**Gmail API, Google Calendar API, Google Drive API, Google Docs API, Google Sheets API, Google Slides API,
Google Chat API, Google Tasks API and People API.**

1. Go to **☰ ▸ APIs & Services ▸ Library**, or open <https://console.cloud.google.com/apis/library>.
2. For each name above, search it, open it, and click **Enable**.

Skipping the optional ones does not stop the others. If you skip the Calendar API, mail still works and
Harbor shows "Turn on the Google Calendar API in your Google Cloud project…" for each account until you
enable it. For the Workspace APIs (Drive through People), the Google tool for that product fails until its
API is on *(unverified: Harbor has no message of its own for these)*. A new API can take a minute to take
effect.

The People API is the one behind the `contacts.readonly` scope. That mapping comes from Google's scope
documentation, not from Harbor's code.

## 3. Google Auth Platform: branding, audience, contact

1. Go to **☰ ▸ Google Auth Platform ▸ Branding**. **APIs & Services ▸ OAuth consent screen** now
   redirects there.
2. If you see "Google Auth Platform not configured yet", click **Get started**:
   - **App Information**: App name `Harbor`. User support email: your email. Click **Next**.
   - **Audience**: choose **External**. Click **Next**.
     - "Internal" only works for accounts in your own Workspace organization, so testers' Gmail accounts can't use it.
   - **Contact Information**: your email. Click **Next**.
   - **Finish**: tick the box agreeing to the Google API Services User Data Policy. Click **Continue**, then **Create**.
3. Optional, under **Branding**: add a logo and an app home page.
   - Leave the logo empty for now. Uploading one can push the app into brand verification.

## 4. Data Access: add the scopes

1. Go to **Google Auth Platform ▸ Data Access**.
2. Click **Add or remove scopes**.
3. In the panel, filter for and tick the scopes from the table at the top:
   - `.../auth/gmail.readonly` (Gmail API, "View your email messages and settings"), listed under
     **restricted** scopes.
   - `.../auth/calendar.readonly` (Google Calendar API, "See and download any calendar you can access…"),
     listed under **sensitive** scopes.
   - `.../auth/drive.readonly` (Google Drive API) and `.../auth/chat.messages.readonly` (Google Chat API),
     listed under **restricted** scopes.
   - `.../auth/documents.readonly`, `.../auth/spreadsheets.readonly`, `.../auth/presentations.readonly`,
     `.../auth/chat.spaces.readonly`, `.../auth/tasks.readonly` and
     `.../auth/contacts.readonly`, listed under **sensitive** scopes *(unverified: Google's console
     groups them and the grouping changes)*.
   - `.../auth/tasks` (Google Tasks API, "Create, edit, organize, and delete all your tasks"), listed
     under **sensitive** scopes. Accounts that signed in before Harbor asked for it read their tasks
     with `tasks.readonly` and show "Reconnect to add Google Tasks" under Settings ▸ Privacy (Google) until they
     sign in again.
   - For the Linux build only: `.../auth/gmail.send`, which Google lists under **sensitive** scopes,
     `.../auth/calendar.events` and `.../auth/contacts` *(unverified: check which group the console puts the
     last two in)*.
   - If a scope doesn't appear, use **Manually add scopes** at the bottom of the panel. Paste the URLs
     from the table, one per line, then click **Add to table**.
4. Click **Update**, then **Save** on the Data Access page.

Accounts that were connected before a scope was added keep working as they did. To use the new permission they
sign in again: **Reconnect** in Harbor's Settings. On Linux, reconnecting never takes away a permission to
change things. To allow less, remove the account and connect it again.

You don't need to submit for verification for testing. Section 6 covers what that means.

## 5. Audience: test users (the tester whitelist)

1. Go to **Google Auth Platform ▸ Audience**. Publishing status should read **Testing**.
2. Under **Test users**, click **+ Add users**. Enter your own Gmail address and each tester's Google address
   (comma separated). Click **Save**.
3. Testers you add can sign in. Google still shows its "Google hasn't verified this app" warning: they click
   **Continue** (older screens: **Advanced**, then **Go to Harbor**). Anyone not on the list gets
   **"Access blocked: Harbor has not completed the Google verification process" (Error 403: access_denied)**,
   and Harbor says their account isn't on the tester list yet.

Testing-mode limits:

- **Test users are capped at 100** per project. Removing a user may not give the slot back *(unverified)*.
- **Tokens last 7 days.** Google issues refresh tokens that expire after 7 days when an External app is in
  Testing and asks for anything beyond name/email/profile, which Harbor does. Harbor then shows "Google sign-in
  expired; reconnect in Settings ▸ Privacy" and posts one "Google sign-in expired" notification per expiry. Tell testers to reconnect about once a week.
- Tokens issued while the app was in Testing keep that 7-day expiry even after you publish *(unverified)*.
  Reconnect after you change the status.

## 6. Fallback if you can't collect testers' emails in advance: publish unverified

1. Go to **Google Auth Platform ▸ Audience** and click **Publish app**. Confirm.
   - The status changes to **In production**.
   - The Verification Center shows the app needs verification. Don't submit it for verification yet.
2. What a tester sees when they tap Connect Google:
   1. The Google account chooser.
   2. **"Google hasn't verified this app"**: the app is asking for sensitive info.
   3. The tester clicks **Advanced**, then **Go to Harbor (unsafe)**.
   4. The consent screen, with a checkbox for each scope in the table. Gmail is the one they must tick.
      - If they untick Calendar, Harbor still connects mail, and Brief and Day show no Google events.
      - If they untick some Workspace scopes (Drive, Docs, Chat…), the account connects and Settings
        shows "Some Google tools (Drive, Docs, Chat…) weren't shared. Reconnect to add them."
      - If they untick Gmail, Harbor refuses the sign-in and explains why.
   5. "Google connected. You can close this tab and return to Harbor."
3. Caveats:
   - An unverified app in production has a lifetime cap of **100 new users** for sensitive or restricted
     scopes. That's plenty for a small tester group.
   - Google may restrict an unverified app that asks for **restricted** scopes such as `gmail.readonly`. If the
     "Go to Harbor (unsafe)" link is missing for an account, go back to the test-user path *(unverified;
     behavior has varied)*.
   - Production tokens don't have the 7-day expiry.
   - Prefer personal `@gmail.com` accounts. A school or company Google Workspace admin can block unverified
     third-party apps entirely. The tester then sees an admin-policy error, and nothing in Harbor can fix it.

## 7. Clients: create the Desktop OAuth client

1. Go to **Google Auth Platform ▸ Clients** and click **+ Create client**.
2. Fill in:
   - **Application type**: **Desktop app**.
   - **Name**: `Harbor Mac`.
   - Click **Create**.
   - Desktop clients need no redirect URI. Harbor listens on `http://127.0.0.1:<random port>/callback`
     for the sign-in (RFC 8252 loopback with PKCE `S256`).
3. A dialog shows the **Client ID** (`…apps.googleusercontent.com`) and the **Client secret**.
   - Copy both now, or click **Download JSON**. For a public Desktop PKCE client, only `client_id`
     is required when injected via `HARBOR_GOOGLE_OAUTH_CLIENT_ID` (no `client_secret` required).
   - Newer consoles may not show the secret again after this dialog *(unverified)*. If you lose it, open the
     client and add a new secret, or delete the client and create another one.
   - For a Desktop app the "secret" isn't really confidential, but don't post it publicly.

## 8. Paste it into Harbor and connect your own account

1. Open Harbor's Settings (**⌘,** or the gear in the notch; it opens in the notch) ▸ **Privacy**.
2. Open **Advanced ▸ Use your own OAuth client (Advanced / Self-Hosted)**:
   - Paste the **OAuth client ID**.
   - Optionally paste the **Client secret** (leave blank for a Desktop PKCE-only client).

## Note on WhatsApp (100% local reading)

WhatsApp integration is completely separate from Google OAuth and uses a 3-state capability model
(`off`, `read_only`, `read_and_send`). **WhatsApp reading is 100% local**: Harbor reads WhatsApp for
Mac's `ChatStorage.sqlite` read-only via macOS Full Disk Access with zero automation, zero scraping,
and zero unofficial protocol clients. Accessibility-driven sending stays off by default and requires
explicit opt-in (and remains excluded from release builds).
3. Click **Connect Google account** (above Advanced).
   - Sign in with **your** Google account in the browser and allow the permissions.
   - This also saves the client to `~/.moe/gmail.json` (mode 0600).
4. Within about a minute your account shows as connected. Your Google events for the past 7 and next 7 days
   appear in Day and Brief.

From then on the notch **Connect Google** button reuses the saved client. If there is no saved client and
the build has no built-in one, Settings says "This copy of Harbor has no built-in Google sign-in. Add your own
OAuth client under Advanced."

## 9. When a tester connects

1. The tester taps **Connect Google** in the notch, and their browser opens Google sign-in.
2. The notch shows, in order:
   - **Waiting for sign-in in your browser…**
   - **Reading mail & calendar…**: about 50 recent message bodies, recent headers, and the past 7 and next 7 days of
     events.
   - **Building your to-dos…**
   - **Connected as tester@gmail.com**
3. Their cards and to-dos fill in under Brief as the proactive engine finishes.
4. To remove a tester's data, tap **Disconnect & erase** next to their address, then **Erase**. Harbor then:
   - Revokes the token with Google.
   - Removes the account from `~/.moe/gmail.json`.
   - Deletes the account's cached mail (headers, history, bodies, identity), its Google Calendar events and
     the inbox overviews.
   - Deletes its proactive cards, to-dos and summaries.

   Your own account and your OAuth client stay.
5. Optional extra cleanup: the tester can also remove Harbor at <https://myaccount.google.com/permissions>.

## What "Disconnect & erase" does and does not reach

The notch and Settings report each part separately. They only say "erased" for parts the backend
confirmed. Anything else is listed as "Not confirmed erased".

**Erased:**
- the OAuth token, revoked with Google and removed from `~/.moe/gmail.json`
- the account's saved sign-in for Harbor's Google tools (a file under `~/.moe/google_workspace/credentials`)
- mail headers, history, bodies and identity entries, in memory and in `~/.moe/cache`
- the account's Google Calendar events (`gcal:<email>:…` rows) and their side rows
- Harbor's copy of the account's Google Tasks and its Tasks settings (`~/.moe/google_tasks/`); the tasks
  themselves stay in Google
- schedule versions of those rows
- queued assistant events (notifications, nudges, actions) whose payload names those rows or the
  account's address
- anything the routine learner (behavior.db) recorded from those events
  - Harbor no longer learns from Google Calendar rows at all.
- the inbox overview and summary written from the combined inbox, including a rewrite that was still in
  progress
- the account's proactive cards, to-dos and thread summaries
- text read from the account's attachments, alerts held for after quiet hours, and the saved daily
  summary

**Not erased:**
- **Chat history.** If anyone asked Ask about the tester's mail or calendar, those turns stay in the chat
  history. Delete those chats separately.
- **The "Learn from my use" log** (`~/.moe/use-log`). While it is on, it keeps Ask requests and what
  Harbor read to answer them, for up to 90 days. Once the tester's Google account is linked, though,
  it keeps no content on that Mac: each answer leaves only a count line (its time, ids, the model, the
  engine and the names of the tools it used), and that does not start again after Disconnect & erase.
  The first run of this version also blanks the content of lines already in the log, once, on a Mac
  where Google is linked or shows signs it was; on any other Mac no older line is changed at that time (linking Google later
  blanks them right away, or at the next start or Settings read if that fails). Its limits are in
  [PRIVACY.md](../PRIVACY.md#learn-from-my-use). Turn it off or delete it in
  Settings ▸ Advanced ▸ Privacy and data.
- **The action log** (`~/.moe/audit.jsonl`), which records the tool actions Harbor took, such as a Google Task
  it added.
- **Saved research** (`~/.moe/research.db`), if a research run quoted the account's mail or files.
- **Debug and corpus logs.** Debug Mode recordings, corpus exports and service logs may quote tool output
  from the tester's data. Keep Debug Mode off while testing with real mail.
- **Saved memory facts.** These exist only if the tester's data led Harbor to remember something.
  Check Memory ▸ Facts afterwards.
- **Mail.app.** Its own copy, if the tester's account was ever added there.
- **The Google side.** Harbor's access is revoked. The tester can confirm at
  <https://myaccount.google.com/permissions>.
