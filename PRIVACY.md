# Harbor privacy policy

Last updated: 5 December 2026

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

Harbor is an open-source project by The Harbor Authors, published under the Apache License 2.0
at <https://github.com/adjad/Harbor>. Anyone can read the code that this policy describes.

The authors run no server for Harbor and receive no data from the app. The app has no account
with us, no analytics or telemetry, no crash reporting, no advertising and no tracking code, and
it does not check for updates. Nothing it reads or stores is sent to the authors.

There is one exception, and it concerns Google. Release builds of the Mac app include a Google
sign-in client that belongs to a Google Cloud project the authors manage. When you use it:

- Google treats that project as the app you are giving access to, and shows its name on Google's
  consent screen.
- Your Google sign-in and your Google data go from Google to your Mac, never to the authors.
- Google can show the project's owner statistics about the project, such as how many people have
  signed in and how many API requests it made. It does not show the content of your data.
- While the client is in Google's testing mode, only Google accounts that the maintainer has
  added to its test-user list can sign in. The maintainer therefore holds the list of those
  Google addresses, and uses it only to let those accounts sign in.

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
- WhatsApp's own message store on this Mac, only if you connect WhatsApp (not yet released).
- If the Codex app is installed, the task list it keeps in `~/.codex`, so Harbor can tell you
  when a Codex task finishes or stalls. Harbor only reads it, and sends nothing.

## Where Harbor keeps data

On the Mac, Harbor keeps its data in `~/.moe` (in your home folder). This includes cached mail
and messages, chat history, memory, meeting transcripts, Study material, research, logs and the
downloaded models. Its files are readable only by your macOS account.

Harbor also uses:

- the macOS Keychain, for cloud API keys, Study keys, your Google sign-in, Slack and Discord tokens,
  the engine's key, iPhone pairing data and the vault key;
- `~/Library/Application Support/Harbor`, for battery history, the encrypted vault image and, while
  the vault is on, the engine and its models;
- the app's own preferences and caches (`com.harbor.assistant`);
- a service log in the system's temporary folder (`moe-backend.log`).

**Encryption.** The data in `~/.moe` is not encrypted by Harbor itself unless you turn on the
encrypted vault (Settings › Advanced › Privacy and data). It is then kept in an AES-256 encrypted
disk image whose key is in your Keychain. Without the vault, the data is protected by your Mac's own disk
encryption (FileVault), if it is on.

**Backups.** `~/.moe` is included in Time Machine backups, except the "Learn from my use" log,
which Harbor excludes. Copies in old backups stay until the backups are deleted.

**How long things are kept.** Harbor keeps most things until you delete them. These have limits:

| What | How long |
| --- | --- |
| "Learn from my use" log | 90 days, and at most 200 MB |
| Gmail | The text of your newest mail and of the past week's; for older mail only the sender, subject and date, going back up to two years (ten in Gemini for everything). Kept until you disconnect the account |
| Text read from attachments | 30 days after it was last used |
| Web pages saved by research | 30 days for the page text; the notes and sources stay until you delete them |
| Diagnostic records | 7 days |
| The engine's prompt cache | 7 days since last use |
| Meeting transcripts and notes | The newest 200 meetings; audio is never kept |
| Messages from Slack, Discord and WhatsApp (not yet released) | 90 days, and at most 5,000 messages per app |
| The "ask my Harbor" bot's log (not yet released) | The last 300 questions |
| The action log (`audit.jsonl`) | Rotated by size: five older files of 8 MB each are kept |
| Chat history, memory facts, Study material | Until you delete them |

## Learn from my use

"Learn from my use" is **on by default**. While it is on, Harbor keeps a private log on your Mac
of what you asked and how it answered, including the mail, messages and files it read to answer
you. It is kept so that a future version of Harbor can learn from how you use it. Nothing is
trained on it today, and nothing in it is sent anywhere. It is kept for 90 days (at most 200 MB)
and is left out of Time Machine. Turn it off, or delete the log, in Settings › Advanced ›
Privacy and data. Setup says that it starts on.

## What can leave your device

Each item below says where data goes, when, what is sent, and whether it is on by default. In
every case the data goes directly from your device to that service. The authors never see it.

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

### When you download a model

The Mac app, the iPhone app and the Linux build download their AI models from **Hugging Face**
(huggingface.co and its download servers) when you choose Download. Hugging Face sees your IP
address and which model files are requested. No account is used and none of your content is sent.

### Cloud AI models (off by default)

You can connect a cloud model in Settings › Models with your own API key: **OpenRouter**, the
**Gemini API** (Google), **OpenAI**, or any other OpenAI-compatible service you name. When a task
runs on it, Harbor sends that task's prompt, conversation context, tool descriptions and tool
results, which can include your mail, messages, calendar, notes and files, and other people's
details in them.

- **Cloud-only mode** (Settings › Models; the only way to run Harbor on an Intel Mac) sends every
  task to the one server you set up, including background reading for the Brief and Day.
  **Gemini for everything** is this mode with the Gemini API as the server; it also sends
  pictures, screen captures, voice recordings and meeting audio. The Meet tab says where the
  audio goes.
- **Super Model and cloud roles** (Settings › Models, off by default) send only the kinds of work
  you switch on. Super Model sends questions an automatic check finds non-sensitive, with the
  public web results Harbor found; the check can miss something. Harbor asks before the first time
  each kind goes to a provider.
- Before a request leaves the Mac, Harbor replaces email addresses, phone numbers, card-like
  numbers and the names it knows with placeholders. This works by pattern and can miss things. It
  reduces what is sent; it does not guarantee that nothing identifying is sent.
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
cloud model you connected.

### Other features you turn on

- **Sending mail and messages.** Mail and texts go through the Mail and Messages apps to the
  people you approve on a card. Each send is logged in `~/.moe/audit.jsonl`.
- **Text me** (Settings › Brief, off by default). Harbor texts your own phone number or iMessage
  address through Messages, so the text passes through Apple's iMessage service or your carrier.
  A text holds fixed words plus a title, such as a reminder or event name, of up to 80 characters.
  At most 12 a day.
- **Voice and meeting notes.** The audio is turned into text by the model on your Mac and is not
  kept. In cloud-only mode (for example Gemini for everything), the audio and transcript go to
  that provider instead.
- **Slack, Discord and WhatsApp** (Settings › Apps, off until you connect each one; not yet
  released). Harbor reads the chats you pick and sends messages after you approve them. Slack uses
  your Slack user token, so messages are posted as you. Discord uses a bot you create, so messages
  are posted as your bot. WhatsApp is read from the WhatsApp app's store on this Mac and sent
  through the WhatsApp app; Harbor itself makes no network call for it.
- **"People can ask Harbor"** (the Slack and Discord bot, off by default; not yet released).
  People you allow in your workspace or server can ask when you are free. The bot answers with
  fixed sentences holding times, days and your first name, never event details. Harbor keeps a
  record on your Mac of the people who asked, with their platform user ids and display names, the
  type of each question, what was shared, and any note they left. You can clear it in Settings ›
  Apps. Let the people in your workspace know that the bot is yours and that it is automated.
- **iPhone pairing.** If you pair the iPhone app with your Mac, your chats, Today and model files
  travel between them over Tailscale, inside its encrypted WireGuard connection. Tailscale's
  service, which you sign in to, sets up that connection under its own terms.
- **Other Macs as model helpers.** If you add another Mac on your Tailscale network as a model
  node, prompts are sent to it.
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

Harbor is not directed to children under 13. The authors collect no information through Harbor
from anyone, of any age. Cloud model providers set their own minimum ages: the Gemini API, for
example, requires users to be 18 or older. Check the terms of the provider you connect. If a minor uses Harbor, a parent, guardian or school
should decide which features and providers are suitable, and Study's cloud features need an
account the user is old enough to hold.

## Your choices and deleting your data

Settings is the gear in the notch, or ⌘,.

- **Cloud models:** Settings › Models › disconnect the provider. **Study:** Remove key on the
  Study key card.
- **Gemini for everything** and **Learn from my use** each have a switch. You can delete the use
  log from the same place.
- **Google:** **Disconnect & erase** on the account in Settings › Privacy revokes Harbor's access
  with Google and deletes the account's sign-in, the mail, calendar and Google Tasks Harbor cached,
  its mail summaries and the saved daily summary, the items it suggested from that account, alerts
  held for after quiet hours, text read from its attachments and the Google tools helper's copy of
  the sign-in. It does **not** delete chats that quoted that
  account, the "Learn from my use" log, the action log, saved research, or memory facts learned
  from it. Delete those separately, or use Reset.
- **Slack, Discord and WhatsApp:** Disconnect & erase in Settings › Apps deletes the tokens, the
  messages Harbor kept and your chat choices. Revoke the token on Slack or Discord too. The "People
  can ask Harbor" record is cleared with Clear all on its card in Settings › Apps.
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
  items whose name starts with `com.harbor` in the Keychain Access app.
- **Your own copy:** everything Harbor keeps is in `~/.moe`, so you can copy it.

Permissions you gave in System Settings can be turned off there at any time. Google access can
also be removed at <https://myaccount.google.com/permissions>.

## Security

- Keys and tokens are kept in the macOS Keychain, not in files, and are sent only to the service
  they belong to. Harbor's service reads them through macOS's own `security` tool, so the
  Keychain protects them from other users and while the Mac is locked, but not from another
  program already running as you. [SECURITY.md](SECURITY.md) explains this in full.
- Harbor's own service listens only on your Mac and needs a key that changes every launch.
- Text from mail, web pages, school pages and files is treated as data, never as instructions.
- Sending mail or messages, calendar changes, permanent deletes and other risky actions always
  wait for your approval.
- Release builds are not yet notarized by Apple. Download Harbor only from this repository's
  Releases page and check the file's SHA-256 (see the README).

No software is perfectly secure. To report a security problem, see [SECURITY.md](SECURITY.md).

## Your rights

Privacy laws such as the GDPR, the UK GDPR and the California Consumer Privacy Act give you rights
to access, correct, delete and move your personal data, and to object to some uses. Because the
authors receive no data from Harbor, there is nothing about you for us to give, correct or delete.
The data Harbor keeps is on your own device, under your control, and you can use the steps above.

For data you sent to a cloud model, Google, Slack, Discord, Tailscale, Hugging Face or a web
service, contact that company: it is the one holding it. To be removed from the Google test-user
list, remove Harbor's access at <https://myaccount.google.com/permissions> and ask the maintainer
through the channel you used to join the list.

## No sale, no ads, no tracking

The authors do not sell or share personal data, show ads, track you across apps or websites, or
use analytics.

## Changes to this policy

If this policy changes, the date at the top changes, and the change is listed in the release
notes of the next release. Every past version is in this file's history on GitHub.

## Contact

- Questions about this policy or Harbor: open an issue at
  <https://github.com/adjad/Harbor/issues/new/choose>. Issues are public, so do not include personal
  data.
- Security problems: report them privately as described in [SECURITY.md](SECURITY.md).
