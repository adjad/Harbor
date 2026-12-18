# Bundled engine re-pin: oMLX 0.8.6rc1 to 0.8.6

Why: Harbor's bundled engine follows the owner's installed oMLX. `/Applications/oMLX.app` updated
itself to 0.8.6 (published 18 December 2026, upstream's stable release of the rc1 Harbor 0.2.1 and
0.2.2 carry), so the 0.2.3 release build stopped on the rc1 pin ("oMLX source does not match
engine.lock.json"). Everything here was computed read-only from `/Applications/oMLX.app`.

This is a risk-triggered change (native integration, memory guard, release pins). It needs an
independent Release Auditor verdict on the exact candidate SHA before any release.

## Per patch

Upstream has 199 commits between the two tags. All 63 overlay edits apply unchanged, each with its
pinned count, and every output parses.

- `__init__.py`, `patches/gemma4_verify_attention.py`, `patches/gemma4_verify_kernel.py`: identical
  upstream.
- `process_memory_enforcer.py` (12 edits): one log message reworded.
- `engine_pool.py` (24 edits): adds an optional single-model mode (off by default), settings for other
  model families, and one shared alias lookup.
- `engine/vlm.py` (3 edits), `patches/mlx_lm_mtp/batch_generator.py` (4 edits), `server.py` (14 edits):
  larger upstream changes around the edited lines; see the Auditor's review.

## Pins

- `engine.lock.json`: 0.8.6, tree `53f4e102…7ed0`, from `engine.py lock --app /Applications/oMLX.app --force`.
- `engine_guard/manifest.json` and the five changed patch files: hashes recomputed from the installed files.
- `engine-source.json`: `v0.8.6`, `oMLX-0.8.6-macos26-27.dmg`. Size 404197354 and SHA-256
  `6f50e3e1…d6009` are taken from GitHub's release asset metadata. The DMG itself was not downloaded.
- The interpreter's entitlements are the same as 0.8.6rc1's.

## Upstream defaults to know about

- The engine's `model_settings.json` format moves from version 3 to 4. Harbor keeps the version a file
  already has, and 0.8.6 loads older ones.
- New `logging.save_to_disk` (on by default, as before) and `single_model_mode` (off by default).
  Harbor sets neither.
