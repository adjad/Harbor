# Harbor UI/backend performance

This doc covers the speed of the app's own backend: start-up, the notch's reads, polling and
idle cost. It does not cover the model: every number here uses a stub engine that answers
instantly, so model time is left out on purpose.

## How it is measured

`scripts/perf/` measures the service the app runs, using invented data only:

- `stub_engine.py` stands in for oMLX on port 8779. It reports every configured model as
  loaded and streams a fixed reply. No model is loaded.
- `isolated_service.py` runs the real `service.main:app` on port 8775. HOME and
  HARBOR_HOME point at a throwaway folder (it refuses the real home and `~/.moe`), and
  the Keychain reads are switched off. These are refused by path or by name: the Keychain
  CLI, the oMLX CLI, osascript, open, say, shortcuts, launchctl, anything under
  /Applications, and any shell. Ports 8000, 8765 and 8766 are refused too.
- `measure.py` seeds the sandbox persona plus a bulk inbox: about 2,000 mail headers,
  600 bodies, 1,500 messages, 170 events and 40 reminders. It then measures:
  - import time;
  - cold start to the app's ready probe (`/mode`) and to `/health`;
  - the first and the warm time of each route the notch reads;
  - the Day-refresh burst;
  - a `/mode` probe timed while slow reads run;
  - Ask's time to the first event and the first text;
  - idle CPU and memory, both alone and with the app's idle polls.

  It refuses to start if either port is already in use.
- `report.py` prints the before/after table.

```sh
python scripts/perf/measure.py --bytecode none --out before.json           # as shipped before
python scripts/perf/measure.py --bytecode checked-hash --out after.json    # with this change
python scripts/perf/report.py before.json after.json
```

`--bytecode` reproduces what the app has on disk. The app runs the backend with
`PYTHONDONTWRITEBYTECODE=1` (BackendManager.backendEnvironment), and the build used to
ban `.pyc`. So the shipped app had no bytecode at all, and every start recompiled the
service, the stdlib and every dependency in memory.

## Results

- Machine: Apple silicon, the shipped Python 3.13 runtime and requirements, with the
  user's own Harbor and oMLX running in the background. The load average was 2.5 to 4.7
  during both runs.
- Before: origin/main eb471f4.
- After: this branch.
- Each figure is the median (p95) of 6 cold starts, 3 first-call runs, 30 warm calls per
  route, 15 bursts, 40 probes and 5 Ask turns.

| Measure | Before | After | Change |
|---|---:|---:|---:|
| `import service.main` | 1,385 ms (1,418) | 480 ms (491) | −65% |
| Cold start to the ready probe (`/mode`) | 1,987 ms (2,007) | 876 ms (903) | −56% |
| Cold start to `/health` | 1,993 ms (2,014) | 883 ms (912) | −56% |
| Needs you (`/assistant/attention`), warm | 185 ms (195) | 60 ms (64) | −68% |
| Needs you, first call after start | 190 ms (191) | 61 ms (65) | −68% |
| Day plan (`/assistant/today`), first call after start | 63 ms (76) | 45 ms (45) | −28% |
| Day-refresh burst (8 parallel reads) | 202 ms (204) | 79 ms (81) | −61% |
| 4× Needs you + 4× Day plan at once, per read | 546 ms (896) | 265 ms (343) | −51% |
| Idle service memory (RSS) | 140 MB | 121 MB | −19 MB |
| Idle CPU with the app's idle polls (42 requests a minute) | 0.57% | 0.35% | |
| Ask: POST `/agent` to the first text (stub model) | 26 ms | 25 ms | no change |
| Every other notch read, warm | 0.5–12 ms | 0.5–12 ms | no change |

The per-route rows are in the PR body.

The one figure that got worse needs a note: `/mode` while 4 Needs-you and 4 Day-plan reads
all run together. Its median improved (1.6 → 1.5 ms), but its p95 rose from about 5 ms to
about 15 ms.

A longer probe that covered the whole heavy period explains this. The `/mode` requests
stall for about the same total time in both (about 175 ms before, about 200 ms after), and
the worst single stall is lower after (72 → 42 ms max). The heavy reads now finish in
about 1.2 s instead of about 2.4 s, so the same stalls land in half the time, and a larger
share of the probes meets one. The bisect pins it on the `mass_mail_filter` change, which
only removes work. These stalls come from GIL hand-off between the threadpool's CPU-bound
reads, not from the response encoding: the Day plan is 56 KB and encodes in 0.16 ms. The
everyday case is one Day refresh, and its `/mode` probe was unchanged (1.1 vs 1.3 ms
median).

## What changed

1. **Bytecode in the signed bundle** (build-support/pipeline.py `compile_bytecode`).
   - The build compiles the backend's `service/` and its venv's `lib/` to `.pyc` beside
     each source. It uses PEP 552 checked-hash bytecode, so a `.pyc` whose source differs
     is never used.
   - The paths are written as `Harbor.app/Contents/Resources/backend/...`, so the `.pyc`
     holds no build-host paths. When the module is imported, Python rewrites that name to
     the file's real path, so tracebacks still show the source lines. `pipeline_checks.py`
     tests this.
   - Codesign seals the files like any other resource. `validate_structure` still rejects
     every other `.pyc` or `__pycache__`: timestamp or unchecked bytecode, one without its
     source, one outside the backend, or one not in `__pycache__`.
   - Tests, idle/tk/turtle and pip/setuptools are skipped, as are the packages that are
     large and only imported when used: sympy, mpmath, coremltools, numpy and
     huggingface_hub.
   - This is most of the start-up win.
   - It adds about 45 MB to the unpacked backend: 2,375 `.pyc` files, 222 → 267 MB.
2. **Needs you stops repeating its own work.** It reads the same cached mail and messages
   on every call.
   - `daily_workspace.important_email_rows` classifies each mail line once per mail
     snapshot (`_request_lines`), like the Messages memo in `imessage_tools`. Only the
     latest call's lines are kept.
   - `mass_mail_filter` judges each listed row once.
   - `exclusions.screen` keeps a bounded memo of up to 4,096 verdicts. The key holds a
     digest of the text, never the text itself, plus every other input: sender,
     conversation, source, contact_ok, the user's own account domains, which are read
     once per call, and the rule set.
   - `attention_runner.capture_sources` adapts a row on its own only when there is school
     mail to match.
   - Each is checked against the unchanged definition in
     `tests/test_mail_attention_reuse.py`.

## Measured, not changed

- **Polling.** With the notch closed, the app makes about 42 requests a minute:
  - `/mode` and the two privacy pings every 5 s;
  - the activity lease every 15 s;
  - the Day every 30 s.

  The first two add under 0.2% of one core on top of the idle service, at under 2 ms each.
  The Day was the exception once a mailbox had filled up: on 2026-12-16, with real mail and
  texts, one build took 3.5 to 4 s of processor time, every 30 s while the Mac was in use.
  The app now first asks `/assistant/today/changed` (`service/assistant/day_changes.py`, about
  6 ms on an invented 400 emails and 6,000 texts, against 1.3 s for a build) and builds the Day only when
  something it reads changed, when the notch opens, and at least every 5 minutes.
- **The remaining ~480 ms of import.** It is mostly FastAPI (76 ms), pypdf (24 ms), and
  the router, model-only and temporal-fact regexes, which compile at import. Those
  regexes serve every Ask turn, so loading them lazily would only move the cost to the
  first question.
- **Ask overhead outside the model.** It is about 1.5 ms to the first event and about
  25 ms to the first text with an instant model. Nothing worth changing.
- **The Swift app** (launch, tab switch, main-thread hangs) was not measured live.
  Launching a second Harbor beside the user's running one is not safe. No Swift code
  changed here; the only Swift edit is a comment.
- **The bundled engine** prunes its own `.pyc` (engine_build). It is untouched.
