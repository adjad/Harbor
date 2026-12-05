# Bundled engine re-pin: oMLX 0.8.4 to 0.8.5

Why: the user's standing rule is that the bundled engine follows the installed oMLX, and `/Applications/oMLX.app` updated itself to 0.8.5. A preview build failed closed on the old pin ("oMLX source does not match engine.lock.json"). Everything here was computed read-only from `/Applications/oMLX.app`. The engine was never started, no model was loaded, and no GPU work ran.

This is a risk-triggered change (native integration, memory guard, release pins). It needs an independent Release Auditor verdict on the exact candidate SHA before any release. A preview build may use it first.

## Baseline

The 0.8.4 inputs were rebuilt from the installed Harbor 165 bundle (`Contents/Resources/engine/omlx`, the overlaid 0.8.4 engine) by reversing each edit. All eight matched their pinned `input_sha256` exactly, so every 0.8.5 change was read as a real diff against 0.8.4.

## Per patch

- `process_memory_enforcer.py`, `patches/gemma4_verify_attention.py` and `patches/gemma4_verify_kernel.py` are byte-identical upstream. No change.
- **`__init__.py`: ported.** 0.8.5 adds `MLX_METAL_RESIDENCY_REFRESH_INTERVAL_MS=1000` directly under the `AGX_RELAX…` line that the kernel-guard edit anchors on. The old edit still matched, but the guard's `try/except` would have landed between the two, and upstream's line would have become the body of the `except`. The anchor now includes both upstream lines, so the guard block follows them and upstream's residency refresh is kept as upstream ships it.
- **`engine/vlm.py` (3 edits): unchanged.** The encoder attach is still after `_inject_tool_calling` and before `_loaded = True`, and detach is still first in `stop()`. New upstream code: an ERNIE 5.5 loader inside `start()` (still bound), a prompt-prefix token cache, a Gemma 3 prefill patch, and a request-time `vision_tower` check.
- **`engine_pool.py` (24 edits): unchanged.** Admission order, `bind_start` placement and the `GuardEvidenceUnavailable` re-raise are as on 0.8.4. `_start_engine`, `_unload_engine`, `_stop_and_unload_engine` and `_unloading_models` (still a dict of tasks) are unchanged upstream. New upstream code:
  - a Transformers (PyTorch MPS) engine, off by default;
  - Splash context fitting through `restart()`;
  - ERNIE 5.5 MTP draft bytes in the size estimate (a larger estimate, the safe direction).
- **`patches/mlx_lm_mtp/batch_generator.py` (4 edits): unchanged.** No upstream hunk touches the wrapped sites. Upstream now allows single-row MTP on grammar-constrained requests, which doesn't affect the fallback edits.
- **`server.py` (14 edits): unchanged.** There are still exactly three `start_bound` sites and no bare engine `.start()`.

## Start sites

Every new model-loading path in 0.8.5 runs inside an engine `start()` that `bind_start` replaces: Transformers LLM, Embedding and Reranker; Splash `restart`; the ERNIE loader; dflash and embedding weight loads. The guard's `loaded_state` allow-list makes `TransformersLLMEngine` and `SplashEngine` fail closed, as Splash already did on 0.8.4. No new path loads a model outside the guarded pool and server paths. Every private attribute the guard reads still exists.

## Pins

- `engine.lock.json`: 0.8.5, tree `3f26c4cf…d1c2`, minimum macOS 26.2, from `engine.py lock --app /Applications/oMLX.app`.
- `engine_guard/manifest.json` and the five changed patch files: hashes recomputed. A full `engine_guard_overlay.apply` onto a copy of the 0.8.5 tree verified all 11 outputs.
- `engine-source.json`: `v0.8.5`, `oMLX-0.8.5-macos26-27.dmg`. Size 396337312 and SHA-256 `fde2a188…9e39` are taken from GitHub's release asset metadata. The DMG itself was not downloaded.
- `tests/test_engine_packaging.py`: the asset URL now points at v0.8.5.

## Packages

- New in the tree: `kernels` 0.19.1 (Apache-2.0, now required by `transformers` 5.25.1) and `tomlkit` 0.15.3 (MIT). Both are permissive, so `engine-licenses.json` needs no review entry.
- Bumped: `transformers` 5.22.2→5.25.1, `httpx`, `uvicorn`, `huggingface_hub`, `cryptography` and a few more.
- The MLX label is still 0.32.5, but its binaries differ in size from the 0.8.4 copies.

## Risks for the Auditor

1. **mlx native binary changed.** The real-GPU kernel test (`test_real_kernels_on_this_gpu_with_a_448_thread_cap`) and `scripts/engine_smoke.py` were not run. They start the engine.
2. **Transformers engine (off by default; no PyTorch ships).** The pool records `runtime_settle_size = 0` for it, because MLX doesn't count MPS buffers. The guard's own `current` includes the physical footprint, so admission still sees the memory.
3. **New admin-gated PyPI download route** (`torch_runtime.py`, `/api/transformers-runtime/download`). Torch is pinned by SHA-256; "latest transformers" is not. Confirm Harbor never exposes or calls it.
4. **Pre-existing failure.** `tests/test_bundled_engine_startup.py::test_leftover_engine_is_not_probed_first` fails on 0.8.4 and 0.8.5 alike. Unrelated to this re-pin.
