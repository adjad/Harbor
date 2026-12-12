## Changelog

- Harbor on Linux opens as a card with Ask: answers appear as they are written, and you can stop them, copy them, go
  back to earlier chats, attach files and pictures, and see the details and sources behind an answer.
- Harbor has no notch on Linux: it opens only when you ask, from its icon in the dock, app grid, top bar or tray,
  Ctrl+Alt+Space, or `harbor` in a terminal. `harbor ctl toggle` opens or closes the running one. The card sits at
  the very top middle of the screen you are using, against the top bar, and nothing waits at the top edge.
- Clicking Harbor's icon in the dock while it runs opens the card; it does not start a second Harbor.
- Opened on purpose, the card stays for 30 seconds while nobody touches it, and closes 5 seconds after you leave it.
  Pin it to keep it open.
- Before Harbor changes or sends anything that needs your approval, it shows what it is about to do. Closing Harbor,
  Escape or no answer never counts as a yes.
- If that happens while you are on another page, Ask gets a mark and a line at the bottom of the card takes you there.
  While the card is closed, it stays closed: a notification says Harbor needs you and opens Ask, and the icon is
  marked.
- A drafted text stays until you send it or throw it away, also when you ask something else meanwhile.
- The status icon shows when Harbor is working, how much is due, and downloads. On GNOME the extension's button in the
  top bar replaces it: tap or click to open Harbor, right-click or hold for a menu with Settings and Quit.
- `harbor ctl` opens and closes it, or starts Ask, voice or search, from your own shortcuts.
- A screen reader says each answer when it is finished, unless Harbor's own voice reads it.
- Works with the keyboard alone, with screen readers (package at-spi2-core), on sharp screens, and with animations
  turned off.

## Privacy

- The card's own settings are in `~/.config/harbor/shell.json`. The names of notifications already shown, so none is
  repeated, are in `~/.local/state/harbor`. Only your account can read them.
- Starting at login is one file, `~/.config/autostart/com.harbor.assistant.desktop`, written only when you turn it on.
- The clipboard is read only when you press a button or say yes, once each time.
- Notifications go to your desktop, which may keep them in its own history.
- A problem report is saved as a file on this computer. Harbor does not send it.
- Nothing is read aloud while the screen is locked, as far as the desktop says that it is.
- Resetting Harbor also empties the card: every page, draft, picture and file in it, its settings and its
  notifications. Text you copied stays on the clipboard, and starting at login, desktop shortcuts and the GNOME
  extension stay as you set them.
- Nothing leaves the computer because of the card itself. A link opens in your browser when you press it.
