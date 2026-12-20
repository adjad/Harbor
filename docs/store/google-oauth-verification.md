# Google OAuth verification kit

> **Important (2026-12-20 update — Google Workspace AI Tools Addendum):** Before submitting this kit,
> read [NOTARIZATION_AND_GOOGLE_2027_PLAN.md](NOTARIZATION_AND_GOOGLE_2027_PLAN.md#part-2-google-gmail--workspace-ai-agent-policy-feb-2027--verification-plan).
> Google's November 24, 2026 Workspace AI Tools Addendum enforces official Workspace MCP routing, a
> dedicated `"Use this client for an AI-powered agent"` OAuth client, and a strict 30-day cap on
> derived AI memory starting **February 1, 2027**, plus Scaled Tier per-request billing starting
> **April 1, 2027**.

What the owner needs to take Harbor's built-in Google sign-in through Google's verification, in the
order the Google Cloud console asks for it. Nothing here is submitted by the repository; the owner
enters it. Placeholders only the owner can fill are written as `<<OWNER: …>>`.

Today the built-in client is in **Testing** mode: only accounts on its test-user list can sign in,
Google shows an "unverified app" warning, and sign-ins expire after 7 days
([docs/google-cloud-setup.md](../google-cloud-setup.md)). Verification is what lets anyone sign in
without that warning. It is option (B) of the "Decide the built-in Google client's future" item in
[OWNER_CHECKLIST.md](OWNER_CHECKLIST.md). Google's forms and console labels change often; check each
step against the live console. Readings of Google's policy here are the project's own, not legal
advice.

## (a) The app's identity (Google Auth Platform › Branding)

| Field | Value |
| --- | --- |
| App name | `Harbor` (must match the name the app shows; the sign-in button says "Sign in with Google") |
| User support email | `<<OWNER: a project address, not a personal one>>` (see LAW-15 in [OWNER_CHECKLIST.md](OWNER_CHECKLIST.md)) |
| App logo | Leave empty unless brand verification is wanted; a logo adds a brand review |
| Application home page | `https://github.com/adjad/Harbor` |
| Application privacy policy link | `https://github.com/adjad/Harbor/blob/main/PRIVACY.md` |
| Application terms of service link | `https://github.com/adjad/Harbor/blob/main/TERMS.md` |
| Authorised domains | see below |
| Developer contact email | `<<OWNER: same project address>>` |

**The domain problem.** Google wants the home page, privacy policy and terms on a domain listed
under Authorised domains, and each authorised domain verified as the owner's in Google Search
Console. `github.com` cannot be verified by the owner, so the GitHub links above will most likely
be refused at submission. Ways round it, in order of how sure they are:

1. **A domain the owner buys** (for example `<<OWNER: domain>>`), verified in Search Console, with
   a short home page that names Harbor, says what it does with Google data in a sentence, and links
   to copies of PRIVACY.md and TERMS.md served from the same domain. This is the safe route.
2. **GitHub Pages under the owner's own account** (`adjad.github.io`), verified in Search Console
   with the HTML-file or meta-tag method, serving the same three pages. `github.io` is on the
   public suffix list, so `adjad.github.io` may be accepted as the owner's own domain.
   **Unverified:** whether Google's consent-screen check accepts it; try it in the console before
   relying on it.

Whichever is used, the home page must be public (no sign-in), describe the app, and link the
privacy policy; the privacy policy page must be the same text as PRIVACY.md on `main`. Then use
the new addresses here, in [listing.md](listing.md) and in `app/Sources/HarborApp/HarborLinks.swift`
(a code change for the app owner).

## (b) Scopes (Google Auth Platform › Data Access)

One sign-in per Google account asks for these 11 scopes, all after
`https://www.googleapis.com/auth/` (`service/gmail_source.py` `_consent_scopes`:
`CONSENT_SCOPES + google_workspace.WORKSPACE_SCOPES + (TASKS_SCOPE,)`). Only `gmail.readonly` is
required; the person can untick any other on Google's screen. The class is how Google's console
listed each when [docs/google-cloud-setup.md](../google-cloud-setup.md) was written; confirm it in
the Data Access panel, which groups them itself.

| Scope | Class | Feature that uses it | Why a narrower scope will not do |
| --- | --- | --- | --- |
| `gmail.readonly` | Restricted | Brief, Day and Ask read the person's mail on the Mac: who wrote, what they asked, deadlines and bills, and attachments the person asks about (`service/gmail_source.py`). | Harbor needs message bodies and attachments to summarise mail and find what needs a reply. `gmail.metadata` gives headers only, with no body or attachment. Harbor's own code never sends through the Gmail API, so its sign-in asks for no send or modify scope. The Google tools helper can ask for one on demand (see "Scopes the Google tools helper may add" below). |
| `calendar.readonly` | Sensitive | Brief and Day show the past 7 and next 7 days of events from the person's primary calendar and the other calendars they have selected in Google Calendar; hidden and deleted calendars are skipped (`service/google_calendar_source.py`: `calendarList`, then each of those calendars' `events`). | Harbor lists the person's calendars, then reads events from the primary and selected ones. Reading only, no change; Harbor adds Day blocks through Apple Calendar, not this scope. **Check:** whether `calendar.events.readonly` plus `calendar.calendarlist.readonly` would cover the same reads; if so, Google may ask why they were not used. |
| `drive.readonly` | Restricted | Study imports Google Docs, Slides and PDFs the person picks from a list of their Drive files, and Ask reads a Drive file the person names (`service/study/drive.py`, the Google tools helper). | The person chooses from files already in their Drive, which Harbor did not create. `drive.file` reaches only files the app created or that were opened through Google's Picker, which a desktop app like Harbor does not have. Reading only. |
| `documents.readonly` | Sensitive | Ask reads a Google Doc the person asks about, through the Google tools helper's Docs tools. | Reading only; the Docs API's read scope is the narrowest that returns a document's content. |
| `spreadsheets.readonly` | Sensitive | Ask reads a Google Sheet the person asks about (helper's Sheets tools). | Reading only, as above. |
| `presentations.readonly` | Sensitive | Ask reads Google Slides the person asks about (helper's Slides tools). | Reading only, as above. |
| `chat.messages.readonly` | Restricted ([Google's Chat list](https://developers.google.com/workspace/chat/authenticate-authorize), read 2026-12-11) | Ask reads Google Chat messages when the person asks what someone said (helper's Chat tools). | Reading only; there is no narrower read scope for message text. |
| `chat.spaces.readonly` | Sensitive (same list) | Ask lists the person's Chat spaces so it can find the conversation they mean. | Reading only; needed to find the space before reading its messages. |
| `contacts.readonly` | Sensitive | Ask looks up a person's Google contact by name (helper's Contacts tools, People API). | Reading only; the narrowest scope for the person's own contacts. |
| `tasks.readonly` | Sensitive | Brief, Day and Ask list the person's Google Tasks; the Google tools helper's credential file carries only this Tasks scope. | Reading only. Kept separately from `tasks` so the helper can read tasks and never change them. |
| `tasks` | Sensitive | When the person asks, Harbor adds, completes, edits and deletes their Google Tasks, with the same confirmations as Apple Reminders (`service/google_tasks_source.py`). | Changing a task needs write access, and Google Tasks has no narrower write scope. It is used only by Harbor's own code, never written into the helper's credentials, and the helper's task-writing tools are refused (`service/google_workspace.py` `TASK_READ_TOOLS`, `BLOCKED_TOOLS`). |

### Linux: six of the 11, and three of its own (not live yet)

Every Linux sign-in asks for six of the scopes above: `gmail.readonly`, `calendar.readonly`,
`drive.readonly`, `contacts.readonly`, `tasks.readonly` and `tasks` (`LINUX_CONSENT_SCOPES` in
`service/gmail_source.py`). It leaves out Docs, Sheets, Slides and the two Chat scopes: only the
Google tools helper uses those, and it is off on Linux. The request to Google keeps all 11, because
the Mac app uses them.

The Linux build has no Apple Calendar or Mail to write through, so it changes Google itself. The
code asks for the three below on Linux only, on top of those six. The Mac app's sign-in stays at the
11; tests compare the exact list in the sign-in address (`tests/test_gmail_source.py`
`test_every_consent_asks_for_read_and_workspace_scopes_in_one_go`, `tests/test_google_tasks.py`
`test_the_consent_adds_only_the_tasks_write_scope`).

| Scope | Class | Feature that uses it | Why a narrower scope will not do |
| --- | --- | --- | --- |
| `gmail.send` | Sensitive ([Google's Gmail list](https://developers.google.com/workspace/gmail/api/auth/scopes), read 2026-12-11) | Harbor sends a new email, a reply in its thread, or a forward when the person asks and confirms. | It can only send. `gmail.compose` also manages drafts, and `gmail.modify` and full mail access can also read and change mail. |
| `calendar.events` | **Check** in the console; Google's page gives no class | Harbor adds, moves and cancels an event when the person asks and confirms, and writes Day's planned blocks into a calendar the person picked, if they turned that on. | `calendar.events.owned` leaves out calendars shared with the person that they may edit. `calendar` also allows changing sharing and deleting calendars. `calendar.readonly` stays needed beside it to list the calendars. |
| `contacts` | **Check** in the console; Google's page gives no class | Harbor adds a contact, or adds a phone number or email address to one, when the person asks and confirms. It never deletes a contact or replaces a detail. | The People API has no narrower scope that can change a contact; `contacts.readonly` only reads. |

On Linux the person picks one of four sign-ins (`ACCESS_SCOPES` in `service/gmail_source.py`):
the six alone (nothing added), sending mail too (`gmail.send`), changing the calendar too
(`calendar.events`), or all three. They can still untick
any of them on Google's screen. Harbor goes by what was granted: without a permission the tools
that need it say so and point to Settings, and reading goes on as before. The same is true for a
sign-in made before these scopes existed. Harbor does not ask again by itself. Reconnecting keeps the
write permissions an account already has; to allow less, the person removes the account and connects it
again.

On Linux Harbor reads more of the calendar than the Mac row above says: the past 365 and next 30
days, since there is no Apple Calendar to read the rest from.

**Does this change the Mac app's own verification?** Nothing is verified yet, so today there is
nothing to lose. From Google's help pages, read on 2026-12-11:

- Each new sensitive scope needs Google's approval before the app uses it. If it is used earlier, the
  sign-ins that ask for it show the "unverified app" screen and count towards the 100-user limit
  ([adding scopes](https://support.google.com/cloud/answer/13464018)).
- The limit does not apply to a sign-in that asks only for approved scopes
  ([unverified apps](https://support.google.com/cloud/answer/15549945)). So once the Mac's 11 are
  approved, a pending Linux request should not bring the warning back on the Mac. That is our
  reading, not something Google says about two builds that share one client.
- A scope that is used must be on the Data Access page, or the warning shows
  ([Data Access](https://support.google.com/cloud/answer/15549135)).
- Only restricted scopes need the security assessment
  ([requirements](https://support.google.com/cloud/answer/13464321)). `gmail.send` is not one.

**Not confirmed:** whether Google reviews a project whose Mac and Linux builds ask for different
scopes as one request, whether handing both in together slows the Mac's approval, and what happens
to people already signed in while new scopes are reviewed. Ask Google's verification team before
submitting. Handing in the 11 first and the three later keeps the two apart.

Justifications for the console, one per scope:

> `gmail.send`: On Linux, Harbor sends an email, reply or forward that the user asked for, after
> showing it and getting the user's confirmation. Harbor's own code sends it from the user's
> computer straight to Google. Harbor cannot read, change or delete mail with this scope.

> `calendar.events`: On Linux, Harbor adds, moves or cancels an event that the user asked for, after
> the user confirms. If the user turns it on, Harbor also writes the day's planned blocks into a
> calendar they choose, and only ever changes or removes events it created there for that purpose.

> `contacts`: On Linux, Harbor adds a contact, or adds a phone number or email address to an existing
> one, when the user asks and after the user confirms. It never deletes a contact or replaces a detail.

Wording for the form's "How will the scopes be used?" box (adjust to the form's length limit):

> Harbor is a personal assistant that runs on the user's Mac. With the user's sign-in it reads
> their Gmail, Google Calendar and Google Tasks to show what needs them today (the Brief and Day
> views), answers their questions about their own mail, files, chats and contacts (Ask), and
> imports Docs, Slides and PDFs they pick into self-study material (Study). Harbor's own code
> changes nothing in Google except Google Tasks, and only when the user asks and confirms. An
> optional Google tools helper can ask the user, on Google's own consent screen, for more access
> when a request needs it, for example to send a Gmail message or edit a Drive file, and Harbor
> shows its approval card before that action. Google data is kept on the user's Mac; if the user
> connects their own cloud AI model, the data a request needs goes from the Mac to that provider.
> Harbor's developer runs no server and receives none of it.

The sentence about the helper must stay unless the helper's write tools are refused in builds with
the built-in client (see the paragraph below and (g)); then drop it, and change "Harbor's own code
changes" to "Harbor changes".

**Scopes the Google tools helper may add.** The helper (workspace-mcp, `service/google_workspace.py`)
can open its own Google consent screen with the same OAuth client to ask for write scopes when a
request needs them, for example to send a Gmail message or edit a Drive file. Those scopes are not
listed in Harbor's code. A verified app may only ask for the scopes it was verified for, so before
submitting the owner must either add each scope the helper can ask for to this table (with its
feature and justification; `gmail.send` is a sensitive scope, and anything that can also change mail is a
restricted one), or have the
helper's write tools refused in builds that use the built-in client. See (g).

## (c) Limited Use and how data is handled

Google requires the privacy policy to state that Harbor's use of Google data adheres to the
Google API Services User Data Policy, including the Limited Use requirements. PRIVACY.md does this
under "Google (off until you sign in)", in the paragraph that starts "**Limited Use.**":
<https://github.com/adjad/Harbor/blob/main/PRIVACY.md#google-off-until-you-sign-in>. The README
repeats the statement under "How it uses Gemini and Google APIs".

What to tell the reviewer, all true of the code today:

- **Stored on the Mac only.** Mail, calendar and tasks Harbor reads are cached in `~/.moe` on the
  person's Mac, readable only by their macOS account. The sign-in is kept in the macOS Keychain; the
  Google tools helper keeps a copy of it in a private file under `~/.moe` while Google is connected.
  Harbor's developer runs no server and receives no Google data.
- **To a cloud AI model only if the person turns one on.** Harbor's model runs on the Mac by default.
  If the person connects a cloud model with their own key, the Google data a task needs goes from
  the Mac to that provider to answer the person's request, which is a user-facing feature the
  person chose; PRIVACY.md names each provider and what is sent.
- **Not used to train models.** Nothing is trained on Google data. The "Learn from my use" log
  keeps a private record, on the Mac, of Ask requests answered by the Mac's own model, for a
  possible future version. Under Limited Use, Harbor keeps Google user data out of it, within the
  limits below (`service/inference/use_log.py`):
  - Once a Google account has been linked on the Mac, the log keeps no content at all, from any
    conversation: each exchange leaves one line with its time, ids, the model, the engine
    (`local`) and the names of the tools called, and no request, answer, argument or tool result.
    The log is local, is never sent anywhere and trains nothing. The pause applies whether the log
    is on or off; while the log is off no log line is written (the two small pause files can still be
    written, and older lines can still be blanked). It is the same whichever model
    answers.
  - The pause starts when the account is linked (before its first fetch), and at any place Harbor
    reads Google data: mail of a linked Google account, Gmail searches, sent mail and attachments,
    Google Tasks, Google Calendar events, text kept from a Gmail attachment and Study pages
    imported from Google Drive. It is also found at start-up and before a line is written, from the
    Gmail sign-in file, a server in Harbor's MCP settings that runs the Google tools helper
    (`workspace-mcp`) other than Harbor's own entry as Harbor writes it, the helper's or the
    Tasks folder under `~/.moe`, or Google mail, task or calendar data stored on the Mac. Harbor's
    own Google tools entry by itself does not start it, but the helper creates its folder when it
    starts, even before a sign-in, and that folder does. A tool result alone, or the text "gcal:"
    in a web page, does not start it; a server the person added does not, unless it runs
    `workspace-mcp`.
  - It does not start again after the account is disconnected, because what Harbor learned from
    Google (facts from mail, for example) stays in its memory and goes into later prompts. Two small
    files with no content keep the pause, one in the log's folder and one outside it, so a restore
    or a deleted log folder does not lift it. Only a full reset (`/resetharbor`) clears it. A person who links Google gives up the log's
    content for every conversation, Google-related or not.
  - Older lines are handled once, the first time this version runs: with the pause set (a linked
    account, one of the signs above, or a Google trace in an older line), every earlier exchange
    becomes a count line and everything else is deleted; without it, no older line is changed. While
    the pause is set, the same blanking is repeated at each start and each time Settings reads the
    log, for lines that another copy of Harbor without this rule (an older version sharing the same
    data folder) added since. When the pause is set later, the earlier lines are blanked right
    away, and these checks retry it if that failed.
  - Limits, also stated in PRIVACY.md: the pause is only as complete as the places above that start
    it, so Google data reaching the log before one of them fires would be kept; a Mac that linked
    and fully erased Google before this version and left none of the signs is not paused; if both
    pause files are lost (a full disk, or both removed by hand or by a restore of a backup made
    before linking) and no sign is left, the pause is lost; lines written before an account was
    linked stay until the next start or Settings read after the link only if blanking them when
    it was linked failed; lines another copy adds
    stay until the next such check; and it rewrites files, so old text can stay in free disk space until it is
    overwritten.
- **Not sold, not used for ads**, and not shared except as above.
- **Deletion.** Settings › Privacy › Disconnect & erase revokes Harbor's access with Google and
  deletes the account's sign-in and everything Harbor cached from it; PRIVACY.md lists what it does
  and does not delete. Access can also be removed at <https://myaccount.google.com/permissions>.

## (d) Demo video script

Google asks for an unlisted YouTube video, in English, that shows the OAuth flow and how each scope
is used. Record on a Mac with invented data only: a test Google account with made-up mail, events,
tasks, files, chats and contacts. No real names or addresses. **Check:** as far as the project
knows, the Google Chat API serves Google Workspace accounts only, not free Gmail accounts, so step
10 most likely needs a Workspace test account; confirm before recording.

1. **The app.** Open Harbor from Applications; show the notch and Settings › General › About Harbor with the version.
   Say what Harbor is in one sentence.
2. **Start the sign-in.** Settings › Privacy (or setup's Connect Google step), then **Sign in with
   Google**. The browser opens Google's sign-in.
3. **The consent screen.** Before signing in, show the browser's address bar and zoom in so the
   `client_id` in the URL can be read; it must be the client id being verified. Show the app name
   "Harbor", then every scope listed on the consent screen, scrolling slowly. Tick all and continue.
4. **Back in Harbor.** Show "Google connected" in the browser and the account listed in
   Settings › Privacy.
5. **`gmail.readonly`.** Open the Brief: show a card made from a test email, then ask in Ask "what
   did <invented sender> email me about?" and show the answer quoting the mail.
6. **`calendar.readonly`.** Open Day: show the test calendar's events for today and the week.
7. **`tasks.readonly` and `tasks`.** Show the Google Tasks to-dos in the Brief's lists. In Ask, say
   "add a Google task to <invented task> tomorrow", show the confirmation card, approve it, then
   show the task in Google Tasks in the browser. Mark it done from Harbor the same way.
8. **`drive.readonly`.** In Study, open the list of Drive files, choose a test Google Doc and a PDF, and
   show the study guide made from them. In Ask, ask about a named Drive file.
9. **`documents.readonly`, `spreadsheets.readonly`, `presentations.readonly`.** In Ask, ask about a
   test Doc, a test Sheet ("which month had the most sales?") and a test Slides deck.
10. **`chat.spaces.readonly`, `chat.messages.readonly`.** In Ask, "what did <invented person> say in
    Google Chat about <topic>?".
11. **`contacts.readonly`.** In Ask, "what's <invented contact>'s email?".
12. **Where the data stays.** Show Settings › Models with the local model selected and no cloud
    model connected; say the data is read and kept on this Mac. Optionally show `~/.moe` in Finder.
13. **The use log.** Settings › Advanced › Privacy and data › Learn from my use: say it is on, and
    that once a Google account is linked the log keeps only the time, model and tool names of its
    answers, and nothing Google sent.
14. **Removing access.** Settings › Privacy › Disconnect & erase on the account; show the account
    gone, then show Harbor no longer listed at <https://myaccount.google.com/permissions>.

For the three Linux scopes (b), record the same way on a Linux computer with the Linux build: its
own consent screen with the `client_id` visible, then one scene each. Send a test email and show it
in Gmail; add, move and cancel a test event and show it in Google Calendar, then turn on Day's
blocks; add a test contact and show it in Google Contacts. Show the confirmation each time.

If the helper's write scopes are added to the request (b), add a scene for each: the helper's
consent screen, Harbor's approval card, and the result in Google.

## (e) Restricted scopes and the security assessment

`gmail.readonly`, `drive.readonly` and `chat.messages.readonly` are restricted scopes. Google normally requires an annual
security assessment (CASA, by an authorised assessor) for apps that use them, and its policy has
treated apps whose restricted data never leaves the user's device differently. Do not claim an
exemption; ask Google's verification team:

> Harbor is a desktop app for macOS. Data from restricted scopes (Gmail, Drive and Chat messages, read only) is
> fetched directly from Google's APIs to the user's Mac and stored only there. The developer runs no
> server and never receives the data. If the user chooses to connect their own cloud AI provider
> with their own API key, the Mac sends the data a request needs to that provider, directly, to
> answer that user's request. Does this app need a CASA security assessment for these scopes, and
> if so, at which tier?

Record the answer here and in [OWNER_CHECKLIST.md](OWNER_CHECKLIST.md) (section 3).

## (f) Submission checklist, in order

1. Decide the home-page domain and publish the home page, privacy policy and terms there (a).
2. Verify the domain in Google Search Console with the Google account that owns the Cloud project.
3. Decide what to do about the Google tools helper's on-demand write scopes (b), and get the code
   change made if they are to be refused.
4. Google Auth Platform › Branding: fill in every field in (a), add the domain under Authorised
   domains, save.
5. Google Auth Platform › Data Access: make the scope list exactly the table in (b) (no more, no
   fewer); for each sensitive and restricted scope, paste the justification. Add the three Linux
   scopes only when the Linux build is to be verified too.
6. Google Cloud › APIs & Services: make sure every API behind the scopes is enabled (Gmail,
   Calendar, Drive, Docs, Sheets, Slides, Chat, Tasks, People), and no others are needed.
7. Record and upload the demo video (d) as unlisted on YouTube.
8. Google Auth Platform › Audience: **Publish app** (to In production). Google then offers to
   start verification.
9. Google Auth Platform › Verification Center: submit, with the video link, the scope
   justifications and the Limited Use statement location (c). Answer Google's follow-up emails from
   the support address.
10. Ask the security-assessment question (e) in the same thread; if an assessment is required,
    choose an assessor from Google's list and complete it.
11. When approved, build a release with the built-in client (`HARBOR_GOOGLE_OAUTH_CLIENT`), check
    that a fresh account signs in with no warning and that tokens no longer expire after 7 days,
    and update [docs/google-cloud-setup.md](../google-cloud-setup.md), the README ("Google sign-in
    is in testing") and PRIVACY.md (the test-user list) to match.

## (g) What remains before submitting

- [ ] The home-page domain, and the privacy policy and terms served from it (a).
- [ ] A project support and contact address (LAW-15).
- [ ] The Google tools helper's write scopes: list and justify them, or refuse those tools in
      builds with the built-in client (b). Its code is fetched from PyPI at first connect
      (FLOW-07); Google's reviewers may ask about it.
- [ ] **Check:** whether `calendar.events.readonly` with `calendar.calendarlist.readonly` should
      replace `calendar.readonly` (b).
- [ ] **Check:** the class of each scope in the Data Access panel, especially
      `calendar.events` and `contacts`.
- [ ] Linux: ask Google how it treats a Mac and a Linux build that ask for different scopes, and decide
      whether to submit the three Linux scopes with the rest or later (b).
- [ ] Linux: sending mail and changing events and contacts tried on a test account (none of it has
      been run against Google yet).
- [ ] **Check:** whether the Chat scenes (d, step 10) need a Google Workspace test account.
- [ ] The demo video (d), on a test account with invented data.
- [ ] The security-assessment answer (e).
- [x] The Limited Use statement in PRIVACY.md (c).
- [x] The "Learn from my use" log keeps no content once a Google account is linked, so no Google
      data is written to it; older lines were changed once, where the pause was set at the first run;
      within the limits listed in (c).
