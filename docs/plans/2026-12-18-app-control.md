# App control: Harbor uses the app in front

Status: in development, behind a switch that is off by default.

## What it is

You ask, by voice or by typing, and Harbor presses the button, fills the field or
picks the menu item in whatever app is in front: "click Export", "type hello in the
search field", "open File, Export as PDF", "turn on Show Sidebar".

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
7. **Finishing costs nothing extra.** The model may end its reply with `done`, so a
   one-step task is one model call.
8. **Small limits, sized by model.** E2B plans one action per call and at most six
   calls per task. E4B may chain up to three safe actions and take ten calls.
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
row, when the step limit or 90 seconds is reached, or when you stop it.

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
fail "There is no Export button here"
```

## Safety

Reading a window is reading untrusted text. A page or a document can say anything,
and none of it is an instruction to Harbor.

**Never** (refused in the app, at the point where an action is performed, whatever
the backend asked for):

- password and other secure fields;
- password managers, Keychain Access and Passwords;
- macOS sign-in, permission and authentication dialogs;
- System Settings panes for privacy, security, passwords, users and login items;
- terminal apps;
- Harbor's own windows.

**A card every time** (not something "always allow" can cover):

- a control whose name says it sends, posts, submits, deletes, pays, buys, installs
  or signs something;
- Return, when it would press such a control, including the default button of a
  dialog and the send key of a chat app;
- anything in a window Harbor has not been allowed to use yet (the first card for an
  app asks once and can be remembered for that app).

**Runs without asking**: moving around, opening menus, checking a box, typing into a
field that sends nothing by itself.

View-only mode refuses app control outright. Full access does not skip the cards
above. Every action is written to the audit log.

You can stop a task with Escape, by closing the panel, or by starting to use the
mouse or keyboard yourself.

## What it does not do yet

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
