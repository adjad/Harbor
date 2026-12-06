# Changelog

All notable changes to Harbor are documented here.

## [Unreleased]

### Added
- **Settings › Apps**, Slack and Discord as connected apps used the way Messages is (WhatsApp too, but only in a build made with `--with-whatsapp`; see Changed): each app's status, its tokens (typed in the notch and kept only in your Keychain), Full Disk Access for WhatsApp in such a build, a picker for the chats Harbor may read (none until you pick; turning one off erases what Harbor kept from it), and Disconnect & erase. Ask gains `view_chats` and `send_chat`, which appear only once an app is connected, and every send is shown on a card and waits for your yes. Slack posts as you with your own user token and Discord through a bot you create; in a build with WhatsApp, it is read from the app's own store on this Mac and sent through the app. "People can ask Harbor" lets people you allow on Slack and Discord ask a bot when you are free; it answers in fixed sentences and keeps a record on this Mac of who asked. See [docs/platforms.md](docs/platforms.md).
- **8 GB Macs**: Harbor now runs on Macs with 8 GB of memory. Setup offers Gemma 4 E2B there (a 3.9 GB download), the smaller sibling of Harbor's usual model, with the same settings and a 16k-token context window; replies are quicker but less accurate on harder requests, and it is marked not validated until it has been through Harbor's tool test. On 16 GB and up it is listed as a lighter choice, and Gemma Harbor stays the recommendation.
- **Gemma 4 E2B on iPhone**: the iPhone app can run Gemma 4 E2B on the phone itself, so iPhones with 8 GB of memory (iPhone 15 Pro and later) can chat with no Mac nearby. Download it in Settings straight from Hugging Face (3.8 GB, every file checked) or copy it from your Mac as before. Ling stays available on 12 GB iPhones.
- **Harbor for Linux**, a minimum build: Harbor's service with a local model on the CPU, asked from a terminal or a small window. See [linux/README.md](linux/README.md).
- **Privacy policy, terms and third-party notices**: [PRIVACY.md](PRIVACY.md), [TERMS.md](TERMS.md) and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md), plus a NOTICE file, [SUPPORT.md](SUPPORT.md) and a code of conduct. Records of where Harbor stands under the EU AI Act and export rules are in [docs/ai-act.md](docs/ai-act.md) and [docs/export-compliance.md](docs/export-compliance.md).
- **Mail Harbor drafts says so.** Mail Harbor's model wrote now ends with "Drafted with Harbor, an AI assistant." after a blank line: Ask's sends, replies and drafts, a note Harbor writes above a mail it forwards (never the forwarded mail itself), the reply Harbor drafts in the Brief, and "Reply drafted" cards. It is never added to words you dictated in any of your messages in the conversation (four words or longer found word for word, or a shorter body that is the whole of what follows "saying", a colon or a quotation mark; text the app fills in from an email with "Ask about this" is not your words), to template replies, to texts or chat messages, or twice, and Harbor does not learn it as your writing style. On by default; turn it off in Settings › Advanced › Replies › Mark mail drafted by Harbor. You can also delete it in the Brief's reply box, on a "Reply drafted" card or in a Mail draft; the Ask approval card can't be edited. [PRIVACY.md](PRIVACY.md#mail-harbor-drafts) lists which mail gets the line and which does not.
- **`--with-whatsapp`** for `harbor-build preview` (and `all --allow-dirty` on an uncommitted tree) builds Harbor with WhatsApp. Every Mac bundle records the choice in Info.plist (`HarborWhatsAppEnabled`), `build-info.json` (`"whatsapp"`) and the backend's own `service/build_features.json`, which is the one the service reads, false unless the flag was given (a Linux package has no such file, so WhatsApp is off there); release commands refuse the flag (also with `--dry-run`, except for `all`) and any candidate that does not record WhatsApp as off. See [docs/platforms.md](docs/platforms.md#build-switch).
- **Google verification kit**: [docs/store/google-oauth-verification.md](docs/store/google-oauth-verification.md), what the owner needs to take the built-in Google sign-in through Google's verification, scope by scope.

### Changed
- **WhatsApp is left out of release builds.** The project could not show that Harbor's WhatsApp connection keeps within WhatsApp's Terms of Service, whose "Acceptable Use Of Our Services" section bars "auto-messaging", which pressing Return in WhatsApp to send for you most likely is (the project's reading, not legal advice). Every packaged build has it off unless built with `--with-whatsapp`. Without it, Harbor never reads WhatsApp's store or opens WhatsApp, names only Slack and Discord everywhere, in Ask on the model-led path (the local model, or a cloud model with parity routing) answers "WhatsApp isn't part of this build of Harbor." when asked to send on WhatsApp instead of sending through another app (other paths just do not offer WhatsApp, and any send still shows a card naming the real app), and on start erases the copy of WhatsApp chats an earlier build kept (nothing in WhatsApp itself is touched). Anyone who builds it in does so against that reading and at the risk of their own WhatsApp account.
- **Once a Google account is linked, "Learn from my use" keeps no content.** Harbor now stops keeping prompts and answers in the log on a Mac where a Google account has been linked (Limited Use: nothing Google sent is written to it), and keeps only a count line per exchange: its time, ids, the model, the engine ("local") and the names of the tools the answer called. This is for the whole Mac and every conversation, and it does not start again after disconnecting Google, deleting the log's history, or switching the log off and on, because what Harbor learned from Google (facts from mail, for example) stays in its memory and rides in later prompts. The pause applies whether the log is on or off; while the log is off no log line is written (the two small pause files can still be written, and older lines can still be blanked). Two small files with no content keep the pause, one in the log's folder and one outside it, so a restore or a deleted log folder does not lift it. It starts when Google is linked, when Harbor reads Google data, or when Harbor finds a sign that Google is or was linked (the Gmail sign-in file, a server in its MCP settings that runs the Google tools helper (`workspace-mcp`) other than Harbor's own entry as Harbor writes it, the helper's or Tasks' folder, or Gmail, Tasks or Calendar items stored). Harbor's own Google tools entry in Settings does not start it by itself, though the helper creates its folder when it starts, and that folder does; a server you added yourself does not start it unless it runs `workspace-mcp`, and the text "gcal:" in a web page does not. **Upgrading with the pause set blanks the content of the existing log:** the first time this version runs (at start, when Settings reads the log, or just before its first new line), every earlier request and answer in it becomes a count line, and everything else in it is deleted. Without it, no older line is changed at that time. While the pause is set, lines that another copy of Harbor without this rule (an older version sharing the same data folder) adds are blanked to count lines at the next start or when Settings is opened. A Mac that linked and fully erased Google before this version and left none of those signs is not paused. The log stays on by default, and the limits are in [PRIVACY.md](PRIVACY.md#learn-from-my-use).
- **Setup now says Learn from my use starts on**: that Harbor keeps a private log of your requests and what it looked up to answer them, which can include other people's mail and messages, on this Mac for 90 days, and where to turn it off (Settings › Advanced › Privacy and data). Setup also says Full access starts on and that Harbor is for people 18 and over (next two lines).
- **Setup now says Full access starts on**, what it lets Harbor do without asking, and where to turn it off (Settings › Privacy › What Harbor may do), next to the line about Learn from my use. Both stay on by default.
- **Harbor is for people 18 and over.** Setup's first screen and the Study key card say so, the terms gain a "Who can use Harbor" section, and setup no longer offers "High school" as an answer (a choice saved earlier still works).
- **Copyright holder** is now Adi Jain, in NOTICE, the docs and the Mac and iPhone apps' copyright line.

### Fixed
- Notarized releases no longer fail after stapling: the stapled ticket (`Contents/CodeResources`) is left out of the after-stapling payload check, and must be a regular file.
- The pull-request secret scan now also scans files whose names git quotes (non-ASCII letters, quotes, backslashes, tabs), names with spaces or bytes that are not UTF-8, and files git treats as binary; it pins the git diff settings a person may have set, and reads the diff by its structure, so no added line can pass for a file header or hide behind an unusual line break, and it stops with "HYGIENE SCAN NOT COMPLETED" (exit 2) when the diff is not in the shape git writes.
- `--no-uv` no longer promises that uv is used from the Mac: such a build has no Google tools, and Settings › Privacy (Google) now says "This build of Harbor was made without uv, so it has no Google tools."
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

[Unreleased]: https://github.com/adjad/Harbor/compare/v0.1.10...HEAD
[0.1.10]: https://github.com/adjad/Harbor/compare/v0.1.9...v0.1.10
[0.1.9]: https://github.com/adjad/Harbor/compare/v0.1.8...v0.1.9
[0.1.8]: https://github.com/adjad/Harbor/compare/v0.1.7...v0.1.8
[0.1.7]: https://github.com/adjad/Harbor/compare/v0.1.6...v0.1.7
[0.1.6]: https://github.com/adjad/Harbor/compare/v0.1.5...v0.1.6
[0.1.5]: https://github.com/adjad/Harbor/compare/v0.1.0...v0.1.5
[0.1.0]: https://github.com/adjad/Harbor/releases/tag/v0.1.0
