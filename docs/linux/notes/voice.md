# Voice, meetings and text in pictures

## Changelog

- Ask by voice on Linux. Press the microphone, say your question, and see the words as you speak. The speech model is a
  download in Settings.
- Harbor can read answers aloud, with the system's voice or with more natural voices you can download.
- Meeting notes on Linux: Harbor records the microphone and, if you choose, the computer's own sound, then writes the
  notes. It shows that it is recording the whole time, and stops after three hours.
- When the screen locks, Harbor stops speaking and stops listening to a question. A meeting being recorded goes on,
  and a notification says so.
- Harbor reads text in scans and photos when Tesseract is installed, and reads old Word files (.doc).

## Privacy

- **Microphone.** It opens only when you ask by voice or start a meeting, and only while Harbor can show that it is
  listening. Harbor never saves the sound.
- **Locked screen.** Harbor doesn't speak, listen to a question or start recording behind a locked screen. If it locks
  in the middle, Harbor goes quiet and throws away the question. Where the desktop doesn't announce the lock, that can
  take a second or two. If the desktop doesn't answer, Harbor treats the screen as locked. A lock screen that tells
  neither the system nor the desktop, such as swaylock on its own, can't be seen, and then Harbor acts as if the screen
  were unlocked: it still shows its sign whenever the microphone is open. Settings, beside the voice choices, and
  `harbor doctor` say when Harbor can't see the lock screen.
- **A meeting and the lock.** A meeting that is already being recorded goes on when the screen locks, because computers
  lock themselves during a meeting. A notification says that Harbor is still recording, without the meeting's name or
  any of its words, and the recording sign is sent again when the screen unlocks. The three-hour limit stays. Harbor
  stops the recording instead if it began less than ten seconds before the lock, if nothing has shown its sign, or if
  the desktop doesn't take the notification. Whether it is shown on the lock screen itself is the desktop's choice.
  Going on through a lock is what the Mac app does too. "Shown its sign" means Harbor's window is connected and
  listening for Harbor's events (`/assistant/events`); that doesn't prove the window is on screen. The service can
  also take the window's word for whether its tray icon has somewhere to show and whether the window is open
  (`POST /voice/sign`), and then stops a question at once, and a meeting after a while, when neither is so. The
  window says it once its own event stream is open, after every reconnect, and whenever its tray icon gains or loses a
  host (GNOME's own button counts as one) or the window is shown or hidden. While something records and there is no
  icon for the sign, the window doesn't close by itself; you can still close it, and the service then hears that
  nothing shows the sign. What it said is forgotten whenever a window connects or the last one leaves.
- **What is stored.** A meeting's transcript and notes, in a private file in Harbor's data folder (the newest 200
  meetings), and your voice choices.
- **Where the sound goes.** With the speech model downloaded, a spoken question or a meeting's sound stays on this
  computer. Without it, if you chose a cloud model for everything and that model takes sound, the sound goes to that
  cloud model, which hears it and writes it down. Otherwise Harbor asks you to download the speech model. Harbor won't
  start a meeting if this has changed since the page told you, and it stops a recording before any sound goes to a
  provider you weren't told about at the start.
- **Where a meeting's words go.** The notes are written by the model that answers you. If you chose a cloud model for
  everything, the transcript goes to that provider even when the sound stays on this computer. If that changed during
  the meeting, so that the transcript would go to a provider you weren't told about at the start, Harbor sends it
  nowhere: the meeting stops without notes and says why, and the transcript stays on this computer. Writing the notes
  again then uses where notes go now, as the Meet page shows.
- **Downloads.** Speech models and voices come from Hugging Face, and Tesseract's language data from GitHub, only when
  you press Download. Those sites see your internet address, as with any download. Each file is checked before use.
- **The speech models** run in a process of their own, in Harbor's sandbox: it reads only Python, Harbor's program and
  the model's own files, writes nothing and has no network. Where the sandbox doesn't work on a computer, they run
  without it, and `harbor doctor` says so. A model kept in a folder that holds saved passwords or keys, or in your
  whole home folder, is never loaded, with or without the sandbox.
- **Scans and photos** are read on this computer.

## For the owner

- The `sherpa-onnx` wheel carries alsa-lib 1.2.12 (libasound), under LGPL-2.1-or-later, as a separate shared library.
  Its licence and where its source is are in `linux/packaging/wheel-licenses/sherpa-onnx/`. The build's licence check
  lets LGPL through; that is not a legal clearance.
- The European speech model is CC-BY-4.0: its download entry credits NVIDIA and links the model and the licence.
