<p align="center">
  <img src="docs/assets/harbor-wordmark.svg" alt="Harbor" width="320">
</p>

<p align="center">
  <b>The private assistant in your Mac's notch: it reads your day, gets things ready, and waits for your yes before it sends.</b>
</p>

<p align="center">
  <a href="https://github.com/adjad/Harbor/releases/latest"><b>Download Harbor for Mac</b></a>
  · <a href="#install">Install</a>
  · <a href="PRIVACY.md">Privacy</a>
  · <a href="CHANGELOG.md">Changelog</a>
</p>

<p align="center">
  <img src="docs/images/readme/brief-ready.png" alt="Harbor's Brief open under the notch: items ready for you, deadlines found in mail with Add buttons, to-dos, and messages that need attention" width="640">
</p>

## What is Harbor?

Harbor is a personal assistant for the Mac that lives in the notch (or the menu bar on a Mac without
one). It reads your mail, messages, calendar and reminders, works out what needs you, and helps you
get it done: drafting the reply, catching the deadline, finding time for the work.

The AI doing that reading is a Gemma model running on your own Mac. There is no Harbor account to
create and no cloud AI to sign up for.

## How it helps your day

- **Start of the day:** open Brief and see the replies already drafted, the deadlines hiding in your
  inbox and what's due.
- **Any time:** press **Option-Space** and ask. "What's due this week?" "What did Sam say about
  Friday?" "Anything in my email I still need to reply to?"
- **Planning:** Day lays out your calendar and suggests when to do the things that aren't on it yet.
- **When you're stuck:** Ideate brainstorms with you, sharpens the idea and writes a first draft.

## Standout features

- **On your device.** A local model on a built-in engine reads your mail, messages and files on your
  Mac. They are not sent to an AI service unless you choose to connect one.
- **Proactive.** Harbor drafts replies, finds deadlines and bills, and gathers your to-dos before you
  ask.
- **Part of your ecosystem.** Works with Apple Mail, Messages, Calendar, Reminders, Contacts and
  Notes, plus Gmail and Google Calendar, Drive and Tasks, Slack and Discord.
- **Lives in the notch.** One keystroke or a hover away, without pulling you out of what you're doing.
- **You stay in control.** Nothing is sent in your name without your approval.

## Ask

<p align="center">
  <img src="docs/images/readme/ask-home.png" alt="Ask: an input box with suggested questions about what's due, recent messages and email that needs a reply" width="640">
</p>

- **Type or talk.** Option-Space opens Ask; Option-Shift-Space asks by voice.
- **Answers from your own life.** It searches your mail, texts, calendar, reminders and notes, and
  the web when the question needs it.
- **Does things for you.** Drafts mail and texts, adds events and reminders, opens apps and works
  with files.
- **Sees what you show it.** Attach a file or picture, or let it look at your screen.

<p align="center">
  <img src="docs/images/readme/ask-answer.png" alt="Ask answering a question about tomorrow with timed items, all-day deadlines and overdue tasks" width="640">
</p>

## Brief

Everything that needs you, gathered and refreshed through the day.

- **Ready for you:** drafted replies and deadlines found in your mail, with one-tap **Add**.
- **Emails sorted by urgency:** Act now, This week and Whenever, one line each, with newsletters set
  aside.
- **Replies you can send, edit or dismiss.** A draft is sent only when you tap Send.
- **Your lists:** today's calendar, to-dos and the messages waiting on you. Tap the moon to push one
  to tomorrow.

<p align="center">
  <img src="docs/images/readme/brief-emails-board.png" alt="Brief's Emails board with three sections: Act now, This week and Whenever" width="640">
</p>

<p align="center">
  <img src="docs/images/readme/brief-email-open.png" alt="An email opened in Brief with a drafted reply, Send, Edit and Dismiss buttons, and the note 'Sends only when you tap'" width="640">
</p>

## Day

<p align="center">
  <img src="docs/images/readme/day.png" alt="Day: a week strip, a short summary of the day, suggested work blocks, free time and calendar events" width="640">
</p>

- **Your week at a glance,** with how busy each day is.
- **A plan around your calendar:** meetings, reminders, deadlines and free time on one timeline.
- **Suggested blocks** for work that has no time yet. Keep the ones you want.
- **Make time for…** something new, or **Replan** when the day changes.

## Ideate

<p align="center">
  <img src="docs/images/readme/ideate.png" alt="Ideate brainstorming angles for a social studies project, recommending two and asking a follow-up question" width="640">
</p>

- **Brainstorm** a spread of directions, with a recommendation on where to start.
- **Refine** the one you like.
- **Sketch** its shape as an outline, a flow or a small diagram.
- **Write** the first draft. In Ask, "give me ideas for …" opens Ideate directly.

## More in Harbor

- **Study** makes study guides, practice quizzes, lessons and flash cards from your Canvas pages and
  Google Drive files, using your own OpenRouter or Gemini API key
  ([how it works](docs/STUDY_TAB.md)).
- **Meet** takes meeting notes.
- **Smart Search** (Command-Shift-F) answers a question about the document on your screen and shows
  the passage it came from.
- **Slack, Discord and local WhatsApp reading:** Ask reads the chats you pick and sends to Slack/Discord
  after you approve ([setup](docs/platforms.md)). Where WhatsApp is enabled, **WhatsApp reading is 100%
  local** — Harbor opens WhatsApp for Mac's `ChatStorage.sqlite` read-only via Full Disk Access (zero
  automation, scraping, or unofficial protocol clients), while Accessibility-driven sending stays strictly
  opt-in and excluded from release builds.
- **Text me** texts your reminders to your own phone when you're away from your Mac.
- **Let Harbor act for me** (optional) adds events and reminders by itself, each with Undo.

Ask, Brief and Day are always in the notch. Add up to two more from Meet, Study and Ideate. In the
open notch, Command-1, Command-2 and so on open the tabs in the order they sit.

## Privacy

Your mail, messages, calendar, reminders, notes and contacts are read and stored on your Mac, with an
optional [encrypted vault](docs/vault.md). The full policy is in [PRIVACY.md](PRIVACY.md).

**What can leave your Mac**

- **Web lookups.** When a request needs one, search terms, place names, stock symbols and page
  addresses go to public services. Your mail and messages are not sent with them.
- **Model downloads** from Hugging Face.
- **Messages you send** through Mail, Messages, Slack or Discord.
- **What you connect:** Google, Slack, Discord, your other devices, and any model apps, MCP servers
  or skills you add.
- **A cloud AI model, only if you connect one** (Study uses one). What you move to it can include your
  mail and messages, and, if you let Gemini handle everything, pictures, voice and meeting audio. On a
  free Gemini API key Google may use and read what is sent, so use a billed key for anything personal.

**Two settings that start on** (setup tells you about both)

- **Full access.** Harbor runs commands, changes files, writes drafts and tidies mail without asking.
  Some things always ask, including sending mail or messages, calendar and contact changes in Ask,
  deleting folders or many files, and anything touching saved passwords or keys. Turn it off in
  Settings › Privacy › What Harbor may do.
- **Learn from my use.** Harbor keeps a private log on your Mac of your requests and what it read to
  answer them, which can include other people's mail and messages, for 90 days. Once a Google account
  has been linked, the log keeps no content. Turn it off in Settings › Advanced › Privacy and data.

Tool actions and each message you confirm from a draft card are recorded in `~/.moe/audit.jsonl`.
Text me texts and the events Day's calendar sync writes are not in it.

## Requirements

- A Mac with Apple silicon (any M-series chip)
- 8 GB of memory or more (16 GB and up runs the recommended Gemma Harbor model; 8 GB Macs run the
  lighter Gemma 4 E2B)
- macOS 26.2 or later for the built-in engine (on macOS 14 to 26.1, Harbor works with your own local
  engine, such as Ollama or LM Studio)
- About 8 GB of free disk space for the first model download

## Install

1. Download `01-Harbor-…-arm64.zip` from the
   [latest release](https://github.com/adjad/Harbor/releases/latest).
2. In Terminal, check that this prints the SHA-256 shown on the release page. If it doesn't match,
   delete the file.

   ```bash
   shasum -a 256 ~/Downloads/01-Harbor-*-arm64.zip
   ```

3. Unzip it and move `Harbor.app` to Applications.
4. Open it. Harbor isn't notarized by Apple, so when macOS says it can't verify the app, choose
   **Done**, then go to System Settings › Privacy & Security and choose **Open Anyway**.

Homebrew (`brew install --cask harbor`) is for notarized releases only; see
[docs/install-homebrew.md](docs/install-homebrew.md).

### First run

A short setup window downloads the model in the background and offers the permissions Harbor can
use: Calendar, Reminders, Contacts, and Full Disk Access for Mail, Messages and Notes. Each is
optional. Your first Brief is built as soon as setup finishes.

To connect Google in a packaged build with a bundled Desktop OAuth client, click **Continue with Google**
(PKCE `S256` over a local `http://127.0.0.1:<port>/callback` loopback — no Google Cloud Console setup
needed). For source builds or self-hosted setups, add your own Desktop client under **Settings › Accounts ›
Google › Advanced / Self-Hosted** using [this guide](docs/google-cloud-setup.md).

To update, open the new `.dmg` (or unzip the `.zip`) and replace `Harbor.app` in Applications; your
settings stay. To uninstall, type `/resetharbor` in Ask to delete Harbor's data, quit from the menu-bar
icon and move the app to the Trash.

## Harbor for Linux (`0.2.5`)

Harbor also builds for Linux with a GTK 4 desktop shell, terminal CLI (`harbor ask`, `harbor chat`,
`harbor doctor`), and a bundled local `llama.cpp` engine (Vulkan/CPU, with optional CUDA). See
[linux/README.md](linux/README.md) for the full Linux guide and
[docs/linux/INSTALL_FOR_AN_ASSISTANT.md](docs/linux/INSTALL_FOR_AN_ASSISTANT.md) for step-by-step
setup and troubleshooting.

- **Packages (CI artifacts, not yet published as signed repositories):**
  - `.deb` — Ubuntu 24.04+, Debian 13 (`x86_64`)
  - `.rpm` — Fedora, openSUSE Tumbleweed (`x86_64`)
  - `.pkg.tar.zst` — Arch Linux (`x86_64`)
  - `.tar.xz` — rootless per-user archive with `./install.sh` (`x86_64`, plus an experimental
    `aarch64` archive)
- **Requirements:** Supported `x86_64` Linux distribution (or experimental `aarch64` `.tar.xz`),
  `/usr/bin/python3` 3.11+, GTK 4.14+ and libadwaita 1.4+ for the desktop window, 7 GB+ RAM (20 GB+
  or a Vulkan/CUDA GPU for Gemma 4 E4B), and about 8 GB of free disk space for the first model
  download.

## Google user data

Harbor's use and transfer of information received from Google APIs adheres to the
[Google API Services User Data Policy](https://developers.google.com/terms/api-services-user-data-policy),
including the Limited Use requirements. Initial 1-click sign-in asks for minimal read-only Gmail and
Calendar scopes first, upgrading incrementally to Drive, Docs, Sheets, Slides, Chat, Contacts, Google Tasks,
or sending only when you enable them. Google data stays on your Mac and goes to a cloud model only if you
turn one on.

## Build from source

Harbor is a Swift app with a Python service. You need Python 3.13 and Apple's Command Line Tools.

```bash
python3.13 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt

./scripts/harbor-build doctor      # check the toolchain
./scripts/harbor-build preview     # local build, writes a ZIP under dist/
./scripts/harbor-build test        # Python tests plus Swift contracts
```

More in [docs/build-release.md](docs/build-release.md), [TESTING.md](TESTING.md) and the
[docs index](docs/README.md).

## Links

- [Changelog](CHANGELOG.md) · [Privacy](PRIVACY.md) · [Terms](TERMS.md) · [License](LICENSE)
- [Support](SUPPORT.md) and [issues](https://github.com/adjad/Harbor/issues/new/choose) (public, so
  leave personal data out) · [Security](SECURITY.md) · [Contributing](CONTRIBUTING.md) ·
  [Code of Conduct](CODE_OF_CONDUCT.md)

Harbor is an AI assistant, so check anything important. Mail its model writes for you can end with
"Drafted with Harbor, an AI assistant." if you turn that on in Settings; it is off by default
([which mail](PRIVACY.md#mail-harbor-drafts)). Harbor is for people 18 and over and is not for
emergencies or medical, legal or financial advice. See also
[Harbor and the EU AI Act](docs/ai-act.md).

## License

Copyright 2026 Adi Jain. Harbor's own code is licensed under the Apache License 2.0
([LICENSE](LICENSE), [NOTICE](NOTICE)). The bundled oMLX engine includes some GPL-3.0 and LGPL
packages, and the models Harbor downloads, including Gemma Harbor (a fine-tune of Google's Gemma 4),
have their own licences; see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). Weather data is from
Open-Meteo (CC BY 4.0) and maps from OpenStreetMap (ODbL). Gemma is a trademark of Google LLC. Harbor
is not affiliated with Apple, Google or any other company named here.
