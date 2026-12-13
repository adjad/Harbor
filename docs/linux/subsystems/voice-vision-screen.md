# Voice, vision, screen, documents

This covers everything that listens, speaks, looks at the screen, reads a picture, or opens an
untrusted file: voice Ask, read-aloud, Meet, OCR, Look, Smart Search and Study page reading (Study
pages come from the browser extension, see [browser-study-ideate-nodes.md](browser-study-ideate-nodes.md)),
attachments, and the sandbox the file readers run in. On Linux almost all of it works, but the
screen features change shape: Wayland does not let Harbor pick a window by itself, so Look asks
the person what to capture, and one macOS guarantee (no password manager in the picture) cannot
be kept on every desktop.

Cross-cutting decisions (processes, transport, sandbox policy, packaging, test layers) are in
[../DESIGN.md](../DESIGN.md). This file only adds what is specific to these features.

## Today on macOS

Swift owns every device and window touchpoint. Python owns model calls, parsing and ranking.

- **Speech to text is not Apple's speech engine.** `app/Sources/HarborApp/VoiceInput.swift` records
  16 kHz mono 16-bit audio with AVAudioEngine. `VoiceCapture.swift` ends the question on a pause
  (`VoiceEndpointer`) and wraps the audio as WAV (`WAVFile`). The app POSTs it to `/voice/transcribe`.
  `service/voice.py` sends the WAV to the Ask model as an `input_audio` part. That only works when
  the engine is oMLX and the model has an audio tower (Gemma 4 E2B/E4B), or in cloud-everything mode.
  There are two entry points and one shared tail. Voice Ask goes through `voice.transcribe` (which the
  `/voice/transcribe` route calls) and the soundtrack of video clips (`service/vision.py`) calls the
  private `voice._transcribe`. Meetings (`service/meetings.py`) and mail audio attachments
  (`service/attachment_audio.py`) call `voice.transcribe_wav`. All four end in `_resolve`,
  `_require_audio` and `_ask_model`, which is where the oMLX-only checks and the request live.
- **Speaking** is two paths: `AnswerSpeaker` (AVSpeechSynthesizer, `VoiceInput.swift`,
  `ReadAloudVoice.swift`, `ReadAloudVoiceSettings.swift`) and the `text_to_speech` tool, which runs
  `/usr/bin/say` (`service/tools/speech_tools.py`).
- **OCR** is Apple Vision in `TextRecognizer.swift`. Python asks the running app over the hub
  (`service/mail_memory/bridge.py`, `recognize_text`). If the app does not answer, the picture goes to
  the vision model instead (`service/mail_attachments.py`).
- **Look** uses CGWindowList and ScreenCaptureKit (`PageReader.swift`, `LookPicker.swift`,
  `LookCapturePath.swift`), an AppKit drag overlay (`RegionPicker.swift`), and `ScreenLook.swift` for
  the privacy rules (password managers left out, private browser windows refused).
- **Meet** records the microphone, and optionally the other side of a call through ScreenCaptureKit
  (`MeetingNotes.swift`). Audio goes to the service in windows of about 25 s. Nothing is kept.
- **Smart Search and Study** read other apps through the Accessibility API (`PageReader.swift`,
  `StudyPageReader.swift`). Search itself (`service/search/`, see `docs/SMART_SEARCH_DESIGN.md`) is
  text-in, pure Python.
- **Attachments**: pictures are re-encoded in the app (`MediaAttachment.swift`) and again in the
  service (`service/attachment_child.py`); video is sampled by AVFoundation (`VideoSampler.swift`);
  PDFs are inspected by PDFKit (`DocumentAttachment.swift`). Text extraction is Python
  (`service/document_extract.py`) except `.doc`, `.rtf`, `.odt` and wordml, which use
  `/usr/bin/textutil`. Readers run as a child under `sandbox-exec` with a memory watchdog built on
  libproc (`service/documents.py`).

## Decisions

| Feature | macOS today | Linux | State |
|---|---|---|---|
| Voice Ask: capture, level meter, stop on pause, 30 s cap | AVAudioEngine, `VoiceEndpointer` | `pw-record` in the shell, endpointer ported to Python | works |
| Speech to text | Ask model's audio tower via oMLX | sherpa-onnx in a worker process: Parakeet-TDT 0.6B v3 (default), Moonshine (light; size to be chosen, see below), Whisper large-v3-turbo (other languages); cloud audio model in cloud mode | works with a limit |
| Audio prewarm (`/encoders/prewarm`) | Harbor's bundled engine loads the audio tower early | `POST /voice/warm` loads the recogniser | dropped (replaced) |
| Read answers aloud | AVSpeechSynthesizer | "Harbor voice": Kokoro through sherpa-onnx; "System voice": speech-dispatcher | works with a limit |
| Voice picker and rate | Apple voice catalogue | `voices.json` manifest feeding the ported `ReadAloudVoice` logic | works with a limit |
| `text_to_speech` tool | `say`, `.aiff` | Same backend as read-aloud, `.wav` output | works with a limit |
| Microphone permission screen | TCC prompt | Capability probe and a plain message with one action | works with a limit |
| Meet: microphone | AVAudioEngine, 25 s windows | `pw-record`, windows cut at silence, length set by the STT backend | works with a limit |
| Meet: other side of a call | ScreenCaptureKit, own audio excluded | Monitor of the default output through PipeWire; read-aloud paused during a meeting | works with a limit |
| Meet: action item to reminder | Apple Reminders | Harbor's own reminders (see calendar-reminders-notes) | works with a limit |
| OCR of pictures and scanned PDFs | Apple Vision via the app | Tesseract 5 in the sandboxed attachment child; RapidOCR optional | works with a limit |
| Look: pick a window or screen | SCContentSharingPicker | Screenshot portal, interactive | works with a limit |
| Look: front window without asking | CGWindowList | wlroots, KDE Plasma, X11 only | hidden when unavailable (GNOME, COSMIC) |
| Look: remember my choice | not present (picker every time) | Not in v1. A ScreenCast portal restore token, opt-in, is designed below but not built | dropped |
| Region picker | AppKit overlay | Portal area select; `slurp` + `grim` on wlroots; own overlay on X11 | works with a limit |
| Look privacy rules | Window list, AppleScript | Warn and confirm; refuse where a window list exists | works with a limit |
| Password-manager exclusion and incognito check by window | `ScreenLook.swift`, AppleScript | none possible on GNOME and COSMIC | dropped |
| Smart Search: read the active window | AXUIElement | AT-SPI read in the shell; browser extension for pages | works with a limit |
| Study: read school tabs | AXWebArea | Browser extension only. The AT-SPI Study reader is dropped, as [browser-study-ideate-nodes.md](browser-study-ideate-nodes.md) says | works with a limit |
| Search: jump to the passage | AX selection and scroll | AT-SPI where it works, extension in browsers, else show the passage | works with a limit |
| Search engine (`/search`) | Python, embeddings from oMLX | Unchanged; embeddings from the Linux engine, lexical-only without them | works with a limit |
| Hotkeys for voice, Look, Search | Carbon | GlobalShortcuts portal, `XGrabKey`, or a compositor binding running `harbor ctl` | works with a limit |
| Image attach: paste, drop, pick, downscale | ImageIO | Pillow in the sandboxed child; `pillow-heif`, `rawpy` | works |
| Video clip attach | AVFoundation | `ffmpeg`/`ffprobe` in the sandboxed child | works with a limit |
| Mail audio attachments | `afconvert` | `ffmpeg` to 16 kHz mono WAV | works with a limit |
| Document attach: type, PDF lock, scanned pages | PDFKit | `pypdf` and `pypdfium2` in the child | works |
| Text extraction: PDF, DOCX, XLSX, PPTX, HTML, text | Python | Unchanged | works |
| Text extraction: ODT, RTF, WordML | `textutil` | Zip and XML parse, `striprtf` | works |
| Text extraction: legacy `.doc` | `textutil` | LibreOffice headless if installed | hidden when unavailable |
| Reader sandbox and memory cap | `sandbox-exec`, libproc | `harbor-jail`; `/proc` watchdog; refuse when no sandbox works | works with a limit |
| Save mail attachment | quarantine xattr, Finder | `/proc/self/fd` check, `user.xdg.*` xattrs, file manager D-Bus reveal | works with a limit |
| Create Word and Excel files | python-docx, openpyxl | Unchanged; XDG default folders | works |
| Apple voice names, Premium/Enhanced labels, Spoken Content link | `ReadAloudVoice.swift` | none | dropped |

## How

### Capture: one helper for voice and Meet

The shell owns capture because it owns the card, the level meter and the tray indicator. The
service never opens an audio device.

- Command: `pw-record --raw --rate 16000 --channels 1 --format s16 -`. Leave `--target` unset so
  WirePlumber keeps the stream on the default source and moves it when a headset connects. This
  replaces `AVAudioEngineConfigurationChange`.
- `--raw` (`-a`) is in the `pw-cat` manual: "Raw samples will be read or written". Without it,
  `pw-record` writes an AU container to stdout when no container is named. Keep a fallback for a
  `pw-record` that rejects `--raw`: the helper reads the first 8 bytes, checks the `.snd` magic,
  skips the data offset stored in bytes 4 to 7, and reads raw s16 after that.
- Fallback where `pw-record` is missing: `parec --rate=16000 --channels=1 --format=s16le --raw`
  (served by `pipewire-pulse` or PulseAudio).
- Frames are 20 ms. They feed `VoiceEndpointer` (port to `service/platform/linux/` or a shell
  module, same constants): end pause 1.3 s, no-speech timeout 7 s, settle 0.25 s, minimum speech
  0.18 s, noise floor +14 dB, hard cap 30 s. The meter is the RMS of each frame. The result is
  wrapped by the ported `WAVFile` and POSTed to `/voice/transcribe` unchanged.
- The Swift checks `tests/VoiceCaptureChecks.swift` are the spec. These constants were tuned for
  CoreAudio. PipeWire sources have no automatic gain, so the noise-floor margin is a hidden setting
  until it has been tried on real microphones.

### Microphone probe

There is no microphone portal and no consent prompt for a native install. On startup and on each
mic press the shell checks, in order, and shows one message and one action for the first failure:

1. PipeWire or `pipewire-pulse` is running (`wpctl status` or `pactl info`).
2. At least one source that is not a monitor exists.
3. Snap: Harbor is not shipped as a Snap (DESIGN section 9), so there is no `harbor:audio-record`
   plug to connect and no Snap check. (Snapcraft documents `audio-record` as not auto-connected, which
   matters only to a Snap-packaged app.)
4. Flatpak: `/.flatpak-info` exists and the pulseaudio socket is missing.

The action opens Sound settings: `gnome-control-center sound`, `systemsettings kcm_pulseaudio`,
`cosmic-settings sound`, else `pavucontrol`. The Mac's "press the mic once before Meet" gate is
removed.

### Speech to text

- New file `service/voice_stt.py`: `transcribe(pcm16_16k_mono: bytes) -> str`. On Linux,
  `voice._resolve` and `voice._require_audio` stop reading oMLX status rows. They pick, in order:
  the local sherpa-onnx worker; the existing cloud `input_audio` path when the cloud-everything
  profile is on; otherwise `VoiceUnavailable("Download the speech model in Settings > General > Voice")`.
- The contract is unchanged: WAV 16 kHz mono 16-bit, at most 30.5 s, returns text or `''`, raises
  `VoiceUnavailable` (409), `TimeoutError` (503), `ValueError` (400). The `/voice/transcribe` route
  also turns any other exception into a 502 ("couldn't make out that recording"), so a recogniser
  crash must surface as an ordinary exception, not kill the service. All four callers keep working.
- The worker is a long-lived child of the service. It loads on first use and exits after about
  10 minutes idle, so "one model resident" still holds. Python package: `sherpa-onnx` (a `sherpa-onnx`
  wheel for x86-64 and aarch64 on Linux was not checked; see Not yet proven). Calls, all on
  `OfflineRecognizer`: `from_transducer` (Parakeet), `from_whisper`, and for Moonshine
  `from_moonshine` (v1 models: preprocessor, encoder, two decoders) or `from_moonshine_v2` (v2
  models: encoder and one merged decoder). The two Moonshine constructors take different files.
- Models, downloaded after consent into `~/.moe/models/speech/` (the data root stays `~/.moe`, see
  DESIGN section 8), each pinned by SHA-256 in a manifest:
  - Parakeet-TDT 0.6B v3 int8, about 640 MB, 25 European languages, CC-BY-4.0. Default at 12 GB RAM
    or more. Add the attribution to About. When the user sets English only, offer the English-only
    v2 (631 MB). Source repository on the model host: `csukuangfj/sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8`.
  - Moonshine, English, MIT. Default under 12 GB RAM or when a large local model is resident. The
    Moonshine family has Tiny (34M), Small (123M) and Medium (245M) streaming models, but
    sherpa-onnx's own model list shows Moonshine v1 tiny and base (English) and v2 tiny and base, and
    no Small. Which Moonshine model is the light default is open until one is converted and measured.
  - Whisper large-v3-turbo, MIT, 99 languages. Offered only for languages Parakeet lacks. It is slow
    on CPU.
- Window length belongs to the backend. The export notes for Parakeet say to cut at silences into
  15 to 20 s pieces, never at fixed lengths. So Parakeet's maximum window is 18 s; Moonshine and
  Whisper use 25 s; the hard ceiling stays 30 s. `attachment_child.AUDIO_WINDOW_SECONDS` (29.5 now)
  and the Meet recorder both read the active backend's value and cut at the quietest 0.2 s at or
  before it.
- Silero VAD (from sherpa-onnx) only keeps silence away from the recogniser. End of question is still
  Harbor's own loudness endpointer.
- `clean_transcript` and `_NO_SPEECH` stay. Add Whisper's habitual silence outputs (for example
  "Thanks for watching") to `_NO_SPEECH`.
- No live partial text. All three models run through `OfflineRecognizer`, which returns text after the
  clip ends. The card shows the level meter and then the final text.
- Optional, advanced setting only: `whisper.cpp` (`whisper-cli --vad`, Vulkan or CUDA build) for people
  with a GPU who want it. Not shipped by default.
- `POST /voice/warm` is called when the mic control gets focus or the hotkey fires. It loads the
  worker (a few hundred ms from page cache). The Linux shell does not call `/encoders/prewarm`. If
  anything does, the route answers `{"status": "not_bundled"}` with HTTP 200, because
  `service/encoders.py` finds no bundled engine. (The "one 404, then stop" rule in that file is about
  the engine's own encoder routes, and the Swift client sends the request and ignores the answer.)

### Speaking

- **Harbor voice**: Kokoro-82M (Apache-2.0, 8 languages, 54 voices) through sherpa-onnx, the same
  runtime as speech to text. Model download about 80 MB quantized to about 300 MB, into
  `~/.moe/models/voices/`. Synthesis is sentence by sentence (`SpokenText` already cleans and
  splits), so sentence one plays while sentence two renders. Playback: `pw-play`, then `paplay`, then
  `aplay`. The `speaking` flag follows the player process.
- **System voice**: speech-dispatcher through `spd-say -w` (wait until spoken), run as a child
  process; the `speaking` flag follows that process. The Python client `speechd.client.SSIPClient`
  is not used: it ships as a separate distro package (`python3-speechd` on Debian and Fedora) that
  installs into the distro's Python, which the service's bundled interpreter cannot import. Talking
  SSIP directly over speech-dispatcher's socket is a possible later step for begin and end callbacks.
  Nothing to download. It is formant speech and sounds robotic, and it reports no quality or gender.
  It is not installed on minimal systems; the picker then shows "System voice (not installed)" with
  the install command for the distro.
- **Manifest** `voices.json`, one entry per voice: `id`, `name`, `language`, `gender`, `tier`, `bytes`,
  `sha256`, `license`, `engine` (`kokoro` or `speechd`). The ported `ReadAloudVoice` logic (resolve,
  automatic, listed) reads it instead of `AVSpeechSynthesisVoice`. Default remains "best male English
  voice", defined as the highest-tier male English entry in the manifest, falling back to System voice
  when nothing is downloaded. Rate 0.75 to 1.5 maps to Kokoro speed (`length_scale = 1 / rate`) or
  `spd-say -r` (-100 to 100). Settings move from `HarborReadAloudVoice` and `HarborReadAloudRate`
  to the Linux settings store.
- espeak-ng licensing depends on the sherpa-onnx version. Releases before 2.0.0 phonemise Kokoro and
  Piper text with espeak-ng, whose data is GPL-3-or-later; Harbor would download that data at run time
  and not bundle it. sherpa-onnx 2.0.0 removed espeak-ng and piper-phonemize ("GPL-free") and uses a
  built-in lexicon front end for Kokoro instead, and open upstream issues say that front end drops
  numbers and out-of-vocabulary words. Which version Harbor pins, and whether Kokoro English reads
  numbers well enough on it, is open. See Not yet proven.
- `text_to_speech` tool: `service.speech.synthesize(text, voice, rate) -> (pcm, sample_rate)`. Speak
  mode plays with `pw-play` after `shutil.which`. Save mode writes a `.wav` with the standard library
  `wave` module, and converts to `.mp3` or `.m4a` with `ffmpeg` only if present and asked. The tool
  description tells the model the format is `.wav`, not `.aiff`. It catches `FileNotFoundError` and
  `OSError` as well as `TimeoutExpired`, and returns "No speech voice installed; open Settings >
  Voice". Mac voice names ("Samantha") map to the manifest by language and gender.
- Playback is suppressed while a meeting records (next section).

### Meet

- `service/meetings.py` and `service/meetings_api.py` are unchanged. The Linux client is the same
  recorder as voice, producing 16 kHz mono windows and POSTing base64 WAV to
  `POST /meetings/{id}/windows` with `seq`. Keep a 0.5 s overlap or a silence cut so a word is not
  split. The 3 hour cap, 120 s stale close and one-meeting-at-a-time rules are server side, as is
  the rule that each part's notes are saved in the meeting file (`partial_notes`) so a write-up
  that timed out continues on "Write again".
- **Call audio**: resolve the default sink (`pactl get-default-sink`, or parse `wpctl status`) and run
  `pw-record --raw --target <sink-node-name> -P '{"stream.capture.sink": true}' --rate 16000 --channels 1 --format s16 -`.
  The `pw-cat` manual documents `--target` (a node name or object serial) and `-P` (stream
  properties as JSON); it does not mention `stream.capture.sink`, so that property stays unproven.
  PulseAudio fallback: `parec --device=<sink>.monitor --rate=16000 --channels=1 --format=s16le --raw`.
  Do not use the `@DEFAULT_MONITOR@` alias with `pw-record`; one upstream report says it is not
  supported. Re-resolve the sink when the default changes. Mix with the mic using the ported
  `MeetingRecorder.mix` (clamped sum, aligned to the window end).
- **Own audio**: PipeWire has no equivalent of ScreenCaptureKit's `excludesCurrentProcessAudio`. While
  a monitor stream is open, the speaker module refuses to play and Harbor sounds are muted. A
  dedicated virtual sink for Harbor's own playback is a possible later fix.
- **No headphones**: the mic hears the call and so does the monitor, so the mix doubles it. Setup
  offers "call on speakers: use the monitor only".
- **Recording indicator**: GNOME and KDE show an indicator for microphone use, not for monitor capture,
  and other participants see nothing. Harbor shows its own tray state for the whole meeting and shows
  a one-time notice the first time call audio is recorded.
- **Reminder button**: `meetings.remind` expects `add_reminder` to return a string starting
  `Reminder set`. The Linux `add_reminder` is the reminders subsystem's; this file only depends on
  that return contract. See [calendar-reminders-notes.md](calendar-reminders-notes.md).

### OCR

- New `ocr` job in `service/attachment_child.py` (the existing `ocr_images` job only prepares JPEGs
  for the app's Apple Vision call and stays as it is). Command: `tesseract <image> stdout -l eng tsv`
  (`--psm 3`; `--psm 11` for screenshots). Parse the TSV: block, paragraph, line and word numbers and
  boxes. Boxes are top-left origin, so the y-flip in `TextRecognizer.group` is dropped. Rebuild
  reading order and TAB/newline layout from the hierarchy. Return `{text, lines, confidence}` with
  `confidence` = mean of word `conf` / 100, ignoring rows with `conf = -1`.
- `mail_memory/bridge.recognize_text` calls this child directly. OCR no longer needs the UI connected.
  The hub `recognize` path stays only if a shell offers it later.
- Keep the input cap, checked from the declared size before decoding. It lives in the app today
  (`TextRecognizer.swift`: `maxSide` 8192, `maxPixels` 40,000,000), not in the service, which has only
  `MAX_PIXELS` (80 million, in `attachment_child.py`) and a 4 MB JPEG limit (`RECOGNIZE_MAX_BYTES` in
  `mail_memory/bridge.py`). Port the 8192 and 40 million limits into the `ocr` job.
- Thresholds `_OCR_MIN_CHARS` (40), `_OCR_MIN_CONFIDENCE` (0.3), `_OCR_SURE_CONFIDENCE` (0.8) in
  `service/mail_attachments.py` were tuned on Vision. Until they are recalibrated on a labelled Linux
  set (receipts, screenshots, scanned PDFs), the result is described as "recognised on this device"
  and the "exact" wording is not used.
- Languages: tessdata is downloaded for the user's languages (`tessdata_fast` English is about 4 MB).
  A missing language file gives an empty result; the child reports it as "language data missing", not
  "no text".
- Optional "Better OCR (about 80 MB)": RapidOCR with `onnxruntime`, also the route for Chinese,
  Japanese and Korean.
- If OCR returns `None`, `mail_attachments` still falls back to the vision model, as now.
- Tesseract is a C++ parser of untrusted pixels with recent security fixes: the 5.5.3, 5.5.4 and
  5.5.5 release notes list 2, 17 and 9 security advisories. It runs only inside `harbor-jail`. If the
  distro's version is older than 5.5.4, Harbor uses its own pinned build instead of the distro's.
  Whether any supported distro ships 5.5.4 or newer is not checked (see Not yet proven); until it is,
  plan on the pinned build being the normal case.

### Look, region and the privacy rules

Look is picker first on Wayland. The person chooses what Harbor sees each time, which is the closest
match to `SCContentSharingPicker`. Setup text must not promise a specific dialog; each desktop draws
its own.

**Portal path (GNOME, KDE Plasma, COSMIC; used by the Flatpak flavour on every desktop)**

- A non-sandboxed Harbor registers its app id with `org.freedesktop.host.portal.Registry` (method
  `Register(app_id, options)`, for unsandboxed apps only) so dialogs and permissions name Harbor. This
  is also needed for hotkeys: xdg-desktop-portal 1.21.0 and later requires a valid app id from callers
  of the GlobalShortcuts portal.
- Call `org.freedesktop.portal.Screenshot.Screenshot` on `org.freedesktop.portal.Desktop` with options
  `{interactive: true, modal: true, handle_token}`. Wait for `org.freedesktop.portal.Request::Response`.
  The result carries a `file://` `uri`. Read the file, then delete it at once; some backends save into
  `~/Pictures`. If deletion fails, tell the person.
- Read the `AvailableTargets` property. Interface version 3 (xdg-desktop-portal 1.21.2 and later)
  adds a `target` option: 1 screen, 2 window, 4 area, 8 active window. If the backend reports a
  target, pass it so the choice is made without the full dialog. No backend is confirmed to
  implement it. Treat the bits as the only truth, and fall back to `interactive: true`.
- The portal returns pixels and usually no window title. The "Harbor saw:" chip shows a thumbnail of
  the exact image about to be sent, plus a label from the active-window source when one exists
  ("Screen" or "Selected area" otherwise). `LookCapturePath.choose` keeps its picker-only branch;
  its `legacy` and `needsScreenRecording` cases are removed on Wayland.

**wlroots (Sway, Hyprland, niri, river, labwc, Wayfire)**

- `xdg-desktop-portal-wlr` implements the Screenshot and ScreenCast backends, but its manual describes
  screencast output selection only (a window can be picked only through its "simple" chooser, by
  `ext-foreign-toplevel-list` identifier). Harbor does not depend on it and uses `grim`.
- Region: `slurp` (it uses layer-shell), then `grim -g "<x>,<y> <w>x<h>" -` to stdout.
- Front window: geometry from the compositor: `swaymsg -t get_tree`, `hyprctl activewindow -j`,
  `niri msg --json focused-window`, or the `wlr-foreign-toplevel-management` protocol (it reports an
  "activated" state; Sway, Hyprland, niri, river and labwc implement it, KWin, Mutter and COSMIC do
  not). `grim` captures through `wlr-screencopy` (Sway, Hyprland, niri, river, labwc, Wayfire) or
  `ext-image-copy-capture` (COSMIC, Hyprland, Sway, labwc, river). niri and Wayfire have only
  `wlr-screencopy`, which is enough for `grim`. KWin and Mutter implement neither, so `grim` does not
  work there. Whether `grim` works on COSMIC (it has the ext protocol only) is not checked.
- `grim` and `slurp` are not default installs everywhere. Harbor detects them and prints the install
  command for the distro.

**X11 (Xfce, Cinnamon, MATE, i3, Plasma X11)**: active window from `_NET_ACTIVE_WINDOW`, pixels from
`XGetImage` called through ctypes, the way the shell already reaches Xlib for window hints (DESIGN
section 4). The `mss` library is not used in the shell, which may import only the standard library and
`gi`. Region uses an override-redirect window with a crosshair
cursor, Esc to cancel. Full parity with macOS, including the window list.

**Privacy rules** (port the pure verdict logic of `ScreenLook.swift` to Python, replace the data and the
enforcement):

- Lists are data files in Harbor, keyed by Flatpak id, desktop-file id or `WM_CLASS`. The ids below are
  working guesses from memory, not checked against each app's desktop file. Password
  managers: `org.keepassxc.KeePassXC`, `com.bitwarden.desktop`, `com.1password.1Password`,
  `org.gnome.seahorse.Application`, `org.kde.kwalletmanager5`, `me.proton.Pass`. Browsers:
  `org.mozilla.firefox`, `org.chromium.Chromium`, `com.google.Chrome`, `com.brave.Browser`,
  `org.gnome.Epiphany`, `io.gitlab.librewolf-community`, `com.vivaldi.Vivaldi`. The Mac incognito check
  (AppleScript) is removed; only title markers ("Private Browsing", "Incognito", "InPrivate") remain,
  and only where a title is known.
- Window capture chosen in the portal: allowed, because the pixels are only that window.
- Screen or area capture where a window list exists (X11 `_NET_CLIENT_LIST`; wlroots foreign-toplevel
  or compositor IPC; KDE through a KWin script): refuse with "Close or hide <name> first" when a
  listed password manager is showing; warn when a browser is showing. "Showing" needs geometry and
  workspace: X11, `swaymsg -t get_tree`, `hyprctl clients -j` and a KWin script give it. The
  `wlr-foreign-toplevel-management` protocol reports a title, app id and states (activated, minimized,
  maximized, fullscreen) but no rectangle, so on it alone Harbor can only say "a password manager is
  open", which is a stricter rule than the Mac's.
- Where no list exists (GNOME Wayland, COSMIC): show a fixed warning at the picker step, offer window
  capture first, and do not send a screen or area image until the person confirms the thumbnail. As an
  extra check, enumerate showing frames through AT-SPI (`Atspi.get_desktop(0)`, frames with
  `STATE_SHOWING`, not `STATE_ICONIFIED`). An app that exposes nothing through AT-SPI is invisible to
  that check.
- The privacy copy says plainly that on these desktops Harbor cannot promise a password manager is out
  of the picture. The Flatpak flavour has no AT-SPI desktop access and can only warn and confirm.

**Remember my choice (later)**: ScreenCast portal with `persist_mode = 2` and a stored `restore_token`.
Flow: `CreateSession`, `SelectSources` (types MONITOR or WINDOW, `cursor_mode` hidden), `Start`, read
the `pipewire-serial` stream property (ScreenCast interface version 6, which arrived in
xdg-desktop-portal 1.21.2; the node id is deprecated for targeting from v6 and is the only handle on an
older portal), `OpenPipeWireRemote` for the fd, pull one frame with GStreamer (`pipewiresrc fd=<fd>
path=<node id> num-buffers=1 ! videoconvert ! jpegenc`; `target-object=<serial>` is the serial form,
not checked against the element's own documentation), close the session. Tokens are single use; save
the new one returned by each `Start` (the portal returns it only when persistence is granted).
The token is a standing screen-access credential: keep it in the Secret Service entry, add "Forget
screen choice" to Settings, default off. It is later because it needs GStreamer's PipeWire plugin,
shows a "screen is being shared" indicator, and is unverified on COSMIC and wlroots.

### Reading the active window (Smart Search)

This runs in the shell, not the service. The shell already runs on the system `python3` with
PyGObject, and `gi.repository.Atspi` is the supported binding (not `pyatspi`, which its maintainers
say they want to gradually retire). For a window of text the shell sends only extracted text to the
service, as the Mac app does (`POST /search {text, query}`). For a document window it sends the file
path and the service reads the file, which needs one new field on that route (the Mac app reads the
file itself in `PageReader.swift`). Study pages come from the browser extension, not from here.

1. **Snapshot first.** The hotkey or `harbor ctl search` handler reads the active window before the card
   takes focus. Opened from the tray, it uses the last active window it recorded.
2. **Which window.** X11: `_NET_ACTIVE_WINDOW`. wlroots: foreign-toplevel activated state or compositor
   IPC. KDE: a KWin script. GNOME and COSMIC have no focused-window API for ordinary clients, so use
   AT-SPI: walk `Atspi.get_desktop(0)` applications and take the frame with `STATE_ACTIVE`.
3. **Read.** In that frame find roles `Atspi.Role.DOCUMENT_WEB`, `DOCUMENT_TEXT`, `TEXT`; read
   `Atspi.Text.get_text(obj, 0, Atspi.Text.get_character_count(obj))`. Skip `Atspi.Role.PASSWORD_TEXT`
   objects. For a file, read the `DocURL` document attribute
   (`Atspi.Document.get_document_attribute_value`) and send the path, not the bytes, to the service.
   The service reads it in the sandboxed child with `pypdf` (limits unchanged: 8 MB plain file, 2000
   PDF pages). The shell may import only the standard library and `gi` (DESIGN section 3), so it never
   imports `pypdf`.
4. **Switch accessibility on.** When the person enables the feature, set `org.a11y.Status.IsEnabled` to
   true on the session bus. Chromium reads that property at start up through `org.a11y.Bus`, and
   Chromium and Electron build their tree only on demand, so they may still need
   `--force-renderer-accessibility`. Some sources suggest an `ACCESSIBILITY_ENABLED=1` environment
   variable for Electron apps; that was not confirmed (see Not yet proven). Say so in the setting's
   help text. On GNOME the property is backed by the `toolkit-accessibility` setting, so turning it
   on changes a per-user setting that other programs also read.
5. **Browser extension.** For web pages the extension is the reliable reader and the one that does not
   depend on accessibility. It talks to the service as DESIGN section 3 says (`127.0.0.1`, its own
   port, HMAC frames, pairing code; the listener stays off until the user pairs). The repository's `browser-extension/` is an unwired scaffold
   today; the browser subsystem file owns finishing it.
6. **Last resort.** Look at the window through the portal and run OCR.

AT-SPI needs `at-spi2-core` and its bus launcher running. GNOME and KDE start them; Sway, Hyprland,
niri and COSMIC may not. When the registry is missing, Search says so and prints the package name.

**Reveal**: `Atspi.Text.set_selection(0, start, end)` and `Atspi.Component.scroll_to`, after converting
Harbor's Unicode-scalar offsets to the toolkit's character offsets (check per toolkit, see Not yet
proven). In browsers, send `{url, offsets}` to the extension to scroll and highlight in the DOM. On
failure the card shows the passage inline, which the design already defines as `canNavigate = false`.
Copy uses the card's own clipboard access; `wl-copy` is a fallback.

### Hotkeys

DESIGN section 4 defines the order and the four actions. This subsystem adds only these requirements:
voice, Look and Search each snapshot state (active window, microphone readiness) before the card
appears, and the hint text shows the binding the portal actually granted, not a default. The command
for a compositor binding is `harbor ctl voice`, `harbor ctl look`, `harbor ctl search`.

### Attachments: one sandboxed child

The app sends the original bytes. All parsing of untrusted content happens in `attachment_child`, in
the jail.

- **Pictures**: `Pillow`. Check the declared pixel size first (decompression bombs), apply EXIF
  orientation (`ImageOps.exif_transpose`), flatten alpha onto white, resize, re-encode JPEG.
  HEIC and AVIF: `pillow-heif`. RAW: `rawpy`. `_through_sips` is deleted. This is the existing `tiles`
  job with the `sips` branch replaced. If HEIC decoding fails, say so and ask for a JPEG. If the build
  ends up using the distro's `libheif` instead of the wheel's, Fedora's own `libheif` has no HEVC and
  the fix is RPM Fusion's `libheif-freeworld`.
- **Video** (new `video` job replacing `VideoSampler.swift`): probe with
  `ffprobe -v error -show_entries format=duration -of json`; frames with
  `ffmpeg -ss <t> -i <file> -frames:v 1 -vf scale='min(1024,iw)':-2 -q:v 4 -f image2pipe -vcodec mjpeg -`
  at the existing `frameTimes` (8 frames); soundtrack with
  `ffmpeg -i <file> -vn -ac 1 -ar 16000 -t 30 -f s16le -`, wrapped as WAV and sent to the STT
  backend. The byte caps and `wavHeader` helpers are ported from `VideoSampler.swift`.
- **Mail audio**: replace `afconvert` with `ffmpeg -protocol_whitelist file -i <in> -vn -ac 1 -ar 16000
  -f wav <workdir>/output.wav`, written to the work directory like today so `_convert_to_wav` keeps its
  shape: the parent polls the file size and kills ffmpeg at the existing 1 hour converted-size
  ceiling (`AUDIO_MAX_CONVERTED_BYTES`). The window planner and RIFF walker (`_wav_layout`, which
  already accepts a data size of 0 or 0xFFFFFFFF from a streaming writer) are unchanged except the
  maximum window (backend property above).
- **`ffmpeg` and `ffprobe` read files only.** Every call, including the video ones, reads a file in the
  work directory with `-protocol_whitelist file`, so a playlist or concat file inside an upload cannot
  name another file or a network address. The jail has no network and no home directory, which is the
  second layer, not the first.
- Missing decoders (`Decoder not found`, `Unknown encoder`) become "This video needs codecs your
  system lacks". Fallback: the PyAV wheel (BSD-3, bundled FFmpeg), if its codec set is acceptable
  (not yet checked).
- **PDF**: `pypdf` for `is_encrypted` and per-page text length (to detect scans);
  `pypdfium2.PdfDocument(...)[i].render(scale=...)` (rendering is a method of the page, not of the
  document) for scanned pages, with `pdftoppm` as fallback. The existing `pdf_pages` job only pulls
  the largest embedded picture from each page with pypdf; PDFKit rendering in the app is what this
  replaces, so the render step is new work in the child.
  Type detection is magic bytes plus extension.
- **Text extraction**: keep `service/document_extract.py`. Replace `_textutil`: `.odt` reads
  `content.xml` from the zip and takes `text:p` and `text:h`; `.rtf` uses `striprtf`; wordml uses the
  existing XML path; `.doc` runs `soffice --headless --convert-to txt:Text --outdir <workdir> <file>`
  inside the child, only if `shutil.which("soffice")` finds it, otherwise the existing "save as docx"
  message. `large_document.py` and `linked_documents.py` need no change.

### The jail for readers

DESIGN section 8 owns the policy; this is what the readers need from it.

- `documents._contained(argv, workdir)` returns `harbor-jail` arguments. `harbor-jail` has two
  forms. Form A is bubblewrap where unprivileged user namespaces work: `--die-with-parent --new-session --unshare-all`, read-only
  binds of the install tree and the system libraries the child needs, `--proc /proc --dev /dev
  --tmpfs /tmp`, a writable bind of the work directory only, `--chdir <workdir>`, and the interpreter
  run as `python -I child.py`. No home directory, no D-Bus socket, no X11 or Wayland socket. Form B is
  used where bubblewrap cannot start: Landlock for files (read-only on the needed paths, write on the
  work directory) plus a seccomp filter that refuses creating or connecting AF_UNIX sockets and any
  other socket family the profile does not allow, with `no_new_privs`. The seccomp part is what keeps
  a reader off the session bus, the keyring socket and Harbor's own sockets. Form B is new and
  unproven (M6 exit test).
- **Fail closed.** If neither form works, `CHILD_SANDBOX` is not set to `False` and the readers do not run.
  Attachments of the affected types are refused with the reason, and Settings shows how to fix it.
  There is no "read without isolation" opt-in and never a silent unsandboxed fallback. Today's code logs one warning and runs unsandboxed.
- **Memory**: `child_footprint(pid)` reads `/proc/<pid>/smaps_rollup` (or `status` `VmRSS`) for the
  child tree every 100 ms and kills at 1.5 GB. `RLIMIT_AS` also works on Linux, and `RLIMIT_CPU`
  stays. Resource limits go through a transient `systemd --user` scope (memory, tasks, CPU; not I/O by default) where systemd exists.
- **Self-test** at startup and after a package upgrade: one hostile probe child tries a network connect
  and a write outside the work directory; both must fail. The result is shown in Settings > Privacy.
- The same jail wraps `tesseract`, `ffmpeg`, `soffice` and Pillow jobs. The STT and TTS workers are
  Harbor's own code on pinned models and are not jailed.

### Saving a mail attachment

- `_fd_path(fd)` becomes `os.readlink(f"/proc/self/fd/{fd}")`, used to verify the opened directory.
  Keep `O_NOFOLLOW` and directory-relative creation.
- `_set_quarantine` becomes best-effort `os.setxattr(path, "user.xdg.origin.url", ...)` and
  `user.xdg.referrer.url`, ignoring `ENOTSUP`. Files are created `0644` or `0600`, never executable.
  The `_NO_MARK` deletion path is removed on Linux. There is no real quarantine on Linux and the file
  is not marked as downloaded in any way other file managers check; the existing extension blocklist
  and the missing exec bit are what remain.
- Folder rules: `check_folder` already requires a folder under the home directory and refuses any path
  with a dot-directory in it (`~/.config`, `~/.local`, `~/.ssh`, `~/.gnupg`, `~/.mozilla`), so `/usr`
  and `/etc` are refused already. What changes: its first-component list `_BAD_FIRST` holds only
  `library` and `applications` (macOS names) and needs the Linux names, and its home-prefix test
  folds case (`casefold`, `_true_case`), which is wrong on a case-sensitive disk (DESIGN section 8).
  Default folder from `GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_DOWNLOAD)`.
- Reveal: `org.freedesktop.FileManager1.ShowItems` on the session bus; else the OpenURI portal's
  `OpenDirectory` when sandboxed; else `xdg-open <parent>`.

### Alternatives considered

Where the research for this file and the main design differ, the main design is followed.

- **Browser extension to service.** Research proposed a native-messaging host (`harbor-native-host`)
  on a Unix socket. Not chosen: DESIGN section 3 uses `127.0.0.1` with sealed frames, because native
  messaging does not work from Snap or Flatpak browsers, which is how Ubuntu ships Firefox. Native messaging stays a later optional tier.
- **Where models live.** Research put them in `$XDG_DATA_HOME/harbor/models`. Not chosen: DESIGN
  section 8 keeps `~/.moe` as the data root in v1.
- **Reminders when Harbor is closed.** Research added a `systemd --user` timer so reminders fire with
  the UI closed. Not chosen: DESIGN section 6 says reminders and timers work only while Harbor runs.
  Revisit with headless mode.
- **Reading without a sandbox.** Research allowed an explicit per-session opt-in banner. Not chosen:
  DESIGN section 8 says a missing sandbox is a refusal.
- **Landlock helper in Python (`ctypes`).** Research sketched it for the fallback. Not chosen:
  DESIGN names one static helper, `harbor-jail`, for both bubblewrap and Landlock.
- **CLI names.** Research used `harbor --voice`, `--look`, `--search`. Not chosen: DESIGN defines
  `harbor ctl ask|voice|look|search|toggle|quit`.
- **Piper as an optional voice add-on** (through sherpa-onnx, for languages Kokoro lacks). Not in the
  main design. Left out of v1: the engine is GPL-3 and embeds espeak-ng, and many voices carry
  non-commercial training-data terms that need a licence check per voice.
- **Other choices the research rejected**, kept here for the record: `whisper.cpp` or
  `faster-whisper` as the default speech engine (a second native runtime per distro; CUDA-only GPU
  path); Vosk (a generation behind on accuracy); the ScreenCast portal for one-frame Look (a "sharing"
  indicator for a single frame); vendor screenshot tools (`gnome-screenshot`, Spectacle; differing
  flags, not always installed); `org.gnome.Shell.Screenshot` (restricted to allow-listed callers);
  PyMuPDF (AGPL); GStreamer for video (plugin packaging differs per distro); `pyatspi` (a hand-written
  wrapper its maintainers want removed); a GNOME Shell extension that lists windows for Look (not in v1; the Harbor extension supplies a window list for the window tools later, in M6, though each GNOME release can break it).

## By desktop

Coverage when Harbor is a native package. "Full" means the feature behaves as the Decisions table
says. Rows that depend on one program name it.

| Feature | GNOME Wayland | KDE Plasma Wayland | COSMIC | wlroots (Sway, Hyprland, niri, river, labwc) | X11 (Xfce, Cinnamon, MATE, i3) |
|---|---|---|---|---|---|
| Local speech to text | Full | Full | Full | Full | Full |
| Microphone capture | Full | Full | Full | Full | Full |
| Read aloud (Harbor voice) | Full | Full | Full | Full | Full |
| System voice (speech-dispatcher) | Full | Full | Often not installed | Often not installed | Full |
| Meet: mic and monitor | Full, no indicator for the monitor | Full | Full | Full | Full |
| OCR | Full | Full | Full | Full | Full |
| Look: picker or screenshot | Portal dialog | Portal dialog (`xdg-desktop-portal-kde`) | Portal dialog (`xdg-desktop-portal-cosmic`) | `grim` (not the portal) | Direct capture |
| Look: front window without asking | No (unless the backend implements `target` 8; unverified) | Partial (KWin script) | No | Yes (IPC or foreign-toplevel) | Yes |
| Region picker | Portal UI | Portal UI (rectangle unverified) | Portal UI | `slurp` | Own overlay |
| Remember my choice | Not in v1 | Not in v1 | Not in v1 | Not in v1 (no tokens in portal-wlr) | Not needed |
| Password-manager rule enforced | No: warn and confirm | Partly (window list) | No: warn and confirm | Partly (foreign-toplevel list) | Yes |
| Smart Search via AT-SPI | GTK, Qt, LibreOffice, Firefox; Chromium needs accessibility on | Same, plus the KWin window source | Works if `at-spi2-core` runs (unverified) | Needs `at-spi2-core` running | Full |
| Browser extension reader | Full | Full | Full | Full | Full (Flatpak and Snap browsers partial) |
| Global shortcut | Portal (GNOME 48+) or custom binding | Portal | Compositor shortcut running `harbor ctl` | Compositor binding | `XGrabKey` |
| Jump to passage in the host app | Partial | Partial | Partial | Partial | Partial |
| Document extraction, attachments | Full | Full | Full | Full | Full |
| Reader sandbox | Bubblewrap; Ubuntu 24.04 needs an AppArmor profile, else Landlock | Full | Full | Full | Full |
| Video and audio attachments | Full; Fedora needs RPM Fusion for H.264/HEVC | Same | Same | Same | Same |
| Save attachment and reveal | Full | Full | Verify `FileManager1` | `xdg-open` fallback | Full |

### By distro

Names are the Debian and Ubuntu ones unless stated. Names marked with an asterisk are from memory
and need checking on that distro.

- **Audio capture**: `pipewire-bin` (provides `pw-record`, `pw-play`), `pipewire-pulse`,
  `pulseaudio-utils` (`parec`, `pactl`). Fedora and RHEL: `pipewire-utils`, `pipewire-pulseaudio`.
  Arch: `pipewire`, `pipewire-pulse`, `libpulse`. openSUSE: `pipewire-tools`*,
  `pipewire-pulseaudio`*. PulseAudio-only systems (RHEL 8, Ubuntu 20.04) use `parec`.
- **System voice**: `speech-dispatcher` (provides `spd-say`) and `speech-dispatcher-espeak-ng` (Debian,
  Ubuntu; the second package exists in Debian 13); Fedora, Arch, openSUSE: `speech-dispatcher` and
  `espeak-ng`. The Python module (`python3-speechd`) is not needed; see Speaking.
- **Screen**: `xdg-desktop-portal` plus the backend for the desktop (`xdg-desktop-portal-gnome`,
  `-kde`, `-wlr`, `-cosmic`, `-hyprland`, `-gtk`); `grim` and `slurp` on wlroots. Not installed by
  default on every release; Harbor prints the command.
- **AT-SPI**: `at-spi2-core`, `gir1.2-atspi-2.0`, `python3-gi` (Debian, Ubuntu). Fedora:
  `at-spi2-core`, `python3-gobject`*. Arch: `at-spi2-core`, `python-gobject`*. openSUSE:
  `at-spi2-core`, `typelib-1_0-Atspi-2_0`*, `python3-gobject`*.
- **OCR**: Debian and Ubuntu `tesseract-ocr`, `tesseract-ocr-eng`; Fedora `tesseract`,
  `tesseract-langpack-eng`*; Arch `tesseract`, `tesseract-data-eng`*; openSUSE `tesseract-ocr`,
  `tesseract-ocr-traineddata-english`*. Distro versions may be older than 5.5.4 (see How, OCR).
- **Video**: Debian and Ubuntu `ffmpeg` has the codecs. Fedora and RHEL ship `ffmpeg-free` without
  H.264 and HEVC decoders (whether AAC is also missing was not confirmed); the fix is RPM Fusion's
  `ffmpeg` (RHEL also needs EPEL). openSUSE needs Packman's `ffmpeg` for the full set.
- **HEIC**: the `pillow-heif` wheel bundles its decoder; distro-built `libheif` on Fedora has no HEVC
  (RPM Fusion's `libheif-freeworld` adds it).
- **Sandbox**: `bubblewrap` (Form A) where unprivileged user namespaces work. Ubuntu 24.04 and later restrict them
  through AppArmor, and no package installs a profile for `harbor-jail` yet (`SHIP_APPARMOR_PROFILE = False`
  until the AppArmor review). Where the system's own profile does not let bubblewrap start (as on the
  ubuntu-24.04 CI runner), the reader uses Form B. Form B (Landlock plus a seccomp filter) first appeared in
  kernel 5.13 and also needs `landlock` in the kernel's active security-module list, which a distro
  chooses. Kernel 5.13 or later is necessary, not sufficient: treat every distro as "probe at run
  time" (RHEL 8's 4.18 kernel has none). TCP rules arrived in Landlock ABI 4; the kernel documentation
  does not say which kernel that is (6.7 above is from memory).
- **Old LTS (Ubuntu 22.04, Debian 12, RHEL 9)**: service, CLI and cloud mode only in v1; no card, so
  Look and Voice Ask have no surface there. On the newer distros the portal may still be older than
  ScreenCast v4+ tokens and Screenshot v2 interactive; Harbor reads the portal's `version` property
  at run time and disables what it lacks.
- **Snap**: not a target. Harbor is not shipped as a Snap (DESIGN section 9), so there is no
  `audio-record` plug and no Snap-specific handling. What a Snap does touch is the browser: Snap
  Firefox cannot use native messaging, which is why the extension talks to `127.0.0.1` (DESIGN
  section 3). Snap browsers do not change how Harbor records or reads.
- **Flatpak** (after v1; a reduced edition, never the primary format): `--socket=pulseaudio` gives microphone and playback together and
  monitors; portals give Look and file access; AT-SPI desktop reading and `grim` are unavailable;
  `bwrap` cannot nest; `.doc` is refused. Risky parsing is refused unless Landlock works inside the
  Flatpak seccomp filter (unverified).

## Dropped

- **`/encoders/prewarm`.** The engine side exists only in Harbor's bundled oMLX build; the service
  route stays and answers `not_bundled` on Linux. The user gets `POST /voice/warm`, which loads the
  recogniser when the mic control gets focus.
- **The Ask model's audio tower as speech to text on Linux.** llama.cpp supports E4B audio input, but
  Harbor uses a dedicated speech model anyway. The path depends on oMLX status rows and on
  Gemma audio weights. The user gets a dedicated recogniser, or the cloud audio model in cloud mode.
- **Apple voice catalogue, Premium/Enhanced labels, the novelty-voice prefix, the male-name list, the
  Spoken Content link.** The user gets the voice manifest and System voice.
- **Microphone and Screen Recording consent screens, `PrivacyRelaunch`.** Linux has no per-app consent
  for native programs. The user gets the capability probe and, in the Flatpak edition, the one
  permission that is missing.
- **`excludesCurrentProcessAudio`.** No PipeWire equivalent. The user gets read-aloud paused during a
  meeting.
- **Front window without asking on GNOME and COSMIC, and the guarantee that a password manager or a
  private browser window is never in the picture there.** Wayland gives Harbor no window list on those
  desktops. The user gets a picker, a thumbnail before sending, a fixed warning, and window capture as
  the first choice. The privacy copy states the limit.
- **The AppKit region overlay and `CGImage(windowListFromArrayScreenBounds:)`.** The user gets the
  desktop's own area selector, `slurp`, or an X11 overlay.
- **Incognito detection by AppleScript.** The user gets a title check where a title is known.
- **PDFKit, ImageIO, AVFoundation in the app, Apple Vision, `textutil`, `sips`, `afconvert`,
  `sandbox-exec`, libproc, `open -R`, `say`, the quarantine xattr, Carbon hotkeys,
  `x-apple.systempreferences` links.** Each has a named replacement above.
- **The silent unsandboxed fallback for document readers.** This is a flaw to remove, not a feature to
  keep.
- **Legacy `.doc` without LibreOffice.** The user gets the "save as docx" message.

## Changes to existing code

These behave wrongly or unsafely on Linux today. Line numbers are as of `afe1e35`, except the
`vision.py` and `mail_attachments.py` ones, which were re-checked at `1b8499a`.

| Where | What happens on Linux today | Fix |
|---|---|---|
| `service/voice.py` (`_resolve` ~189, `_require_audio` ~215, `_ask_model` ~271) | Gate on oMLX status rows. Any other engine fails closed, so voice, Meet, audio attachments and video soundtracks all stop together. | Pick the STT backend behind these three functions (How, Speech to text). Contract unchanged. |
| `service/voice.py` strings ("Voice works only with a model on this Mac", cache comments) and `service/meetings_api.py` `audio_destination`, `service/mail_attachments.py:2369` ("recognised on this Mac") | Wrong wording for Linux, shown to the user. | Wording layer keyed by platform (DESIGN section 10). |
| `service/voice.py` `clean_transcript`, `_NO_SPEECH` | Tuned to a chat model's replies. | Keep; add Whisper silence phrases. |
| `service/vision.py:713` | Calls the private `voice._transcribe`. | Keep working through the same backend; add a test that covers the video path. |
| `service/encoders.py`, `service/main.py` `/encoders/prewarm` | Answers `not_bundled` (HTTP 200) when there is no bundled engine, so nothing breaks. | Leave as is; add `/voice/warm`. |
| `service/tools/speech_tools.py:39-58` | Runs `/usr/bin/say`; a missing binary raises `FileNotFoundError` out of the tool. | Shared `service.speech` backend; catch `OSError`; `shutil.which` guards. |
| `service/documents.py` (`CHILD_SANDBOX` ~183, `_contained` ~328, `child_footprint` ~145, `_self_test`) | No `sandbox-exec`, so readers run unsandboxed after one log warning; `child_footprint` returns `None`, so the 1.5 GB cap is never enforced. Nothing fails, so the loss is silent. | `harbor-jail`; `/proc` footprint; fail closed; startup self-test. |
| `service/attachment_child.py` (`_through_sips` ~514, `_convert_to_wav` / `afconvert` ~1070, `AUDIO_WINDOW_SECONDS` 1075) | Apple binaries; fixed 29.5 s windows. | Pillow plus `pillow-heif` and `rawpy`; `ffmpeg`; window length from the STT backend; new `ocr` and `video` jobs and a PDF page render (`tiles`, `ocr_images` and `pdf_pages` already exist). |
| `service/document_extract.py` `_textutil` (~405) and `_TEXTUTIL` map (~73) | `.doc`, `.rtf`, `.odt`, wordml fail. | Per-format replacements (How, Attachments). |
| `service/mail_memory/bridge.py:261` `recognize_text` | Asks the app over the hub; stalls or returns `None` with no app. | Call the child's `ocr` job. |
| `service/mail_attachments.py` (`_OCR_*` ~86) | Thresholds tuned to Vision. | Recalibrate; do not say "exact" until done. |
| `service/attachment_save.py` (`_set_quarantine` 460, `_fd_path` 481, `_NO_MARK` 50, `_open_in_finder`) | `_fd_path` returns `''`, so every folder is refused; the quarantine mark fails, so every saved file is deleted. The feature cannot work. | `/proc/self/fd`; `user.xdg.*`; no delete path; `FileManager1`. |
| `service/meetings.py` `remind` | Depends on `add_reminder` writing to Apple Reminders. | Linux `add_reminder` from the reminders subsystem, same return string. |
| `service/tools/doc_tools.py`, `builtin._wrong_account_path` | Default folders and path check assume the macOS layout. | `xdg-user-dirs`; Linux version of the check. |
| `service/search/embedder.py`, `service/search/synth.py` | Go through the oMLX attribution layer (`guard_client`, `bundled_transport`, `engine_epoch`). | Go through the `EngineAdapter` (inference-engine subsystem); lexical-only when no embedder. |
| `requirements-runtime.txt` | Pins `laya-coreml`, which does not install on Linux. | Separate Linux requirement set (DESIGN section 9). |
| `app/Sources/HarborApp/` pure logic: `VoiceCapture.swift`, `ReadAloudVoice.swift`, `LookCapturePath.swift`, `ScreenLook.swift`, `VideoSampler.swift` (`frameTimes`, `wavHeader`), `MeetingNotes.swift` (`mix`), `TextRecognizer.swift` (`group`), `SearchOffset` | Swift only. | Port to Python; export vectors from the Swift checks. `ScreenLook.swift` imports CoreGraphics types and needs a small shim to extract the policy. |

## Tests

Layers are DESIGN section 12.

**Layer 1, shared vectors.** Export the cases from `tests/VoiceCaptureChecks.swift`
(endpointer, WAV, reply mode, `SpokenText`), `tests/ReadAloudVoiceChecks.swift`,
`tests/LookCapturePathChecks.swift`, `tests/ScreenLookChecks.swift` (verdicts, label cleaning, region
plan), `tests/VideoSamplerChecks.swift`, and the meeting mixer, OCR grouping and `SearchOffset` cases.
The Python ports must give the same output. The Linux data lists (voice manifest, password manager and
browser ids) get their own tests; the Mac lists are not reused.

**Layer 2, service suite on Linux.** Classify each existing test once in the manifest. Likely run:
`test_voice_transcribe.py`, `test_meetings.py`, `test_attachment_audio.py`, `test_attachment_child.py`,
`test_attachment_save.py`, `test_documents.py`, `test_mail_attachments.py`, `test_vision.py`. Likely
skip with a reason (Darwin-only): the Seatbelt profile parts of
`test_audit_document_child_sandbox.py` and `test_backend_identity_and_sandbox_isolation.py`; each gets a
Linux counterpart. New tests:

- A fake STT backend proves all four callers (Ask, Meet, audio attachment, video soundtrack) reach it
  and that no oMLX status call is made.
- An audio regression set: short, quiet, accented and silent clips with known text, run per backend
  (Parakeet, Moonshine, Whisper) with a word-error ceiling and a hallucination check on silence. Runs
  nightly with the real models.
- Window planning: Parakeet's 18 s maximum is never exceeded; a cut falls at the quietest 0.2 s.
- OCR: a labelled picture corpus; the `-1` confidence rows are ignored; a missing tessdata language
  reports "language data missing".
- Hostile inputs: a decompression-bomb image, a PDF with a huge page tree, a media file that decodes to
  more than the size ceiling, a reader that allocates over 1.5 GB. Each must be stopped inside the jail.
- Sandbox self-test: the probe child fails to connect and fails to write outside the work directory; with
  `bwrap` and Landlock both disabled, readers refuse and say why. This is the test that stops the silent
  fallback from coming back.
- Save attachment: the folder check passes for a normal Downloads path and refuses `~/.ssh`; the file
  has no exec bit; the `user.xdg.origin.url` xattr is set where the filesystem allows.
- `text_to_speech` with no voice installed returns the message instead of raising.

**Layer 3, fakes.** A fake `pw-record` and `parec` on `PATH` that emit fixture audio (including the AU
header case and a mid-stream default-device change). `python-dbusmock` for the Screenshot, ScreenCast,
GlobalShortcuts, Registry and Notification portals, and for `FileManager1`. A GTK test app on a private
AT-SPI bus for the reader.

**Layer 4, shell under real compositors.** Headless `sway`: `slurp` and `grim` produce an image of a
known test window. Xvfb with a window manager: `_NET_ACTIVE_WINDOW` capture and the region overlay. A
nested GNOME Shell and KWin virtual backend: the portal screenshot flow and the AT-SPI active-frame
read, with screenshots compared.

**Layer 5, distro matrix.** `harbor doctor` reports and the job asserts: audio server and tools,
Tesseract version (warns below 5.5.4), `ffmpeg` codec set, `at-spi2-core`, portal backend and its
version, sandbox self-test result per distro. Ubuntu 24.04 must either pass with Harbor's AppArmor
profile or report the Landlock fallback.

**Layer 6, engine.** Embeddings for Search come from the engine layer; a lexical-only run proves Search
works with no embedder.

**Layer 7, real hardware (manual).** The items under Not yet proven, in particular: a real microphone on
GNOME, KDE and one wlroots machine; a call recorded with and without headphones; Look on stock GNOME,
KDE Plasma and COSMIC; Smart Search against Firefox, Chromium, LibreOffice and a GTK4 app; speech
latency on a CPU-only laptop.

## Not yet proven

Nothing in this file has run on Linux. These need a real machine, or a source that was not fetched.

**Open questions**

- Which portal backends implement the Screenshot `target` option (including active window) as of this
  writing? Does an unsandboxed, registered host app get a prompt on every non-interactive screenshot
  on GNOME, once, or never? Does the backend write a file into `~/Pictures`?
- Does the KDE portal's interactive screenshot offer a rectangle? (An older KDE bug said the protocol
  lacked one.)
- Is `STATE_ACTIVE` set reliably on the frame for GTK4, Qt6, Firefox, Chromium and LibreOffice under
  GNOME Wayland, KDE Wayland and COSMIC? Firefox historically did not set it, and GNOME Shell once did
  not emit window-activate events on Wayland.
- Does COSMIC start the AT-SPI registry by default? Does it offer a toplevel protocol with state that
  could be the active-window source?
- Can Chromium and Electron accessibility be turned on at run time by setting `org.a11y.Status.IsEnabled`,
  or only by a launch flag? Needs Chromium, Chrome, Brave, Edge, VS Code and Slack.
- Speech: real-time factor and memory of Parakeet v3 int8 on 4 to 8 core x86-64 laptops without a GPU,
  and on aarch64 (only RK3588 figures were found). Kokoro speed on CPU-only x86-64 and aarch64 (the
  kokoro-onnx project claims near real time only on an M1). Whisper's hallucination rate on short,
  quiet clips against Parakeet and Moonshine.
- Which sherpa-onnx version does Harbor pin? Releases before 2.0.0 use GPL espeak-ng data for Kokoro
  and Piper (is downloading it at run time enough for Harbor's own licence?). Version 2.0.0 removed
  espeak-ng and piper-phonemize, and open upstream issues say its Kokoro lexicon front end drops
  numbers and out-of-vocabulary words. Does Kokoro English read dates, prices and names acceptably on
  2.x? Is there a Linux x86-64 and aarch64 wheel for the pinned version on Python 3.13?
- Is there a sherpa-onnx model for Moonshine Small (123M), or only v1 tiny and base and v2 tiny and
  base? Is there a streaming Moonshine path in sherpa-onnx's online recogniser, for live partial text?
- Does `pw-record -P '{"stream.capture.sink": true}' --target <sink>` capture sink output on PipeWire
  0.3.x (Ubuntu 22.04) as well as 1.x? What is the cleanest default-sink resolution?
- Does Flatpak `--socket=pulseaudio` expose monitor sources?
- Which Tesseract versions ship in Ubuntu 22.04 and 24.04, Debian 12 and 13, Fedora 42 to 44, RHEL 9
  and 10, openSUSE Leap 15.6 and 16, and are they older than 5.5.4?
- Do Landlock calls work inside a Flatpak or Snap seccomp profile? Can `bwrap` nest in Flatpak without
  host access?
- Do Firefox 157 and later with the native-messaging proxy and the WebExtensions portal work from
  Snap and Flatpak browsers? (Matters only for the optional relay in DESIGN section 3.)
- Which GNOME and KDE versions are guaranteed, given portal version differences on older LTS?
- Are `pypdfium2` and PyAV wheels available for aarch64 across Python 3.10 to 3.13, and what codecs and
  licences does PyAV's bundled FFmpeg carry?
- Do `FileManager1.ShowItems` and the OpenURI `OpenDirectory` method behave the same in Nautilus,
  Dolphin, Thunar, Nemo, PCManFM-Qt and COSMIC Files?
- Are AT-SPI text offsets code points in every toolkit, so Harbor's Unicode-scalar offsets convert
  cleanly (combining marks, emoji)?
- The `pw-record --raw` output on the oldest PipeWire Harbor supports (the manual documents the flag;
  the version that added it was not checked), the AU fallback, and the noise-floor margin on real
  laptop microphones.
- Does `grim` work on COSMIC, which has `ext-image-copy-capture` but not `wlr-screencopy`? Does
  `cosmic-settings sound` open the sound page?
- Does Fedora's `ffmpeg-free` also lack the AAC decoder, or only H.264 and HEVC?
- Does `pipewiresrc` take the portal's node id in `path` and the object serial in `target-object` with
  an `fd` set, as the Remember-my-choice flow assumes?
- Does turning on `org.a11y.Status.IsEnabled` persist (on GNOME it appears to be backed by the
  `toolkit-accessibility` setting), and does Chromium watch it after start or read it once?

**Claims whose evidence was a search snippet or memory, used above as working assumptions**

- WirePlumber re-links a stream that has no explicit `--target` when the default source changes (memory).
- `@DEFAULT_MONITOR@` is unsupported by `pw-record`, and `stream.capture.sink` works with `--target`
  (search snippet of one upstream issue).
- GNOME's portal backend has supported restore tokens since 42; Hyprland's since 0.2.0; portal-wlr has
  none (search snippets and a manual page).
- GNOME's `Introspect.GetWindows` refuses ordinary clients; `kdotool` reads the active window on Plasma
  6 Wayland (search snippets).
- The meaning of `STATE_ACTIVE` versus `STATE_FOCUSED`, the GNOME Shell activate bug, and Chromium and
  VS Code accessibility flag behaviour (search snippets).
- The Flatpak filter on the accessibility bus and the `--talk-name=org.a11y.Bus` workaround (search
  snippet).
- `org.a11y.Status.IsEnabled` as the switch toolkits check (memory).
- Ubuntu 24.04's AppArmor restriction of user namespaces and the need for a `bwrap` profile (search
  snippet).
- Fedora's `ffmpeg-free` lacking H.264 and HEVC decoders (search snippets and forum posts).
- The WebExtensions native-messaging portal design (search snippet).
- The exact D-Bus signatures and object paths for the portals in this file. Screenshot, ScreenCast and
  Registry were re-read from the portal reference; OpenURI `OpenDirectory` (version 3, takes an fd, and
  uses `FileManager1.ShowItems`) was too. The rest are from memory.
- `tessdata_fast` sizes; Fedora, Arch and openSUSE Tesseract and AT-SPI package names marked with an
  asterisk; GStreamer's PipeWire plugin package names (memory or snippet).
- Piper's upstream archive and move to a GPL repository (search snippet; used only to justify not
  choosing Piper).
- The `STATE_SHOWING` and `STATE_ICONIFIED` filter for listing frames, `Atspi.Component.scroll_to` and
  `Atspi.Text.set_selection` as the reveal calls, and `spd-say -w` and `-r` (memory; the AT-SPI role
  names `PASSWORD_TEXT`, `DOCUMENT_WEB`, `DOCUMENT_TEXT`, `TEXT` and `FRAME` were checked).

## Sources

Fetched and confirmed:

- sherpa-onnx (runtimes, models, platforms, licence): https://github.com/k2-fsa/sherpa-onnx
- Parakeet-TDT 0.6B v3: https://huggingface.co/nvidia/parakeet-tdt-0.6b-v3
- sherpa-onnx Parakeet int8 packages and timings: https://k2-fsa.github.io/sherpa/onnx/pretrained_models/offline-transducer/nemo-transducer-models.html
- Parakeet export and chunking guidance: https://huggingface.co/csukuangfj/sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8
- Moonshine streaming models: https://huggingface.co/UsefulSensors/moonshine-streaming-tiny and https://github.com/moonshine-ai/moonshine
- sherpa-onnx Moonshine models: https://k2-fsa.github.io/sherpa/onnx/moonshine/index.html ; the constructors on `OfflineRecognizer`: https://raw.githubusercontent.com/k2-fsa/sherpa-onnx/master/sherpa-onnx/python/sherpa_onnx/offline_recognizer.py
- sherpa-onnx 2.0.0 removes espeak-ng and piper-phonemize: https://github.com/k2-fsa/sherpa-onnx/pull/4055
- Registry portal: https://flatpak.github.io/xdg-desktop-portal/docs/doc-org.freedesktop.host.portal.Registry.html ; OpenURI portal: https://flatpak.github.io/xdg-desktop-portal/docs/doc-org.freedesktop.portal.OpenURI.html
- AT-SPI role constants: https://gnome.pages.gitlab.gnome.org/at-spi2-core/libatspi/enum.Role.html
- Landlock ABI notes: https://docs.kernel.org/userspace-api/landlock.html
- Snapcraft `audio-record` interface (not auto-connected): https://snapcraft.io/docs/audio-record-interface
- pypdfium2 API (render is on the page): https://pypdfium2.readthedocs.io/en/stable/python_api.html
- whisper.cpp: https://github.com/ggml-org/whisper.cpp
- faster-whisper: https://github.com/SYSTRAN/faster-whisper
- Whisper large-v3-turbo: https://huggingface.co/openai/whisper-large-v3-turbo
- Vosk: https://github.com/alphacep/vosk-api
- `pw-cat` / `pw-record` manual: https://docs.pipewire.org/page_man_pw-cat_1.html
- Flatpak sandbox permissions: https://docs.flatpak.org/en/latest/sandbox-permissions.html
- Portal API index (Camera, Notification, Background, Registry, OpenURI; no microphone or audio interface): https://flatpak.github.io/xdg-desktop-portal/docs/api-reference.html
- Screenshot portal: https://flatpak.github.io/xdg-desktop-portal/docs/doc-org.freedesktop.portal.Screenshot.html
- ScreenCast portal: https://flatpak.github.io/xdg-desktop-portal/docs/doc-org.freedesktop.portal.ScreenCast.html
- xdg-desktop-portal releases (1.21.0 added `ConfigureShortcuts` and the app-id requirement to GlobalShortcuts, which is older; 1.21.2 added the Screenshot target and ScreenCast `pipewire-serials`): https://github.com/flatpak/xdg-desktop-portal/releases
- xdg-desktop-portal-kde: https://invent.kde.org/plasma/xdg-desktop-portal-kde
- xdg-desktop-portal-cosmic interfaces: https://raw.githubusercontent.com/pop-os/xdg-desktop-portal-cosmic/master/data/cosmic.portal
- xdg-desktop-portal-wlr interfaces and manual: https://raw.githubusercontent.com/emersion/xdg-desktop-portal-wlr/master/wlr.portal and https://raw.githubusercontent.com/emersion/xdg-desktop-portal-wlr/master/xdg-desktop-portal-wlr.5.scd
- grim: https://github.com/emersion/grim
- Wayland protocol support tables: https://wayland.app/protocols/ext-image-copy-capture-v1, https://wayland.app/protocols/wlr-screencopy-unstable-v1, https://wayland.app/protocols/ext-foreign-toplevel-list-v1, https://wayland.app/protocols/wlr-foreign-toplevel-management-unstable-v1
- Kokoro-82M: https://huggingface.co/hexgrad/Kokoro-82M ; kokoro-onnx: https://github.com/thewh1teagle/kokoro-onnx
- Piper licensing: https://github.com/OHF-Voice/piper1-gpl and https://github.com/OHF-Voice/piper1-gpl/blob/main/docs/LICENSING.md
- espeak-ng: https://github.com/espeak-ng/espeak-ng ; speech-dispatcher: https://github.com/brailcom/speechd
- Tesseract releases (5.5.4, 5.5.5 security fixes): https://github.com/tesseract-ocr/tesseract/releases
- RapidOCR: https://github.com/RapidAI/RapidOCR
- PyAV: https://github.com/PyAV-Org/PyAV
- AT-SPI Python stack (use the GI binding, not `pyatspi`): https://gnome.pages.gitlab.gnome.org/at-spi2-core/devel-docs/atspi-python-stack.html
- Chromium accessibility overview: https://chromium.googlesource.com/chromium/src/+/HEAD/docs/accessibility/overview.md
- GNOME accessibility bus has no access control: https://wiki.gnome.org/Projects/GTK/Accessibility
- Newton prototype status: https://blogs.gnome.org/a11y/
- bubblewrap: https://github.com/containers/bubblewrap
- Landlock: https://docs.kernel.org/userspace-api/landlock.html
