# Build, packaging, lifecycle

This file covers how the Linux build is produced, signed, packaged, installed, updated and started,
and how the shell and the service start, find each other, watch each other and stop. It does not
cover the card, the engine or the providers; those have their own files. The outcome: one
relocatable tree per CPU architecture, built by a new Linux driver beside the macOS one, shipped as
a release archive (a tarball with a per-user install script) and as signed `.deb`, `.rpm` and Arch packages, all built from the same tree, with the shell owning the service as a
child process exactly as the macOS app does. Cross-cutting decisions (transport, trust, platform
layer, milestones) are in [../DESIGN.md](../DESIGN.md) and are not repeated here.

## Today on macOS

- **One build command.** `scripts/harbor-build` runs `build-support/pipeline.py`. Commands: `doctor`,
  `lock`, `bootstrap`, `test`, `swift`, `preview`, `all`, `verify`, `release`, `release-ad-hoc`,
  `qa-assemble`. `doctor` fails unless the host is Darwin and arm64 (`pipeline.py:143`).
- **Stage order for `all`.** Lock check, doctor, bootstrap (pinned `uv` and python-build-standalone
  from `build-support/toolchain.json`, fetched with `/usr/bin/curl`, SHA-256 checked), Simulation QA
  (one process per Python module under `sandbox-exec`, plus about 90 Swift programs), `swift build`,
  assemble `Harbor.app`, structure and native checks (`otool`), ad-hoc `codesign`, a relocation
  smoke test, then ZIP, `bundle-manifest.json`, `dependencies.json`, `provenance.json` and
  `SHA256SUMS`. `preview` skips Simulation QA and the distribution evidence.
- **Locks.** `build-support/locks.json` hashes `toolchain.json`, `requirements-runtime.txt`, the test
  inputs and both lock files together. Both locks are resolved for `aarch64-apple-darwin`. The
  runtime lock includes `coremltools` and `laya-coreml`, which are imported lazily in
  `service/inference/super_model.py`.
- **Bundle.** Python sits at `Contents/Resources/backend/.venv`; `uv` and `uvx` are bundled
  (`build-support/uv_tool.py`); the Google OAuth client is written to
  `backend/service/google_oauth_client.json`; the oMLX engine is optional
  (`build-support/engine.py`).
- **Release.** `build-support/release.py` and `BoundReleaseAssets` publish one asset,
  `01-Harbor-<version>-<build>-arm64.zip`, through a draft-then-publish upload, with Developer ID
  signing and notarization on the `release` environment, or the ad-hoc ZIP on `release-ad-hoc`
  (`harbor-build.yml`, both manual dispatch, both refuse to run unless the environment names
  reviewers). The README names a second asset for Intel Macs (`02-Harbor-…-intel.zip`); `release.py`
  on this commit only builds the arm64 name.
- **CI.** `.github/workflows/harbor-build.yml` and `regression-gate.yml`, nearly all on `macos-15`.
  Required checks are `Verified macOS artifact` and `python-regressions`.
- **Start and stop.** `app/Sources/HarborApp/BackendManager.swift` spawns
  `.venv/bin/python -m uvicorn service.main:app --host 127.0.0.1 --port 8765 ...` with a scrubbed
  environment, a credential frame on stdin (`service/credential_pipe.py`), probes `GET /mode`,
  restarts after 1, 5 and 15 seconds, and sends SIGTERM then SIGKILL on quit. `BackendOwnership.swift`
  and `PortGuard.swift` decide who owns port 8765 using `proc_pidinfo` and `lsof`.
  `service/parent_watch.py` ends the service when the parent is no longer an executable named
  `Harbor` or `HarborApp` (`APP_EXECUTABLES`, line 30).
- **Login and single instance.** Open at login is `SMAppService`. Single instance is
  `NSRunningApplication` in `AppDelegate.swift`. There is no updater: the user downloads a new ZIP
  (README says Harbor does not update itself).
- **State.** `~/.moe` (`service/paths.py`), `~/Library/Application Support/Harbor`, the backend log in
  the per-user temporary directory.

## Decisions

| Feature | macOS today | Linux | State |
|---|---|---|---|
| Build driver | `pipeline.py`, Darwin and arm64 only | New `build-support/linux_pipeline.py`, commands `linux-*`, reusing the helpers in `pipeline.py` | works |
| Toolchain pins and bootstrap | `toolchain.json`, `bootstrap_uv.py`, `/usr/bin/curl` | `toolchain.linux.json` with both architectures; download without `/usr/bin/curl` | works |
| Dependency locks | One macOS arm64 lock, `locks.json` | Two Linux locks per set (`x86_64`, `aarch64`), `locks.linux.json`, no `laya-coreml` | works with a limit |
| Bundled Python | python-build-standalone in `.venv`, `uv pip sync --require-hashes` | Same, gnu build, glibc floor 2.28 (python-build-standalone itself needs only 2.17; the floor comes from the manylinux_2_28 wheels and build container), `.pyc` shipped | works |
| Native checks and relocation smoke | `otool`, move under a path with spaces | `readelf` and RUNPATH checks, same relocation smoke | works |
| Swift compile, `Info.plist`, icon | `swift build`, `iconutil` | `build-info.json`, desktop entry, AppStream metainfo, SVG and PNG icons; no shell compile (the shell is Python) | dropped |
| Signing, notarization, entitlements | `codesign`, `notarytool` | Checksums, build attestation, OpenPGP-signed repositories | dropped |
| Local re-sign | `scripts/resign_local_install.py` | None; there is no permission store to keep | dropped |
| Simulation QA | `sandbox-exec` per module | `bwrap` per module, same audit-hook guard, same manifest rule | works with a limit |
| Test layout | One process per module, manifest | `tests/linux_manifest.json`: run, skip with reason, or port | works |
| Engine staging | oMLX from a signed `.dmg` | The inference file owns the `llama-server` pack; this build copies `engine/` when present and never requires it | later |
| Bundled `uv` and `uvx` | Mach-O, macOS asset | ELF, both architectures, same version | works |
| Built-in Google OAuth client | JSON in the bundle | Same file, same path under `backend/service/` | works |
| Release page and assets | One arm64 ZIP, one Intel ZIP | Two Linux tarballs on the same tag and page | works with a limit |
| Native packages and repositories | None | `nfpm` to `.deb`, `.rpm`, Arch package; signed apt and dnf/zypper repositories; AUR recipe. Ubuntu 24.04-based distros, Ubuntu 25.04 and 25.10, RHEL-family 10 and openSUSE Leap 16 carry a private gtk4-layer-shell, because their archives have none (see "By distro"); the dependency lists name it only where the distro has it | works with a limit |
| Flatpak | None | Reduced, sandboxed edition from a self-hosted remote; after v1, never the primary format | later |
| AppImage, Snap | None | Not shipped | dropped |
| CI | `macos-15`, `macos-26` | New `harbor-linux.yml` on `ubuntu-24.04` and `ubuntu-24.04-arm` | works |
| Desktop and D-Bus tests in CI | None | `python-dbusmock`, headless Sway and Weston, Xvfb, distro containers | works with a limit |
| Backend spawn and health | `BackendManager.swift` | `harbor-shell` implements the same contract; the transport is the Unix socket (the service is started from a Python entry point with `uvicorn.Config(fd=..., http=<protocol subclass that reads SO_PEERCRED>)`, see "Not yet proven" 6) | works with a limit |
| Credential hand-off | Keychain, stdin frame | Same frame, version 2 (adds the shell's pid, start time and boot id); keys from Secret Service or the encrypted-file fallback, never a plain file | works with a limit |
| Backend ownership | `lsof`, `proc_pidinfo`, in-memory receipt | `/proc` start time and boot id, `SO_PEERCRED`; `/proc/net/tcp` only for TCP listeners (the `SO_PEERCRED` read is the protocol subclass, see "Not yet proven" 6) | works with a limit |
| Peer attribution | `libproc` through `ctypes` | `service/platform/linux/peers.py` behind the same function names, plus `tcp_listeners`, `read_private` and a parent-pid lookup | works |
| Parent watch | Parent executable named `Harbor` | Pid, start time and boot id from the launch frame, plus `PR_SET_PDEATHSIG` | works |
| Open at login | `SMAppService` | XDG autostart; Background portal when sandboxed; a config line for Sway, Hyprland, niri | works with a limit |
| Single instance | `NSRunningApplication` | `Gio.Application` on the session bus, `DBusActivatable=true`; lock file fallback | works |
| Shell and service lifecycle | App spawns the service as a child | Same: the shell owns the service as a child; no systemd unit in v1 (headless mode is later) | works |
| Sleep and wake | `NSWorkspace.didWakeNotification` | logind delay inhibitor and `PrepareForSleep`; clock-gap detector as fallback | works with a limit |
| No status-icon host | Not applicable | One-time notice naming the hotkey and the launcher entry | works with a limit |
| Move to Applications | Quarantine, translocation | None | dropped |
| Updates | None; manual ZIP | Package manager; `harbor update` for the tarball; no updater daemon | works |
| Passive "new version" note | None | Off by default, needs consent, one daily request | later |
| Fresh Start on first launch of a release | `FreshStart.swift` | Not enabled; a new platform has no earlier settings | later |
| `/resetharbor` | `ResetHarbor.swift`, `tccutil`, Keychain | Same protocol; libsecret, autostart file, tracked notifications | works with a limit |
| Diagnostic report | `DiagnosticReport.swift`, `Info.plist` | Schema and scrubber move to the service; Linux metadata added | works |
| Launch timeline | `sysctl`, `NSLog` | `/proc/self/stat`, stderr and journal | works |
| Data locations | `~/.moe`, `~/Library/...` | `~/.moe` stays in v1; sockets and per-launch tokens under the runtime directory, logs under `$XDG_STATE_HOME/harbor`, shell preferences in `$XDG_CONFIG_HOME/harbor/shell.json` | works |
| Encrypted vault | `hdiutil` sparse bundle | gocryptfs on `~/.moe`, owned by the security file; off by default, "not available here" without FUSE | later (M6) |
| Dev run and headless service | `scripts/run.sh` | Same script; packaged `bin/harbor-service` | works |
| Platform proxies (`x86_64` means Intel Mac) | In `service/config`, `service/setup` | Replaced by `service/platform/info.py` facts | works |

## How

### Build driver

`scripts/harbor-build` gains `linux-doctor`, `linux-lock`, `linux-bootstrap`, `linux-preview`,
`linux-all`, `linux-package`, `linux-verify` and `linux-release`, dispatched to
`build-support/linux_pipeline.py`. That file imports the generic helpers from `pipeline.py`
(`Runner`, `clean_env`, `source_fingerprint`, `archive`). There is no stand-alone provenance writer
to import: it is built inline in `finalize()`, mixed with the ad-hoc signature check and the ZIP.
`SHA256SUMS` is written by `BoundReleaseAssets.write_checksums`, which tracks the release assets by
descriptor, and `verify_artifacts` assumes a ZIP and an app bundle (see "Release page and assets"). The Linux
driver gets its own `finalize` and verify functions that write the same `provenance.json` and
`SHA256SUMS` schema. `doctor()` in `pipeline.py` is not edited; every stage after it is
macOS-specific and a shared branchy driver would put the macOS release path at risk.

- `linux-doctor`: `platform.system() == "Linux"`, machine in `x86_64`, `aarch64`; tools `git`, `tar`,
  `xz`, `readelf`, `nfpm`, `desktop-file-validate`, `appstreamcli`, `bwrap`. The clone must not be
  shallow: the build number is `git rev-list --count HEAD`, so CI uses `fetch-depth: 0`.
- Stage order for `linux-all`: check locks, doctor, bootstrap, Linux QA, build `harbor-jail` and the
  engine pack in the glibc-floor container, assemble the tree, validate structure, validate native,
  relocation smoke, package, verify.
- `linux-preview` mirrors the macOS `preview`: no full QA, no distribution evidence,
  `build-info.json` carries `"preview": true`, names end in `-preview`, and preview output is never
  published.
- Output goes to `dist/<version>-<build>-<commit>[-preview]/linux-<arch>/`.

`build-info.json` replaces `Info.plist` for every version read (about, diagnostics, what's new).
The pipeline already writes one (`metadata()` in `pipeline.py`) with the keys `version`,
`build_number`, `commit`, `source_epoch`, `dirty`, `preview`, `architecture`, `minimum_macos`, plus
`engine`, `uv` and `google_oauth_client`. The Linux file keeps those names (it is `build_number` and
`architecture`, not `build` and `arch`, so the readers that exist today keep working), drops
`minimum_macos`, and adds `platform`, `glibc_floor` and `package_format`. `engine` is null when no
engine pack is in the tree.

`metadata()` itself reads the macOS `toolchain.json` (`CONFIG`) for the version and architecture and
rejects any build number that does not fit Apple's `CFBundleVersion` format (up to four digits plus
two optional dot parts). The Linux driver therefore calls its own `metadata()` twin that reads
`toolchain.linux.json`; the number check stays only as a length guard.

Readers that look for `Info.plist` today and need the same change: `service/personal_style.py`
(`_override_allowed()` reads `HarborPreviewBuild` from the plist) and the Swift `DiagnosticReport`
(the Linux shell reads `build-info.json` instead). `service/diagnostics.py` and
`service/tools/misc_t1.py` already read `build-info.json`.

### Toolchain pins and locks

Linux pins live in a new file, `build-support/toolchain.linux.json`, and Linux locks in
`build-support/locks.linux.json`. `locks.json` is not touched: it hashes `toolchain.json` and both
macOS locks together, so any edit there invalidates every macOS build.

`toolchain.linux.json`, per architecture: `python_archive_url`, `python_archive_sha256`,
`uv_archive_url`, `uv_archive_sha256`, `uv_binary_sha256`, tar member name (`uv-<triple>/uv`),
install directory name. Versions equal the macOS pins (Python 3.13.14, build 20260728, `uv` 0.12.1
for bootstrap and 0.12.23 for the bundled copy). The Python archive is
`cpython-3.13.14+20260728-<triple>-install_only_stripped.tar.gz` for `x86_64-unknown-linux-gnu` and
`aarch64-unknown-linux-gnu`, baseline instruction set (not the v2 or v3 builds, which can crash on
older CPUs).

Changes in `build-support/bootstrap_uv.py` and `build-support/uv_tool.py`:

- `CONFIG` and the `UV_*` constants become functions of `(system, machine)`.
- The `/usr/bin/curl` call with `PATH=/usr/bin:/bin` is replaced by `urllib.request` using the
  system CA bundle. Keep https only, the size cap, the time bound and the SHA-256 check before
  unpacking. Unpack with `tarfile` and validate member paths.
- The 64-bit Mach-O header check in `uv_tool.py` becomes an ELF check: magic `7f 45 4c 46`,
  `EI_CLASS` 2, `e_machine` 62 (x86-64) or 183 (aarch64).

Locks: `linux-lock` runs

```
uv pip compile --python-platform x86_64-manylinux_2_28  --only-binary :all: --generate-hashes ...
uv pip compile --python-platform aarch64-manylinux_2_28 --only-binary :all: --generate-hashes ...
```

from `requirements-runtime.linux.txt`, which is `requirements-runtime.txt` minus `laya-coreml`
plus whatever the other Linux files add (a D-Bus client library, the ONNX and speech runtimes).
Outputs: `requirements-runtime.linux-x86_64.lock`, `...-aarch64.lock`, and the same pair for tests.
`laya-coreml` is dropped because Core ML cannot run on Linux; `coremltools`, `numpy`, `sympy`,
`tokenizers` and `safetensors` arrive only as its dependencies, so the bundle shrinks. Sync keeps
`--require-hashes --only-binary :all: --strict`. Because `numpy` goes away with it, any Linux file
that adds a dependency pulling `numpy` back in must say so in its own decision.

### Bundled Python and tree layout

The tree is DESIGN section 9 plus the integration files below. Packages install it to
`/usr/lib/harbor`; the tarball installs it to `~/.local/share/harbor/<version>` with a `current`
symlink. Under Flatpak it is `/app/lib/harbor`.

```
bin/harbor            launcher script; resolves its own root with readlink -f; starts harbor-shell on the
                      system python3 and never starts the service on any Python but the bundled one
bin/harbor-shell      the GTK shell (Python source, system python3)
bin/harbor-service    diagnostic wrapper: bundled python -m uvicorn service.main:app
bin/harbor-jail       sandbox helper
bin/uv, bin/uvx
backend/service/      the service
backend/.venv/bin/python
engine/               llama-server pack, present only when built with one
lib/                  private gtk4-layer-shell (library and Gtk4LayerShell-1.0.typelib), used only where
                      the distro has none; the launcher sets GI_TYPELIB_PATH for it and the shell
                      loads the library with ctypes before `import gi` (no LD_PRELOAD)
share/doc/harbor/releases/<version>.md        what's-new source
share/applications/<APPID>.desktop
share/dbus-1/services/<APPID>.service
share/metainfo/<APPID>.metainfo.xml
share/icons/hicolor/{scalable,symbolic,16..512}
share/gnome-shell/extensions/...              the GNOME extension
build-info.json
```

`<APPID>` is a reverse-DNS id. The proposal is `io.github.<owner>.Harbor`, where `<owner>` is the
GitHub account that owns the repository; it changes if the project registers a domain. It is the D-Bus name, the desktop-file id, the
Flatpak id and the libsecret schema prefix, so it must be fixed before the first public build.

Assembly reuses the macOS steps: unpack the pristine Python tree, delete `EXTERNALLY-MANAGED` and the
console scripts that embed the build prefix, keep `python`, `python3`, `python3.13`, then
`uv pip sync --prefix`. One new step: run
`python -m compileall -q --invalidation-mode unchecked-hash -s <build root> -p <install root>` over
`backend/` and `site-packages` (`-s` and `-p` rewrite the build path stored in each `.pyc` so it does
not leak into tracebacks or fail the build-path scan). The service is started with
`PYTHONDONTWRITEBYTECODE=1` (it does not stop Python from reading `.pyc` files) and the install
directory is read-only, so without shipped `.pyc` files every cold start would compile about
200,000 lines. On macOS the sources are compiled in memory at each start for the same reason. A packaged build never falls back to
the system Python; the dev-checkout fallback is stripped as on macOS.

`validate_native_linux`, for every ELF in the tree:

- `readelf -d` shows no RPATH or RUNPATH, or only `$ORIGIN`-relative ones.
- No string contains the build prefix or the CI workspace path.
- `NEEDED` entries are either a file inside the tree (auditwheel-built wheels bundle their libraries
  under hashed names, for example `pillow.libs/libpng16-<hash>.so.16`, found through an
  `$ORIGIN`-relative RPATH) or on a system allowlist: `libc.so.6`, `libm.so.6`, `libdl.so.2`,
  `libpthread.so.0`, `librt.so.1`, `libutil.so.1`, `ld-linux-*`, and the three libraries the
  manylinux policy lets a wheel take from the host: `libgcc_s.so.1`, `libstdc++.so.6`, `libz.so.1`.
  Checked against the x86-64 wheels for `pydantic-core`, `watchfiles` and `pillow` at the pinned
  versions: all three need `libgcc_s.so.1` from the host, and `pillow` also needs `libstdc++.so.6` and
  `libz.so.1`. An allowlist that demanded these be bundled would fail the first build. Anything else
  is reported.
- `e_machine` matches the architecture being built.
- Wheels that ship a bad RPATH are listed as documented exceptions, never patched silently.

`relocation_smoke`: copy the tree to a temporary path that contains spaces and non-ASCII characters,
then run the same check macOS runs: `build-support/test_worker.py smoke` imports every module under
`service/`, then `service.main`, the document libraries and Pillow (encode and decode a PNG and a
JPEG), without starting the lifespan. On Linux this runs under the `bwrap` no-network profile, and it
means every macOS-only module must still import cleanly on Linux. The Linux driver adds one step
that macOS does not have: start the service with `HARBOR_HOME` in a temporary directory and
`GET /mode`.

The glibc floor is 2.28 (`manylinux_2_28`). `harbor-jail` and the `llama-server` pack are built in a
`manylinux_2_28`-style container so they do not raise it. The shell is Python and adds no compiled
code, so it adds nothing to the floor.

### Simulation QA and the test manifest

`build-support/test_worker.py` (the audit-hook guard that denies writes outside scratch, reads in the
real home, and non-local SQLite) is plain Python and stays. Only the outer `sandbox-exec` layer is
replaced, by `simulation_profile_linux()` in `linux_pipeline.py`:

```
bwrap --die-with-parent --unshare-all \
  --ro-bind /usr /usr --symlink usr/bin /bin --symlink usr/lib /lib --symlink usr/lib64 /lib64 \
  --ro-bind <repo root> <repo root> --ro-bind <git common dir> <git common dir> \
  --ro-bind <interpreter prefix> <interpreter prefix> --tmpfs /tmp --tmpfs $HOME \
  --bind <scratch> <scratch> --proc /proc --dev /dev \
  --setenv HOME <scratch>/home --setenv HARBOR_HOME <scratch>/harbor-home \
  python -B <scratch>/test_worker.py <kind> <target> --root <repo root> --scratch <scratch>
```

This mirrors `guarded()` and `simulation_profile()` in `pipeline.py`, which let the child read the
repository root, the shared git directory, the interpreter prefixes and its scratch directory, and
write only to scratch. `<kind>` is `script`, `pytest`, `smoke`, `fixture` or `guard-probe`. The
profile above is a sketch: a bind must exist on the host before `bwrap` starts, so `--symlink
usr/lib64 /lib64` is dropped on layouts that have no `/usr/lib64` (aarch64 Debian and Ubuntu put the
loader in `/lib`), and the exact bind list is settled by the first runs.

The fixed paths (`/usr/bin/git`, `/usr/bin/swiftc`, `/bin/bash`, `/usr/bin/sandbox-exec`, and the
`TRUSTED_PATH`, `TRUSTED_GIT` and `TRUSTED_BASH` constants in `scripts/run_simulation_qa.py`) stop being fixed; they come from `shutil.which`, resolved
once and printed in the QA report. A preflight runs `bwrap --unshare-all true`
and fails with a clear message when user namespaces are blocked (see "By distro"). Landlock through
`harbor-jail` is the fallback where `bwrap` cannot run. The reviewed-manifest drift rule and the exact
test counts stay.

`tests/linux_manifest.json` classifies every module once as `run`, `skip` (with a reason, for example
`darwin-only`) or `port`. The first draft comes from a search for `osascript`, `sandbox-exec`,
`libproc`, `process_identity`, `lsof`, `codesign`, `swiftc`, `/usr/bin/security`, `hdiutil` and
`platform.system` in `tests/`. The 92 `tests/*.swift` programs are dropped. The four attestation tests
(`test_runtime_proc_path`, `test_runtime_attestation_t0`, `test_attestation_reuse`,
`test_backend_ownership_no_disk_receipt`) get Linux variants once `peers.py` exists. Skip counts per
category go into `provenance.json` so a growing skip list is visible. `conftest.py` also sets `HOME` to
the temporary directory: it already sets `HARBOR_HOME`, but credential lock and marker files still
resolve under the real `~/.moe`, so plain `pytest` on Linux could touch real state. The gate stays
`scripts/test_replay_failure_fixes.py --jobs N --only-outside-simulation-qa`, then the `bwrap` runner;
bare `pytest tests/` is not the gate (TESTING.md).

### Release page and assets

Same tag `v<version>`, same page. Publishing today runs in `harbor-build.yml` through one of two
manual `workflow_dispatch` jobs, each tied to a GitHub environment that must name required reviewers
(the job fails before building otherwise): `release` (Developer ID and notarization) and
`release-ad-hoc` (the ad-hoc ZIP, no Apple credentials). The Linux upload is a third, separate job
behind its own environment (`release-linux`), so a Linux publish never depends on Apple secrets and
the two macOS paths stay mutually exclusive. Added assets:

- `Harbor-<version>-<build>-linux-x86_64.tar.xz`
- `Harbor-<version>-<build>-linux-aarch64.tar.xz`

The first line of the page lists every download. A short "Install on Linux" section sits beside the
macOS "First launch" section: the tarball one-liner, the apt, dnf, zypper and pacman repository
setup, and the AUR recipe. The tarball SHA-256 and a `gh attestation verify` line go in the page
body. `.deb`, `.rpm`, the Arch package and the Flatpak are not release assets; a separate
`repo-publish` job sends them to the package host, keyed by the same version and build.

Code changes this needs:

- `BoundReleaseAssets` and `publication_asset_set` move from "one arm64 ZIP" to a per-platform schema:
  macOS arm64 required, macOS Intel optional, Linux tarball required for each enabled architecture.
- The arm64 literals in `build-support/release.py` (lines 123 and 676) and `pipeline.py:1042` are
  generalised, or Linux candidates fail `verify_artifacts`.
- `verify_artifacts` accepts a Linux candidate with `engine: null` and no engine smoke evidence.
- A `linux` input on `workflow_dispatch` keeps the Linux assets off a release until the distro matrix
  has been green for several releases.

The tarball is built reproducibly: sorted names, `mtime=SOURCE_DATE_EPOCH`, uid and gid 0, xz.

### Signing and integrity

No Apple signing exists on Linux (see "Dropped"). What replaces it:

1. `SHA256SUMS` in the candidate directory; the tarball's SHA-256 in the release body.
2. A GitHub build-provenance attestation for each tarball, checked with `gh attestation verify`. It is
   not a release asset.
3. One OpenPGP key, held as `HARBOR_LINUX_GPG_PRIVATE_KEY` (and passphrase) in the `release-linux`
   environment. `nfpm` signs `.deb` and `.rpm` (`key_file`, `key_id`; passphrase through
   `NFPM_RPM_PASSPHRASE` and `NFPM_DEB_PASSPHRASE`). The repository job signs apt `Release` and rpm
   `repomd.xml`. The public key is installed to `/etc/apt/keyrings/harbor.gpg` (apt, deb822
   `Signed-By`) and referenced as `gpgkey=` in the `.repo` file. A `harbor-archive-keyring` package
   lets the key roll over without breaking upgrades.
4. `harbor update` verifies the tarball's SHA-256 and the OpenPGP signature before swapping the
   `current` link. Where the signature file is hosted is open (see "Not yet proven").

`nfpm` has no signature block for the Arch format. The Arch repository signs its database and
packages with `gpg` in the publish job; the AUR recipe pins `sha256sums`.

### Native packages and repositories

`nfpm.yaml` per architecture: name `harbor`, version `<ver>`, release `<build>`; contents map the tree
to `/usr/lib/harbor`, a symlink `/usr/bin/harbor`, and the desktop, metainfo, icon, D-Bus service and
GNOME extension files. Payload compression is xz for both `.deb` and `.rpm`.

Dependencies follow DESIGN section 9: the system libraries the shell imports are declared, with
distro-specific names in `nfpm` `overrides` (names in "By distro"). Everything else is a recommendation
(PipeWire tools, Tesseract, `gocryptfs`, `ffmpeg`, `xdg-utils`, `wl-clipboard`, a Secret Service).
The post-install script only refreshes icon and desktop caches when the tools exist (`|| true`) and
prints the repository key notice. The pre-remove script asks a running Harbor to quit, best effort.

Hosting: object storage behind HTTPS with a CDN, not GitHub Pages (a published site is limited to
1 GB and about 100 GB of bandwidth a month, which a few versions of a bundle for two architectures
and two formats would pass). `apt-ftparchive` or `reprepro` for apt, `createrepo_c` for dnf and
zypper, a signed pacman database for Arch. Suites: `stable`, plus `preview` if previews are ever
published. The publish job keeps the last N versions.

User files: `/etc/apt/sources.list.d/harbor.sources` (`Types: deb`, `URIs`, `Suites: stable`,
`Components: main`, `Architectures: amd64 arm64`, `Signed-By: /etc/apt/keyrings/harbor.gpg`);
`/etc/yum.repos.d/harbor.repo` with `gpgcheck=1` and `repo_gpgcheck=1` (the same URL works for
`zypper addrepo`); a `[harbor]` section in `pacman.conf` with `SigLevel = Required`.

AUR `harbor-bin`: `source_x86_64` and `source_aarch64` point at the release tarballs, `noextract`,
`options=('!strip')`, `sha256sums_*` pinned.

Not used as builders: Open Build Service, COPR and Launchpad PPAs. All build without network, so the
hash-locked wheels and the Python archive would have to be vendored into source packages, and distro
rules about bundled libraries and prebuilt binaries would apply. A tree with a bundled interpreter,
47 hash-pinned wheels (the count in `requirements-runtime.lock`) and a prebuilt engine will not be
accepted into distro archives, so those repositories are out of scope.

Policy to state in the docs: the bundled wheels carry their own copies of some libraries (Pillow ships
libpng, libjpeg, freetype, libwebp and others under `pillow.libs`; `lxml`'s extension files need no XML library from the host)
and the interpreter archive carries its own copy of what it was linked with, so a security fix in
those means rebuilding and releasing the whole tree; distro updates to them do not reach it. A few
libraries are not carried and do come from the host: `libgcc_s`, `libstdc++` and `libz` (see
`validate_native_linux`), so those do follow distro updates.

### Starting the service

The shell (`harbor-shell`) implements the `BackendManager.swift` contract. The differences from macOS
come from DESIGN section 3 (Unix socket transport) and are marked.

- **Command.** `<root>/backend/.venv/bin/python -m service.linux_entry` (a Python entry point, not the
  `uvicorn` command line), with the working directory at `<root>/backend`. It builds
  `uvicorn.Config("service.main:app", fd=3, http=<protocol subclass that reads SO_PEERCRED>,
  timeout_graceful_shutdown=2, access_log=False, proxy_headers=False)`. The shell has already bound
  and is listening on `$XDG_RUNTIME_DIR/harbor/backend.sock` (directory mode 0700; if
  `XDG_RUNTIME_DIR` is unset, `$XDG_STATE_HOME/harbor/run`, mode 0700) and passes that listener as
  descriptor 3. macOS passes `--host 127.0.0.1 --port 8765` instead. uvicorn's `fd` option calls
  `socket.fromfd(fd, AF_UNIX, SOCK_STREAM)`, so it does take a Unix listener (read in uvicorn's
  `config.py`; not run here). It does not give the service the peer's credentials; the protocol
  subclass does: see "Who owns the socket, and who is the parent" and "Not yet proven". The shell
  sends `Host: 127.0.0.1:8765` on every request.
- **Environment.** Inherited, minus `PYTHONPATH`, `PYTHONHOME`, `PYTHONSTARTUP`, `PYTHONUSERBASE`,
  `PYTHONEXECUTABLE`, `PYTHONPYCACHEPREFIX` (the six keys in `inheritedPythonPathKeys`), and minus any
  inherited `HARBOR_BROWSER_BRIDGE_CONTROL`, `HARBOR_LAUNCH_NONCE` and `HARBOR_REGION`. `HOME` is
  kept. Set: `PYTHONUNBUFFERED`, `PYTHONNOUSERSITE`, `PYTHONDONTWRITEBYTECODE`,
  `HARBOR_CREDENTIAL_GENERATION`, `HARBOR_CREDENTIAL_PIPE` (`v1:<st_dev>:<st_ino>`),
  `HARBOR_LAUNCH_NONCE`, `HARBOR_REGION`, and the browser-bridge socket path under
  `$XDG_RUNTIME_DIR/harbor/`. On macOS `HARBOR_REGION` is the two-letter system region from
  `Locale.current`; on Linux it is taken from `LC_ALL`, then `LC_MESSAGES`, then `LANG` (the part
  after `_` and before `.` or `@`), and is passed only when it is two ASCII letters, as on macOS.
  Without it, `service/proactive/autoadd.py` (`_region_code`) already falls back to `LC_ALL`,
  `LC_CTYPE`, then `LANG`; if none names a known region (`LANG=C`, or `en` alone) the country code is
  unknown and a saved number with no country code is not matched to a chat handle.
- **Stdin frame.** `HRBRCP1\n`, a `uint32` length, then JSON. On Linux the JSON adds the shell's
  `pid`, process start time and `boot_id` (credential frame version 2; DESIGN section 3, parent watch). `service/credential_pipe.py`
  needs no change except to read the version 2 fields; it uses only `fcntl`, `select` and `os.fstat`.
- **Readiness.** `GET /mode` over the socket. 20-second start budget; probe every 5 seconds when up,
  2 seconds when down; three misses mean down.
- **Exit codes.** 75 (unfinished reset, `service/harbor_reset.REFUSED_EXIT`) and 76 (vault locked,
  `service/vault.LOCKED_EXIT`) map to the same card states as on macOS.
- **Restart.** After 1, 5 and 15 seconds within a 10-minute window, then stop and say so.
- **Quit.** SIGTERM, wait 5 seconds, SIGKILL.
- **Log.** `$XDG_STATE_HOME/harbor/backend.log` (default `~/.local/state/harbor`), directory 0700, file
  opened `O_CREAT|O_APPEND|O_NOFOLLOW`, mode 0600, rotated at 5 MiB to `.1`. When `JOURNAL_STREAM` is
  set the shell also writes to the journal. macOS writes to the temporary directory, which is private
  per user there; `/tmp` on Linux is shared and predictable, so this is a required change.

### Who owns the socket, and who is the parent

On macOS the app decides who owns port 8765 with `lsof` and `proc_pidinfo`. With a Unix socket the
shell creates the listener, so "a stranger holds the port" cannot happen for the UI path. The rules
that remain:

- **Incarnation.** `(pid, starttime, boot_id)`. `starttime` is field 22 of `/proc/<pid>/stat`, parsed
  after the last `)` so a space in the command name cannot shift fields. `boot_id` is
  `/proc/sys/kernel/random/boot_id`.
- **In-memory receipt.** Pid, start time, boot id, executable path (`readlink /proc/<pid>/exe`, with a
  trailing ` (deleted)` treated as a mismatch), backend root and nonce, recorded after spawn and never
  read back from disk. The check that the child is the peer is `SO_PEERCRED` on the first accepted
  connection, instead of an `lsof` listener check. `~/.moe/backend-runtime.json` keeps its schema and
  rules (`O_EXCL|O_NOFOLLOW`, 0600, `nlink` 1, fsync, rename).
- **TCP listeners.** Three things can still listen on loopback TCP, all off by default: the UI port
  127.0.0.1:8765 (turned on by pairing a phone or by a developer setting), the phone gateway and the
  browser extension's own loopback port (off until the user pairs). For these, listener lookup parses `/proc/net/tcp`
  and `/proc/net/tcp6` for state `0A`, maps socket inodes to pids through `/proc/<pid>/fd/*`
  (`socket:[inode]`, same user only), and falls back to `ss -ltnpH sport = :<port>`. It handles
  `::ffff:127.0.0.1` in `tcp6`. It never calls `lsof`, which minimal Fedora, Arch and openSUSE
  installs may not have. A listener whose owner cannot be read (hidden `/proc`, another pid
  namespace) is reported as "unknown owner" and never signalled.
- **Peer attribution.** `service/platform/linux/peers.py` implements the names the callers
  already use (`process_path`, `process_identity`, `process_bsdinfo`, `native_connection_owner`,
  `socket_identity`) plus `process_command` (reads `/proc/<pid>/cmdline`, replacing
  `/bin/ps -ww -p <pid> -o command=` in `harbor_reset.py:715` (`_command_of`) and
  `engine/manager.py:424`), and a parent lookup (`engine/manager.py:415`, `/bin/ps -p <pid> -o
  ppid=`) that replaces `ps` with field 4 of `/proc/<pid>/stat`. The callers are `personal_style.py`,
  `parent_watch.py`, `harbor_reset.py`, `engine/manager.py` and, in `service/inference/`,
  `attributed_transport.py`, `power_tier.py` and `bundled_peer.py`. `attributed_transport.py` and
  `bundled_peer.py` also import `tcp_listeners` (today an `lsof` call), and `attributed_transport.py`
  imports `read_private`, so `peers.py` provides those names too; `tcp_listeners` is the listener
  lookup in the previous bullet. `caller_is_parent_app` (`harbor_reset.py:467`) keeps its rule (the
  caller is the process that launched this service) but compares pid, start time and boot id from the
  launch frame, not an executable named `Harbor`; its `_tcp_peers` check (line 445, which counts
  established IPv4 sockets of a pid through `proc_pidinfo`) has no meaning on a Unix socket and is
  replaced by the `SO_PEERCRED` result. The shell is Python, so `/proc/<ppid>/exe` is the interpreter.
- **Parent watch.** `service/parent_watch.py` keeps its injectable control flow. The poll loop
  (`watch()`) already ends when `getppid()` differs from the pid recorded at start, so a re-parent to a
  subreaper (`systemd --user` or a container init, not pid 1) is already noticed once the watch is
  running. What fails on Linux is `decide()`: it only returns `GONE` for `parent <= 1` (line 64),
  so a service whose parent died during import and was re-parented to a subreaper looks alive, and
  it returns `WATCH` only for the executable names in `APP_EXECUTABLES` (line 30), which a Python
  shell is not. Changes: compare the launch-frame pid, start time and boot id with the live parent at
  start, and treat a mismatch as `GONE`; replace the `APP_EXECUTABLES` check with that comparison; the service itself calls `prctl(PR_SET_PDEATHSIG, SIGTERM)` through `ctypes` at start (the shell does not
  set it for the child), then re-checks `getppid()` to close the race. `PR_SET_PDEATHSIG` fires when the thread that spawned the child exits, so the shell
  spawns the service from its main thread; the 1-second poll stays the primary mechanism.
- **No wrapper between them.** `bin/harbor` ends with `exec`, so the process the service sees as its
  parent is the shell itself.

### Open at login

The shell writes `$XDG_CONFIG_HOME/autostart/<APPID>.desktop`:

```
[Desktop Entry]
Type=Application
Name=Harbor
Exec=<install root>/bin/harbor --background
Icon=<APPID>
TryExec=<install root>/bin/harbor
NoDisplay=true
X-GNOME-Autostart-enabled=true
```

`<install root>` is written out in full: `/usr/lib/harbor` for packages, and for the tarball
`~/.local/share/harbor/current` (the `current` link, so `harbor update` does not leave a stale path).
A bare `harbor` would depend on `~/.local/bin` being in the session's `PATH`, which neither the
systemd user manager nor most login sessions guarantee; and `TryExec` suppresses the entry when its
program cannot be found. There is no start delay key: `X-GNOME-Autostart-Delay` is not in
systemd's list of honoured keys (`systemd-xdg-autostart-generator`), and GNOME forum answers say it
does not exist in current gnome-session. Instead the shell starts at once, and the icon appears when
a host does (see "No status-icon host"). To disable, delete the file; if a system copy
exists in `/etc/xdg/autostart`, write `Hidden=true` instead (autostart spec 0.5). Status values:
enabled (file exists, not `Hidden`, passes `OnlyShowIn` and `NotShowIn` for `XDG_CURRENT_DESKTOP`),
not registered, and unsupported session. The last applies when `XDG_CURRENT_DESKTOP` is not a
desktop known to honour autostart and `systemctl --user is-active xdg-desktop-autostart.target`
is not active.

Sandboxed (Flatpak): call `org.freedesktop.portal.Background.RequestBackground` with
`{reason: "Show Harbor in the tray and run Brief", autostart: true, commandline: ["harbor", "--background"]}`
and read `autostart` in the response (the documented options are `reason`, `autostart`,
`commandline`, `dbus-activatable` and `handle_token`; the response carries `background` and
`autostart`). The portal page does not say who writes the autostart file; the working assumption is
that the portal does and the app must not (see "Not yet proven"). `SetStatus` (version 2 of the
interface; message of at most 96 characters, one line) can publish a one-line status.

Sway, Hyprland, niri and river do not run XDG autostart unless the session starts
`xdg-desktop-autostart.target`. niri's own documentation says a systemd session (`niri-session`)
supports xdg-desktop-autostart; whether `uwsm` does is not confirmed. When the target is not active,
setup shows the line to add: Sway `exec harbor --background`; Hyprland
`exec-once = harbor --background`; niri `spawn-at-startup "harbor" "--background"` (niri's
documented form: the program, then each argument in quotes). The Sway and Hyprland lines are from
memory (see "Not yet proven").
A tray-only app that fails to start looks absent, so setup finishes by checking that the backend
answers `GET /mode` and that a status-icon host exists, and says what is missing.

### Single instance and D-Bus activation

The shell is a `Gio.Application` with application id `<APPID>`, which owns that name on the session
bus and implements `org.freedesktop.Application` (`Activate`, `Open`, `ActivateAction`). The desktop
entry has `DBusActivatable=true` and Actions for Ask, Brief, Day and Settings. The service file is
`share/dbus-1/services/<APPID>.service`, `Exec=/usr/bin/harbor --gapplication-service`. The desktop
file must be named `<APPID>.desktop` and the object path is the id with dots turned into slashes
(freedesktop desktop-entry specification, D-Bus activation). That `Exec` path is right for packages
only. The tarball install script copies the desktop entry to `~/.local/share/applications/` and the
service file to `~/.local/share/dbus-1/services/`, with `Exec=` pointing at
`~/.local/share/harbor/current/bin/harbor`, because the session bus does not read inside the tree.

- `Activate(platform_data)` opens the card and passes `platform_data["activation-token"]` to the
  Wayland activation request so the compositor may focus it; X11 uses `_NET_ACTIVE_WINDOW`.
- `Open(uris)` offers dropped files to Ask.
- `ActivateAction("ask"|"brief"|"day"|"settings"|"quit")` backs the launcher entries; `harbor ctl`
  uses the same name.
- A private interface `<APPID>.Control`: `Version() -> (version, build, preview)`, `Quit()`, property
  `ShuttingDown`.

The three macOS outcomes are kept. On macOS they depend on where the running copy lives, not on its
version (`SingleInstance.handOver` compares bundle folders): a second launch from the same folder
activates the running copy and exits 0; from a different folder (usually another version) it asks
"Quit it and open this one"; a peer that is shutting down is waited for. On Linux the folder is the
canonical install root read from `<APPID>.Control` (`Version()` also returns it), so a package copy
and a tarball copy count as different, and the wait uses `NameOwnerChanged` for up to
`FirstRunSetup.peerQuitWait` (25 seconds). Because a `Gio.Application` second process is handed to
the name owner by default, the "different copy" check has to run before the application registers,
or the second process never gets to ask. The
shutdown record is `$XDG_RUNTIME_DIR/harbor/shutting-down.json`, not a setting. With no session bus:
`flock` on `$XDG_RUNTIME_DIR/harbor/instance.lock` and an `AF_UNIX` `control.sock` (mode 0600).

Native and Flatpak copies cannot see each other's bus name or each other's `$XDG_RUNTIME_DIR/harbor`
(Flatpak gives the app its own runtime subdirectory). The UI transport is a Unix socket, so there is no
loopback port to find the other copy by unless the developer port or the browser-extension port is
on. How a second flavour learns that another Harbor is running is not settled (see "Not yet proven").

### Sleep and wake

On the system bus the shell calls `org.freedesktop.login1.Manager.Inhibit("sleep", "Harbor", "Saving
state before suspend", "delay")` and keeps the returned descriptor. On `PrepareForSleep(true)` it asks
the service to flush and pause schedulers, then closes the descriptor. On `PrepareForSleep(false)` it
takes the lock again and tells the service to wake (re-probe engine, network, proactive schedulers).
The route names and the service-side behaviour belong to the activity and power file; this file fixes
only that the shell does the logind part. The session object's `LockedHint` property pauses proactive
speech while the screen is locked. It is only a hint: the desktop sets it through `SetLockedHint`, and
`swaylock` and `hyprlock` often do not, so on wlroots it may stay false. The session's `Lock` and
`Unlock` are signals that carry a request to lock or unlock, not the current state, so they are not
used as one. The service-side fallback from DESIGN section 3 (compare `CLOCK_BOOTTIME` with
`CLOCK_MONOTONIC` every tick, a gap over 10 seconds means suspend) works with no bus. Inside Flatpak
the system bus is closed by default; the app would need `--system-talk-name=org.freedesktop.login1`,
which a store review may refuse, so only the gap detector is assumed there. The delay inhibitor is
capped by `InhibitDelayMaxUSec` (logind's `InhibitDelayMaxSec`, default 5 seconds), so the flush must
finish in about a second or two.

### No status-icon host

At launch the shell calls `NameHasOwner("org.kde.StatusNotifierWatcher")` and reads
`IsStatusNotifierHostRegistered`, and watches `NameOwnerChanged` so the icon appears when an extension
is enabled later. With no host it shows one notification: the launcher entry and the hotkey open
Harbor, and on GNOME the "AppIndicator and KStatusNotifierItem Support" extension (extensions.gnome.org
id 615) adds the icon. Packages suggest `gnome-shell-extension-appindicator` but never depend on it:
installing an extension does not turn it on. If there is no notification daemon either, the shell
writes the same text to stderr and opens the card once. The tray is never the only way in. In Flatpak
the app needs `--talk-name=org.kde.StatusNotifierWatcher` to register an icon at all (Flatpak's
desktop-integration page names this permission), and without it the shell takes the same no-host path.

### Updates

- **Packages.** The package manager updates them. GNOME Software and KDE Discover show the update
  through PackageKit when the repository carries AppStream data. `share/metainfo/<APPID>.metainfo.xml`
  carries a `<releases>` block generated from `docs/releases/<version>.md`.
- **Tarball.** `harbor update` downloads the new tarball from the release URL, verifies SHA-256 and the
  OpenPGP signature, unpacks beside the old version, repoints `current`, asks the running copy to quit
  and start again through `<APPID>.Control.Quit()`, and keeps the previous version for rollback. The
  install script refuses a tree with `"preview": true` unless given `--allow-preview`.
- **What's new.** `release_notes_path()` in `service/tools/misc_t1.py` reads the notes; it needs the
  change listed under "Changes to existing code" to find `<root>/share/doc/harbor/releases`.
  `service/harbor_about.py` (`whats_new`) is a fixed text and reads no file.
- **Later.** An optional daily `latest.json` request for a "new version available" note. It would be
  the only update-related outbound call, so it stays off until the user turns it on in Settings.

### Reset, diagnostics, timeline, first-launch reset

- **`/resetharbor`.** The service half is unchanged (marker `~/.moe/.reset-pending`, `KEEP_ENTRIES`,
  rename-to-trash, exit code 75). The shell half: clear `shell.json`, delete the secret items (Secret Service entries with
  schema `<APPID>.Credential`) and the encrypted fallback file, remove the autostart file, close the
  notification ids the shell tracked (`CloseNotification`; the specification has no "remove all"),
  remove `$XDG_CACHE_HOME/harbor` and `battery_history.json`, call `POST /assistant/reset_harbor`
  (admission through `require_app_caller`), then `execv` its own binary. `HARBOR_KEYCHAIN_LEGACY=off`
  by default on Linux. Any new Linux state directory (state, runtime, cache) must be added to the reset
  clear lists, because `resume_or_exit()` runs at import time before any store opens. In Flatpak,
  `flatpak permission-reset <APPID>` is the nearest thing to `tccutil`; native Linux apps have no
  permission store, and the reset page says so.
- **Diagnostic report.** The schema and the scrubber move into the service, shared by both shells. The
  Linux shell adds: distro (`ID`, `VERSION_ID` from `/etc/os-release`), kernel, architecture, glibc
  version, `XDG_CURRENT_DESKTOP`, `XDG_SESSION_TYPE`, whether a status-icon host exists, portal
  backends present (`org.freedesktop.impl.portal.desktop.*`), package format (from `build-info.json`,
  `FLATPAK_ID`), autostart mechanism, secret store kind, and whether `bwrap` works. The scrubber also
  removes `/home/<user>` and `/var/home/<user>`. Files keep `O_NOFOLLOW|O_EXCL`, 0600, fsync, rename
  under `~/.moe/diagnostics`. `harbor doctor` (DESIGN section 12) prints the same probe.
- **Launch timeline.** Process start is boot time minus `starttime / sysconf(SC_CLK_TCK)` from
  `/proc/self/stat`. Same milestones (finished launching, card or icon shown, service started, service
  ready, Day and Brief loaded). Lines go to stderr with the prefix `harbor[timeline]`; under a unit they
  reach the journal (`journalctl --user -t harbor`). Names and milliseconds only.
- **Fresh Start.** Not enabled on Linux in v1. When it is, settings live in
  `$XDG_CONFIG_HOME/harbor/shell.json`, the `UserDefaults` plist export becomes a JSON copy at
  `~/.moe/backups/fresh-start-<id>-<ts>/defaults.json`, and the marker `~/.moe/.fresh-start-done.json`
  and the file lists are unchanged. A tarball user upgrading from a pre-release Linux build with no
  marker must not have settings moved aside once.

### Data locations

`~/.moe` stays the data root in v1. Security checks in both Swift and Python `stat` it (credential
generation, config digest, `backend-runtime.json`), the vault mounts over it, and moving it means
changing all of them together or the service is quarantined at launch. New Linux-only files:

| Path | Holds | Mode |
|---|---|---|
| `$XDG_RUNTIME_DIR/harbor/` | sockets, instance lock, shutdown record, browser-bridge socket | 0700 |
| `$XDG_STATE_HOME/harbor/` | backend log, `battery_history.json` | 0700 |
| `$XDG_CACHE_HOME/harbor/` | caches | 0700 |
| `$XDG_CONFIG_HOME/harbor/shell.json` | shell preferences | 0600 |

`service/vault.py` reads `~/Library/Application Support/Harbor/Vault/vault.json` and exits 76 when the
file exists and `~/.moe` is not a mount point. On Linux the state file moves to
`$XDG_CONFIG_HOME/harbor/vault.json`, and the Linux service never reads the macOS path, so a macOS
home copied to Linux cannot create a vault that cannot be unlocked. The same path helper replaces
`~/Library` in `service/engine/mode.py` and `service/inference/local_peer.py`. In Flatpak,
`--persist=.moe` keeps the fixed `~/.moe` inside `~/.var/app/<APPID>`.

### CI

New workflow `.github/workflows/harbor-linux.yml`. `harbor-build.yml` and `regression-gate.yml` and
their two required check names stay as they are. Jobs:

1. `linux-locks`: regenerate both locks, fail on drift.
2. `build`: matrix `ubuntu-24.04` and `ubuntu-24.04-arm`, `fetch-depth: 0`, cache only
   `.harbor-build/uv-cache`; `linux-preview` on pull requests, `linux-all` on `main` and tags.
3. `python-regressions-linux`: `scripts/test_replay_failure_fixes.py --jobs 4
   --only-outside-simulation-qa`.
4. `simulation-qa-linux`: the `bwrap` runner. A setup step relaxes
   `kernel.apparmor_restrict_unprivileged_userns` if the runner enforces it.
5. `package`: `nfpm`, `desktop-file-validate`, `appstreamcli validate`, `lintian` and `rpmlint`
   (advisory).
6. `distro-smoke`: the matrix in "By distro".
7. `flatpak-build`: later.
8. `repo-publish` and `attest`: tags only, behind the `release-linux` environment.

Actions stay pinned by commit SHA. The new required checks, `Verified Linux artifact` and
`python-regressions-linux`, are added to the `verify` aggregator only after several green runs
(DESIGN section 12). There is no GPU job: no engine is required to build. A canary job on
`ubuntu-26.04` is added when that label is stable.

## By desktop

Build and packaging are the same on every desktop. This is the lifecycle part, from the research.

| Feature | GNOME Wayland | KDE Plasma Wayland | COSMIC | wlroots (Sway, Hyprland, niri) | X11 (Xfce, Cinnamon, MATE, Plasma X11) |
|---|---|---|---|---|---|
| Tarball and package install | works | works | works | works | works |
| XDG autostart | works | works | expected, not confirmed | works only if the session starts `xdg-desktop-autostart.target` (niri's `niri-session` does; `uwsm` is unconfirmed); else one config line | works |
| Background portal autostart (sandboxed) | works (GNOME backend) | works (KDE backend; a tray quirk reported on Plasma 6.7) | not confirmed | not available (the wlr backend has none); config line | not confirmed (GTK and Xapp backends) |
| D-Bus activation, single instance | works | works | works | works | works |
| Focus by activation token | works | works | expected | works where `xdg-activation-v1` is implemented | works (`_NET_ACTIVE_WINDOW`) |
| Status-icon host | needs the AppIndicator extension (Ubuntu enables it; Fedora does not) | native | not confirmed | needs a bar with a tray (Sway has one; others use Waybar and similar) | works (Xfce needs its status-notifier plugin) |
| Launcher-entry fallback | works | works | works | works through fuzzel, wofi, rofi | works |
| logind sleep delay lock | works | works | works | works | works |
| `LockedHint` | set | set | not confirmed | often not set by the locker | partial |
| Secret Service | gnome-keyring | KWallet bridge | no default daemon; encrypted-file fallback unless one is installed | encrypted-file fallback unless a daemon runs | works with a daemon, else fallback |
| Flatpak edition | works | works | portal coverage not confirmed | partial: no Background or GlobalShortcuts unless the GTK or GNOME portal is installed | works through `fallback-x11` |
| CI coverage | manual and nightly | manual and nightly | manual | automated (headless Sway) | automated (Xvfb) |

DESIGN section 12 allows four states per feature and desktop: works, works with a stated limit,
hidden with a reason, dropped. "Expected, not confirmed" and "not confirmed" above are not states.
Until a real run settles them, each such cell counts as "works with a limit", the limit being that
it is unproven there and the fallback in the same row (the config line, the launcher entry, the
encrypted-file store) is what the user is told about.

Weston headless covers the generic Wayland client path for all desktops (planned; as built, no
job runs Weston: see "As built" under "By distro"). GNOME 50 removed the X11
session and Ubuntu 26.04 follows (search-snippet evidence); X11 rows apply to the desktops that still
ship it.

### By distro

| Family | Package | Shell dependencies (names) | Notes |
|---|---|---|---|
| Debian 13, Ubuntu 26.04 and later | `.deb` from the apt repository, or `apt install ./harbor.deb` | `python3-gi`, `python3-gi-cairo`, `gir1.2-gtk-4.0`, `gir1.2-adw-1`, `gir1.2-gtk4layershell-1.0`, `bubblewrap` | `gir1.2-gtk4layershell-1.0` and `libgtk4-layer-shell0` are in Debian trixie and Ubuntu 26.04 (resolute), per the distributions' package search pages; the system copy is used. Ubuntu restricts user namespaces through AppArmor (optional in 23.10, on by default in 24.04); the plan was for the `.deb` to install the AppArmor profile that lets `bwrap` use `userns` (as built, no package carries it: `SHIP_APPARMOR_PROFILE = False`), else `harbor-jail` uses Form B (Landlock plus seccomp). Ubuntu ships the AppIndicator extension on. |
| Ubuntu 24.04, 25.04 and 25.10, Mint 22, Pop!_OS 24.04 | The same `.deb`, with its own copy of gtk4-layer-shell | `python3-gi`, `python3-gi-cairo`, `gir1.2-gtk-4.0`, `gir1.2-adw-1`, `bubblewrap` (no layer-shell package: none exists to declare) | Ubuntu's package search shows no `gtk4-layer-shell` package for 24.04 (noble) or for 25.04 and 25.10: the first Ubuntu release that has it is 26.04. Mint 22 and Pop!_OS 24.04 build on 24.04. The package therefore installs a private build of the library (MIT) and its typelib in `/usr/lib/harbor/lib`; the shell loads it with `ctypes.CDLL("libgtk4-layer-shell.so.0")` before `import gi` and the launcher sets `GI_TYPELIB_PATH`. The shell probes it at start and drops to the floor rung if it fails. Not built or tested yet. |
| Fedora (current and previous) | `.rpm` from the dnf repository | `python3-gobject`, `python3-cairo`, `gtk4`, `libadwaita`, `gtk4-layer-shell`, `bubblewrap` | `gtk4-layer-shell` is in Fedora 43, 44 and 45 (package page). Fedora Workstation has no tray support by default. SELinux enforcing is untested (see "Not yet proven"). |
| RHEL, Alma, Rocky 10 | The same `.rpm`, with its own copy of gtk4-layer-shell | `python3-gobject`, `python3-cairo`, `gtk4`, `libadwaita`, `bubblewrap` | gtk4-layer-shell is not packaged in RHEL 10 (and no page lists it in EPEL 10), so the private copy ships as on Ubuntu 24.04 and no dependency names it. Not checked on a running system. |
| openSUSE Tumbleweed | same `.rpm`, `zypper addrepo` | `python3-gobject`, `python3-cairo`, `libgtk-4-1`, `typelib-1_0-Gtk-4_0`, `typelib-1_0-Adw-1`, `libgtk4-layer-shell0`, `typelib-1_0-Gtk4LayerShell-1_0`, `bubblewrap` | The system copy is used. openSUSE splits each GObject typelib into its own `typelib-1_0-*` package; the `gtk4-layer-shell` spec confirms `typelib-1_0-Gtk4LayerShell-1_0`, the other names follow the same pattern and are unconfirmed. Use weak dependencies only where a name differs. |
| openSUSE Leap 16 | same `.rpm`, `zypper addrepo` | `python3-gobject`, `python3-cairo`, `libgtk-4-1`, `typelib-1_0-Gtk-4_0`, `typelib-1_0-Adw-1`, `bubblewrap` | gtk4-layer-shell is not packaged on Leap 16: the private copy ships and no dependency names it. |
| Arch, Manjaro, EndeavourOS | AUR `harbor-bin`, or a pacman repository | `python-gobject`, `python-cairo`, `gtk4`, `libadwaita`, `gtk4-layer-shell`, `bubblewrap` | `lsof` and `iproute2` are not assumed; `ss` is optional. |
| Immutable distros (Silverblue, Bazzite, Aeon) | Tarball into `$HOME` | Those the image already has | The tarball needs no root, but its shell still needs system PyGObject, GTK 4 and libadwaita from the image, and the tarball therefore carries the private gtk4-layer-shell copy too (used where the image has none). |
| Ubuntu 22.04, Debian 12, RHEL 9 | Service, CLI and cloud mode only in v1; no card | Not applicable | The native shell needs newer GTK 4 than these ship (DESIGN section 1). A reduced Flatpak edition comes after v1. |
| Alpine and other musl | Not supported | | glibc only. |

No package depends on libsecret: the service reaches the keyring over D-Bus with SecretStorage. A
Secret Service provider (GNOME Keyring, KWallet or KeePassXC) is a recommendation.

Package names above are the expected names and are checked by the distro smoke job; any that differ
are fixed in `nfpm` `overrides`, not in this table. gtk4-layer-shell package names in particular are
not confirmed for every distro.

`distro-smoke` containers (x86-64, and aarch64 where an image exists): Ubuntu 24.04 and 26.04, Debian
13, Fedora current and previous, Alma 10, openSUSE Tumbleweed and Leap 16, Arch (x86-64 only; the
official Arch image has no arm64 build, which is disclosed in the CI output). Each installs the
package, runs as a non-root user under `dbus-run-session`, relocates the tree, starts the service,
checks `GET /mode` and `/identity`, runs `harbor --version`, then uninstalls. Tests that need a user
manager run in a systemd-enabled container (`podman --systemd=always`) or a VM.

**As built (2026-12-11).** The paragraph above is the plan. What runs is
`tests/linux/packages/try_all.sh`, from the `linux-distros` job of `linux-build.yml`: on every pull
request, every push to `linux/full` and nightly from `main`, and on a push to another `linux/`
branch without a pull request only when it changes packaging, doctor or build paths (the `plan`
step decides). x86-64 only, in six images pinned by digest in
`tests/linux/packages/images.txt` (the nightly run takes their newest): `ubuntu:24.04`,
`ubuntu:26.04`, `debian:13`, `fedora:latest`, `opensuse/tumbleweed:latest` and
`archlinux:latest`. Fedora's previous release, Alma 10, Leap 16 and aarch64 images are not run.
Each container installs the package, runs `harbor version` and `harbor doctor` as an ordinary
user, checks the compiled parts load and time zones resolve from the packaged `tzdata`, gets a
first answer from a stand-in engine, reinstalls and removes it. The window is opened under GNOME
Shell and KWin on virtual screens in `ubuntu:24.04` and `fedora:latest` only
(`try_desktop.sh`), on pushes to `linux/full`, nightly, and pull requests that change the surface.
Headless sway and Xvfb run on every change to the shell (`linux-shell.yml`), with two headless
GNOME Shells: Ubuntu 24.04's GNOME 46 on the runner, and GNOME 50 in a pinned Ubuntu 26.04
container (the `gnome-50` job). No job runs Weston. The keyring, command sandbox and vault run
for real in `linux-security.yml` ("Linux security"): on the Ubuntu 24.04 runner in the sandbox's
Landlock and bubblewrap forms and with none, and with systemd 258 or later in pinned Arch and
Fedora images.

## Dropped

| Feature | Why | What the user gets instead |
|---|---|---|
| Developer ID signing, notarization, entitlements, ad-hoc `codesign` | No Gatekeeper, no code-signing trust model, no JIT entitlements on Linux | Checksums, build attestation, signed repositories |
| `scripts/resign_local_install.py`, `docs/local-install-resign.md` | Exists to keep macOS permission grants across reinstalls; Linux has none | Nothing needed; install over the previous version |
| Move to Applications | No quarantine or translocation; the package manager or installer decides placement | The installer refuses preview builds; startup warns about a world-writable install tree |
| oMLX engine staging (`hdiutil`, kernel guard overlay, engine entitlements, Metal CI job) | Apple silicon only | `llama-server` (engine file); cloud providers |
| Safari extension build | No Safari | The Chromium and Firefox extension (browser file) |
| `Info.plist`, `make_icon.swift`, `iconutil` | macOS formats | `build-info.json`, desktop entry, metainfo, SVG and PNG icons |
| The 92 `tests/*.swift` programs and the Swift compile list | They compile AppKit sources | Contract vectors shared with the Python port (DESIGN section 12, layer 1) |
| `laya-coreml` and `coremltools` in the Linux lock | Core ML cannot run on Linux; the router already fails closed when it is missing | Router fallback defined by the router's owner |
| `sandbox-exec` profiles and `isolated_acl_fixture.py` | Seatbelt and Keychain ACLs are macOS only | `bwrap` outer layer plus the audit-hook guard; the ACL fixture is skipped with a reason |
| `tccutil`, remove-all notifications, `launchctl` attribution, `/usr/bin/security` legacy removal | Apple APIs | libsecret deletion, tracked notification ids, `systemctl --user` unit detection, `HARBOR_KEYCHAIN_LEGACY=off` |
| Apple secrets in the release environment (`HARBOR_SIGNING_P12_*`, `HARBOR_APPLE_API_*`) | Apple only | `HARBOR_LINUX_GPG_*` in the `release-linux` environment |
| AppImage | Needs `libfuse2` on the host to mount itself (not installed by default on Ubuntu 22.04 and later, where it is `libfuse2t64` from 24.04; the AppImage docs also describe a no-FUSE extract-and-run mode, and whether Fedora installs it by default is not checked); cannot declare GTK dependencies; runs unsandboxed anyway; and the AppImage docs list signature validation of updates as not yet implemented | Tarball and packages |
| Snap | A store review for classic confinement, snapd is not default outside Ubuntu, refresh is store-controlled | apt repository covers Ubuntu |
| Nix | Needs `patchelf` or `nix-ld` for the bundled binaries | Community packaging can wrap the tarball; URLs and hashes stay stable |
| OBS, COPR, PPA builders | No-network builds and bundled-binary rules | `nfpm` in CI |

## Changes to existing code

| Where | Today on Linux | Fix |
|---|---|---|
| `build-support/pipeline.py:143` (`doctor`) | Fails on anything but Darwin and arm64 | Not edited; `linux_pipeline.py` has its own doctor |
| `build-support/bootstrap_uv.py`, `uv_tool.py` | Fixed `aarch64-apple-darwin` names, `/usr/bin/curl`, Mach-O check | Per-platform config; `urllib`; ELF check |
| `build-support/locks.json`, `toolchain.json` | Any Linux edit invalidates every macOS build | Separate `locks.linux.json`, `toolchain.linux.json` |
| `build-support/release.py:123,676`, `pipeline.py:1042`, `BoundReleaseAssets`, `verify_artifacts` | Assume one arm64 ZIP | Per-platform asset schema; accept `engine: null` |
| `build-support/pipeline.py` `guarded()`, `simulation_profile()`, `build-support/simulation.py`, `scripts/run_simulation_qa.py` | Hard-coded `/usr/bin/git`, `/usr/bin/swiftc`, `/bin/bash`, `sandbox-exec` | Linux twin using `bwrap`; paths from `shutil.which` |
| `conftest.py` | Sets `HARBOR_HOME` only; credential lock files resolve under the real `~/.moe` | Also set `HOME` to the temporary directory |
| `service/parent_watch.py:30,64` | `decide()` watches only `Harbor` or `HarborApp`, and its only "gone" test is `parent <= 1`; the later `watch()` loop already ends on any ppid change | Frame comparison in `decide()`, `PR_SET_PDEATHSIG` |
| `service/harbor_reset.py` (`caller_is_parent_app` line 467, `_tcp_peers` line 445, `_command_of` line 715) | `libproc` for the socket check and the executable name; `/bin/ps -ww` for the command line; the route always refuses | `service/platform/linux/peers.py` and the `SO_PEERCRED` result; `/proc/<pid>/cmdline` |
| `service/engine/manager.py:415,424` | Hard-coded `/bin/ps` (parent pid and command line). The flags work with procps, which most desktop installs have; they fail where `ps` is BusyBox or missing (minimal containers) | `/proc/<pid>/stat` and `process_command` |
| `service/inference/local_peer.py` | `libproc.dylib` through `ctypes`, fixed struct sizes, `launchctl` | Platform backend behind the same names |
| `service/setup/hardware.py` | `/usr/sbin/sysctl` fails, RAM reads 0, setup says the machine is too small | `/proc/meminfo` `MemTotal`, capped by cgroup `memory.max` when set |
| `service/config/__init__.py:1194`, `service/config/provider_credentials.py:43`, `service/setup/guide.py:95,168` | `platform.machine() == "x86_64"` means Intel Mac; `mac_ver()` is empty on Linux | `service/platform/info.py`; gate on facts (`has_builtin_engine`, secret store kind), not architecture |
| `service/engine/mode.py:40` | Compares `minimum_macos` with an empty string | Guard by operating system; no `ENGINE.json` already means "no engine requirement" |
| `service/vault.py` | State file under `~/Library` | `$XDG_CONFIG_HOME/harbor/vault.json`; never read the macOS path |
| `service/attachment_save.py:462` | Refuses unless `sys.platform == "darwin"` | Owned by the security file (extended attribute for origin) |
| `service/main.py:532,1288` (`start_laya_warmup`) | Runs only when the cloud super-model setting is on (`cloud_super_model_enabled()`, or `super_model_enabled` when a provider is saved). It then starts a background load of the Core ML classifier; on Linux the load fails, the exception is swallowed in `warm_laya_classifier`, and the router status reads "unavailable". Nothing fails at every launch. | Skip on non-Darwin so the status is truthful and no thread is spent |
| `service/safety/policy.py`, `shell_sandbox.py` | Linux persistence and privilege tools are not named | Add `systemctl --user`, `crontab`, `at`, `~/.config/autostart`, `~/.config/systemd/user`, `secret-tool`, `gsettings`, `dconf`, `pkexec`, `sudo`, `loginctl` (owned by the security file; listed here because autostart is a persistence path) |
| `service/attention/detectors.py` (`local_timezone`) | Reads `$TZ`, then the link and resolved path of `/etc/localtime`, and keeps a name only when it contains `zoneinfo/` and matches the clock's offset. The usual Linux symlink (`/usr/share/zoneinfo/Europe/Paris`) already works. It returns `None` where `/etc/localtime` is a plain file copy (some containers and minimal installs) and `$TZ` is unset, and callers then stop rather than guess | Add `/etc/timezone` and the `Timezone` property of `org.freedesktop.timedate1` as further candidates, keeping the offset check. `service/file_organization.py` has darwin and linux branches only for atomic rename, not for time zones, so it is not a pattern to copy here |
| `app/Sources/HarborApp/BackendManager.swift` log path | Temporary directory | Not changed on macOS (per-user there); the Linux shell uses `$XDG_STATE_HOME` |
| Swift `DiagnosticReport` (and the Linux shell's copy), `service/personal_style.py:135` | Read `Info.plist` (`CFBundleShortVersionString`, `CFBundleVersion`, `HarborSourceCommit`, `HarborPreviewBuild`) | Read `build-info.json` (`version`, `build_number`, `commit`, `preview`) |
| `service/tools/misc_t1.py` (`release_notes_path`, line 221) | Looks for release notes in `<resources>/Documentation/releases`, then `<resources>/docs/releases`; this, not `harbor_about.py`, is the what's-new reader (`pipeline.py` copies the notes to `Documentation/releases`) | Search `<root>/share/doc/harbor/releases` as well, or install the notes at `<root>/Documentation/releases` |

## Tests

Layer numbers are the rows of DESIGN section 12.

| Layer | What proves this subsystem | Check |
|---|---|---|
| 2 Service suite on Linux | `tests/linux_manifest.json` classifies every module; adding an unclassified test fails. Linux variants of the four attestation tests. `parent_watch.decide()` cases: original ppid unchanged, ppid changed to a subreaper, frame mismatch, `PR_SET_PDEATHSIG` set. `peers.py` against `/proc` fixtures: `starttime` parse with `)` and spaces in the command name, ` (deleted)` path, `tcp6` mapped addresses. `hardware.py` against a `/proc/meminfo` fixture. | Every pull request |
| 2 Build pipeline | `linux-lock` drift check; `validate_native_linux` on a tree with a planted bad RPATH and a planted build path (must fail); relocation smoke; `verify_artifacts` on a Linux candidate with `engine: null`; tarball reproducibility (two builds, same SHA-256). | Every pull request |
| 3 Fakes for the desktop | `python-dbusmock` logind (`PrepareForSleep`, `Inhibit` descriptor), notification daemon, UPower, and custom templates for `StatusNotifierWatcher` (host present, absent, appearing later), the Background portal (`autostart` true or false), Settings, Secret. dbusmock ships no template for the last four, so these are Harbor's own and test Harbor's client, not the real portal backends. Autostart file writer tested against the spec cases (`Hidden`, `OnlyShowIn`). Single-instance: second launch, different version, peer shutting down. | Every pull request |
| 4 Shell under real compositors | Headless Sway checks the card surface and the status of autostart; assert on protocol state (`swaymsg -t get_tree`), not screenshots. Weston headless (`--backend=headless`, pixman renderer, `--socket`, `--idle-time=0`) for the generic client path (planned; no job runs it yet). Xvfb with a window manager for X11. KWin virtual and a nested GNOME Shell are optional nightly jobs. | Sway and Xvfb every pull request; the rest nightly. As built: see "As built" under "By distro" |
| 5 Distro matrix | The `distro-smoke` job in "By distro" (as built, the six images listed there under "As built"): install, relocate, `GET /mode`, `/identity`, `harbor --version`, uninstall. Repository setup snippets tested for apt, dnf and zypper against a local signed test repository, including a key rollover through `harbor-archive-keyring`. Oldest and newest of each family for rpm and dpkg compression. | Nightly and on release candidates |
| 6 Engine | Not tested here beyond "a tree built without `engine/` starts and answers a cloud-mode Ask". | Every pull request |
| 7 Real hardware | Manual: autostart on GNOME, KDE, COSMIC, and Sway or Hyprland or niri with the config line; tray host present and absent; suspend and resume with a delay lock; lock screen; install from the tarball and each package type; `harbor update` rollback. | Release candidates |

## Not yet proven

Open questions that need a real machine, a real build or a decision:

1. Settled on 2026-12-03, kept here so the digests get written down: python-build-standalone tag
   `20260728` does publish `cpython-3.13.14+20260728-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz`
   and the `aarch64-unknown-linux-gnu` one (GitHub release API; the baseline `x86_64` build, not the
   `v2`, `v3` or `v4` ones, exists beside them). The API listed their SHA-256 values; the pins in
   `toolchain.linux.json` must still be taken from the upstream checksum, and uv 0.12.1 and 0.12.23
   both publish `uv-x86_64-unknown-linux-gnu.tar.gz` and `uv-aarch64-unknown-linux-gnu.tar.gz`.
2. Settled for the packages that matter, on 2026-12-03 from PyPI file lists: at the pinned versions
   `uvloop`, `httptools`, `watchfiles`, `pydantic-core`, `lxml`, `pillow`, `PyYAML`, `hf-xet`,
   `numpy`, `tokenizers` and `safetensors` publish CPython 3.13 wheels for x86-64 and aarch64 at
   `manylinux_2_28` or older (Pillow is the one that needs 2.28 itself; `hf-xet` ships only a 2_28
   wheel for aarch64), and every other entry in `requirements-runtime.lock` is a pure-Python wheel.
   So 2.28 is the floor the wheels need. `coremltools` has no usable Linux wheel, which is one more
   reason `laya-coreml` stays out of the Linux lock. What is not proven is that `uv pip compile
   --python-platform x86_64-manylinux_2_28` and the aarch64 twin resolve the whole set (both names
   are listed as valid values in the uv CLI reference).
3. The size and cold-start time of the tree, with and without shipped `.pyc` files, on both
   architectures. Needed before choosing xz or zstd and sizing the repository host.
4. SELinux enforcing (Fedora and RHEL family) and AppArmor: whether the bundled interpreter and venv
   run without denials under `/usr/lib/harbor` and `~/.local/share/harbor`.
5. Whether GitHub's `ubuntu-24.04` and `ubuntu-26.04` runners block unprivileged user namespaces for
   `bwrap`, and what step relaxes it. General Ubuntu AppArmor behaviour is confirmed; the runner
   setting is from memory.
6. `uvicorn --fd` with a Unix listener handed down as descriptor 3: uvicorn's `config.py` calls
   `socket.fromfd(self.fd, socket.AF_UNIX, socket.SOCK_STREAM)`, so it is meant to work, but it has
   not been run. The larger open point is the peer check. uvicorn's `get_remote_addr` returns `None`
   for a Unix socket, so `scope["client"]` is `None`, and the ASGI scope has no peer credentials, so
   `SO_PEERCRED` is read by an `http` protocol subclass passed in `uvicorn.Config` that reads
   `transport.get_extra_info("socket")` on each connection. Whether the subclass can put the
   credentials into the ASGI scope is untested. The service's current "is this the app" test is built on the client address
   and port (BackendManager's own comment on `--no-proxy-headers`), so this is new security-relevant
   code and belongs in the transport review in DESIGN section 3, not only here.
7. Which Background portal backends implement `RequestBackground` autostart. GNOME and KDE backends
   are believed to; GTK, Xapp, COSMIC and wlr are unconfirmed or absent.
8. COSMIC: autostart, tray host, `LockedHint`, portal coverage. None confirmed.
9. Whether Flathub accepts a manifest that declares Python and wheels as checksummed sources, or
   insists on source builds; the answer decides whether the Flatpak edition goes to Flathub at all.
10. Whether `rpm` 4.14 (RHEL 8) reads xz payloads signed with a modern key, and whether the chosen
    `.deb` compression works on the oldest supported dpkg. xz was chosen to avoid the question; it is
    not tested.
11. The exact glibc floor once the engine pack, `harbor-jail` and the GTK stack are built. 2.28 comes
    from the manylinux_2_28 wheels and build container (python-build-standalone itself needs 2.17) and may be raised.
12. Whether a headless `mutter` or `kwin_wayland --virtual` gives useful tray, portal and shortcut
    coverage in CI. Weston and Sway headless are documented; the other two are from memory.
13. Where the detached OpenPGP signature for the tarball is hosted. The project's release rule is
    that a release page carries only the app archive as an uploaded asset, with source archives and
    notes beside it, and keeps checksums and evidence out of the download list. (That rule is in the
    maintainers' working notes, not in this repository.) A sidecar `.asc` next to the tarball would
    break it; a signature on the package host would not. Owner decision. Also whether the SHA-256
    in the page body satisfies the rule about omitting checksums from the download list, and whether
    `.deb` and `.rpm` may ever be attached to the page. The same rule fixes the macOS names
    (`01-Harbor-…-arm64.zip`, with the first line of the page the download link), so the Linux
    tarball names in DESIGN section 9 (`Harbor-<version>-<build>-linux-x86_64.tar.xz`, no number
    prefix) also need an owner decision, because `release.py` accepts exactly one file ending in
    `.zip` and one fixed name.
14. Package host (self-hosted storage and CDN, or a hosted service such as Cloudsmith), OpenPGP key
    custody and rotation, and the domain for repository URLs and for `<APPID>`.
15. How a second flavour learns that another Harbor is running. Native and Flatpak copies cannot see
    each other's bus name, and the UI socket is not on loopback, so `/identity` on a shared port
    works only when a TCP listener is enabled. Options: refuse to start only when a TCP listener
    answers; or accept two copies, since each has its own socket, and tell the user.
16. Whether an unprivileged `Inhibit` call is allowed on every in-scope distro (works in ordinary
    sessions, from memory). The `InhibitDelayMaxSec` default of 5 seconds was read from the logind.conf
    page.
17. Package names in "By distro" other than the ones noted as confirmed (Debian trixie and Ubuntu
    26.04 `gir1.2-gtk4layershell-1.0`; Fedora `gtk4-layer-shell`; openSUSE
    `typelib-1_0-Gtk4LayerShell-1_0`) are expected, not checked. Whether the private
    gtk4-layer-shell copy loads next to the distro's GTK 4 and libwayland on Ubuntu 24.04 and 25.x,
    RHEL 10 and Leap 16 is unbuilt and untested, across GTK 4 versions too (the shell's start-up probe
    falls back to the floor rung if it fails).
18. Who writes the autostart file for `RequestBackground` with `autostart: true`. The portal page
    lists the options and the response but does not say; the assumption that the portal does is from
    how Flatpak apps are seen to autostart.
19. Whether the Flatpak edition's own `$XDG_RUNTIME_DIR/harbor` is private to the sandbox, as the
    sandbox page's `$XDG_RUNTIME_DIR/app/$FLATPAK_ID` convention suggests. Not read from a fetched
    source.
20. Whether the autostart entry needs a start delay for tray hosts on any desktop. `X-GNOME-Autostart-Delay`
    was removed because current sources do not support it; the shell's `NameOwnerChanged` watch is
    the replacement and is untried.

Claims in this file whose evidence was a search snippet, memory, or reading the repository without a
fetched source:

- Search snippet: `manylinux_2_28` runs on Debian 10+, Ubuntu 18.10+, RHEL 8+; Open Build Service
  builds with no network; the official Arch image is amd64 only; Weston headless surfaceless-GL
  issues (hence the pixman renderer); Sway headless in CI with `WLR_BACKENDS=headless` and
  `WLR_LIBINPUT_NO_DEVICES=1`; Hyprland without a portal backend cannot autostart Flatpak apps;
  GNOME 50 removed the X11 session and Ubuntu 26.04 follows; Fedora Workstation has no tray support
  by default; `flatpak-pip-generator` behaviour; the Plasma 6.7 tray quirk with the Background
  portal.
- Memory: the `gh attestation verify` command; the Sway and Hyprland autostart lines; headless KWin
  and Mutter; polkit behaviour of `Inhibit`; the runner userns setting; whether `uwsm` starts
  `xdg-desktop-autostart.target`.
- Confirmed in the 2026-12-03 review from fetched sources: arm64 hosted runners for public
  repositories generally available on 2025-08-07 (GitHub changelog); niri's `spawn-at-startup`
  form and that a niri systemd session supports xdg-desktop-autostart (niri documentation); the
  `RequestBackground` option and response names and the 96-character `SetStatus` limit; the
  `Inhibit`, `PrepareForSleep`, `LockedHint` and `InhibitDelayMaxSec` facts (logind pages); the
  `org.freedesktop.Application` signatures and the `activation-token` key; nfpm signing keys,
  passphrase variables, compression values and `overrides`; `Hidden=true` override and `TryExec`
  in the autostart specification 0.5; `PR_SET_PDEATHSIG` thread semantics; the uvicorn `--fd` code.
- Read from the repository by the research and re-read in the 2026-12-03 review: the
  `BackendManager.swift` arguments, environment keys, restart delays, probe timings, 20-second start
  wait and quit sequence; `SingleInstance` in `PortGuard.swift`; the `tccutil`, `battery_history.json`
  and `UserDefaults` parts of `ResetHarbor.swift`; the `LaunchTimeline.swift` `kinfo_proc` read. Not
  re-read: `BackendOwnership.swift`, `FreshStart.swift` beyond its marker name, and
  `MoveToApplications.swift`. The file paths, `parent_watch.py` lines 30 and 64, the `/bin/ps` calls
  and the exit codes were checked directly.
- Whether the sleep and wake route names exist: they do not exist today; they are for the activity and
  power file to define.

## Sources

Fetched and confirmed:

- AppImage and FUSE: https://docs.appimage.org/user-guide/troubleshooting/fuse.html
- AppImage static runtime: https://github.com/AppImage/type2-runtime
- AppImage update and signatures: https://docs.appimage.org/packaging-guide/optional/updates.html
- nfpm overview: https://nfpm.goreleaser.com/
- nfpm configuration (signing, overrides, Arch reserved paths): https://nfpm.goreleaser.com/docs/configuration/
- Snap classic review categories: https://snapcraft.io/docs/reference/administration/reviewing-classic-confinement-snaps/
- Flathub requirements: https://docs.flathub.org/docs/for-app-authors/requirements
- Flathub linter: https://docs.flathub.org/docs/for-app-authors/linter
- python-build-standalone running notes (glibc, v2 and v3 builds, musl): https://docs.astral.sh/python-build-standalone/running/
- python-build-standalone release `20260728`: https://api.github.com/repos/astral-sh/python-build-standalone/releases/tags/20260728
- uv releases and `.sha256` sidecars: https://api.github.com/repos/astral-sh/uv/releases?per_page=3
- `uv pip compile --python-platform`: https://docs.astral.sh/uv/reference/cli/#uv-pip-compile
- Debian third-party repositories (keyrings, `Signed-By`): https://wiki.debian.org/DebianRepository/UseThirdParty
- Ubuntu user-namespace restriction: https://ubuntu.com/blog/ubuntu-23-10-restricted-unprivileged-user-namespaces
- GitHub release asset limits: https://docs.github.com/en/repositories/releasing-projects-on-github/about-releases
- GitHub Pages limits: https://docs.github.com/en/pages/getting-started-with-github-pages/github-pages-limits
- GitHub-hosted runner labels: https://docs.github.com/en/actions/reference/runners/github-hosted-runners
- PKGBUILD manual: https://man.archlinux.org/man/PKGBUILD.5
- python-dbusmock templates: https://api.github.com/repos/martinpitt/python-dbusmock/contents/dbusmock/templates
- Weston manual (headless backend): https://manpages.debian.org/trixie/weston/weston.1.en.html
- systemd special targets: https://www.freedesktop.org/software/systemd/man/latest/systemd.special.html
- systemd desktop environments: https://systemd.io/DESKTOP_ENVIRONMENTS/
- logind D-Bus interface: https://www.freedesktop.org/software/systemd/man/latest/org.freedesktop.login1.html
- xdg-desktop-portal documentation and backend list: https://flatpak.github.io/xdg-desktop-portal/docs/
- Background portal: https://flatpak.github.io/xdg-desktop-portal/docs/doc-org.freedesktop.portal.Background.html
- xdg-desktop-portal releases: https://api.github.com/repos/flatpak/xdg-desktop-portal/releases?per_page=5
- Autostart specification: http://specifications.freedesktop.org/autostart/latest/
- Desktop entry D-Bus activation: http://specifications.freedesktop.org/desktop-entry/latest/dbus.html
- Flatpak desktop integration (status icons): https://docs.flatpak.org/en/latest/desktop-integration.html
- Flatpak sandbox permissions: https://docs.flatpak.org/en/latest/sandbox-permissions.html
- AppIndicator and KStatusNotifierItem Support extension: https://extensions.gnome.org/extension/615/appindicator-support/
- freedesktop-sdk support dates: https://endoflife.date/freedesktop-sdk
- uvicorn `--fd` and Unix sockets: https://raw.githubusercontent.com/encode/uvicorn/master/uvicorn/config.py
- uvicorn peer address for Unix sockets: https://raw.githubusercontent.com/encode/uvicorn/master/uvicorn/protocols/utils.py
- systemd XDG autostart generator (honoured keys): https://www.freedesktop.org/software/systemd/man/latest/systemd-xdg-autostart-generator.html
- logind.conf (`InhibitDelayMaxSec`): https://www.freedesktop.org/software/systemd/man/latest/logind.conf.html
- `PR_SET_PDEATHSIG`: https://man7.org/linux/man-pages/man2/PR_SET_PDEATHSIG.2const.html
- Desktop entry D-Bus activation: https://specifications.freedesktop.org/desktop-entry/latest/dbus.html
- niri configuration (`spawn-at-startup`, systemd session): https://niri-wm.github.io/niri/Configuration%3A-Miscellaneous.html
- arm64 runners for public repositories, general availability: https://github.blog/changelog/2025-08-07-arm64-hosted-runners-for-public-repositories-are-now-generally-available/
- Ubuntu package search for gtk4-layer-shell: https://packages.ubuntu.com/search?keywords=gtk4-layer-shell&searchon=names&suite=all&section=all
- Debian package search for gtk4-layer-shell: https://packages.debian.org/search?keywords=gtk4-layer-shell&searchon=names&suite=all&section=all
- Fedora package page: https://packages.fedoraproject.org/pkgs/gtk4-layer-shell/gtk4-layer-shell/
- PyPI JSON for each pinned wheel (file lists): https://pypi.org/pypi/<name>/<version>/json
