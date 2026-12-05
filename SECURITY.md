# Security policy

## Reporting a vulnerability

Please do not open a public issue for a security problem. Use GitHub's private vulnerability
reporting: on the repository, open the Security tab and choose "Report a vulnerability". Include the
version or commit, what you did, what happened, and what you expected. Please do not include real
personal data in a report.

This is a small project. Reports are read as time allows, and there is no guaranteed response time.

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
  in `~/.moe`. Cloud use is opt-in and names what it sends.
- **Approval for risky actions.** Sending mail or messages, calendar changes, AppleScript,
  installing a tool, permanent deletes and shell commands that could send data off the Mac always
  wait for the user. Every action is logged in `~/.moe/audit.jsonl`.
- **Acting unasked is off by default.** The "act for me" mode needs an explicit yes, acts only on
  one-to-one iMessages from saved contacts, never sends, replies, deletes or pays, and shows an Undo.
  An email's From line is never treated as proof of who sent it.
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
- **Google is read-only, except Google Tasks.** Sign-in asks for read-only scopes for Gmail,
  Calendar, Drive, Docs, Sheets, Slides, Chat and Contacts, so Harbor cannot send, edit or delete
  anything in those. Google Tasks is the one write scope: Harbor can add, complete, edit and delete
  your Google Tasks, on the same confirm rules as reminders, and you can untick that scope at
  sign-in. Disconnecting erases what Harbor read.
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
  that mentions booking gets the fixed "To book, say: …" reply and does nothing. A damaged record makes the bot answer nobody until the owner starts over. Every question and what was shared is listed in Settings › Apps.
- **Reset.** `/resetharbor` deletes Harbor's stored data and revokes its permissions.

## Supported versions

Only the latest commit on `main` and the most recent published release.
