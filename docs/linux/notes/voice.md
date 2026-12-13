# Voice and text in pictures

## Changelog

- Ask by voice on Linux. Press the microphone, say your question, and see the words as you speak. The speech model is a
  download in Settings.
- Harbor can read answers aloud, with the system's voice or with more natural voices you can download.
- When the screen locks, Harbor stops speaking and stops listening to a question.
- Harbor reads text in scans and photos when Tesseract is installed, and reads old Word files (.doc).

## Privacy

- **Microphone.** It opens only when you ask by voice, and only while Harbor can show that it is listening. Harbor never
  saves the sound.
- **Locked screen.** Harbor doesn't speak or listen to a question behind a locked screen. If it locks in the middle,
  Harbor goes quiet and throws away the question. Where the desktop doesn't announce the lock, that can take a second or
  two. If the desktop doesn't answer, Harbor treats the screen as locked. A lock screen that tells neither the system
  nor the desktop, such as swaylock on its own, can't be seen, and then Harbor acts as if the screen were unlocked.
- **What is stored.** Your voice choices.
- **Where the sound goes.** With the speech model downloaded, it stays on this computer. Without it, and only if you
  chose a cloud model for everything and that model takes sound, the sound goes to that provider.
- **Downloads.** Speech models and voices come from Hugging Face, and Tesseract's language data from GitHub, only when
  you press Download. Those sites see your internet address, as with any download. Each file is checked before use.
- **Scans and photos** are read on this computer.

## For the owner

- The `sherpa-onnx` wheel carries alsa-lib 1.2.12 (libasound), under LGPL-2.1-or-later, as a separate shared library.
  Its licence and where its source is are in `linux/packaging/wheel-licenses/sherpa-onnx/`. The build's licence check
  lets LGPL through; that is not a legal clearance.
- The European speech model is CC-BY-4.0: its download entry credits NVIDIA and links the model and the licence.
