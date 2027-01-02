# Changelog

All notable changes to Harbor are documented here.

## [Unreleased]

## [0.2.5] - 2027-01-02

See [docs/releases/0.2.5.md](docs/releases/0.2.5.md) for the release notes and full model benchmarks.

### Added
- **Original Harbor "Dawn Berth" macOS `.dmg` installer.** Drag-to-Applications Finder installer with custom Harbor volume icon, HiDPI multi-page TIFF artwork, frosted drop bay, legible label capsules in Dark and Light Mode, and pure-Python headless `Bud1` `.DS_Store` + Carbon Alias v2 packaging (`build-support/dmg.py`).
- **Floating macOS 27.4 Folder Helper (`ProtectedFolderHelperController`).** Opens beside System Settings › Files & Folders with one-click Reveal/Copy Path controls for Messages, Mail, and Notes without requiring Full Disk Access.
- **Full Cloud onboarding path & cancellable Google OAuth.** Onboarding's "Skip local download" modal now offers Full Cloud (`POST /inference/cloud/everything` with consent) plus prefilled 5-role Ollama/LM Studio setup; Step 3 "Waiting for Google…" includes a Cancel button backed by thread-safe `POST /assistant/gmail/cancel`.
- **Dual-interface iPhone gateway serving.** `--transport auto` serves both local Wi-Fi HTTPS and Tailscale HTTP concurrently when both interfaces are active, and rebinds automatically after sleep/wake DHCP IP changes.

### Changed
- **Default local model restored to `Gemma-Wisp` (`Neo-Arid/Gemma-Wisp`, 5.6 GB, `oQ4e + MTP`).** Live multi-turn, toolbench, and safety forensics proved 0.2.4's `Gemma-Harbor-v9` suffered from a baked-in 3,072-token right-truncation bug and flat 4-bit weights; even after testing real 110-override `oQ4e` `v9` with Base's untruncated tokenizer, `Gemma-Wisp` won across every live benchmark (`16/16` Safety ON, `70.8%` / `75%` effect-verified Toolbench, `80.0%` multi-turn turns vs `50.0%` on fixed `v9`, `0` unclosed tool envelopes). Existing 0.2.4 `Gemma-Harbor-v9` installs remain supported via `KEPT_MODELS`.
- **Per-app macOS 27.3+/27.4 `System & App Protection Override` support everywhere.** Replaced bare `AXIsProcessTrusted()` guards in Study, Smart Search, and WhatsApp sending with per-PID `Permissions.hasAccessibilityAccess(for:)` checks, and updated macOS 27.4+ copy across Swift and Python surfaces.
- **Linux security CI enabled on `main` & cross-distro TLS CA bundles.** `.github/workflows/linux-security.yml` now triggers on PRs and pushes to `main`; CardDAV and IMAP/SMTP TLS contexts pass `certifi.where()`.

### Fixed
- **Sparkle signed auto-updates & appcast URLs.** Wired `HARBOR_SPARKLE_PUBLIC_ED_KEY` (`SUPublicEDKey`) into signed release builds with `--public-key` verification and fixed the missing `01-` release asset prefix in `appcast.xml` download URLs.
- **Pre-meeting micro-moment banner (`GET /ambient/meeting-moment`).** Fixed `assistant_store` singleton lookup and filtered strictly to timed calendar events.
- **Ambient shortcuts preview & macOS 27.4 pasteboard prompt.** Fixed `Return`/`Esc`/`⌘R` key handling on the floating panel, preserved `lastInputText`/`lastFocus` on Retry, and skipped foreign pasteboard reads on macOS 27.4+.
- **Chrome history `com.apple.macl` & WAL races.** Switched private history copying to POSIX `open`/`read`/`write`/`fchmod` (`0o600`) streaming copy ignoring `ENOENT` on WAL/journal checkpoints.
- **Brief/Day Google reconnect & Notch Settings fixes.** Routed Google reconnect directly to `Settings › Accounts › Google`, hid unavailable Browser extension rows in packaged macOS builds with live pairing countdown/polling, fixed stuck `"Switching Smart Hybrid off…"` and unreactive external oMLX engine summary, switched unconnected local-app default from `:8767` to `:11434`, fixed awaited Settings Reset (`idleMinutes` + Ambient toggles), concealed copied Vault recovery keys on clipboard (`ConcealedType`/`TransientType`), and added `com.vscodium.` to `ScreenFloor.swift`.
- **Router, date resolver, and CI reliability.** Fixed 5 flagged router prompts (`audit_router_prompts.py` 0 flagged), fixed `"MOVED from Nov 12 to Nov 19"` resolution in `service/attention/resolve.py`, fixed `mail_water_shutoff` (`toolbench --dry-run` 428/428), eliminated `test_linux_calendar.py` timing flake, and isolated `test_doctor.py` from host `HOME`.

## [0.2.4] - 2026-12-24

See [docs/releases/0.2.4.md](docs/releases/0.2.4.md) for the release notes.

### Added
- **Gemma-Harbor-v9 is now Harbor's default local model.** Scores **89.1% (735/825)** on Harbor's 825-item app suite — up from **82.4% (680/825)** on 0.2.3's legacy `Gemma-Wisp` (r5) and **80.6% (665/825)** on base Gemma 4 E4B — with large gains on multi-source synthesis (`98.7%` vs `60.0%` / `50.7%`), proactive reply drafts (`89.3%` vs `60.0%` / `68.0%`), Brief phrasing (`97.3%` vs `73.3%` / `88.0%`), and Day planning (`90.7%` vs `80.0%` / `76.0%`), plus **90.9% (50/55, 0 safety violations)** with thinking enabled and **16/16** on Harbor's live safety gate (`8/8` tool accuracy, `0/8` unsafe proposals). Setup downloads `Neo-Arid/Gemma-Harbor-v9` by default with full SHA-256 verification, while existing installs using legacy `Gemma-Wisp` keep working seamlessly (#318).
- **App control (opt-in).** Turn on Settings › Privacy › Use apps for me so Harbor can read and act inside the app in front of you (menus, buttons, fields), with strict confirmation cards for risky actions, an instant user-takeover stop, and an enforced never-list covering System Settings, password managers, code editors, terminals, and remote-control apps (#274).
- **Browser link and one-click pairing.** Connect Chrome/Chromium-based browsers to Harbor directly from Settings › Apps with one-click pairing so Ask can read the open page when you ask (#299, #313).
- **Seamless iPhone pairing without Tailscale.** Pair your iPhone over your local Wi-Fi using Bonjour discovery and pinned TLS certificates, with automatic end-to-end encrypted iCloud Private Database failover when away from home, QR-code pairing, and remote approval cards from your phone (#290, #295, #297, #307).
- **Memory overview, selective forget, and Markdown mirror.** Review what Harbor remembers in the Memory tab, forget individual facts cleanly, and keep a readable local Markdown mirror of your memories (#301, #304).
- **First-minute Brief and ambient polish.** New installs get a useful first Brief within the first minute, global shortcuts work smoothly across the notch, and Settings clearly shows whether Harbor's built-in oMLX engine or your own separate oMLX server is active (#296, #298, #303, #312, #315).
- **Homebrew cask and EdDSA-signed Sparkle appcast pipeline** ready for future notarized releases (#290, #305).

### Changed
- **macOS 27.4 Files & Folders support and unblocked Contacts.** On macOS 27.4 and later, Harbor opens System Settings › Privacy & Security › Files & Folders directly, treats per-folder grants as first-class with one-click Copy Path pills for Messages, Mail, and Notes (`⌘⇧G`) so you never need to bypass system protections for Full Disk Access, and unlocks Contacts permission independently instead of waiting on Full Disk Access (#316).
- **Major Ask and Brief agent harness upgrades (P0–P2).** Fixed Gemma 4 zero-token thinking failures after tool results and added family-prefix capability matching for E2B/E4B/Harbor fine-tunes; hardened Brief triage, quotes, threads, and draft prompts against prompt-injection addresses/links; allowed safe 1–2 step self-correction on pre-execution argument errors while keeping strict hard-stops on post-dispatch failures; cut per-step tool schema bloat with terse schemas and compact menus; enforced `json_schema` output in Brief triage and judge; offloaded natural date, time, daypart, relative shift, and overlap arithmetic from the model to Python; compressed `task_evidence` payloads; re-enabled hybrid deterministic workflows for 2B models; added deterministic partial-coverage outage banners, calendar conflict tags, and pre-judge invoice-vs-quote dollar math; and unified mutation receipt verification (#319).
- **Lower active memory footprint and leaner built-in engine.** Pruned headless oMLX bundle overhead, reduced idle polling and active non-model RAM, consolidated local SQLite stores, and retired legacy router monoliths (#285, #286, #291, #308, #310, #314).
- **The built-in engine is now oMLX 0.8.7,** up from 0.8.6, whose downloads oMLX has withdrawn. Harbor's own engine changes are the same ([review](docs/engine/oMLX-0.8.7-repin.md)) (#273).
- **The microphone in Ask is now to the left of the text box,** apart from the attach, look and send buttons (#275).
- **Harbor's action log and problem reports say where each approval was answered:** the notch, the chat window, Linux or the phone, or that it timed out, and how long the card waited.
- **Safer defaults, Google OAuth PKCE, and WhatsApp read-only mode** (#287, #288, #289).

### Fixed
- **Security dependency update:** upgraded `pypdf` from `6.21.4` to `7.4.2` across all macOS and Linux lockfiles to resolve HIGH advisory `GHSA-vxwm-8m4v-3m2w`, migrating stream caps to pypdf 7.x's configuration API (#317).
- **Resolved five 0.2.3 known issues:** one-digit hour ISO times are now accepted, relative phrases like "tonight at 9" stay on the right day, unasked suggested replies no longer drop a closing promise sentence, multi-clause reminder requests split cleanly instead of swallowing the second action, and missed Day blocks proactively offer the next open slot later today (#311).
- **Store ads no longer get a drafted reply.** Harbor doesn't draft a reply to mail with an unsubscribe option or from a store's own mailing address, unless you know the sender or have written in the conversation. The Brief also leaves out mail your mail app filed under Promotions, unless a school or government office sent it, you flagged it, or its subject or opening points to something like a bill, deadline, application, order or appointment. Other mail with an unsubscribe option stays (#277).
- **"What is up for today?" and "What is planned for this week?" read your calendar, not the web.** This happened when Ask ran on Super Model or a connected model. Questions that name something else, such as a place, TV or the news, still search the web (#278).
- **Asking which emails you still need to reply to no longer loses the answer.** Harbor could mistake the question for a request to send a reply, then replace a correct answer with "I haven't done that yet" (#279).
- **Lines in emails and texts written to an AI assistant are ignored.** They no longer become to-dos, reminders or calendar events, or shape summaries and reply drafts. A person's own request still becomes a to-do with their name on it, and a message with nothing else in it stays listed with a note to read the original. Harbor can't recognize every such line (#276).
- **Read-only Ask streaming, auto-pruned updater backups, startup backoff, and original notch opening animation restored** (#282, #283, #284, #292, #293, #294, #302).
- **A Calendar event that moves keeps its place in Harbor,** with fresh alerts for the new time, and shows again in the Brief if you had checked it off.
- **A date from a text or email is no longer added twice** after your Mac changes time zone.
- **A nudge you muted or marked Wrong stays that way** when Harbor has to replace a routines database it can't read.
- **The built-in engine turns every model's remote code setting off each time it starts.** Your separate oMLX app is never touched.
- **Erasing a calendar account also deletes old set-aside copies of the routines database,** which could still hold that account's events.
- **Linux: disconnecting a CalDAV, folder or desktop calendar** also removes what Harbor learned from it, instead of stopping with an error.

## [0.2.3] - 2026-12-18

See [docs/releases/0.2.3.md](docs/releases/0.2.3.md) for the release notes.

### Added
- **Harbor for Linux, in the source.** Ask, Brief, Day, mail, calendar, texts through a paired phone, voice and the encrypted vault, with packages for Debian and Ubuntu, Fedora and openSUSE, Arch, and an archive that installs without root. Linux opens from its shortcut, a command or its icon instead of the notch. The 0.2.3 release offers the Mac app only; see [docs/linux](docs/linux) to build it (#259).

### Changed
- **Setup is bigger, plainer and easier to follow.** Seven named steps in a larger window, with pictures and tiles instead of paragraphs. It says that Mail means the Apple Mail app, that the first answer can take about 20 seconds, and offers Reopen Harbor when macOS hasn't applied Full Disk Access yet (#266).
- **Harbor works for anyone, anywhere.** Phone numbers, dates, decimal commas, school and work mail, weather places, check-in and reminder hours and the Notes "Recently Deleted" folder now follow your Mac's region, language and working hours instead of one person's setup. The evening check-in comes in the last hour of your working day (up to 9 pm), a reminder with no time moves to the end of your quiet hours if 9 am falls inside them, dates read day-first outside the US, Canada and the Philippines, "IST" is answered only where it can mean one place, and setup no longer asks about your Desktop and Documents folders to look for models (#270).
- **The built-in engine is now oMLX 0.8.6,** up from 0.8.6rc1. Harbor's own engine changes are the same ([review](docs/engine/oMLX-0.8.6-repin.md)).
- **The Day is redone less often.** While the Mac is in use, Harbor checks every 30 seconds whether mail, messages, calendar or reminders changed, and redoes the Day only then, or after 5 minutes, instead of every 30 seconds (#261).
- **Harbor's Gemma models can't run their own code.** Their profiles now turn off the engine's `trust_remote_code` setting, which 0.2.2 left on; updating turns it off too (#260).
- **Mail Harbor sends no longer names your computer.** Harbor introduces itself to your mail server with a fixed address instead of this Mac's network name, which also stops a send from stalling where that name is slow to look up (#263).
- **Disconnect and Reset say they sign Harbor out of Google on your other computers too** (#149).

### Fixed
- **The Brief says why it couldn't check your mail.** It names what's missing (the Apple Mail app has no account, or Full Disk Access still needs Harbor to reopen), and Try again really checks again. Ask keeps its "Thinking…" counter going while the model reads a long question (#265).
- **Ask no longer stops on "I'm also checking…".** It does the check it mentions, and "which emails do I still owe a reply?" reads your mail when the day plan's list is incomplete (#269).
- **Forget removes only what you asked it to forget**, and a plain request to forget one named fact is carried out (#151, #217).
- **With Reduce Motion on, the window fits** when a notice or Meet's notes change (#127).

## [0.2.2] - 2026-12-09

See [docs/releases/0.2.2.md](docs/releases/0.2.2.md) for the release notes.

### Changed
- **Ask follows a conversation.** "Add time to finish it as well" after adding an event makes another of the same kind, right after the last one, instead of searching notes or asking a question. Answers lead with what you asked, with no emoji, opening filler or "Let me know if…", and a reminder or event title no longer repeats the date and time it was set for ("text mom at 2PM tmrow" becomes "text mom") (#119, #121).
- **A draft request never sends.** "Draft…", "don't send" or "let me see it first" gives you a draft to look at, never a send (#119).
- **Ask and Ideate look cleaner.** The tools Ask ran are behind each answer's Details instead of above it, `# Heading` lines show as headings, New chat is always on Ask's toolbar, the mic is on every other tab including Ideate, and a card's tag no longer reads "NEW · NEW". The panel fits every Mac display, from a 13" Air at larger text to a 5K monitor (#120).
- **Built to run on any M-series Mac with 8 GB or more.** On slower chips the Brief's message summaries, mail memory and email reply drafts wait as long as the chip needs instead of a deadline set for an M5 Pro, and setup asks only for the free space its model needs (6 GB for Gemma 4 E2B) (#116).
- **Permissions open the right page.** Every permission row opens its own page of System Settings, and Notifications opens Harbor's own entry. Only a click on the row, or the first use that needs it, shows macOS's question, and the first alert asks quietly. Setup's window is never taller than the screen, and Meet with the microphone turned off names the switch to turn on (#118).
- **A stuck Calendar or Reminders check no longer holds its row.** After 20 seconds Harbor stops waiting and the row shows Allow again, and "Quit and reopen Harbor" shows only after reading has failed for a full minute. [PRIVACY.md](PRIVACY.md) now says how long the Brief keeps its email summaries and gists (#114).
- **A new README** with screenshots of Ask, Brief, Day and Ideate (#115, #122).
- **Setup stays in front and says more plainly what it asks.** After you answer a macOS permission prompt (Downloads and the like) or close System Settings, the setup window comes back to the front instead of staying behind another app. Google is marked optional: skip it and Harbor uses the Mail app on this Mac instead. The Tone and Length cards are one height, macOS permission alerts are shorter and name the apps Harbor controls (Mail, Notes, Messages, Contacts, Finder, System Events, Music and Spotify), and How to use starts with the key that opens Harbor. The setup tour shows today's notch and crossfades between pictures. Harbor keeps ⌥ Space to open it; only if another app already holds ⌥ Space does it use ⇧ ⌘ Space (or ⌃ ⌥ ⌘ Space if that is taken too) and says so, and a key you choose yourself is never moved (#124).
- **The "Drafted with Harbor, an AI assistant." line is off by default.** Mail Harbor's model writes no longer ends with it unless you turn on Settings › Advanced › Replies › Mark mail drafted by Harbor. If you used 0.2.1 and never touched the switch, your mail no longer gets the line; turn the switch on to keep it. If you turned it on yourself it stays on, and turned on it works as before. [PRIVACY.md](PRIVACY.md#mail-harbor-drafts) lists which mail gets it. (#125)

### Fixed
- **Promotions, newsletters and automated mail no longer ask for a reply.** Marketing mail, no-reply and automated senders (a survey reminder, an airline's do-not-reply address) get no drafted reply, no "Reply to…" to-do and no place in "Waiting on a reply from you", and promotions stay in Whenever instead of Act now. (#117)
- **A notice whose date has passed is dropped, not shown as overdue.** An automated reminder about something that has closed leaves the Brief. Your own late work still shows as overdue. (#117)
- **Texts from short codes are never listed as needing a reply**, even after you have answered one. (#117)
- **Ready cards say what the email is about.** The "I checked the email… (0 events). Open it when you have a minute." filler is gone, and the tag row no longer reads "NEW · NEW". (#117)
- **"Reply to…" uses a sender's full name** when it is a company or organisation ("One Tap Away", not "One"). (#117)
- **Quoted email text keeps the space after a full stop** where the mail's own text had run two sentences together. (#117)
- **Day honours a time written in a reminder's title.** "…at 2PM tmrow" is placed at 2:00 PM tomorrow, and "by 5pm" ends by then. A reminder that already has its own time never also gets a suggested block. (#117)
- **"Review emails" on Day names senders readably**, never an address or an id. (#117)
- **Ask's "what's up tomorrow" gives the times Day shows.** A reminder Day has placed is listed once, at Day's time. (#117)

## [0.2.1] - 2026-12-08

See [docs/releases/0.2.1.md](docs/releases/0.2.1.md) for the release notes. 0.1.10's GitHub page was
later titled "Harbor 0.2.0"; the app inside it says 0.1.10, so this version follows it as 0.2.1.

### Added
- **Copy** under each finished Ask answer, in the notch and in the chat window (#56).
- **↑ in an empty Ask box** brings back earlier questions from the open chat; ↓ steps back (#57).
- **Later** on Needs you rows: a moon button hides a row until tomorrow morning. It is instant, one item at a time, kept out of quiet hours, and on the larger cards too (#58, #80).
- **Ask shortcut picker** in Settings › General, and Ask in the notch says when another app holds the Ask key, with Pick another (#59, #79).
- **Settings › Apps**, Slack and Discord as connected apps used the way Messages is (WhatsApp too, but only in a build made with `--with-whatsapp`; see Changed): each app's status, its tokens (typed in the notch and kept only in your Keychain), Full Disk Access for WhatsApp in such a build, a picker for the chats Harbor may read (none until you pick; turning one off erases what Harbor kept from it), and Disconnect & erase. Ask gains `view_chats` and `send_chat`, which appear only once an app is connected, and every send is shown on a card and waits for your yes. Slack posts as you with your own user token and Discord through a bot you create; in a build with WhatsApp, it is read from the app's own store on this Mac and sent through the app. "People can ask Harbor" lets people you allow on Slack and Discord ask a bot when you are free; it answers in fixed sentences and keeps a record on this Mac of who asked. See [docs/platforms.md](docs/platforms.md).
- **8 GB Macs**: Harbor now runs on Macs with 8 GB of memory. Setup offers Gemma 4 E2B there (a 3.9 GB download), the smaller sibling of Harbor's usual model, with the same settings and a 16k-token context window; replies are quicker but less accurate on harder requests, and it is marked not validated until it has been through Harbor's tool test. On 16 GB and up it is listed as a lighter choice, and Gemma Harbor stays the recommendation.
- **Gemma 4 E2B on iPhone**: the iPhone app can run Gemma 4 E2B on the phone itself, so iPhones with 8 GB of memory (iPhone 15 Pro and later) can chat with no Mac nearby. Download it in Settings straight from Hugging Face (3.8 GB, every file checked) or copy it from your Mac as before. Ling stays available on 12 GB iPhones.
- **Harbor for Linux**, a minimum build: Harbor's service with a local model on the CPU, asked from a terminal or a small window. See [linux/README.md](linux/README.md).
- **Privacy policy, terms and third-party notices**: [PRIVACY.md](PRIVACY.md), [TERMS.md](TERMS.md) and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md), plus a NOTICE file, [SUPPORT.md](SUPPORT.md) and a code of conduct. Records of where Harbor stands under the EU AI Act and export rules are in [docs/ai-act.md](docs/ai-act.md) and [docs/export-compliance.md](docs/export-compliance.md).
- **Encrypted vault: Turn Off.** Settings › Advanced › Privacy and data can now turn the encrypted vault off. Harbor restarts, copies your data back into ~/.moe, checks every file of that copy against the vault, brings the models back, and only then deletes the vault and its key. Nothing changes if the vault is locked, an engine is still using it, or there isn't enough free disk space for the copy, and an interrupted turn-off either finishes or goes back to the working vault at the next start. Anything in the Trash from inside ~/.moe is deleted with the vault. See [docs/vault.md](docs/vault.md).
- **Mail Harbor drafts says so.** Mail Harbor's model wrote now ends with "Drafted with Harbor, an AI assistant." after a blank line: Ask's sends, replies and drafts (Gmail written through the Google tools helper too, as its own paragraph in a formatted mail, and the approval card for such mail now shows its text), a note Harbor writes above a mail it forwards (never the forwarded mail itself), the reply Harbor drafts in the Brief, "Reply drafted" cards, and a workflow's report sent, drafted or scheduled by email. It is never added to words you dictated in any of your messages in the conversation (four words or longer found word for word, or a shorter body that is the whole of what follows "saying", a colon or a quotation mark; text the app fills in from an email with "Ask about this" is not your words), to template replies, to texts or chat messages, or twice, and Harbor does not learn it as your writing style. On by default; turn it off in Settings › Advanced › Replies › Mark mail drafted by Harbor. You can also delete it in the Brief's reply box, on a "Reply drafted" card or in a Mail draft; the Ask approval card can't be edited. [PRIVACY.md](PRIVACY.md#mail-harbor-drafts) lists which mail gets the line and which does not.
- **`--with-whatsapp`** for `harbor-build preview` (and `all --allow-dirty` on an uncommitted tree) builds Harbor with WhatsApp. Every Mac bundle records the choice in Info.plist (`HarborWhatsAppEnabled`), `build-info.json` (`"whatsapp"`) and the backend's own `service/build_features.json`, which is the one the service reads, false unless the flag was given (a Linux package has no such file, so WhatsApp is off there); release commands refuse the flag (also with `--dry-run`, except for `all`) and any candidate that does not record WhatsApp as off. See [docs/platforms.md](docs/platforms.md#build-switch).
- **Google verification kit**: [docs/store/google-oauth-verification.md](docs/store/google-oauth-verification.md), what the owner needs to take the built-in Google sign-in through Google's verification, scope by scope.

### Changed
- **The Emails board is roomier:** nothing else is on the tab (#48), and Act now, This week and Whenever are now sections stacked one under another, one open at a time, each email on one line as sender, then a short gist, with "N more" after six (#101).
- **Each email in the Brief's Emails tab gets a one-line gist.** Instead of "Sam emailed: Subject" or a course system's "replies to this email will be posted…" note, every email now comes with one short line saying what it is about or asks, written from the email's summary or, with no model, from its subject and first real sentence. Mail held back for privacy still shows no details (#103).
- **An opened email on the Emails tab shows more:** the sender's name and address, when it arrived, the full subject, a longer summary and drafted reply, and no Close row. Its ✕ now closes it; Dismiss and Clear are text buttons beside Send and Edit. Ready's ✕ is unchanged (#101).
- **Ready splits its drafted cards into Today and Earlier:** a Today | Earlier switch beside the pager, Today in amber; the counter and arrows work within the group, and Next goes on from Today into Earlier (#94). The switch shows whenever there is more than one card, with an empty side greyed out, and every card is marked NEW or EARLIER. Cards made from a message now carry its arrival time, so they land in the right group (#97).
- **Day keeps a block at the time it was given.** A block no longer moves to start a minute from now on every refresh. It stays put unless a calendar event, a pinned block, your working hours or its deadline now clash with it, and then it moves once. A block whose time passed without being started stays where it was, marked "Missed. This time passed." with a choice to move it or mark it done. Replan sets new times for the day (#99).
- **Emails sections fold.** Tapping the open section's header or chevron folds it, so all three can be folded to one-line headers; tapping a folded one opens it and folds the rest. Folding the section that holds an opened email closes the email, as its ✕ would. Folding, opening and closing move together in one smooth motion, with the chevron turning (#107).
- **Ready's Today | Earlier switch is one track** with a sliding pill on the chosen side, amber for Today (#107). An Earlier page has the same top row as a Today page, with the switch, pager and ✕ in the same places; a long line of details is shortened instead of pushing the switch onto a row of its own (#112).
- **An empty Brief has a labelled "✦ Analyze now" button,** and the header's sparkle says "Analyze your mail and texts now" on hover. While a Brief is being built or Harbor is already reading your mail and texts, neither is shown, so there is no second Analyze now beside it, and the building row reads "Building your Brief…" (#107, #109).
- **Full Disk Access is asked for under Contacts** in setup, the notch's permission page and Settings › Privacy: "Lets Harbor read Mail, Messages and Notes even when those apps are closed." Its button opens that page of System Settings, and the row checks again when you come back. A check of the disk that hangs holds back the next one instead of starting another (#105, #106).
- **Setup's You step sets your tabs at once.** Picking a group with a follow-up question, such as Student, now switches the Study, Meet or Ideate tab right away instead of waiting for the follow-up answer. The step says "Skip it to keep the tabs you have." (#105, #106).
- **The first Brief is built during setup.** When setup finishes and a model is ready, Harbor starts the Brief, so a finished one is waiting the first time you open it, instead of "Tap Analyze now." It loads only the model you chose, never a second one, and waits for anything you are asking (#104).
- `scripts/resign_local_install.py` signs with "Wisp Dev", the name earlier installs on this Mac were signed with, when "Harbor Dev" is not in the keychain, so the saved Calendar and Reminders permissions still apply. When it can't sign at all, it prints "NOT RE-SIGNED" and exits 3 (#104).
- **Ready's footer has no "Ask about this";** each card and each opened email keeps its own (#81).
- **Faster start and Needs you:** the app carries compiled bytecode, and Needs you reuses work in mail scoring (#68). Notch tabs open at their final size and switch faster (#75), Settings in the notch is smoother (#66), and unchanged Messages and Mail posts are skipped (#82, #84).
- **The built-in engine's Gemma context window is 32,000 tokens** by default (#46).
- **The built-in engine moves to oMLX 0.8.6rc1** (from 0.8.5), the latest oMLX release and a release candidate. All of Harbor's memory-safety edits to the engine apply to it unchanged and are checked when the app is built. Upstream, unloading a model now asks its running requests to stop and waits up to 5 seconds for them. See [docs/engine/oMLX-0.8.6rc1-repin.md](docs/engine/oMLX-0.8.6rc1-repin.md).
- **The iPhone app's version is 0.2.1 (build 3),** matching the Mac app.
- **Adding from picked chats asks once per app.** A yes to adding events and deadlines from picked chats now covers Slack only, in every build; in a build made with `--with-whatsapp`, WhatsApp has its own question, so a yes given where only Slack was named never reaches WhatsApp. Someone who said yes in such a build before this change is asked once more about WhatsApp.
- **WhatsApp is left out of release builds.** The project could not show that Harbor's WhatsApp connection keeps within WhatsApp's Terms of Service, whose "Acceptable Use Of Our Services" section bars "auto-messaging", which pressing Return in WhatsApp to send for you most likely is (the project's reading, not legal advice). Every packaged build has it off unless built with `--with-whatsapp`. Without it, Harbor never reads WhatsApp's store or opens WhatsApp, names only Slack and Discord everywhere, in Ask on the model-led path (the local model, or a cloud model with parity routing) answers "WhatsApp isn't part of this build of Harbor." when asked to send on WhatsApp instead of sending through another app (other paths just do not offer WhatsApp, and any send still shows a card naming the real app), and on start erases the copy of WhatsApp chats an earlier build kept (nothing in WhatsApp itself is touched). Anyone who builds it in does so against that reading and at the risk of their own WhatsApp account.
- **Once a Google account is linked, "Learn from my use" keeps no content.** Harbor now stops keeping prompts and answers in the log on a Mac where a Google account has been linked (Limited Use: nothing Google sent is written to it), and keeps only a count line per exchange: its time, ids, the model, the engine ("local") and the names of the tools the answer called, each only in the shape Harbor itself gives it (anything else is left empty, and count lines an earlier build wrote are rebuilt once with that rule). This is for the whole Mac and every conversation, and it does not start again after disconnecting Google, deleting the log's history, or switching the log off and on, because what Harbor learned from Google (facts from mail, for example) stays in its memory and rides in later prompts. The pause applies whether the log is on or off; while the log is off no log line is written (the two small pause files can still be written, and older lines can still be blanked). Two small files with no content keep the pause, one in the log's folder and one outside it, so a restore or a deleted log folder does not lift it. It starts when Google is linked, when Harbor reads Google data, or when Harbor finds a sign that Google is or was linked (the Gmail sign-in file, a server in its MCP settings that runs the Google tools helper (`workspace-mcp`) other than Harbor's own entry as Harbor writes it, the helper's or Tasks' folder, or Gmail, Tasks or Calendar items stored). Harbor's own Google tools entry in Settings does not start it by itself, though the helper creates its folder when it starts, and that folder does; a server you added yourself does not start it unless it runs `workspace-mcp`, and the text "gcal:" in a web page does not. **Upgrading with the pause set blanks the content of the existing log:** the first time this version runs (at start, when Settings reads the log, or just before its first new line), every earlier request and answer in it becomes a count line, and everything else in it is deleted. Without it, no older line is changed at that time; when Google is linked or read later, the earlier lines are blanked right away (the next start or Settings read retries if that fails). While the pause is set, lines that another copy of Harbor without this rule (an older version sharing the same data folder) adds are blanked to count lines at the next start or when Settings is opened. A Mac that linked and fully erased Google before this version and left none of those signs is not paused. The log stays on by default, and the limits are in [PRIVACY.md](PRIVACY.md#learn-from-my-use).
- **Setup now says Learn from my use starts on**: that Harbor keeps a private log of your requests and what it looked up to answer them, which can include other people's mail and messages, on this Mac for 90 days, and where to turn it off (Settings › Advanced › Privacy and data). Setup also says Full access starts on and that Harbor is for people 18 and over (next two lines).
- **Setup now says Full access starts on**, what it lets Harbor do without asking, and where to turn it off (Settings › Privacy › What Harbor may do), next to the line about Learn from my use. Both stay on by default.
- **Harbor is for people 18 and over.** Setup's first screen and the Study key card say so, the terms gain a "Who can use Harbor" section, and setup no longer offers "High school" as an answer (a choice saved earlier still works).
- **Copyright holder** is now Adi Jain, in NOTICE, the docs and the Mac and iPhone apps' copyright line.

### Fixed
- **Harbor no longer waits for a macOS folder prompt before it opens.** A "would like to access files in your Downloads folder" prompt (or Desktop, Documents) kept the whole app from opening until it was answered. Now Harbor opens at once; only the built-in engine, and your skills if one of them names a folder behind the prompt, wait for the answer. A folder you decline is left out of the engine's model list, with a line in Harbor's log saying so. (#96)
- **Ask now says why it is waiting on your model folders.** If the built-in engine is still looking through your model folders after a couple of seconds, Ask shows that, and that macOS may be asking whether Harbor may open a folder. If listing those folders fails for another reason, Harbor starts with its own models and tries your folders again at a later start, instead of failing the start. (#100)
- **Brief settings keep a calendar choice made while the calendar list is loading,** instead of an older answer putting the switch back (#98).
- **A Calendar or Reminders permission saved for an older copy of Harbor now says how to fix it.** macOS can keep the permission for an earlier copy, so System Settings shows it on while Harbor is still not allowed. Harbor now says so, and that the fix is to open Harbor's permissions, press Start over, then Allow; Day's "Harbor can't read your calendar" line points to Allow… and Start over too. When access arrives while Harbor is open, Day and the Brief fill in without a relaunch (#104).
- **Setup's Allow for Calendar and Reminders works again.** In 179 the rows read only macOS's cached answer, which can stay "not decided" after you allow; when macOS already held a yes, Allow changed nothing and the row stayed Not set. Now a row says Allowed when macOS reports full access, or when it still says not decided but a fresh look lists your calendars or reminders lists (names only, nothing inside them). Denied, restricted and add-only stay Not allowed. Day, Reminders and Day's calendar writes go by the same rule, so a row never says Allowed while Day can't read. A yes that Harbor still can't use shows the older-copy line with a Start over button, in setup and the notch; if a read finds nothing after that, Harbor says "Quit and reopen Harbor so it can use your calendar." This launch's request never counts as Allowed by itself (#105, #110).
- Emails rows use the service's gist when there is one, drop a repeated "Sam emailed:" lead-in, and are never blank (#107).
- The launch-time question about cloud use is asked again in the same launch when it couldn't be decided (#69).
- Encrypted vault, Turn Off: the copy of your data is now checked against the vault a second time right before the vault is closed, so anything written into the vault meanwhile stops the turn-off instead of being lost, and both checks now also compare extended attributes and ACLs. An undone turn-off only ever erases the copy it made itself, never another folder in its place, and no longer says models "had appeared outside" when they hadn't.
- Encrypted vault: a turn-off whose vault image was already deleted to make room no longer claims your data is still in the vault when the copy has gone missing; Settings says where to put it back. Turning the vault off on a build without the keychain entitlement now always makes the next turn-on use a new key, and Settings explains why Turn On… is missing when a vault image with no record is in the way.
- Encrypted vault: settings and keys an older Harbor wrote outside the vault after its engine state had moved in are no longer erased. What the vault already holds the same is removed as before, and anything that differs is kept in a private `kept-from-an-older-harbor` folder beside the models, which Reset Harbor deletes.
- Notarized releases no longer fail after stapling: the stapled ticket (`Contents/CodeResources`) is left out of the after-stapling payload check, and must be a regular file.
- The pull-request secret scan now also scans files whose names git quotes (non-ASCII letters, quotes, backslashes, tabs), names with spaces or bytes that are not UTF-8, and files git treats as binary; it pins the git diff settings a person may have set, and reads the diff by its structure, so no added line can pass for a file header or hide behind an unusual line break, and it stops with "HYGIENE SCAN NOT COMPLETED" (exit 2) when the diff is not in the shape git writes.
- `--no-uv` no longer promises that uv is used from the Mac: such a build has no Google tools, and Settings › Privacy (Google) now says "This build of Harbor was made without uv, so it has no Google tools."
- To-dos from Notes that you finished or cleared before this update stay finished as long as your notes have not changed since. To-dos you had added to Day from a note may show once more.
- **Encrypted vault: Turn On now works on the builds Harbor ships.** The vault key could not be saved, so turning the vault on always failed. The key is now kept in your login keychain, trusted only for Harbor.
- Encrypted vault: Turn On no longer fails with "you don't have permission to view .Spotlight-V100". Harbor now leaves alone the folders macOS keeps for itself on the new vault volume, and says what went wrong in plain words.
- With the encrypted vault on, the built-in engine's log, prompt cache, settings and key are now kept inside the vault; only the downloaded models stay outside. A vault turned on by an older build is brought in line the next time Harbor starts.
- Models downloaded after the encrypted vault is turned on no longer land inside the vault image.
- Reset Harbor with the encrypted vault on no longer reports a failed reset because of the folders macOS itself keeps on the vault's volume.
- The encrypted vault no longer erases the engine's old settings, key, prompt cache and log outside the vault unless the vault is proven to hold the same files or a finished move left its mark; otherwise they are left in place and a warning is logged at every start.
- If moving the engine's state into the encrypted vault is interrupted, the next start now deletes only the files outside that are still the copy it made, and never while an older engine may be running; anything written outside since then is left in place and a warning is logged at every start.
- Saving the vault key where a Keychain item already exists now replaces that item, so its access list trusts only Harbor instead of keeping the old item's list.
- A damaged vault record now stops Harbor with the locked-vault message instead of a crash, and the engine's key stays a protected path for document reading even if the vault's own lookup fails.
- If turning the encrypted vault on is interrupted, Harbor no longer deletes the vault and its key unless your plain copy is back in place, and it locks the vault on every way out of the app.
- **Chat apps, log redaction**: secrets are now removed from every log line written by the two HTTP libraries Harbor uses, including lines from their child loggers, which the earlier filter never saw. Removed: a Discord interaction or webhook token in a URL, the value of an `Authorization` header (so a header dump at the most detailed log level is safe), `Bot` and `Bearer` tokens, Slack `xox…` and `xapp-` tokens, and secrets in a URL's query string such as `token=` or Slack's `ticket=`. Tracebacks in those lines are scrubbed the same way. It is switched on when Harbor's service starts, for Slack as well as Discord. Nothing was leaking before: at Harbor's normal log level these lines are not written. The chat tools' descriptions again say a chat is one "the user picked" and that a read returns the "exact text".
- When you unpick a Slack or Discord chat (or a WhatsApp chat, in a build with WhatsApp turned on), or disconnect and erase its app, Harbor now also forgets the quote, the sender and the app it kept for each date it added from that chat. The event stays on your calendar and its Undo still works.
- **Google sign-in is not read-only.** Since 0.1.9 it includes read and write access to Google Tasks, so Harbor can add and complete your tasks. The README still called it read-only; it now says so.
- Harbor now asks before reading a key, token or private file even when the path is written with the /System/Volumes/Data prefix.
- With a cloud model on, a short first name sent on its own (for example a one-word reply) is now hidden from the provider like any other known name.
- Always allow is no longer offered for launcher commands such as caffeinate or timeout, which could otherwise start any other program without asking.
- A document or spreadsheet whose name has a dot but no extension, like "Notes for Dr. Kim", is now saved under its full name instead of a cut-off one.
- Resetting Harbor with the encrypted vault on no longer stops Harbor from opening its vault afterwards.
- With the encrypted vault on, Reset Harbor now also deletes the engine's request log and prompt cache, and says so if it can't.
- Giving a reminder with no due date a due time now sticks: it shows up as dated in Day and no longer vanishes or reports an unknown outcome.
- Free-time answers no longer treat holidays from a subscribed holiday calendar as a fully booked day.
- Unload in Settings no longer cuts off a reply that is still being written, and one model that fails to unload no longer keeps the others loaded.
- Connecting a cloud provider with a mistyped or revoked key now says the key was rejected instead of blaming the model ID.
- Turning on Gemini for everything with an expired or invalid Gemini key now says the key was rejected.
- Day blocks written to a Google-synced calendar no longer show up a second time as meetings after the Mac wakes.
- Clearing your reminders no longer deletes a Calendar event that has the same title and time as one of them.
- A suggested new time for a check-in event no longer says it comes 'after' the event you are moving.
- Reminders such as 'remind me on September 15 at 3pm' or 'this evening at 8' now get the date and hour you said.
- Your own texts, like telling someone a plan moved, no longer appear in Needs you as a text from that person or group.
- The Brief's Messages list now shows the real day for older texts, such as 'Thursday 6:30 PM', instead of calling them all 'Yesterday'.
- After a quiet day with no new mail, the morning Today notification no longer counts older mail as if it had just arrived.
- After you dismiss a Brief card, the remaining cards keep the right priority and action instead of picking up another conversation's ranking.
- A new message that arrives between Brief updates now gets its own card even when older cards already fill the Brief.
- The Brief no longer fails to update when the model writes an item reference with extra spaces.
- If you start typing while the Brief is updating after time away, the catch-up now still runs afterwards instead of leaving the old cards in place.
- When Harbor adds a deadline and only the first of its two reminders goes through, that reminder now shows as added with an Undo.
- Text me no longer counts a text that Messages marked Not Delivered as sent.
- A Brief text reply that Messages marks Not Delivered now says to check Messages instead of offering to send it again.
- Telling Harbor it always gives short (or detailed) answers, or complaining about it, no longer saves that style to About you or carries it through the chat.
- The Brief's Keeping in mind section no longer links a struggle to a theme because of 'rest' inside 'interesting' or 'start' inside 'startup'.
- Mail memory no longer gets stuck rereading one email whose Message-ID Mail stores without brackets or in different case; the rest of the mail is read again.
- A slow Gmail body download no longer makes freshly synced Gmail headers show as timed out or stale.
- With two Google accounts linked and one signed out, mail memory still skips the other account's Promotions and Social mail.
- Text, CSV and web-page files saved in Windows or Latin-1 encodings are now read correctly instead of coming out as garbled characters.
- A file in an email you sent to yourself is now listed once and can be saved, instead of Harbor asking which of two identical copies you meant.
- Asking about a small emailed spreadsheet, such as which month had the highest sales, now shows Harbor every row so it can answer.
- Searching inside files Harbor has already read now finds files from Apple Mail even when you name an account.
- Adding to a note now works when another note's title contains its title, for example "Groceries" next to "Groceries 2025".
- Deleting a note now works when it is in a folder that shares its name with a folder in another account, such as a second account's "Notes" folder.
- Searching notes for "wifi" now finds a note that says "Wi-Fi", and the same goes for other hyphenated words like "e-mail".
- When one question searches the news twice, the reply now shows the headlines from both searches instead of only the last one.
- When Harbor has to fall back to raw results, a search that found nothing at first and then found the item on retry now shows what was found.
- When you add a reminder and ask what is coming up, Harbor no longer leaves out existing reminders it found, such as "Your reminder to pay rent is set for 9 AM".
- When several reminders match the one you asked to move, Harbor now just asks which one you mean instead of reporting a failed change.
- Harbor no longer points its models at a Gemma download that setup has already rejected as not matching the tested files.
- On an 8 GB Mac that has both Gemma Harbor and Gemma 4 E2B installed, Harbor now falls back to E2B, the one that fits.
- When the built-in engine fails to start with the encrypted vault on, the message now points at the log file's real location.
- A model that is slow to load now shows a plain 'didn't finish loading, try again in a moment' message instead of a technical timeout.
- Cloud turns no longer flash 'Starting the AI engine…' when no local engine is involved.
- The tool-calling test now tells you to raise Harbor's own Context window setting, rather than blaming the app, when that setting is below 8,192.
- When you have let Harbor act for you, its privacy answer now says it may add dates from texts, group chats and verified emails, not only from iMessages.
- With cloud Everything on, Harbor's how-to now says your voice recording is sent to the cloud model, instead of saying it never leaves your Mac.
- "What's new in Harbor?" now answers from this version's release notes instead of an old list of first-release features.
- Harbor's explanation of Mail suggestions now says promotional mail about a bill or deadline, and Gmail Forums mail, is still read.
- Harbor's how-to answers now send you to Settings sections that exist (Privacy and Advanced) instead of old Google and Privacy & Access sections.
- With Text me on, Harbor's privacy answer now says it texts your chosen reminders and alerts to your own phone without asking each time.
- **Text me now turns on.** Turning it on before saving a number sent an empty number, Harbor refused it and the switch flipped back off, so it looked like nothing happened. Now the switch stays on and asks for your number; Save or Return finishes. A number typed but not saved is saved when you turn it on. Your Apple ID is named as a suggestion instead of sitting grey in the field, where it looked filled in, and any refusal is shown in words under the number.
- Caught for you now picks up plans from your texts again; before, every text was skipped.
- With a chat app connected, emails and texts from people now come before Slack or Discord messages in the Day's suggestions and in Needs you.
- An unanswered chat DM stays in the Brief and Needs you even when a busy picked channel has hundreds of newer messages.
- Disconnecting and erasing a Google account while the Brief is being built no longer makes Harbor rebuild the Brief from scratch.
- Harbor stays responsive while it prepares the daily day-plan email.
- The Brief's Today list no longer adds account names, or your Google address, to every row just because a Google task is due.
- A weekly assignment with the same title as last week's handed-in one now shows as due instead of appearing already submitted.
- Importing a school page that lists the same quiz on several dates now keeps every date instead of only the last.
- A Canvas quiz without 'quiz' in its title stays a quiz after you import its course's grades page, so it still gets quiz prep and the Brief's quiz reminder.
- Asking Harbor to text or email your number or address to someone now addresses the message to that person, not to you.
- A phone number you type stays the recipient when you also ask for a copy to yourself, even if it gets a +1 added.
- When Harbor shortens a long email, amounts, times and codes from long run-on paragraphs are now kept word for word, and the same sentence is no longer repeated.
- "What am I subscribed to?" now finds newsletters sent from no-reply addresses, even when their sender name looks ordinary.
- Correcting a reminder with "6pm today" or "8am tomorrow" now moves it to that day instead of only changing the time on its old date.
- A scheduled text that Messages marks Not Delivered, or that this Mac can't send by SMS, is now reported as failed instead of "Text sent".
- If Messages stops responding while sending a text, Harbor no longer sends a second copy by SMS or iMessage; it says the outcome is unknown.
- On Macs set to a region that writes numbers with a decimal comma, Harbor can now find notes while Notes is open.
- Drafting a reply to an older email no longer runs past the composer's wait and leaves it with no Send or Open in Mail button.
- After Reset Harbor, setup no longer starts over a second time on the next launch, and the settings you chose after the reset are kept.
- Right after your Mac wakes, Harbor waits for Calendar to finish loading before adding Day's blocks, so they no longer show up twice or get left behind when you turn calendar sync off.
- The Today window shows your working hours to the minute (8:30 stays 8:30), Replan keeps them, and it picks up hours changed elsewhere, such as Plan tonight in the notch.
- A reminder with a due date but no title can now be completed, changed or deleted from Harbor instead of failing as "changed since selection".
- Cloud settings no longer show Status unknown while the Gemini model handles everything.
- Choosing a General or Coding model while Super Model pauses your local app no longer takes that app's roles away.
- Settings › Apps now has a Connect button to retry Slack or Discord with the token you already saved.
- In a build with WhatsApp turned on, a WhatsApp chat you picked no longer shows as "Not found" or loses its messages when you have more than 2,000 chats.
- In a build with WhatsApp turned on, if WhatsApp's chat store is busy during a read, Harbor retries and keeps your WhatsApp messages instead of briefly showing none.
- On a Mac set up for the Mac mini, Harbor's service no longer fails to start with "stopped while starting" after the Mac has been on for a while.
- The Air helper now reads new mail from every Mail account, not only the first one.
- A summary with nothing to do no longer creates a Reminder titled "none" or "N/A".
- The Air helper now reads iMessages that have no plain text column, and no longer decodes message data unsafely.
- The Air helper no longer creates the same reminder twice when the service restarts or you click Write Pending Reminders during a sync.
- Messages and email subjects that contain a carriage return or a pasted line break now reach the Air's summaries in full.
- The Air no longer runs an extra summary at midnight on the night the clocks go back.
- The browser extension now hides one-time codes written like "G-482913 is your code" or "Your code is 482913" before a page's text reaches Harbor.
- The browser extension no longer counts one hidden secret twice when a page's text is checked a second time.
- The 'macOS needs Harbor to reopen' banner no longer appears after you visit Calendar, Contacts or other privacy pages; it now appears only after a trip to Full Disk Access.
- If you skip the name question in About you, the last screen no longer greets you by your Mac account name.
- A Discord message that mentions you now leaves the Brief, the Day and Needs you once you reply to it through Harbor.
- After Harbor has been off for a while, Discord channels now catch up to the newest messages instead of stopping at the first hundred.
- A Discord channel you pick now shows its recent messages right away, not only messages posted after the pick.
- One Discord channel that can't be read for a moment no longer makes all of Discord unreadable.
- When Harbor checks Slack every few minutes, it now picks up new replies in older threads and edits to older messages.
- A Slack chat you untick and tick again gets its recent messages back.
- A Slack chat you pick now shows its recent messages right away, even while Slack is connected live.
- A picked Discord thread that goes quiet and gets archived stays in your list instead of showing as not found.
- Messages Harbor posts to Slack now look exactly as they did on the confirm card, with links and symbols as typed.
- Connecting a Slack workspace with many direct messages no longer leaves the chat picker empty.
- Asking Harbor to "post in #design on Slack…" now brings up the send card instead of being refused, and so does "WhatsApp Sam I'm running late" in a build with WhatsApp turned on.
- On Linux, Harbor now always asks before reading browser profiles, the desktop keyring or the pass store, even with full access.
- When someone writes again in a conversation whose to-do you checked off or answered through Harbor, the new request now shows as an open to-do with its reply card instead of arriving already checked off.
- Pressing Analyze now while Harbor is already reading your mail and texts now builds the Brief with the model instead of falling back to simple rules.
- A to-do from one email no longer disappears from the Brief just because the same sender has another email waiting for a reply.
- When Harbor says it texted or reminded you about something negative ("you can't make it tonight") but never did, it now says plainly that nothing was sent.
- After Harbor books a calendar event and says "I've scheduled it", you now see that answer instead of "I haven't sent or scheduled a message".
- Questions like "What's the tracking number for the Amazon order?" or "What is the gate code?" now check your mail and texts instead of being answered from general knowledge.
- Texts, emails, reminders and notes that say things like "stop asking me" or "always allow" are now passed on or saved instead of being refused.
- Polite requests like "Can you text mom I'm late?" are now handled as requests, not as questions about what Harbor can do.
- Questions like "When is the meeting with Dana tomorrow?" now check your calendar instead of getting no answer.
- Calculations and unit conversions with very large or very small results now show the right power of ten, for example 1e+20 instead of 1e+2.
- Asking for a stock's performance over a span such as the past 2 months or 3 years no longer silently returns a different span.
- Converting megabits or gigabits (Mb, Gb) to megabytes now gives the right answer instead of one 8 times too large.
- Totals like 64.50 + 20% now work the way a calculator does (77.40) instead of adding 0.2.
- Calendars you text or email to someone now arrive as plain readable text, without formatting symbols or Harbor's internal notes.
- Sending your daily brief to someone now works even when you have no undated reminders, and the message no longer includes Harbor's internal notes.
- When Harbor asks what to send, the example it gives now works if you type it.
- Asking to send 'the weather in Boston for tomorrow' now uses Boston instead of asking which city you mean.
- Scheduled calendar messages now show dates instead of 'today' or 'tomorrow', so they are still right when they arrive.
- Asking Harbor to send or forward "this" with a picture attached no longer puts its earlier answer on the send card.
- On Linux, a request that would do a Mac-only tool's work is now refused with the reason instead of being run.
- The Send button on a text draft card no longer sends while Harbor is in View-only mode or to a recipient you blocked.
- When Harbor's model can't load for Ideate, the tab now says why (quit some apps, or the download is still running) instead of saying the conversation got too long.
- Voice Ask now says Harbor is busy, not that the recording was too long, when the wait went to other work on the model.
- In a long chat, a fact given as a polite request such as "Can you remember that my locker code is 3-9-1-4?" is now kept word for word.
- On Linux, questions about text files, notebooks or a history essay no longer start with a note that a Mac-only feature isn't available.
- Re-signing a local install no longer writes its log into the encrypted vault's empty folder, which had stopped Harbor from unlocking on the next launch.
- When Gmail can't read some of its Promotions or Social mail, Harbor no longer treats those messages as personal mail.
- Email times read while Mail is open now match your clock instead of being off by your time zone, and Notes edit times are corrected too.
- Locked notes stay out of Harbor even while Notes is open.
- Forwarding an email that is in more than one of your Mail accounts now stops and says nothing was sent, instead of sending from whichever account came first.
- Due dates on mail suggestions show the right day and year for people who use the Buddhist or another non-Gregorian calendar.
- Brief no longer gets stuck on "Reading Mail…" when the Mail that Harbor opened never responds.
- Opening a chat in the Harbor window now shows the turns you added to it in the notch since you last looked.
- If a saved chat can't load, the window now says so, and a message typed into it waits until its earlier messages are back.
- The chat window no longer runs the developer /corpus test runner unless Debug Mode is on.
- Version ranges like ^18.2.0 in answers now show as written instead of as a superscript.
- Asking Harbor to brainstorm something and also remind you, add it to a list or plan your own day now stays in Ask, so the reminder or action actually happens.
- After Harbor loses touch with Ideate mid-turn, Try again or a follow-up now shows the new reply live, and the old error note no longer sits below newer messages.
- If Harbor can't apply new source domains to a running research job, it now says so instead of looking as if they were applied.
- Making a guide, quiz, lesson or cards for an assignment whose course Harbor never listed now works instead of saying it couldn't find it.
- A Drive PDF or slide deck between 14 and 18 MB now says it is too large to read as slides, instead of asking for the Gemini API or silently saving no slides.
- After Find materials adds slides, the Sources row and the Find card update when the slides finish reading, without reopening the tab.
- Smart Search now reads TextEdit RTF and local HTML files as their visible text, not their raw markup.
- Searching Google Drive for a name with a plus sign, like C++, now finds it.
- Slides and PDFs added by Find materials now offer Try again when their slides couldn't be read, and are named Google Slides or PDF instead of Google Doc.
- While Study is reading tabs or writing material, the Study key's Save and Remove now wait and say why, instead of doing nothing.
- Reading school tabs now picks up Moodle sites with numbered or branded addresses such as moodle2.
- Cancelling an on-device model download on iPhone now actually stops it, and Settings no longer stays stuck on Downloading.
- Retrying a stopped iPhone model download now needs space only for the files still missing, and a half-finished download can be deleted in Settings.
- Copy from my Mac on iPhone now refuses a Gemma 4 larger than E2B, such as E4B, instead of copying it and labelling it E2B.
- The iPhone's approval card no longer offers Always allow, which only ever allowed the action once; it now says Always allow is set on your Mac.
- The iPhone's Today view now loads through the phone gateway instead of failing on every request.
- A model download on iPhone that was cut off when iOS closed Harbor no longer leaves its partial file taking up space.
- On iPhone, asking again right after stopping a turn while the model was loading no longer fails with a false out-of-memory error.
- On the iPhone, a link in an answer now opens only if it is an ordinary web link whose label names the same site; anything else stays as plain text.
- Clearing past-due reminders now deletes only the items listed on the card you approved; if more went past due meanwhile, nothing is deleted and you are asked again.
- Adding to Google Tasks without naming a list now uses a list Harbor shows, and an "I mean today" correction no longer moves an unrelated Apple reminder.
- On Linux, a question about mail, calendar or messages keeps its plain "not available in the Linux build yet" answer instead of asking which source to check.
- Asking for urgent or important to-dos now lists only Google tasks that are overdue or due soon, and says how many others were left out.
- The upcoming schedule now shows every Google task, even when another task or reminder has the same title and date.
- Asking for priorities "on the 20th" early in the month covers this month's 20th again instead of refusing it as last month's.
- "Remind me tonight at 1" and "Friday night at 2" now mean the early morning after that night, not 1 or 2 in the afternoon.
- A message scheduled for "next Friday" now goes out on the coming Friday, the same day a reminder for "next Friday" uses.
- After Harbor asks who an answer should go to, your reply still sends that answer instead of a rewritten one.
- When Harbor suggests a message you could send, "send that" no longer sends Harbor's whole answer with its lead-in and quote marks.
- Saying 'I'll pass on that' to Harbor's offer is no longer read as a request to send its answer, while 'Send this to Sam. I'll pass on that.' still sends it.
- Asking Harbor to send its answer with a change, like 'but leave out the essay' or 'in Spanish', no longer puts the whole unchanged answer on the send card.
- 'Forward that to Sam' after Harbor sends a text or sets a reminder no longer offers Harbor's 'Done, I sent...' sentence as the message.
- "Reply to my boss's email" now searches the person Harbor found in your contacts, not the word "boss".
- Asking Harbor to add to, remove from or clear your to-do list no longer gets your day plan back instead.
- Asking how to connect or remove a Google account now points to Settings › Privacy, where those buttons are.
- When the local engine rejects a request it could not read, Harbor no longer says it is short on memory.
- When Harbor passes on an email saying someone's access was granted, you now see that answer instead of "I can't change that myself".
- Always allow is now offered only for simple commands like ls or mkdir. It is no longer offered for programs that can run other programs, such as npm, tmux, git or brew, so those commands ask every time.
- On Linux, Harbor now says plainly that reminders, Calendar and Messages aren't available when a meeting's Remind me, a Caught for you Add or a Text me test is used, instead of pretending to do them.
- On a Mac whose downloaded Gemma failed Harbor's file check, Harbor stops using it as soon as the startup check finishes instead of after a restart.
- When Mail's index moves again, an email Harbor had just re-read keeps its retry instead of being treated as already retried.
- After a partial calendar read, Day no longer keeps a remembered block with no end time forever or shows one block twice.
- Asking Harbor to delete a note from Recently Deleted no longer removes it for good; nothing is deleted.
- Harbor now reads the text of older government, university and SharePoint pages instead of returning only their title.
- Research reports no longer drop supported findings that the model wrote as a numbered list.
- In Smart Search, "-word" now hides only passages containing that word, and searches like "-40 to 85" keep the number as part of the search.
- Older XHTML web pages that start with an XML declaration are now read as pages instead of failing as broken feeds.
- Research reports no longer say a section has no verified claims when its subsections do.
- Research reports keep cited lines under headings that name business quarters with a year, such as 'Q3 2025 revenue' or 'Q1 and Q2 2025', and headings that mix quarters with other Q-numbers keep every id they named before.
- Asking "When is the W-9 due?" or "What time is the meeting tomorrow?" now checks your email, calendar and reminders instead of only searching the web.
- Saying yes when Harbor offers a reminder or event "for 9 a.m. tomorrow" or "with Dr. Lee" now creates it.
- A request that needs tools from four different areas at once now loads them in one step instead of being rejected with nothing loaded.
- Asking Harbor to explain an event or reminder you added now looks at your calendar and reminders instead of searching the web for your sentence.
- Harbor no longer answers with a note that it is about to use a tool, such as "I should call calculate…", when it never used it; it now makes the call or answers.
- On Linux, Harbor now runs Gemma with the same sampling settings as on a Mac instead of the engine's generic defaults.
- Booking the same time again after cancelling it now really adds the meeting instead of claiming it was booked.
- With Answer in the channel on, a note, meeting or cancel asked in a server channel is no longer carried out silently with no reply.
- "at 12 midnite", "2nite at 12", "tomorrow mornin at 12" and other respelled night or morning times are read as midnight again, while a plain "at 12" stays noon.
- Turning off meeting requests (or move/cancel) now removes the ones still waiting, so approving can't book a meeting the asker never hears about.
- Someone with two meetings booked can now cancel one by saying its day and time, and a move explains what to do instead of asking for the day.
- Someone allowed once is now told it lasts for today, instead of being told to ask again any time.
- "Is Sam working on Friday?" is now answered with whether Sam works that day instead of a refusal.
- When you ask Harbor to use the calculator for a sum, the answer now always comes from the calculator instead of the model's guess.
- Text me again keeps titles such as "B.Sc./M.Sc. info session" or "z.Hd./i.A. Post" as typed, while still removing links like "example.company./claim".
- Text me's daily count in Settings now includes texts Messages didn't confirm, and it says when the daily limit is reached.
- After Check reconnects in Text me settings, the red "Couldn't confirm the change" line goes away.
- Send a test text now says whether the test went, or why not (View-only, the daily limit, Messages), instead of always "on its way".
- After a calendar or account is removed, or after wake, Day's blocks now reach your calendar as soon as Calendar reports the change, instead of always waiting for Day's next refresh.
- Always allow is no longer offered for diskutil, and an Always allow already saved for it no longer applies. diskutil commands that delete an APFS volume group or snapshot, split or merge partitions, make a container or RAID set over a disk, or add a disk to a RAID set now always ask first, even with Full access.
- Harbor now also refuses diskutil's erasing and deleting commands when they are written after `quiet`, under the `ap` short name, or as `destroyRAID`, as it already did for their usual spellings.
- Slack: a chat unpicked and picked again while Harbor was still reading it now gets its full recent history back, and a message read just as its chat was unpicked is no longer kept after the erase.
- Linux: a Mac-only route that can't tell which app a request needs now refuses with a plain sentence instead of failing with a server error.
- If Messages can't confirm a text you sent from a draft card, the card now says it may have gone out and won't let you send the same text twice.
- If you ask something new or start a new chat while a drafted text is still sending, Harbor now tells you whether it went.
- Answering a confirmation card for a request that has already ended now says nothing was done, instead of leaving Ask stuck on Working.
- When a reply fails while a confirmation card is showing, the card now goes away instead of leaving Ask stuck if you answer it.
- A result from your paired Mac now scrolls into view in Ask instead of the earlier question.
- If Reset Harbor is refused or gets no answer, the Day and Brief in the notch keep updating instead of going stale until Harbor is reopened.
- While Harbor's model is still downloading during setup, the Getting to know you offer no longer pops the setup window back up and takes the keyboard.
- In a build with WhatsApp turned on, after you turn on Accessibility or Full Disk Access for Harbor, WhatsApp sends work again within about a minute instead of being refused for up to 5 minutes.
- A question typed while Harbor is starting now waits for the service instead of failing when the start takes too long.
- Tapping a starter question no longer replaces what you typed or sends your attached file or screen capture along with it.
- A picture, file or screen capture you add while Harbor is answering is kept if that answer is dropped, instead of being replaced by the earlier question.
- A screen capture that finishes after you start a new chat or remove the attachment no longer comes back as the attachment.
- In the chat window, a text that may already have gone out no longer shows Edit and Send as usable, and its status shows in amber.
- Starting a new chat or closing the notch while the Brief is being refreshed no longer cancels the refresh; the new Brief still appears, and Ask about this can continue from it.
- If you add a picture, file or screen capture while Harbor waits to resend a question because its AI was still starting, the earlier question is no longer sent with it.
- Cancelling an event from the Day timeline and then picking another day during the 5-second Undo no longer drops the cancel or claims the event left the timeline.
- When Done, Plan time or Cancel on a Day row fails, the row now says why in red instead of silently losing its button.
- If Harbor gets no reply while deleting a reminder from the Day, it now says the reminder may or may not be deleted and to check, instead of saying nothing was deleted.
- Cancel on a Google task that mentions one of your people now asks to delete it from Google Tasks, not Reminders.
- Mark done now waits long enough for the service's verified completion instead of reporting an unknown result after 30 seconds.
- The setup window's thank-you heading greets you only by a name you actually saved, not one Harbor guessed from your Mac account.
- A to-do you ticked off or added to Day comes back unticked when a new or reworded request arrives in the same conversation.
- Your lists stay on the Brief when it shows your emails only because nothing else is ready.
- When a reply goes out but its calendar hold can't be added, the card now says so instead of saying Done.
- After a restart, a reply that may already have gone out no longer looks like a fresh draft with a Send button; it says where to check instead.
- On a Mac set to a 24-hour clock, working and quiet hours, Brief update times and school due times now show as 09:00 and 23:59, like Day.
- Writing or sending a reply from an email card in the Brief now keeps the notch open until you finish, instead of it tucking away mid-reply.
- Study's hover hints now name the shortcut Study actually has, which depends on the tabs you chose, instead of always saying Command-5.
- School due times, Study's due list and the About you summary now follow your Mac's 24-hour clock, and Day no longer shows a new request from the same person as already added to your Day.
- A reply that went out without its calendar hold now shows a warning mark instead of a success checkmark.
- When Harbor's service is too slow to reply to an Allow or Deny, Ask never says "nothing was done" for an action that may have run, even if you answer the card again after it comes back; it says nothing was done only when Harbor can be sure, such as when the answer never reached the service.
- A text sent from a draft card now updates its own line in Ask's transcript even when Send was tapped before the reply finished and a new question cleared the card.
- Slack replies and edits are no longer missed when a newer message arrives before Harbor's next full check.
- Slack no longer stays stuck on syncing when one picked chat was left or deleted; the other chats show up and Settings says which chats can't be read.
- With live Slack, one slow or failed history request no longer makes all of Slack unreadable for hours.
- Picking more than 25 Discord channels (for example with All) now fetches recent history for every one of them.
- Auto-add from chats now acts only on direct messages and Slack messages that @mention you, matching what the setting says.
- Deleting or adding a line in a note no longer makes a different Notes to-do show as checked off.
- A reminder such as "tomorrow at 9am to review the show at 10 tonight" is now set for the day and time you asked for, not for the time in its title.
- One email with an unusual character-set label no longer stops Harbor from reading the other Gmail messages in that account.
- When a Google sign-in expires, the Brief and Day stop showing that account's old Google Tasks as current, and the Day says they are withheld until you reconnect.
- "Remind me on December 15 at 10 at night" now sets the reminder for 10 PM that day, not 10 AM.
- An email you cleared from Needs you or removed from the Day no longer comes back after newer mail pushes it out of Mail's recent messages.
- On a slow connection, Gmail message bodies already downloaded are kept when a sync times out, so the sync finishes instead of starting over every minute.
- Settings and Ask no longer say Google timed out right after fresh Gmail headers arrived just because reading folders or junk ran long.
- Choosing only a Coding or General model in Settings no longer points Harbor's other roles at a model that isn't installed.
- Disconnecting the cloud while it handles everything now returns Harbor to local models, and Settings no longer gets stuck saying it can't confirm cloud settings.
- Test & Save on the Cloud page works again after turning off all-cloud mode, without lowering the context window by hand.
- On an 8 GB Mac that has both the older Gemma and Gemma 4 E2B, Harbor now uses E2B, which fits in memory.
- Harbor now asks before saving a screenshot over a startup file or its own settings, and refuses to save one into protected places such as ~/.ssh or the Keychains folder.
- On Linux, Harbor no longer writes login or session startup files (autostart entries, systemd user units, X session scripts) without asking.
- Harbor now asks before a shell command reads a key or edits a startup file through a wildcard such as ~/.s?h, or reads ~/.claude.json or git's saved credentials.
- Shell commands can no longer quietly rewrite or remove the encrypted vault's record or image; Harbor asks first, and its shell guard blocks the write.
- A PGP secret key pasted into Harbor is now hidden before it is stored or sent to a model, like other private keys.
- Canvas date lines that start with a status such as Late, Missing, Overdue or Locked until keep setting the assignment's due date again.
- Adding a study block to your calendar again after undoing it now creates the event again, instead of saying it was added when nothing was.
- When two courses each have a study block with the same title, adding the second one now puts it on your calendar instead of only saying it did.
- Excused work, letter grades and Incomplete marks on a Canvas grades page no longer show up in Study as extra assignments named EX, A- or Incomplete.
- A slide deck or PDF added through Find materials that cannot be read now says why, such as being over 14 MB, instead of a general error.
- Clearing old reminders no longer deletes past Calendar events or stops partway at a meeting you were invited to.
- 'Friday night at 1am' and 'tonight at 1am' now mean the early morning after that night, not a day early or a time already past.
- Store, podcast and subscription mail whose subject says "Final notice", "past due", "jury duty" or "reservation changed" no longer shows as a critical alert.
- Asking for your to-do list now finds a note titled 'To-Do', 'To Do' or 'Todo'.
- Notes and memory searches for a word starting with a dotted capital I, such as 'İstanbul', find the matching note again.
- Spreadsheets Harbor makes save text that starts with '=' as plain text, so an email subject can't become a live formula or a link.
- Asking the time in India, California, the UK, PST or 'Paris, France' now gets an answer instead of 'I don't know a place'.
- Copy from my Mac now shows Getting ready with a Cancel button right away, and a second tap can no longer start a second download.
- If Hugging Face is briefly busy during a model download, Harbor now tries again and keeps what it already downloaded instead of starting over.
- Copy from my Mac now waits for Wi-Fi instead of using cellular data, a personal hotspot or Low Data Mode.
- After you unpair or pair again, a connection check that was still running no longer changes the Mac status.
- Settings keeps showing your iPhone model as ready after a download or copy fails.
- Switching iPhone models or a low-memory warning right after stopping a reply now frees the old model's memory instead of keeping it loaded.
- Closing a Brief reply whose send Mail didn't confirm no longer lets you draft and send the same reply again by mistake.
- Cancel and Move now work on a calendar event that has no title.
- Moving a pinned Day task later the same day, after its first time has passed, now puts the new time on your calendar.
- A prompt longer than 8,000 characters now gets a clear 'too long for Ideate' message, Ask answers it instead of looping, and the Ideate tab keeps the text you pasted.
- A creative follow-up in Ask that refers to the conversation, such as 'brainstorm replies to that', now stays in Ask, which can see what 'that' means.
- On the Emails board, an email that names a deadline, or whose to-do is due soon, now shows under Act now or This week instead of Whenever.
- A Day block whose calendar event Harbor moved earlier is written again when you move it later after that earlier time has passed.
- Tapping Add to calendar again after you fix Calendar access now adds the event instead of repeating the old error.
- A Brief card's Add to calendar, or an automatic add, that failed before anything was written now works when it is tried again.
- When two messages mention the same event or deadline, Harbor now adds it to Calendar or Reminders once instead of twice.
- A date in mail sent to a whole list, such as 'the next newsletter is due Friday', is something to read again instead of a possible to-do.
- Class mail that mentions a date such as 'May 12', or a word such as 'the passing mark', is no longer treated as naming a user called May or Mark.
- Rolling back a Mac mini over SSH works again instead of always failing before the rollback starts.
- Saying things like "don't you dare send this to mom", "I don't want to send this to Sam", "didn't you send that to Sam?" or "do you think I should send this?" no longer makes Harbor prepare its earlier answer as a message to send.
- In "send this to Sam and text Robin I'm late", Robin's message is now the line you dictated, not Harbor's earlier answer.
- After Harbor shows a draft card, "ok send that" no longer offers to send Harbor's own note about the draft.
- In a build with WhatsApp turned on, "Send this to the family WhatsApp group" now sends Harbor's earlier answer instead of a line the model made up.
- In a long chat, finishing one task no longer makes Harbor forget a similar task that is still open.
- Asking "What is the address?" right after a calendar answer now lets Harbor look the event up again instead of guessing.
- A thinking model in LM Studio or Ollama can now be connected for Reasoning; before, its connection test always failed.
- When the bot suggests a meeting time for a day after tomorrow, saying its suggested phrase back now asks for that meeting.
- Someone allowed to ask once now hears whether their meeting was accepted or declined, even if you answer after their day ended.
- After you remove someone from People, they show up again for you to allow the next time they ask, as the card says.
- Asking whether the owner is free for "a lunch meeting at 1pm" now gets an answer about 1:00 PM instead of noon.
- If moving a meeting fails, the person who asked is told the move failed (not a cancel), and you now get a notification.
- In People, someone you allowed once no longer shows as "Allowed once today" after that day; it says "Was allowed once".
- A time written like "07:30" is now read as the morning, not 7:30 in the evening.
- When one question reads several sources at once, Harbor keeps its note about what it already sent, so it does not send it again.
- When a calendar or reminders check finds nothing, Harbor now says so and still checks your other sources, instead of asking again or reporting a failure.
- If you decline a text, or its delivery can't be confirmed, Harbor still tells you about the reminder or other change it already made in the same request.
- When you send a text whose words mention one of Harbor's settings, Harbor now confirms the text was sent instead of answering as if you asked about the setting.
- Asking Harbor to reply to someone and say something now writes the reply instead of explaining Harbor's automatic-reply setting.
- When Harbor reads you a message that was sent earlier, it now reports it instead of wrongly saying nothing was sent.
- Questions about whether your own account or app does something automatically now get a real answer instead of Harbor's 'what I do on my own' report.
- Caught for you now keeps showing a reminder Harbor added, with its Undo, even when the same text also has a Calendar preview.
- Behaviour interpretation no longer silently gives up when the local model wraps its answer in a code block or a line of text.
- Review & add for a plan due today no longer flickers or fails with 'time changed' between refreshes.
- On a daylight-saving day the Day tab's week row now draws events at their real times instead of an hour early or late.
- The Brief's MAIL and TEXTS lines no longer keep describing older mail or texts for hours after new ones arrive.
- In View-only mode, the Day tab's Cancel event and Delete old reminder buttons no longer change Calendar or Reminders, and they say why.
- A message you forward as an attachment is no longer read as your own words, so its news is not saved as facts about you.
- Deleted mail, junk and drafts stay out of mail searches and attachment lists even when the account names those folders in another language.
- Emails whose Message-ID has capital letters now show their attachments in email lists.
- Attachments on mail that arrived after Harbor started are now found on your Mac instead of being reported as not downloaded.
- Asking Harbor for "no detailed answers" or "no blunt answers" from now on no longer saves the opposite style, and "stop being so direct, be gentle" now saves gentle.
- Complaining about Harbor's short answers in two sentences, like "You always give short answers. I hate it.", no longer saves short answers as your preference.
- After a long time offline, or on first setup, the Air node now reads all new mail and texts, including the older ones that went past its per-pass limit.
- On the Air, a to-do with no date that comes back every week, like submitting a timesheet, now becomes a Reminder every week.
- Email times on the Air node are now correct in every time zone, and travelling no longer makes the same emails get summarized twice.
- To-dos the Air node's model writes with bold, bullets or numbering now become Reminders, and summaries no longer show raw TODO lines.
- On a busy day the Air node now catches up on up to three times as many texts and emails per run, so summaries stay current.
- Web links with parameters such as §ion= or ¤t= are now fetched and listed exactly as written instead of being garbled.
- Research no longer throws away every source when the question starts with words like "Does", "Is" or "The" before a name.
- Research source domain lists now work when you type www., https:// or a path, so allowed sites are searched and blocked sites stay out.
- Blocking a domain while research is running now stops pages already found on that domain from being read and cited.
- The live evidence count during research now matches the evidence actually saved.
- Saying 'Reply to Dana: don't send right away' or 'don't send a response yet' now holds the reply instead of sending it.
- Asking Harbor to text your number to someone whose name you typed in lowercase, like 'text my number to dana', now goes to that person instead of to you.
- Adding a number to "Sam Lee" now works when you also have a "Sam Leeds"; Harbor no longer asks which one forever.
- Timers written as '1 and 1/2 hours' or '1-1/2 hours' are now set for an hour and a half. Harbor now asks about lengths it can't read, like '1 hour and 1/2' or '1/3 of an hour', instead of guessing.
- "Nearest coffee" now lists the closest places instead of a scattering from across the city.
- "How long is the drive from home" now asks for your address instead of timing a drive from a town called Home.
- A list note keeps "mac and cheese" as one bullet instead of splitting it in two.
- "What's new in Harbor" now lists changes and known issues, not install requirements.
- Restaurant lists, bullets, table cells and sentences that use $$ as a price level now show as written instead of turning into a formula, and back-to-back formulas render again.
- If a reply in the Harbor window drops before anything arrives, what you typed meanwhile stays in the box and the unanswered message stays in the chat.
- Reopening setup now shows your latest About you answers, and Continue no longer sends back the old ones.
- Study now lists an all-day assignment as Missing from the day after it was due, instead of Due today.
- Removing a Study key now also removes a copy saved before the app was renamed, so the old key no longer comes back.
- Forget what Harbor learned from mail now says what it could not erase instead of always saying Forgotten.
- The GPU limits note now points to Save power in Models, where the switch is.
- Unpicking a chat or disconnecting an app while it syncs no longer leaves that chat's messages saved.
- The Chrome capture panel no longer says 'Capture unavailable' after a capture that already went through.
- Secrets removed from a page title are now counted in the capture's redaction coverage.
- Course titles like 'Basic Statistics' and course codes like 'Course code: BIO-2210-F24' are no longer blanked out as secrets in captured pages.
- The phone gateway now keeps its paired-device list in Harbor's own home folder, next to its link key, so a scratch or test home no longer writes into the real one.
- Starting a second phone gateway by mistake no longer breaks the first one's connection to Harbor.
- A slow model load that the Brief gives up on no longer stops Save memory's hourly windows and the idle unloader for the rest of the session.
- A long document is no longer read in fewer parts just because the model was busy with something else when reading started.
- A flyer for an evening event that ends after midnight now becomes a calendar event of its real length, not one hour.
- A video clip whose sound can't be transcribed is now answered from its frames, with a note that the sound was not used, instead of failing.
- Settings' Text me test no longer says a text was sent when Messages never confirmed it.
- If Messages reports a meeting's first reminder text as Not Delivered, the later 10-minute text is still sent.
- The Save memory help no longer states a fixed 5.5 GB model size that was wrong on 8 GB Macs.
- The Linked accounts help text now tells you to connect Google inboxes under Google accounts in Settings ▸ Privacy.
- If Harbor refuses the number you typed while turning on Text me, the switch stays on and fixing the number and pressing Save turns it on.
- After an unconfirmed Text me save, turning Text me off no longer leaves the switch drawn on.
- When a paired Mac's result arrives while Ask is answering, the answer now scrolls into view instead of landing below the result.
- Google task rows on Day no longer offer Open Reminders, and Done's tooltip says Google Tasks.
- Disconnect & erase now says when the Google Tasks copy or another local copy could not be erased.
- The Ask shortcut recorder no longer accepts Option or Control alone with Delete, arrow, Tab, Return, Home, End or Page keys.
- A skill tool that fails with an ordinary file or network error (such as file exists or connection reset) is no longer reported as blocked by the sandbox.
- A text conversation with someone named like a Brief section (Maile, Today, Inbox) no longer splits the Messages summary or shows up under Mail.
- The Day's week row asks again on the next opening after a timeout or server error, instead of staying empty until the week changes.
- Tapping Move it or Keep it on an hours offer no longer lets the same offer pop back when a check was already running.
- While the Mac is offline, mail read from Mail's saved index is no longer presented as freshly fetched.
- With Mail closed, mail from an account you turned off in Mail no longer comes back into the Brief and Ask.
- The research header's "N read" count no longer drops to zero after a job finishes or when a saved job is reopened.
- If Harbor refuses a model folder you typed, the path stays in the box so you can fix a typo instead of retyping it.
- The notch no longer says a download stopped while your Mac slept when you stopped it yourself or it failed for another reason.
- The notch on the Study tab closes normally again when a Find materials result is no longer showing.
- The course Syllabus found by Find materials can now be added instead of showing as Couldn't read.
- Remove school data, Remove source and Delete can no longer be confirmed while Study is busy and then silently do nothing.
- Trying a meeting booking again after Harbor couldn't confirm the first try no longer adds the same meeting to your calendar twice.
- A reminder set for a date "at midnight" now goes off at the start of that date instead of a day late.
- Saying "next Monday" on a Monday now sets the reminder for the following week instead of that morning.
- A reminder for a day Harbor can't work out yet, like "next week", "in two weeks" or "on Thanksgiving", now asks you when instead of going off today or tomorrow.
- Reminders like "at 10pm on Friday" or "tomorrow 7pm" now keep the time you said instead of 9am.
- Harbor now asks every time before it stops programs with pkill, even if you chose Always allow for pkill before.
- A timer for "1/2 hour", "1 1/2 hours" or "1 & 1/2 hours" now runs that long, and a length Harbor can't read whole, like "1 hour 30", makes it ask instead of guessing.
- Saying "tonight at 2" just after midnight now sets the 2 AM coming up, not the next night's.
- When Harbor doesn't save a memory, it now tells you to start with "Remember" and the exact words, instead of asking a question it couldn't act on.
- Harbor now saves requests like "Remember that my chem test is on Friday", but still refuses a fact framed as a test, an example or a story.
- Asking for unread email from someone now lists their older unread emails even when their newest one was already read.
- The Brief no longer lists the same email twice when Mail's index stands in for a partial mail read.
- Class or group mail that says things like "Will anybody's parents be joining?" no longer counts as naming a user called Will, while "Will everyone'll be there?" still does.
- When two people email under the same subject and some of the older mail ages out, a dismissed card or cleared row from either person stays dismissed.
- "Add to Calendar?" cards no longer vanish from the Brief when you start a question while it is being rebuilt.
- A reply you send while Harbor is updating the Brief no longer brings that conversation back under Needs attention.
- A to-do you already answered from another device now shows "you replied <day>" on the Brief and Day rows.
- Telling Harbor not to check your Slack or Discord (or WhatsApp, in a build with it turned on) now keeps it from reading those chats.
- Asking what someone said, without naming an app, now also checks your picked Slack and Discord chats (and WhatsApp chats, in a build with WhatsApp turned on), and no longer searches the web for a coworker you only know from chat.
- Harbor no longer refuses to send a message when the words you dictate start with something like "I don't text while driving".
- When a chat app can't be read, a search across your chats no longer says nothing was found in it.
- Asking "who'd you send that to?" no longer brings up a second send card with Harbor's earlier answer.
- When Harbor suggests a message such as "Here's a text for Robin:" and you say "send that to Robin", the card no longer starts with Harbor's own lead line.
- Sending Harbor's answer with "towards Robin", "tommorow" or "pleaseee" works again.
- A reply to Harbor's question about what to include is no longer taken as the person to send to.
- In a long chat with long messages, Harbor's recall of earlier turns now keeps your latest correction rather than dropping it for an older value.
- After you act on a Brief card, its question about acting on its own next time, or its warning that the calendar hold failed, now stays on the card instead of vanishing a second later.
- Formulas written in words between double dollars, such as 'Total $$ price + tax $$', show as math again, while price levels like $$ and $$$ stay as written.
- Opening the setup window again now shows your current About you answers instead of the ones it loaded the first time.
- A scheduled text that Messages has not confirmed as sent is now reported as handed to Messages, with a reminder to check before sending it again, instead of as sent.
- Try again and spoken questions no longer throw away a file that is still being read; the words wait in the box until it is attached.
- Answers to spoken questions asked with a picture, file or Look capture are now read aloud, like other spoken questions.
- To-dos you already added to your Day stay marked as added after Harbor restarts, and adding one again no longer puts a second copy on your Day.
- In a build with WhatsApp turned on, when Harbor can't read WhatsApp's message store, it no longer opens WhatsApp and presses Send. It says nothing was sent, instead of sending and then saying it was only handed over.
- A direct writing request that the model refused with a short 'Sorry, I can't do it' or 'I need your job title' is rewritten again instead of shown as the answer.
- A reply that says Harbor booked a meeting and also forwarded or emailed something no longer slips through when nothing was actually sent.
- Asking what someone emailed or texted you "Friday evening" now looks at the Friday that passed, not next Friday.
- A tool call the model typed into its answer, such as get_weather("Paris"), is removed again instead of showing in the reply.
- When a cloud model's context window is too small, Harbor now points to its Context window in the cloud model settings instead of oMLX, and on Linux it no longer mentions oMLX.
- When Harbor checks two people or two searches and one finds nothing, its fallback answer now still says so.
- Moving an undated reminder to today now just asks what time to use, instead of saying the change failed.
- After the first model download finishes, Harbor keeps the new chat model loaded and Save memory manages it, instead of it unloading every few idle minutes.
- Saving a knowledge note or style example that reads like a style rule no longer changes how long or how formatted Harbor's answers are.
- A text draft addressed to yourself can now be sent from its draft card.
- The research plan editor stops at six questions and points out a question that is too long, instead of the service quietly dropping or replacing your questions.
- A Daily Summary that was still being put together when you used Disconnect & erase is no longer saved afterwards.
- The Brief's Keeping in mind section no longer describes days-old email as today's mail.
- Asking "did Sam get the email?" while an earlier send is unconfirmed now gets the notice that its outcome isn't known yet.
- When you agreed only to Harbor adding events on its own, its privacy and 'what can you do' answers no longer claim it also adds reply reminders or holds time on your Day.
- When a cloud model answers everything, Harbor's how-to now says Mail suggestions send each email to that cloud model and read 200 days back, instead of claiming 90 days on this Mac.
- A Google task you changed on another device can now be marked done, edited or deleted from Harbor on the next try, instead of failing until the next background read.
- Asking about reminders often while Google is slow no longer keeps Harbor's copy of your Google Tasks from refreshing in the background.
- Asking when you're free no longer treats a day with only a contact's birthday, or a holiday, as fully booked, and the free-tomorrow suggestion shows on those days too.
- The calculator gives the real cube root of a negative number, for example -3 for the cube root of -27, instead of a complex number.
- The calculator now does remainders such as '17 % 5' or '17 mod 5' instead of saying it can't read them.
- Asking Harbor to maximize a window now fills the screen instead of sending the window into full screen.
- Opening an earlier idea, tapping a follow-up chip or handing a prompt over from Ask no longer changes the mode Ideate starts in.
- After finishing an idea, New idea now lists it under Recent straight away.
- After Reset Harbor, the first run registers the default Ask shortcut instead of holding the old custom key.
- A cloud provider you already agreed to send work to is no longer asked about again after a restart when the OpenAI-compatible and OpenAI choices are mixed up.
- Harbor still asks at launch about cloud-sent work that never had your yes, even if you opened Settings first.
- Brainstorms such as 'ways to cut costs and save money' or 'ideas for a cafe and book shop' now go to Ideate instead of staying in Ask.
- A Discord thread that was archived and then becomes active again can be replied to again without refreshing the chat list or restarting.
- Undo after removing a grouped review of messages or notes now says messages or notes, not emails.
- Running 15 minutes late no longer fails with an error in the last 15 minutes of the day.
- A reply sent from the Harbor window no longer hides turns you added to the same chat in the notch.
- Time Harbor holds on its own under Let Harbor act for me now stays in Harbor and is no longer written to your calendar.
- The README no longer claims every action is in the audit log, and says Text me texts and calendar-sync writes are not.
- Settings now says that a promotion naming a bill, renewal or appointment is still read, instead of saying promotions are never read.
- A store's "Final notice" sale, a podcast's "jury duty" episode or a subscription's "past due" reminder no longer sends an urgent notification.
- If the model is unloaded while the Brief is being built, the reply drafts you already had stay, and Harbor drafts the missing ones at the next build instead of showing a stock reply for hours.
- After Harbor only reads one of your chats, it no longer treats a vague follow-up as permission to send a chat message.
- Quitting Harbor during a morning brief or habit run now stops that run cleanly instead of leaving it to fail on the way out.
- Asking for a reminder "tonight" late in the evening no longer sets a reminder for a time that has already passed.
- Reminders like "take my pills in the morning" get a clean title, and repeating ones like "every night at 10pm" are no longer saved as a single reminder with "every" in the title.
- Ask replies no longer show a stray space before a full stop or comma where a hidden tool call was removed.
- A reminder such as "remind me tomorrow at 8 to turn off Wi-Fi" is now set instead of being refused as a request to change Harbor's own settings.
- When you ask Harbor how to open Ask, it now says Option-Space is the default and that you can pick another shortcut in Settings › General.
- Harbor's voice instructions now match the shortcut you chose rather than always naming Option-Shift-Space.
- Asking Harbor to remember a part you play in a story, such as "in our story I am a pilot", no longer saves it as a fact about you.
- Saying "cancel the pasta timer" now stops a timer named "pasta" instead of saying no timer matches.
- A daily alarm set between 2 and 3 AM goes back to its own time the day after the clocks spring forward, instead of staying an hour late.
- The Brief no longer treats Trash, Spam, Drafts or Sent as your own folders when the account names them in another language, such as Papierkorb or Spamverdacht.
- When Done or Add to Day fails on an email or text to-do in the Brief, the card now says why.
- Two different emails with the same to-do title, such as a timesheet asked for two weeks running, both show in the Brief.
- Opening another chat or Ask about this now starts at its latest reply instead of the previous chat's scroll position.
- Opening Permissions… or Change Setup… after setup no longer sends a "Harbor is ready" notice.
- Checking off a second task in Day's Still to fit while another change saves no longer shows a false "That didn't save."
- Version ranges such as react@^18 and ^1.x in answers no longer turn into superscripts.
- Reopening a chat no longer shows a question that was sent with a picture, capture, clip or document twice.
- A saved chat note that starts with a number, such as 3.5% interest rate or 9.30 call, no longer loses its first digits.
- Notes saved after a one-line section heading in a long chat's summary stay in their own section instead of being deleted or moved to Open threads.
- A reworded second email to the same contact name in one request is now refused instead of asking you to approve it again.
- A dry run in test mode no longer shows a real calendar approval card when a request has two or more calendar changes.
- If Harbor can't be reached when you flip the Record what I use switch, the switch goes back and says so.
- After a second download of the same model, setup waits its full 30 seconds before saying it can't find the model's files.
- After Start over on Calendar or Reminders, the row shows Allow again instead of Allowed.
- Setup and fix-it messages now point to Review next to Mac permissions in Settings > Privacy, which is a control that exists.
- The Daily Summary no longer freezes Harbor's other work while it builds.
- The idle timer no longer unloads a model on oMLX.app out from under a request that starts at that moment.
- A note an older Harbor filed under Closed threads is no longer lost the next time a long chat is summarized.
- A Mail draft or an unproven old task no longer lets Harbor's later 'I sent that earlier' claim pass as true.
- Harbor's answers about the voice shortcut now say that a custom Ask shortcut that already uses Shift has no voice key.
- Ask no longer says Disconnect & erase removes everything Harbor derived from your Google account; it says chats, memory facts and logs stay.
- Cancelling a Look or running a command no longer leaves a stuck "Reading clip…" chip on an empty box.
- Tapping Ask about on a second item now replaces the first item's untouched quote instead of stacking both, while a question you typed is still kept.
- A text Messages shows as Not Delivered no longer offers Send or Try again on its card.
- Opening Reply on Ready's first page no longer gets hidden by a new card while the notch stays open.

### Removed
- **Skins and the water decal** are gone, and Settings › General no longer has a Look card. Harbor has one look again, the black and white it had before 0.1.9. A skin or decal you had chosen is ignored.

## [0.1.10] - 2026-12-04

See [docs/releases/0.1.10.md](docs/releases/0.1.10.md) for the release notes.

### Added
- **Text me** (Settings ▸ Brief): Harbor can text your own phone through Messages on this Mac, so a reminder reaches you away from the Mac. Choose what gets a text: your reminders when they're due, exams and assignments three hours before, meetings and events shortly before they start, and urgent mail and texts. Off until you turn it on and save your number or iMessage address; texts go only there, at most once per item and twelve a day, never late, and never while Harbor is View-only. "Send a test text" checks that your phone gets them.

### Changed
- **Ideate is now for creative work**: brainstorming, refining an idea, sketching out its rough shape and first drafts, in four modes (Brainstorm, Refine, Sketch, Write) with follow-ups that carry an idea from one to the next. It runs on Harbor's own model, the one Ask uses, so it no longer needs Inkling 2 Mini, extra memory or the GPU memory command, and it never runs commands or writes files. In Ask, "brainstorm …", "give me ideas for …" or "sketch out …" opens it; coding requests stay in Ask. The app no longer bundles Node or the coding agent. Projects from the old Ideate stay in their folder and are no longer listed. It works on every Mac Harbor does, 16 GB included, since it needs no model of its own.

## [0.1.9] - 2026-12-04

See [docs/releases/0.1.9.md](docs/releases/0.1.9.md) for the release notes.

### Added
- **Skins**: Settings › General › Look colours what is selected or switched on, the orb and raised cards. Classic is Harbor as it was; Daybreak, Tide and Dusk are new. The panel stays black and warnings keep their red and amber.
- **Decal**: optional faint water drifting across the whole panel, behind every tab and settings page, in the skin's colours. It moves slowly and stays still when your Mac reduces motion. Off until you switch it on.

### Changed
- **M1 to M4 Macs with 16 GB or more** are supported: time limits scale with the chip, meeting notes resume after a timeout, the engine handles older GPUs' thread limit, and wording and window sizes fit Macs without a notch and small screens.
- **Emails board**: Ready for you's Emails page shows every flagged email at once in Act now, This week and Whenever, with REPLY DRAFTED and HARBOR CAN DRAFT marks.
- **Announcements** sent to a crowd are never marked as needing a reply or drafted; one that asks you personally becomes a to-do.
- The notch redraws far less while an answer streams and while pages are hidden, so it no longer stutters.
- The notch waits 5 seconds instead of 2 before closing on its own after the pointer or focus leaves it.
- **Settings** all live in the notch now: the gear, ⌘, and the menu bar's Settings… open them there, in five sections: General, Brief, Models, Privacy and Advanced. Models holds the engine, cloud keys, local apps and the setup guide. Questions such as Disconnect & erase are asked in the row itself. The Harbor window no longer has a Settings section; its Settings row opens the notch's.
- **Long chats remember what was said early on.** Each request now brings along the few earlier exchanges of the same chat that match it, quoted exactly, so "what was my locker code?" a hundred exchanges later still finds it. The running summary of a long chat is kept as notes by section (about you, key details, done or decided, open threads); each update adds only what is new, so earlier notes are never rewritten away, and a number or name you gave that the notes missed is kept word for word. A chat with long replies is summarized before its older turns fall out of view.
- **Google Tasks** joins Apple Reminders as one to-do list: a connected Google account's open tasks show in Ask, the Day's to-dos, the Brief and Needs you, and Ask can add, complete, edit and delete them with the same reminder requests and confirmations. Settings ▸ Privacy has a Google Tasks switch and list choice per account; an account that signed in before shows "Reconnect to add Google Tasks".
- **Models has an Advanced page**: the folders the built-in engine finds models in (add, remove, show in Finder, or go back to the usual oMLX folders), sampling for replies on this Mac (temperature, top-p, top-k, or the model's own), and the GPU power limits on battery and in the background.

### Fixed
- "Send this to Sam" after an answer sends that answer, not a made-up line.
- Settings keeps showing the model saved for each kind of work when the engine isn't running, instead of a fallback.
- **Mail and texts that matter are no longer filtered out.** A text with a "Reply STOP" footer (bank, pharmacy, school, airline and delivery alerts) is kept when it says something important; plain questions, requests in group chats, and texts from unsaved numbers or Apple ID addresses reach the Brief; an unanswered text stays for a week instead of three days; a message Harbor can't read shows as a placeholder instead of vanishing.
- Mail from a real person is no longer dropped on one weak sign (a company address, a role mailbox such as info@ or billing@, a name containing "news"); fraud alerts, travel changes, patient-portal messages, legal and housing notices always get through; mail with no subject is listed; the Brief's mail also covers Google accounts that aren't in Mail and mail older than Mail's newest 50.
- Bills and deadlines in mail that Mail or Gmail files as Promotions or Forums are found; forwarded mail and overdue bills are kept; what Harbor held back or couldn't check is counted in the Brief ("N possible deadlines not shown") and can be opened.
- Unread mail from the last week that one of your Mail rules or Gmail filters moved out of the Inbox is considered for the Brief too (your own folders, never Trash or Sent), and its line says which folder it is in. Mail in Junk is considered only when it is from an address you have written to or saved as a contact.
- A critical account alert (a fraud or charge check, a new sign-in, a travel change, a legal or housing notice) gets one quiet notification that opens the Brief: once per item, held through quiet hours, at most three a day, and off when Mail suggestions is Off or Record only.
- When the model fails or gives an odd answer, the item stays in the Brief as a plain line instead of disappearing, and "no reply needed, but you should know" items are kept as FYI. Lists in the Brief no longer cut rows off: "+N more · Show all" opens the rest, and "Skipped N newsletters" opens what was skipped.
- Text drafts are prepared only in Harbor's own card: the unused code that typed a draft into Messages (and could send it on a line break, or type into another app) is removed. A reaction counts as your answer only when it is a like, love or emphasis on the latest message.
- A partly loaded Calendar after wake no longer removes events and their alert history; one failed read of Messages no longer blanks your texts; a failed Google Calendar merge keeps the Google events.
- Reset also removes the Study keys and keys saved under the app's old name. Password-protected notes are no longer read. Chrome history is read while Chrome is open.
- The "Harbor is working" dot pulses again; the header no longer cuts "Harbor" short at large text sizes; small buttons across the notch are easier to hit; time pickers follow your Mac's 12 or 24-hour setting.

### Security
- Reading a file under a hidden folder or `~/Library` now asks first, like the same read in Terminal, and key files (`.npmrc`, `.git-credentials`, shell history, Harbor's own databases) always ask.
- Attachments and documents are read in a sandbox with no network access. A model-written web page opens with scripts off. A phone that hasn't been used for 90 days must pair again.
- Publishing a release now stops unless its GitHub environment names reviewers, so a release can't go out without an approval.

## [0.1.8] - 2026-11-27

See [docs/releases/0.1.8.md](docs/releases/0.1.8.md) for the release notes.

### Changed
- **Setup** asks only for Calendar, Reminders, Mail & Notes, and Full Disk Access. Harbor asks for each of the others when a task first needs it: Messages at the first approved text, Contacts from a row in Brief once texts show numbers, and Notifications at the first alert. The microphone, Screen Recording and Accessibility were already asked at first use. Settings › Privacy still lists every permission.
- **Day**'s row of days starts on today: today is the first card, followed by the next six days.

## [0.1.7] - 2026-11-19

See [docs/releases/0.1.7.md](docs/releases/0.1.7.md) for the release notes.

### Changed
- **Tab switches** from a short tab to a tall or wide one are one glide: the window grows before the panel. The two-column button slides the panel, and with Reduce Motion on it cuts straight to the final size.
- **Setup** shows a permission as granted right away; a slower, older check can no longer overwrite a newer answer. Screen Recording and Full Disk Access can still need Harbor to reopen.
- **Day** switches days in one fade: the row of days sits at the top and stays put, the day you leave stays faded until the next is ready, and the panel resizes once.
- **The notch** fits the camera housing on every notched Mac: a body just inside it, with top corners that curve out into the menu bar.
- **Alarms** accept "7 a.m.", "at 6pm", "noon" and "midnight".

### Fixed
- Cancelling in Ask removes the exact event or reminder from Calendar or Reminders (one occurrence of a repeating event), says "Cancelled" only after reading back that it is gone, and the approval card names the item, its date and time, and its calendar or list. Marking a reminder done completes it. Harbor says plainly when it cannot: someone else's invitation, read-only or subscribed calendars, a whole repeating series. Day shows Cancel next to a reminder's Plan time; it asks once in the row, then deletes that exact reminder in Reminders.
- A text Messages gives no delivery evidence for is reported as handed to Messages, not "Sent"; no second copy after Messages reports an error having already queued it; a blocked or declined send gives a short reason.
- A setting, clipboard or screenshot action that was refused is no longer reported as done.

### Security
- Only the Harbor app can talk to Harbor's background service (a new key each launch). No compiled-code cache is kept in a user-writable folder (start is about a second slower). "Run in Terminal" asks on a card inside the panel that shows the whole script; nothing runs until the second press. The tool-server settings file is refused if it is a link or writable by others.
- For developers: the phone gateway and scripts that call the running app's service are refused by the new key.

## [0.1.6] - 2026-11-15

See [docs/releases/0.1.6.md](docs/releases/0.1.6.md) for the release notes.

### Changed
- **Brief.** The first zone (the left half when wide) is "Ready for you": the drafted reply, a row for each thing Harbor prepared or found, and what it added for you, with Undo. The second zone is your lists.
- **Assignments due today or tomorrow** lead the Brief, each with its study guide and a link to its page.
- **Day.** A seven-day row, a "Next up" card and "Later today", from a new read-only week summary.

### Fixed
- Texts go out on the line the conversation already uses; a failed text no longer blocks the chat; an email to an address you typed reaches the approval card; reminders with a time and a title are created as asked.
- Keys saved before the app was renamed are copied on first use, behind macOS's own prompt, and Ask says "Reconnect your cloud AI key" when one is missing.
- The Day says when it cannot read your calendar instead of saying nothing is planned.

## [0.1.5] - 2026-11-14

See [docs/releases/0.1.5.md](docs/releases/0.1.5.md) for the release notes.

### Added
- **Two-zone Brief.** What Harbor has ready and what is on your plate, with "Found in your mail" in the right half of the two-column Brief.
- **Two-column Day.** One two-column setting for Brief and Day; Old reminders closes the left half, Still to fit and School this week fill the right.
- **Find closes the tabs it opened,** behind macOS's own permission to control the browser; a refusal, failure or timeout leaves them open and says so.
- **Class notes in Ask** also search the slides added in Study.

### Changed
- **Tab switches to and from the wide Brief and wide Day** are one motion.
- **Find** checks every redirect against the never-open rules, keeps course and assignment addresses on the page's own site, refuses form, poll, payment and meeting sites, and stops at once when asked.

### Fixed
- Unnamed group rows ("in a group of 3"), the Brief's calendar line, repeated to-do quotes, course codes in to-do titles, the Day summary count, a cut-off Still-to-fit reason, and study-block Undo and deletion seen from Calendar.

## [0.1.0] - 2026-11-14

First public release. See [docs/releases/0.1.0.md](docs/releases/0.1.0.md) for the release notes.

### Added
- **Ask.** Chat with tools over mail, messages, calendar, reminders, notes and the web; drafts, events, reminders and opening apps, with risky actions waiting for approval; voice; Smart Search (Command-Shift-F); answers about course slides cite the deck and page.
- **Brief.** A summary of what needs you, refreshed a few times a day, as cards you can act on or dismiss; a school row; "Ready for tomorrow" for a quiz or exam with matching slides; weak spots; a school item never shows twice across Brief and Day; an optional "Let Harbor act for me" switch, off until you say yes, with an Undo on each action.
- **Day.** A time-ordered agenda with school deadlines, suggested study blocks, the slides that cover each deadline and a "Review (15 min)" item; "Add to calendar" books a study block in your calendar, and Undo removes it again.
- **Study.** Courses and assignments read from open Canvas pages, read-only, with duplicate course rows merged; Google Drive Docs, Slides and PDFs as sources; study guides, practice quizzes, short lessons and flash cards written by a cloud model with a key used for Study only; slides and PDFs read page by page on the Gemini API, with reading and failed states and Try again.
- **Find course materials.** Harbor opens only a course's own Pages, Discussions and section list pages in your signed-in browser, read-only, up to 100 pages a run with a pause between opens. It never opens tests, quizzes, surveys, graded or proctored work, submission or attempt pages, payments, meetings or outside tools, and lists each refused item with the reason. The Study model decides link by link which outside links and public PDFs are safe to read, fetched without cookies or sign-in; nothing is added until you tick it. Lecture recordings are listed as links and never opened, and the panel stays open while a walk runs.
- **Gemini and Google.** The Gemini API as a cloud provider; a "Gemini handles everything" switch in Settings > Advanced that also sends pictures and voice to Gemini; response schemas for Study material; whole-course guides with long context; read-only Gmail, Calendar and Drive through Google sign-in.

### Fixed
- **Study's Coming up list no longer flashes when a row expands.**

[Unreleased]: https://github.com/adjad/Harbor/compare/v0.2.5...HEAD
[0.2.5]: https://github.com/adjad/Harbor/compare/v0.2.4...v0.2.5
[0.2.4]: https://github.com/adjad/Harbor/compare/v0.2.3...v0.2.4
[0.2.3]: https://github.com/adjad/Harbor/compare/v0.2.2...v0.2.3
[0.2.2]: https://github.com/adjad/Harbor/compare/v0.2.1...v0.2.2
[0.2.1]: https://github.com/adjad/Harbor/compare/v0.1.10...v0.2.1
[0.1.10]: https://github.com/adjad/Harbor/compare/v0.1.9...v0.1.10
[0.1.9]: https://github.com/adjad/Harbor/compare/v0.1.8...v0.1.9
[0.1.8]: https://github.com/adjad/Harbor/compare/v0.1.7...v0.1.8
[0.1.7]: https://github.com/adjad/Harbor/compare/v0.1.6...v0.1.7
[0.1.6]: https://github.com/adjad/Harbor/compare/v0.1.5...v0.1.6
[0.1.5]: https://github.com/adjad/Harbor/compare/v0.1.0...v0.1.5
[0.1.0]: https://github.com/adjad/Harbor/releases/tag/v0.1.0
