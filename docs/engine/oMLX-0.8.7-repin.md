# Bundled engine re-pin: oMLX 0.8.6 to 0.8.7

Why: oMLX published 0.8.7, a hotfix, on 18 December 2026 and took down the 0.8.6 disk images the same day.
Every hosted Mac build that downloads the engine failed on the 0.8.6 pin (404). The owner approved moving
to 0.8.7. Harbor 0.2.3, published that day, carries 0.8.6 inside and is not affected.

This is a risk-triggered change (native integration, memory guard, release pins). It needs an independent
Release Auditor verdict on the exact candidate SHA.

## Upstream changes

Six commits. In the engine's own code:

- `engine/vlm.py`: maps `reasoning_effort` for Mistral Large 5 models.
- `memory_monitor.py`, `scheduler.py`: prices the compressed cache of Qwen4 QSA models at its packed size.
- `patches/mistral_large5/gdp.py`: uses less memory on long prompts, for that model only.
- `admin/routes.py`: the same model's reasoning levels in oMLX's own admin page.

None of these paths runs for the Gemma models Harbor offers. Three bundled packages also move:
python-multipart 0.0.36 to 0.0.37, starlette 1.10.0 to 1.11.0 and typer 0.29.4 to 0.29.5.

## Per patch

All overlay edits apply unchanged, each with its pinned count, and every output parses. Seven of the eight
patched files are identical upstream. `engine/vlm.py` (3 edits) changed only as described above, away from
the edited lines.

## Pins

- `engine.lock.json`: 0.8.7, tree `80176972…9f66b`, from `engine.py lock` on the app in the verified disk image.
- `engine-source.json`: `v0.8.7`, `oMLX-0.8.7-macos26-27.dmg`, 405687208 bytes, SHA-256 `61cf3c0f…d6131`.
  The disk image was downloaded and matches GitHub's digest; the app's Developer ID signature (team
  PSK5Q5T46L) verifies.
- The interpreter's entitlements and upstream's NOTICE are the same as 0.8.6's.
