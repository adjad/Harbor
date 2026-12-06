<p align="center">
  <img src="docs/assets/harbor-wordmark.svg" alt="Harbor" width="320">
</p>

<p align="center">
  <a href="https://github.com/adjad/Harbor/releases/latest"><b>Download the latest Harbor</b></a>
  · <a href="docs/releases/0.1.10.md">What's new in 0.1.10</a>
  · <a href="PRIVACY.md">Privacy</a>
</p>

<p align="center">
  <img src="docs/screenshots/notch-open.png" alt="Harbor's Brief open under the MacBook notch: a drafted reply to Maya about the roadmap, a free-time block for a lab report, a dentist reminder, today's calendar, to-dos and the messages that need a reply" width="760">
</p>

<table>
  <tr>
    <td width="50%"><img src="docs/screenshots/ask.png" alt="Ask: the question 'When am I meeting Maya Okafor next?' answered with today's lunch at 12 PM and the 3:30 PM design review"></td>
    <td width="50%"><img src="docs/screenshots/day.png" alt="Day: a week row, the current standup as a card, then the day's agenda with classes, meetings, a call and two suggested work blocks"></td>
  </tr>
  <tr>
    <td width="50%"><img src="docs/screenshots/ideate.png" alt="Ideate brainstorming names for a plant shop: four names with a line on each, which two to explore first, then buttons for more ideas, refining, sketching or drafting it"></td>
    <td width="50%"><img src="docs/screenshots/brief.png" alt="Brief: Ready for you, with a drafted reply waiting for your tap, then Your lists with to-dos and Needs attention"></td>
  </tr>
</table>

The people, mail and events in these pictures are invented.

Harbor is a private assistant for the Mac. It lives in the notch (or the menu bar on a Mac without
one), reads your mail, messages, calendar and reminders on the Mac, and works out what needs you
today. The AI that does the reading is a local Gemma model running on Apple silicon, so by default
your mail, messages and files are read on the computer and are not sent to an AI service. Harbor
does look things up on the web (weather, maps, news, search) when a request needs it, and that
sends the search terms or place to the site that answers. Cloud AI models and Google sign-in are
off until you turn them on. [PRIVACY.md](PRIVACY.md) lists everything that can leave the Mac.

Harbor is a Swift app plus a bundled Python (FastAPI) service. Harbor's own code is licensed under
Apache-2.0; the app also bundles other open-source software and downloads AI models under their own
licences (see [License](#license)).

## Features

- **Ask.** Type or speak a request. Harbor looks through mail, messages, calendar, reminders and
  notes, searches the web when it needs to, and can act: draft mail and texts, add events and
  reminders, open apps. Sending, and calendar changes you ask for, always wait for your approval.
  Full access is on by default, and setup says so: commands and file changes then run without
  asking. Turn it off in Settings › Privacy › What Harbor may do; see [Privacy](#privacy).
  Smart Search (Cmd-Shift-F) answers a question about the document on your screen and shows the
  passage it came from.
- **Brief.** What needs you, refreshed a few times a day, in two zones. "Ready for you" is what
  Harbor got ready before you asked: a drafted reply (sent only when you tap Send), deadlines and
  bills found in mail, and anything it added for you, with Undo. "Your lists" holds the rest of
  today's calendar, to-dos from every source, school work and the mail and texts that need you.
- **Day.** A row for the week, the next event as a card (Open in Calendar, and Move… where it can
  be moved), then the rest of the day as a time-ordered agenda of meetings, reminders and open
  time, school deadlines and suggested study blocks. A study block stays in Harbor until you tap
  "Add to calendar" on it; that tap books exactly that block in your calendar, and Undo removes it
  again. If you turn on "Add Harbor's plan to your calendar", Harbor's study blocks and the work you
  kept are written to the calendar you chose, except a time Harbor holds on its own when you let it
  act for you, which stays in Harbor.
- **Study.** Reads coursework from Canvas pages you have open in your browser (through the
  Accessibility API; Harbor never submits, posts or types on a school site) and from Google Docs
  and Slides you pick in Google Drive. It makes study guides, practice quizzes, short lessons and
  flash cards. Study material is written by a cloud model you connect with your own key
  (OpenRouter or the Gemini API). Harbor is for people 18 and over, and each provider also sets
  its own minimum age; for the Gemini API it is 18. Check your school's rules on AI tools before
  you use it. Drive slides and PDFs are sent
  whole to the Gemini API, which reads them page by page. "Find materials" on a Canvas course opens
  the course's pages as tabs in your browser, reads them, closes them again and lists the readings
  they link to. It never opens quizzes, tests, surveys, assignments, submissions or outside tools.
  Nothing is added until you tick it. Details are in [docs/STUDY_TAB.md](docs/STUDY_TAB.md).
- **Ideate.** A creative partner for brainstorming, refining an idea, sketching out its rough shape
  (an outline, a flow, a small text diagram) and first drafts, in four modes (Brainstorm, Refine,
  Sketch, Write). It runs on the model Ask already uses, so nothing extra loads, and it only talks:
  it never runs anything or changes anything on your Mac. In Ask, "brainstorm …" or "give me ideas
  for …" opens it.
- **Text me** (off by default). Harbor can text your own phone through Messages on this Mac, so a
  reminder reaches you away from the Mac. Settings › Brief › Text me.

Ask, Brief and Day are always in the notch. You can add up to two extra tabs from Meet, Study and
Ideate, in setup or in Settings (the gear in the notch, or ⌘,) › General.

Also in the app: meeting notes, reading files attached to email, and an optional mode where Harbor
adds events and reminders by itself from trusted sources (off until you say yes, with an Undo on
each action). See [CHANGELOG.md](CHANGELOG.md).

Harbor is an AI assistant: its answers, summaries and drafts are written by an AI model and can be
wrong. Check anything important. Mail Harbor's model writes for you in Ask (including a note on a
forward and Gmail written through the Google tools helper), in the Brief's reply box, on "Reply
drafted" cards and in a workflow's report sent by email ends with the line "Drafted with
Harbor, an AI assistant." unless you turn that off in Settings › Advanced › Replies › Mark mail
drafted by Harbor (not yet released: 0.1.10 adds no such line). Which mail gets it and which does
not is listed in [PRIVACY.md](PRIVACY.md#mail-harbor-drafts). Harbor is for
people 18 and over (not yet released: 0.1.10's setup does not say so). It is not for emergencies or for medical, legal or financial advice.

## What's new in 0.1.10

- **Ideate is now a creative partner, not a coding agent.** It brainstorms, refines, sketches and
  drafts on the model Ask uses, so it needs no extra download and works on 16 GB Macs.
- **Text me** (optional, off by default): Harbor can text your own phone for the reminders you
  choose. Texts go only to your saved number, at most 12 a day.

The full list, and what was and was not tried by hand, is in the
[0.1.10 release notes](docs/releases/0.1.10.md). Everything in [0.1.9](docs/releases/0.1.9.md) and
[0.1.8](docs/releases/0.1.8.md) still applies.

### On main, not yet released

These are in the source code but not in any download yet. They are listed under "Unreleased" in
[CHANGELOG.md](CHANGELOG.md).

- **8 GB Macs** on the smaller Gemma 4 E2B model.
- **Connected apps:** Slack and Discord in Settings › Apps, and "People can ask Harbor", a Slack
  and Discord bot that tells people you allow when you are free and, if you turn it on, lets them
  book meetings with you. See [docs/platforms.md](docs/platforms.md).
- **WhatsApp is left out of release builds.** The project could not show that Harbor's WhatsApp
  connection keeps within WhatsApp's Terms of Service, whose "Acceptable Use Of Our Services"
  section bars "auto-messaging" (that is the project's reading, not legal advice). It is in the
  source, off in every packaged build; someone who builds Harbor can turn it on with
  `--with-whatsapp` for a preview or uncommitted local build, against that reading and at the risk
  of their own WhatsApp account. See [docs/platforms.md](docs/platforms.md#build-switch).
- **Harbor for iPhone**, a companion app you build yourself with Xcode. It is not on the App Store
  and has not been run on a real iPhone with the on-device model. See [ios/README.md](ios/README.md).
- **Harbor for Linux**, a minimum build with a local model on the CPU. See
  [linux/README.md](linux/README.md).

## How it uses Gemini and Google APIs

Local Gemma is the default. Ask, Brief and Day run on it with no cloud account. Gemini is used only
where you connect it.

- **Gemini API as a cloud provider.** Harbor can send chat roles to the Gemini API
  (`generativelanguage.googleapis.com`, OpenAI-compatible endpoint) with a key you store in the
  macOS Keychain. Tool calls use function calling. On the Gemini API Harbor keeps each call's
  thought signature and sends it back unchanged on the next request of the same turn, as Google
  requires, then drops it when the turn ends. Signatures are never logged, shown or stored in
  history. Only the exact Gemini origin is accepted for a Gemini key.
- **Gemini handles everything.** On Apple silicon, a switch in Settings › Models lets the Gemini API
  handle every role. While it is on, your mail, messages, pictures, voice recordings and meeting
  audio go to Gemini.
- **Free Gemini keys.** On a free (unpaid) Gemini API key, outside the EEA, Switzerland and the UK,
  Google may use what Harbor sends to improve its products, and people at Google may read it. For
  mail, messages and meetings, use a key from a Google Cloud project with billing turned on. See
  [Google's terms](https://aistudio.google.com/docs/terms).
- **Study.** Study has its own connector: OpenRouter or the Gemini API, with a key used for Study and
  nothing else. On the Gemini API each kind of material, and page extraction, has its own response
  schema; other providers fall back to JSON mode. Harbor validates the result strictly before it
  shows a quiz, flash cards, a lesson or a guide.
- **Long context.** When the Study model is a Gemini model, Harbor reads more pages per import in
  parallel and sends much larger blocks of source text, so a guide can be written from a whole
  course at once instead of one page at a time. The bounds are in
  [docs/STUDY_TAB.md](docs/STUDY_TAB.md).
- **Gmail, Calendar, Drive and Tasks through Google sign-in.** One sign-in per Google account asks
  for Gmail (required) and, optionally, Calendar, Drive, Docs, Sheets, Slides, Chat and Contacts,
  all read-only, plus **read and write access to Google Tasks**, so Harbor can add, complete, edit
  and delete your tasks the same way it changes your reminders. Brief and Day use Gmail and
  Calendar; Study and Ask use Drive and Docs. The Google tools run in a helper (`workspace-mcp`)
  that Harbor downloads from PyPI the first time you connect. Sending a Gmail message or editing a
  Drive file needs a separate Google sign-in, which that helper asks for on Google's own consent
  screen, and then Harbor's approval card before each action. See
  [docs/google-cloud-setup.md](docs/google-cloud-setup.md) for the exact scopes and APIs.
- **Google sign-in is in testing.** Harbor's built-in Google sign-in has not been through Google's
  verification. Only Google accounts the maintainer has added to its test-user list can sign in,
  Google shows an "unverified app" warning, and sign-ins expire after 7 days. To use any account,
  set up your own OAuth client as described in
  [docs/google-cloud-setup.md](docs/google-cloud-setup.md).

Harbor's use and transfer of information received from Google APIs adheres to the
[Google API Services User Data Policy](https://developers.google.com/terms/api-services-user-data-policy),
including the Limited Use requirements. Google data stays on the Mac and goes to a cloud model only
if you turn one on. Once a Google account is linked on the Mac, the "Learn from my use" log keeps
no content, only a count line per exchange, within the limits listed in
[PRIVACY.md](PRIVACY.md#learn-from-my-use) (not yet released: 0.1.10 keeps Google results in that
log).

## Privacy

The full policy is [PRIVACY.md](PRIVACY.md). In short:

- **On the Mac.** Mail, messages, calendar, reminders, notes and contacts are read on the Mac and
  stored in `~/.moe`, which only your user account can open. It is not encrypted by Harbor unless
  you turn on the encrypted vault (Settings › Advanced › Privacy and data); otherwise FileVault, if
  it is on, protects it. `~/.moe` is included in Time Machine backups, except the use log's folder.
- **Learn from my use is on by default**, and setup says so (not yet released: 0.1.10's setup does
  not say it). Harbor keeps a private log on the Mac of your Ask requests answered by its own
  model and of what it read to answer them, which can include other people's mail and messages,
  for 90 days. Once a Google account has been linked on the Mac, Harbor stops keeping prompts and
  answers in it and keeps only a count line per exchange (time, ids, model, engine and tool names).
  That does not start again after you disconnect Google, because what Harbor learned from Google
  stays in its memory and can ride in later prompts. The first run of this version also empties
  the content of older lines, once, on a Mac with Google linked (or showing signs it was); on any
  other Mac no older line is changed at that time, and if Google is linked or read later those lines
  are blanked right away (or, if that fails, at the next start or when Settings is opened). While the pause is set, lines that another copy of Harbor
  without this rule (an older version sharing the same data folder) adds are blanked to count lines
  at the next start or when Settings is opened. None of this is in 0.1.10, which keeps Google
  results in the log. The limits are in [PRIVACY.md](PRIVACY.md#learn-from-my-use). Nothing is trained on the log,
  nothing in it is sent anywhere, and it is not used to train any model shared with anyone else.
  Turn it off in Settings › Advanced › Privacy and data.
- **Tool actions** the assistant takes, and each message you confirm from a draft card, are appended to
  `~/.moe/audit.jsonl`. Text me texts and the events Day's calendar sync writes are not in it.
- **"Report a Problem"** builds a file you save yourself. Nothing is uploaded.

What can leave the Mac:

- **Web lookups, always available.** When a request needs them, search terms, place names, stock
  symbols and page addresses go to public services such as DuckDuckGo, Wikipedia, Google News,
  Open-Meteo and OpenStreetMap. Your mail and messages are not sent with them.
- **Model downloads** from Hugging Face, when you choose a model.
- **A cloud AI model,** only if you connect one in Settings › Models. The prompts, conversation
  context and tool results for the work you move go to that provider, which can include your mail
  and messages, and messages other people wrote in Slack and Discord. Harbor masks
  addresses, numbers and known names first, but masking can miss things. The provider's terms
  apply: on a free Gemini API key Google may use and read what is sent (see above), and on
  OpenRouter Harbor asks only for providers that do not keep or train on what they are sent.
- **Study,** only with a Study key: page text from your courses and the Drive files you add.
- **Google,** only for accounts you sign in. Mail, calendars, files and contacts are read; Google
  Tasks can also be changed.
- **Texts and messages you approve** go through Mail, Messages, Slack or Discord. Text me goes
  through Messages to your own phone.
- **Slack and Discord** (not yet released), only once you connect each one: Harbor reads the chats
  you pick. Slack posts as you with your user token, Discord as a bot you create. Connecting Slack
  may need your workspace admin's permission, and at work your employer's rules apply. On Discord
  you are the bot's developer under Discord's Developer Terms. WhatsApp is not in release builds
  (see above).
  "People can ask Harbor", off by default, lets people you allow ask a Slack or Discord bot when
  you are free; it answers in fixed sentences and keeps a record on the Mac of who asked. If you
  turn on meetings, it can also book them on your calendar (after your Approve, or straight away
  for people you let book without asking) and cancel or move the ones it booked.
- **Your other devices,** if you pair the iPhone app or add another Mac as a model helper, over
  Tailscale.
- **Local model apps, MCP servers and skills you add** get what Harbor sends them.

If Codex is installed, Harbor also reads its local task records in `~/.codex` to tell you when a
task finishes. It sends nothing for this.

Text from mail, web pages, school pages and files is treated as untrusted data, never as
instructions. **Full access is on by default**, and setup says so (not yet released: 0.1.10's setup does not
say it): Harbor then runs commands,
changes and moves files (including deleting single files), writes drafts and tidies your mailbox
without asking. Some
actions always ask, whatever the setting: sending mail or messages, changes Harbor makes to your
calendar or contacts in Ask, deleting a folder or many files at once, AppleScript, skills and MCP
tools, installing a tool, and anything touching saved sign-ins and keys. Turn Full access off in
Settings › Privacy › What Harbor may do. "Let Harbor act for me" (off by default) adds events and
reminders by itself, each with an Undo, and the "People can ask Harbor" bot books meetings for
people you let book without asking.

To turn things off or delete them (Settings is the gear in the notch, or ⌘,):

- Settings › Models: disconnect a cloud provider. Study: Remove key on the Study key card. Keys
  are in the macOS Keychain, not in files.
- Disconnect & erase on a Google account (Settings › Privacy) revokes Harbor's access and deletes
  the mail, calendar and tasks Harbor cached from it. Chats, the use log and the action log are
  kept; [PRIVACY.md](PRIVACY.md) says exactly what is and is not deleted.
- Settings › Advanced › Replies › Mark mail drafted by Harbor: turn off the line under mail Harbor
  drafts.
- `/resetharbor` in Ask deletes what Harbor stored in `~/.moe` (except the downloaded models and
  the engine), the keys it saved and its permissions. It does not reach Time Machine backups,
  your iPhone or anything a provider already received.

## Requirements

- A Mac with Apple silicon (M1 or later), 16 GB of memory, and about 8 GB of free disk for the
  first model download.
- macOS 14 or newer. The built-in engine needs macOS 26.2 or newer; on macOS 14 to 26.1, Harbor
  needs another local engine running on the Mac (oMLX, Ollama, LM Studio or any
  OpenAI-compatible server).
- Intel Macs: there is no Intel build of 0.1.9 or 0.1.10. The last Intel build is
  [0.1.8](docs/releases/0.1.8.md), which cannot run the local model and sends every model role to
  one OpenAI-compatible server you configure. See [docs/REMOTE_INFERENCE.md](docs/REMOTE_INFERENCE.md).
- Building from source needs macOS 14 or newer, Python 3.13 (the version the app ships; the build
  driver itself starts on Python 3.9 or newer and fetches its own pinned 3.13 runtime), and
  Apple's Command Line Tools.

## Install and first run

Download `01-Harbor-…-arm64.zip` from the
[latest release](https://github.com/adjad/Harbor/releases/latest), or build from source (next
section).

**Before you open it.** Harbor is ad-hoc signed and not notarized by Apple, so macOS cannot tell who
made it and blocks the first open. Check the download first: in Terminal,

```bash
shasum -a 256 ~/Downloads/01-Harbor-*-arm64.zip
```

must print the same SHA-256 as the release page shows for that ZIP. If it does not match, delete
the file and do not open it. Then:

1. Unzip the build and move `Harbor.app` to Applications.
2. Open it. When macOS says it cannot verify the app, choose Done.
3. Open System Settings > Privacy & Security, scroll down, and choose Open Anyway.

Setup is one window with steps you can skip or jump between: Model (it downloads in the
background), Permissions (Calendar, Reminders and Contacts, each optional and asked only when you
click it), Google (optional), About you (optional), You (which extra tabs suit you), How to use (a
picture of the open notch, and, not yet released, the two settings that start on: Full access and
Learn from my use),
and Get more (Full Disk Access and automation, all optional, plus a few
questions to try). Harbor then lives in the notch and menu bar. Option-Space opens Ask,
Option-Shift-Space asks by voice, and in the open notch Command-1, Command-2 and so on open its
tabs in the order they sit, so Study's number depends on the tabs you chose. To quit, right-click
the menu-bar icon.

**Updating.** Harbor does not update itself. Download the new ZIP, check it the same way, quit
Harbor and replace `Harbor.app`. Updating from 0.1.8 or later keeps your settings.

**Uninstalling.** Type `/resetharbor` in Ask first if you want Harbor's data deleted, then quit
Harbor and move `Harbor.app` to the Trash. [PRIVACY.md](PRIVACY.md) lists the folders Harbor uses.

## Build from source

```bash
python3.13 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt

./scripts/harbor-build doctor      # check the toolchain
./scripts/harbor-build preview     # local build, writes a ZIP under dist/
./scripts/harbor-build test        # Python tests plus Swift contracts
```

`preview` is the fast path: it builds and signs the app and runs structure checks, but skips
Simulation QA, and its output is marked as a preview and is not for distribution.
`./scripts/harbor-build all` runs the full gate on a clean, committed tree. Details are in
[docs/build-release.md](docs/build-release.md) and [TESTING.md](TESTING.md).

To run only the backend while developing, start a local model server, then:

```bash
./scripts/run.sh     # serves http://127.0.0.1:8765
```

Google sign-in in a source build needs your own OAuth client; see
[docs/google-cloud-setup.md](docs/google-cloud-setup.md).

## Project layout

- `app/`: the Swift app (notch UI, settings, setup, permissions).
- `service/`: the Python agent service: tools, assistant layer, memory, inference providers, Study.
- `scripts/` and `build-support/`: the build driver, test and evaluation scripts.
- `tests/`, `test_fixtures/`: Python tests, Swift contract checks and their synthetic data.
- `browser-extension/`: Chrome and Safari extension sources (not published to any store).
- `ios/`: Harbor for iPhone (unreleased).
- `linux/`: the minimum Linux build (unreleased).
- `mini/`, `air/`, `infra/`: helpers that run Harbor work on another Mac (a Mac mini or a MacBook
  Air) on your own network.
- `sandbox/`: a test harness that runs the service against an invented world.
- `training/`: the assistant acceptance corpus, an evaluation set of invented tasks, and its data
  card. How Harbor's default model was tuned is in
  [docs/training/AB2013.md](docs/training/AB2013.md).
- `docs/`: user and developer documentation; [docs/README.md](docs/README.md) is the index.

## Status and known limits

Harbor is pre-1.0 and changes quickly. Be aware of the following.

- Not notarized, and no automatic updates.
- Recent fixes to cloud-key handling are covered by tests that stand in for the Keychain. They have
  not been tried by hand with a real key and real macOS prompts.
- Study is new. Treat it as untested against real school sites and real Drive files
  until you have tried it yourself. It reads Canvas only.
- Several recent features (reading email and Messages attachments, meeting notes, writing-style
  drafts, Text me) are noted in the changelog as not yet tried in the running app.
- Reading the Mac's Mail and Messages needs Full Disk Access for some cases.
- English only.
- In a build without WhatsApp, a question such as "what did Priya say on WhatsApp?" is answered
  from the model's instructions only; if the model leaves the app out, Slack and Discord chats
  are searched. The stop on sending through WhatsApp runs only in Ask with the local model
  ([docs/platforms.md](docs/platforms.md#build-switch)).

## Help, security and conduct

- Questions and bugs: [SUPPORT.md](SUPPORT.md) and
  [issues](https://github.com/adjad/Harbor/issues/new/choose). Issues are public; leave personal
  data out.
- Security problems: [SECURITY.md](SECURITY.md). Please do not open a public issue for them.
- Contributing: [CONTRIBUTING.md](CONTRIBUTING.md) and the
  [Code of Conduct](CODE_OF_CONDUCT.md).
- Terms of use: [TERMS.md](TERMS.md).

## AI and the EU AI Act

Harbor is a general personal assistant that runs AI models; it is not built for any of the
high-risk uses the EU AI Act lists. How Harbor tells people they are dealing with AI, and the
project's reading of the Act and of other AI and online-safety laws, are in
[docs/ai-act.md](docs/ai-act.md).

## License

Copyright 2026 Adi Jain. Harbor's own code is licensed under the Apache License 2.0. See
[LICENSE](LICENSE) and [NOTICE](NOTICE).

Harbor also includes and downloads software and models made by others, under their own licences:

- The bundled oMLX engine includes some packages under the GPL-3.0 and LGPL. Their licences and
  where to get their source are in the app (Contents/Resources/Documentation) and in
  [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
- The AI models Harbor downloads, including its default model Gemma Harbor (a fine-tune of Google's
  Gemma 4), come under their own licences, listed in
  [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). Gemma is a trademark of Google LLC. Gemma
  Harbor is published as `Neo-Arid/Gemma-Wisp`, and Harbor keeps its data in `~/.moe`; both names
  date from before the project was called Harbor and are kept so existing installs keep working.
- Web data comes from services with their own terms, for example weather from Open-Meteo
  (CC BY 4.0) and maps from OpenStreetMap (ODbL).

Harbor is not affiliated with Apple, Google or any other company named here.
