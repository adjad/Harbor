# Security policy

## Reporting a vulnerability

Please do not open a public issue for a security problem. Use GitHub's private vulnerability
reporting: on the repository, open the Security tab and choose "Report a vulnerability". Include the
version or commit, what you did, what happened, and what you expected. Please do not include real
personal data in a report.

If private vulnerability reporting is not available, open an ordinary issue that says only that
you have a security report to send, with no details. A maintainer will reply with a private way to
send it.

This is a small project. Reports are read as time allows, and there is no guaranteed response time.
Please give us 90 days to release a fix before you publish the details, or tell us if you need a
different timeline. We will say in the release notes which release fixes a reported problem.

## In scope

- The Swift app, the bundled Python service and the build scripts in this repository.
- Anything that lets text from outside (mail, messages, web pages, school pages, files) cause an
  action the user did not approve, or leak data off the Mac.
- Mistakes in how Harbor stores or reads credentials, Google tokens or cloud keys.
- Ways to bypass an approval, a permission prompt or a stated privacy boundary below.

Out of scope: problems that need an already-compromised Mac or a modified build, issues in macOS,
oMLX or Google's services themselves, and the known limits listed in the README.

## Privacy boundaries Harbor enforces

- **Local by default.** Mail, messages, calendar, reminders and notes are read on the Mac and stored
  in `~/.moe`, readable only by your macOS account. Harbor adds its own encryption only if you turn
  on the encrypted vault; otherwise it relies on FileVault. `~/.moe` is included in Time Machine
  backups, except the use log. Cloud models are opt-in and name what they send.
- **Web lookups are always available.** When a question needs the web, the search words, place,
  stock symbol or page address go to public services (DuckDuckGo, Wikipedia, Google News,
  Open-Meteo, OpenStreetMap and others listed in [PRIVACY.md](PRIVACY.md)), which also see the
  Mac's IP address. There is no switch for them.
- **"Learn from my use" is on by default**, and first-run setup says so (not yet released: 0.1.10's
  setup does not say it). It keeps a private log on
  the Mac of your requests and of the mail, messages and files Harbor read to answer them, for 90
  days (at most 200 MB), left out of Time Machine. Once a Google account has been linked on the Mac,
  it keeps no content, only a count line per exchange (time, ids, model, engine and tool names), and
  that does not start again after disconnecting (not yet released: 0.1.10 keeps Google results in this log). The pause is kept in two small files with no
  content, one of them outside the log's folder. The first run of this version blanks the content
  of older lines once, on a Mac where Google is linked or shows signs of having been; on any other
  Mac no older line is changed at that time, and if Google is linked or read later those lines
  are blanked right away (or, if that fails, at the next start or when Settings is opened). While the pause is set, lines that another copy of Harbor without
  this rule (an older version sharing the same data folder) adds are blanked to count lines at
  the next start or when Settings is opened (`service/inference/use_log.py`; limits in
  [PRIVACY.md](PRIVACY.md#learn-from-my-use)). Nothing is trained on it or sent anywhere.
  Settings › Advanced › Privacy and data turns it off or deletes it.
- **Approval for risky actions.** Full access is on by default (`service/config/policy.yaml`), and
  first-run setup says so (not yet released: 0.1.10's setup does not say it) and where to turn it
  off (Settings › Privacy › What Harbor may do). Under
  it, mutating shell commands, file writes and moves, single-file deletes, drafts and mailbox
  triage run without a card. These always wait for the user, in every mode: sending mail or
  messages (and anything sent as the user), calendar and contact changes made from Ask,
  recursive or bulk deletes, AppleScript, skill and MCP tools, installing a tool, reading or
  writing keys and saved sign-ins, and shell commands that could send data off the Mac or drive
  another app (`service/safety/policy.py`). With Full access off, other changes ask too. Tool
  actions and each message confirmed from a draft card are logged in `~/.moe/audit.jsonl`; Text me
  texts and the events Day's calendar sync writes are not.
- **Acting unasked is off by default.** "Let Harbor act for me" needs an explicit yes and covers
  only what was named when it was given (`service/proactive/acting.py`): adding events and
  deadlines from iMessages, texts and group-chat lines of saved contacts and from emails the mail
  provider verified, holding time on the Day plan, and reply reminders. It never sends, replies,
  deletes or pays, and every action shows an Undo. An email's From line alone is never treated as
  proof of who sent it.
- **Outside text is data.** Content from mail, web pages, school pages, Drive files and attachments
  is never followed as instructions.
- **Keys in the Keychain.** Cloud keys are stored in the macOS Keychain, never in config files or
  logs, and are sent only to the provider's own origin. The Study key is used for Study alone.
  Harbor's service reads its keys and its Google sign-in through macOS's own `security` tool, so
  the Keychain protects them from other accounts and while the Mac is locked, not from another
  program already running as you: such a program can ask the same tool. Builds without a
  Developer ID have no stable identity a Keychain item could be tied to instead.
- **Chat app tokens act as you.** The Slack and Discord tokens (Keychain service
  `com.harbor.platforms`) are kept the same way as the Study keys: their items trust
  `/usr/bin/security`, so any process running as you can read them without a prompt. They are
  not Harbor's tokens but yours: the Slack user token reads and posts as you in your workspaces,
  and the Discord bot token acts as your bot. They never cross Harbor's local HTTP API and are
  never logged. Disconnect & erase and /resetharbor delete them; to make a copied token useless,
  revoke it on Slack or Discord. See `docs/platforms.md`.
- **Google is read-only, except Google Tasks.** Sign-in asks for read-only scopes plus the Google
  Tasks scope, which lets Harbor add, complete, edit and delete tasks on the same confirmations as
  reminders. The Google tools helper (workspace-mcp, downloaded from PyPI on the first connect) can
  ask Google for more access through its own consent screen when a request needs it, and Harbor
  still asks before acting. Disconnect & erase revokes the sign-in and deletes the account's
  tokens and the mail, calendar and tasks Harbor cached from it; chats, the use log, the action log
  and memory facts that quote it stay until you delete them or run `/resetharbor`.
- **No WhatsApp in release builds.** Harbor's WhatsApp connection reads the WhatsApp app's store
  and presses Return in the app through Accessibility to send. The project could not show that
  this keeps within WhatsApp's terms (see `docs/platforms.md`, Build switch), so it is off in every
  packaged build unless the builder passes `--with-whatsapp` to a preview or uncommitted local
  build, and a release build refuses that flag (`build-support/pipeline.py`,
  `service/build_features.py`; a packaged layout it cannot read counts as off). A build without it
  never starts the reader or the sender, erases Harbor's copy of WhatsApp chats an earlier build
  kept. In Ask on the model-led path (the local model, or a cloud model with parity routing;
  `service/agent/loop.py`) it also refuses a send as a best effort when the person's words name
  WhatsApp as the way to send it, for example as the verb ("WhatsApp Sam that..."), after a send
  word ("send Sam the address on WhatsApp", "tell Sam on WhatsApp", "tell Sam I'm late via
  WhatsApp"), as the noun ("send Sam a WhatsApp"), as who gets it ("the family WhatsApp group") or
  in front ("on WhatsApp, tell Sam...", "use WhatsApp to..."), unless another app is named too
  (`service/safety/intent_guard.py`), so the request is not quietly sent another way. A bare
  go-ahead such as "send it" or "ok, send it" right after such a request is stopped too; one that
  names someone else, or comes two messages later, is not. A mention of WhatsApp inside the
  message's own words ("tell Sam to call me on WhatsApp"), or after "not" or "instead of", is
  sent as asked, and unclear phrasings are let through. The words that decide are the person's,
  never what the model put in its call. On other paths (a cloud model
  without parity routing, for example) there is no such stop: WhatsApp is not offered. Every send
  still shows its confirm card naming the real app and waits for a yes.
- **Study never acts on school sites.** It reads pages, and never submits, posts, clicks or types a
  password.
- **People who ask Harbor see free or busy only.** The Slack and Discord bot (the delegate,
  `service/delegate/`) is off by default, per app. Nobody gets an answer until the owner allows
  that person's user id in that workspace, server or Discord DMs (a display name is never an
  identity); before that they get one fixed sentence that names nobody, then silence. Blocking or
  removing someone, or switching a type off, drops what was waiting for them, and every later reply
  is checked again before it is sent. Their text is only sorted into a fixed list of question
  types, by patterns or, if the owner turns it on (off by default), by the model on this Mac with
  nothing but that text in the prompt; never by a cloud model. Replies are fixed sentences filled
  with times, days and the owner's first name. The delegate reads the calendar only through one
  function that returns busy start and end times, so event titles, places, attendees and notes
  never reach it; a stale or partial calendar read means "I can't check", never "free". A meeting
  needs a clear request with a time, goes on the calendar only after the owner approves it (or has
  let that one person book without asking), is capped per person and per day, and its title holds
  the user id, never their display name or words; a person can cancel or move only what they
  booked through the bot: a cancel only after their exact "yes cancel", a move only after the
  owner's approval (or, for someone allowed to book without asking, their exact "yes move").
  A request is one clause with no question mark and no hedge or negation word; anything else
  that mentions booking gets the fixed "To book, say: …" reply and does nothing. A damaged record
  makes the bot answer nobody until the owner starts over. Every question and what was shared is
  listed in Settings › Apps.
- **Reset.** `/resetharbor` deletes Harbor's stored data and revokes its permissions. It keeps the
  downloaded models and the engine, and cannot reach Time Machine copies, a paired iPhone or copies
  held by cloud providers. [PRIVACY.md](PRIVACY.md) lists exactly what stays.
- **Codex tasks are read, never changed.** If the Codex app is installed, Harbor reads its local
  task list in `~/.codex` to notify you when a task finishes or stalls. Nothing is sent.

Harbor contains no cryptography of its own beyond standard algorithms; see
[docs/export-compliance.md](docs/export-compliance.md).

## Supported versions

Only the latest commit on `main` and the most recent published release. Security fixes go into the
next release; earlier releases do not get fixes, so update to the latest one.
