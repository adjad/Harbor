# Browser, Study, Ideate, nodes

This page covers the browser extension and its link to the service, browser history search, the
Study tab, Ideate, the process sandbox that skills and document readers run in, research, the
Codex task monitor, and the companion nodes. Outcome: browser history, Study, research and the
sandbox ship on Linux; Study reads school pages through a browser extension instead of macOS
Accessibility; Ideate and the headless node wait.

Cross-cutting decisions (surface, platform layer, secrets, packaging, test layers) are in
[../DESIGN.md](../DESIGN.md). This page does not repeat them.

## Today on macOS

- **Browser bridge.** `service/browser/` (`bridge.py`, `bridge_protocol.py`, `contracts.py`,
  `host.py`) is a closed, HMAC-sealed JSON frame protocol (version 1, 256 KiB frame cap, depth 32,
  duplicate keys rejected). The Swift app listens on Unix sockets under the per-user temporary
  directory (`BrowserBridge.swift`); the backend connects to its control socket only if its parent
  is the app. Peers are proven by audit token plus a code-signing requirement. In production
  `BrowserBridgeConfiguration.production()` has an empty `peerRequirements`, so no browser is
  configured and the bridge never turns on. `browser-extension/chrome/` has no `manifest.json`, and
  there is no native-host manifest and no installer. The Chrome code in that folder is a slice, and
  `native-helper.js` is a Node policy core, not a native host. The Safari extension denies
  everything. `browser-extension/shared/*.js` is plain JavaScript with no `chrome.*` calls.
- **Browser history.** `BrowserHistoryReader.swift` reads Safari `History.db` and Chrome `History`
  under Full Disk Access (the reason it lives in the app), keeps host, path, title and visit time
  for 30 days and 5000 rows per browser, and posts a revisioned snapshot every 30 minutes to
  `/assistant/sync/browser_history`. `service/tools/browser_history_tools.py` caches it. Off by
  default. Only Safari and Chrome are read.
- **Study.** Canvas pages are read through macOS Accessibility (`StudyPageReader.swift`, 6 s budget,
  12 pages, 150,000 characters per page) and posted to `/study/import`; `canvas_parse.py` parses
  them. There is no Canvas API or token. Drive uses Google OAuth (loopback, PKCE, `drive.readonly`)
  through `service/gmail_source.py`. The Study model key (OpenRouter or Gemini) is a Keychain item
  written by the app and read by the service through `/usr/bin/security`
  (`service/study/connector.py`). Contracts: `docs/STUDY_TAB.md`.
- **Ideate.** `service/ideate/` starts the Pi coding agent on a pinned Node under a deny-default
  `sandbox-exec` profile, against an MLX model served by oMLX. A gate (`gate.py`) judges each tool
  call. Ideate refuses to run unconfined (`runner.py` checks `sandbox.usable()` before a run).
  Its GPU memory advisory (`IdeateGPULimit.swift`) offers a `sudo sysctl iogpu.wired_limit_mb=...`
  command that opens in Terminal.
- **Skills and document readers.** `service/skills/sandbox.py` wraps skill tools in `sandbox-exec`.
  When `sandbox-exec` is missing the state is `missing`, `refusal()` returns an empty string and
  the tool runs unconfined. `service/documents.py` (`_contained()`) and
  `service/safety/shell_sandbox.py` behave the same way. Only Ideate fails closed.
- **Others.** Research (`service/research/`) and the Codex monitor (`service/codex_monitor.py`) are
  plain Python. `sandbox/` is a developer QA harness (backend on port 8775, its own server and
  proxy on 8766), not shipped. The mini node lives in `mini/` and binds `127.0.0.1:8766`; its
  gateway binds 8765. The mini node reads its key only from a credential pipe on stdin
  (`service/credential_pipe.py` `consume()`), and rejects a key found in the environment.

## Decisions

| Feature | macOS today | Linux | State |
|---|---|---|---|
| Browser history search | Swift reader, Safari and Chrome, Full Disk Access | Python reader in the service: Chromium family and Firefox | works |
| Browser extension (page capture) | Inert; Chrome slice only | Chromium MV3 and Firefox MV3 over shared JS, pairing code | works with a limit |
| Extension transport | Unix sockets, audit token | Loopback WebSocket listener on its own port, HMAC frames, pairing code, Origin pinning; the listener stays off until the user pairs. Departs from the transport rule in `bridge_protocol.py` (see below) | works with a limit |
| Native messaging host | Not built | `harbor-nmh` relay for unsandboxed browsers; a later optional tier | later |
| Safari extension | Staging appex that denies all | None | dropped |
| Bridge Keychain and audit-token proof | Swift, inert | None; service owns keys | dropped |
| Study: read school tabs | Accessibility reader | Extension capture; paste-text form as fallback | works with a limit |
| Study: AT-SPI reader | n/a | Not built | dropped |
| Study: model key | Keychain, `security` CLI | Secret Service, encrypted-file fallback | works with a limit |
| Study: generation (guides, quizzes, cards, plan) | Python, cloud key | Unchanged | works |
| Study: Drive import | Google OAuth, Keychain token | Same, token in Secret Service | works with a limit |
| Study: Find materials, link classifying, Drive items, outside links and fetch | Python; PDF reader under `sandbox-exec` | Unchanged; PDF reader under `harbor-jail`, refuses without it | works with a limit |
| Study: Find materials, course walk (open the Modules, Pages and Discussions tabs, read them) | `StudyFindMaterials.swift`: Accessibility, `NSWorkspace.open`, AppleScript tab closer | Not built. Needs the extension to open and read tabs, with its own consent | later |
| Study: tab and links | SwiftUI, `NSWorkspace.open` | GTK view; `xdg-open` or OpenURI portal | works |
| Study: blocks into Calendar | `attention_calendar` bridge | Whatever calendar provider ships | works with a limit |
| Research | Python on oMLX; report export and reveal are in the Swift app | Python unchanged; model comes from the Linux engine; the shell writes the export and reveals it | works with a limit |
| Process sandbox (skills, readers, shell) | `sandbox-exec`, fails open | `harbor-jail` (Form A bubblewrap; Form B Landlock plus seccomp where bubblewrap cannot start), fails closed; with neither, skill tools and readers are refused and every shell command asks | works with a limit |
| Skill tools | Run unconfined if sandbox missing | Hidden with a reason if no sandbox | hidden with a reason |
| Resource limits for sandboxed jobs | None | Transient `systemd --user` scope | works with a limit |
| Bundled prose skills | Seven prose skills | Ship, trimmed to tools that exist | works with a limit |
| `mac-controls` skill | `osascript` | Replaced by built-in tools (system-tools page) | dropped |
| Ideate | Pi on Node, oMLX model | Returns with a GGUF model and a Linux harness lock | later |
| Ideate GPU memory advisory | `sysctl iogpu.wired_limit_mb` in Terminal | None | dropped |
| Codex task monitor | Reads `~/.codex` sqlite | Unchanged | works |
| Headless companion node | Mini node, launchd, key through a stdin pipe | `systemd --user` unit; needs a change to how the key is delivered | later |
| Companion QA sandbox | `sandbox/run.sh` | `xdg-open` and `ss` in place of `open` and `lsof`; not shipped | works |

## How

### Extension transport

The service opens a listener on `127.0.0.1`, separate from the service API (a Unix socket; TCP 8765 is off by default). Port 8767 is taken: the
Air node (`air/`) uses it, and the setup guide uses it as an example port. 8766 is the mini node and
the QA harness. Pick a port nothing in the repository uses (8768 is unused today) and let the
service fall back to a free port, written to a file the extension setup page shows. It is a
WebSocket carrying the existing sealed frames. Frame size (`MAX_FRAME` 262144), the closed
contracts in `service/browser/contracts.py` and the mirror in `browser-extension/shared/contracts.js`
stay byte-compatible.

This departs from `service/browser/bridge_protocol.py`, whose header says the transport must be
private inherited IPC (or an equally protected local channel), and that keys are provisioned only
through trusted bootstrap, never through a network registration endpoint. A loopback port is
reachable by every process of every user on the machine, and the pairing code is a registration
over that port. The Origin pin stops web pages, not other local programs, because any program can
send any `Origin` header. The protection is the 120-second single-use pairing code and the HMAC on
every frame. `bridge.py` also takes `private_context` and `background` from a native-owned runtime
provider and never from a browser message; on Linux there is no such provider (see Private context
rule).

- The listener lives outside the `native_only` dependency (`service/memory_saver_api.py`), because
  `native_only` refuses any request with an `Origin` header and extensions always send one. The
  8765 routes keep the guard unchanged.
- Reject the connection if `Host` is not `127.0.0.1:<port>`, if `Origin` is not
  `chrome-extension://<pinned id>` or `moz-extension://<uuid recorded at pairing>`, or if the first
  frame is not a valid challenge or register frame.
- Pairing: the card shows "Connect browser" with a 12-character base32 code, valid 120 seconds,
  single use, three attempts. The service then creates a 256-bit key per browser profile and stores
  it through the secret store. The extension keeps only a derived session credential in
  `chrome.storage.local` or `browser.storage.local`.
- The extension connects from its service worker or event page, never from a content script. A
  Chromium service worker stops after 30 seconds idle; WebSocket traffic extends its life (Chrome
  116 and later), so the extension sends keepalive pings.
- Only observations and study page submissions are accepted. Commands, snapshots, results and
  approvals stay refused, as on macOS.
- The Linux service starts this listener itself, and only once the user pairs a browser; until then
  nothing listens. The
  `HARBOR_BROWSER_BRIDGE_CONTROL` parent-process arrangement is not used. Everything runs under the
  trust rules in DESIGN.md section 3, with the app key unchanged.

### Extension builds

Two thin manifests over one shared core (`browser-extension/shared/*.js` unchanged):

- `browser-extension/chrome/manifest.json`: MV3, `background.service_worker`, permissions
  `activeTab`, `scripting`, `storage`; `host_permissions` only `http://127.0.0.1/*`;
  `optional_host_permissions` for school hosts, requested on a user click. Covers Chrome, Chromium,
  Brave, Edge, Vivaldi and Opera.
- `browser-extension/firefox/manifest.json`: MV3, `background.scripts` with `persistent: false` (an
  event page; Firefox has no `background.service_worker`), `browser_specific_settings.gecko.id` set
  to a fixed id.
- Distribution: Chrome Web Store and Firefox add-ons (signed XPI). Managed installs use Chrome's
  `ExtensionInstallForcelist` under `/etc/opt/chrome/policies/managed` (Chrome only; Chromium,
  Brave and Edge read their own policy folders, not yet confirmed) and Firefox `policies.json`
  (`/etc/firefox/policies` or the install distribution folder).
- Firefox shows `host_permissions` in the install prompt from Firefox 127, and `optional_host_permissions`
  exists from Firefox 128. The user can revoke either at any time, so the extension checks its
  grants before each capture.
- GNOME Web (Epiphany) is unsupported. Study gets a "Paste page text" form for it.

### Private context rule

On macOS the extension and the native peer must both report `private=false`. Linux has no native
peer on the loopback tier. The extension reports `private=false` only when `tab.incognito` is
false and `isAllowedIncognitoAccess()` is false (so it is not allowed to run in private windows at
all). The service rejects an observation if either flag is true. This is best effort: a
compromised extension can lie. It weakens the rule written for macOS, so the owner of the bridge
threat model signs it off before release (see Not yet proven).

### Native messaging host (later)

When added: `harbor-nmh`, a small asynchronous stdio relay installed at
`/usr/libexec/harbor/harbor-nmh`, replacing the synchronous Node `native-helper.js`. Manifest name
`com.harbor.bridge`, `type: stdio`, absolute path.

- Chromium family: `allowed_origins` with a pinned extension id, no wildcards. Directories:
  `~/.config/google-chrome/NativeMessagingHosts`, `~/.config/chromium/NativeMessagingHosts`,
  `~/.config/BraveSoftware/Brave-Browser/NativeMessagingHosts`,
  `~/.config/microsoft-edge/NativeMessagingHosts`, `~/.config/vivaldi/NativeMessagingHosts`
  (unconfirmed), plus `/etc/opt/chrome/native-messaging-hosts` and
  `/etc/chromium/native-messaging-hosts`.
- Firefox: `allowed_extensions`. Directories: `~/.mozilla/native-messaging-hosts`,
  `/usr/lib/mozilla/native-messaging-hosts`, `/usr/lib64/mozilla/native-messaging-hosts`. Install
  in both `~/.mozilla` and `/usr/lib/mozilla`, because Firefox 147 and later may use
  `~/.config/mozilla` for profiles while still reading manifests from `~/.mozilla`. Mozilla bug
  2005167 (open) proposes looking in `~/.config/mozilla/native-messaging-hosts` first; if it lands,
  install there too.
- Limits: host to extension 1 MB in both browsers. Extension to host is 64 MiB in Chrome and 4 GB
  in Firefox. Chrome passes the caller origin as the first argument. Firefox passes two: the path
  to the manifest, then the add-on id. The relay reads its caller from whichever form it gets.
- The relay connects to `$XDG_RUNTIME_DIR/harbor/bridge.sock` (directory mode 0700). The service
  checks the peer with `SO_PEERCRED` (see below).
- It is used for unsandboxed browsers only. Snap and Flatpak browsers stay on the WebSocket tier.
  The extension tries `connectNative` first and falls back to the WebSocket.

Why it is later: on Ubuntu the default Firefox and Chromium are snaps. Firefox's own docs say
Ubuntu patches a WebExtensions portal (`org.freedesktop.portal.WebExtensions`) into Firefox from
22.04, and that a native messaging proxy (`org.freedesktop.NativeMessagingProxy`) is available on
26.04. Firefox 157 added front-end support for that proxy, and the Flatpak Firefox still lacks
the D-Bus permission to reach it (Mozilla bug 2078349, open). On the 26.04 snap one extension could
not reach its native host (bug 2034072, open). So a portal path may exist for Firefox on Ubuntu,
but Harbor has not tried it, and its install location for manifests is not known. Chromium snap
and Flatpak Chromium browsers have no portal path at all. Harbor does not rely on any of this in v1.

### Peer check for the Unix-socket tier

`service/browser/host.py` `peer_process()` reads `LOCAL_PEERCRED`/`LOCAL_PEERPID` through a 76-byte
`xucred`. Add a Linux branch:

```python
pid, uid, gid = struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED,
                                                     struct.calcsize("3i")))
```

Require `uid == os.getuid()` and `/proc/<pid>/exe` equal to the installed helper path. Open
`os.pidfd_open(pid)` at once and compare `/proc/<pid>/stat` start time to stop pid reuse. Keep the
100-byte socket path check (`sun_path` is 108 on Linux). The loopback tier has no peer check; its
proof is the pairing code and the Origin pin. Inside a Flatpak the pid is in another namespace and
the `/proc` check does not work.

### Browser history reader

New `service/tools/browser_history_reader.py`, called by the service, with no app half. It keeps
the Privacy switch (`harbor.browserHistoryEnabled` equivalent in settings), host, path and title
only, 30 days, 5000 rows per browser, and a run every 30 minutes and on enable. Off by default.

It must call `apply_browser_history_sync()` with a full versioned snapshot (an increasing
`revision`, `enabled`, and an entry for every registered browser, even an unavailable one), the
same body the Swift reader posts. It cannot call `cache_browser_history()` alone: the revision
fencing and the persisted privacy state are in `apply_browser_history_sync()`, and
`_publish_remaining()` publishes nothing while `_revision` is 0. The reader owns the revision
counter and persists it, as the app did with `PrivacySyncChannel`. `_BROWSERS` in
`browser_history_tools.py` (now `("safari", "chrome")`) becomes a registry of
`(browser_id, kind, roots)`; the per-browser cache keys and the check that a snapshot names every
browser (its error text says "safari and chrome") follow it.

Roots (honour `$XDG_CONFIG_HOME` and `$CHROME_CONFIG_HOME`):

- Chromium kind: `~/.config/{google-chrome,google-chrome-beta,google-chrome-unstable,chromium,`
  `BraveSoftware/Brave-Browser,microsoft-edge,vivaldi,opera}`; snap
  `~/snap/chromium/common/chromium`; Flatpak `~/.var/app/org.chromium.Chromium/config/chromium`,
  `~/.var/app/com.google.Chrome/config/google-chrome`,
  `~/.var/app/com.brave.Browser/config/BraveSoftware/Brave-Browser`,
  `~/.var/app/com.microsoft.Edge/config/microsoft-edge`. Profiles: `Default` and `Profile N`, found
  from `Local State` `profile.info_cache`. File `History`, tables `urls` and `visits`, time in
  microseconds since 1601-01-01.
- Firefox kind: `~/.mozilla/firefox`, `~/.config/mozilla/firefox`, `~/snap/firefox/common/.mozilla/firefox`,
  `~/.var/app/org.mozilla.firefox/.mozilla/firefox`. Profiles from `profiles.ini` and
  `installs.ini`, not by globbing. File `places.sqlite`, tables `moz_places` and
  `moz_historyvisits`, `visit_date` in microseconds since 1970. Firefox 147 puts new profiles under
  `~/.config/mozilla/firefox` but the old folder wins if it exists, so scan both and dedupe by
  profile id.
- Copy the database and its `-wal`, `-shm` and `-journal` files (whichever exist) into a private
  0700 temporary directory, open the copy read-only, delete it. The Swift reader copies `-journal`
  and `-wal` through `privateHistoryCopy`. Never open in place; both browsers hold locks. Retry
  once if the copy is torn.
- Strip query strings and fragments exactly as the Swift reader does.

Browser sync can bring history from other devices into the index. Setup says so. Safari and
Epiphany are not read.

### Study: school page capture

The extension reads open school tabs with `chrome.scripting.executeScript` (Chromium) or
`browser.scripting` (Firefox), under per-origin optional host permissions. It runs
`shared/private-filter.js` and `shared/page-extractor.js`, then sends `{url, title, text}` pages.

- Endpoint: `POST /bridge/study/import` on the loopback listener, not on 8765 (`/study/import` is
  `native_only`). Sealed frames cannot carry it: `MAX_FRAME` is 262144 bytes and `MAX_PAYLOAD` is
  131072, and a full import is up to 12 pages of 150,000 characters. So the listener serves this one
  plain HTTP route next to the WebSocket. The request is authenticated by an HMAC of the body under
  the profile's pairing key, in a header, plus the Host and Origin checks above; an unsigned request
  is refused before the body is read. The body limit is not inherited: `service/local_http.py`
  keeps `STUDY_IMPORT_BODY_LIMIT` (6 MiB) in `_LIMITED_PATHS`, keyed by the exact path
  `/study/import`, so the new path must be added there. The route checks the host against the school
  host list in `canvas_parse.py`, applies the existing limits (12 pages, 150,000 characters per
  page) and calls the same import function in process. It does not touch the closed observation
  schema, so the three contract mirrors stay unchanged. Not yet proven: that a service worker can
  `fetch` this route without a CORS preflight failure under `host_permissions` for
  `http://127.0.0.1/*` in both browsers.
- The text is `innerText` of the main content. The docstring in `canvas_parse.py` accepts it, but
  line order differs from the Accessibility order the parser was tuned on, so the parser gets
  fixture tests built from `innerText` captures.
- Custom school domains (for example a school's own Canvas host) need an explicit grant from the
  user, once per origin.
- Fallback: a "Paste page text" form in the Study tab, for users with no extension or with GNOME
  Web.
- Unlike macOS, the extension can list all open tabs, not only the front tab of each window. A tab's
  `url` and `title` are visible to the extension only for hosts it holds a permission for (or with
  the `tabs` permission, which the manifest above does not request), which is what is wanted here.
- The existing Chrome slice (`browser-extension/chrome/README.md`) needs two trusted clicks per
  capture and denies foreground capture. Study capture reads tabs the user has open in front.
  The consent step for Study capture is not designed yet (see Not yet proven).

### Secret store for Study, Drive and bridge keys

One adapter, `service/config/secret_store.py`, implemented on the Secret Service client that
DESIGN.md section 8 describes. Item attributes keep the Keychain scheme: `service=com.harbor.study`,
`account=openrouter|gemini`. The same adapter serves `gmail_source.py` (Drive refresh token),
`config/provider_credentials.resolve_keychain` and the bridge keys.

- Use a D-Bus client (the `secretstorage` or `jeepney` package), not `secret-tool`, so that "locked
  collection", "prompt dismissed" and "no service on the bus" are separate results.
- The macOS "refused read held for 60 seconds" state in `connector.py` maps to: collection locked and
  the unlock prompt dismissed, or no owner for `org.freedesktop.secrets`.
- The app no longer writes the key; the Linux shell writes through the service, so the
  Swift-writes, Python-reads split disappears.
- No keyring: the encrypted file with a passphrase from DESIGN.md section 8, never a plain file.
- Not used: the kernel keyring (not persistent across reboots), `pass` (needs pinentry).

### Study: Drive, Find materials, links, calendar blocks

- Drive: Google OAuth Desktop client with PKCE and a loopback redirect, consent opened with
  `xdg-open` (or Python's `webbrowser`). `drive.py` is unchanged. The build bundles the OAuth
  client (`HARBOR_GOOGLE_OAUTH_CLIENT`). The "testing mode" limits in DESIGN.md section 6 apply.
- Find materials: `service/study/find.py`, `find_api.py` and `fetch.py` are unchanged (https only,
  port 443 only, public addresses only, pinned address, manual redirects). PDF and Office text goes
  through `service/documents.py`; see "Process sandbox". PDF fetch and "Slides as pages" still need
  the Gemini connector. The course walk is not part of this: `StudyFindMaterials.swift` opens the
  course's Modules, Pages and Discussions in the user's browser, reads links through Accessibility
  and closes the tabs it opened through AppleScript (`docs/STUDY_TAB.md`, "Find materials"). It has
  no Linux counterpart in v1. Until the extension can do it, the user adds Canvas pages through
  extension capture or the paste-text form, and Drive and outside links work as on macOS.
- Links: port `StudyLinkRule` (in `NotchDay.swift`; it mirrors `service/study/plan.py` `link`) to
  the GTK view: https only, ASCII only, no user, port or fragment, and a refusal list for words that
  start or take a quiz, sign in or out, or carry a one-time key. `StudyLinks.swift` only calls
  `NSWorkspace.open`. Open with `xdg-open`, or the OpenURI portal when sandboxed.
- Calendar blocks: `service/study/blocks_api.py` and `day_hook.py` call the calendar provider
  chosen in the calendar subsystem. The `calendar_blocks` records in `study.db` are provider
  neutral. The Canvas feed copies that `day_hook.py` merges (for example "Worksheet 2 [STAT-101-02]")
  only appear if the user's calendar provider has that feed.

### Process sandbox

One backend behind the names the code already calls: `shell_sandbox.usable()`/`contain()`,
`skills.sandbox.available()`/`refusal()`/`wrap_argv()`, `documents._contained()` and
`ideate.sandbox.contain()`. It is `harbor-jail` from DESIGN.md section 8, driven from
`service/platform/linux/sandbox.py`. It has two forms. Form A is bubblewrap, used where
unprivileged user namespaces work. Form B is used where bubblewrap cannot start: Landlock for files
plus a seccomp filter that refuses creating or connecting AF_UNIX sockets and any other socket
family the profile does not allow, with `no_new_privs`. Form B is new and unproven (M6 exit test).
If neither works, skill tools and document readers are refused and every shell command asks the
user. There is never a silent unsandboxed fallback.

Bubblewrap profile:

```
bwrap --die-with-parent --new-session --unshare-all --cap-drop ALL \
      --proc /proc --dev /dev --tmpfs /tmp --tmpfs $HOME \
      --ro-bind /usr /usr  (and /lib*, /bin, /sbin as the host lays them out) \
      <minimal /etc: ssl certificates; resolv.conf only if network is allowed> \
      --bind <work dir> <work dir>  --bind <tool scratch dir> <tool scratch dir> \
      --setenv ... (allowlist only)  [--seccomp <fd>]  -- argv
```

- `--new-session` is required (it calls `setsid()`; bubblewrap's README says it is needed unless
  seccomp filters `TIOCSTI`). `--unshare-all` is `--unshare-user-try --unshare-ipc --unshare-pid
  --unshare-net --unshare-uts --unshare-cgroup-try`: the user and cgroup namespaces are "try", so
  the probe below, not the flag, decides whether the user namespace exists. `--seccomp` takes a
  file descriptor holding a compiled classic BPF program. The tmpfs home hides everything the
  profile does not bind back.
- AppArmor on Ubuntu decides per executable, and Ubuntu 24.04 and later need a profile for Form A.
  The `.deb` installs that profile; the per-user archive cannot (it has no root), so there Form B
  is used. The process that creates the user namespace is `bwrap`, not `harbor-jail`, so a profile
  for the `harbor-jail` path does not help when `harbor-jail` runs `/usr/bin/bwrap`. Either the
  package ships its own copy of `bwrap` under `/usr/libexec/harbor/` with a profile for that path
  that grants `userns`, or `harbor-jail` creates the namespaces itself. Not yet proven (see below).
- No D-Bus socket and no `$XDG_RUNTIME_DIR` are bound, and `DBUS_SESSION_BUS_ADDRESS` is unset.
  A bound D-Bus socket can be used to run commands outside the sandbox.
- The optional seccomp filter denies `ptrace`, `keyctl`, `bpf`, `perf_event_open`, `mount`, user
  namespace creation, `io_uring_setup` and the `TIOCSTI` ioctl.
- Skill tools: reads and writes only in declared scopes; network off by default. The PID namespace
  hides `/proc/<pid>/environ` of other processes.
- Probe once at startup and cache: run `bwrap --unshare-all --ro-bind / / true`. States: `ready`,
  `missing`, `userns-blocked`, `broken`.
- Form B: filesystem rules from kernel 5.13 (Landlock); TCP connect rules need ABI 4 (kernel 6.7);
  pathname Unix socket rules need ABI 9; UDP rules need ABI 10. Landlock alone gives file
  confinement only, with no PID or IPC isolation, so `/proc` stays readable. The seccomp filter
  carries the rest: it refuses AF_UNIX `socket()` and `connect()` and other families the profile does
  not allow, which is what keeps a tool off the session bus, the keyring socket and Harbor's own
  sockets. It is a fallback, not an equal.
- Refuse otherwise. `refusal()` returns a non-empty string for `missing`, `userns-blocked` and
  `broken` on Linux, with the fix for this distro (install `bubblewrap`; the Ubuntu AppArmor profile
  from the `.deb`).
- Path lists: add `~/.local/share/keyrings`, `~/.config/gcloud`, `~/.ssh`, `~/.gnupg`, `/etc`,
  `/proc`, `/sys`, `/boot`, `/root`, `/run` to `_NEVER_READ` and `scopes._REFUSED_ROOTS`.
- Kill and limits: below.

### Resource limits and kill

Wrap each sandboxed job:

```
systemd-run --user --scope --collect -p MemoryMax=... -p MemorySwapMax=0 -p TasksMax=... \
            [-p CPUQuota=...] -- harbor-jail ... argv
```

Limits cover memory, tasks and CPU; I/O is not limited by default. `systemd-run --scope` blocks until the command exits (the systemd-run man page says execution is
synchronous), so run it in a thread or subprocess. Killing the job is
`systemctl --user kill --signal=SIGKILL <scope>`, which replaces the `ps -o lstart` sweep in
`service/ideate/procs.py`. Free-memory checks read `/proc/meminfo` `MemAvailable` in place of
`vm_stat`. Probe `cgroup.controllers` under `user@$UID.service` once: memory and pids are
delegated by default; upstream's `user@.service` delegates `pids memory cpu` today, while some
distro builds (Fedora's stock unit, per a guide) delegate only `pids memory`. io is not delegated by
default. Where cpu or io is missing, a drop-in for `user@.service` with
`Delegate=cpu cpuset io memory pids` adds it, and the system package can ship that. A Red Hat bug report
says a drop-in took effect only after `systemctl daemon-reload`; `harbor doctor` checks the result
with `systemctl show user@UID.service -p DelegateControllers`. Without delegation CPU and IO limits
silently do not apply, and the doctor output says so. Without systemd (Alpine, Void, Devuan) fall back to
`RLIMIT_AS`, `RLIMIT_NPROC`, `RLIMIT_CPU`, `RLIMIT_FSIZE` and a process-group kill. There is no
per-process GPU memory limit on Linux; the sandbox exposes no GPU device.

### Bundled skills

Seven prose skills ship unchanged: file-tidy, humanizer, idea-refine, inbox-cleanup,
interview-me, meeting-prep, week-review. A skill whose tools (`get_upcoming`, `view_emails`,
`search_notes`, `search_reminders`, `view_messages`, `email_triage`) have no Linux backend on this
machine is filtered out of the list, with a reason. Three of the seven (`inbox-cleanup`, `meeting-prep`,
`week-review`) name those tools; the other four do not name them (their own tools are not
checked here). `mac-controls` (a script, `controls.sh`, as well as a prose file) is replaced by built-in Python
tools owned by the system-tools page. For reference, the commands they use: `wpctl` (fallback
`pactl`) for volume and mute; `playerctl` or MPRIS over D-Bus for play, pause, next and previous,
with a player allowlist in place of `APPLE_EVENT_TARGETS`; `loginctl lock-session` for lock. The
keystroke lock is not ported. Packages: `wireplumber`, `pulseaudio-utils`, `playerctl`.

### Research

`service/research/` stays. Its model call goes through `OMLXClient` and `role_to_model("research")`,
so it follows the engine adapter and a Linux roster entry from the inference-engine page.

Export is not in the service. `GET /research/jobs/{id}/export.md` in `service/main.py` only returns
the Markdown with a `Content-Disposition` header. The file is written by the Swift app
(`HarborClient.exportResearch` and `writeOwnerOnly`: a temp file created with
`O_CREAT|O_EXCL|O_NOFOLLOW` at 0600, `fchmod`, `fsync`, rename) into the Downloads folder, and
`ResearchModel.swift` reveals it with `NSWorkspace`. The Linux shell redoes this in Python: write
to the folder from `xdg-user-dir DOWNLOAD` (parse `~/.config/user-dirs.dirs`; fall back to
`~/Downloads`) with the same temp-file-and-rename steps, then reveal with
`org.freedesktop.FileManager1.ShowItems` (arguments: an array of URIs and a startup id), else
`xdg-open` on the folder.

### Ideate (later)

Nothing ships in v1. When it returns, the port is:

- Harness: Pi (`@earendil-works/pi-coding-agent`, MIT, Node 22.19 or newer) stays. Pi has no
  permission system of its own, so `gate.py` and the sandbox are the only controls. Pi RPC is
  strict LF-delimited JSON lines; do not read it with a line reader that also splits on other
  separators.
- Build: `build-support/ideate_harness.py` gets `--target linux-x64|linux-arm64` that inverts
  `_OTHER_PLATFORMS` (keep that arch's glibc prebuilds; prune darwin, win32, other architectures
  and musl), uses official Node 24.x tarballs per architecture with their checksums, checks ELF
  instead of Mach-O, skips `codesign`, and writes one lock file per target. Install tree
  `/usr/lib/harbor/ideate`, root-owned, read-only. Pi's license texts ship.
- Discovery: `PiAdapter.discover()` in `service/ideate/harness.py` calls `app_bundle()` (defined
  in `service/safety/shell_sandbox.py`), which only finds a path with a `.app` parent; add
  `/usr/lib/harbor/ideate/{node,pi}` and `$HARBOR_HOME`. The Node lookup list in the same file
  names `/opt/homebrew/bin/node` and `~/.local/share/pi-node`. Child `PATH` becomes `/usr/bin:/bin`.
- Engine access: a host-side proxy on a per-run 0600 Unix socket bound into the sandbox. A standard
  library shim inside the sandbox listens on `127.0.0.1:PORT` in the empty network namespace and
  forwards bytes to that socket. The proxy adds the `Authorization` header, so the engine key
  never enters the sandbox.
- Gate: `_BARRED` in `gate.py` already bars `launchctl`, `security`, `screencapture`, `open`,
  `osascript`, `shortcuts`, `crontab` and `defaults write`, and treats `sudo`, `env`, `exec` and
  similar as prefixes to look through, not as barred words. Add `systemctl`, `loginctl`,
  `xdg-open`, `gio`, `gsettings`, `dconf`, `secret-tool`, `busctl`, `dbus-send`, `notify-send`,
  `at`, `sudo`, `pkexec`, `doas`, `mount` and `setcap`. `sudo` must become barred as well as a
  prefix.
- Lean profile (1400-token prompt, 8192 window) becomes data from the engine's capabilities.
- Folder and preview: `org.freedesktop.FileManager1.ShowItems` or `xdg-open`; the preview is a
  `file://` open in the default browser.
- Disabled in Flatpak and Snap editions.

### Headless node (later)

`harbor-node.service`, as a `systemd --user` unit (DESIGN.md says the headless mode is a user
unit): `Type=simple`, `Restart=on-failure`, and an `ExecStart` that runs the mini runtime the way
`mini/README.md` says: `python -m mini node --state-dir <absolute private path> --node-id <id>`.
There is no `/usr/libexec/harbor/mini-node` binary today. The key does not come from the
environment or from `$CREDENTIALS_DIRECTORY` as the code stands: `service/credential_pipe.py`
`consume()` rejects a key in the environment and accepts only a FIFO on stdin whose device and
inode match `HARBOR_CREDENTIAL_PIPE`. So either a small launcher reads the key (from the Secret
Service, or from a `LoadCredential=` file) and feeds that FIFO, or `consume()` gains a
credentials-directory branch. Both are new security-relevant code.
`LoadCredential=` and `StateDirectory=` are written for system units; whether they work the same in
the user manager is not checked here (see Not yet proven). Hardening: `NoNewPrivileges`,
`ProtectSystem=strict`, `ProtectHome`, `PrivateTmp`, `RestrictAddressFamilies=AF_INET AF_UNIX`,
`MemoryMax`; the sandbox options in a user unit depend on user namespaces being allowed. A user
unit that must run with no login needs `loginctl enable-linger <user>`. The node listens on
`127.0.0.1:8766` with no host or port override. Sharing it over a tailnet: `mini/README.md` intends
HTTPS 8443 to the node, so `tailscale serve --bg --https=8443 localhost:8766`. `mini/recovery.py`
swaps `lsof` for a `/proc` scan; `mini/backup.py` already has a Linux branch. Today every mini node
job and connector adapter is disabled, so the unit would only be a supervised shell.

## By desktop

Nothing here depends on a compositor protocol. The only desktop-sensitive parts are the keyring and
screen lock.

| | GNOME Wayland | KDE Plasma Wayland | COSMIC | wlroots (Sway, Hyprland, niri) | X11 (Xfce, Cinnamon, MATE, i3) |
|---|---|---|---|---|---|
| Loopback extension transport | works | works | works | works | works |
| Native messaging host (later) | later: unsandboxed browsers only | later | later | later | later |
| Native messaging for Snap or Flatpak Chromium | dropped | dropped | dropped | dropped | dropped |
| Study capture through the extension | works | works | works | works | works |
| Study capture through AT-SPI | dropped | dropped | dropped | dropped | dropped |
| Browser history | works | works | works | works | works |
| Secret Service for keys | works (gnome-keyring) | works (KWallet) | works with a limit: no provider by default | works with a limit: needs a provider | works with a limit: usually present |
| Process sandbox | works | works | works | works | works |
| Memory and task limits | works | works | works | works | works |
| CPU and IO limits | works with a limit: needs a drop-in for io (and for cpu on some builds) | same | same | same | same |
| GPU limits | dropped | dropped | dropped | dropped | dropped |
| Reveal in file manager | works | works | works with a limit: not tested on COSMIC | works with a limit: needs a portal backend and a file manager | works |
| Lock screen (system-tools) | works | works | works with a limit: not tested on COSMIC | works with a limit: needs an idle daemon wired to the lock signal | works with a limit: depends on the locker |

"Works with a limit" for keys means the encrypted-file fallback is the common case. `loginctl
lock-session` only asks; the systemd manual says it locks the session "if the session supports it",
and logind draws no lock screen itself. GPU limits are dropped because Linux has no per-process
limit, not because of a Harbor choice. "Not tested" cells become real states after the layer 7
manual checks.

### By distro

- Ubuntu, Debian, Mint, Pop!_OS: `bubblewrap`, `libsecret-1-0`, `gnome-keyring`, `xdg-utils`,
  `playerctl`, `wireplumber`. The Secret Service client (SecretStorage, with jeepney and the compiled `cryptography` wheel) is a Python package in
  the service's own locked environment, not the distro's `python3-secretstorage`, because the
  service runs on the bundled interpreter (DESIGN.md sections 3 and 9). Ubuntu introduced the
  AppArmor restriction on unprivileged user namespaces in 23.10 as opt-in and turned it on by
  default in 24.04
  (`kernel.apparmor_restrict_unprivileged_userns`). The `.deb` ships an AppArmor profile for the
  executable that creates the namespace (see Process sandbox) and installs it in `postinst`; the
  per-user archive cannot install it and uses Form B.
  Without it bubblewrap fails with EPERM. Setting `kernel.apparmor_restrict_unprivileged_userns=0`
  is the weak workaround and Harbor does not do it. The default Firefox and Chromium are snaps:
  the extension works over the WebSocket; native messaging is not relied on.
- Fedora, RHEL, Alma, Rocky, openSUSE: same package names under the distro's names. RHEL-family
  needs `user.max_user_namespaces` above zero. Firefox system manifests live in
  `/usr/lib64/mozilla/native-messaging-hosts`. The headless unit needs a SELinux check on RHEL.
- Arch, Manjaro: `bubblewrap`, `libsecret`, `gnome-keyring`. COSMIC users must install a keyring
  themselves.
- Debian has allowed unprivileged user namespaces by default since Debian 11 (Debian's bubblewrap
  README and kernel list). Fedora, Arch and openSUSE are not checked here (see Not yet proven).
- Ubuntu 22.04, Debian 12, RHEL 9: service, CLI and cloud mode only in v1, no card.
- Flatpak edition (after v1; reduced, never the primary format): no bubblewrap inside the sandbox, so skill tools, PDF readers and Ideate are
  hidden or run under `flatpak-spawn --sandbox` with no per-port network filter. Browser history
  needs `--filesystem` overrides on the browser folders. Snap: refuse.

## Dropped

- **Safari extension and Safari history.** There is no Safari. The extension core ships as Chromium
  and Firefox builds, and history is read from those browsers.
- **Bridge Keychain, audit-token and code-signature proof** (`BrowserBridge.swift`,
  `BrowserBridgeCredentials.swift`, `BrowserContracts.swift`). Linux has no signed-binary identity
  for a browser. The service owns key generation, the secret store holds the key, and pairing plus
  the Origin pin replace the proof. The Python and JavaScript contract test is kept; the Swift
  mirror goes with the Swift bridge.
- **AT-SPI Study reader.** Chromium and Firefox build their web accessibility tree only after they
  detect assistive technology or are started with a flag, and Snap and Flatpak add friction. The
  user gets the extension capture and the paste-text form.
- **Ideate GPU memory advisory.** It was a `sysctl` for Apple unified memory run through a
  Terminal script. Linux has no counterpart and no portable terminal launcher. If the local engine
  needs a hint, the Ideate tab will show a text note naming the engine's own flags.
- **Keystroke screen lock and `mac-controls`.** A Wayland client has no general way to send
  keystrokes to the compositor; the RemoteDesktop portal can, but only with a permission prompt.
  Harbor does not use it for this. The user gets `loginctl lock-session` through built-in tools
  where the desktop answers it.
- **APFS `clonefile` model linking.** Linux model stores are shared caches. A copy is made only
  where one is meant, with `cp --reflink=auto`.
- **Native messaging in v1.** It cannot reach the default Ubuntu browsers.
- **Harbor as Flatpak or Snap in v1.** It needs home-folder access and nested bubblewrap. Flatpak comes after v1 as a reduced edition; Snap is not shipped.
- **GPU limits for sandboxed jobs.** Not possible per process on Linux.

## Changes to existing code

| File | What is wrong on Linux | Fix |
|---|---|---|
| `service/browser/host.py` | `peer_process()` uses Darwin `LOCAL_PEERCRED` and a 76-byte struct; the control socket path comes from the macOS temporary directory | `SO_PEERCRED` branch with pidfd and `/proc` start-time check; sockets under `$XDG_RUNTIME_DIR/harbor` |
| `service/main.py` (bridge start) | `start_from_environment` waits for a parent-set variable | Linux starts its own listener only once the user pairs a browser |
| `service/memory_saver_api.py` `native_only` | Refuses any request with `Origin`, so a webview or extension cannot call 8765 | Leave as is. The shell reaches the service over the Unix socket with `http.client`; extensions use the separate listener. Never widen the guard |
| `service/tools/browser_history_tools.py` | `_BROWSERS = ("safari", "chrome")`; keys and caches built from it; the snapshot check requires exactly those two | Registry of browsers and kinds; reader calls `apply_browser_history_sync()` in process with a versioned snapshot |
| `service/study/connector.py`, `config/keychain_legacy.py` | `/usr/bin/security` for the Study key; a locked or missing store has no Linux meaning | Secret Service adapter; map the 60-second refusal state; no plain-file fallback |
| `service/gmail_source.py`, `service/config/google_tokens.py` | Drive refresh token (`refresh_token_store: "keychain"` in `gmail.json`) in the login Keychain through `/usr/bin/security`; the token code is in `google_tokens.py` | Same adapter; the plain-file fallback in `google_tokens.py` is replaced by the encrypted file (DESIGN.md section 10) |
| `service/study/api.py` | `/study/import` is `native_only` | Add an in-process function the bridge endpoint calls; keep the route |
| `service/study/canvas_parse.py` | Tuned on Accessibility line order | Fixture tests from `innerText`; adjust only where they fail |
| `service/study/fetch.py` | User-Agent says Macintosh | Neutral Harbor user-agent string (cosmetic) |
| `service/documents.py` `_contained()`, `service/attachment_child.py` | Runs hostile PDFs and Office files unconfined when no sandbox; `textutil` and `sips` are macOS only | Fail closed through `harbor-jail`; use `python-docx`, `pypdf` or `libreoffice --headless` |
| `service/safety/shell_sandbox.py` | `usable()` logs once and runs without the write guard | Return false and refuse on Linux; one Linux implementation behind `usable()`, `protected_roots()`, `harbor_ports()`, `engine_ports()` |
| `service/skills/sandbox.py` | `missing` gives an empty `refusal()`; tools run unconfined | Non-empty refusal for `missing`, `userns-blocked`, `broken` on Linux; tools hidden with the reason |
| `service/skills/scopes.py`, `service/skills/trust.py` | Refused roots are macOS paths; `.DS_Store` skipped | Linux roots listed above; no change needed for trust beyond the list |
| `service/skills/bundled/mac-controls/` | `osascript`; Apple Events closed set | Not shipped on Linux; built-in tools replace it |
| `service/ideate/harness.py`, `service/safety/shell_sandbox.py` `app_bundle()` | `app_bundle()` needs a `.app` parent; PATH and lookup list name Homebrew | Linux install prefix and PATH (only when Ideate returns) |
| `service/ideate/gate.py` | `_BARRED` names only macOS tools (`crontab` is already in it) | Linux list above |
| `service/credential_pipe.py` | `consume()` accepts a key only from a stdin FIFO matching `HARBOR_CREDENTIAL_PIPE` and rejects one in the environment | Launcher that feeds the FIFO, or a credentials-directory branch (only for the headless node) |
| `service/ideate/procs.py` | Parses `ps -o lstart` text | `/proc/<pid>/stat` field 22, or the cgroup scope kill |
| `service/ideate/engine.py` `link_model()` | `clonefile`; refuses to copy 13 GB elsewhere | Not used on Linux |
| `service/ideate/sandbox.py` | Seatbelt profile only | Calls the shared Linux backend |
| `build-support/ideate_harness.py`, `ideate-harness.lock.json` | Lock hashes a tree pruned of Linux prebuilds; Node thinned with `lipo` | Per-target lock and pruning (when Ideate returns) |
| `service/research/orchestrator.py` | `OMLXClient` only | Goes through the engine adapter |
| `app/Sources/HarborApp/HarborClient.swift` `exportResearch`, `ResearchModel.swift` | Research export and reveal are Swift (`.downloadsDirectory`, `NSWorkspace`) | Linux shell implements both; the service route is unchanged |
| `service/study/api.py`, `docs/STUDY_TAB.md` (Find materials) | The course walk is Swift, Accessibility and AppleScript | Not built on Linux in v1; the rest of Find materials is unchanged |
| `service/local_http.py` `STUDY_IMPORT_BODY_LIMIT` | 6 MiB body limit on `/study/import` | The bridge endpoint applies the same constant |
| `mini/recovery.py`, `mini/local_peer.py` (and `service/inference/local_peer.py`) | `lsof`, Darwin `libproc` | `/proc` scan; peer lookup from `service/platform/linux/peers.py` |
| `sandbox/run.sh` | `lsof`, `open` | `ss`, `xdg-open` |
| Study and Ideate user text (`Study.swift` hint, `docs/STUDY_TAB.md`) | Says "Accessibility", "System Settings" | Wording layer keyed by platform (DESIGN.md section 10) |

## Tests

Layer numbers are the ones in DESIGN.md section 12.

| Claim | Proof | Layer |
|---|---|---|
| Contracts stay equal across `service/browser/contracts.py` and `browser-extension/shared/contracts.js` | Existing `tests/test_browser_contracts.py` and `tests/browser_dom`, `tests/browser_chrome` run under Linux CI | 2 |
| Peer check refuses wrong uid, wrong exe, reused pid | `tests/test_browser_bridge_host.py` extended with a Linux branch using a socket pair | 2 |
| Listener rejects wrong Host, wrong Origin, bad first frame, replayed or expired pairing code | New tests on the listener with a local WebSocket client | 2 |
| History reader parses Chromium and Firefox fixtures (profiles, WAL copy, epochs, query stripping, consent off by default) | New fixture databases for each browser kind and each root | 2 |
| Study capture import and limits | `innerText` fixtures through `/bridge/study/import`; existing `StudyChecks` cases rerun against the Python port of the shared logic | 1, 2 |
| Secret adapter states (found, locked, dismissed, no service) | `python-dbusmock` Secret Service in each state | 3 |
| Sandbox: write outside scope fails; no network; no D-Bus; engine key not visible | Probe and escape attempts run inside `harbor-jail` in the Ubuntu 24.04 container, with and without the AppArmor profile; Form B (Landlock plus seccomp: no AF_UNIX connect to the session bus, keyring or Harbor sockets) on a kernel that has it; M6 exit test | 2, 5 |
| Missing sandbox refuses (skills, readers, shell) | Test with `harbor-jail` absent and with user namespaces off | 2 |
| Limits and kill | Scope created, memory cap hit, whole tree killed; no-systemd rlimit path | 5 |
| Extension in real browsers | Headless Chromium and Firefox (deb builds) with the packed extension against the listener, plus Chromium snap and Firefox snap on an Ubuntu runner | 5 |
| Per-desktop states in the table above | Capability manifest lists each row's state; `harbor doctor` prints keyring, sandbox, delegation, browsers found | 5, 7 |
| Manual checks | Pairing on each browser; keyring on COSMIC and bare Sway; lock on each compositor | 7 |

The existing `tests/test_ideate_*.py` files stay classified as skip (Darwin-only, Ideate later) in
the layer 2 manifest, each with a reason.

## Not yet proven

Needs a real machine:

- Whether a Chromium MV3 service worker and current Firefox connect to `ws://127.0.0.1:<port>`
  with no prompt, with and without `host_permissions` for `http://127.0.0.1/*`. Chrome's Local
  Network Access guide says the restrictions govern `WebSocket` connections to local and loopback
  hosts, and does not mention extensions; the exemption for extensions with host permissions rests
  on one forum post. The Chrome version range in which this applies is not checked. Test on Chrome
  stable, Chromium snap, Brave, Edge and Firefox, including Firefox's own local-network protections.
- Whether `bwrap --unshare-net` brings up loopback so a forwarder can bind `127.0.0.1:PORT`, and
  whether a forwarder started before `exec` dies with the PID namespace.
- The exact AppArmor profile text for user namespaces on Ubuntu 24.04 and 26.04, and whether the
  `apparmor` package on 26.04 already ships a bubblewrap profile Harbor can rely on. Search results
  disagree: one Launchpad bug says no bwrap profile is planned (bubblewrap marked Won't Fix), and
  another report says `bwrap-userns-restrict` ships in `apparmor-profiles` for 24.04. Also: whether
  a bundled `bwrap` copy under `/usr/libexec/harbor/` with its own profile satisfies the check, and
  that the restriction does not also apply to a process that `bwrap` then spawns.
- Form B as a whole (Landlock plus the seccomp filter, with `no_new_privs`): new and unproven until the M6 exit test.
- The Landlock ABI on the oldest supported kernels (RHEL 9 5.14, Ubuntu 22.04 5.15 and 6.8, Debian
  12 6.1) and whether `landlock` is in their boot LSM list.
- Whether Firefox 157 and later in Ubuntu's snap launches a host binary through the proxy or the
  Ubuntu WebExtensions portal, given open bug 2034072 on 26.04, and where the manifests must go for
  it. The Firefox docs call the portal work in progress.
- The consent step for Study capture. The extension slice requires two trusted clicks and denies
  foreground capture; Study capture reads open tabs. Also whether to set `"incognito": "not_allowed"`
  in both manifests, so the extension is not loaded in private windows at all, instead of relying on
  self-reported `private=false`.
- Whether `LoadCredential=`, `LoadCredentialEncrypted=` and `StateDirectory=` work as the doc
  assumes in the `systemd --user` manager (the credentials page only says the system path
  `/run/credentials/<unit>` does not work for user services).
- Whether `fetch` from an extension service worker to the loopback HTTP route succeeds without a
  CORS failure, in Chromium and Firefox, with only `host_permissions` for `http://127.0.0.1/*`.
- Whether Fedora, Arch and openSUSE allow unprivileged user namespaces by default (only Debian is
  confirmed).
- Whether `chrome.tabs.query` returns `url` and `title` for school tabs under optional host
  permissions alone, in both browsers.
- Profile and manifest folders for Brave, Edge, Chromium Flatpaks, the Firefox snap under the XDG
  layout, and Vivaldi and Opera.
- Whether Pi 1.6.0 and its prebuilds exist for linux-x64 and linux-arm64 glibc, and that the lock
  differs per target (needs `npm pack` on both).
- Which engine and model give acceptable Ideate quality, and the new prompt budget and window.
- Whether the pairing-derived credential held by the extension is acceptable under the bridge's
  key-custody rule, and whether extension-only `private=false` is acceptable. Needs the bridge
  threat-model owner.
- Whether COSMIC starts a Secret Service provider, and whether `loginctl lock-session` locks COSMIC
  and common wlroots setups (Sway with and without `swayidle`, Hyprland, niri).
- Whether Codex on Linux uses `~/.codex` and the same sqlite file names.
- Whether `user@.service` delegates cpu and io on Ubuntu LTS, Debian 13, RHEL 10 and openSUSE, and
  whether the package may ship a `Delegate=` drop-in.
- Whether `innerText` captures give `canvas_parse.py` the same courses and assignments as
  Accessibility text did.

Evidence was a search snippet, not a fetched page:

- Firefox 147 XDG profile support, with the old folder winning (news snippet; the Phoronix and OMG
  Ubuntu pages say new installs use `~/.config/mozilla`, none says the old folder wins); Firefox snap and
  Flatpak profile paths (bug snippet); Chromium snap profile path (bug snippet); `places.sqlite`
  with `-wal`, `-shm` and locks while Firefox runs (support-forum snippet).
- Chromium builds its accessibility tree only after detecting assistive technology (Chromium docs
  snippet). This only supports dropping AT-SPI.
- COSMIC ships no keyring, and `cosmic-greeter` blocked keyring auto-unlock on one beta
  (Arch pages, snippets). libsecret and the Secret Service API (GNOME wiki snippet).
- Ubuntu's AppArmor user-namespace restriction and its workaround (Ubuntu discourse snippet); a
  Gentoo report that Landlock depends on the boot LSM list.
- `user@.service` delegates only pids and memory on Fedora-like setups (a Fedora guide snippet);
  upstream's unit file says `Delegate=pids memory cpu` (fetched, `units/user@.service.in` on main;
  the release that added cpu is not checked). `loginctl enable-linger` (Arch wiki snippet).
- Brave and Edge native-messaging directories, taken from an installer crate's source (snippet).

Evidence was memory only, not checked against a source:

- Firefox release builds need signed extensions.
- Extensions are off in private windows until the user opts in.
- `SO_PEERCRED` returns `struct ucred {pid, uid, gid}`.
- Date epochs: Firefox `visit_date` in microseconds since 1970, Chromium time since 1601. (The 1601
  epoch is also what the Swift reader already uses for Chrome.)
- Landlock syscall numbers 444 to 446, and the kernel for each ABI. ABI 4 as kernel 6.7 is
  supported by the 6.7 kernel documentation containing the network rules; the ABI 9 and 10 kernels
  are not stated by the kernel page and are not claimed here.
- Fedora, Arch and openSUSE allow unprivileged user namespaces by default (Debian is confirmed,
  since Debian 11).
- No per-process VRAM limit exists in cgroups or rlimits.
- Official Node linux-x64 and linux-arm64 glibc tarballs exist.
- Behaviour and package names of `wpctl`, `playerctl` and `xdg-dbus-proxy`. (`loginctl
  lock-session` was checked: it locks the session "if the session supports it".)
- Optional host permission flows for `scripting` in Chromium (Firefox's runtime request needs a
  user gesture, per MDN).
- The repository facts from the code survey (bridge inert in production, fail-open sandboxes, the
  D1 rule). File paths were spot-checked; line numbers quoted from the survey were not re-read.

## Sources

Confirmed from fetched pages:

- Chrome extension service worker lifecycle (30 seconds idle; WebSocket traffic extends it from
  Chrome 116):
  https://developer.chrome.com/docs/extensions/develop/concepts/service-workers/lifecycle
- Chrome Local Network Access and extensions (a blog, not Chrome documentation):
  https://extensionlaunch.com/blog/chrome-local-network-access-extensions
- Chromium team statement that extensions with host permissions are not affected (a forum post,
  not specification text):
  https://groups.google.com/a/chromium.org/g/chromium-extensions/c/pUDh8RiTjJk
- Chrome Local Network Access guide:
  https://developer.chrome.com/docs/modern-web-guidance/guides/security/local-network-access
- Chrome native messaging:
  https://developer.chrome.com/docs/extensions/develop/concepts/native-messaging
- Firefox native manifests:
  https://developer.mozilla.org/en-US/docs/Mozilla/Add-ons/WebExtensions/Native_manifests
- Firefox native messaging portal and proxy design:
  https://firefox-source-docs.mozilla.org/toolkit/components/extensions/webextensions/native-messaging-portal-design.html
- Flatpak Firefox proxy permission (Mozilla bug 2078349):
  https://bugzilla.mozilla.org/show_bug.cgi?id=2078349
- Firefox manifest lookup and XDG location (Mozilla bug 2005167):
  https://bugzilla.mozilla.org/show_bug.cgi?id=2005167
- xdg-native-messaging-proxy: https://github.com/flatpak/xdg-native-messaging-proxy
- Chromium snap native messaging bug: https://bugs.launchpad.net/ubuntu/+source/chromium-browser/+bug/1741074
- Brave Flatpak workaround:
  https://discuss.kde.org/t/workaround-plasma-browser-integration-working-with-brave-chromium-flatpak-on-wayland/44491
- Firefox snap native messaging regression on 26.04 (Mozilla bug 2034072):
  https://bugzilla.mozilla.org/show_bug.cgi?id=2034072
- Firefox enterprise policy templates: https://mozilla.github.io/policy-templates/
- Chromium user data directory: https://chromium.googlesource.com/chromium/src/+/main/docs/user_data_dir.md
- Flatpak sandbox permissions: https://docs.flatpak.org/en/latest/sandbox-permissions.html
- bubblewrap: https://github.com/containers/bubblewrap
- Landlock ABI table: https://docs.kernel.org/userspace-api/landlock.html
- `flatpak-spawn`: https://www.man7.org/linux/man-pages/man1/flatpak-spawn.1.html
- `systemd-run`: https://www.freedesktop.org/software/systemd/man/latest/systemd-run.html
- systemd cgroup delegation: https://systemd.io/CGROUP_DELEGATION/
- systemd credentials: https://systemd.io/CREDENTIALS/
- Tailscale serve: https://tailscale.com/kb/1242/tailscale-serve
- Pi coding agent: https://github.com/earendil-works/pi
- Pi RPC protocol: https://unpkg.com/@earendil-works/pi-coding-agent@0.83.0/docs/rpc.md
- Node.js release lines: https://nodejs.org/en/about/previous-releases
- Firefox native messaging arguments and size limits:
  https://developer.mozilla.org/en-US/docs/Mozilla/Add-ons/WebExtensions/Native_messaging
- Manifest `background` key (Firefox has no `service_worker`; both keys work from Chrome 121 and
  Firefox 121):
  https://developer.mozilla.org/en-US/docs/Mozilla/Add-ons/WebExtensions/manifest.json/background
- bubblewrap manual: https://raw.githubusercontent.com/containers/bubblewrap/main/bwrap.xml
- systemd `user@.service` unit:
  https://raw.githubusercontent.com/systemd/systemd/main/units/user%40.service.in
- Pi README (MIT, Node 22.19 or newer, no permission system): https://github.com/earendil-works/pi
- Ubuntu on the AppArmor user-namespace restriction (opt-in in 23.10):
  https://ubuntu.com/blog/ubuntu-23-10-restricted-unprivileged-user-namespaces
- Chromium `CHROME_CONFIG_HOME` and profile folders:
  https://chromium.googlesource.com/chromium/src/+/main/docs/user_data_dir.md
- File Manager D-Bus interface: https://www.freedesktop.org/specifications/file-manager-interface/
- In the repository: `docs/STUDY_TAB.md` (`/study/import` body shape and limits),
  `service/memory_saver_api.py` (`native_only`), `build-support/ideate_harness.py`
  (`_OTHER_PLATFORMS`), `service/skills/sandbox.py` (probe states), `mini/README.md`.
