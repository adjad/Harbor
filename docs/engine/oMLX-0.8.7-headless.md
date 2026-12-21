# Bundled engine re-pin: oMLX 0.8.7, headless

Why: to make the download smaller. The bundled engine was 949 MB on disk (about 303 MB zipped).
Harbor only uses oMLX as a model server, so the engine now ships without the browser dashboard and
without the packages and data behind features Harbor never calls. The same 0.8.7 release and disk
image are used; only the selection changed.

This is a risk-triggered change (release pins, memory guard overlay manifest). It needs an independent
Release Auditor verdict on the exact candidate SHA.

## What is left out

`build-support/engine-prune.json` gains 57 `drop` entries and a new `drop_paths` map. Each entry
records why it goes.

- Packages: `mistral_common`, the text-to-speech phonemizer and Chinese normalisation stack (`babel`,
  `pycountry`, `language_tags`, `csvw`, `segments`, `rdflib`, `jieba`, `pypinyin`, `cn2an`, …), audio
  feature extraction (`sklearn`, `librosa`, …), live audio I/O and VAD, oMLX's web tools (`lxml`,
  `bs4`, `primp`, `ddgs`), `cryptography` (TLS certificates), `llguidance`, `kernels`, `cohere_melody`,
  cluster discovery (`zeroconf`), oMLX's MCP client, quantisation and eval tooling.
- Orphaned metadata: `scikit_learn`, `python_pptx`, `pdfminer_six`, `opencv_python` and
  `beautifulsoup4` dist-info folders, whose packages are dropped under another import name. They had
  been shipping and claiming the package was there; they also leave the licence notice.
- Paths: `omlx_web` (dashboard), `omlx/eval`, the oQ/oQe calibration data, `py/lib/libpython3.11.dylib`
  (the interpreter is statically linked), Tcl/Tk, tkinter, IDLE, turtledemo, ensurepip, lib2to3 and
  pydoc data.

Kept on purpose: `omlx/admin` (Harbor signs in to its JSON API for model settings and downloads),
`mlx_vlm` and `mlx_audio` (Gemma 4 loads as a vision model; voice goes through its audio encoder),
`scipy` (resamples audio that isn't 16 kHz), `hf_xet`, `httpcore`, and soundfile's `licensing/` notes.

## Code

- `engine.py`: supports `drop_paths`. It refuses unsafe entries and any entry that would remove a
  required piece or a guard overlay target or addition. It refuses a kept symlink that points into a
  dropped path. `ENGINE.json` records `dropped_paths`, and `validate_structure` no longer requires
  `omlx_web` when it was dropped on purpose, and refuses any dropped path that reappears.
- `engine_licenses.py`: the notice mentions the dashboard's vendored JavaScript only when `omlx_web` ships.
- `service/engine/mode.engine_dashboard()`: the engine API reports `admin_url: null` and the setup
  guide `""` for a built-in engine without a dashboard. The app hides "Open engine settings" in that case.

## Pins

- `engine.lock.json`: 0.8.7, tree `2a838c51…0ac99` (was `80176972…9f66b`), from `engine.py lock` on
  the same app. Before re-locking, the old code reproduced the old tree exactly from that app.
  Minimum macOS stays 26.2.
- `engine_guard/manifest.json`: only `upstream_tree_sha256` moves to the new tree. No patched file is
  pruned, and every patch input, output and addition hash is unchanged.
- `engine-source.json`: unchanged.

## Evidence

- Staged with `release=True` against the new lock. `validate_structure` and the licence gate pass,
  and the notice lists 97 packages. The engine is 607 MB on disk.
- `scripts/engine_smoke.py` on gemma-4-E4B-it-oQ4e-mtp plus Qwen3-Embedding-0.6B: chat and
  embeddings pass.
- Live probe on the staged engine: chat, streaming, tool calls, JSON-schema output, image input,
  voice input at 16 kHz and 44.1 kHz, admin sign-in and model-settings PUT, a Hugging Face
  download through the admin API, and embeddings all pass. No tracebacks in the engine log.
- Not exercised (their packages are gone, so these routes now fail if called): text-to-speech,
  realtime audio, oMLX web search and fetch, MCP, multi-Mac clustering, TLS, ModelScope downloads,
  oQ quantisation, and the dashboard's accuracy benchmarks. Rerank was not exercised (no rerank
  model installed); run `engine_smoke.py --rerank-model` before relying on it.
