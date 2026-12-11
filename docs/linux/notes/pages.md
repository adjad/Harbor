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

## Privacy

On Linux:

- **Where setup got to** is kept in `~/.moe/linux_setup.json`: the steps you finished, and nothing you typed.
- **The Harbor window's own settings** are kept in its settings file on this computer. They include the name you gave, text size, the pages you picked, the cloud uses you agreed to, and the names of saved cloud keys that nothing uses any more. They never include a key or password.
- **Study keys, cloud keys and account passwords** go to your desktop's keyring. If there is none, they go into an encrypted file that you set up with a passphrase. Harbor never shows a saved one again, and never writes it to a plain file or a log. With neither, it isn't saved.
- **Study** works as the Study part of this policy says. The Study model is OpenRouter or the Gemini API, with your own key, or the cloud connection you already use if it is one of those two.
- **A cloud model for everything** works also while Harbor's window is closed. Usually about four times a day, and in smaller checks in between, the provider gets your recent emails and chats, the names in them, the titles of your events and reminders, and your to-dos, to prepare your Brief. Harbor also sends it older emails, one at a time, to find reminders and facts about you in them. Harbor does that only with Everything on. The facts it finds are kept on this computer, and are not sent with your questions to a cloud model. Harbor says this and asks each time, before it is turned on. To stop it, turn off Everything in Settings › Models.
- **Meet** keeps no audio. If a cloud model handles everything, the sound and the words are sent to that provider, and the Meet page says so before you start.
- **Files you save** (meeting notes, a research report, a report from Advanced) go where you choose, readable only by your user account. Harbor sends them nowhere.

The section "Harbor for Linux (not yet released)" says the Linux build doesn't read mail, messages or calendars. That sentence has to go when the `mail`, `connect` and `calendar` parts are merged.
