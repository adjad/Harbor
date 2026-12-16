# Voice, meetings and text in pictures on Linux

What Harbor uses, why, and what was measured. The code is in `service/linux/voice`, the screens
belong to `linux/harbor_shell`.

Everything here runs on the computer. No model is in the package: each is a download the person
starts, pinned by revision, size and SHA-256 (`models.py`, `ocr.py`).

| For | Uses | Download | Memory while used | Licence |
|---|---|---|---|---|
| Hearing, English | Moonshine v2 base | 141 MB | about 470 MB | MIT |
| Hearing, 24 other European languages | Parakeet TDT 0.6B v3, 8-bit | 671 MB | about 1.4 GB | CC-BY-4.0, credit to NVIDIA |
| Reading aloud, English | Kokoro 82M v1.0, six voices | 366 MB | about 690 MB | Apache-2.0 |
| Reading aloud, no download | speech-dispatcher, the system voice | none | not Harbor's | the distribution's |
| Text in pictures | the distribution's Tesseract, with `tessdata_fast` | 4 MB for English | 123 MB | Apache-2.0 |

The hearing model follows the computer's language. A language neither model knows gets English.
Each model runs in its own process (`worker.py`), which starts on first use and ends after 90 s
without work, so nothing is held while the chat model needs the memory.

## Hearing: what was measured

A hosted CI computer with 4 threads, generated speech only: 22 sentences, two American and two
British voices. "Noisy" is hiss 10 dB below the voice; "quiet" is the voice at 2% of its level.
"Speed" is seconds of work for each second of speech. CI gives each job a different CPU, so
speeds within about a factor of two say little.

| Model | Words wrong: clean, noisy, quiet | Speed | Memory | Download |
|---|---|---|---|---|
| **Moonshine v2 base, English** | 0.9%, 1.4%, 0.4% | 0.02 | 470 MB | 141 MB |
| Moonshine v2 tiny, English | 1.7%, 5.3%, 2.4% | 0.02 | 336 MB | 44 MB |
| Parakeet 110M, English | 2.9%, 3.5%, 3.3% | 0.03 | 691 MB | 137 MB |
| Parakeet TDT redux | 3.2%, 3.9%, 3.3% | 0.05 | 1401 MB | 671 MB |
| **Parakeet TDT v3, 25 languages** | 3.6%, 3.9%, 2.0% | 0.09 | 1390 MB | 671 MB |
| Nemotron 3.5 streaming, 560 ms | 8.1%, 10.4%, 36.1% | 0.26 | 1078 MB | 682 MB |
| Nemotron 3.5 streaming, 320 ms | 8.0%, 9.6%, 36.3% | 0.38 | 1052 MB | 682 MB |
| Fast Conformer streaming, English | 9.0%, 9.2%, 73.7% | 0.07 | 344 MB | 137 MB |

- **These are best cases.** Generated speech is clearer than a person in a room, and no real voice
  was measured. Other languages than English were not measured at all.
- A part of every figure is spelling, not hearing: "5:00" for "5", "Summarise" for "Summarize".
- The streaming models often lost the first word of a clip that begins at once.
- Moonshine tiny made up words for hiss and hum. The two chosen models did not.
- Two threads are fastest on these 4-thread computers; four are slower (`engine.threads`).

The chosen models are not streaming ones, but they are so much faster than speech that the clip is
heard again about every 0.6 s while the person talks, and the words appear live. Sound over 25 s is
cut at a quiet place.

Moonshine's other languages are under a non-commercial licence, so Harbor does not offer them.

## Reading aloud: what was measured

| Voice | Speed | One sentence | Memory | Download |
|---|---|---|---|---|
| **Kokoro v1.0, full** | 0.21 | 0.67 s | 687 MB | 366 MB |
| Kokoro v1.0, 8-bit | 0.98 and 1.23 | 2.9 to 4.0 s | 539 to 570 MB | 157 MB |
| Supertonic 3, 8-bit | 0.18 | 0.67 s | 349 MB | 145 MB |

8-bit Kokoro barely keeps up with speech, or doesn't. Supertonic is smaller, but its weights are
under an OpenRAIL licence, which restricts use.

**No espeak-ng.** It is GPL, and most open voices need it to know how words sound. Harbor works that
out itself (`g2p.py`) from Kokoro's own word lists, with rules for endings, joined words, initials
and unknown words, and hands Kokoro the sounds. An unknown word is therefore sometimes said wrongly:
for words left out of the list on purpose, the rules alone gave a quarter exactly right and most
sounds right in the rest.

Harbor's voices are English only. Text in another language goes to the system voice.

## On real devices

`.github/workflows/linux-voice.yml` runs the real models on Ubuntu 24.04 with PipeWire, a pretend
microphone and pretend speakers (`tests/linux/voice`). It runs by hand, and on pushes and pull requests
that touch voice's code; it isn't a required check. The models are downloaded there, on the runner,
each file pinned by SHA-256. Nothing is stood in for: a window listens for Harbor's events and the
card's report says the sign can be drawn, and the tests check that each speech process ran in
Harbor's sandbox (`sandbox.speech`; the form it found is in the run's numbers) without the session bus, the display, keys or
proxies. A report that the sign can be drawn nowhere stops a question at once.

These numbers were measured before the voice code was split into its four pull requests (run
48835420258); the run after that merge will replace them:

| | |
|---|---|
| Ask by voice | right words; shown 7 times while talking; the question was ready 1.3 s after the last word, 1 s of which is the pause that ends it |
| Read aloud | heard back with no wrong word; first sound after 1.8 to 2.2 s with the voice not loaded yet |
| Meeting, both sides | both people's words in the transcript; done 1.0 s after Stop |
| Meeting, microphone only | right words, and nothing of the computer's own sound |
| Text in a picture | no wrong word; 0.5 to 0.7 s a page, inside the document reader's sandbox |
| System voice | quiet 0.4 s after Stop, as heard at the speakers |
| An old `.doc` file | read in 0.15 s, in the same sandbox |

Not tried: a real microphone, a real voice, Bluetooth, PulseAudio without PipeWire, any other
distribution.

## The system voice

Harbor speaks to speech-dispatcher over its own connection (`system_speech.py`), not through
`spd-say`. Measured on Ubuntu 24.04, how long the talking went on after being told to stop:

| Way | Quiet after |
|---|---|
| `spd-say --stop`, or ending `spd-say` | 12 s: the whole text is read out |
| `spd-say --cancel` | 0.14 s, but a screen reader loses what it had waiting |
| **`CANCEL SELF` on Harbor's own connection** | 0.01 s, and only Harbor is quiet |

## Old Word files

`.doc` is read by a small reader of Harbor's own (`olddoc.py`), Word 97 to 2003. LibreOffice was
tried first: it can't start without a local socket, which the document sandbox forbids. Text deleted
with tracked changes is still in such a file and is read too, and an empty table cell looks like the
end of its row. Word 95 and older files are refused with a sentence.

## Text in pictures: why the distribution's Tesseract

The ready-made Python package (`tesserocr`) carries JBIG-KIT, which is GPL-2.0, so it can't be in
Harbor's package. The distribution's `tesseract` program can simply be run, and gets its own security
updates. Harbor decodes the picture itself and gives Tesseract bare pixels.

## Devices

Harbor runs the sound system's own programs: `pw-record` and `pw-play`, or `parec` and `pacat`.
PipeWire 1.4 and later need `--raw` for bare samples; earlier ones, such as Ubuntu 24.04's, refuse it
and always use bare samples. PipeWire before 0.3.65 can't do either.

## Doing it again

`.github/workflows/linux-voice-bench.yml` measures each model in a job of its own
(`scripts/linux_voice_bench.py`), on a hosted runner: it runs by hand or when the bench changes, and
each candidate model is pinned by SHA-256 in the script. The streaming models were taken out after they lost; the script
that measured them is at commit 791daf56.
