# App control: Harbor uses the app in front

Status: in development, behind a switch that is off by default.

## What it is

You ask, by voice or by typing, and Harbor presses the button, fills the field or
picks the menu item in whatever app is in front: "click Export", "type hello in the
search field", "open File, Export as PDF", "turn on Show Sidebar".

"The app in front" means the app you are using. When you ask from Harbor's own panel
or window, Harbor itself is in front, so it is the app you were using just before
Harbor; the Harbor app brings that app back to the front before each reading and
each step. If it cannot tell which app that was, or the app has quit, is hidden or
will not come forward, you are told so in one plain sentence and nothing is done.

Harbor reads the front window through macOS Accessibility as a list of elements. It
never looks at pixels for this, so it needs no Screen Recording permission. The local
model plans one small action at a time; nothing read from the screen leaves the Mac.

## Built for Gemma 4 E2B and E4B

Harbor runs one small local model, and nearly all of its time goes into the tokens
it writes. The design spends as few of them as it can.

1. **No model when the request names its target.** "Click Export" with exactly one
   Export on screen is matched in code and pressed. No tokens are read or written.
2. **A window is a short numbered list.** Only what is on screen and can be acted on
   or read, one line each, trimmed to a per-model budget (about 350 tokens for E2B,
   600 for E4B). After the first reading, each step sends only what changed.
3. **The reply is one line, not a function call.** `press 12` is three or four
   tokens. There is no note, no reasoning and no JSON.
4. **The grammar makes wrong replies impossible to write.** Each step builds a
   grammar from the window as it is now: `press` accepts only numbers that can be
   pressed, `set` only fields that take text. A number that is not on screen cannot
   be produced.
5. **Text you dictated is passed by reference.** "Type *the meeting moved to three*
   in the subject" gives the model `$1` for the quoted text. It writes `set 7 $1`,
   and Harbor fills in the words, so a long sentence costs two tokens to place.
6. **One round trip per step.** The app performs an action, waits for the window to
   settle and returns the new reading in the same answer.
7. **Finishing costs nothing extra.** A one-part request ends after one step that
   worked and left nothing open, so a one-step task is one model call. A request with
   several parts ends when the model replies `done` on its own, after seeing the result.
8. **Small limits, sized by model.** Both plan one action per call. E2B takes at most
   six calls per task, E4B ten.
   Thinking is off and the temperature is zero.

## One task, step by step

1. The app reads the front window (`screen_snapshot`).
2. If the request names one element outright, Harbor has its action. Otherwise the
   model is shown the numbered list and the request, and writes action lines.
3. Each action is judged before it runs (see Safety).
4. The app performs it, waits for the window to settle and answers with the new
   reading (`screen_act`).
5. Harbor shows what it is doing in a line ("Pressing Export") and repeats from 2
   with only the changes, until the task is done, cannot go on, or is stopped.

A task ends early when the same action is repeated, when nothing changes twice in a
row, when the step limit or 90 seconds is reached, when app control's switch is
turned off, or when you stop it.

A task stays in its app. Every new reading is checked against the never list before
anything of it is shown to the model or kept, so a never-list app that comes to the
front ends the task at once ("Harbor doesn't use Terminal, so I stopped."). Any
other app that comes to the front ends the task too ("Mail came to the front, so I
stopped."), unless an `open` or a switch key brought it there and either the request
names that app or a card ("Switch to Mail?") was answered yes. When an action comes
back without a new reading (it timed out, or the app said no after doing it), Harbor
reads the window again before it judges anything or asks the model again; if that
reading fails, the task ends. An app that comes to the front by itself mid-task is
not asked about with a first-use card: the task stops there ("Notes came to the
front, so I stopped."). Only a step meant to switch apps (`open`, a switch key) can
raise a first-use card for the app it brings up.

## How a request reaches app control

Every place in Harbor that carries a person's words (the notch Ask box typed or by
voice, the Harbor window's chat, and a prompt Brief or Day prefill into Ask) sends
them to `/agent`. From there a request reaches `use_app` one of two ways, and only
for a turn asked on this Mac, with app control on and this Mac's engine as the
model:

1. **Instant, no main model** (`service/router/instant.py`): a verb aimed at the
   screen ("click Export", "type hello in the search field"), a menu path ("File >
   New", "click File > New", "choose New from the File menu", "in the File menu
   choose New"), a menu by its name ("open the Format menu"), or a plain order that
   names an installed app without a Harbor tool of its own ("make a new document in
   TextEdit"). The whole utterance must be the command; Mail, Messages, Calendar,
   Reminders, Notes, Contacts, Clock, Finder, the browsers, Terminal, System
   Settings and Harbor keep their own tools.
2. **The main model**: on every such turn it gets `use_app`'s full schema from the
   first step (not a name-only stub) and one rule line: it can use menus and buttons
   in the app in front; that app holds the user's document, so "this", "here", "the
   document" or "the selection" mean what is open there unless the conversation says
   otherwise, and it calls `use_app` instead of asking which; "in this app" is
   `use_app`, not a Notes or Music tool; a how-to question gets words. That adds
   about 230 prompt tokens (schema about 90, rule about 141, estimated at four
   characters a token) and nothing at all when app control is off. Measured
   2026-12-19: as a stub, the model refused "File > New" in 5-13 s; without the
   "this" sentence, E4B asked "what does this refer to?" on most such requests.

A paired phone's turn, a remote or cloud model, view-only mode and the off switch
never see `use_app` at all; the tool refuses if it is called anyway.

A menu named alone ("open the Format menu", "go to the View menu") is a `menu`
action with one title: the app opens that menu-bar menu and leaves it open. The
window reading carries no menu-bar titles, so only the standard titles and the app's
own name are sent this way; anything else is left to the model.

## The action lines

```
press 12
set 7 "text"        set 7 $1
key cmd+s
menu "File > Export…"
scroll 9 down
open "Safari"
ask "Which account?"
done
fail
```

The model writes these lines after reading the window, so its words are treated as
the window's words. A `fail` reason never reaches the result: the task ends with
"I couldn't do that in Notes." and, when Harbor itself knows why, one of "ran out of
steps", "nothing changed" or "not found on screen". An `ask` question is kept, cut to
one line of at most 120 characters with control characters and quotes made plain;
a question holding a link or an email address becomes "Which one do you mean?".
The result marks it as app control's own question, not something you asked.

## Safety

Reading a window is reading untrusted text. A page or a document can say anything,
and none of it is an instruction to Harbor.

**Never** (refused in the app, at the point where an action is performed, whatever
the backend asked for; `service/screen/risk.py` and
`app/Sources/HarborApp/ScreenFloor.swift` hold the same app list):

- password and other secure fields;
- password managers (1Password, Bitwarden, Keeper, Strongbox, MacPass, Enpass and
  others), Keychain Access and Passwords;
- macOS sign-in, permission and authentication windows (loginwindow, the
  authorization and LocalAuthentication agents, TCC);
- System Settings (and System Preferences), every pane: the settings app as a whole
  is left alone; Harbor's own Mac tools change the few settings it can;
- terminal apps (Terminal, iTerm, Warp, Ghostty, Tabby, Rio and others);
- apps that run scripts or code: Script Editor, Script Debugger, Automator,
  Shortcuts, Keyboard Maestro, Hammerspoon, and code editors (VS Code and its builds
  and forks such as Cursor, Windsurf, Kiro, Trae, Void, Positron and Code - OSS;
  Zed, Xcode, JetBrains IDEs, Sublime Text, Nova, BBEdit, TextMate, Emacs, MacVim,
  Android Studio, Fleet). Each has a built-in terminal or a run button that turns
  typed text into commands, so app control does not work in them;
- remote-control apps (Screen Sharing, Remote Desktop, TeamViewer, AnyDesk), which
  pass keys to another computer, and virtual machines and containers (Docker
  Desktop, UTM, Parallels Desktop, VMware Fusion, VirtualBox);
- launchers and system tools that run, open or change anything on the Mac (Raycast,
  Alfred, LaunchBar, Activity Monitor, Disk Utility, Migration Assistant, Boot Camp
  Assistant, Directory Utility, Console, Installer) and the firewalls Little Snitch
  and LuLu;
- `open` with a path, a file name ending in `.app` that names a never-list app, or a
  link: apps are opened by name only;
- `open` or a menu item whose name holds a hidden character (control, zero-width or
  other format character, private use or unassigned);
- Harbor's own windows.

An app is matched by its bundle id or its name, with any folder, `.app`, case and
extra spaces taken away. A never-list app is refused before any card: no "always
allow" can be given for it.

Names are judged as the app would match them: accents, compatibility forms
("Ｄｅｌｅｔｅ") and hidden characters are folded away first, so "Dēlete" and
"Dele​te" are "Delete".

**A card every time** (not something "always allow" can cover):

- a control whose label, value or placeholder says it sends, posts, submits,
  uploads, publishes, deploys, releases or merges; deletes, clears, empties or
  reverts; pays, buys, orders, rents, bids, sells, trades, swaps, stakes,
  subscribes, starts a free trial, upgrades, donates, deposits, invests, redeems,
  transfers or withdraws; approves, signs, accepts, allows or grants; reports,
  installs, runs, declines, leaves, blocks, prints, shuts down or restarts
  something, or is only a price ("$4.99", "US$4.99", "4,99 EUR"). Words are whole
  words. "Call", "Order", "Book", "Reserve", "Tip" and "Join" ask on their own or as
  the first word of a button, link or menu item ("Call Mum", "Order now", "Join
  meeting"), not in a reminder called "Call the plumber". "Accept" asks wherever it
  is, cookie banners included. A short list of whole labels ("Get Info", "Clear
  Search", "Release Notes", "Merge Cells", "Join Lines") never asks; "Clear Search
  History" does. A few two-word names ("Post office", "Release notes") are not read
  as actions;
- a list row or cell of four or fewer meaningful words is judged like a button
  ("Complete payment", "Yes, delete my account"), unless it names a place or a file
  ("Trash", "Resume draft.pages"); a longer row asks only when it begins with one of
  those words ("Delete me later") or holds a price with a money word. A longer row
  that names an item ("Order 1042 from Lopez Print Shop", "Your order has shipped
  and is on its way") is a selection;
- a menu item when any part of its path says one of those things. A last item
  ending in "…" opens a dialog where the real choice is made, so Print…, Share…,
  Export…, Find…, Replace…, Save…, Open… and Import… don't ask; Delete…, Clear
  History… and the like still do;
- Return, when it would press such a control, including the default button of a
  dialog (a modified Return is judged the same way); Return with any modifier keys
  in a mail app, and plain Return in a chat app (Messages, Slack, WhatsApp, Signal,
  Element, Zoom, WeChat and others) or in a browser when Harbor can't tell what has
  the keyboard;
- an app switch the request did not name ("Switch to Mail?");
- anything in a window Harbor has not been allowed to use yet (the first card for an
  app asks once and can be remembered for that app). When an action brings such a
  window up and the answer is no, the action still counts as done; the task ends on
  the next reading.

"Reply", "Forward" and "Redirect" do not ask: they open a draft, and sending it
does. Plain Return in a multi-line text area (Notes, TextEdit, a mail body) adds a
line and does not ask, except in chat apps.

**A card on the model path** (once the model has read a window, whose text may be
written by anyone):

- pressing anything your request does not point at ("Press "Activate plan" in Shop";
  "Your request did not name this control."). A press runs without a card only when
  its control plainly views or moves around (a tab, a pop-up or menu button, a scroll
  bar, a list row or cell that selects, a radio one of whose words you named), or
  every meaningful word of its label is covered: said in the task and in your own
  message (plurals, -ed and -ing folded; "larger" says "Large"), one of a short list
  of view and navigation words (Back, Next, Close, Cancel, Search, Show, Zoom, Page,
  Inbox, Bold, Copy and others; Done, OK and Save too outside web browsers), or only
  digits or an arrow. A few word groups count as the same word: export and save; add,
  new, create, start, make; new, compose, write; email, message, mail; skip and next;
  back and previous; find and search; close, dismiss and later; decline and reject.
  "Open" is covered by open, show or view. A label led by show, hide, view, sort,
  filter, expand, collapse or zoom only changes the view. "Not Now", "Maybe Later"
  and "No Thanks" are covered by close, dismiss, decline or skip. A link with five or
  more meaningful words is a content title (an article) and keeps the word lists
  only. Money words (pay, purchase, subscribe, renew, premium, upgrade, checkout,
  order, book, reserve, donate, fund, wire, transfer, withdraw, deposit, invest,
  trade, bid, hire, rent, lease, loan, borrow, trial, membership, join, enrol, sign
  up, apply, claim, redeem, activate, unlock, top up, cash out, tip, gift, send,
  billing and their forms) must always be said, on long links too: a phrase ("top
  up", "cash out") as that phrase, a word as that word, never by a synonym or the
  safe list. A long link that cancels asks unless you said cancel, and one that
  opens with yes, OK, confirm, agree or accept always asks. A label that is only an
  amount ("4.99", "1,299.00") asks unless your request holds that number; whole
  numbers ("5", "2026") don't. A radio runs only when a word of it is said (a
  synonym is fine, the safe list is not). In a modal dialog or sheet, Done, OK and
  Save are not on the safe list: "close this dialog" does not press OK, and Return
  on the default button is judged the same as pressing it. The same holds
  for Space or Return on a focused control, the last item of a menu path, and boxes,
  radios and switches. Words such as add, new, create, open, start, go, get, try,
  yes, agree, apply, finish, confirm, submit, continue, proceed, enable, allow,
  accept, clear, reset, remove, save (in a browser), done and OK are never covered by
  the list: they must be said. On the direct path ("click Export") the same test runs
  against your own message when the task's control is not named there. A card for a
  control repeated on every row names its row ("Press "Delete" for "Mum" in Mail");
- in Finder, cmd+Down and a menu item "Open" or under "Open With", which open the
  selected file (it can be a script);
- typing text that is not taken from your request, in any app (the card shows the
  text and the field). "Your request" means both the task Harbor's main model wrote
  and your own message for the turn: text typed, and apps opened, without a card
  must be in both;
- typing into a multi-line text area that already holds text, or whose text the app
  could not read (that one asks even when you named the typing yourself), because the whole text would be replaced ("Replace the text in
  "Note body" in Notes"); Delete, Backspace and Forward Delete there too;
- a price anywhere in a control's name ("Rent $3.99", "$4.99/month"); plain numbers,
  dates, times, pages and percentages are not prices;
- Return in a browser field whose text is not from your request; Return with a
  modifier in a text area, unless its text is from your request; Return in any other
  text field holding text not from your request, when no default button would be
  pressed instead;
- pasting, by cmd+v or from a menu (any menu item starting with "Paste"); typing
  single printable keys into a text field; the app switch keys cmd+tab, cmd+space
  and cmd+grave;
- every other key combo except a short list kept as data in `risk.py`: Escape, Tab,
  arrows (also with Shift, Option or Command), Page Up/Down, Home, End, Space, and
  cmd+C, F, G, shift+G, Z, shift+Z, S, N, T, L, R, B, I, U, =, -, comma, [, ]
  and 0 to 9. (cmd+O is not on it: in Finder it opens the selected file, which can
  be a script; cmd+A is not either: with Delete after it, it empties a document.)
  Delete and Forward Delete run only with a text element focused. An
  app's own shortcuts can delete, send or move things, and Harbor can't know them;
- pressing a button with no name, or one whose name mixes Latin letters with
  Cyrillic or Greek ones in a word (a look-alike).

When you named the keys yourself ("press delete"), they run as you asked.

**Runs without asking**: moving around, opening menus, checking a box, typing into a
field that sends nothing by itself.

View-only mode refuses app control outright. Full access does not skip the cards
above. Every action is written to the audit log.

You can stop a task with Escape, by closing the panel, by turning app control off,
or by starting to use the mouse or keyboard yourself. A stopped task is still written
to the audit log with the steps it took.

App control runs only for a request made on this Mac: a turn from a paired phone is
refused ("App control only runs when you ask on this Mac."), and so are its instant
commands ("click Export"). The backend tells them apart by the key a request came in
with: the phone gateway's link key means the phone, and while the backend requires
the Harbor app's per-launch key, only a request holding it counts as this Mac. The
gateway also marks the turns it forwards; the phone cannot set or clear that mark.

The cards name the task as "The task: …", because the task is written by Harbor's
main model, not quoted from you. A question app control asks you back is replaced by
a plain "Which one do you mean?" when it holds a web or mail address or a number of
more than four digits, so window text can't be passed through it.

App control's own model calls read other apps' windows, so they are never written to
"Learn from my use".

## What it does not do yet

- Work on a Mac set to any language but English. The words that decide a card
  ("Send", "Delete", "Buy") are English, and a translated button would run without
  one, so app control refuses with "App control works only with the Mac set to
  English for now." when the Mac's first preferred language is not English or can't
  be read.
- Find things by how they look. An app that exposes no accessibility tree cannot be
  driven.
- Long multi-field forms. The first version aims at one to three steps.
- Web pages inside browsers beyond what the browser exposes in its window.
- Drag and drop, right-click menus, and anything that needs the pointer.

## Measuring it

`scripts/toolbench` has a screen split: scripted windows, the same loop, a real
local model. It reports, per model, how many tasks pass by number of steps, how
many output tokens a step costs, and the time per step. The limits above are
starting points until those numbers exist for E2B and E4B on more than one Mac.
