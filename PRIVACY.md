# Harbor privacy policy

Last updated: 8 December 2026

This policy covers Harbor for Mac, Harbor for iPhone, the Linux build and the source code in
this repository. It describes the code on the `main` branch. Features that are on `main` but not
yet in a published release are marked "not yet released".

## The short version

- Harbor is open-source software that runs on your own devices. The people who make it run no
  server for it, and the app sends them nothing: no account, no analytics, no crash reports, no
  advertising and no tracking.
- What Harbor reads (your mail, messages, calendar, files and so on) is kept on your Mac, in the
  folder `~/.moe`.
- Some features send data to other companies: web lookups, model downloads, a cloud AI model if
  you connect one, Google if you sign in, and a few more listed below. Each one goes straight
  from your device to that company, under your own account or key where one is needed, and that
  company's terms and privacy policy apply.
- You can delete what Harbor keeps. See [Your choices and deleting your data](#your-choices-and-deleting-your-data).

## Who publishes Harbor

Harbor is an open-source project by Adi Jain (the maintainer, GitHub account `adjad`), published
under the Apache License 2.0 at <https://github.com/adjad/Harbor>. Anyone can read the code that
this policy describes.

The maintainer runs no server for Harbor and receives no data from the app. The app has no account
with us, no analytics or telemetry, no crash reporting, no advertising and no tracking code, and
it does not check for updates. Nothing it reads or stores is sent to the maintainer.

There is one exception, and it concerns Google. Release builds of the Mac app include a Google
sign-in client that belongs to a Google Cloud project the maintainer manages. When you use it:

- Google treats that project as the app you are giving access to, and shows its name on Google's
  consent screen.
- Your Google sign-in and your Google data go from Google to your Mac, never to the maintainer.
- Google can show the project's owner statistics about the project, such as how many people have
  signed in and how many API requests it made. It does not show the content of your data.
- While the client is in Google's testing mode, only Google accounts on its test-user list can
  sign in. That list is held in the maintainer's Google Cloud project (the maintainer is the
  GitHub account `adjad`). It holds only the Google address of each person who asked to be added,
  and it is used only to let those accounts sign in. To be removed, see
  [Your rights](#your-rights).

Apart from that list, the maintainer holds no data about the people who use Harbor.

You can avoid this by using your own Google OAuth client (Settings › Privacy › Advanced ›
Use your own OAuth client; see [docs/google-cloud-setup.md](docs/google-cloud-setup.md)).

If you open an issue, a discussion or a pull request on GitHub, what you post is public and is
handled by GitHub under its own privacy statement.

## What Harbor reads on your Mac

Harbor reads only what you give it access to, through macOS permissions you can change at any
time in System Settings › Privacy & Security:

- Mail (the Mail app's own store, which needs Full Disk Access) and Messages.
- Calendar, Reminders, Notes and Contacts.
- Files and documents you point it at, and attachments in mail and messages.
- What is on your screen, when you use Smart Search or ask Harbor about it, and a call's audio
  for meeting notes, through the Accessibility and Screen Recording permissions.
- School pages open in your browser, for Study, through the Accessibility API.
- Safari and Chrome history, only if you turn on Browser history (Settings › Advanced › Privacy
  and data). Query strings are removed before it is stored.
- The microphone, only while you ask by voice or take meeting notes.
- WhatsApp's own message store on this Mac, only in a build someone made themselves with WhatsApp
  turned on, and only once they connect it. Harbor's releases leave WhatsApp out (see
  [Other features you turn on](#other-features-you-turn-on)).
- If the Codex app is installed, the task list it keeps in `~/.codex`, so Harbor can tell you
  when a Codex task finishes or stalls. Harbor only reads it, and sends nothing.

## Where Harbor keeps data

On the Mac, Harbor keeps its data in `~/.moe` (in your home folder). This includes cached mail
and messages, chat history, memory, meeting transcripts, Study material, research, logs, the
records of a paired iPhone (in `~/.moe/phone_gateway`) and the downloaded models. Its files are
readable only by your macOS account.

Harbor also uses:

- the macOS Keychain, for cloud API keys, Study keys, your Google sign-in, Slack and Discord tokens,
  the engine's key and the vault key;
- `~/Library/Application Support/Harbor`, for battery history, the encrypted vault image and, while
  the vault is on, the engine and its models;
- the app's own preferences and caches (`com.harbor.assistant`);
- a service log in the system's temporary folder (`moe-backend.log`).

**Encryption.** The data in `~/.moe` is not encrypted by Harbor itself unless you turn on the
encrypted vault (Settings › Advanced › Privacy and data). It is then kept in an AES-256 encrypted
disk image whose key is in your Keychain. Without the vault, the data is protected by your Mac's own disk
encryption (FileVault), if it is on.

**Backups.** `~/.moe` is included in Time Machine backups, except the "Learn from my use" log,
which Harbor excludes (the one-line file `~/.moe/.google-linked-once` that keeps its Google pause is
not excluded; it holds only a time). Copies in old backups stay until the backups are deleted.

**How long things are kept.** Harbor keeps most things until you delete them. These have limits:

| What | How long |
| --- | --- |
| "Learn from my use" log | 90 days, and at most 200 MB |
| Gmail | The text of your newest mail and of the past week's; for older mail only the sender, subject and date, going back up to two years. With Gemini handles everything on: the text of the past 30 days' mail, and sender, subject and date going back up to ten years. Kept until you disconnect the account |
| Text read from attachments | 30 days after it was last used |
| Web pages saved by research | 30 days for the page text; the notes and sources stay until you delete them |
| Diagnostic records | 7 days |
| The engine's prompt cache | 7 days since last use |
| The start time Day gave each block (so it stays put) | 14 days |
| The Brief's email summaries and one-line gists, and its short summaries of your inbox and texts (written on this Mac, by the model the Brief uses or by fixed rules; with Gemini handles everything or remote inference on, that model is the cloud one) | Each email's summary up to 14 days, trimmed the next time the Brief reads mail, and at most the newest 2,000; the Emails tab's summaries and gists until a Brief rewrites them; the inbox and texts summaries (`~/.moe/cache/mail_gists.json`) until a newer one replaces each. Mail is read from about the past week. Disconnect & erase deletes that account's email summaries and the inbox summary (for every account); the texts summary stays |
| Meeting transcripts and notes | The newest 200 meetings; audio is never kept |
| Messages from Slack and Discord, and from WhatsApp in a build with it turned on | 90 days, and at most 5,000 messages per app |
| The list of chats each of those apps offers you to pick from (names and ids; for WhatsApp, every chat's name and phone-number id) | Until you disconnect the app |
| "People can ask Harbor": its log of questions | The last 300 questions, each kept for 30 days |
| "People can ask Harbor": notes people left | 30 days |
| "People can ask Harbor": meetings it booked | Until a day after each meeting starts |
| "People can ask Harbor": the people you allowed or blocked (user ids and display names) | Until you remove them (at most 500 people; past that the oldest go) |
| The action log (`audit.jsonl`) | Rotated by size: five older files of 8 MB each are kept |
| Chat history, memory facts, Study material | Until you delete them |

## Learn from my use

"Learn from my use" is **on by default**, and setup says so. While it is on, Harbor keeps a
private log on your Mac of what you asked and how it answered, including the mail, messages and
files it read to answer you, and messages from Slack and Discord. It is kept so that a future
version of Harbor can learn from how you use it. Nothing is trained on it today. It stays on your
Mac, nothing in it is sent anywhere, and it is not used to train any model shared with anyone
else. It is kept for 90 days (at most 200 MB) and is left out of Time Machine. Turn it off, or
delete the log, in Settings › Advanced › Privacy and data.

Only Ask conversations answered by Harbor's own model on your Mac are kept. Nothing is kept when
a cloud model or another app's model answers. A model call Harbor makes inside a tool during an
Ask (a long email's digest, reading an attachment or a picture) is kept too, while the log keeps
content. App control's own model calls, which read other apps' windows, are never kept.

**Once you link a Google account, the log stops keeping what you say.** (Harbor 0.1.10 and earlier kept what Harbor read from Google in this log.) From the moment a Google account is linked on
your Mac, Harbor keeps only one short count line per exchange in this log, whichever Ask
conversation it is. The line holds the time, a random id, the conversation's id, the model's name,
the engine's name (always `local`) and the names of the tools the answer called, each only in the
shape Harbor itself gives it (an id is 12 or 32 letters and digits, a model's name is a short name
with no spaces); anything else is left empty, so free text cannot ride in one of them. It holds no
question, answer, instruction, tool input or result. This is so that nothing Harbor read from
Google is written to the log, as Google's Limited Use rules require. The pause applies whether the
log is on or off, but while the log is off no log line is written (the two small pause files can
still be written, and older lines can still be blanked, as described below).

This does **not start again** when you disconnect Google, or when you delete the log's history, or
switch the log off and on. What Harbor learned from Google, such as facts from your mail, stays in
its memory and goes into later prompts, so a later line could hold it. The pause is kept in two
small files that hold no content: `google.json` in the log's folder (the pause, the time it
started, a mark that older lines were handled, and each day file's name, time and size as last
checked), and `.google-linked-once` in Harbor's data
folder, outside the log's folder, which holds only the time. Either one is enough to keep the log
paused, so deleting the log's folder, or restoring a backup, does not lift it by itself (the limits
below say when it can be lost). Harbor leaves the log paused when it cannot read one of them. What
starts the log again is a full reset (`/resetharbor`), and Harbor then
pauses it again at once if it finds any of the signs listed below. What you give up by linking
Google is the log's content for every conversation, Google-related or not. The log is not used for anything today, and nothing is trained on it.

**What Harbor treats as Google.** The pause starts when:

- you link a Google account;
- Harbor reads Google data anywhere: mail from a linked Google account, a Gmail search, sent mail
  or attachment, text kept from a Gmail attachment, Google Tasks, Google Calendar events, or Study
  pages imported from Google Drive, in a conversation or in the background;
- Harbor starts, or is about to write a line, and finds a sign that Google is or was linked: the
  Gmail sign-in file `~/.moe/gmail.json` (whatever it holds); a server in `~/.moe/mcp.json`,
  even a disabled one, that runs `workspace-mcp` (the Google tools helper), other than Harbor's own
  `google_workspace` entry as Harbor writes it (it keeps sign-ins in
  `~/.moe/google_workspace/credentials` and sets no other `WORKSPACE_MCP_` or `GOOGLE_MCP_`
  setting; an entry under that name that points elsewhere or sets another such setting does
  count); the folder `~/.moe/google_workspace` or `~/.moe/google_tasks`; Gmail mail in its mail
  caches; or Google Tasks or Google Calendar items stored;
- the first run of this version finds a Google trace in an older line (see Older lines).

A tool's result does not start it by itself. Harbor's own Google tools entry in Settings does not
start it by itself either, but the helper creates the folder `~/.moe/google_workspace` when it
starts, even before anyone signs in, and that folder does. A server you added yourself does not
start it unless it runs the Google tools helper (`workspace-mcp`), which does. The text "gcal:" or
"gtask:" in a web page or a file does not start it.

**Older lines.** Lines written by earlier versions are handled once, the first time this version
runs: when Harbor starts, when Settings reads or switches the log, or just before Harbor writes
its first new line, whichever comes first. Harbor first decides whether the pause applies: it is
already set, or one of the signs above is found, or an older line shows a Google trace (a call to
or result of a tool of the Google tools helper, or a Google Tasks or Calendar item's id inside a
result of Harbor's own calendar, reminder, task, day or brief tools). The pause is saved before any
file is touched. Then:

- **With the pause set, this removes content from your log.** Every exchange line becomes a count
  line, and every other line is deleted, including lines Harbor cannot read as log lines. Your
  earlier requests and answers in the log are gone, not only those that touched Google. Each day's
  file is replaced whole.
- **Without it, no older line is changed** at that time. If the pause is set later, the earlier
  lines are blanked as soon as it is set: when Google is linked, when Harbor first reads Google
  data, or when Harbor finds one of the signs above. The check below catches anything that missed.

On a Mac already paused by an earlier build, count lines written before the shape rule above are
rebuilt once with it, the first time this version runs.

**After the first run, while the pause is set.** At each start of Harbor, and each time Settings
reads or switches the log (never while a line is being written), Harbor looks again at the day
files that have changed since it last found them clean. A line that another copy of Harbor
without this rule (an older version sharing the same data folder, for example) added to a day
file is blanked in the same way: an exchange becomes a count line and anything else is deleted. A
file holding only count lines is left as it is. `google.json` records each clean file's time and
size, no content. A file Harbor cannot read or rewrite is tried again at the next check. When the
pause is set after the first run, for example by linking Google later, the same blanking runs at
once; this check is what retries it if saving the pause or a file failed then.

**Delete** clears the day files. It keeps the two small pause files, which hold no content.

**What Settings shows.** The Learn from my use row shows the switch as you left it. While the log
is on and paused as above it reads "On · paused on this Mac" and says only: "Paused: Harbor keeps
what it reads from Google out of this log, and Google has been linked or set up on this Mac, so
only a count of exchanges is kept here. Disconnecting does not start it again." "Set up" covers
the Google tools helper having started without a sign-in, which leaves its folder behind (see
What Harbor treats as Google). The general explanation of the log is not shown while it is paused.

**Limits.**

- The pause is only as complete as the ways listed above that start it. Google data that reaches
  the log before any of them fires would be kept. An account linked by another app that shares
  Harbor's Gmail file is noticed at the next write.
- A Mac where Google was linked and then fully erased before this version, and that has none of
  the signs (no `gmail.json`, because no OAuth client of your own was saved; no server you added to
  `mcp.json` that runs `workspace-mcp`; no `~/.moe/google_workspace` or `~/.moe/google_tasks`
  folder, because the helper never started and Tasks never synced; no Google items stored; no trace in its older lines), is not paused. Its older lines and
  its later lines keep their content. Harbor does not read the Keychain for this.
- If neither pause file can be saved (a full disk), or both are removed (by hand, or by restoring
  a backup made before Google was linked) and none of the signs is left, the pause is lost. Time
  Machine leaves out the log's folder, so only `.google-linked-once`, which sits in Harbor's data
  folder, is in a backup.
- Harbor counts `gmail.json`, `~/.moe/google_workspace` and `~/.moe/google_tasks` as signs
  because only Harbor's own Google sign-in, its Google tools helper and its Tasks sync create
  them. Another program that creates one of those paths would pause the log for good.
- When the check for the signs itself fails, that one line is kept as a count line and the pause is
  not started.
- Lines kept at the first run, or written since, while no Google account is linked stay as they
  are until one is linked; they are blanked as soon as the pause is set, or at the next start or
  Settings read if saving the pause or a file failed then.
  They hold no Google data, unless an earlier version linked and disconnected an account and left
  no sign Harbor can see.
- Lines that another copy of Harbor without this rule adds while the pause is set stay in the day
  files until the next start of Harbor or the next time Settings reads the log. Blanking
  rewrites each file through a new file, so old text can stay in free disk space until it is
  overwritten.
- The one-time change writes new files in place of the old ones; the old text can stay in free
  space on the disk until it is overwritten.

## Mail Harbor drafts

When you turn it on, mail that Harbor's model wrote ends with this line, after one blank line
(since Harbor 0.2.1; off by default since 0.2.2):

> Drafted with Harbor, an AI assistant.

It goes under mail Harbor sends, replies or drafts for you in Ask, including mail it writes
through the Google tools helper's Gmail tools (in a formatted mail, as its own paragraph), under a
note Harbor writes above a mail it forwards (never under the forwarded mail itself), under the
reply Harbor drafts in the Brief's reply box, under the "Reply drafted" cards Harbor prepares by
itself, and under a workflow's report when Harbor sends, drafts or schedules it by email, to you
or anyone else. It is never added
to words you dictated to Harbor in any of your messages in the conversation (for a workflow's
report, in the request that started it): a body whose words
appear, in order and unbroken, in one message you typed, and that is either four words or longer, or
shorter but the whole of what follows "saying", "say", "that", a colon or an opening quotation
mark. Text the app fills in for you when you choose "Ask about this" on an email is not your words.
The line is also never added to fixed template replies, to texts (iMessage or SMS) or chat
messages, and never twice. It is not
added to Harbor's daily plan mail to yourself. A reply that quotes an earlier mail from
Harbor can show that mail's line as well as its own.

In the Brief's reply box and on a "Reply drafted" card you can delete the line before you send,
and in a draft Harbor opens in Mail you can delete it there. The approval card in Ask cannot be
edited, so to send an Ask mail without it, turn the line off. It is off by default; turn it on in
Settings › Advanced › Replies › Mark mail drafted by Harbor. The choice is kept in
`~/.moe/mail/settings.json`. If you used Harbor 0.2.1 and never touched this switch, your mail
no longer gets the line from 0.2.2 on; turn the switch on to keep it. If you turned it on
yourself, it stays on.

## What can leave your device

Each item below says where data goes, when, what is sent, and whether it is on by default. In
every case the data goes directly from your device to that service. The maintainer never sees it.

### Always available: web lookups

When a question needs the web, Harbor sends only what that lookup needs (search words, a place
name or address, a stock symbol, or a web address) to a public service. These services also see
your device's IP address. There is no switch to turn web lookups off. The services are:

- **Search and reading:** DuckDuckGo, Wikipedia, OpenAlex, Google News (news search), any web page
  you or Harbor opens, and the Internet Archive's Wayback Machine, which receives the address of a
  page that could not be fetched. Brave Search, only if you set a Brave Search API key.
- **Weather:** Open-Meteo, wttr.in and the US National Weather Service.
- **Maps and travel:** OpenStreetMap's Nominatim, the Overpass API and the OSRM routing service.
  These can receive places taken from your calendar events when you ask about travel.
- **Stocks and prices:** Yahoo Finance, and other price pages Harbor opens.
- **Your public IP address:** ipify, when you ask for it.

Some of these services, among them Wikipedia and OpenStreetMap's Nominatim, ask apps to say who
they are. Harbor's requests to them say that they come from Harbor, and most give this
repository's address. That text is the same for everyone who uses Harbor; it does not identify you
or your device.

### When you download a model

The Mac app, the iPhone app and the Linux build download their AI models from **Hugging Face**
(huggingface.co and its download servers) when you choose Download. Hugging Face sees your IP
address and which model files are requested. No account is used and none of your content is sent.

### Cloud AI models (off by default)

You can connect a cloud model in Settings › Models with your own API key: **OpenRouter**, the
**Gemini API** (Google), **OpenAI**, or any other OpenAI-compatible service you name. When a task
runs on it, Harbor sends that task's prompt, conversation context, tool descriptions and tool
results, which can include your mail, messages, calendar, notes and files, and other people's
details in them. That includes messages Harbor reads from Slack and Discord to answer you: other
people wrote them, and their text goes to the provider with the rest of the task.

- **Gemini handles everything** (Settings › Models, off by default) sends every task to the
  Gemini API, including background reading for the Brief and Day, pictures, screen captures,
  voice recordings and meeting audio. The Meet tab says where the audio goes.
- **Remote inference** (set up by hand in `~/.moe/config.yaml`, off by default; see
  [docs/REMOTE_INFERENCE.md](docs/REMOTE_INFERENCE.md)) sends every task to one server you
  configure, including background reading for the Brief and Day. The last Intel build (0.1.8)
  works only this way.
- **Super Model and cloud roles** (Settings › Models, off by default) send only the kinds of work
  you switch on. Super Model sends questions an automatic check finds non-sensitive, with the
  public web results Harbor found; the check can miss something. Harbor asks before the first time
  each kind goes to a provider. A kind that an earlier version of Harbor already switched on keeps
  going to that provider until you answer: Harbor asks about it the next time it starts (Switch Off
  stops it) and on Settings › Models (Cancel stops it). If Harbor can't switch it off, it says so.
- Before a request leaves the Mac, Harbor replaces email addresses, phone numbers, card-like
  numbers and the names it knows with placeholders. This works by pattern and can miss things. It
  reduces what is sent; it does not guarantee that nothing identifying is sent.
- **Browser pages (Linux, only in a version with the browser link, and only after you connect a
  browser):** If you use a cloud model, the text of a browser page you ask about is sent to that
  provider, after Harbor removes what looks like a password, key or card number.
- **The provider's terms apply, not ours.** Check its data-use, retention and minimum-age rules.
  Two to know about:
  - **Gemini API on a free (unpaid) key:** outside the European Economic Area, Switzerland and the
    UK, Google may use what is sent to improve its products, and people at Google may read it.
    Google asks you not to send sensitive or personal information to the free service. For mail,
    messages and meetings, use a key from a Google Cloud project with billing turned on. See
    Google's terms at <https://aistudio.google.com/docs/terms>.
  - **OpenRouter** passes your request to the provider of the model you pick. Harbor asks
    OpenRouter to use only providers that do not keep or train on what they are sent, and says so
    if none is available. OpenRouter's own terms and your OpenRouter privacy settings also apply.

**Study** has its own connector (OpenRouter or the Gemini API) with a key used only for Study.
When you ask for study material, Harbor sends the text of the school pages and Drive files you
added, which can include classmates' discussion posts. Slides and PDFs can be sent to the Gemini
API as whole files. "Find materials" also sends the title and address of outside links to the
Study model, and then downloads the ones it judges to be public readings, without cookies or
sign-in.

### Google (off until you sign in)

If you sign in with Google, Harbor asks for these permissions in one Google consent screen:

| Permission | What Harbor uses it for |
| --- | --- |
| `gmail.readonly` (required) | Read your Gmail for the Brief, Day and Ask |
| `calendar.readonly` | Read your Google Calendar |
| `drive.readonly`, `documents.readonly`, `spreadsheets.readonly`, `presentations.readonly` | Read Drive files, Docs, Sheets and Slides you ask about or add to Study |
| `chat.messages.readonly`, `chat.spaces.readonly` | Read Google Chat |
| `contacts.readonly` | Look up your Google contacts |
| `tasks.readonly` | Read your Google Tasks |
| `tasks` (read and write) | Add, complete, edit and delete Google Tasks when you ask, with the same confirmations as reminders |

All of these are read-only except `tasks`. You can untick any of them on Google's screen except
Gmail.

- Harbor's Google tools run through **workspace-mcp**, an open-source helper that Harbor downloads
  from PyPI the first time you connect Google (with a Python runtime for it, which uv may download
  from the python-build-standalone project on GitHub). It runs on your Mac. While Google is
  connected it keeps a copy of your Google sign-in in a private file under `~/.moe`.
- The helper can open its own Google consent screen to ask for more access, for example to send a
  Gmail message or edit a Drive file, if a request needs it. Nothing is added unless you approve
  it on Google's screen, and Harbor still shows its approval card before the action.
- Mail, calendar and tasks are refreshed every few minutes while you are signed in.
- Google data goes to a cloud AI model only if you connect one, as described above.

**Limited Use.** Harbor's use and transfer to any other app of information received from Google
APIs will adhere to the [Google API Services User Data Policy](https://developers.google.com/terms/api-services-user-data-policy),
including the Limited Use requirements. Harbor uses Google data only to provide the features you
use, keeps it on your device, never sells it, never uses it for advertising, and does not use it
to train AI models. It goes to another service only when you send it there yourself, such as to a
cloud model you connected, and a cloud model gets it only if you turn one on. Harbor keeps it on
your Mac, in `~/.moe`. Once a Google account is linked, the "Learn from my use" log keeps no
content at all, only a count line per exchange, within the limits listed under [Learn from my use](#learn-from-my-use).

### Other features you turn on

- **Sending mail and messages.** Mail and texts go through the Mail and Messages apps to the
  people you approve on a card. Each send is logged in `~/.moe/audit.jsonl`. Mail Harbor's model
  wrote carries a line saying so (see [Mail Harbor drafts](#mail-harbor-drafts)).
- **Text me** (Settings › Brief, off by default). Harbor texts your own phone number or iMessage
  address through Messages, so the text passes through Apple's iMessage service or your carrier.
  A text holds fixed words plus a title, such as a reminder or event name, of up to 80 characters.
  At most 12 a day.
- **Voice and meeting notes.** The audio is turned into text by the model on your Mac and is not
  kept. When a cloud model handles everything (for example with Gemini handles everything on), the
  audio and transcript go to that provider instead.
- **Slack and Discord** (Settings › Apps, off until you connect each one).
  Harbor reads the chats you pick and sends messages after you approve them. Slack uses your Slack
  user token, so messages are posted as you. Discord uses a bot you create, so messages are posted
  as your bot. Messages Harbor reads from these apps go to a cloud model when one handles the task
  (see above).
  - **WhatsApp is not in Harbor's releases.** WhatsApp offers no official API for an app to read a
    person's own messages or send them. Harbor's WhatsApp connection reads the WhatsApp app's
    private message store on the Mac and sends by opening the chat with WhatsApp's own link and
    pressing Return in the app. The project could not show that this keeps within WhatsApp's
    [Terms of Service](https://www.whatsapp.com/legal/terms-of-service): their "Acceptable Use Of
    Our Services" section bars "auto-messaging", which the send most likely is, and bars collecting
    information about users or reaching WhatsApp through automated means in ways WhatsApp has not
    authorised. That is the project's reading, not legal advice. So every packaged build leaves
    WhatsApp out unless the person building it turns it on, and a release build refuses to. A
    build without WhatsApp never reads WhatsApp's store or opens WhatsApp. In Ask on the model-led
    path (Harbor's own model on your Mac, or a cloud model with parity routing), Harbor tries to
    stop a send when WhatsApp is named as the way to send it, and says WhatsApp isn't part of this
    build. This is a best effort, not a guarantee. It looks only at your own words, never at what
    the model puts in the message. It counts WhatsApp as the way to send when you use it as the verb
    ("WhatsApp Sam that I'm late"), name it right after a send word ("send Sam the address on
    WhatsApp", "tell Sam on WhatsApp", "tell Sam I'm late via WhatsApp"), ask for "a WhatsApp" or
    the family WhatsApp group as who gets it, or put it first ("on WhatsApp, tell Sam", "use
    WhatsApp to tell Sam"). It sends as asked when you also name another way to send (for example
    Messages, Mail or Slack), when you say not to use WhatsApp ("text him instead of WhatsApp",
    "not on WhatsApp"), or when WhatsApp is only inside the message's own words ("tell Sam to call
    me on WhatsApp", "tell Sam I'll send the photos via WhatsApp"). A bare go-ahead right after
    such a request is read as a follow-up and stopped too: "send" (with "it", "that", "the
    message" or similar, and optionally "to him", "to her" or "to them"), alone or after a short
    lead of up to four words such as "ok," or "looks good,". A go-ahead that names someone else,
    or that comes two messages later, is not. Phrasings it cannot read clearly are let through,
    including some that do mean WhatsApp, such as "tell Sam I'm running late on WhatsApp". On
    paths without the check (a cloud model without parity routing, for example) WhatsApp is simply
    not offered. Every send, stopped or not, still shows a card that names the real app and waits
    for your yes. When it starts, it
    erases what an earlier build with WhatsApp kept: the messages in `~/.moe/platforms/whatsapp`,
    WhatsApp's chat list and your chat choices, the names Harbor learned from it and the quotes
    kept for dates it added from WhatsApp chats. As with Disconnect & erase, chats in Harbor that
    quoted those messages, the "Learn from my use" log and memory facts stay until you delete them.
    Nothing in WhatsApp itself is touched. Someone who builds Harbor with WhatsApp on does so
    against that reading and at the risk of their own WhatsApp account; Harbor itself makes no
    network call for it.
  - **Slack:** connecting may need your Slack workspace admin's permission (many workspaces
    require it), and if it is a work workspace your employer's rules apply. Slack's [API terms](https://slack.com/terms-of-service/api)
    apply to the app you create.
  - **Discord:** the bot is your own Discord application, so you are its developer under Discord's
    [Developer Terms of Service](https://discord.com/developers/docs/policies-and-agreements/developer-terms-of-service)
    and [Developer Policy](https://discord.com/developers/docs/policies-and-agreements/developer-policy).
    Tell the members of each server that the bot reads the channels you picked, and how they can
    ask you to remove what it kept.
- **"People can ask Harbor"** (the Slack and Discord bot, off by default).
  People you allow in your workspace or server can ask when you are free. The bot answers with
  fixed sentences holding times, days and your first name, never event details.
  - If you turn on "Ask for a meeting" (off by default), people you allow can ask the bot to book a
    meeting with you. A booking waits for your Approve in Settings › Apps, unless you turned on
    "Book without asking" for that person; then the bot puts it on your calendar straight away
    and tells you.
  - If you also turn on "Cancel or move a meeting they booked through Harbor" (off by default),
    the bot cancels a meeting it booked for that person when they reply "yes cancel". A move waits
    for your Approve, or, for someone who books without asking, happens when they reply
    "yes move". The bot never touches any other event.
  - Events it adds are titled "Meeting via Slack (user …)" or "Meeting via Discord (user …)", with
    the person's user id, never their name or words.
  - Harbor keeps a record on your Mac of the people you allowed or blocked (their platform user ids
    and display names), the questions they asked (the type, what was shared, and when), notes they
    left, meetings waiting or booked, and replies waiting to be posted. How long each part is kept
    is in the table above; how to delete it is under
    [Your choices](#your-choices-and-deleting-your-data).
  - Let the people in your workspace know that the bot is yours and that it is automated.
- **iPhone pairing.** If you pair the iPhone app with your Mac, your chats, Today and model files
  travel between them over Tailscale, inside its encrypted WireGuard connection. Tailscale's
  service, which you sign in to, sets up that connection under its own terms.
- **Other Macs as helpers** (developer setups, set up by hand from the source code). If you add
  another Mac on your Tailscale network as a model node, prompts are sent to it. A Mac mini helper
  can also be sent Study, Canvas and research jobs. A MacBook Air helper reads mail and messages
  on that Mac and sends summaries of them back over Tailscale.
- **Other local model apps** (such as Ollama or LM Studio) that you connect get the prompts and
  tool results for the tasks you give them.
- **MCP servers and skills you add** run on your Mac with the access you give them. An MCP server
  can download its own code (for example through `npx`) and contact its own services.
- **Report a Problem** builds a file that you save yourself. Nothing is uploaded. Read it before
  you share it.

## Harbor for iPhone (not yet released)

The iPhone app has three modes. You pick one in Settings, and the first time you open the app it
explains them.

- **iPhone:** the model runs on the phone and your chats are not sent anywhere. The model is
  downloaded from **Hugging Face** (huggingface.co and its download servers), which sees your IP
  address and which model files are requested, or copied from your paired Mac.
- **Mac:** the phone sends your messages to Harbor on your own Mac over Tailscale, as described
  above. The chat is then also kept in Harbor's chat history on that Mac, and the Mac may pass it
  to a cloud model if you set one up there.
- **Cloud:** your message and the recent chat go to the provider you set up (OpenRouter, OpenAI or
  another OpenAI-compatible service) with your own key, under that provider's terms. Before the
  first chat goes to a provider, the app names it and asks you, once for each provider address.
  On OpenRouter, the app asks for providers that do not keep or train on what they are sent, and
  says so if the model you picked has none.

Chats from all three modes are saved on the phone, in the app's own storage, and are left out of
iCloud and computer backups. The API key and the pairing with your Mac are kept in the iPhone
Keychain, on this device only. Settings such as the mode, the provider address and which
providers you allowed are kept in the app's preferences. Downloaded models are left out of
backups. The iPhone app has no analytics, no crash reporting and no account.

To delete: swipe a chat away; Unpair or Remove key in Settings; delete a downloaded model in
Settings; or delete the app, which removes everything it kept on the phone. Chats sent in Mac mode
are deleted on the Mac separately.

## Harbor for Linux (not yet released)

The Linux build keeps its data in `~/.moe`, downloads its model from Hugging Face, and makes the
same web lookups as the Mac app. It does not read mail, messages or calendars.

## Other people's information

Your mail, messages, calendars and meetings contain other people's information. Harbor keeps it on
your Mac. If you connect a cloud model, Google, Slack or Discord, or send a message, some of it
goes to that service because you chose to send it. You are responsible for that choice. If you use
Harbor for work, check your employer's rules before sending work mail or files to a cloud model.

**Meetings.** Meeting notes record what is said. The law on recording conversations differs from
place to place, and some places require everyone's consent. Tell the people in the meeting before
you record, and follow your local law.

## Children

Harbor is for people 18 and over, and the Mac app's setup says so. It is not directed at children, and the
maintainer collects no information through Harbor from anyone, of any age. Cloud model providers
set their own minimum ages too: the Gemini API, for example, requires users to be 18 or older.
Check the terms of the provider you connect.

## Your choices and deleting your data

Settings is the gear in the notch, or ⌘,.

- **Cloud models:** Settings › Models › disconnect the provider. **Study:** Remove key on the
  Study key card.
- **Gemini handles everything** (Settings › Models) and **Learn from my use** (Settings ›
  Advanced › Privacy and data) each have a switch. You can delete the use log from the same place.
- **The line under mail Harbor drafts** (off by default): Settings › Advanced › Replies › Mark
  mail drafted by Harbor.
- **Google:** **Disconnect & erase** on the account in Settings › Privacy revokes Harbor's access
  with Google and deletes the account's sign-in, the mail, calendar and Google Tasks Harbor cached,
  its mail summaries and the saved daily summary, the items it suggested from that account, alerts
  held for after quiet hours, text read from its attachments and the Google tools helper's copy of
  the sign-in. It does **not** delete chats that quoted that
  account, the "Learn from my use" log, the action log, saved research, memory facts learned
  from it, Debug Mode recordings and corpus exports, Harbor's service and diagnostic logs
  (diagnostics clear after 7 days), or the engine's prompt cache (cleared 7 days after it was
  last used). Delete those separately, or use Reset.
- **Slack and Discord** (and WhatsApp, in a build with it turned on): Disconnect & erase in
  Settings › Apps deletes that app's
  tokens, the messages Harbor kept, the list of chats and your chat choices, and the names Harbor
  learned from it. It does **not** delete chats in Harbor that quoted those messages, the "Learn
  from my use" log (which can hold messages Harbor read to answer you), memory facts learned from
  them, the action log, or the "People can ask Harbor" record. Delete those separately, or use
  Reset. Revoke the token on Slack or Discord too.
- **"People can ask Harbor":** in Settings › Apps, Clear all under Recent questions empties the
  log of questions, and the notes have their own Clear all. Remove on a person deletes them from the
  list and drops what was waiting for them or from them; their notes and log lines stay until
  those expire or you clear them. The list of people stays until you remove each one, and
  Disconnect & erase does not touch it. Reset deletes all of it.
- **Memory:** use Forget on a fact in the Harbor window's Memory. **Chats:** Delete chat.
  **Meetings:** Delete on the meeting. **Learned routines:** Forget in Settings › Advanced ›
  Privacy and data.
- **Reset Harbor:** type `/resetharbor` in Ask, or use Settings › Advanced › Troubleshooting ›
  Reset Harbor. Either way Harbor asks before it erases anything. It deletes everything in
  `~/.moe` except the downloaded models and the engine, removes the cloud, Study, Google, Slack
  and Discord keys Harbor saved in the Keychain, resets its settings, privacy permissions and
  caches, empties the service log, and revokes its Google access. It does not delete: the models
  and the engine, the encrypted vault itself (it stays on, emptied), Time Machine copies, data on
  a paired iPhone or another Mac, or copies already held by Google, cloud providers or other
  services.
- **Uninstall:** run Reset first, then quit Harbor and move Harbor.app to the Trash. To remove
  everything else, delete `~/.moe` and `~/Library/Application Support/Harbor`, and delete any
  items whose name starts with `com.harbor` (or `com.wisp`, from older versions) in the Keychain
  Access app.
- **Your own copy:** everything Harbor keeps is in `~/.moe`, so you can copy it.

Permissions you gave in System Settings can be turned off there at any time. Google access can
also be removed at <https://myaccount.google.com/permissions>.

## Security

- Keys and tokens are kept in the macOS Keychain, not in files, and are sent only to the service
  they belong to. Harbor's service reads them through macOS's own `security` tool, so the
  Keychain protects them from other users and while the Mac is locked, but not from another
  program already running as you. [SECURITY.md](SECURITY.md) explains this in full.
- Harbor's own service listens only on your Mac and needs a key that changes every launch. (The
  phone gateway, if you start it to pair an iPhone, also answers your paired iPhone over
  Tailscale.)
- Text from mail, web pages, school pages and files is treated as data, never as instructions.
- **Full access is on by default**, and setup says so. With it on, Harbor runs commands on your Mac, changes and moves
  files (including deleting single files), writes drafts and tidies your mailbox (archive, mark as
  read) without asking. It still asks every time before it sends anything as you, changes your
  calendar or contacts, deletes a folder or many files at once, installs a tool, runs
  AppleScript, a skill or an MCP tool, or touches saved sign-ins and keys. Turn Full access off in
  Settings › Privacy › What Harbor may do; then other changes ask first too.
- Two features act without asking each time, once you turn them on. **Let Harbor act for me**
  (off by default) adds events and deadlines to Calendar and Reminders from messages and verified
  emails of people you know, holds time on your Day plan and adds reply reminders, each with an
  Undo; it never sends, replies, deletes or pays. **People can ask Harbor** books a meeting for a
  person you let book without asking, and cancels or moves a meeting it booked when that person
  confirms (see above).
- Release builds are not yet notarized by Apple. Download Harbor only from this repository's
  Releases page and check the file's SHA-256 (see the README).

No software is perfectly secure. To report a security problem, see [SECURITY.md](SECURITY.md).

## Your rights

Privacy laws such as the GDPR, the UK GDPR and the California Consumer Privacy Act give you rights
to access, correct, delete and move your personal data, and to object to some uses. Apart from
the Google test-user list described in [Who publishes Harbor](#who-publishes-harbor), the
maintainer holds no data about you. The data Harbor keeps is on your own device, under your control, and you
can use the steps above.

**The Google test-user list.** The maintainer (GitHub account `adjad`) holds it in the project's
Google Cloud project. It holds only the Google address you asked to have added, and is used only
to let that account sign in. To be removed, remove Harbor's access at
<https://myaccount.google.com/permissions>, then ask the maintainer through the channel you used to
join the list, or open a GitHub issue asking to be removed from the test-user list. Do not put
your address in the issue: the maintainer will reply with a private way to tell them which
address to remove.

For data you sent to a cloud model, Google, Slack, Discord, Tailscale, Hugging Face or a web
service, contact that company: it is the one holding it.

## No sale, no ads, no tracking

The maintainer does not sell or share personal data, show ads, track you across apps or websites, or
use analytics.

## Changes to this policy

If this policy changes, the date at the top changes, and the change is listed in the release
notes of the next release. Every past version is in this file's history on GitHub.

## Contact

- Who to contact: the maintainer of <https://github.com/adjad/Harbor> (GitHub account `adjad`).
- Questions about this policy or Harbor, and privacy requests: open an issue at
  <https://github.com/adjad/Harbor/issues/new/choose>. Issues are public, so do not include personal
  data. Once private reporting is turned on for the repository, you can also use it for a privacy
  request that needs personal details (see [SECURITY.md](SECURITY.md)).
- Security problems: report them privately as described in [SECURITY.md](SECURITY.md).
