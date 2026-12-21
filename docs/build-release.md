# Harbor build and release

The build creates an **ad-hoc sealed local candidate** containing the Swift app,
tracked backend source and resources, and a relocatable Python runtime. It never
installs or launches Harbor. By default oMLX and its models remain separately installed
runtime prerequisites; a release may opt into the bundled engine described below.
Ad-hoc sealing carries no team identity and is not notarization, so a candidate is
still not a Developer ID signed or notarized release.

## Local commands

Run from a full Git checkout on Apple Silicon macOS with Python 3.9+ and Apple
Command Line Tools. Source builds target macOS 14 or newer. CI additionally
requires the exact Xcode and Swift versions in `build-support/toolchain.json`.
The driver records the actual compiler, SDK, OS, and whether strict checking ran.

```sh
./scripts/harbor-build all --dry-run
./scripts/harbor-build doctor
./scripts/harbor-build bootstrap
./scripts/harbor-build test
./scripts/harbor-build swift
./scripts/harbor-build preview
./scripts/harbor-build all
./scripts/harbor-build verify --output dist/<candidate-directory>
```

`all` requires committed, clean source and refuses to reuse an output directory.
`--allow-dirty` permits a development preview, explicitly marked in its metadata
and QA report; it is never release eligible. `--test-python` supports test auditing
with an existing interpreter and cannot be used to package an app. `swift` runs
all native fixture contracts and a release-mode Swift compilation.

`preview` is the fast path for local installs: it runs the same Swift release
build, bundle assembly, dependency bundling, ad-hoc signing, structure/native
validation and relocated-backend smoke as `all`, but skips Simulation QA, the
native/browser peer gates, benchmark contracts and distribution-evidence
validation. It accepts a dirty tree implicitly and writes
`dist/<version>-<build>-<commit>-preview/` with a `-preview` ZIP, `HarborPreviewBuild`
set in Info.plist, and `preview: true` in provenance. `verify`, `release` and
`release-ad-hoc` refuse preview artifacts. Use `all` for anything that may ship.

`--jobs N` sets how many Simulation QA gates run at once (`test`, `swift`, `all`).
The default is one per CPU; `--jobs 1` is the original sequential run. Each gate
keeps its own process, temporary `HARBOR_HOME`/HOME and the same outer sandbox, so
concurrency changes neither isolation nor the report: results are listed in
selection order with the same schema, totals and failure rules at any `--jobs`.
Native compile-then-contract gates run as one ordered chain on a single worker.
Modules with real-socket peer attestation under a fixed readiness time budget
(`RUN_ALONE_TESTS`, currently `tests/test_runtime_peer.py`) run alone after the
concurrent gates finish, so CPU contention cannot turn that budget into a false
failure; the slowest known modules are queued first (scheduling only).
`scripts/run_simulation_qa.py --jobs N` and
`scripts/test_replay_failure_fixes.py --jobs N` accept the same option.

`./scripts/package_app.sh` delegates to `harbor-build all`. It does not install the
result. All generated files stay under `.harbor-build/` and `dist/`, except temporary
QA fixtures and reports that are removed after textual evidence is copied into
`.harbor-build/run-*/`. Neither generated directory belongs in Git.

## Bundled engine

The bundled oMLX engine is opt-in. Pass `--engine-app` to a build command to stage
the pruned server from a genuine, signed oMLX release:

```sh
./scripts/harbor-build preview --engine-app /Applications/oMLX.app
./scripts/harbor-build all --engine-app /Applications/oMLX.app
```

`--fetch-engine` does the same for the pinned release without a local oMLX.app: it downloads
the asset named in `build-support/engine-source.json` (official GitHub release URL only, TLS
validated, https-only redirects, bounded size and time), refuses it unless its size and SHA-256
match the pin, mounts it read-only, verifies the app's Developer ID signature and team, stages the
engine, and always unmounts (`.harbor-build/engine-cache/` keeps the verified image; an offline build
needs it cached). It is mutually exclusive with `--engine-app`. CI passes `--fetch-engine` in every
build command (PR preview, full, release rebuild, ad-hoc rebuild), so a release made by CI carries
the engine. Moving to a new oMLX release means updating `engine-source.json`, re-running
`engine.py lock` and refreshing the licence file together.

The staged engine is headless: it runs the model server and the admin JSON API Harbor signs in
to (model settings, Hugging Face downloads), and nothing else. `build-support/engine-prune.json`
lists what is left out: `drop` names top-level site-packages entries (text-to-speech, web tools,
clustering, quantisation, alternate tokenizers and grammar backends), and `drop_paths` names
files and directories under `py/`, `omlx/` and `omlx_web/`. Those cover the browser dashboard
(`omlx_web`, so the engine has no `/admin` page and Harbor shows no link to one), oMLX's eval
datasets, quantiser calibration data, the unused `libpython3.11.dylib` and Tcl/Tk, tkinter, IDLE,
ensurepip, lib2to3 and pydoc data. `engine.py` refuses a drop path that would remove a piece the
engine, the manager or the guard overlay needs, and `ENGINE.json` records both lists. The list was
checked against a runtime import trace of every route Harbor calls and must be re-validated with
`scripts/engine_smoke.py` whenever the engine moves. scipy stays: `mlx_audio` resamples with it
any audio that isn't 16 kHz.

Release builds require the reviewed source pin at
`build-support/engine.lock.json`. Create it from the exact oMLX app intended for
the release with:

```sh
python build-support/engine.py lock --app /Applications/oMLX.app
```

The command verifies the oMLX bundle identity and signing team, then hashes the
files and relative links selected by the prune rules and records the highest
Mach-O macOS deployment target. It refuses to replace an existing lock; use
`--force` only when intentionally reviewing a new engine input. `--output PATH`
selects another lock path. The build checks the source version, selected-tree
digest, and macOS floor against the lock. A build with `--engine-app` and no lock
is a preview and cannot ship. Inspect included dependency licence metadata with
`python build-support/engine.py inventory --app /Applications/oMLX.app`.

After verifying that unchanged upstream input, staging applies the exact Harbor
guard overlay in `build-support/engine_guard/`. The manifest pins each upstream
Python file, exact transformations, the added proof module and resulting bytes;
changed inputs or outputs refuse the build. `ENGINE.json` retains the upstream
tree identity and separately records the overlay identity and effective derived
tree before signing. Structure validation rechecks the modified Python files.
The normal bundle manifest binds the final signed bytes. The signed source app
and its upstream lock are never modified by staging.
Changing the engine input also requires reviewing and updating this overlay;
an unmatched engine is refused even for a preview. `engine_guard/manifest.json` is the
authoritative list of patched files; it currently covers
`engine_pool.py`, `process_memory_enforcer.py`, `server.py`, `engine/vlm.py`, and for the
Metal threadgroup guard `__init__.py`, `patches/gemma4_verify_kernel.py`,
`patches/gemma4_verify_attention.py` and `patches/mlx_lm_mtp/batch_generator.py`
(see "Metal threadgroup limits" below). In 0.7.3rc1 oMLX removed the separate
DFlash engine, so its patch and the guard's child-engine binding are gone. Engine types
the guard has no pinned residency convention for (Splash, Decision, and any new one) are
refused a start rather than admitted unchecked.

### Metal threadgroup limits

Metal caps the threads of one threadgroup per compiled pipeline, and the cap
depends on the GPU: a kernel that may use 1024 threads on an M5 may use 448 on
an M1 Pro. MLX does not expose the cap and checks it only when the lazy graph
is evaluated, so no caller can fall back. With oMLX 0.7.3rc1 the M1 verify
kernel `omlx_m1_verify_mma5` asked for 512 threads where its 5-bit bf16 pipeline allows 448 on M1 and M2, and every reply
ended ("Thread group size (512) is greater than the maximum allowed threads per
threadgroup (448)", upstream issue jundot/omlx#4913, fixed in oMLX 0.7.3).

`engine_guard/kernel_guard.py` (installed as `omlx/harbor_kernel_guard.py`) wraps
`mx.fast.metal_kernel`. The first dispatch of each pipeline at a new size is
evaluated at the call; a refusal is raised there, with the cap Metal reported,
so the caller can fall back. It also reads MLX's own wording for its built-in
kernels ("Maximum threads per threadgroup is X but requested Y"). A pipeline
that cannot be built or loaded on this GPU ("Unable to build metal library",
"Unable to load kernel", "Unable to load function") is remembered and fails at
once afterwards, instead of compiling again on every projection.

The fused head-dim-512 Gemma 4 verify kernel shrinks its row groups to the cap
and retries, folds its fixed 1024-thread second pass in MLX ops where that pass
cannot run, and otherwise takes the stock attention. That kernel serves only
Gemma 4 backbones without KV sharing (26B/31B). Harbor's Gemma-Wisp (E4B,
`num_kv_shared_layers` 18) never reaches it: its MTP verify runs the
`qwen35_verify_qmm` projection routes (on M1 the `m1_verify_qmv` and
`m1_verify_mma` kernels, elsewhere sg8, mma or vk), whose failures fall back to
the stock quantized matmul, and every token runs the sampler's top-k kernels.

Any error inside a Lightning MTP step rebuilds the committed cache and continues
the reply with plain decoding, and logs what the rebuild cost at WARNING (it
re-reads the whole context, a visible pause on a slower GPU). A threadgroup
error, or three other failures, keep that model off MTP; the mark lives on the
loaded model object, so it lasts until the model is reloaded and never carries
over to another model. A failure while MTP activates, right after the first
token went out, resumes after that token without dropping the next one.
Memory enforcement errors and failed command buffers are never swallowed.

`scripts/engine_kernel_cap_check.py` runs the real kernels on the build host's
GPU, at its own limits and as if every pipeline allowed 448 threads: the fused
Gemma 4 kernel, and Gemma-Wisp's own verify routes on its real projection
shapes against the stock quantized matmul. It then forces MLX's architecture
string to M1, M2, M3 and M4 (`applegpu_g13s` to `applegpu_g16s`) so the
chip-gated M1 kernels and the M1/M2 sdpa256 row split run on any Apple GPU,
proves that a refused route falls back to identical stock output, runs the
sampler's top-k kernels on a 262144-token row, and measures (never judges)
MLX's own head-dim-256 attention for 2-9 query rows. The JSON report records
the architecture, the host chip and memory, and the route and threadgroup size
of every projection. It loads no model:

```bash
python3 scripts/engine_kernel_cap_check.py --from-upstream /Applications/oMLX.app/Contents/Resources
```

On a Mac with a built Harbor, the same check against the installed engine:

```bash
/Applications/Harbor.app/Contents/Resources/engine/py/bin/python3 scripts/engine_kernel_cap_check.py --engine-root /Applications/Harbor.app/Contents/Resources/engine
```

In CI the `engine-gpu` job runs it on a macOS 26 runner (a paravirtual Apple
GPU with M1-class limits) and records the runner's chip, model and memory. For a
pull request that changes `build-support/engine_guard/**`,
`build-support/engine*.json` (the engine lock, source, licence and prune pins),
`build-support/engine_guard_overlay.py` or this script, "Verified macOS
artifact" requires that job to pass on the exact head, and a runner without a
Metal device fails it.

The existing authenticated engine status endpoint reports a bounded guard
snapshot from actual propagation and successful enforcement iterations. Default
guarded loads require fresh dynamic telemetry and a live enforcement task before
allocation, including pinned startup, lazy text starts and engine fallbacks.
Missing evidence produces a sanitized refusal rather than a retry or relaxed
limit. Explicit custom/disabled user profiles retain their existing memory
policy and are reported as unqualified for balanced-default testing.

The engine currently needs macOS 26.2. Harbor's app deployment target remains
macOS 14.0; the bundled engine is unavailable on systems below its recorded
floor. The staged engine is approximately 716 MB uncompressed (the full oMLX.app
was about 1.6 GB in the feasibility measurement); ZIP size varies by release.
Nested engine code is signed with identifier
`com.harbor.engine.python3` for its interpreter and the entitlements in
`build-support/engine.entitlements` (JIT, unsigned executable memory, and
disabled library validation).

Why the engine has those three entitlements: they are the ones the pinned oMLX
release signs its own hardened-runtime interpreter with
(`Python/cpython-3.11/bin/python3.11` in the 0.8.5, 0.8.6rc1, 0.8.6 and 0.8.7 apps, team PSK5Q5T46L, checked
with `codesign -d --entitlements -`; upstream also has `device.audio-input`, which
Harbor leaves out because the engine never opens the microphone). Harbor copies
upstream rather than guessing, because:

- `disable-library-validation`: MLX's CPU compile path (`mx.compile` on a CPU
  stream) builds a shared library at run time and loads it. That library carries
  no Team ID, so the hardened runtime refuses it without this exception, even
  though every library Harbor ships is re-signed with Harbor's team.
- `allow-jit` and `allow-unsigned-executable-memory`: kept as upstream ships them
  for MLX and the libraries it loads (libffi closures in `ctypes`/`cffi`,
  Metal shader compilation). Which of the two is really needed has not been
  measured.

None of this has been tested under Harbor's own Developer ID signature yet: the
signed path has never run (see "CI and explicit release hooks"). Remove an
entitlement only after `notarize-dry-run` on macOS 26.2 or later passes a GPU
answer and an `mx.compile` CPU-stream case without it. Entitlements take effect
only on executables (`codesign` silently omits `--entitlements` on `.so`/`.dylib`
libraries), so `developer_sign` applies `engine.entitlements` specifically to
`Contents/Resources/engine/py/bin/python3.11` and applies empty `python.entitlements`
to nested libraries so `verify_signed_entitlements` matches what `codesign` writes.

### Licence review and notices

Every build that stages the engine also reviews the licences of the packages it kept
(`build-support/engine_licenses.py`). Each package is classified from its declared
licence and the title of its licence files. Permissive licences pass. A weak-copyleft
(LGPL, MPL), strong-copyleft (GPL, AGPL) or unrecognised licence fails the build unless
`build-support/engine-licenses.json` has an entry for that package with the same class
and a written reason, so a package update that changes a licence cannot slip through. A
package with no licence file in its wheel also fails until it is listed with
`no_licence_file`. A passing build writes `Documentation/THIRD-PARTY-NOTICES.md` (oMLX,
the copyleft packages with their source addresses, and a table of every package) and
copies each package's licence files to `Documentation/licenses/<name>-<version>/`; the
structure check refuses a bundle whose notice does not list every shipped package.
The classifier reads a declared licence only when it is short (a pasted text is judged through
the licence files), recognises `GPLv3`/`LGPLv2+` spellings and a GPL title or the short
"free software" notice in any licence file, and never auto-passes Commons Clause, Business
Source or non-commercial terms. The CPython interpreter and the oMLX DeepSeek patch are listed
under `components` in `engine-licenses.json`; their licence files must exist at the named path.
oMLX's own Apache-2.0 text is `build-support/engine-licenses/oMLX-LICENSE.txt`: the oMLX
app carries no top-level LICENSE, so it is the LICENSE file from the pinned tag of
github.com/jundot/omlx (the repository has no NOTICE file); it was last compared unchanged
from `v0.7.0` through `v0.7.3`. Whenever `engine-source.json` / `engine.lock.json` move to a new
oMLX release, re-check it against that release's tag and refresh it if it changed. The pinned
release (tag, asset name, size and SHA-256) is recorded only in `build-support/engine-source.json`,
and the selected tree in `engine.lock.json`; the image must carry the Developer ID team
PSK5Q5T46L. Its admin UI lives in `omlx_web` (not shipped: the engine is headless). Harbor tracks the user's installed oMLX version, release
candidates included; the build still takes the signed release image, never the installed
copy, because an installed app's signature can be invalidated in place.

### Licences inside the app

Every build also fills `Contents/Resources/Licenses/` (`pipeline.stage_licences`):

- `LICENSE`, `NOTICE` and `THIRD_PARTY_NOTICES.md` from the repository root. The
  Mac About screen opens `Licenses/THIRD_PARTY_NOTICES.md`. A release build fails
  if one is missing; a preview or dirty build warns, records what is missing in
  `build-info.json`, and must not be distributed.
- `SERVICE-RUNTIME-NOTICES.md`: the service runtime (`backend/.venv`, installed
  from `requirements-runtime.lock`) goes through the same licence gate as the
  engine, against `build-support/runtime-licenses.json`. Unreviewed weak or strong
  copyleft, unknown licences and wheels with no licence file fail the build. The
  notice lists every installed package with its version and licence and points to
  its `*.dist-info` folder, where its own licence files ship unchanged.
- `python/`: CPython's licence and those of the libraries linked into the bundled
  Python (OpenSSL 3, libffi, SQLite, XZ, bzip2, zlib, Expat, mpdecimal, ncurses,
  libedit, libuuid, Tcl/Tk). The `install_only_stripped` archive keeps only
  CPython's `lib/python3.13/LICENSE.txt`, so these texts are committed in
  `build-support/python-licenses/`, taken unchanged from `python/licenses/` of the
  same python-build-standalone release's `pgo+lto-full` archive, and pinned by
  SHA-256 in `engine_licenses.PYTHON_LICENSES`. Changing `python` or
  `python_build` in `toolchain.json` fails the build until they are taken again
  from the new release.
- `uv/`: uv's `LICENSE-MIT` and `LICENSE-APACHE` (see "Bundled uv").

`validate_structure` checks all of these against `build-info.json`. The engine's
notices stay in `Documentation/` as described above. The engine's own CPython 3.11
is covered by its `LICENSE.txt` alone; whether the libraries linked into it need
their own texts has not been checked.

### Engine import smoke on older build hosts

The build imports the engine's server and initialises MLX on a GPU from the relocated, signed
bundle. MLX cannot be imported below the engine's own minimum macOS, so a build host older than
that (the hosted `macos-15` runners are) records `engine_smoke: {mode: skip, reason: ...}` in the
build metadata and provenance, writes the reason to `relocated-engine-smoke.log`, and the release
notes say the smoke was not run on the build host. The engine tree is still verified byte for byte
against `engine.lock.json` and the pinned release asset. A host that meets the minimum always runs
the smoke and fails the build if it fails (including a host with no usable GPU). The smoke was run
on a macOS 26+ Apple Silicon Mac when 0.7.0 was pinned, and again for the 0.7.3 tree
(preview build 3487).

A Developer ID build never skips it. `release` and `notarize-dry-run` refuse a host
that cannot run the engine before they read any credential, and the relocation smoke
after signing fails instead of skipping (`relocation_smoke(require_engine_smoke=True)`),
because only starting the engine under its hardened-runtime signature shows the
entitlements above are enough.

To exercise an already staged engine with a downloaded model, run the smoke on a
machine with compatible Apple Silicon and macOS:

```sh
python scripts/engine_smoke.py \
  --engine-root /Applications/Harbor.app/Contents/Resources/engine \
  --model-dir /path/to/model-directory
```

The smoke allocates a random loopback port, starts the engine with a temporary
private data directory and HOME, discovers the smallest listed model in the
provided model directory, then requests one short chat completion and one
embedding. It prints a JSON result and stops the engine on success or failure.
Use `--model NAME` to require a particular model id. It does not use the user's
`~/.omlx` state.

## Reviewed inputs and offline builds

`toolchain.json` pins uv, Python, the standalone Python build date, architecture,
minimum OS, app version, and CI compiler policy. The uv archive, extracted uv
binary, and Python archive have SHA-256 pins. Downloads use macOS curl with TLS
verification, no curl configuration, HTTPS-only redirects, and bounded size and
time. The driver checks hashes before executing or unpacking downloaded content.
Pinned uv installs Python from a verified local archive mirror and checks the
installed interpreter version and upstream BUILD marker.

The two committed `requirements-*.lock` files contain exact package versions and
PyPI hashes. Runtime and test environments use binary wheels only and `uv pip
sync --require-hashes --strict`; ambient package indexes and Python injection
variables are not inherited. `locks.json` covers both lock files and their source
requirements/toolchain inputs. Missing or stale locks stop packaging before
bootstrap. To intentionally refresh dependencies:

```sh
./scripts/harbor-build lock
# Review both lock files and locks.json, then commit the changes.
./scripts/harbor-build all --offline
```

Offline builds require a previously verified uv binary, the verified Python
archive, and the wheel cache. An empty cache fails explicitly. CI caches only
`.harbor-build/uv-cache`, never installed runtimes, executable build products, or
test fixtures. A release rebuild restores no dependency cache.

Pin provenance, reviewed September 10, 2026:

- [uv 0.12.1 release](https://github.com/astral-sh/uv/releases/tag/0.12.1): archive
  `uv-aarch64-apple-darwin.tar.gz`; official release asset SHA-256 recorded in the
  toolchain file, plus the extracted executable hash.
- [Standalone Python build 20260728](https://github.com/astral-sh/python-build-standalone/releases/tag/20260728):
  `cpython-3.13.14+20260728-aarch64-apple-darwin-install_only_stripped.tar.gz`;
  official release asset SHA-256 recorded in the toolchain file.
- Official tag references (checked with `git ls-remote` on December 5, 2026) for
  [checkout v7.0.1](https://github.com/actions/checkout/releases/tag/v7.0.1),
  [setup-python v7.1.0](https://github.com/actions/setup-python/releases/tag/v7.1.0),
  [cache v6.1.0](https://github.com/actions/cache/releases/tag/v6.1.0),
  [upload-artifact v7.0.2](https://github.com/actions/upload-artifact/releases/tag/v7.0.2),
  [download-artifact v8.0.2](https://github.com/actions/download-artifact/releases/tag/v8.0.2) and
  [attest v4.2.2](https://github.com/actions/attest/releases/tag/v4.2.2)
  resolve to the full commit SHAs pinned in the workflows, and each pin's comment names that tag.

Known advisories: `build-support/osv_scan.py` checks the locks (every pull request,
pushes to main and weekly, in `security-scans.yml`) and the built app's service runtime
and engine packages (`harbor-build.yml`) against the OSV database, and fails on any
HIGH or CRITICAL advisory that `build-support/osv-allowlist.json` does not excuse with
packages, a reason and a `review_by` date that has not passed. A malicious-package record
(an OSV `MAL-*` id, or an advisory with one as an alias) always fails; the allowlist cannot
excuse it. Run it by hand with
`python3 -I -B build-support/osv_scan.py --lock build-support/requirements-runtime.lock`
or `--bundle dist/candidate/Harbor.app`. It sends only package names and versions.
`requirements-runtime.txt` sets floors for vulnerable transitive packages (Pillow,
certifi, filelock), so a relock cannot fall back below the fixed releases. Dependabot
opens pip pull requests only for security updates. One that changes
`requirements-runtime.txt` fails the lock drift check until `harbor-build lock` is run on
its branch. `requirements-dev.txt` is not in `locks.json` and CI does not install from it,
so fix a test-tool advisory in `build-support/requirements-test.in` and relock instead.

## Built-in Google sign-in (`HARBOR_GOOGLE_OAUTH_CLIENT`)

A tester build carries one Google OAuth client so testers can connect Google without making their
own (see [google-cloud-setup.md](google-cloud-setup.md)). The repository is public, so the client is
never committed. It comes from the GitHub Actions secret `HARBOR_GOOGLE_OAUTH_CLIENT`, or from a local
file for a local build, and goes straight into the app bundle.

**What the secret holds.** One JSON object for a Google Cloud **Desktop app** OAuth client, in either
of two shapes. Never write a real value into the repository, a log, an issue or a pull request:

```json
{"client_id": "<client id>", "client_secret": "<client secret>"}
```

or the file the Google Cloud console downloads, which wraps the same two fields in an `installed`
object. Both fields must be non-empty strings. Anything else fails the build with a message that does
not echo the input (`build-support/pipeline.py`, `_google_oauth_client_json`).

**Where the build puts it.** `harbor-build all` and `harbor-build preview` read the variable once at the
start and remove it from the process environment, so no later step inherits it (`clean_env` leaves it
out of every child as well). `--google-oauth-client PATH` reads a local JSON file instead and wins over
the variable. The build writes the canonical form (the two fields, sorted keys, compact) directly into
the bundle at

`Contents/Resources/backend/service/google_oauth_client.json`

with mode 0644, never through a command line or a log. In the source tree that path is
`service/google_oauth_client.json`, which `.gitignore` lists; the build refuses to run if tracked
source already provides one. `build-info` and provenance record only whether a client is present
(`google_oauth_client: true or false`), never the value, and bundle validation checks that the file
exists exactly when `build-info` says so and is in canonical form.

The client secret of a Desktop app is not confidential once shipped: anyone who downloads the app can
read it from the bundle. That is why the project stays in Google's Testing mode with a tester list.

**Where CI supplies it.** The `harbor-build.yml` steps that run `harbor-build preview` (the pull request
preview build) and `harbor-build all` (the full build on tags and manual dispatch, the signed `release` job and the ad-hoc
`publish-ad-hoc-release` job) set it from `secrets.HARBOR_GOOGLE_OAUTH_CLIENT`. It is the only secret in
the preview job. GitHub passes an empty value to pull requests from forks, so those builds ship
without a client. Define it as a repository secret so all four steps can read it.

**A release build requires it.** `require_release_features` in `build-support/release.py` runs before
both publishing paths (`release-ad-hoc` and the signed `release`). A candidate built without a client
stops with:

`Release candidate has no built-in Google OAuth client; set the HARBOR_GOOGLE_OAUTH_CLIENT secret for the build`

Without the secret, an ordinary `harbor-build all` still succeeds and produces an app with no built-in
sign-in. In that app **Settings › Privacy (Google)** says "This copy of Harbor has no built-in Google sign-in. Add
your own OAuth client under Advanced.", and a client pasted there still works. A PR preview or local
build is fine that way; a published one is not, which is why the check sits in the release step and
fails there instead of on testers' Macs.

## WhatsApp (off unless the builder turns it on)

Harbor's WhatsApp reader and its automated Send may not keep within WhatsApp's terms of service, which
bar automated messaging, so every packaged build leaves WhatsApp out, previews included.
`--with-whatsapp` (`harbor-build all` or `harbor-build preview`) turns it on for a build that can never
be published:

- The build writes `HarborWhatsAppEnabled` (Boolean) into Info.plist and `"whatsapp"` (boolean) into
  `Contents/Resources/build-info.json`. Both are always present and `false` unless the flag was given.
  `validate_structure` requires them to agree with each other and with the build.
- The flag is accepted only for `preview` and for a dirty `all --allow-dirty` build. A clean `all`
  build (a release candidate), and `release`, `release-ad-hoc`, `notarize-dry-run`, `qa-assemble` and
  `verify`, refuse it with:
  `--with-whatsapp is for preview builds only. A release build never includes WhatsApp, because WhatsApp's terms may not allow its automated sending.`
  `--dry-run` refuses it the same way for every command except `all` and `preview` (same message,
  exit 1, no plan printed), `qa-assemble` included, so a dry run never reads as an approval. For
  `all` and `preview` a dry run prints a plan and exits 0 with the flag: it does not check the tree,
  so `all --with-whatsapp --dry-run` on a clean tree still prints a plan, while the real clean
  `all` refuses it in `metadata()`.
- `release`, `release-ad-hoc` and `notarize-dry-run` also refuse a candidate whose `build-info` does not
  record WhatsApp as off:
  `Release candidate must record WhatsApp as off; rebuild without --with-whatsapp`.

The app and the service read only these bundle facts; in a packaged app an environment variable does
not turn WhatsApp on. A source checkout keeps WhatsApp on unless `HARBOR_WHATSAPP=0` is set.

## Bundled uv (version and checksum pin)

Harbor's Google tools run the `workspace-mcp` server through `uvx`, and testers' Macs do not have uv. So
the build ships Astral's `uv` and `uvx` binaries inside the app, signed with it:

`Contents/Resources/bin/uv` and `Contents/Resources/bin/uvx` (mode 0755)

`build-support/uv_tool.py` pins the release by version, size and SHA-256:

| | |
| --- | --- |
| Version | 0.12.23 |
| Asset | `uv-aarch64-apple-darwin.tar.gz` |
| URL | `https://github.com/astral-sh/uv/releases/download/0.12.23/uv-aarch64-apple-darwin.tar.gz` |
| Size | 17,044,217 bytes |
| SHA-256 | `50487ae565ccd96e499056b4674d438f4c53170202617b4c759defe0c6a1b544` |

How it is enforced:

- The driver downloads it before any test runs, with HTTPS-only `curl` and the system trust store, into
  a cache at `.harbor-build/uv-tool-cache`. An existing cache entry is re-checked for size and SHA-256 on
  every use, and a partial or different file is deleted, not reused. A download that does not match
  fails the build.
- Only the two expected regular files (`uv`, `uvx`) are read from the tarball, each must start with the
  64-bit Mach-O header, and links, other members and oversized entries are refused. Nothing from the
  archive is executed during the build.
- `build-info` records `{version, asset, sha256, path}`, and bundle validation requires the record to
  match the pinned release and both binaries to be present and executable. A bundle that holds uv
  binaries its `build-info` does not declare also fails.
- `--offline` needs the verified tarball already in the cache. `--no-uv` skips the bundled uv, and
  such a build has no Google Workspace tools: a packaged app never runs a uv it did not ship, so uv
  installed on the Mac is deliberately not used. `build-info` records `"uv": null`, and **Settings ›
  Privacy (Google)** then answers "This build of Harbor was made without uv, so it has no Google tools." (a
  bundle whose `build-info` records uv but whose `uvx` is gone still asks for a reinstall). A release
  candidate built that way is refused:
  `Release candidate has no bundled uv; rebuild without --no-uv`.
- At run time Harbor uses the bundled `uvx` first, with its own uv folders under `~/.moe/uv` and the
  user's uv settings ignored. `workspace-mcp` itself is pinned in `service/google_workspace.py`
  (`PACKAGE`, with dependency and Python date cutoffs), and the first Google connection downloads it
  from the Python package index.

uv is "MIT OR Apache-2.0" and its release tarball holds only the two binaries, so both licence texts,
taken from the uv repository at the `0.12.23` tag, are kept in `build-support/uv-licenses/`, pinned by
SHA-256 in `uv_tool.LICENSES`, and copied to `Contents/Resources/Licenses/uv/`. `build-info` records the
folder, and validation checks both texts. When uv moves to a new version, compare both files with that
tag and update the pins.

This is a different uv from the build-tool uv in `toolchain.json` (0.12.1), which runs the build itself
and is described under "Reviewed inputs and offline builds". To change the bundled one, update
`UV_VERSION`, `UV_SIZE` and `UV_SHA256` together in `uv_tool.py` from the new official release asset,
check them against Astral's published checksum, and rebuild.

## Test and packaging gates

`build-support/simulation.py` adapts `scripts/run_simulation_qa.py`. It preserves
that runner's per-file script/pytest classification, recursive reviewed manifest,
exit/count interpretation, and schema-3 exact-SHA report. It adds the explicit
`tests/build_pipeline/pipeline_checks.py` unittest entry point, plus native
AssistantDelivery and BackendRecovery contracts, to the full build gate. The
product manifest stays unchanged and its standalone CLI remains usable. The build
entry point requires a nonzero reported test count; it cannot pass with an empty
suite. To run only these automation contracts, use
`.harbor-build/test-env/bin/python -B tests/build_pipeline/pipeline_checks.py`. New Python test files still fail manifest validation
until their owner reviews them. The previous build-specific test matrix,
exclusions, and routing failure baseline have been removed.

The full gate runs all reviewed Python files and the native Mail reply, Mail DB,
privacy sync, source label, search, Research Library, assistant delivery, and
backend recovery fixture programs. Counts that a native command does not report
remain null; gate success does not pretend those commands reported test counts.
A failed compile blocks its dependent contract and fails the candidate.
`FixtureTemporaryDirectory.swift` is linked only into direct native fixture
programs: it makes FileManager honor the gate's TMPDIR on hosts where Foundation
uses the shared user temp directory instead. It is never linked into HarborApp.

Simulation QA creates synthetic homes and per-process Harbor state. An outer macOS
Seatbelt profile also denies network traffic, Apple Events, private-home file
reads, writes outside owned scratch/build state and the uniquely named native fixture
replacement folders used by Foundation atomic writes, and execution outside the
reviewed interpreter/compiler/fixture tool allowlist. These are safeguards for
trusted repository tests, not a sandbox for hostile code. A required separate native
signing probe adds only `/usr/bin/codesign` to its profile and verifies that the
general profile denies it and both profiles deny unrelated credential tools.
General Simulation Python tests do not receive this signing permission. Live app commands are
excluded by the authoritative runner. No test baseline waives a failure.

After QA passes, the driver compiles the Swift executable and generates the icon.
It copies tracked service files and the pristine, hash-verified standalone Python
archive into
`Harbor.app/Contents/Resources/backend/.venv`, matching BackendManager's interpreter
path. Using the original archive avoids uv's local-install dylib ID rewriting
and preserves upstream code before the documented local metadata cleanup and signing. The
extractor rejects traversal, special files, and escaping symlinks before writing.
It synchronizes runtime dependencies into that owned copy, removes
non-runtime console scripts with fixed build prefixes, and includes licenses,
required YAML and skill resources, documentation, and build metadata.

Validation checks required resources and permissions, version metadata, symlink
containment, absence of databases/credentials/host virtualenv markers, arm64
Mach-O slices, deployment targets, and external runtime library dependencies.
Dylib identity labels are distinguished from loads. Unused absolute build search paths are removed only from libraries whose declared
dependencies are all system libraries; paths that could affect a non-system
dependency fail validation. Backend imports
run inside a separate sandbox after moving the bundle beneath a path containing
spaces. The smoke check also imports the document libraries and roundtrips tiny in-memory
PNG/JPEG fixtures. It does not start the application lifespan, server, or app UI.

The Swift release build uses a tracked source copy with the development checkout
fallback removed, and maps compiler source paths to `/harbor/source`. The source
checkout is unchanged. Debug symbols are stripped from copied Mach-O files before
signing. Every Mach-O is scanned for this host’s repository and temporary prefix,
and the development fallback and its home prefix in UTF-8 and UTF-16. The app executable additionally
rejects any user-home or macOS temporary path. Pinned third-party binaries can retain
their upstream builders’ diagnostic paths; those are not this host’s checkout paths.

The ZIP uses stable ordering, timestamps, permissions, and Unix symlink records.
Apple's `ditto` extracts it, after which the inventory must match and the relocated
backend smoke check repeats. After native metadata cleanup, every bundled Mach-O
and nested code bundle is signed deepest first, with the app bundle last. Strict
whole-bundle verification must pass before inventorying or archiving signed bytes,
and again after ZIP extraction. Without that seal the linker's per-executable
ad-hoc signature leaves the bundle unsealed and macOS cannot validate an installed
copy. Sealing uses only the local `-` identity, with no keychain, credential, entitlement, or network
timestamp, and no packaging step invokes Developer ID signing or notarization.

Each candidate directory contains:

- `Harbor.app` and a version/build/SHA-associated ZIP;
- `bundle-manifest.json`, `dependencies.json`, and `simulation-qa.json`;
- `provenance.json`, `release-notes.md`, and `SHA256SUMS`.

Public releases contain one uploaded app ZIP, GitHub's automatic source ZIP and
TAR.GZ archives, and release notes in the page body. The app download link is the
first line of the page, and its `01-Harbor-<version>-<build>-arm64.zip` name puts it
ahead of the source archives. Do not attach duplicate release notes or technical
verification files unless the user explicitly requests an exception.

The complete checksum manifest, dependency inventory, provenance, bundle
manifest, and QA results remain in the verified local candidate and CI artifacts.
Every internal file is still validated before selecting the app for public
upload; reducing the public download list does not reduce the build gate.

Provenance identifies the exact source, dependency inputs, actual toolchain,
`ad-hoc` signature status with `notarized: false`, QA report hash, and step logs. The driver rejects source changes
during assembly. `verify` rechecks checksums, the app inventory, and QA evidence.
Pinned inputs and normalized ZIP metadata improve repeatability; they do not
promise bit-identical Swift binaries across SDKs or signed artifacts.

## CI and explicit release hooks

CI splits by event. Branch protection requires two checks, **Verified macOS
artifact** and **python-regressions**; both names exist on every event.

Pull requests (fast path, `harbor-build.yml`):

- **Preview build (PR)** (`macos-15`): ACL qualification, `harbor-build preview
  --strict-toolchain` (Swift release build, assembly, native validation, ad-hoc
  signing, relocated-backend smoke), the synthetic publisher/provisioning tests,
  and the offline mini artifact. Uploads a `harbor-preview-<sha>` ZIP that every
  release command refuses.
- **Simulation QA (PR)** (`macos-15`, in parallel): `harbor-build test
  --strict-toolchain`, the same `simulation_tests` stage `all` runs (sandbox
  contracts, native peer, browser bridge and benchmark contract gates, then the
  sandboxed full profile at one gate per runner CPU). The native/benchmark
  contract gates stay in this job because their hash-pinned reports are inputs to
  the same Simulation QA run; splitting them out would repeat them.
- **Verified macOS artifact** (`ubuntu-latest`, no checkout, no permissions):
  passes only if both jobs above succeeded and each reported the exact
  pull-request head SHA it verified.
- **python-regressions** (`regression-gate.yml`): runs only the modules that
  Simulation QA's full profile does not run (`--only-outside-simulation-qa`).
  The full profile refuses manifest drift, so that part is normally empty and
  a pull request no longer runs every module twice. It also re-runs, outside the
  sandbox, the few modules whose real branches skip inside it
  (`UNSANDBOXED_SOCKET_TESTS` in `scripts/test_replay_failure_fixes.py`):
  loopback listeners, kernel sandboxes macOS will not nest, and `textutil`.
  The sandboxed Simulation QA
  is kept because it is the stricter gate (pinned runtime, OS sandbox,
  reviewed manifest) and is the one release evidence relies on.

Pushes to main (push path):

- **Preview build (push)** (`macos-15`, no secrets) runs `harbor-build preview
  --strict-toolchain --fetch-engine` and the synthetic publisher/provisioning
  tests. **Verified macOS artifact** passes only if it succeeded.
- **python-regressions** runs the complete regression gate outside the sandbox
  as a cross-check, one module per runner CPU at a time.

`v*` tags and manual dispatch (full path):

- **Full verified artifact** runs `harbor-build all --strict-toolchain` unchanged:
  every gate plus distribution evidence, then the provisioning tests and mini
  artifact, and uploads `harbor-candidate-<sha>` as a workflow artifact (not a
  GitHub release). **Verified macOS artifact** passes only if it succeeded.
  Release jobs depend on it directly and still rebuild from source.

The full path builds and uploads candidates on tags and manual dispatch. [GitHub's runner reference](https://docs.github.com/en/actions/reference/runners/github-hosted-runners)
identifies `macos-15` as arm64; `doctor` independently rejects any other host
architecture. CI selects Xcode 16.4 and requires Swift 6.1.2. A local Command Line
Tools build records `strict_toolchain: false` and cannot pass release preflight.
The hosted workflow and strict toolchain require their own CI validation.

Signing/notarization/publication are a separate, explicit `release` command,
reserved for a protected GitHub Actions `release` environment. Configure required
reviewers on that environment before enabling it. Only a manual dispatch with
`publish: true` on the exact `v<version>` tag can reach the release job. Ordinary
builds and tags perform local ad-hoc signing only; they do not use Developer ID
credentials, notarize, or publish a release.

When any of the six Developer ID / notarization secrets is missing from that
environment, the release job fails before the rebuild, naming the missing secrets, and
signs, notarizes and publishes nothing. With them, it also signs a Sparkle `appcast.xml` (when
`HARBOR_SPARKLE_EDDSA_KEY` is set) and fills the Homebrew cask `Casks/harbor.rb`. See
[install-homebrew.md](install-homebrew.md) for the secrets, `brew install --cask harbor`
and the steps after a release.

`create_public_draft` in `build-support/release.py` puts a short note directly under
the first-line download link, and which note depends on the signature:

- Ad-hoc (`release-ad-hoc`): a plain warning that the build is ad-hoc signed and not
  notarized, the ZIP's SHA-256 to check with `shasum -a 256`, the
  `gh attestation verify <zip> -R adjad/Harbor` command, then the "First launch" steps:
  open Harbor once (macOS 15 and later blocks it), then System Settings > Privacy &
  Security > Open Anyway > confirm. Control-click > Open is only for macOS 14 and
  earlier, and `xattr -dr com.apple.quarantine <path to Harbor.app>` is the fallback,
  only for a download whose checksum matched. The same steps lead the README's
  install section.
- Developer ID (`release`): no Gatekeeper workaround. One line says it is notarized.
  The next tells anyone coming from an earlier, ad-hoc Harbor to allow Calendar, Reminders,
  Contacts, Microphone, Automation and the Desktop, Documents and Downloads folders again
  when macOS asks, to turn Harbor off and on again under Full Disk Access, Accessibility
  and Screen Recording in System Settings > Privacy & Security (macOS never asks for
  those, and an old switch can look on without applying to the new signature), and that
  macOS may ask to allow Keychain access. macOS ties all of these to the app's code
  requirement, which changes with the first Developer ID signature
  (`docs/local-install-resign.md`). Drop that line once no ad-hoc users remain.

A release promoted by hand (for example a release candidate) uses its curated
`docs/releases/<version>.md` as the notes file, so the matching note must be at the
top of that file.

Release preflight requires a clean candidate matching HEAD, passing full QA and
strict compiler evidence, the exact tag on main, no existing GitHub release, and
all credentials before external steps. The hook uses an ephemeral keychain,
replaces the candidate’s ad-hoc signatures in the same nested-first order with
Developer ID signatures and hardened runtime entitlements bound from the exact
candidate commit. It verifies each target's signed entitlements and directory-complete
payload identity before and after signing, notarizes/staples, and verifies the signed
archive. After stapling, `Contents/CodeResources` (where `stapler` writes the ticket) must be a
regular file, never a symlink, and is the only entry left out of the payload comparison; `stapler
validate` and `codesign --verify --strict` check the ticket itself. The comparison after signing
still counts it, so signing cannot add it unnoticed. Uploaded assets remain a draft until the complete verified output has been
atomically installed locally; a placement or publication failure never exposes a
partial public release.
The release job rebuilds from source and exposes secrets only to that step.

Required environment secrets are `HARBOR_SIGNING_P12_BASE64`,
`HARBOR_SIGNING_P12_PASSWORD`, `HARBOR_SIGNING_IDENTITY`, `HARBOR_APPLE_API_KEY_BASE64`,
`HARBOR_APPLE_KEY_ID`, and `HARBOR_APPLE_ISSUER_ID`; GitHub supplies `GH_TOKEN`.
Credential operations suppress command/output and delete temporary key material.
The hook never changes the user's default keychain. The ephemeral keychain sits on the
user's keychain search list only while the hook runs and is deleted at the end, which also
takes it off the list; this matters for `notarize-dry-run` on a maintainer's own Mac.

The signed release cannot pass on the hosted `macos-15` runner today. It now
requires the engine smoke on the signed app (see "Engine import smoke on older
build hosts"), and the engine needs macOS 26.2, while the strict toolchain (Xcode
16.4) is the `macos-15` image's. Run the release job on a host that has both (a
self-hosted Apple silicon Mac on macOS 26.2 or later with Xcode 16.4, or a hosted
image that offers it), and run the dry run below first. The job's first step checks the
runner's macOS version and stops at once, before the rebuild or any secret, on anything
older than 26.2.

### Notarization dry run

`./scripts/harbor-build notarize-dry-run --output dist/candidate` does everything
`release` does up to a stapled, Gatekeeper-assessed app and then stops: no tag, no
GitHub token, no draft, no upload. It needs a clean checkout, a verified ad-hoc
candidate in `dist/` built from that exact commit (`./scripts/harbor-build all
--fetch-engine --output dist/candidate`; `--strict-toolchain` is not required,
because the pinned Xcode is not on the macOS 26.2 hosts that can run the engine),
the six signing and notarization variables above in the environment, and a host
that can run the engine. It signs in an ephemeral keychain, runs structure and native
validation and the relocated backend and engine smokes on the signed app, submits
to `notarytool --wait`, staples, and runs `spctl`. The signed app and its receipt
are kept in `dist/candidate-notarize-dry-run/`, the notarization receipt in
`dist/candidate-notarize-dry-run-evidence.json`; both must not exist beforehand.
Before the first public notarized release, open that app once and try one Apple
Events action (for example reading Mail), voice input and one local model answer.

If `notarytool` returns `Invalid`, inspect Apple's per-file rejection report using
the submission ID saved in `dist/candidate-notarize-dry-run-evidence.json`:

```sh
xcrun notarytool log <submission-id> \
  --key /path/to/AuthKey.p8 \
  --key-id "$HARBOR_APPLE_KEY_ID" \
  --issuer "$HARBOR_APPLE_ISSUER_ID"
```

See [docs/store/NOTARIZATION_AND_GOOGLE_2027_PLAN.md](store/NOTARIZATION_AND_GOOGLE_2027_PLAN.md)
for the complete Apple Developer ID setup, entitlement verification, and notarization
checklist.

### Build provenance

Both release jobs attest the app ZIP with `actions/attest` (pinned by commit SHA),
which needs `id-token: write` and `attestations: write` on those jobs only. The
ad-hoc job attests the candidate ZIP before `release-ad-hoc` uploads those same
bytes; the signed job attests the notarized ZIP in `dist/candidate-signed/` right
after the publishing step, because `release` makes and publishes it in one step.
Anyone can check a download with `gh attestation verify <zip> -R adjad/Harbor`.

### Other CI checks

- `security-scans.yml`: **Dependency vulnerability scan** (OSV, see "Reviewed inputs
  and offline builds") and, on pull requests, **Secret and identity scan (PR)**
  (`build-support/hygiene_scan.py`): fails when a line the pull request adds holds a
  Google, OpenRouter, Anthropic, GitHub, AWS or Slack credential or a private key, or
  when a commit's author or committer email is a machine-local address (what git
  makes up from the account and host name when no identity is set). It reports the
  rule, file and line, never the matched text. It reads the diff as text (so a file git would
  call binary is scanned too), with `core.quotePath=false`, and decodes the names git still
  quotes, so a file with a non-ASCII, non-UTF-8 or unusual name is scanned and reported under a
  readable form of its name. It pins the git settings a person may have changed
  (`--submodule=short`, `--inter-hunk-context=0` and `diff.suppressBlankEmpty=false`), so a global
  setting cannot turn the scan into "HYGIENE SCAN NOT COMPLETED". It reads the diff by its structure, counting each hunk's lines, so
  no added line can pass for a file header. If the diff is not in the shape git writes, the scan
  stops with "HYGIENE SCAN NOT COMPLETED" and exit 2, the same as when git cannot answer.
  Home-folder paths are warnings. The
  three fake-credential test fixtures are listed in `ALLOWED_FILES`; any other line
  can opt out with `hygiene-scan: allow`. Neither job is a required check until it is
  added to branch protection.
- `harbor-build.yml`: **Full verified artifact** fails on HIGH or CRITICAL advisories in
  the built app's service runtime and engine packages, so no release ships past them;
  **Preview build (PR)** reports them without failing.
- `linux-licence-sources.yml`: **Linux Python licence sources**
  (`linux/packaging/check_python_licences.py`) checks what `linux/packaging/build_tarball.py`
  records about the Linux package's Python licences against the upstream files: the two full
  python-build-standalone archives still have their recorded SHA-256, the licence files their
  `PYTHON.json` names are exactly the recorded set with the recorded texts, and each source
  address the package's notices give still answers (the Berkeley DB and CPython source archives
  with their recorded SHA-256). It runs when a pull request changes one of those records, weekly
  and by hand, downloads about 260 MB and installs nothing. Run it by hand with
  `python3 -I -B linux/packaging/check_python_licences.py`; it needs Python 3.14 or the `zstd`
  command. It is not a required check. If a source address is gone for good, record another
  address that serves the same file in `PYTHON_SOURCES`.
- `linux-security.yml`: **Linux security** checks the Linux build's security boundaries on a
  real Ubuntu 24.04 runner, with invented data in temporary folders. The `live-checks` job runs
  the keyring, sandbox, policy, vault and doctor tests, then uses a real GNOME keyring on a test
  bus, starts the command sandbox in its Landlock form (as Ubuntu ships, with unprivileged user
  namespaces restricted), with bubblewrap (restriction lifted) and with no sandbox, and opens a
  real gocryptfs vault. The `newer-systemd` job runs both sandbox forms with systemd 258 or later
  in Arch and Fedora images pinned by digest. It runs when a pull request to `linux/full`, or a
  push to it, changes `service/`, `linux/`, `tests/`, the Linux test lock or the workflow.
  It has `contents: read` only, uses no secrets, signs and publishes nothing, and installs no
  AppArmor profile. It is not a required check.

### Info.plist purpose strings

The purpose strings in `pipeline.plist()` must be true in every mode a person can turn
on (a cloud model for everything, Let Harbor act for me, Text me), because macOS
shows the same text whatever the settings are. Change one only together with the
behaviour it describes. The plist also sets `LSApplicationCategoryType`
(`public.app-category.productivity`) and `NSHumanReadableCopyright`
("Copyright © 2026 Adi Jain. Apache License 2.0."), and `HarborWhatsAppEnabled` (see
"WhatsApp (off unless the builder turns it on)"). It does not set
`ITSAppUsesNonExemptEncryption`: only a store build declares its export
classification.

### Open hardening item

The ad-hoc signature (`sign_adhoc`) does not use `--options runtime`, so ad-hoc
builds run without the hardened runtime. Adding it is untested with the bundled
interpreters and the engine's entitlements, so it is left for after the dry run
above has shown which entitlements each executable needs.

### GitHub ad-hoc downloads

Every eligible CI build retains the verified versioned `Harbor.app` ZIP and its
complete technical evidence as workflow artifacts. To make that free, ad-hoc build
available on GitHub, manually run **Harbor build** from the matching `v<version>`
tag with **Publish the verified ad-hoc ZIP** enabled and **Sign, notarize and
publish** disabled. The tag-only job rebuilds with the strict toolchain and
verifies the clean source, exact configured version tag, and main ancestry.
It binds the complete artifact set to retained file descriptors, rechecks the
ZIP roundtrip and ad-hoc signature, then uses the repository `GITHUB_TOKEN`
to create a draft and upload the verified bytes. Only a complete upload is
published. Existing releases (including failed drafts) are never overwritten;
review a failed draft before any manual recovery.

The job runs in the `release-ad-hoc` environment. Create it under the repository's
Settings > Environments and name the required reviewers there: GitHub creates a
missing environment with no protection, so until reviewers are set the job
publishes without waiting for an approval.

The release benchmark (`scripts/release_performance.py`) is an optional measurement tool and is no
longer a publication gate (removed by owner decision). Neither publisher takes performance inputs.

Download the app ZIP from the first link on the release page and extract it
with Finder or `ditto`. Maintainers can download the complete CI candidate and
verify its internal files with `shasum -a 256 -c SHA256SUMS`. The public app ZIP
uses a download-friendly alias while retaining the verified archive bytes.
This build is ad-hoc signed only: it is not notarized and
does not establish Gatekeeper trust. On macOS 15 and later, the first open is
blocked and must be allowed under System Settings > Privacy & Security >
**Open Anyway** (Control-click > **Open** only works on macOS 14 and earlier).
Removing the downloaded quarantine attribute with `xattr` is the fallback. A free Apple personal-team signature is not suitable for
general GitHub distribution; use the protected Developer ID path for a signed,
notarized public release.

These external release hooks have not been exercised locally. This implementation
phase authorizes local compilation, fixture QA, and ad-hoc sealed artifacts only.
`notarize-dry-run` is the way to exercise the signing and notarization path without
publishing anything.
