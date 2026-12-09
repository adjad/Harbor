# Bundled engine re-pin: oMLX 0.8.5 to 0.8.6rc1

Why: the owner chose the latest oMLX release for Harbor 0.2.1. That is v0.8.6rc1 (published
7 December 2026, not marked a pre-release on GitHub), and `/Applications/oMLX.app` had already
updated itself to it (build 4147), so the 0.2.1 release build failed closed on the 0.8.5 pin
("oMLX source does not match engine.lock.json"). Everything here was computed read-only from
`/Applications/oMLX.app`. The engine was never started, no model was loaded, and no GPU work ran.

This is a risk-triggered change (native integration, memory guard, release pins). It needs an
independent Release Auditor verdict on the exact candidate SHA before any release.

## Baseline

The 0.8.5 inputs were rebuilt from the installed Harbor 177 bundle (`Contents/Resources/engine`,
the overlaid 0.8.5 engine) by reversing each edit. All five changed files matched their pinned 0.8.5
`input_sha256` exactly, so every 0.8.6rc1 change below was read as a real diff against 0.8.5.

## Per patch

All 63 overlay edits apply unchanged, each with its pinned count, and every output parses.

- `__init__.py`, `patches/gemma4_verify_attention.py` and `patches/gemma4_verify_kernel.py` are
  byte-identical upstream. No change.
- **`engine/vlm.py` (3 edits): unchanged.** Upstream adds Qwen 4 MoE reasoning-effort aliases
  (`_apply_qwen4_moe_reasoning_mode`), called from the template thinking-mode helper. No load path
  changed.
- **`engine_pool.py` (24 edits): unchanged.** Upstream moves the abort-before-unload code into
  `_abort_requests_for_unload`, and `_stop_and_unload_engine` now aborts active requests and waits
  up to 5 s for them to drain before it stops the engine. No start site, admission step or
  `bind_start` placement changed.
- **`patches/mlx_lm_mtp/batch_generator.py` (4 edits): unchanged.** Upstream reworks MTP
  verification (a dense rescore of draft candidates through a row view of the head weight, a
  simpler `_verify_stochastic`, a commit-boundary helper). No hunk touches the four wrapped sites.
  These are new MLX operations on the MTP path; see Risks.
- **`process_memory_enforcer.py` (12 edits): unchanged.** Upstream lets a hard-pressure poll ask the
  schedulers to clear the Metal cache when that alone would bring usage under the hard line
  (`relieves=`), remeasuring the pool after the image-cache clear.
- **`server.py` (14 edits): unchanged.** Upstream adds Qwen 4 grammar compilation and reasoning
  parser selection, counts tool-call markup seen by the thinking filter as a tool call when the
  thinking parser finishes, and the model-load endpoint no longer reports a model "ok" while it is
  pending unload. There are no new engine start sites.

## Pins

- `engine.lock.json`: 0.8.6rc1, tree `f803ea84…c694`, minimum macOS 26.2, from
  `engine.py lock --app /Applications/oMLX.app --force`.
- `engine_guard/manifest.json` and the five changed patch files: input and output hashes
  recomputed from the installed files, and `upstream_tree_sha256` moved to the new tree.
- `engine-source.json`: `v0.8.6rc1`, `oMLX-0.8.6rc1-macos26-27.dmg`. Size 402849115 and SHA-256
  `409b8dfa…97f1c` are taken from GitHub's release asset metadata. The DMG itself was not downloaded.
- `tests/test_engine_packaging.py`: the asset URL now points at v0.8.6rc1.
- The interpreter's entitlements are the same as 0.8.5's (JIT, unsigned executable memory,
  disabled library validation, and the audio input that Harbor leaves out).
- THIRD_PARTY_NOTICES.md, docs/build-release.md, docs/export-compliance.md and the Linux design
  notes name the new version.

## Risks for the Auditor

1. **A release candidate.** 0.8.6rc1 is upstream's first build of 0.8.6. Harbor 0.2.1's own
   Simulation QA runs on it at build time, but no real model has run on it inside Harbor.
2. **New MTP operations.** The real-GPU kernel test and `scripts/engine_smoke.py` were not run
   (they start the engine). The hosted Metal threadgroup check runs on the pull request.
3. **Unload now waits up to 5 s** for active requests after asking them to abort. Harbor's Unload in
   Settings and the memory guard's evictions can take that much longer.
4. **New network features stay off.** 0.8.6rc1 adds an HTTPS listener (`settings.tls`, off by
   default: `TLSSettings.enabled = False`) and multi-Mac inference (`distributed_inference_enabled`,
   off by default, plus a separate `omlx cluster` command Harbor never runs). Harbor turns on
   neither: it starts the engine with `serve --host 127.0.0.1` (`service/engine/manager.py`,
   `EngineManager.command`) and writes `"server": {"host": "127.0.0.1", ...}` into the engine's own
   `settings.json`, with no `tls` or `distributed_inference_enabled` key, so both keep oMLX's
   defaults and the engine listens on this Mac only.
5. **Pre-existing failure.** `tests/test_bundled_engine_startup.py::test_leftover_engine_is_not_probed_first`
   failed on 0.8.4 and 0.8.5 alike; it is unrelated to the pin.
