# Voice, meetings and text in pictures

## Changelog

- Ask by voice on Linux. Press the microphone, say your question, and see the words as you speak. The speech model is a
  download in Settings.
- Harbor can read answers aloud, with the system's voice or with more natural voices you can download.
- Meeting notes on Linux: Harbor records the microphone and, if you choose, the computer's own sound, then writes the
  notes. It shows that it is recording the whole time, and stops after three hours.
- Harbor reads text in scans and photos when Tesseract is installed, and reads old Word files (.doc).

## Privacy

- **Microphone.** It opens only when you ask by voice or start a meeting, and only while Harbor can show that it is
  listening. Harbor never saves the sound.
- **What is stored.** A meeting's transcript and notes, in a private file in Harbor's data folder (the newest 200
  meetings), and your voice choices.
- **Where the sound goes.** With the speech model downloaded, it stays on this computer. Without it, and only if you
  chose a cloud model for everything and that model takes sound, the sound goes to that provider. Harbor won't start a
  meeting if this has changed since the page told you, and it stops a recording before any sound goes to a provider
  you weren't told about at the start.
- **Where a meeting's words go.** The notes are written by the model that answers you. If you chose a cloud model for
  everything, the transcript goes to that provider even when the sound stays on this computer.
- **Downloads.** Speech models and voices come from Hugging Face, and Tesseract's language data from GitHub, only when
  you press Download. Those sites see your internet address, as with any download. Each file is checked before use.
- **Scans and photos** are read on this computer.
