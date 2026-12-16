# System tools and the command sandbox

This page covers the tools that touch the machine itself (shell, files, apps, windows, clipboard,
screenshots, settings, status, timers, speech, notifications), the sandbox around commands, skill
tools and document readers, and the safety policy that decides what runs. It is one subsystem file
under [../DESIGN.md](../DESIGN.md); cross-cutting decisions (transport, packaging, the surface) are
made there and only linked here. Outcome: almost every tool has a Linux backend, a few are hidden
on desktops that give no way to do the job, and a command never runs unsandboxed without the user
being told.

Status: proposed, not built. Nothing here has run on Linux. Claims that rest on a search snippet or
on memory rather than a fetched source are listed in [Not yet proven](#not-yet-proven).

## Today on macOS

Harbor registers 100 built-in tools through `register(name, desc, schema, category)` in
`service/tools/registry.py`. Four memory tools register under the alias `tool`, so grepping for
`@register` misses them. A tool can carry `unavailable_reason`; the router, retrieval and dispatch
skip any tool that has one (`is_tool_routable`, `registry.py`).

Thirteen tools call an Apple binary directly: `run_shell`, `find_files` (`mdfind`), `open_app`
(`open`), `quit_app` and `run_applescript` (`osascript`), `list_running_apps` and `window_control`
(System Events), `clipboard_*` (`pbpaste`, `pbcopy`), `screen_capture` (`screencapture`),
`toggle_setting` (`networksetup`, `defaults`, `shortcuts`), `system_status` (`ioreg`,
`system_profiler`, `sw_vers`, `memory_pressure`), `text_to_speech` (`say`) and `set_timer`
(`osascript`). Mail, Calendar, Reminders, Messages, Contacts, Notes and browser history are
different: the Swift app reads them and pushes them to `/assistant/sync/*`, and writes go out as
events on `GET /assistant/events` that the app claims, performs and answers on
`POST /assistant/action_result` (`service/assistant/outbox.py`, `hub.py`). The
[mail](mail.md), [calendar, reminders and notes](calendar-reminders-notes.md) and
[messages and contacts](messages-contacts-phone.md) files own those.

Safety is a deterministic engine: `safety/policy.py` `decide(category, args, tool)` returns ALLOW,
CONFIRM or DENY. Order: remote-profile exclusions, the hard floor (never-run patterns, `_SHELL_DENY`,
`_PATH_DENY`), standing grants (`safety/grants.py`, stored in `~/.moe/grants.json`), always-confirm
categories, then the access mode (view-only, normal, full access). `policy.yaml` ships
`full_access: true`. Raising privilege (full access, "Always allow", reset) is accepted only from the
Harbor app, proven by `harbor_reset.caller_is_parent_app` reading the kernel socket table through
Darwin `libproc`.

`run_shell` (`tools/builtin.py`) re-runs `decide`, then either runs a validated read-only command as
a fixed argv with `PATH=/usr/bin:/bin`, or wraps `/bin/sh -c` in `sandbox-exec`
(`safety/shell_sandbox.py`: `usable()`, `build_profile()`, `contain()`, `explain()`). That profile
allows everything by default and denies writes and mounts under Harbor's own folders and the app
bundle, and denies connections to Harbor's port 8765 and the engine ports. It is a write and
loopback guard, not a jail: reads and the internet stay open. Skill tools (`skills/sandbox.py`) and
document readers (`documents.py`, `_self_test()`) use stricter profiles; the readers' read-deny list
is in `safety/read_denials.py`. When `sandbox-exec` is missing, all three run unsandboxed and log
once. No macOS component refuses over a missing sandbox.

## Decisions

State is one of: works, works with a limit, hidden when unavailable, dropped. DESIGN section 12
allows only these four. A row marked "later" is not built in v1 and is hidden in v1; it is a plan, not a
fifth state. Where the state depends on the desktop, the cell shows the common case and
[By desktop](#by-desktop) shows the rest.

| Feature | macOS today | Linux | State |
|---|---|---|---|
| `run_shell` containment | `sandbox-exec`, allow-default profile | `harbor-jail`: form A (bubblewrap) where user namespaces work, form B (Landlock plus a seccomp filter) where bubblewrap cannot start. With neither, every shell command asks; never a silent unsandboxed run. | works with a limit |
| Read-only shell tier | Fixed `/bin/ls`, `/usr/bin/head`... paths | Same validated argv, program paths resolved with `shutil.which` at startup | works |
| Skill tools, `create_tool`, MCP skill runner | `sandbox-exec -f` strict profile, Apple-events allow-list | `harbor-jail` with a JSON policy; missing backend is a refusal | works with a limit |
| Document and attachment readers | Child under `sandbox-exec`, `textutil`, `sips`, `afconvert` | Child under `harbor-jail`, Python and optional converters | works with a limit |
| App-only gate for raising permissions | `libproc` socket-table proof | `SO_PEERCRED` on the Unix socket, launch frame, app key | works |
| Policy tables, grants, default mode | macOS paths and programs; `full_access: true` | Linux tables; "normal" mode until the sandbox probe passes | works |
| `read_file`, `list_dir`, `write_file`, `move_path`, `organize_files`, `write_document`, `spreadsheet_ops` | Pure Python | Unchanged; error text, noise lists and folder names change | works |
| `find_files` | `mdfind` | LocalSearch, Baloo, `plocate`, else a bounded walk | works with a limit |
| `save_email_attachment` | `com.apple.quarantine` mark, aborts if it fails | `user.xdg.origin.url` where the filesystem allows; failure does not abort | works with a limit |
| `run_applescript` | `osascript` | Removed | dropped |
| User automation (Shortcuts) | `shortcuts run` | User-written skill scripts under the skill sandbox | works |
| `open_app` | `open -a` | Desktop Entry resolver, `gio launch`, `gio open` | works |
| `quit_app` | `osascript` quit | App action, then compositor close, then SIGTERM | works with a limit |
| `list_running_apps` | System Events | Compositor or EWMH backend | works with a limit |
| `window_control` | System Events accessibility | Per-compositor backend | hidden when unavailable |
| `clipboard_read`, `clipboard_write` | `pbpaste`, `pbcopy` | Shell process on GNOME; `wl-clipboard` or `xclip` elsewhere | works with a limit |
| `screen_capture` | `screencapture` | Screenshot portal; `grim` and `slurp`; X11 tools | works |
| `toggle_setting` wifi, bluetooth | `networksetup`, `defaults` | NetworkManager and BlueZ over D-Bus | works |
| `toggle_setting` dark_mode | AppleScript appearance | Settings portal to read; per-desktop write | works with a limit |
| `toggle_setting` do_not_disturb | A Shortcut | Per notification server | works with a limit |
| `toggle_setting` voiceover | `open -a VoiceOver` | Orca (`gsettings` or launch) | works with a limit |
| `toggle_setting` airdrop, firewall, auto_appearance | `defaults`, `socketfilterfw` | No Linux equivalent | dropped |
| Low power / power profile | `pmset` (not advertised) | `power-profiles-daemon` over D-Bus, as a new setting | later |
| `system_status` | `ioreg`, `system_profiler`, `sw_vers`... | `/proc`, `/sys`, UPower, NetworkManager, BlueZ, `wpctl` | works with a limit |
| Volume, mute, media (`mac-controls` skill) | AppleScript | Built-in tools: `wpctl`, MPRIS | works |
| Brightness | none | logind `SetBrightness` | works with a limit |
| Lock, suspend | Ctrl-Cmd-Q keystroke | logind `LockSession`, `Suspend` | works with a limit |
| `text_to_speech` | `say` | Voice backend from [voice-vision-screen](voice-vision-screen.md); `espeak-ng` WAV for save-to-file | works with a limit |
| Timers and alarms | `osascript` notification | Same scheduler, desktop notification plus sound, wake check | works |
| Notifications with actions | `UNUserNotificationCenter` | `org.freedesktop.Notifications`, portal when sandboxed | works with a limit |
| Code-block actions | `ScriptRunner.swift`: Copy, Terminal, Safari, Pages | Copy, run in terminal, open HTML in the default browser | works with a limit |
| Maps and travel time | OSM services, Apple Maps links | Same services, policy-compliant; `geo:` links | works with a limit |
| Trash (delete safety) | retired `trash_file` | `gio trash`, Trash portal when sandboxed | works |
| `access_needed` fix buttons | System Settings panes | Linux kinds with install and override commands | works |
| Mail, calendar, reminders, contacts, notes tool layer | Swift app via event stream | Providers in the service; see the subsystem files above | works with a limit |
| Messages tools | Messages.app | Hidden until the KDE Connect daemon (`kdeconnectd`; GSConnect is not supported) or a gateway channel is paired | hidden when unavailable |
| Browser history | Safari and Chrome SQLite | Firefox and Chromium-family SQLite copy | works with a limit |
| Provider keys and tokens | `/usr/bin/security` | Secret Service client; see [security](security-credentials-vault.md) | works with a limit |
| Window control on stock GNOME through a Harbor extension API | n/a | A window list from the Harbor GNOME extension, later (M6); not built in v1 | later |
| Flatpak edition of these tools | n/a | Reduced tool set; after v1, never the primary format | later |
| Portable tools (memory, knowledge, web, reference, `use_skill`...) | Pure Python | Unchanged | works |

## How

### Platform layer, probe and hiding

`service/platform/linux/` (see DESIGN section 3) holds the backends. Its `capabilities()` runs at
service start and again on any `NameOwnerChanged` for the bus names below, and stores a dict. The
Linux profile then calls `register(..., unavailable_reason="...")` for every tool the session cannot
do, so the model never sees a tool that will fail. `harbor_capabilities`, `harbor_status` and
`search_coverage` are generated from the same dict, so their text names only what this machine can do.

The probe reads:

- Environment: `XDG_SESSION_TYPE`, `XDG_CURRENT_DESKTOP`, `WAYLAND_DISPLAY`, `DISPLAY`, `SWAYSOCK`,
  `HYPRLAND_INSTANCE_SIGNATURE`, `NIRI_SOCKET`.
- Portals: the `version` property of each interface on `org.freedesktop.portal.Desktop`, the
  Screenshot `AvailableTargets` bitmask, the Notification `SupportedOptions`.
- `org.freedesktop.Notifications.GetCapabilities` and `GetServerInformation` (server name).
- Presence of bus names `org.freedesktop.login1`, `org.freedesktop.NetworkManager`, `org.bluez`,
  `org.freedesktop.UPower`, `org.mpris.MediaPlayer2.*`, `org.kde.KWin`.
- `shutil.which` for `wpctl`, `pactl`, `gio`, `wl-copy`, `wl-paste`, `xclip`, `xsel`, `grim`, `slurp`,
  `espeak-ng`, `bwrap`, `plocate`, `rg`, `brightnessctl`, `playerctl`.

D-Bus is spoken by a pure-Python asyncio client (`dbus-fast`; SecretStorage brings `jeepney` for the Secret Service only) inside the service's
bundled interpreter. PyGObject is not used there. File-descriptor passing, which the OpenFile and
TrashFile portals need, is supported by `dbus-fast`. `gdbus` and `busctl` are not used as the
transport: no fd passing, and shell strings bring back the quoting problem the policy treats like
`osascript`.

Operations that only the logged-in session can do (clipboard on GNOME, a screenshot with a parent
window, posting a notification when the shell is the notifier, run in terminal) become event types
the shell claims over the existing hub contract: `ui_clipboard_read`, `ui_clipboard_write`,
`ui_screenshot`, `ui_notify`, `ui_run_in_terminal`. The shell answers with `POST
/assistant/action_result`. With no shell connected, the service falls back to direct D-Bus where a
backend exists and otherwise returns the typed unavailable result.

### harbor-jail: form A (bubblewrap), form B (Landlock and seccomp)

`harbor-jail` is the one sandbox helper's name everywhere (DESIGN section 3). Form A is bubblewrap
where unprivileged user namespaces work (Ubuntu 24.04 and later need an AppArmor profile; no package
installs one yet, `SHIP_APPARMOR_PROFILE = False`, so it runs where the system's own profile allows
it). Form B is for hosts where bubblewrap cannot start:
Landlock for files, plus a seccomp filter, with `no_new_privs`. Input is a JSON policy plus an argv:

```
harbor-jail --policy <file|fd> -- <argv...>
policy = { "backend": "auto" | "bwrap" | "landlock",
           "read_roots": [...], "write_roots": [...], "deny_paths": [...],
           "mask_dirs": [...], "net": "none" | "loopback" | "host",
           "limits": { "memory": bytes, "tasks": n, "cpu": percent },
           "scratch": path }
```

**Probe.** `usable()` runs a fixed harmless command through the real wrapper
(`bwrap --ro-bind / / --unshare-user-try true`, require exit 0) and caches only success. Landlock is
probed with `landlock_create_ruleset(VERSION)`; `ENOSYS` or `EOPNOTSUPP` means unavailable. The
result and the Landlock ABI number go into `capabilities()` and `harbor doctor`.

**run_shell profile (bubblewrap).** Same intent as the macOS profile: everything readable, Harbor's
state not writable, Harbor's service not reachable.

```
bwrap --die-with-parent --new-session --unshare-pid --unshare-ipc
      --bind / / --dev-bind /dev /dev --proc /proc
      --ro-bind <P> <P>            for every protected root P, in written and resolved spelling:
                                   Harbor data dir, ~/.moe if present, $XDG_STATE_HOME/harbor,
                                   $XDG_CONFIG_HOME/harbor, the install tree
      --tmpfs $XDG_RUNTIME_DIR     hides backend.sock, the session bus, Wayland, PipeWire
      --tmpfs /run/dbus            hides the system bus
      --tmpfs /tmp/.X11-unix       hides the X11 socket
      [--unshare-net]              for commands the policy classifies as offline
```

Abstract sockets are the hole in the mask list. On Linux the X server also listens on an abstract
socket (`@/tmp/.X11-unix/X0`), and abstract sockets belong to the network namespace, not to the
filesystem. Flatpak's documentation says the same of `--share=network`: it also gives access to
host services on abstract Unix sockets, such as the X server. So `--tmpfs /tmp/.X11-unix` hides the
X11 socket only for commands that run with `--unshare-net`. A command that keeps the network (the
egress commands above) can still reach the X server on an X11 session, and the cookie in
`$XAUTHORITY` (or `~/.Xauthority`) is readable because home is readable. On X11 sessions the profile
therefore also masks that file with `--ro-bind /dev/null <path>`, and the self-test canary connects to
`@/tmp/.X11-unix/X0`. XWayland sessions have the same abstract socket. Until the canary passes on a
real X11 and a real XWayland session, treat the X11 mask as unproven (see
[Not yet proven](#not-yet-proven)).

`net: "loopback"` in the policy cannot mean "reach the host's `127.0.0.1`". With bubblewrap,
`--unshare-net` gives the child its own empty network namespace that has only a loopback device, so
the host's loopback services are not reachable from it. A skill tool that needs a service on the
host's loopback gets `net: "host"` (all of the host network, abstract sockets included) or nothing.
The policy keeps `"loopback"` only as the name for the empty namespace, and the self-test checks that
a host listener on `127.0.0.1` cannot be reached from it.

`--new-session` is required: without it a sandboxed process can inject keystrokes into the parent
terminal (TIOCSTI, CVE-2017-5226, noted in the bubblewrap README). Commands the policy already
confirm-gates as egress (`curl`, `git`, `pip`, `ssh`) keep the network. Harbor's UI endpoint is still
unreachable because it listens on a Unix socket inside the masked directory, which is why DESIGN
section 3 moves the UI transport off TCP. The engine sockets live under the same directory. Two
listeners are not behind that mask, and a command that keeps the network can connect to both: the
browser extension's `127.0.0.1` port (DESIGN section 3), which is guarded by the HMAC frames and the
pairing code only, and the TCP listener on 8765 when it is on (it is off by default; pairing a phone or a developer setting turns it on). The macOS profile denied
Harbor's port outright; bubblewrap cannot filter by port. So the pairing secret must be stored under a
protected root and must not be readable by the child, which means the read side of the profile hides
it (`--tmpfs` over its directory), unlike "everything readable". This is a change from the macOS
profile and is listed in [Not yet proven](#not-yet-proven).
Where a command legitimately needs D-Bus, `xdg-dbus-proxy` is the only way in, and it is off by
default.

`explain()` keeps the existing "Operation not permitted" note and adds `EROFS` and `EACCES`.

**Resource limits.** Both forms run inside a transient `systemd --user` scope
(`systemd-run --user --scope -p MemoryMax=... -p TasksMax=... -p CPUQuota=...`): memory, tasks and CPU.
I/O weight is not set by default. Where no user manager is reachable, the limits are not applied
and `harbor doctor` says so; the jail itself does not depend on them.

**Form B (Landlock and seccomp).** New and unproven; its exit test is an M6 exit test. Landlock only adds access beneath a path and is deny-by-default, so
"writable everywhere except Harbor's folders" cannot be written down, and TCP rules are allow-lists
by port, so "deny port 8765" cannot be written either. In the fallback `harbor-jail` therefore runs an
enumerated jail: read access to `/usr`, `/lib*`, `/etc`, `/proc` and the user's home; write access
only to the working directory the grant names, plus scratch; TCP bind and connect handled with no
allow rules (ABI 4 or newer); abstract-socket and signal scoping (ABI 6 or newer);
`no_new_privs`; and a seccomp filter that refuses creating or connecting `AF_UNIX` sockets and any
other socket family the profile does not allow, plus `ptrace`, `mount`, `keyctl` and `bpf`. The seccomp
part is what keeps a tool off the session bus, the keyring socket and Harbor's own sockets. The limits are real:

- Landlock handles TCP only until ABI 10, which adds UDP rights. On older kernels UDP is not
  restricted, so "no network" is "no TCP". A command can still send data over UDP.
- Landlock alone restricts connecting to a pathname Unix socket (`$XDG_RUNTIME_DIR/harbor/backend.sock`,
  the session bus, the Wayland socket) only from ABI 9, through `LANDLOCK_ACCESS_FS_RESOLVE_UNIX`. Form B
  does not rely on that: the seccomp filter refuses `AF_UNIX` creation and connection at any ABI. The
  canary that connects to Harbor's socket path must still fail under the real filter, or the form is
  unusable. The abstract-socket scope (ABI 6) also covers the X server's abstract socket.
- The kernel releases that carry ABI 6, 9 and 10 are not stated in the kernel's Landlock page. They
  are not assumed here; `harbor doctor` prints the ABI the probe found.

That is a weaker jail than bubblewrap, and the card says so. If neither form passes the probe, skill
tools and document readers are refused, and `run_shell` still works but every command asks first with a
card that says it will run with the user's full rights. There is no silent unsandboxed fallback.

**Skill tools.** `skills.sandbox` keeps `available()`, `refusal()`, `build_profile()` and
`wrap_argv()`, but `build_profile()` now returns the JSON policy above and `refusal()` returns a
non-empty message when no backend passes (macOS returns `''` for the missing state, which is how
the unsandboxed run happens). Policy content: write only to declared scopes and a per-tool scratch
directory; reads of home only under declared scopes; never-read list `~/.ssh`, `~/.aws`,
`~/.gnupg`, `~/.netrc`, `~/.config/gh`, `~/.config/gcloud`, `~/.local/share/keyrings`, Harbor's
databases and credential files; protected roots read-only; `net: none` unless the tool declares
loopback or host; the scope limits above. The `apple_events` frontmatter key is
replaced by an optional `dbus:` allow-list, enforced through `xdg-dbus-proxy`, honoured only for
bundled skills, default empty. Interpreter map: `.py` to the bundled Python, `.sh` to `bash`
resolved by `which`, `.js` to `node` if present. The `create_tool` card claims OS containment only
when the probe passed.

**Self-test.** First use runs canaries under the real policy: read a planted file in a never-read
directory, connect to a loopback canary listener, connect to Harbor's socket path, write outside the
scopes. Any success marks the backend unusable and the result is cached with the kernel version,
bubblewrap version and AppArmor state.

### Document readers

`documents._self_test()` runs the real reader command under `harbor-jail` with: read access to the
input and the interpreter and libraries, write to one scratch directory, `net: none`, and the scope's
memory limit (the kernel enforces it here; on macOS the parent polls). On failure the readers do not run
unsandboxed. This differs from macOS: there, `_contained()` returns the argv unchanged when the
self-test fails, so the child runs without a sandbox and a line is logged. The existing thread
fallback (`_THREAD_SAFE_KINDS`: plain text and HTML only) is not used when the sandbox is missing. On Linux `_contained()` raises instead of returning
the bare argv, and with neither form of `harbor-jail` working the readers are refused with the reason
and the package or setting that would fix it. This is DESIGN section 8 ("a missing sandbox is a
refusal"). Ideate has no sandbox, so it needs no refusal.

Converter map, each probed at run time and each run only inside the jail:

| Input | Reader |
|---|---|
| docx, xlsx, pptx, pdf | Existing pure Python (`python-docx`, `openpyxl`, `python-pptx`, `pypdf`) |
| rtf | `striprtf` or `unrtf` |
| doc | `antiword` or LibreOffice headless |
| odt, ods, odp | `odfpy` |
| HEIC, TIFF, other images | Pillow with `pillow-heif` (its wheels bundle libheif) |
| wordml | LibreOffice headless or `pandoc` |
| audio | `ffmpeg` if present, else skipped |

LibreOffice runs with `-env:UserInstallation=file://<scratch>/lo` because it needs a writable
profile. A missing converter becomes an `access_needed` message naming the package, not a silent
skip. Apple Mail and Messages attachment sources go away; sources become Gmail and IMAP downloads
and files the user saved.

### The permission gate

The UI-to-service channel is the Unix socket in DESIGN section 3. `caller_is_parent_app(conn)` becomes:

1. `getsockopt(SOL_SOCKET, SO_PEERCRED)` returns `(pid, uid, gid)`; require `uid == os.getuid()`.
2. Require `pid` equal to the shell pid, start time and boot id that the shell sent in the launch
   credential frame (version 2), checked against `/proc/<pid>/stat` and `getppid()` (DESIGN section 3, parent
   watch). Pin the pid with a `pidfd` where the kernel has it.
3. Require the per-launch app key (`AppKeyGuard` in `service/local_http.py`), delivered over the
   existing credential pipe.

Raising privilege (`POST /mode` to full access or lifting view-only, `POST /permissions` with
`allow`, the reset route in `harbor_reset.py`, and the "Let Harbor act for me" consent routes through
`_require_app` in `proactive/api.py`) needs all three. All four call sites pass a `(host, port)` pair
and require `127.0.0.1` on both ends; on a Unix socket there is no such pair, so the signature changes
as well as the body. Tightening stays open to any same-user client. The TCP listener, when
it is on (pairing a phone or a developer setting), has no raise ability at all. The forwarded-header checks do not apply on the
Unix path. If the shell restarts without the service restarting, the key rotates, as on macOS.

### Safety policy on Linux

Data goes into `policy.linux.yaml`, read through the existing `_rules()` seam
(`shell_deny`, `path_deny`, `shell_mutate`, `shell_allow`, `destructive_shell`). Code tables are edited.

Two facts about that seam decide how the file is written. `_rules(key, default)` is
`_CFG.get(key, default)`: a key present in the YAML replaces the built-in list, it does not extend it.
So each key in `policy.linux.yaml` carries the whole list (the existing entries that still apply plus
the additions), and `shell_allow` is left out, because its mere presence changes the read-only
auto-allow test (`"shell_allow" not in _CFG`). Second, every entry is a case-insensitive regular
expression (`re.search`, `IGNORECASE`), not a glob, and `POLICY_YAML` is a fixed path
(`config/policy.yaml`), so loading a Linux file needs a small code change. Entries below are written
as prose for readability; the file uses regexes such as `^/lib(?:32|64|x32)?(?:/|$)`, because `^/lib*`
as a regex also matches `/limits`.

- `path_deny` already has `^/usr(?!/local)`, `^/bin`, `^/sbin`, `^/etc` and `\.ssh`. It adds `^/boot`,
  `^/proc`, `^/sys`, `^/dev`, `^/run`, `^/srv`, `^/lib`, `^/var/lib`, `^/snap`, and on image-based
  distros `/nix`, `/ostree`, `/sysroot`. `/usr/local` stays writable, as today. These patterns match
  by prefix (`^/dev` also matches `/devices`), which over-denies and so fails closed.
- `shell_deny` already has `sudo`, `doas`, `mkfs`, `dd if=`, `killall`, `shutdown`, `reboot`, `halt`
  and `curl | sh`. It adds `systemctl poweroff|reboot|suspend|hibernate|kexec`, `wipefs`, `parted`,
  `sgdisk`, `cryptsetup luksFormat`, `blkdiscard`, `lvremove`, `zpool destroy`, `pkexec`, `run0`,
  `kill -9 -1`. `pkill` is already in `_SHELL_MUTATE` (confirm); it joins the deny list only if the
  card for `pkill` is judged too weak.
- `shell_mutate` adds `apt`, `apt-get`, `dnf`, `yum`, `pacman`, `zypper`, `flatpak`, `snap`,
  `rpm-ostree`, `nix`.
- `_NR_ROOTS` adds `/home`, `/root`, `/boot`, `/proc`, `/sys`, `/dev`, `/run`, `/srv`, `/mnt`,
  `/media`, `/snap`. The macOS names stay; they are harmless on Linux.
- `_credential_roots` already has `~/.ssh`, `~/.aws`, `~/.gnupg`, `~/.netrc`, `~/.config/gh` and
  `~/.config/gcloud`. It adds `~/.local/share/keyrings`, `~/.local/share/kwalletd`, `~/.password-store`,
  `~/.mozilla`, `~/.config/{google-chrome,chromium,BraveSoftware,microsoft-edge,vivaldi,Signal,
  Bitwarden}`, `~/.var/app`, `~/snap`, and Harbor's XDG directories.
- `_code_exec_roots` adds `~/.config/systemd/user`, `~/.config/autostart`, `~/.config/environment.d`,
  `~/.local/share/applications`, `~/.local/share/dbus-1/services`, `~/.local/bin`, `~/.profile`,
  `~/.bashrc`, `~/.zshrc`, `~/.xprofile`, `~/.xinitrc`, `~/.xsession`, `crontab`, `/etc/profile.d`,
  `~/.config/plasma-workspace/{env,shutdown}`, compositor configs that can run commands (sway,
  hypr, niri, labwc, river), `~/.local/share/gnome-shell/extensions`, `~/.local/share/plasma`.
- `_SHELL_EGRESS` adds `gdbus`, `dbus-send`, `busctl`, `qdbus`, `qdbus6`, `xdg-open`, `gio open`,
  `kde-open`, `systemd-run`, `flatpak-spawn`, `loginctl`, `xdotool`, `ydotool`, `wtype`, `wl-copy`.
  `notify-send` is left out; it is harmless. `shortcuts` leaves the list.
- `_wrong_account_path` also corrects `/home/<guess>`.
- Path comparison keeps `casefold()`. On a case-sensitive disk that over-matches, which fails closed.
- A `platform_tool_allowed()` hook sits next to `remote_tool_allowed()` (`inference/remote_policy.py`)
  at the top of `policy._decide`, so a tool hidden by the probe is also denied if called by name.
- Fresh-install mode is "normal" (reads allowed, writes confirm). Full access is offered only after
  the sandbox probe passes. This overrides `policy.yaml`'s `full_access: true` on Linux.

### Files

`read_file`, `list_dir`, `write_file`, `move_path`, `organize_files`, `write_document` and
`spreadsheet_ops` keep their code. Changes:

- `_tcc_message` becomes `_permission_message(path, errno, caps)`. It checks owner and mode, then
  `/.flatpak-info` or `SNAP` in the environment (confinement), `/sys/fs/selinux/enforce` and
  `/proc/self/attr/current` (SELinux, AppArmor). Resulting `access_needed` kinds:
  `wrong_owner`, `flatpak_filesystem_permission`, `selinux_or_apparmor_denied`,
  `portal_consent_denied`.
- `list_dir` noise list adds `.cache`, `.local/share/Trash`, `snap`, `.var/app`, `node_modules`,
  `__pycache__`.
- `organize_files` keeps `renameat2(RENAME_NOREPLACE)` through `ctypes`
  (`file_organization.atomic_move_no_replace`). On `ENOTSUP` or `EINVAL` (FAT, exFAT, some FUSE and
  network mounts) it tries `link()` then `unlink()` on the same filesystem, else refuses with a
  plain message. Cross-device moves stay refused.
- User folders come from `~/.config/user-dirs.dirs` (`xdg-user-dir`). The file-tidy skill reads
  Downloads, Documents, Pictures, Videos, Music from there, skips Desktop if absent, and
  `skills/contracts.py` `_USER_FOLDERS` stops naming `Movies`.
- Deletes, where Harbor adds one (notes, file-tidy), go through `gio trash`
  (`$XDG_DATA_HOME/Trash`, per-volume `.Trash-$uid` elsewhere). Inside a sandbox the Trash portal
  `TrashFile(fd)` is the route; it has no list, restore or empty. Never `unlink`.

### find_files

One interface, backends tried in order, and the result carries `search_backend` so the model and the
user know what was covered.

1. **GNOME LocalSearch 3** (the renamed Tracker miners) if its miner is running: D-Bus endpoint
   `org.freedesktop.Tracker3.Endpoint` on the miner, or the `localsearch search` CLI. SPARQL uses
   `nie:url`, `nfo:fileName`, `fts:match` for content and `nie:mimeType` for the `kind` filter.
2. **KDE Baloo** if indexing is on: `baloosearch` or `baloosearch6` (probe both), parsed as lines.
3. **`plocate`** for names only: `plocate -i -l N -- pattern`. It shows a user only files that user
   could list.
4. **Bounded walk** of the XDG user directories with a 2-second budget, and `rg -l --max-filesize`
   for content.

The `kind` enum maps to MIME types or extension sets; "app" becomes `.desktop` entries. `rank_hits`
and `_looks_noisy` are reused with the Linux noise list, and Harbor's own private-path filter still
runs after any indexer. `~/.local/share/recently-used.xbel` is read, never written, as a recency boost.
Harbor builds no index of its own in v1.

### save_email_attachment

`attachment_save._set_quarantine` (line 460) returns `False` off macOS and `save()` then raises
`_NO_MARK` (line 543), so no attachment can ever be saved. Fix: on Linux call
`os.setxattr(fd, "user.xdg.origin.url", url)` and `user.mime_type` inside `try`, return
`MARKED`, `NOT_SUPPORTED` or `FAILED`, and abort only where policy requires a mark (macOS). On Linux
`NOT_SUPPORTED` proceeds and the card says the file carries no origin mark. The target is
`xdg-user-dir DOWNLOAD`. Kept as they are: the confirm card for the exact file, refusal of
executable types, exec bit cleared, mode 0644. Linux has nothing that reads this mark the way
Gatekeeper reads quarantine. It is provenance for file managers, not a block.

### Apps

**`open_app`.** A Python resolver indexes Desktop Entry files in `XDG_DATA_DIRS/applications`,
`~/.local/share/applications`, `/var/lib/flatpak/exports/share/applications`,
`~/.local/share/flatpak/exports/share/applications` and `/var/lib/snapd/desktop/applications`,
honouring `NoDisplay`, `Hidden`, `OnlyShowIn`, `TryExec`, and matching on `Name`, `GenericName`,
`Keywords`. Launch: `gio launch <file.desktop> [targets]`. Files and links: `gio open <target>`
(`xdg-open` as fallback). If `gio` is missing, parse `Exec` field codes (`%f %F %u %U %i %c %k`) and
start through `systemd-run --user --scope --slice=app.slice -u app-harbor-<id>-<rand>` so the app
lands in an `app-*.scope` as desktops expect. Never run an `Exec` line through a shell.
`XDG_ACTIVATION_TOKEN` is passed when the shell has focus so the window can take focus on Wayland.
Two apps with the same name: ask, do not guess. Mac names map to defaults: Safari, Chrome or
"browser" to `xdg-settings get default-web-browser`; Finder to the `inode/directory` handler; Mail to
`x-scheme-handler/mailto`; Terminal to `xdg-terminal-exec` or any entry with category
`TerminalEmulator`. `app_open_hit` keeps its confirm for terminals, shells, non-http schemes and
runnable file types and learns `gnome-terminal`, `ptyxis`, `konsole`, `kitty`, `alacritty`, `foot`,
`xterm`, exec-bit files, and `flatpak` and `systemd` tools as "acting" apps.

**`quit_app`.** Escalation, always behind the existing `app_control` confirm:

1. Ask the app: `org.freedesktop.Application.ActivateAction` or the `org.gtk.Actions` `quit` action
   on its bus name, when it exports one.
2. Ask the compositor to close its windows through the window backend (below).
3. `systemctl --user stop app-...scope`, or SIGTERM to the PIDs in that cgroup; SIGTERM to the main
   PID on non-systemd systems. The result states which step worked and whether the app was still
   running after 3 seconds, and says plainly that SIGTERM skips unsaved-document prompts.

No `SIGKILL`, no `pkill`, no synthesized Ctrl+Q.

**Window backends.** One interface, `WindowBackend.list() -> [{id, app_id, title, pid, focused,
minimized}]` plus the actions each backend proves it can do. Window titles are untrusted text and keep
their existing untrusted marking and truncation.

| Session | List and focus | Actions |
|---|---|---|
| X11 | EWMH: `_NET_CLIENT_LIST`, `_NET_ACTIVE_WINDOW`, `_NET_WM_PID` (python-xlib, or `wmctrl -lp`) | `_NET_WM_STATE` for maximise, fullscreen, hidden; `_NET_CLOSE_WINDOW`; tiling with `_NET_MOVERESIZE_WINDOW` inside `_NET_WORKAREA` |
| Sway | `GET_TREE` on `$SWAYSOCK`: `app_id`, `name`, `pid`, `focused`, `window_properties` for XWayland | `[con_id=N] kill`, `fullscreen`, `floating`, `resize set`, `move`. No minimise; move to scratchpad instead |
| Hyprland | request socket `$XDG_RUNTIME_DIR/hypr/$HYPRLAND_INSTANCE_SIGNATURE/.socket.sock`, `j/clients`, `j/activewindow` | dispatchers `closewindow`, `fullscreen`, `movewindow`, `resizewindowpixel` with `address:` |
| niri | `niri msg --json windows`, focused window over `$NIRI_SOCKET` | `niri msg action close-window`, `fullscreen-window` (a toggle), `maximize-window-to-edges` (niri 25.11 or newer), each with `--id`. No minimise |
| KDE Plasma 6 | A generated KWin script loaded over `org.kde.KWin` `/Scripting` `loadScript` and `run`, which calls back into a Harbor bus name with `callDBus`, then `unloadScript` | `window.closeWindow()`, `minimized`, `setMaximize()`, `fullScreen`, `frameGeometry` for tiling inside the screen's client area |
| COSMIC | `ext-foreign-toplevel-list` (title, app_id, identifier only) through a small Wayland helper | `zcosmic_toplevel_manager_v1` close, minimise, maximise, fullscreen, after reading its `capabilities` event. Access for third-party clients is unproven. Not built in v1 |
| Stock GNOME Wayland | none | none |

Stock GNOME is hidden for `window_control` and `quit_app` step 2. `org.gnome.Shell.Introspect` answers
only the portal backends' bus names, and `org.gnome.Shell.Eval` returns false unless the Shell is in
unsafe mode, so there is no supported route. `list_running_apps` still works there, because it
reads `/proc` and the apps' systemd scopes rather than windows (DESIGN section 6), and `quit_app`
falls back to the app's own quit action or SIGTERM. A window list for `window_control` comes from
the Harbor GNOME extension later (M6); until then that tool stays hidden.

Unsupported actions on a backend that exists return `{"unsupported": "<reason>"}`.

### Clipboard

Backend order:

1. **GNOME Wayland** (Mutter has no data-control protocol; the protocol support table lists Mutter 51
   as not supporting `ext-data-control` or `wlr-data-control`): the shell reads and writes its toolkit
   clipboard. This works while Harbor's card has focus, which is the normal case when the user is
   talking to Harbor. Background access is not offered. The tool reports "Harbor can only use the
   clipboard while its card is open on this desktop".
2. **Wayland with `ext-data-control` or `wlr-data-control`** (Sway, Hyprland, niri, COSMIC, labwc,
   river, Wayfire through wlroots; KWin from Plasma 6.5, ext only): `wl-paste --no-newline [--type
   text/plain]` and `wl-copy --type text/plain`, text on stdin, never in argv, so a secret does not
   land in logs. Two limits. KWin dropped `wlr-data-control` in Plasma 6.5 and offers only
   `ext-data-control`; `wl-clipboard` added ext support after 2.2.0 (an openSUSE changelog entry,
   not the upstream notes), and the version that distros ship was not checked. Without a data-control
   protocol on the compositor, `wl-clipboard` falls back to opening a tiny transparent surface, which
   can flash and can hang if the compositor does not focus it. So the probe checks the compositor's
   globals for `ext_data_control_manager_v1` or `zwlr_data_control_manager_v1` and, if neither is
   there, uses route 1 instead of `wl-clipboard`. The same check decides `wl-paste --watch`.
3. **X11**: `xclip -selection clipboard` or `xsel -b`.

Text only; an image on the clipboard returns a typed unsupported. `clipboard_read` content stays
marked untrusted and is never sent to a cloud model on its own. `clipboard_write` stays confirm in
normal mode. Do not build clipboard monitoring (`wl-paste --watch` needs data-control).

### Screenshots

Call `org.freedesktop.portal.Screenshot.Screenshot(parent_window, {handle_token, interactive,
modal, target})` and read the file URI from `Request::Response`. Mapping: whole screen is
non-interactive (target 1 if `AvailableTargets` bit 1 is set); a window or region is
`interactive: true`, or target 2 or 4 on version 3 when the matching bit is set; active window is
target 8 if offered. The shell passes its `wayland:` or `x11:` parent handle; the service passes `''`.
Copy the returned file to the requested path, default `xdg-user-dir PICTURES`, then `DESKTOP`, then
home. If the interface is missing (Xfce, MATE, Cinnamon on X11 with only the GTK portal; plain
Sway without the wlr portal): `grim` (with `-g "$(slurp)"` for a region) on Wayland; `maim -s`,
`scrot -s` or `import` on X11. The failure message reads "Harbor asked the desktop for a screenshot;
if nothing appeared, allow it in the desktop's permission prompt".

### Settings

**Wi-Fi.** `org.freedesktop.NetworkManager` at `/org/freedesktop/NetworkManager`; set property
`WirelessEnabled` through `org.freedesktop.DBus.Properties`. Read `WirelessHardwareEnabled` first: if a
hardware switch is off, say so and do not claim success. Re-read after the write. Without
NetworkManager, `net.connman.iwd` `Device.Powered`, then `rfkill block|unblock wifi` if `/dev/rfkill`
is writable, else hide the setting. Turning it off stays always-confirm and warns that Harbor's own
cloud provider may go with it.

**Bluetooth.** `org.bluez` `/org/bluez/hci0` `org.bluez.Adapter1` property `Powered`; find adapters
with `ObjectManager.GetManagedObjects`; fall back to `bluetoothctl power on|off`.

**Dark mode.** Read: `org.freedesktop.portal.Settings.ReadOne('org.freedesktop.appearance',
'color-scheme')`, where 0 is no preference, 1 dark, 2 light. The portal has no write method. Write by
detected desktop, then read back through the portal:

| Desktop | Write |
|---|---|
| GNOME | `gsettings set org.gnome.desktop.interface color-scheme prefer-dark` or `prefer-light` (valid values: `default`, `prefer-dark`, `prefer-light`) |
| Budgie | Same key, unproven; hidden until checked |
| Pantheon | Not the GNOME key as far as could be found: elementary defines its own `prefers-color-scheme` setting. Hidden until checked |
| KDE Plasma | `plasma-apply-colorscheme BreezeDark` or `BreezeLight` |
| Xfce | `xfconf-query -c xsettings -p /Net/ThemeName` |
| COSMIC | theme mode in `cosmic-config` (`is_dark`); not built until the path is checked |
| Others | the `gsettings` key (the GTK portal serves Settings from it, so GTK and Flatpak apps follow) |

If the read-back did not change, report "applied to GTK apps only". Refuse rather than guess a theme
name on a custom theme.

**Do not disturb.** Detect the owner of `org.freedesktop.Notifications` (`GetServerInformation`
name), then:

| Server | Set | Read |
|---|---|---|
| GNOME Shell | `gsettings set org.gnome.desktop.notifications show-banners false` (true to end DND) | same key |
| dunst | `dunstctl set-paused true\|false` | `dunstctl is-paused` |
| swaync | `swaync-client -dn` (on) and `-df` (off); `-d` only toggles and is not used, because a set must not flip state. `-dn` and `-df` are listed in the README without an explanation, so which is which is unproven | `swaync-client -D` (`--get-dnd`) |
| mako | `makoctl mode -a do-not-disturb` only if the user's config defines that mode; otherwise report "needs config" | `makoctl mode` |
| KDE Plasma | Plasma's `notificationsInhibitedUntil`; exact external call unproven | hidden until proven |
| Xfce, Cinnamon | xfconf `do-not-disturb` key; Cinnamon `org.cinnamon.desktop.notifications` | unproven |
| COSMIC, MATE, unknown | none | none |

Hidden where the server is unknown. Harbor's own alarms use `urgency` critical so DND does not
silence them, and the settings page says so. The notification spec 1.3 has no inhibit method, so
`org.freedesktop.Notifications.Inhibit` is not used.

**Screen reader.** GNOME-family: `gsettings set org.gnome.desktop.a11y.applications
screen-reader-enabled true|false`. Elsewhere launch the `orca` desktop entry through `gio launch`
and stop it with `orca --quit`. Off stays confirm-always: turning it off for someone who needs it is
high impact.

**Power profile (later).** `net.hadess.PowerProfiles` `ActiveProfile` (`power-saver`, `balanced`).

### system_status

Sections that the machine lacks are omitted, not shown empty. Unknown stays unknown: `ChargeCycles`
of -1 and `TimeToEmpty` of 0 mean "not reported".

| Section | Source |
|---|---|
| overview: OS | `/etc/os-release` `PRETTY_NAME` |
| overview: memory | `/proc/meminfo` `MemAvailable`; pressure from `/proc/pressure/memory` (PSI), falling back to the `MemAvailable` ratio when PSI is off |
| overview: disk | `os.statvfs` on the XDG data mount, not just `/` (Btrfs subvolumes, image-based roots) |
| overview: load, uptime | `os.getloadavg`, `/proc/uptime`; the public-IP call is unchanged |
| battery | `org.freedesktop.UPower`: the display device for `Percentage`, `State` (1 charging, 2 discharging, 4 fully charged), `TimeToEmpty`, `TimeToFull`; the real battery devices (`EnumerateDevices`, `Type` 2) for `Capacity` (health), `EnergyFull`, `EnergyFullDesign`, `ChargeCycles`, `IsPresent`, because the UPower page does not say the composite display device carries the health fields; fallback `/sys/class/power_supply/BAT*` |
| network | NetworkManager `PrimaryConnection`, `ActiveConnections`, `Connectivity`, active access point SSID; fallback `ip -j addr`, `nmcli -t` |
| bluetooth | BlueZ `GetManagedObjects`: `Device1` `Connected`, `Name`, `Battery1` `Percentage` |
| sound | `wpctl get-volume @DEFAULT_AUDIO_SINK@` (fraction and `MUTED`), fallback `pactl get-sink-volume @DEFAULT_SINK@` |
| focus | the DND adapter above, or "unknown" |

### Volume, media, brightness, lock

These replace the `mac-controls` skill (`service/skills/bundled/mac-controls/`) with built-in tools in
category `system_write`, so there is no Apple-events key and no always-confirm skill category.

- **Volume.** `wpctl set-volume -l 1.0 @DEFAULT_AUDIO_SINK@ 0.4`; mute with `wpctl set-mute
  @DEFAULT_AUDIO_SINK@ 1|0|toggle`; fallback `pactl set-sink-volume|set-sink-mute @DEFAULT_SINK@`.
  The `-l 1.0` cap is the default; going above 100 percent is not offered.
- **Media.** Enumerate bus names `org.mpris.MediaPlayer2.*`; call `PlayPause`, `Pause`, `Next`,
  `Previous` on `org.mpris.MediaPlayer2.Player` of the player whose `PlaybackStatus` is `Playing`
  (or the one named); read `Metadata` for "what's playing". `CanControl` false is reported, not
  hidden. `playerctl` is a fallback. The sleep timer pauses every playing player.
- **Brightness (new).** `org.freedesktop.login1.Session.SetBrightness('backlight', <sysfs name>,
  <0..max_brightness>)` on `/org/freedesktop/login1/session/auto`, with `max_brightness` read from
  `/sys/class/backlight/<name>/`. Fallbacks: `brightnessctl`; `ddcutil` for external monitors only if
  installed and the user opts in (it does not support laptop panels). Drops below 5 percent confirm.
  It fails over SSH because it needs an active session on the seat.
- **Lock.** `org.freedesktop.login1.Manager.LockSession` on the current session id, then poll
  `Session.LockedHint` for up to 2 seconds. If it stays false, return `{requested: true, verified:
  false}` and say so. Never report "locked" without the hint. Alternates: `org.gnome.ScreenSaver.Lock`,
  `org.freedesktop.ScreenSaver.Lock`.
- **Suspend.** `Manager.CanSuspend` must return `yes` (not `challenge`, `inhibited`, `no`), then
  `Suspend(false)`. Confirm in every mode.

### Speech

`text_to_speech` calls the voice backend chosen in [voice-vision-screen](voice-vision-screen.md)
(Harbor voice, or System voice through speech-dispatcher). Saving to a file is separate: `espeak-ng
-w <file>.wav -v <voice> -s <wpm> --stdin`, because the default voice engines are not file encoders.
The policy's speech-target suffix check (`speech_output_path`) changes from `.aiff` to `.wav`, and its
default name `Speech.aiff` for a folder target changes with it. Text goes on stdin (`--stdin`), never
into a shell string or argv. The man page does not say whether `--` ends option parsing, so it is not
used. With no voice backend installed the tool is
hidden with "Install espeak-ng or speech-dispatcher". `espeak-ng` is GPL-3.0-or-later; run it as a
separate process and never link it.

### Timers and notifications

The timer scheduler (`tools/timers_alarms.py`) stays: 30-second wall-clock polling and persistence.
Three changes. The ring becomes a hub event `timer_fired` that the shell's notifier handles, with a
direct D-Bus `Notify` as the headless fallback. Sound is the `sound-name` hint
`alarm-clock-elapsed` when `GetCapabilities` includes `sound`, else `canberra-gtk-play -i
alarm-clock-elapsed`, `pw-play` or `paplay`. The sleep action pauses every playing MPRIS player. A
logind `PrepareForSleep(false)` listener checks immediately on wake and rings alarms missed by less
than five minutes; older misses are dropped, as today. Nothing is scheduled to wake the machine
(that needs root). If the service is stopped, no alarm fires; the setup page says so.

Notifier, one interface with three delivery modes:

- **`org.freedesktop.Notifications`** (spec 1.3), when unsandboxed. At start, `GetCapabilities`
  (`actions`, `body-markup`, `persistence`, `sound`). `Notify(app_name="Harbor", replaces_id,
  app_icon, summary, body, actions=["default","Open","useful","Useful","later","Not now",...],
  hints={"desktop-entry": id, "category": "x-harbor.nudge", "urgency": byte, "sound-name": ...},
  expire_timeout)`. Listen for `ActionInvoked(id, action_key)` and `NotificationClosed(id, reason)`
  (1 expired, 2 dismissed, 3 closed, 4 undefined). Action keys map to the existing feedback
  endpoints; `default` opens the right card through D-Bus activation of the shell.
- **`org.freedesktop.portal.Notification`** (v2), when sandboxed: `AddNotification(id, {title, body,
  priority, default-action, buttons[{label, action, purpose}], display-hint, category, sound})`.
  The portal has no `sound-name` hint.
- **In-card fallback**, when the server lacks `actions`: the same choices as buttons in the card and
  an actionless notification that opens the card on click.

`ActionInvoked` is not guaranteed by servers, and mako and dunst may hide actions behind a keybinding,
so every action also exists in the card. "Provisional quiet delivery" becomes a settings toggle. The
notification identity needs a matching `.desktop` file. See
[activity-power-notifications](activity-power-notifications.md) for the rest of the notification
policy.

### Code-block actions

`ScriptRunner.swift` becomes a shell module. Copy uses the toolkit clipboard. Run in terminal: write
`$XDG_RUNTIME_DIR/harbor/run-<uuid>.sh` (mode 0700 in a 0700 directory), with a header that shows the
command, a first line `rm -f "$0"`, then the script; start `xdg-terminal-exec --title='Harbor script'
--hold -- bash <file>` if present, else the terminal named by a desktop entry with category
`TerminalEmulator` using its own run flag, else `x-terminal-emulator`. The confirmation card stays.
The script directory is under the masked runtime directory, so sandboxed shell children cannot see
it. HTML preview: write a private temp file with the existing locked-down CSP and `gio open` it.
"Open in Pages" and the AppleScript interpreter label are dropped.

### Maps

`find_place` and `travel_time` keep Nominatim, Overpass and OSRM, with their usage policies applied:
an identifying `User-Agent` (`Harbor/<version> (<contact URL>)`), a global 1-request-per-second gate
(exists), caching by normalised query for days, no autocomplete, no bulk or systematic queries,
recurring script use under 4 requests a minute, and no personal data in queries. Place lookups stay
user-initiated; Harbor never feeds addresses scraped from mail or contacts into them. OSRM goes
through the FOSSGIS routing service (profiles car, bike, foot) with attribution. Base URLs become
settings so a user can point at their own server. Photon is an optional alternate geocoder, not a
default. `route_to_arrive` keeps returning `unavailable` for "verified arrival" and gives a
free-flow estimate with the user's buffer and the label "no traffic data". An adapter for a key the
user supplies (OpenRouteService, HERE, TomTom, Google Routes) is optional. Output links are `geo:lat,lon`
through `gio open` plus an `openstreetmap.org/directions` URL; Apple Maps links go away.

### Access-needed buttons

Keep the `contextvars` collector (`tools/access_needed.py`). New kinds: `portal_consent_denied`,
`flatpak_filesystem_permission`, `account_not_connected`, `service_not_running`, `backend_missing`,
`selinux_or_apparmor_denied`. Each has a `fix` object. Privacy pages open with `gio launch
org.gnome.Settings.desktop` (the desktop file id since GNOME 42; `gnome-control-center.desktop` only
on older releases) or the KDE settings module where known. For Flatpak the card shows the
exact `flatpak override --user --filesystem=<path> <id>` for the user to copy; Harbor never runs it.
For a missing backend the card shows the install command for this distro, chosen from `ID` and
`ID_LIKE` in `/etc/os-release` (`apt`, `dnf`, `pacman`, `zypper`). Install commands are data, not code,
because they drift per release. Harbor never launches `sudo`.

### Skill scripts instead of Shortcuts

`run_applescript` is removed with its `ALWAYS_CONFIRM_TOOLS` entry (`safety/policy.py`), its
`grants._NEVER_GRANTABLE` entry, the model-led aliases (`router/model_led.py`, `agent/loop.py`) and
`APPLE_EVENT_TARGETS` (`skills/sandbox.py`). User automation is a skill under
`~/.config/harbor/skills/<name>/SKILL.md` with per-tool `command:` blocks, run in the skill sandbox
as category `skill_tool` (always confirm). Two examples ship: toggle a systemd user service, rotate
screenshots. Dead references go: `run_shortcut`, `switch_app`, `place_call`, and `shortcuts` in
`_SHELL_EGRESS` and `_ACTING_APPS`.

## By desktop

Full: works as described. Partial: works with a limit, and the limit is named. No: hidden. Every
cell is one of the three. Where a mechanism is unproven, the cell shows the state that holds until it
is proven. The open questions are in [Not yet proven](#not-yet-proven).

| Feature | GNOME Wayland (stock) | KDE Plasma Wayland | COSMIC | wlroots (Sway, Hyprland, niri, labwc...) | X11 (Xfce, Cinnamon, MATE, i3) |
|---|---|---|---|---|---|
| Open app, file, URL | Full | Full | Full | Full; activation token for focus | Full |
| List running apps | No (hidden) | Full (KWin script) | Partial: list only; frontmost unproven; not built in v1 | Full (sway tree, hyprctl socket, niri IPC) | Full (EWMH) |
| Quit app | Step 1 or 3 only | Full | Step 1 or 3 only in v1 | Full (close request; app may refuse) | Full |
| `window_control` | No (hidden) | Full | No in v1 | Sway: all but minimise. Hyprland: full. niri: no minimise | Full |
| Clipboard | Partial: only while the card has focus | Partial: background access only on Plasma 6.5 or newer with a `wl-clipboard` that speaks `ext-data-control`; otherwise only while the card has focus | Full | Full | Full (`xclip`, `xsel`) |
| Screenshot | Full (portal) | Full | Full | Full (wlr portal or `grim`+`slurp`) | Partial: CLI tools unless a portal backend exists |
| Volume, mute, media | Full | Full | Full | Full | Full |
| Brightness (internal panel) | Full | Full | Full | Full | Full |
| Wi-Fi, Bluetooth | Full | Full | Full | Full with NetworkManager and BlueZ; else `rfkill` or `iwd`, or hidden | Full |
| Dark mode write | Full | Partial: Breeze schemes only, by `plasma-apply-colorscheme`; hidden if the tool is missing | No (hidden until the path is checked) | Partial: GTK and portal apps only | Partial |
| Do not disturb | Full | Hidden until the call is proven | Hidden | Full with dunst or swaync; mako needs config | Partial (Xfce, Cinnamon); none on MATE |
| Lock, suspend | Full | Full | Partial: suspend works; lock reports `verified: false` if the greeter does not set `LockedHint` | Partial: suspend works; lock reports `verified: false` unless `swayidle` or `hypridle` runs a locker that sets `LockedHint` | Full |
| Battery, status | Full | Full | Full | Full (sysfs fallback if no UPower) | Full |
| Notifications with actions | Full | Full | Partial: no Notification portal; actions only if the server advertises `actions`, else in the card | Partial: actions only if the daemon advertises `actions`, else in the card | Partial: same |
| File search | LocalSearch | Baloo if enabled | `plocate` or bounded walk | `plocate` or bounded walk | `plocate` or bounded walk |
| Shell and skill sandbox | Full; Ubuntu needs an AppArmor profile | Full | Full | Full | Full |
| Secret storage | GNOME Keyring | KWallet through its Secret Service bridge | Provider-dependent; encrypted file with a passphrase where no usable keyring exists | Provider-dependent | Provider-dependent |
| Maps, travel | Partial: no traffic | Partial | Partial | Partial | Partial |

### By distro

- **Sandbox.** Package `bubblewrap` on Debian, Ubuntu, Fedora, RHEL family, Arch and openSUSE
  (Recommends or optdepends, not a hard dependency). Ubuntu 24.04 and later restrict unprivileged
  user namespaces by AppArmor: capabilities inside the namespace are denied unless a profile grants
  `userns`. No package installs an AppArmor profile for `bwrap` or `harbor-jail` yet
  (`SHIP_APPARMOR_PROFILE = False` until the AppArmor review). On Ubuntu 26.04 the system's own profile
  let bubblewrap run on real hardware; on the ubuntu-24.04 CI runner it fails the probe. Where
  bubblewrap fails the probe, form B is used. Debian and RHEL-family kernels can disable user namespaces by sysctl;
  the probe checks. Landlock needs kernel 5.13 or newer with `landlock` in the LSM list.
- **Clipboard.** `wl-clipboard` on all four families, not preinstalled on minimal Ubuntu or
  Silverblue. `xclip` or `xsel` on X11.
- **Launch.** `gio` is in `libglib2.0-bin` (Debian, Ubuntu), `glib2` or `glib2-tools` (Fedora,
  openSUSE), `glib2` (Arch).
- **Search.** LocalSearch is `localsearch` on Fedora and Arch (renamed from `tracker-miners`);
  `plocate` is packaged on all four.
- **Audio.** `wpctl` ships with `wireplumber`; `pactl` with `pulseaudio-utils` (Debian, Ubuntu, Fedora,
  openSUSE) or `libpulse` (Arch), not with `pipewire-pulse`; `pw-play` with `pipewire-bin` or
  `pipewire-utils` (unproven per distro).
- **Speech file output.** `espeak-ng` on all four.
- **Images and documents.** The `pillow-heif` wheels for glibc x86-64 and aarch64 bundle their own
  libheif, so the bundled environment needs no system `libheif`; the system package (`libheif1` on
  Debian and Ubuntu, `libheif` on Fedora and Arch) matters only for a build from source. The licences
  of the libraries inside those wheels were not checked (see [Not yet proven](#not-yet-proven)).
  Fedora's main repository carries a reduced `ffmpeg-free`; full `ffmpeg` is in RPM Fusion, so it
  stays optional.
- **Screenshots.** `xdg-desktop-portal` plus the backend for the desktop (`-gnome`, `-kde`, `-cosmic`,
  `-wlr`); `grim` and `slurp` in all four repositories.
- **Image-based systems** (Silverblue, Kinoite, MicroOS, NixOS): the read-only shell tier cannot
  assume `/bin/ls`; paths are resolved at startup. Policy roots add `/nix`, `/ostree`, `/sysroot`.
- **Non-systemd systems** (Void, Alpine, Devuan; Alpine is already out of scope): `quit_app` step 3
  becomes SIGTERM to the main PID; elogind exposes the same login1 API.

### Packaging flavours

Native packages and the per-user release archive are the full tool set. A Flatpak edition, after v1 and never the primary format, would hide `run_shell`,
`window_control`, `list_running_apps`, `quit_app`, `toggle_setting`, skill tools and document reader
children, because bubblewrap cannot nest in the Flatpak sandbox, host processes are not visible, and
`flatpak-spawn --host` (needs `org.freedesktop.Flatpak`) defeats the sandbox. It keeps files through
portals, screenshots, notifications, OpenURI and OpenFile, the Email portal, and clipboard through the
toolkit. There is no Snap. See DESIGN section 9; that edition is later.

## Dropped

| Feature | Reason | What the user gets instead |
|---|---|---|
| `run_applescript`, Apple-events plumbing | Linux has no uniform scripting layer. A generic D-Bus call tool would be a confused-deputy gateway to the session bus (portals, `systemd --user`, screen lockers). | Typed built-in tools; user skill scripts. `gdbus`, `dbus-send`, `busctl`, `qdbus`, `systemd-run`, `flatpak-spawn` in shell text confirm like `osascript` did. |
| `toggle_setting airdrop` | No equivalent protocol. Quick Share, KDE Connect and LocalSend are separate apps with no common switch. | Nothing. |
| `toggle_setting firewall` and other root toggles | `ufw` and `firewalld` need polkit and root. Not suitable for an agent tool. | Harbor explains where to change it. |
| `toggle_setting auto_appearance` | No cross-desktop scheduled appearance switch. | Manual dark mode, optionally from a Harbor timer. |
| Shortcuts dependency (`Harbor DND On/Off`, `run_shortcut`) | No Linux analogue. | Per-server DND adapters; user skill scripts. |
| iMessage tools | Apple-only. | KDE Connect SMS or the phone gateway when paired; otherwise hidden. |
| Apple Mail, Notes, Contacts, Calendar, Reminders via AppleScript or EventKit | The apps do not exist. | Provider APIs, CalDAV, Harbor-local stores, a Markdown notes folder (the subsystem files above). |
| Safari history, Apple Maps links, MapKit ETA | Apple-only. | Firefox and Chromium-family history; `geo:` and OpenStreetMap links; free-flow OSRM with a no-traffic label. |
| Quarantine semantics of `save_email_attachment` | Linux has no consumer of the mark. | `user.xdg.origin.url` provenance where supported, the confirm card, type refusal, no exec bit. |
| Run in Pages, Open in Safari | Apple apps. | Open HTML in the default browser; copy; run in terminal. |
| Window control and quit-by-window on stock GNOME Wayland | Mutter gives ordinary clients no window API. | `window_control` hidden; `list_running_apps` answers from `/proc` and systemd scopes; quit by app action or SIGTERM. |
| Background clipboard on stock GNOME Wayland | Mutter 51 does not offer `ext-data-control`. | Clipboard while the card has focus. |
| Unsandboxed fallback for skill tools | A silent privilege hole. | Refusal with the package to install. |
| AIFF output from `say -o` | No AIFF encoder in the chosen engines. | WAV. |

## Changes to existing code

All paths are under `service/` unless noted. These are wrong or unsafe on Linux today; DESIGN section
10 lists the ones that are not specific to this subsystem.

| Where | Today on Linux | Fix |
|---|---|---|
| `skills/sandbox.py` `_probe()`, `refusal()` | `_probe()` returns `'missing'`, `refusal()` returns `''`, so skill tools run with the user's full rights | Linux probe via `harbor-jail`; `refusal()` non-empty when no backend passes |
| `safety/shell_sandbox.py` `usable()`, `contain()`, `build_profile()`, `explain()` | `usable()` is False, `contain()` returns `(argv, False)`: no write guard, no port deny | `harbor-jail` backend behind the same four functions |
| `documents.py` `_self_test()`, `_contained()` | No `sandbox-exec`, readers run unsandboxed for the whole process | Linux self-test with canaries; readers refused on failure |
| `safety/read_denials.py` | The readers' read-deny list, written as Seatbelt rules over `~/Library` folders | Not used on Linux: `harbor-jail` binds an allow-list, so no deny list is needed |
| `harbor_reset.py` `caller_is_parent_app` (line 467), `inference/local_peer.py` | Returns False, so `POST /mode` raise, `POST /permissions` allow and reset return 403 forever | `SO_PEERCRED` plus launch-frame identity plus app key |
| `attachment_save.py` `_set_quarantine` (line 460), `save()` (line 543) | Every save aborts with `_NO_MARK` | Result enum; abort only where a mark is required |
| `config/policy.yaml` | `full_access: true` as a fresh-install default | Linux file with "normal" mode; full access after the probe |
| `safety/policy.py`: `_NR_ROOTS` (line 2142), `_SHELL_DENY`, `_credential_roots` (1069), `_code_exec_roots` (1269), `_SHELL_EGRESS` (334), `_wrong_account_path`, `private_read_path_hit` | macOS-shaped; `/home`, `/boot`, `/proc`, `/sys`, `/dev` are not protected; `/home/<guess>` is not corrected | Tables in "Safety policy on Linux"; add `~/snap` and `~/.var/app` to the private-read rule |
| `safety/policy.py` `_TOGGLE_OFF_CUTS` (line 1026) | Names `firewall`, `airdrop` | Keep `wifi`, `bluetooth`, `voiceover`; drop the others |
| `safety/grants.py` `_NEVER_GRANTABLE`, `_RETIRED_INTO` | Name `run_applescript` and retired Mac tools | Remove `run_applescript`; leave the retired map, it is inert |
| `tools/builtin.py` `run_shell`; read-only tier | Fixed `/bin/pwd`, `/usr/bin/whoami`, `/bin/ls`... missing on NixOS and non-merged-usr Debian | Resolve with `shutil.which` at startup; self-test GNU flag sets so BusyBox or uutils variants are caught |
| `tools/builtin.py` `read_file`, `list_dir`, `_tcc_message` (line 81) | Error text sends the user to "Full Disk Access" | `_permission_message` |
| `tools/files_tools.py` `find_files`, `_USER_PLACES` | `mdfind` only; folder names fixed | Backend chain; XDG lookups |
| `file_organization.py` `atomic_move_no_replace` | Fails on filesystems without `RENAME_NOREPLACE` | `link` then `unlink` fallback or clear refusal |
| `tools/apps.py`, `safety/policy.py` `app_open_hit` | `open -a`; Mac app names and terminals | Desktop Entry resolver; Linux terminals and acting apps |
| `tools/window_tools.py` | `osascript` only | `WindowBackend` per session; hidden when absent |
| `tools/system_control.py` clipboard and status | `pbpaste`, `ioreg`, `sw_vers`... | Backends above |
| `tools/system_extras.py`, `system_extras2.py` | `screencapture`, `networksetup`, `defaults`, `pmset`, `socketfilterfw`, `~/Library/DoNotDisturb` | Portal, D-Bus and per-desktop adapters; remove the unadvertised `pmset`, `socketfilterfw`, `com.apple.Bluetooth` paths |
| `tools/timers_alarms.py` `_notify` (line 107), `_pause_media` (line 367) | `osascript` notification and media pause | `timer_fired` hub event; D-Bus fallback; `PrepareForSleep` listener |
| `tools/speech_tools.py` | `say` raises `FileNotFoundError` | Voice backend; WAV save; hidden if none |
| `tools/automation_tools.py` | `run_applescript` | Delete |
| `skills/bundled/mac-controls/` (`SKILL.md`, `controls.sh`) | `osascript`, `ioreg`, `plutil` | Delete; built-in tools |
| `skills/contracts.py` `_USER_FOLDERS`, `skills/bundled/file-tidy` | `Movies`, fixed names | XDG names |
| `tools/access_needed.py` | Mac kinds and "System Settings" text | Linux kinds |
| `tools/maps_travel.py` | Apple Maps deep link in output | `geo:` and OSM link; policy-compliant client |
| `tools/web_tools.py` | `User-Agent` says "local macOS assistant" | `Harbor/<version> (Linux; <contact URL>)`; add the `tzdata` package to the bundled environment so `zoneinfo` works in minimal containers |
| `tools/registry.py`, `tools/retrieval_pins.py`, `short_descriptions.py`, router aliases | Tool text says "macOS clipboard", "Apple Reminders", "Spotlight". Changing it shifts BM25 and embedding retrieval. | Keep `retrieval_description` pinned; add Linux wording as new text per platform; re-run the routing evals and the model bench (DESIGN section 7) |
| `agent/loop.py`, `agent/model_led.py`, `router/*` | Dead `run_shortcut`, `switch_app`, `place_call` references | Remove in the Linux profile |
| `mail_memory/runner.py`, `mail_memory/dates.py` | `pmset -g batt`, `defaults read -g AppleLocale` | Out of this subsystem; owned by the power and mail files |
| `app/Sources/HarborApp/ScriptRunner.swift`, `MarkdownView.swift` | Mac-only | Ported to the shell; Swift files unchanged |

`docs/HARBOR_TOOL_ACTIVATION_INVENTORY.json` is stale (dated 2026-08-30, 171 entries). Do not
generate the Linux tool matrix from it. Generate it from the live `REGISTRY` at import time, which
also counts the aliased memory tools and the three attachment tools whose names come from constants.

## Tests

Layers are those in DESIGN section 12.

| Layer | What proves this subsystem |
|---|---|
| 1. Shared logic vectors | Only the code-block HTML policy has a Swift twin: `tests/test_script_runner_html_policy.py` and the Swift check feed shared vectors. Nothing else here is Swift logic. |
| 2. Service suite on Linux | Each existing test is classified once in the manifest. Likely candidates to port rather than skip: `test_destructive_shell.py`, `test_outbound_shell_gate.py`, `test_policy_*`, `test_rc2_policy_*`, `test_harbor_reset.py`, `test_attachment_save.py`, `test_rc3_timers.py`, `test_sandbox_wire.py`, `test_sandbox_world.py`, `test_audit_document_child_sandbox.py`, `test_backend_identity_and_sandbox_isolation.py`. New: a table-driven test that every root in the Linux profile is denied for `fs_write` and `fs_delete` (a missing root fails open); a test that no tool without a backend is routable; a test that `refusal()` is non-empty when no backend passes. |
| 3. Fakes | `python-dbusmock` for login1 (`LockSession`, `LockedHint`, `PrepareForSleep`), UPower, NetworkManager, BlueZ, the notification server (`Notify`, `ActionInvoked`, capability lists with and without `actions`), the portals (Screenshot targets, Settings `color-scheme`, OpenURI, Trash) and an MPRIS player. These check the call shapes in "How", including that a hardware-killed Wi-Fi is reported as not changed and that lock without `LockedHint` returns `verified: false`. |
| 4. Shell under real compositors, headless | Window backend list, focus and close against `sway` headless (`GET_TREE`), Xvfb with a window manager (EWMH), and KWin's virtual backend (KWin script round trip). Clipboard and screenshot tools under the same sessions. A nested GNOME Shell session proves `window_control` is hidden there and `list_running_apps` still answers. |
| 5. Distro matrix | In each distro container: `harbor doctor` reports the sandbox backend that passed; the Ubuntu 24.04 container proves the AppArmor profile lets `bwrap` work and that without it form B engages; an `organize_files` run on tmpfs and on a FAT image proves the `RENAME_NOREPLACE` fallback. |
| 6. Engine | Not used here. |
| 7. Real hardware | The open list below: Landlock ABI per distro kernel, KWin script round trip on Plasma 6, COSMIC toplevel access, DND on Plasma, lock verification under `swaylock` and `hyprlock`, notification actions on mako, dunst and `cosmic-notifications`. |

Sandbox self-test canaries (planted file under the never-read list, loopback listener, Harbor socket
path, write outside scopes) run in layers 2 and 5, and again on the user's machine at first use. A
failed canary must make `harbor doctor` report the backend as unusable, not as degraded.

## Not yet proven

Needs a real machine:

- Ubuntu 24.04 and later: the exact AppArmor profile that lets `bwrap` and `harbor-jail` use user
  namespaces. The release notes confirm the restriction but do not name `bwrap`. A bug report says
  Ubuntu has a `bwrap-userns-restrict` profile that is shipped with the apparmor package from 25.04
  and has to be copied from the extra-profiles directory and loaded by hand on 24.04. That is one
  report, not Ubuntu documentation; the package's own file list was not read. The `.deb` profile for
  `harbor-jail` must not assume the distro one is loaded or absent.
- Form B as a whole (Landlock plus the `AF_UNIX`-refusing seccomp filter): new and unproven; its exit
  test is an M6 exit test, with the session-bus, keyring-socket and Harbor-socket canaries.
- Landlock availability and ABI number on real kernels: Ubuntu 24.04, Debian 13, Fedora, openSUSE
  Leap and Tumbleweed, RHEL 9 and 10 derivatives. Whether Landlock calls pass Flatpak and Snap
  seccomp filters.
- Whether the profile masks everything it should. The mask list (`$XDG_RUNTIME_DIR`, `/run/dbus`,
  `/tmp/.X11-unix`) needs the canary test on real sessions; `--tmpfs` makes a directory, so masking
  individual socket files such as the session bus path is not how it is done here (a single file is
  masked with `--ro-bind /dev/null <path>`), and any socket outside those directories (for example a
  Wayland or PipeWire socket in a non-standard place) would still be reachable. The abstract X11
  socket is reachable whenever the network namespace is shared (see "run_shell profile"); whether
  masking `$XAUTHORITY` is enough on a real X11 session is unproven. So is hiding the browser
  extension's pairing secret from the child, and whether `--bind / /` carries every submount (such as
  a separate `/home`) with the later `--ro-bind` overmounts in place; bubblewrap's README does not say
  whether its bind mounts are recursive.
- KWin scripting on Plasma 6 Wayland: the `loadScript`, `run`, `callDBus` round trip. The KWin API
  page documents `workspace.stackingOrder` and not `workspace.windowList()`, but a KDE bug report and
  a forum thread say `windowList()` is the working call on Plasma 6 (search snippets, not the API
  page). The window script reads the list through `windowList()` where it exists and `stackingOrder`
  otherwise. The Plasma 6.7 and 6.8 changes were not verifiable.
- COSMIC: whether a third-party client may use `zcosmic_toplevel_manager_v1`; whether
  `cosmic-notifications` supports actions and a DND toggle; where dark mode is stored.
- Hyprland dispatcher names and JSON field names, and the output of `niri msg --json windows`. Only
  the stable-JSON statement and `FocusedWindow` were confirmed.
- GNOME: whether GNOME 50 and later still ship an X11 session. Per-release breakage of any future
  Harbor extension API across GNOME 49, 50 and 51.
- KDE Do Not Disturb: the exact external call that sets `notificationsInhibitedUntil`, and whether
  Plasma 6 implements `org.freedesktop.Notifications.Inhibit`.
- Which `wl-clipboard` release first speaks `ext-data-control` (a changelog line puts it after 2.2.0)
  and which release each supported distro ships. KWin does not offer `wlr-data-control` (the protocol
  table lists it as unsupported, and a KDE thread says it was dropped in Plasma 6.5); it offers
  `ext-data-control` only. The first KWin release with `ext-data-control` was not found.
- Moving the engine endpoints off loopback TCP, so a child that shares the network cannot reach them
  (an inference-engine decision; DESIGN section 3 already specifies Unix sockets).
- Portal behaviour for an unsandboxed host app: whether `xdg-desktop-portal` needs Harbor registered
  as an app (a `.desktop` file, a host registry), and whether Screenshot and Notification prompt on
  every call or once. Whether GNOME prompts on a non-interactive screenshot.
- Mako, dunst and swaync action support in practice, and whether to recommend a notification daemon
  for wlroots setups.
- `swaync-client -dn` and `-df`: the README lists them without saying which is on and which is off.
- Where Budgie and Pantheon keep the dark-style setting. Pantheon appears to use its own
  `prefers-color-scheme` key rather than the GNOME one; not confirmed.
- The licences of the libraries bundled inside the `pillow-heif` wheels (the PyPI page names only
  BSD-3-Clause for `pillow-heif` itself). A GPL library inside a bundled wheel would matter for a
  public release.
- Whether `xdg-terminal-exec` is packaged on the supported distros. Its README documents `--title=` and
  `--hold`, and says `--` is only advised for terminals whose entry has an empty exec argument.
- `LocalSearch` 3: the exact D-Bus method and SPARQL needed without the CLI; whether Baloo's CLI on
  Plasma 6 is `baloosearch` or `baloosearch6`.
- Speech-dispatcher flag compatibility; PSI availability on distro kernels.
- Gmail restricted-scope verification for `gmail.modify` on a public build, against a user-supplied
  OAuth client (the mail file owns this). OpenRouteService free-plan limits.

Claims whose only evidence was memory or a search snippet. They are used above as plans, not facts:

- Memory: `bwrap --bind / / ` followed by `--ro-bind` overmounts win in order; Landlock syscall
  numbers 444 to 446 are the same on x86-64 and aarch64; `SO_PEERCRED` semantics (standard
  `unix(7)`, not re-fetched); the portal host-app registration question; Baloo CLI names and
  indexing defaults; the `recently-used.xbel` location and format (the spec page was not confirmed);
  BlueZ `Adapter1.Powered`; `plasma-apply-colorscheme`, xfconf `Net/ThemeName`, and the COSMIC theme
  mode path; `power-profiles-daemon` bus name; `orca --quit`; which lockers set `LockedHint`;
  `spd-say` flags; per-terminal run flags and the Debian `x-terminal-emulator` alternative; mako and
  dunst action behaviour; Firefox and Chromium profile paths including Snap and Flatpak; Secret
  Service spec details; package names for `gio` per distro; that `plocate` is the default locate
  on recent Debian and Ubuntu; that PipeWire and WirePlumber are the default audio stack on the
  listed releases; that `GApplication` apps often export `app.quit`; that the NetworkManager
  `enable-disable-wifi` polkit action is allowed for local sessions; the Snap classic store
  approval rule; the NixOS and image-based root names; Xfce and Cinnamon DND keys; the contents of
  `file_organization` and `timers_alarms.py` as they were summarised (read them again when
  editing). `documents.py`, `shell_sandbox.py`, `skills/sandbox.py`, `attachment_save.py`,
  `harbor_reset.py` and the `policy.py` tables named above were read against `afe1e35`.
- Search snippet: the Mutter issue that tracks a data-control request is still open
  (`gitlab.gnome.org/GNOME/mutter/-/issues/524`); the KDE forum thread on running a KWin script
  from the command line.
- Not verified at all: that GNOME Shell extension review accepts a window-control D-Bus API.

## Sources

Confirmed by fetching the page.

- Bubblewrap, `--new-session`, sockets as an escalation path, `xdg-dbus-proxy`:
  https://github.com/containers/bubblewrap
- Landlock ABI list (TCP rules ABI 4, scopes ABI 6, `RESOLVE_UNIX` ABI 9, UDP ABI 10), deny-by-default
  model, detection:
  https://docs.kernel.org/userspace-api/landlock.html
- Ubuntu 24.04 user-namespace restriction by AppArmor:
  https://discourse.ubuntu.com/t/ubuntu-24-04-lts-noble-numbat-release-notes/39890
- `flatpak-spawn --host` and `--sandbox`: https://man.archlinux.org/man/flatpak-spawn.1
- Flatpak sandbox permissions and defaults: https://docs.flatpak.org/en/latest/sandbox-permissions.html
- Screenshot portal: https://flatpak.github.io/xdg-desktop-portal/docs/doc-org.freedesktop.portal.Screenshot.html
- OpenURI portal: https://flatpak.github.io/xdg-desktop-portal/docs/doc-org.freedesktop.portal.OpenURI.html
- Settings portal: https://flatpak.github.io/xdg-desktop-portal/docs/doc-org.freedesktop.portal.Settings.html
- Notification portal: https://flatpak.github.io/xdg-desktop-portal/docs/doc-org.freedesktop.portal.Notification.html
- Email portal: https://flatpak.github.io/xdg-desktop-portal/docs/doc-org.freedesktop.portal.Email.html
- Trash portal: https://flatpak.github.io/xdg-desktop-portal/docs/doc-org.freedesktop.portal.Trash.html
- Clipboard portal: https://flatpak.github.io/xdg-desktop-portal/docs/doc-org.freedesktop.portal.Clipboard.html
- COSMIC portal backend interfaces:
  https://raw.githubusercontent.com/pop-os/xdg-desktop-portal-cosmic/master/data/cosmic.portal
- wlr portal backend interfaces:
  https://raw.githubusercontent.com/emersion/xdg-desktop-portal-wlr/master/wlr.portal
- GNOME Shell D-Bus restrictions (`Eval`, `FocusApp`, ScreenSaver):
  https://raw.githubusercontent.com/GNOME/gnome-shell/main/js/ui/shellDBus.js
- GNOME Shell Introspect allow-list:
  https://raw.githubusercontent.com/GNOME/gnome-shell/main/js/misc/introspect.js
- GNOME maintainers on window lists: https://discourse.gnome.org/t/unable-to-call-the-remote-getwindows-gnome-method-via-dbus/21201
- Window-calls GNOME extension API: https://github.com/ickyicky/window-calls
- GNOME 51 release: https://release.gnome.org/51/
- Wayland protocol support tables:
  https://wayland.app/protocols/ext-data-control-v1,
  https://wayland.app/protocols/wlr-data-control-unstable-v1,
  https://wayland.app/protocols/ext-foreign-toplevel-list-v1,
  https://wayland.app/protocols/wlr-foreign-toplevel-management-unstable-v1,
  https://wayland.app/protocols/cosmic-toplevel-management-unstable-v1
- Sway commands and IPC: https://man.archlinux.org/man/sway.5, https://man.archlinux.org/man/sway-ipc.7
- niri IPC: https://niri-wm.github.io/niri/IPC.html
- Hyprland IPC: https://wiki.hypr.land/IPC/
- KWin scripting API: https://develop.kde.org/docs/plasma/kwin/api/
- kdotool (KWin script per call): https://github.com/jinliu/kdotool
- `wl-clipboard` (the surface fallback without data-control, `--type`, `--no-newline`):
  https://man.archlinux.org/man/wl-clipboard.1
- `gio`: https://man.archlinux.org/man/gio.1
- Desktop Entry specification: http://specifications.freedesktop.org/desktop-entry/latest/
- systemd desktop environment conventions (app scopes): https://systemd.io/DESKTOP_ENVIRONMENTS/
- logind D-Bus API (`LockSession`, `LockedHint`, `PrepareForSleep`, `Suspend`, `SetBrightness`):
  https://www.freedesktop.org/software/systemd/man/latest/org.freedesktop.login1.html
- NetworkManager D-Bus API: https://networkmanager.dev/docs/api/latest/gdbus-org.freedesktop.NetworkManager.html
- UPower device properties: https://upower.freedesktop.org/docs/Device.html
- `wpctl`: https://man.archlinux.org/man/wpctl.1
- MPRIS: https://specifications.freedesktop.org/mpris/latest/
- Notification specification 1.3: http://specifications.freedesktop.org/notification/latest/protocol.html
- Sound naming specification: http://specifications.freedesktop.org/sound-naming/latest/
- `brightnessctl`: https://github.com/Hummer12007/brightnessctl
- `ddcutil`: https://www.ddcutil.com/
- GNOME gsettings schemas (`color-scheme`, `show-banners`, `screen-reader-enabled`):
  https://raw.githubusercontent.com/GNOME/gsettings-desktop-schemas/master/schemas/org.gnome.desktop.interface.gschema.xml.in,
  https://raw.githubusercontent.com/GNOME/gsettings-desktop-schemas/master/schemas/org.gnome.desktop.notifications.gschema.xml.in,
  https://raw.githubusercontent.com/GNOME/gsettings-desktop-schemas/master/schemas/org.gnome.desktop.a11y.applications.gschema.xml.in
- `dunstctl`: https://dunst-project.org/documentation/dunstctl/
- `makoctl`: https://man.archlinux.org/man/makoctl.1
- SwayNotificationCenter: https://github.com/ErikReider/SwayNotificationCenter
- Plasma notification manager settings:
  https://raw.githubusercontent.com/KDE/plasma-workspace/master/libnotificationmanager/settings.h
- LocalSearch: https://gnome.pages.gitlab.gnome.org/localsearch/
- `plocate`: https://plocate.sesse.net/
- Common extended attributes (`user.xdg.origin.url`): https://wiki.freedesktop.org/CommonExtendedAttributes/
- Trash specification: https://specifications.freedesktop.org/trash/latest/
- `espeak-ng`: https://man.archlinux.org/man/espeak-ng.1
- `xdg-terminal-exec`: https://github.com/Vladimir-csp/xdg-terminal-exec
- KDE Connect SMS plugin: https://raw.githubusercontent.com/KDE/kdeconnect-kde/master/plugins/sms/smsplugin.h
- Gmail scopes: https://developers.google.com/gmail/api/auth/scopes
- Nominatim usage policy: https://operations.osmfoundation.org/policies/nominatim/
- FOSSGIS OSRM service: https://routing.openstreetmap.de/about.html
- OSRM demo server policy: https://github.com/Project-OSRM/osrm-backend/wiki/Api-usage-policy
- Photon: https://github.com/komoot/photon
- Valhalla route API: https://valhalla.github.io/valhalla/api/route/api-reference/
