# Brief, Day and Emails on Linux: text for the changelog and privacy page

## Changelog

- The Brief: what is ready for you (Today and Earlier), your to-dos, school work and messages that need an answer.
  Put a row off with Later, clear it, or check it off.
- **Plan your day**, at the foot of the Day: your tasks (add, change, pin to a time, check off, remove with Undo), the
  working hours for one day, and any of the next four weeks. The Mac has these in its Harbor window.
- **Email my day plan**, in the same place: Harbor emails you a plan each day. You see an example, with the account it
  goes out from, before you can turn it on, and you can pause it there.
- Replies Harbor drafted: read, edit, send or copy them in the Brief. Nothing is sent until you press Send.
- Emails, sorted into Act now, This week and Whenever.
- While a cloud model does everything, the foot of the Brief says what that provider gets while Harbor's window is
  closed, in the same words as Settings › Models. With Harbor's own model, or a cloud model only for other kinds of
  work, it says nothing. Not yet seen on a Linux display; checked with a stand-in service. Right after you turn
  Everything off, the footnote goes away at once, though Harbor keeps using the cloud model until it restarts.
- The Day: your week, today's events and tasks by the hour, what is still to fit, your reminders at their own times,
  and a short check-in in the evening.
- **Make flash cards**, on school work in the Brief and the Day, starts Study on the slides that cover it. The Mac
  calls it "Review slides" and "Review (15 min)".
- Harbor prepares your Brief on Linux, and keeps it current while its window is closed. On battery it looks for changes a
  third as often. Quitting Harbor stops this. A check-in or summary you missed is shown once when you open Harbor the
  same day; one from an earlier day is dropped.
- With the window closed, the Daily Summary waits while your computer is on its battery or has power-saver on, and is
  made once it is plugged in or you open Harbor. If your computer can't say how it is powered, Harbor takes it to be
  plugged in. The evening check-in still comes, because it only saves a card. Not yet tried on a real laptop.
- When Harbor can't add something you agreed to, it now says why: for a calendar event, that no calendar it can change is
  connected.
- The number of things due today shows beside Day and on the tray icon, also before you open the Day.
- Send, turning on the daily email, and deleting a reminder take a press only after they have been in sight for a
  moment, so a double click on the button before them does nothing.
- A reply you began stays in the Brief, and can still be sent, after its email leaves the list. The Brief says that the
  email is no longer on your list. Cancel puts the reply away.
- Everyone a reply goes to is written out in full above it.
- Ask can sum up your day, read your day plan, say what is new across your accounts, and say how far back it can search
  each one. A source you haven't connected is named with what it needs.
- With "Learn my routines" on, Ask can say what Harbor has learned about your habits, and you can correct it.
- Every email account you connected counts when Harbor looks for things to do, not only Google's.
- Harbor's Brief sentences name your calendar, reminders, mail and messages on Linux, not Apple's apps.
- The Brief names an email account it couldn't check and says when you need to sign in again.
- Report a problem with the Day's plan, from the Day's menu: you see the whole report, add what you expected, and save
  it where you choose; to share it, attach it to an issue yourself.
- Different from the Mac: an event or reminder can't be opened in another app from the Day, and an event can't be
  declined there. Moving an event opens Ask with the request filled in.

## Privacy

- **Stored on this computer:** the last day plan and Brief, what you cleared or put off, your check-in answers, and
  drafts Harbor wrote, in Harbor's own folder, like the Mac version.
- **Leaves this computer:** with a model on this computer, nothing new. A reply goes to your mail provider when you
  press Send, and a change to your calendar or reminders goes to the account it lives in. If you chose a cloud model
  for everything, what the Brief is made from goes to that provider, also while the window is closed: the background
  summary of your inbox sends your recent emails to it with no window open, as the owner decided for Everything.
  With a cloud model for reasoning, coding, research or the Super Model only, the Brief's mail summary stays on this
  computer. The Daily Summary run itself sends nothing anywhere and carries nothing out: it only saves the summary for
  your next window.
- **A problem report** is a file saved only where you choose, readable only by you, and never uploaded or sent. It says
  how the plan was made (counts, timings, what went wrong) and what you typed, not your events or tasks; planner
  details are added only if you turned on capturing them and then tick them in, with password and key shapes removed.
- **Reading before a summary:** when your mail, calendar or reminders aren't current, the Daily Summary first asks for
  them to be read again, also with the window closed. That is a read from your own accounts, nothing is sent, and it
  leaves one more request in Harbor's queue for the next window, which does no harm.
- **The daily plan email** is off until you turn it on. It goes from your own account to your own address, and holds that
  day's calendar, reminders, tasks and what Harbor found in your mail and texts.
- **Make flash cards:** the slides go to Study, which uses the AI provider and key you set up there.
- **What Harbor learned about you:** facts it found only in your mail, and how you write, are never given to a cloud
  model. Your routines are different: with "Learn my routines" on, a short list of them can go with your question when
  a cloud model answers it, as on the Mac.
- **In the background:** with the window closed, Harbor still goes through the mail, messages, calendar and reminders it
  already holds from the accounts you connected, and prepares the Brief. It may load the model on this computer to do so.
  The evening check-in and Daily Summary are put together without a model. Quit Harbor from its tray icon and all of
  this stops; closing the window doesn't stop it.
- **Your other models:** the Daily Summary run calls no model, so it never loads or unloads one
  (brief.run_scheduled_brief puts the summary together without a model; brief._generate_brief renders
  it in `_render_sections`). Other background work on Linux starts Harbor's own engine only when nothing is running in
  it, and never stops one that is answering (service/engine/linux/runtime.py, `ensure_chat` and `Runtime._clear`).
  It doesn't rely on `idle.foreground_busy`, which only sees Harbor's own questions.
- **Changes Harbor makes by itself:** only what you agreed to under "Let Harbor act for me", as on the Mac. An action that
  nothing on this computer can carry out is refused before it starts.
