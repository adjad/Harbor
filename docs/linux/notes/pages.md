# Settings, setup, Ideate, Study, Meet, Research and Learned: text for the shared files

The coordinator merges these into CHANGELOG.md and PRIVACY.md at each milestone.

## Changelog

- **First-time setup on Linux.** Pick a model, see what works on this computer, connect accounts, say what Harbor should know about you and learn the shortcut. Every account is optional. Setup works offline apart from the model download, and goes on later from where you stopped.
- **Settings on Linux** in five sections: General, Brief, Models, Privacy and Advanced. Accounts are in Privacy. Anything this computer can't do is left out.
- **Before a cloud model does everything**, Harbor says what it sends while its window is closed, and how to stop it. It asks every time.
- **Ideate, Research and Learned on Linux.**
- **Study on Linux.** Add courses, files and pages, and make study material with your own Study key.
- **Meet's notes on Linux.** Read a meeting's notes and follow-ups, and save them as a file.
- **Passwords and keys** that can't be saved now say why, in one sentence, in Settings and in Study.
- **Removing a Google account or resetting Harbor** says first when it also signs Harbor out of Google on your other computers.
- **Reset Harbor** says it is done only after Harbor has started again and confirmed it. Anything it couldn't delete is named.
- **Before Harbor uses a cloud model**, it asks again if the address, the model or the work changed while you were reading the question.
- **Google sign-in when the browser can't reach Harbor.** While Harbor waits for a Google sign-in, you can paste the address the browser ended on instead.
- **Send as** in Settings › Privacy › Accounts: the other addresses each mail account can send from, such as an alias you set up with your provider.
- **Change your passphrase** in Settings › Privacy › Saved passwords, when your passwords are kept in Harbor's own encrypted file. Type the current one and the new one twice. Harbor can't recover a passphrase you forget.

## Privacy

On Linux:

- **Where setup got to** is kept in `~/.moe/linux_setup.json`: the steps you finished, and nothing you typed.
- **The Harbor window's own settings** are kept in its settings file on this computer. They include the name you gave, text size, the pages you picked, the cloud uses you agreed to, and the names of saved cloud keys that nothing uses any more. They never include a key or password.
- **Study keys, cloud keys and account passwords** go to your desktop's keyring. If there is none, they go into an encrypted file that you set up with a passphrase. Harbor never shows a saved one again, and never writes it to a plain file or a log. With neither, it isn't saved. A Google sign-in address you paste holds a one-time code from Google. It goes to Harbor on this computer only, and Harbor forgets it once it is sent. Changing the file's passphrase sends the old and the new one to Harbor on this computer only, and neither is kept on screen or in the window's settings.
- **Study** works as the Study part of this policy says. The Study model is OpenRouter or the Gemini API, with your own key, or the cloud connection you already use if it is one of those two.
- **A cloud model for everything** works also while Harbor's window is closed. Usually about four times a day, and in your quiet hours whenever something new arrives, the provider gets your recent emails and chats, the names in them, the titles and times of your events and reminders, and your to-dos, to prepare your Brief. In between, it gets your emails one at a time, going back up to 200 days, so Harbor can find reminders and facts about you in them. With Learn my routines on, it also gets event titles and facts about your routines. This background work uses the provider only with Everything on. Harbor says this and asks each time, before it is turned on. Closing the window doesn't stop it; quitting Harbor from its tray icon does, until Harbor starts again. To stop it, turn off Everything in Settings › Models and restart Harbor. Until then, Settings › Models says what the provider still gets.
- **What Harbor learned about you** is kept on this computer. Facts found only in your mail, and how you write, are never given to a cloud model with your questions. A short list of your routines can go with your question when a cloud model answers it.
- **Meet** keeps no audio. If a cloud model handles everything, the words of the meeting are sent to that provider to write the notes. The sound is sent too, unless a speech model on this computer turns it into words. The Meet page says which before you start and during the meeting. Until Harbor knows where they go, a meeting can't be started.
- **Files you save** (meeting notes, a research report, a report from Advanced) go where you choose, readable only by your user account. Harbor sends them nowhere.

The section "Harbor for Linux (not yet released)" says the Linux build doesn't read mail, messages or calendars. That sentence has to go when the `mail`, `connect` and `calendar` parts are merged.
