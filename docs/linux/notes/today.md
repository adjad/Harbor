# Brief, Day and Emails on Linux: text for the changelog and privacy page

## Changelog

- Harbor prepares your Brief on Linux, and keeps it current while its window is closed. On battery it looks for changes a
  third as often. Quitting Harbor stops this. A check-in or summary you missed is shown once when you open Harbor the
  same day; one from an earlier day is dropped.
- With the window closed, the Daily Summary waits while your computer is on its battery or has power-saver on, and is
  made once it is plugged in or you open Harbor. If your computer can't say how it is powered, Harbor takes it to be
  plugged in. The evening check-in still comes, because it only saves a card. Not yet tried on a real laptop.
- When Harbor can't add something you agreed to, it now says why: for a calendar event, that no calendar it can change is
  connected.
- Ask can sum up your day, read your day plan, say what is new across your accounts, and say how far back it can search
  each one. A source you haven't connected is named with what it needs.
- With "Learn my routines" on, Ask can say what Harbor has learned about your habits, and you can correct it.
- Every email account you connected counts when Harbor looks for things to do, not only Google's.
- Harbor's Brief sentences name your calendar, reminders, mail and messages on Linux, not Apple's apps.
- The Brief, Day and Emails pages come in a later change. This one holds the rules they follow, checked against the
  Mac app's own answers.

## Privacy

- **In the background:** with the window closed, Harbor still goes through the mail, messages, calendar and reminders it
  already holds from the accounts you connected, and prepares the Brief. It may load the model on this computer to do so.
  The evening check-in and Daily Summary are put together without a model. Quit Harbor from its tray icon and all of
  this stops; closing the window doesn't stop it.
- **Your other models:** the Daily Summary run calls no model, so it never loads or unloads one
  (brief.run_scheduled_brief puts the summary together without a model; brief._generate_brief renders
  it in `_render_sections`). Other background work on Linux starts Harbor's own engine only when nothing is running in
  it, and never stops one that is answering (service/engine/linux/runtime.py, `ensure_chat` and `Runtime._clear`).
  It doesn't rely on `idle.foreground_busy`, which only sees Harbor's own questions.
- **Leaves this computer:** nothing with a model on this computer. If you chose a cloud model for everything, the Brief's
  material goes to that provider, as on the Mac, and now also while the window is closed: the background summary of your
  inbox sends your recent emails to it with no window open, as the owner decided for Everything. With a cloud model for
  reasoning, coding, research or the Super Model only, the Brief's mail summary stays on this computer. The Daily
  Summary run itself sends nothing anywhere and carries nothing out: it only saves the summary for your next window.
- **Reading before a summary:** when your mail, calendar or reminders aren't current, the Daily Summary first asks for
  them to be read again, also with the window closed. That is a read from your own accounts, nothing is sent, and it
  leaves one more request in Harbor's queue for the next window, which does no harm.
- **What Harbor learned about you:** facts it found only in your mail, and how you write, are never given to a cloud
  model. Your routines are different: with "Learn my routines" on, a short list of them can go with your question when
  a cloud model answers it, as on the Mac.
- **Changes Harbor makes by itself:** only what you agreed to under "Let Harbor act for me", as on the Mac. An action that
  nothing on this computer can carry out is refused before it starts.
