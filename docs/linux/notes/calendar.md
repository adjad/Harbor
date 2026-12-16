# Calendar, reminders, timers and notes: text for the shared files

The coordinator merges these into CHANGELOG.md and PRIVACY.md at each milestone.

## Changelog

- **Reminders and timers on Linux, with no account.** Set, change, finish, snooze and repeat them. One that came due while the computer slept is shown when it wakes. (#132)
- **Notes on Linux.** Choose a folder of Markdown files, such as an Obsidian vault, and Harbor can search it, add to it and create notes. Deleted notes go to the Trash. (#132)
- **Calendars on Linux.** Connect Nextcloud, Fastmail, iCloud or another CalDAV server, Google, a shared `.ics` link or a folder of calendar files. Ask and Day use them, and Harbor can add, move and cancel events after you confirm. (#132)
- **When to leave, on Linux.** Ask when to leave to arrive somewhere by a time. Harbor works it out from the drive without traffic, and says so. (#132)
- **This computer's own calendars.** Harbor can read what GNOME Calendar or Evolution shows. Off until you turn it on. (#132)
- **The same reminders on your phone.** Keep Harbor's reminders the same as one to-do list on your CalDAV account. Off until you pick a list. If one side is lost or emptied, Harbor stops, removes nothing and asks you to pick the list again. (#132)

## Privacy

On Linux:

- **Reminders, timers and their history** stay in `~/.moe` on this computer. They leave it only if you pick a to-do list to keep them the same as (below).
- **Notes.** Harbor reads only the folders you choose and never follows a link out of them. It keeps a copy of the text of the newest 500 notes in `~/.moe/cache`, so search works after a restart. It changes a note only when you ask.
- **A calendar server (CalDAV)**, once you connect one:
  - Harbor sends it your user name and password, and nobody else. If your server names another address, Harbor follows only a secure one: the address you typed, a name under it, or another address of iCloud or Fastmail if that is your provider.
  - It reads your events from the past 365 and next 30 days, about every 90 seconds while Harbor runs, and keeps them in `~/.moe`.
  - It sends the server an event only when you add, move or cancel one, or if you turn on writing Day's blocks to a calendar. An event carries its title, time, place and notes.
  - If you pick a to-do list, reminders go both ways: their titles, due times, repeats and notes are sent to the server. Harbor looks for changes every 5 minutes and soon after you change one.
  - Your password is kept in your desktop's keyring. If there is none, it goes into an encrypted file that you set up with a passphrase. It is never written to a plain file or a log. With neither, Harbor doesn't connect.
  - An address that doesn't start with `https://` is refused. Only a server on this same computer may use `http://`.
- **A calendar link (`.ics`)** is kept like a password, since the address is often all it takes to read the calendar. Harbor asks that address for changes about every 90 seconds. It only reads.
- **Google Calendar** is read the same way, from Google. Harbor changes events only if you allowed that when you signed in, and only when you ask and confirm, or if you turn on writing Day's blocks.
- **This computer's calendars** are read through the calendar service your desktop already runs. Harbor contacts no server for them and changes nothing.
- **When to leave.** The start and destination you name go to OpenStreetMap's search and the OSRM route service, the same two that drive times already use.
- **Disconnecting an account** deletes its saved password and its events from Harbor. Nothing on the server is touched, and your reminders stay. Resetting Harbor deletes every saved calendar password too.

For the Google permission table: Linux does not ask for Docs, Sheets, Slides or Chat (`documents.readonly`, `spreadsheets.readonly`, `presentations.readonly`, `chat.messages.readonly`, `chat.spaces.readonly`). It still asks for `drive.readonly`. On Linux only: `calendar.events` (add, move and cancel events you ask for). `mail` provides `gmail.send` and `contacts`.

The section "Harbor for Linux (not yet released)" says the Linux build doesn't read calendars. That sentence has to go when this is merged.
