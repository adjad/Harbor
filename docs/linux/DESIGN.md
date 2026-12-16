# Harbor for Linux: design

Status: history. This is the design as proposed before the build, written against `main` at
`afe1e35` (Harbor 0.1.8) and re-checked against `1b8499a` (Harbor 0.1.10). The build started on
2026-12-11 and [BUILD_PLAN.md](BUILD_PLAN.md) rules where the two differ. Where this page is known
to be wrong, it says so in a note marked **As built**:

- Harbor has run on Linux: CI runs the suite and builds the package on every change, and installs
  that package and gets a first answer in containers of six distribution images. The first report
  from a real machine (Ubuntu 26.04, GNOME 50) is in GitHub issues 165, 166, 168, 169 and 172.
  Section 12 is still the plan for proving each claim; what runs today is in
  [build-packaging-lifecycle.md](subsystems/build-packaging-lifecycle.md), under "As built".
- `harbor-jail` is standard-library Python (`linux/jail/harbor_jail.py`, with the rules in
  `service/linux/sandbox.py`), not a static C or Rust helper.
- No package carries an AppArmor profile (`SHIP_APPARMOR_PROFILE = False` in
  `linux/packaging/build_packages.py`) until the profile has had its own review.
- A computer with about 7 GB of memory or more and no usable GPU runs Gemma 4 E2B on the CPU
  (`service/engine/linux/choose.py`); the "8 GB: cloud provider" rows below are the old plan.
- The subsystem files repeat some of these; where they do, they are history on that point too.

This page is the whole design. The eleven files under [subsystems/](subsystems/) carry the
per-feature detail (every tool, endpoint and Swift file, with the Linux mechanism chosen for it).

## 1. What this build is

Harbor on Linux is the same assistant: Ask, Brief, Day, Meet, Study and Ideate in one card, the
same Python service, the same safety rules, local-first. Three things change.

- **The surface.** Linux has no notch (the owner's decision, 2026-12-12). Nothing is drawn at rest
  and nothing waits at the top of the screen: no edge push, hot corner or strip. Harbor opens only
  when the person asks, with the hotkey, the `harbor` command (or `harbor ctl toggle`), or a click
  on its icon in the dock, app grid, panel or tray. The card is a plain floating card at the very
  top middle of the screen in use, right against the top bar, or the screen's top edge where there
  is no bar. A status icon carries status. The notch and floating-capsule styles are not ported.
- **The apps behind it.** Apple Mail, Messages, Calendar, Reminders, Notes, Contacts, Safari and
  Keychain do not exist. Each is replaced by an account provider Harbor talks to directly, a
  freedesktop service, or a file format (section 6).
- **The engine.** oMLX is Apple-silicon only. Linux runs `llama-server` from llama.cpp through
  Vulkan on NVIDIA, AMD and Intel GPUs, with CPU as the floor and cloud providers as the fallback
  (section 7).

### Targets

| | Supported in v1 | Notes |
|---|---|---|
| CPU | Any 64-bit Intel or AMD CPU (x86-64) | The engine loads on any of them. Local models want AVX2 (see below). 32-bit is out. |
| GPU | NVIDIA, AMD and Intel, discrete or integrated | One Vulkan engine for all three; optional CUDA pack for NVIDIA. Where each card lands is in section 7. |
| aarch64 | Built and tested in CI, second tier | Same tree; shipped once the x86-64 build is stable. |
| Distros, native packages | Ubuntu 24.04+, Debian 13+, Fedora (current and previous), RHEL/Alma/Rocky 10, openSUSE Tumbleweed and Leap 16, Arch and Manjaro, Mint 22+, Pop!_OS 24.04+ | glibc only; musl systems are out. Five of these need Harbor's own gtk4-layer-shell (below). |
| Older LTS (Ubuntu 22.04, Debian 12, RHEL 9) | Service, CLI and cloud mode only. No card in v1. | Reasons below. |
| Desktops | GNOME 46+ (Wayland), KDE Plasma (Wayland and X11), COSMIC, Sway, Hyprland, niri, labwc, river, Wayfire, Xfce, Cinnamon, MATE, i3 | Every one has a working way to open Harbor. How close each gets to the notchless design is in section 4. |

CPU: the engine carries one plugin per instruction-set level, so any x86-64 CPU loads it. A local
model is expected to be usable only with AVX2 and FMA (Intel Core from Haswell, 2013; AMD from
Excavator, 2015); many Intel Pentium, Celeron and Atom chips made before 2021 lack AVX2. Without
it Harbor recommends a cloud provider and still lets the person run locally. No CPU speed has
been measured yet.

gtk4-layer-shell is not packaged on Ubuntu 24.04, Linux Mint 22, Pop!_OS 24.04, RHEL-family 10
or openSUSE Leap 16. Harbor ships its own build of the library and its typelib and uses it there;
elsewhere it uses the distro's copy (section 9). The bundled copy across GTK 4 versions is
unproven.

Older LTS: none packages gtk4-layer-shell, and Ubuntu 22.04 and Debian 12 ship libadwaita 1.1 and
1.2, below the 1.4 the shell needs. RHEL 9's GTK is not the problem; RHEL 9 is simply untested.
The Flatpak that would cover all three comes after v1. No local engine is promised on them.

### Not in v1

The Air node, the mini node as a managed feature, the Safari extension, the local reranker, drafts
in the person's own writing style, iMessage in any form, Signal, Microsoft To Do, Study's "Find
materials" course walk, the headless mode, and the Flatpak. Sections 3, 6 and 9 say what replaces each or why it waits.

## 2. What carries over

Measured on `1b8499a`:

- **Python service: almost all of it.** 421 files, about 203,000 lines. About 50 files depend on
  something only macOS has: commands (`osascript`, `pmset`, `security`, `sandbox-exec`, `sysctl`,
  `ioreg`, `lsof`, `say`, `mdfind`), `libproc`, `~/Library` paths, or macOS-only `fcntl` and xattr
  calls. The agent loop, tools registry, memory, proactive Brief and Day logic, research, search,
  safety policy and the service's 285 HTTP routes (plus 10 in the phone gateway) are plain Python.
- **Swift app: the design, not the code.** About 98,000 lines. About 80,500 (82%) are in files
  that import SwiftUI, AppKit or another Apple framework. About 17,700 lines are in Foundation-only
  files. These are ported to Python and pinned to the Swift originals by test vectors exported
  from the existing Swift checks (section 12), each in the milestone that first needs it. M1: the
  service client (`HarborClient.swift`). M2: the surface types (`PanelKeyPolicy`,
  `OverlayTransition`, the reveal springs), plus `SurfaceLayout`, which sits in
  `DisplayGeometry.swift`, an AppKit file, and are extracted first; about 600 lines. M4: the Brief
  and Day client logic (`NotchDay.swift`, `BriefSummary.swift`, `ProactiveModels.swift`,
  `KnowYouFlow.swift`, about 5,900 lines), with vectors from `NotchDayChecks`,
  `BriefSummaryChecks`, `ProactiveChecks`, `TodayPlanChecks` and `KnowYouChecks`. M6: Study
  (`Study.swift`, `StudyChecks`).
- **The HTTP contract between UI and service.** The Swift app is already a client of
  `127.0.0.1:8765` over JSON and server-sent events. The Linux shell is a second client of the
  same contract, over a Unix socket.
- **A cloud-only precedent.** The Intel Mac build already runs with no local engine, on
  OpenRouter or the Gemini API. Linux's first milestone is that mode.

The Swift app is more than a view, and this is the main cost of the port. On macOS it is the only
process that may read Mail, Messages, Calendar, Reminders, Contacts and Notes, and the service
asks it to act through the hub event stream (`/assistant/events`, claim and ack). Service paths in
about eleven files refuse or stall when no app is subscribed: the outbox returns
`Harbor app is not connected`, mail memory's bridge raises, the proactive cycle will not tick, and
Text me holds every queued text until it expires. On Linux those capabilities move into the
service itself.

## 3. Architecture

```mermaid
flowchart LR
  subgraph session[User session]
    ext[GNOME Shell extension<br/>GNOME only, optional]
    shell[harbor-shell<br/>GTK 4 + Python<br/>card, tray, hotkey,<br/>notifications, portals, clipboard]
    cli[harbor ctl]
  end
  subgraph svc[harbor-service  Python, bundled interpreter]
    api[FastAPI app<br/>agent loop, tools, memory,<br/>Brief / Day / proactive]
    plat[service/platform/linux<br/>providers, signals, secrets,<br/>sandbox, hardware]
  end
  eng[llama-server<br/>one process per loaded model]
  jail[harbor-jail<br/>bubblewrap, or Landlock + seccomp]
  wl[harbor-wl-helper<br/>idle, frontmost app]
  bx[Browser extension<br/>Chromium + Firefox]
  ext -- session D-Bus --- shell
  cli -- session D-Bus --> shell
  shell -- Unix socket, SO_PEERCRED,<br/>HTTP + SSE --> api
  api --- plat
  plat -- Unix socket --> eng
  plat -- spawn --> jail
  plat -- spawn --> wl
  bx -- 127.0.0.1 once paired,<br/>HMAC frames --> api
  gw[Phone gateway<br/>Tailscale] -- own Unix socket once paired,<br/>SO_PEERCRED, gateway key --> api
  plat -- HTTPS --> cloud[(Gmail, Graph, CalDAV,<br/>IMAP, cloud models)]
  plat -- session and system D-Bus --> dbus[(Secret Service, logind, UPower,<br/>NetworkManager, KDE Connect, portals)]
```

### Processes

| Process | Language and runtime | Owns |
|---|---|---|
| `harbor-shell` | Python on the distro's `python3` with PyGObject, pycairo, GTK 4, libadwaita 1.4+ and gtk4-layer-shell. Standard library, `gi` and pycairo only. | The card and every tab, the status icon, the hotkey, desktop notifications, what only a GUI client may do (clipboard on GNOME, portal dialogs, AT-SPI reading, microphone capture), and the life of the service. |
| `harbor-service` | The existing service on a bundled, relocatable CPython (python-build-standalone) with a hash-locked environment. | Everything else: agent loop, tools, memory, providers, proactive cycle, engine management, sandboxing. |
| `llama-server` | Pinned llama.cpp build shipped in the tree. | One loaded model per process. Loading is spawning; unloading is terminating. |
| `harbor-jail` | Small static C or Rust helper. **As built:** standard-library Python, `linux/jail/harbor_jail.py`. | Applies one of two sandbox forms (section 8) and then `execve`s the shell command, skill tool or document reader. |
| `harbor-wl-helper` | Small native Wayland client (Rust proposed). | Idle time, frontmost app and idle inhibit on Wayland compositors other than GNOME. Spawned by the service. |
| EDS helper | System `python3` with `gi`. | Evolution Data Server calendars, tasks and address books, only when the person turns that source on. |
| GNOME extension | Plain JavaScript (GJS), GNOME 46 and newer. | Card placement, panel status button, hotkey where GNOME has no portal; later a window list (M6). |
| `harbor ctl` | Tiny CLI. | `harbor ctl ask\|voice\|look\|search\|toggle\|quit` over the session bus, so any compositor keybinding can open Harbor. |

Two interpreters is deliberate. PyGObject has to match the distro's GTK, so the shell runs on the
system Python; the service keeps its own pinned Python so its 200,000 lines never meet a distro
library. The shell imports only the standard library, `gi` and pycairo (for the input region);
the service never imports `gi`.

### Why the OS integration lives in the service

On macOS, per-app privacy permissions force Apple-app access into the signed app. Linux has no
such rule, so every provider (mail, calendar, tasks, contacts, notes, messages) runs inside the
service as plain Python. This removes the hub round trip for sends and calendar writes, lets the
proactive cycle run without a GUI subscriber, and leaves the shell a thin view. The hub keeps its
role for the things that are truly per-session or need `gi`: showing a notification, the clipboard
on GNOME, a portal dialog, opening a link, reading another app's window through AT-SPI.

### Transport and trust

- **Shell to service: a Unix socket** at `$XDG_RUNTIME_DIR/harbor/backend.sock`, in a 0700
  directory the shell creates, bound under umask 077. The shell binds and listens, then hands the
  listening descriptor to the service it spawns, so no other process can get in front. uvicorn
  gives the app no socket on a Unix connection, so `SO_PEERCRED` is read in a small subclass of
  uvicorn's HTTP protocol class, and the shell starts the service from a Python entry point with
  `uvicorn.Config(fd=..., http=<subclass>)`. Over the socket the shell sends
  `Host: 127.0.0.1:8765`, because the service's loopback Host check requires one.
- **What identifies the shell.** The uid check adds nothing beyond the 0700 directory. What
  separates the shell from other programs of the same user is its pid, start time and boot id
  compared with the launch frame, plus the per-launch app key. The service makes itself
  non-dumpable so they cannot ptrace it. Same-user code can still read the keyring (section 8).
- **The launch frame.** The app key and the stdin pipe stay. The frame becomes version 2 and
  carries the shell's pid, start time and boot id: today's parser rejects unknown fields, and its
  `pid` is the service's own. The shell also sets `HARBOR_CREDENTIAL_GENERATION` and
  `HARBOR_LAUNCH_NONCE`, as the Mac app does.
- **`127.0.0.1:8765` is off by default**, behind a developer setting, and only that setting
  opens it. It is a second socket in the same process, with no owner check.
- **Phone gateway to service: a Unix socket of its own** (`service/linux/phone_socket.py`), open
  only while a phone is paired. It is at `$XDG_RUNTIME_DIR/harbor-phone/phone.sock` when that
  folder is private and the person's, otherwise under `$XDG_STATE_HOME/harbor/phone/`, in a 0700
  folder. The socket is born 0600 under a spare name and renamed into place, and the service
  refuses any peer whose `SO_PEERCRED` uid is not the person's. Only the real data folder's
  service opens it. Over it the service takes only the gateway's routes, with the gateway link
  key, and the peer never carries the card's mark. Before each request the gateway checks the
  folders and the socket are the person's and closed to other accounts, and that the peer is the
  person's own service, before it sends the key.
- **Service to engine: a Unix socket** per model under `$XDG_RUNTIME_DIR/harbor/engine/`, named by
  a short hash of the model id to stay under the 108-byte path limit, plus `--api-key-file` with a
  0600 file, never the key on the command line. The engine is the service's own child, so the
  macOS attestation becomes "I spawned it, on a socket only I can reach".
- **Browser extension: a loopback listener on its own port**, off until the person pairs an
  extension. On macOS the bridge has never been turned on in a shipped build, so this is new
  attack surface, and it departs from the private-IPC rule in `service/browser/bridge_protocol.py`.
  Any local process can connect; the protections are a single-use pairing code, HMAC on every
  frame, and an Origin pin that stops web pages only. The bridge threat-model owner signs it off
  before release. Native messaging works from deb and rpm browsers but unreliably from Snap and
  Flatpak ones (how Ubuntu ships Firefox), which is why loopback is the default.
- **Parent watch.** Today's check that the parent is `Harbor` or `HarborApp` reads it through
  libproc. On Linux that fails, so the watch turns itself off and Reset Harbor refuses every
  caller. On Linux the service calls `prctl(PR_SET_PDEATHSIG)` itself and re-checks `getppid()`
  against the launch-frame pid, since no signal comes if the parent already died. The signal fires
  when the spawning thread exits, so the shell spawns the service from its main thread. The
  one-second `getppid()` poll stays, comparing with the launch-frame pid rather than `<= 1`. The
  service applies the same rule to `llama-server`. This is new security code with its own review.
- If `XDG_RUNTIME_DIR` is unset, runtime files go to `$XDG_STATE_HOME/harbor/run` (0700, owner and
  mode checked on every start). Never `/tmp`.
- One Harbor per data folder: a lock beside the folder (`~/.moe.harbor-lock`) is held by the shell
  and the service until both have ended. The runtime folder's own lock is not enough, because cron
  and `su` start Harbor without `XDG_RUNTIME_DIR`.

### Lifecycle

- The shell is a `Gio.Application` with a reverse-DNS id, which gives single instance and D-Bus
  activation. A second launch activates the first. `harbor ctl` uses the same bus name. The id must
  match the desktop file, metainfo, D-Bus service file, portal registration and the extension's
  bus name, so it is chosen once before the first public build.
- The shell spawns the service as a child, as on macOS. Autostart is an XDG autostart entry, or
  the Background portal when sandboxed. niri as a systemd session and Hyprland under uwsm run XDG
  autostart; Sway needs a line in its config. Setup checks and shows the line only when needed.
- Sleep and wake: the service compares `CLOCK_BOOTTIME` with `CLOCK_MONOTONIC` on its 30-second
  tick (no dependency), and the shell listens for logind's `PrepareForSleep`; logind's 5-second
  delay-inhibitor default bounds any work done there. Harbor never wakes the machine; missed
  schedules catch up on resume within today's late-grace rules.
- A headless mode (`systemd --user` unit, no shell) is a later feature.

### Platform layer

One codebase serves both systems. A new package holds every OS-specific decision behind the names
the rest of the service already calls:

```
service/platform/
  __init__.py        capabilities(): what this machine can do, probed once at startup
  info.py            system, arch, desktop, session type, sandbox flavour
  darwin/            today's code, moved, not changed
  linux/
    peers.py         SO_PEERCRED, /proc identity      (replaces libproc, lsof)
    secrets.py       Secret Service, encrypted-file fallback   (replaces /usr/bin/security)
    signals.py       idle, lock, sleep, power, memory pressure (replaces ioreg, pmset)
    hardware.py      RAM, GPUs, VRAM                   (replaces sysctl)
    sandbox.py       harbor-jail profiles              (replaces sandbox-exec)
    notify.py, clipboard.py, capture.py                requests relayed to the shell
    desktop.py       open app, settings toggles, windows, per-desktop backends
service/providers/   mail, calendar, tasks, contacts, notes, messages: one interface each
```

`capabilities()` is the rule that keeps the build honest: a tool whose backend is missing on this
desktop is hidden from the model with an `unavailable_reason`, never offered and then failed.

## 4. The surface: notchless on every desktop

### What is being reproduced

From `DisplayGeometry.swift`, `OverlayPanel.swift` and `AppDelegate.swift`:

- At rest nothing is drawn and nothing takes clicks. The status icon shows working, ready, a due
  count, "not set up", and a download ring.
- On the Mac: three ways to open, the top-centre edge push, the icon, the hotkey. Linux keeps only
  the ones the person asks for: the icon (dock, app grid, panel or tray), the hotkey and the
  `harbor` command. There is no edge push on Linux.
- The card is 640 points wide. On the Mac it hangs 8 points under the top bar with every corner
  rounded at 24 points; on Linux it meets the top bar (or the screen's top edge) with no gap, its
  top corners square and its bottom corners rounded. It
  is wide (up to 840) only when the person chose that layout, the tab is Brief (with a Brief to lay
  out) or Day, and the work area less 12-point side margins is at least 800 wide; the wide card is
  840 or that width, whichever is smaller. It reaches down to 12 points above the screen's bottom
  edge (a bottom Dock is not subtracted); Settings and Permissions stop at 60% of the screen
  height, Study at 50%.
- It takes the keyboard on open and gives it back on close. It closes on Esc, the hotkey again or
  a click away, and 30 seconds after opening while untouched; 5 seconds after the pointer leaves or
  focus moves away, unless something holds it open.
- It always opens on Ask, or the page a command or notification names. Nothing opens it by itself:
  a page that waits for the person (an approval) sends a desktop notification and marks the icon,
  and its line is there when the person opens Harbor.

`PanelKeyPolicy`, `OverlayTransition`, the springs that carry a page changing height and
`SurfaceLayout` (once extracted from the AppKit file) are ported to Python and checked against
vectors exported from the Swift checks. `HoverIntent` and the notch-shaped opening are not ported:
the Linux card fades in where it stands and fades out.

Deliberate differences from the Mac. The card opens on the monitor in use; "one display hosts
Harbor" feels wrong on Linux multi-monitor desks. The card's height is measured to the
bottom of the monitor's work area, so a bottom panel is not covered. The hotkey is rebindable,
because `Alt+Space` and `Super+Space` are taken on most Linux desktops; the suggested default is
`Ctrl+Alt+Space`. With no tray host, closing the Harbor window does not quit Harbor.

### How each desktop gets it

There are three placement backends and one floor. The shell probes at startup and picks the
highest rung that works.

**Rung 1: layer-shell (KDE Plasma, COSMIC, Sway, Hyprland, niri, labwc, river, Wayfire).** The
`wlr-layer-shell` protocol lets a client anchor a surface to a screen edge above normal windows.
Cinnamon on Wayland is not promised: the run-time probe decides. Through gtk4-layer-shell:

- **Loading.** The library must load before libwayland-client, so the shell calls
  `ctypes.CDLL` on `libgtk4-layer-shell.so.0` before `import gi`, as upstream documents for
  Python. No `LD_PRELOAD`. The rule is decided at run time, not per distro: use the system copy
  if the loader finds one, otherwise load Harbor's own copy by its full path and add Harbor's
  `lib/girepository-1.0` to the typelib search path (`GI_TYPELIB_PATH`, set by the launcher for
  the shell only) before `gi.require_version("Gtk4LayerShell", "1.0")`. If the loaded library
  fails its probe, the shell drops to the floor rung and says so.
- **The card** is one fixed-size transparent surface on the `overlay` layer, anchored to the top,
  0 px margin, exclusive zone 0 (so it sits right against a top bar, or the screen's top edge with
  none), input region shrunk to the visible card. The fade is drawn inside the surface; collapsed
  means unmapped. Nothing else is put on the screen.
- **Keyboard:** `exclusive` for as long as the card is meant to hold typing, `on_demand` while a
  hold keeps it open, `none` for a reveal that should not steal typing. `on_demand` needs
  layer-shell protocol version 4; on version 3 the shell uses `exclusive` while focused and `none`
  otherwise. The compositor returns focus on unmap.

**Rung 2: X11 (Xfce, MATE, Cinnamon, i3, Plasma X11).** A GTK 4 window with EWMH hints set
through Xlib (`_NET_WM_WINDOW_TYPE_UTILITY`, `_NET_WM_STATE_ABOVE`, sticky, skip taskbar and
pager; GTK 4.18 deprecates its own setters), positioned from `_NET_WORKAREA` and RandR. The card's top is the work area's top on the screen
in use, with no gap. Focus is saved and restored through `_NET_ACTIVE_WINDOW`. The X11 calls go
through ctypes to libX11. The hotkey is `XGrabKey`. Without a compositing manager the card is drawn with square corners.

**Rung 3: GNOME with the Harbor extension.** Mutter does not implement layer-shell and gives a
normal Wayland client no control over where its window goes, no pointer position, and no tray.
A small GNOME Shell extension supplies exactly those: it positions and raises the card window
(found by a fixed window title, since every window of the app shares one app id) right under
the top bar, adds a panel button
with Harbor's status and count, and carries the hotkey where GNOME has no portal. It talks to the
shell over the session bus and holds no Harbor logic. It is plain JavaScript with no binaries,
and its metadata lists only the GNOME releases it was tested on, so each new GNOME release needs
an update. On Wayland a newly installed extension loads only after a log-out and log-in; setup
says so, and the card stays on the floor rung until then. It targets GNOME 46 and newer, because
Ubuntu 24.04 LTS and RHEL-family 10 ship 46 and 47. Whether one code base covers 46 through 51 is
an M3 exit criterion; a release it does not cover gets the floor. Later (M6, not M3) it also
exports a window list and window actions for the window tools.

**Floor: every desktop, no extension, no layer-shell.** The card is an ordinary undecorated
window that the compositor places. It opens from the hotkey, the app launcher, the status icon
where one exists, or `harbor ctl`. This is stock GNOME without the extension, and it
is also what any unknown compositor gets.

| | GNOME + extension | GNOME, stock | KDE Plasma (Wayland) | COSMIC | Sway, Hyprland, niri, labwc… | X11 desktops |
|---|---|---|---|---|---|---|
| Card top-centre under the bar | Yes | Centred window | Yes | Yes | Yes | Yes |
| Nothing drawn at rest | Yes | Yes | Yes | Yes | Yes | Yes |
| Hotkey | Portal on 48+; extension keybinding on 46 and 47 | Portal on 48+; a Custom Shortcut on 46 and 47 | Portal | Compositor shortcut running `harbor ctl` | Portal on Hyprland and some niri builds; a config line elsewhere | `XGrabKey` |
| Status icon | Harbor's panel button | Only with the AppIndicator extension (Ubuntu ships it on) | Native | Reported; unverified | If the bar has a tray (Waybar) | Panel tray |
| Count beside the icon | Yes | Yes (`XAyatanaLabel`) | Badge in the icon | Badge | Badge | Badge |
| Over fullscreen windows | Card may not show | Same | Card shows | Unproven | Shows on Sway and niri; others unproven | Depends on the window manager |
| Follows the active monitor | Yes | Compositor decides | Yes | Yes | Yes | Yes |

niri has the GlobalShortcuts portal only on builds that include that support (it needs
xdg-desktop-portal-gnome); other niri builds use a config binding. On X11, Xfce and Cinnamon have
a tray; MATE needs a panel plugin; i3bar shows the icon only through an XEmbed bridge.

Honest reading: KDE, COSMIC, the wlroots family and X11 get the design as drawn, apart from the
cells marked unproven. GNOME 46 and newer get it with one extension and a log-out; stock GNOME
gets a plain window. Setup says in one sentence which rung the machine is on.

### Status icon

A StatusNotifierItem written directly against D-Bus (no libappindicator dependency), with a
`dbusmenu` menu. The base specification has no text beside the icon, but GNOME's AppIndicator
extension (Ubuntu's included) shows the Ayatana label property `XAyatanaLabel`, so Harbor sets it
to the due count. Because other hosts ignore it, the count, the "not set up" mark and the ready
dot are also drawn into the icon, and the tooltip carries the words ("2 due", "Working",
"Downloading model 43%"). The working pulse is two icon frames swapped once a second.

When no tray host exists, Harbor does not pretend. Setup says the icon is unavailable on this
desktop and names the hotkey and the launcher as the ways in. Closing the Harbor window then does
not quit Harbor, so the hotkey, reminders and the Brief keep working; `harbor ctl quit` and the
window's menu quit it.

### Hotkeys

In order: the GlobalShortcuts portal (GNOME 48+, KDE, Hyprland, niri builds that have it), after
an unsandboxed Harbor registers its app id with the portal's host registry; `XGrabKey` on X11; on
GNOME 46 and 47, which have no portal, the extension's keybinding; otherwise a compositor
keybinding or, on GNOME without the extension, a Custom Shortcut in Settings, running
`harbor ctl ask`. Setup shows the exact line or shortcut to add. The four actions are Ask, Ask by
voice, Look, and Search. The portal lets the person change the keys; Harbor shows the real binding
in Settings, and a shortcut that failed to register is shown as failed, with the config line.

## 5. The UI toolkit

**Decision: GTK 4 through PyGObject, with gtk4-layer-shell. libadwaita 1.4 or newer is required
for the ordinary windows (onboarding, the Harbor window); the card is drawn by Harbor's own CSS
from the existing design tokens and stays dark.**

Three options were worked up independently and compared. Size and memory figures are estimates,
not measurements.

| | GTK 4 + PyGObject (chosen) | Qt 6 + QML (PySide6) | Web UI in a native shell |
|---|---|---|---|
| Layer-shell | gtk4-layer-shell, usable from Python through introspection | LayerShellQt has no Python binding; it is a C++ library and QML module tied to the distro's Qt, which a PySide6 wheel with its own Qt cannot load | Tauri on Linux is GTK 3 with WebKit2GTK 4.1, so layer-shell means GTK 3's gtk-layer-shell |
| Languages in the tree | Python (plus Swift for the Mac) | Python, QML, C++ | TypeScript, Rust, Python, GJS |
| Shipped size (estimate) | Uses the distro's GTK: a few MB | Bundles Qt: PySide6 wheels alone are about 145 MB compressed | WebKitGTK can be bundled, at tens of MB and with helper-process problems |
| Memory at rest (estimate) | About 60 to 90 MB | Similar or higher | A web process and a network process on top |
| Risk | Shell limited to standard library, `gi` and pycairo; PyGObject frame pacing on weak iGPUs | Bundled Qt becomes a security-update duty | Rendered mail and model output inside a webview that can call the Harbor API |
| Later Windows build | New shell | Reusable | Reusable |

GTK wins on size, on having one language, and on layer-shell being reachable without compiled glue.
(All three proposals agreed on the rest: two processes, the platform layer, the placement ladder,
llama-server, and the cloud-first milestone.) The web option's real advantage is a shared UI for a
future Windows build; that is not a goal today, and it costs memory on machines that also have to
hold a model. If a Windows build becomes a goal, the card's content views are the part to
reconsider, not the shell.

Known costs of the choice:

- About 55,000 lines of SwiftUI views are written again in GTK. Every later UI feature is built
  twice. The shared vectors keep logic in step; they do not keep pixels in step.
- On five supported distros Harbor carries its own gtk4-layer-shell build (section 9).
- Markdown answers are rendered to GTK widgets and Pango markup by a port of `MarkdownView`. No
  web view is used for mail or model output.
- The UI is English only, as on macOS. Dates and times follow `LC_TIME`.

## 6. Apps and capabilities: what replaces what

The rule for every row: prefer an account API Harbor already speaks, then a freedesktop standard,
then a plain file format. Harbor does not read another desktop app's private storage or tokens.

### Personal data

| On macOS | Linux v1 | Optional | Not available |
|---|---|---|---|
| **Apple Mail** for reading | Providers inside the service: **Gmail API** (today a read-only source beside Apple Mail), **Microsoft Graph**, **IMAP** for the rest (Fastmail, iCloud Mail, self-hosted, Proton Bridge on paid plans) | A read-only Maildir reader for mbsync or offlineimap users | Thunderbird's, Evolution's or KMail's stores |
| **Apple Mail** for sending and replying | The same providers send: Gmail API, Graph, SMTP. The confirmation and the sealed 30-minute reply envelope are unchanged. | "Open a draft" opens a compose window through the Email portal or `xdg-email` | Threading a reply opened that way |
| **Messages** (iMessage and SMS) | **KDE Connect** SMS with an Android phone, through the `kdeconnectd` daemon's D-Bus interface, on any desktop | Signal, after v1 | iMessage; GSConnect; a "delivered" state for SMS |
| **Calendar** (EventKit) | **Google Calendar API**, now read and write; **CalDAV** (Nextcloud, Fastmail, iCloud, self-hosted); **Microsoft Graph** | **Evolution Data Server**, through the EDS helper | KDE Akonadi directly; editing a whole recurring series |
| **Reminders** (EventKit) | **Harbor's own reminders**, rung as desktop notifications. Sync to **Google Tasks** (date only) and **CalDAV VTODO** (Nextcloud) | EDS task lists; Microsoft To Do (later) | iCloud Reminders; waking a sleeping machine |
| **Notes** | **A folder of Markdown files** chosen by the person (Obsidian, Logseq and Nextcloud-synced notes are all this). Read, search, create, append. | Joplin's local API; Nextcloud Notes API | A "recently deleted" list: deletes go to the freedesktop Trash |
| **Contacts** | **Google People** and **Graph contacts**, **CardDAV**, `.vcf` import, and correspondents from mail | EDS address books; phone contacts from KDE Connect | KDE's address book directly |
| **Keychain** | **Secret Service** (GNOME Keyring or oo7, KWallet, KeePassXC), when usable | An encrypted file unlocked by a passphrase | Per-app access rules |
| **Safari** extension and history | One extension for **Chromium-family** browsers and **Firefox**, over loopback (section 3). Browser history is new Python code. | | GNOME Web; Study's course walk |
| **iPhone app and phone gateway** | The gateway is Python bound to Tailscale, with a `systemd --user` unit and a QR code drawn in Python. Pairing opens the service's phone socket, not `127.0.0.1:8765` (section 3). | An Android or web client later | |

Notes on the rows. **Messages:** Harbor needs the KDE Connect daemon itself (`kdeconnectd`), which
runs on any desktop. GSConnect does not offer the same D-Bus interface and is not supported; a
GNOME user installs KDE Connect instead (the two cannot run at once). Message tools are hidden
until a phone is paired. **Text me** (Harbor texts the person's own phone for chosen reminders and
deadlines) sends through the same channel to the person's own number, with the same consent tier
as any outbound SMS, once a phone is paired and the person turns it on; with no paired phone the
setting is shown as unavailable with the reason. Signal would use `signal-cli`, installed by the person and run as a
separate process, never bundled (GPL-3.0); it needs Java. **"Open a draft"** opens a compose window
in the default mail app; it cannot thread a reply and saves no draft, so threaded replies go
through the provider. **Calendar and tasks:** EDS covers the calendars its sources list, including
Google and Nextcloud accounts from GNOME Online Accounts (Microsoft 365 there needs evolution-ews).
Google Tasks keeps the date only; time of day and repeats stay in Harbor, which rings. Its reader
and writer already exist as plain Python (`google_tasks_source.py`) and carry over. Nextcloud is
the named CalDAV task server. **Notes:** the service writes the Trash in pure Python; Joplin needs
its Web Clipper service on and a token the person pastes. **Contacts:** new contacts go to Google
when the third consent set below is granted, else to Harbor's vCard store. **Browser history**
reads a private copy of each browser's history file, drops query strings, and stays off until
turned on (today only Safari and Chrome are read, in Swift). **The assistant corpus** (`/corpus`)
carries over as Python; its card page is rebuilt in GTK with the other views.

Mail is where a Linux user will feel the difference most. Today a Gmail account in Harbor is
read-only and sending goes through Apple Mail; on Linux sending needs a send scope. Google offers
desktop apps no incremental authorization, so adding a scope is a full new consent that replaces
the refresh token, as Harbor already does for Workspace scopes. The connect screen offers sets on
top of today's scopes (Gmail and Calendar read, Google Tasks write): read only; plus send; plus
calendar and contacts writes. Accounts connected before Tasks was added must reconnect to write
tasks. A
feature whose scope is missing offers to reconnect. `gmail.readonly` is restricted and
`gmail.send` sensitive. The built-in client is in Google's testing mode (seven-day refresh tokens,
at most 100 test users), a limit the Mac shares but with Apple Mail to fall back on. IMAP with an
app password serves personal accounts with 2-Step Verification; app passwords are not available
to security-key-only, Advanced Protection and most work or school accounts, which need a verified
client or their own Google Cloud client. Microsoft accounts use Graph or OAuth IMAP.

### System control

| On macOS | Linux v1 | Limits |
|---|---|---|
| `open`, launching apps | Desktop-entry resolver plus `gio launch`; `xdg-open` or the OpenURI portal for files and links | |
| List and quit apps | `/proc` and the app's systemd scope, plus the compositor where it helps | |
| Move and resize windows, window list (Accessibility) | KWin scripting, `swaymsg`, `hyprctl`, `niri msg`, EWMH on X11; the GNOME extension from M6 | Hidden on stock GNOME. niri moves floating windows only. |
| Volume, media keys, sleep-timer pause | PipeWire (`wpctl`), MPRIS over D-Bus | |
| Brightness | logind `SetBrightness`, `brightnessctl` | External monitors only where DDC works |
| Wi-Fi, Bluetooth | NetworkManager and BlueZ over D-Bus | |
| Dark mode | Read through the Settings portal; write with `gsettings` on GNOME, `plasma-apply-colorscheme` on KDE | Hidden on other desktops until checked |
| Do Not Disturb | GNOME, dunst, swaync; mako when its config defines a mode | No standard; KDE and unknown servers hidden |
| Lock, sleep | logind | Lock reported as requested unless logind confirms it |
| Battery, system status | `/sys/class/power_supply`, UPower, `/proc` | |
| Clipboard | The shell on GNOME; elsewhere the service through `wl-clipboard` (with data-control) or `xclip` | No background reads on GNOME. Elsewhere the service can read it in the background, so the tool asks first. |
| Screenshot, "Look" | Screenshot portal; `grim` and `slurp` on wlroots; command-line tools on X11 | GNOME and COSMIC give no window list (see below) |
| Spotlight (`mdfind`) | GNOME LocalSearch, KDE Baloo or `plocate` when present, else Harbor's own walk of the person's folders | |
| Notifications | `org.freedesktop.Notifications`, or the Notification portal when sandboxed | Delivery cannot be confirmed (section 10). Every action is also in the card. |
| Text to speech (`say`) | Kokoro voices through sherpa-onnx as "Harbor voice" (a 103 to 365 MB download); speech-dispatcher as the no-download "System voice" | Pinned sherpa-onnx version open (section 14) |
| Speech to text | A dedicated model through sherpa-onnx: Parakeet-TDT 0.6B by default, Moonshine on small machines, Whisper large-v3-turbo for other languages | 125 MB to about 1 GB download, by model |
| OCR (Vision) | Tesseract inside the sandboxed reader; RapidOCR as an optional better tier | Tesseract version varies by distro (4.1.1 to 5.5); thresholds re-tuned |
| Meeting capture (ScreenCaptureKit) | PipeWire: microphone plus the output's monitor source | Harbor hears its own read-aloud voice unless it pauses it |
| Reading the document on screen for Search | AT-SPI in the shell, read only, where the app exposes it; the browser extension for web pages | Chromium exposes it only when started with accessibility on; Search says when it could not read the window |
| AppleScript and Shortcuts tools | Removed. The `mac-controls` skill becomes built-in Python tools. | |
| Apple Maps for travel time | OpenStreetMap services (Nominatim, OSRM), within their usage policies | Free-flow car estimate only; `route_to_arrive` stays unavailable |
| Timers and alarms | Unchanged scheduler; the ring is a desktop notification and a sound | Only while Harbor runs; today's late-grace rule stays |
| Permissions page (TCC) | "What Harbor can reach": three plain tiers (section 11) | |

Notes on the rows. **Look:** on GNOME and COSMIC Wayland Harbor cannot list windows, so the Mac's
automatic "leave the password manager out" becomes "you choose what Harbor sees" in the system's
dialog; KWin, Sway, Hyprland and X11 give a window list and Look uses it. **Notifications:** action
buttons are expected on GNOME and KDE (unverified); mako and dunst put them behind a menu.
**Speech:** llama.cpp supports audio input for Gemma 4 E4B, up to 30 seconds; Harbor still uses a
dedicated speech model, because of that limit and because the tuned weights are untested with
audio. Setup states the model and size before downloading. **Meeting capture:** the desktop's
microphone indicator shows during microphone capture; monitor capture shows none, so the card shows
Harbor's own recording state. **Clipboard on KDE** needs Plasma 6.5+ and a `wl-clipboard` with
ext-data-control. **Timers:** an alarm more than 5 minutes late (1 minute for a sleep timer) is not
rung; a missed card shows instead.

### Dropped, with reasons

- **Drafts in the person's own writing style.** The personal style adapter trains and drafts with
  `mlx_lm`, which is Apple-only. The `/personal_style` routes report "not available on this
  computer" and drafts use the normal model.
- **Air node, mini node provisioning, post-quantum mini signatures.** Mac-to-Mac features. A
  headless Linux companion node is a good later feature on top of the headless mode.
- **Save power (GPU watt caps).** Apple-specific. Linux reads the power profile and backs off
  background work on battery; it does not cap the GPU.
- **Full Disk Access probe, Automation prompts, Move to Applications, "Quit and Reopen".** They
  answer questions Linux does not ask.
- **Local reranker.** Tool retrieval stays lexical, which is today's default.
- **Later, hidden in v1:** Study's "Find materials" course walk (Swift, Accessibility and
  AppleScript; Canvas pages come through the extension or the paste-text form), Signal,
  and Microsoft To Do.

Other fates: Settings keeps its five sections (General, Brief, Models, Privacy, Advanced). The
"Google accounts" card in Privacy becomes "Accounts" (Google, Microsoft, IMAP and SMTP, CalDAV and
CardDAV, the notes folder, the phone link and browser pairing), and "General" gains the hotkey row
and, on GNOME, the extension row. Ideate ships in v1: it is a creative chat on the General model
Ask uses, with no harness, sandbox or model of its own, so it works wherever Ask works, on the
local engine or the cloud model. The Brief's
email cards and Emails board, rolling answers, the Ask scroll position and the Harbor window
fitted to the display are rebuilt in the GTK shell over the same service data, and wording that
names the notch always uses the non-notch form.

## 7. The engine

### Choice

`llama-server` from llama.cpp (MIT), pinned to one upstream tag and built by Harbor's CI in a
manylinux_2_28 container. One process per loaded model on a Unix socket; Harbor decides residency
by starting and stopping processes, keeping "one model resident" as on the Mac. That needs a
manager with a table of children (chat plus embeddings); today's `EngineManager` runs one oMLX
process on TCP. llama.cpp's router mode is not used in v1.

The OpenAI-style wire is unchanged. A small `EngineAdapter` holds the differences: health, status,
load and unload; oMLX-only keys stripped; thinking set on at launch and turned off per request with
`chat_template_kwargs: {"enable_thinking": false}`; per-model sampling as launch flags. CI
re-checks every flag against the pinned binary's `--help` on each version bump.

### Packs

The engine is built with dynamically loaded backends (`GGML_BACKEND_DL`) and every CPU variant
(`GGML_CPU_ALL_VARIANTS`), placed beside `llama-server`, so one tree adapts to the machine at run
time.

| Pack | Size | Covers |
|---|---|---|
| **Core**, always shipped | About 35 MB, plus a small pinned test model | **Vulkan** for NVIDIA, AMD and Intel. **CPU**: plugins from plain x86-64 through SSE4.2, AVX, AVX2, AVX-512 and newer, chosen at start. |
| **NVIDIA pack**, optional download | About 230 MB plus about 595 MB of CUDA 12.8 runtime | CUDA, offered when an NVIDIA card with a new enough driver is found. Expected to process prompts faster than Vulkan. |
| ROCm, SYCL, OpenVINO | Not shipped | Vulkan covers AMD and Intel. Each needs a vendor runtime. SYCL is reconsidered for Intel Arc if M5 shows Vulkan far behind. |

The NVIDIA pack is downloaded on demand because of its size; NVIDIA's licence does permit
redistributing it inside an application. It is built with CUDA 12.8 so Maxwell, Pascal and Volta
keep working (CUDA 13 drops them); those cards compile kernels on first load, and NVIDIA's 580
driver branch is their last. Kepler has no CUDA.

### The requirement, and where it is met

Harbor must run on an NVIDIA, Intel or AMD GPU or integrated GPU with any Intel or AMD x86-64
CPU. It always runs, because the CPU plugin loads on any x86-64 CPU; whether the GPU does the work
depends on card and driver, and for several rows only the self-test can tell.

| Hardware | Path | Met by |
|---|---|---|
| NVIDIA GTX 900 or newer, proprietary driver | Vulkan; CUDA pack offered | Vulkan. Expected fast, measured at M5. |
| NVIDIA on `nouveau` with Mesa NVK (Kepler and newer, Linux 6.6+) | NVK if it passes and beats CPU, else CPU | Self-test. Speed unmeasured. |
| NVIDIA Kepler (GTX 600, 700) | NVK or CPU | Self-test. No CUDA, no current proprietary driver. |
| AMD Radeon on the `amdgpu` kernel driver (Mesa RADV) | Vulkan | Vulkan. Expected fast, measured at M5. |
| AMD GCN 1 and 2 on the older `radeon` driver; TeraScale | CPU | CPU. GCN 1 and 2 can switch to `amdgpu`. |
| AMD Ryzen integrated graphics | Vulkan; memory comes from system RAM | Self-test confirms. |
| Intel Arc | Vulkan | Vulkan. Expected fast, measured at M5. |
| Intel integrated, Skylake and newer (Mesa ANV) | Vulkan if it passes and beats CPU | Self-test. Results vary; some Arrow Lake and Lunar Lake bugs are reported upstream. |
| Intel integrated before Skylake | Mesa hasvk where the distro builds it | Self-test; expect CPU. |
| No usable GPU, AVX2 CPU, 16 GB RAM | CPU | CPU, with the small quant. |
| CPU without AVX2 | Cloud recommended; local run allowed | CPU. Speed unmeasured. |
| No usable GPU and 8 GB RAM or less | Cloud provider | Not met locally (see the tiers below). **As built:** from about 7 GB, Gemma 4 E2B on the CPU. |

The engine uses any device the Vulkan loader lists. Harbor records each device's Vulkan version and
driver with the self-test result and asserts no minimum Mesa or driver version until M5 measures
one. Known lower bounds: ANV needs Skylake or newer; RADV and ANV report Vulkan 1.3 from Mesa 22.0;
NVK needs Linux 6.6.

### Measured, not guessed

Documentation cannot say which device is fastest on a given laptop, and a wrong GPU driver can
produce garbage instead of an error. So setup runs a self-test:

1. `llama-server --list-devices` lists what the engine can see, with no extra package. Software
   rasterisers (`llvmpipe`) are discarded.
2. For each device, and for CPU, the small pinned test model shipped in the engine tree answers a
   fixed prompt, so no network is needed. The 15-second limit starts after the process reports
   healthy; first-run shader compilation is timed separately. Harbor records tokens per second and
   checks the answer.
3. The fastest correct device wins. On two-GPU laptops the discrete one is chosen and shown.
4. The real model is loaded once to confirm it fits.
5. The result is stored with the driver and Mesa versions and re-measured when they change.

The measured speed also sets time budgets. On the Mac, `service/inference/throughput.py` sizes
every local call's deadline from a speed class keyed on the chip name and learns from finished
calls. Linux has no chip name to key on, so the starting class comes from the self-test's tokens
per second on the chosen device, and learning continues from the usage fields `llama-server`
returns (detail in the engine file).

Other macOS engine matters, and where they stand: the oMLX pin and its patch overlay do not
apply; the kernel guard in that overlay (a GPU kernel that fails is remembered and refused) has
its Linux counterpart in the self-test, which keeps a device that fails off; Rosetta detection
does not apply; the Save memory batch-window rule (below 24 GB, a WARN does not close a model-load
window before 6 minutes) applies unchanged, fed by the pressure-stall reader.

### Models

The default stays the tuned Gemma 4 E4B Ask model, converted to GGUF from the merged
full-precision checkpoint, not from the MLX quant. That checkpoint is not published, and its
location and hash are not recorded in the repository: recording them is the first M5 task, and
otherwise the merge is rerun from the adapter and base weights. The tuned model proposes more
unsafe actions than the base model on the safety slice, so each Linux quant is also compared with
the base GGUF; the base model is the default if the tuned one fails, and a failing quant raises
its tier's floor. The multi-token-prediction head the Mac build uses is not carried over, so Linux
decode speed is measured without it. Harbor makes the quants with `llama-quantize`; third-party E4B
repositories show Q4_K_M at about 4.98 GB, Q6_K 7.07 GB and Q8_0 8.19 GB, and Harbor records its
own sizes. The vision projector adds 0.5 to 1 GB. Embeddings for Search use Qwen3-Embedding-0.6B
on CPU in a second process; the Core ML privacy classifier becomes an ONNX Runtime CPU model.
Harbor downloads models itself (HTTPS with resume and SHA-256 pins), as oMLX did on the Mac.

| Machine | Quant | Context | Offload |
|---|---|---|---|
| CPU only, 8 GB RAM | Cloud provider (**as built:** Gemma 4 E2B on the CPU) | — | — |
| CPU only or iGPU, 16 GB RAM | Q4_K_M | 8k | iGPU only if the self-test says so |
| 6 GB VRAM | Q4_K_M | 8k | Partial; projector and embedder on CPU |
| 8 GB VRAM | Q4_K_M | 8k to 16k | Full; projector on CPU |
| 12 to 16 GB VRAM, or 24 GB RAM | Q6_K | 16k | Full, with vision |
| 24 GB VRAM or more, or 32 GB RAM | Q8_0 | 16k and up | Full |

**As built,** an 8 GB CPU-only machine runs Gemma 4 E2B locally (`service/engine/linux/choose.py`).
The plan was: an 8 GB CPU-only machine gets a cloud provider because Harbor's tool context needs at least
8,192 tokens, and at that context the model does not fit on most 8 GB machines. The split between
weights, KV cache and VRAM on the 6 and 8 GB rows is measured at M5.

### What must be re-qualified

A GGUF of the tuned model under llama.cpp is a different runtime from the MLX quant under oMLX.
Before a local Linux build is called ready, `scripts/engine_smoke.py`, the qualification in
`service/inference/qualify.py` and the tool bench (`scripts/run_toolbench.py`) run against the
exact engine tag and each quant: tool-call format through the model's chat template,
thinking-off behaviour, vision, and the Brief safety scenarios. The 98-scenario model bench is not
in this repository; it must be merged before M5 can cite it. Cloud mode needs none of this, which
is why it ships first.

## 8. Security

### Secrets

Provider keys, Google and Microsoft refresh tokens, IMAP and CalDAV passwords and the vault key go
to the Secret Service through SecretStorage in the service: `jeepney` for D-Bus plus the compiled
`cryptography` wheel, both new in the Linux lock. Facts stated to the person instead of hidden:

- **Same-account trust.** The Linux keyring has nothing like the Mac Keychain's per-app access
  list. Any program running unjailed as the person can ask the Secret Service for every Harbor
  secret, and can read Harbor's password file once it is unlocked. Harbor does not try to hide
  its keys from the person's own programs; it keeps them from code it runs for the model:
  - Keys are read only inside the service (`config/provider_credentials.py` through
    `linux/secrets.py`). No child gets one on its command line or in its environment, because
    `credential_pipe.py` removes every key name.
  - Model-run code (`run_shell`, skills, document readers) runs in harbor-jail, which has no
    session bus and no keyring socket ("Sandboxing commands, skills and document readers" below).
  - Harbor's own Python helpers get no session bus either, except two that need it: the portal
    child (desktop dialogs) and the vault helper (the vault key is in the keyring, which it reads
    through the Secret Service on the session bus, and its `--prompt` lets the desktop ask the
    person to unlock a locked keyring, a prompt that also comes over the session bus).
    `tests/linux/foundation/test_helper_environment.py` fails for any other helper that inherits
    `DBUS_SESSION_BUS_ADDRESS`.
  - Desktop programs the service runs on the person's behalf (`gsettings`, `gio launch`, `wpctl`,
    apps opened by `open_app`) keep the session bus: they are the desktop, not Harbor's code.
- A provider being present is not the same as usable. The keyring can be locked under autologin, a
  prompt can need a window that does not exist, and KeePassXC and KWallet serve the interface only
  when that option is on. Harbor checks first, waits or prompts, and never fails silently.
- Where no usable keyring exists, Harbor offers an encrypted file unlocked by a passphrase at
  launch (defined in the security file), never a plain file. Today's code keeps Google refresh
  tokens in `~/.moe/gmail.json` (0600) when `/usr/bin/security` is missing, and the OAuth client
  secret is in that file on every platform; both move to the store. Until that is done Linux
  refuses to connect a Google account.
- Cloud provider keys are read today only through `/usr/bin/security`, and no service route can
  save one (the Mac app writes them), so M0 needs a Secret Service backend and a save route.

### Sandboxing commands, skills and document readers

`sandbox-exec` is replaced by `harbor-jail`. The profile is the Mac one translated: Harbor's own
data, the runtime directory, the keyring socket and the install tree are hidden or read-only, and
writes go only where the grant says. harbor-jail has two forms, and `harbor doctor` reports which
one is active.

- **Form A: bubblewrap**, where unprivileged user namespaces work. On Ubuntu 24.04 and later that
  needs an AppArmor profile, which the `.deb` installs and the per-user archive cannot. **As
  built:** no package carries it yet (`SHIP_APPARMOR_PROFILE = False`).
- **Form B, where bubblewrap cannot start:** Landlock for files (kernel 5.13+, enabled on every
  listed distro) plus a seccomp filter that refuses creating or connecting `AF_UNIX` sockets (and
  other families the profile does not allow) and sets `no_new_privs`. Landlock only grants access,
  so form B is an enumerated allow-list, and on current kernels it does not block Unix sockets;
  the seccomp part is what keeps a sandboxed tool away from the session bus, the keyring socket
  and Harbor's own sockets. Form B is new design and unproven, and an M6 exit test. Under it,
  `run_shell` asks before each command.

So an archive install on Ubuntu still has a sandbox (form B); the `.deb` is recommended there. If
neither form passes its probe, skill tools and document readers are refused and every shell
command asks. A transient `systemd --user` scope limits memory, tasks and CPU and kills the tree;
the I/O controller is not delegated to user managers by default, so there are no I/O limits.

Three behaviours change on purpose, because today's code fails open off the Mac:

- **A missing sandbox is a refusal.** Skill tools, `run_shell` and the attachment reader today run
  unsandboxed with a log line when `sandbox-exec` is absent. On Linux skill tools refuse, the
  reader reads only plain text and HTML (on a thread), and `run_shell` asks before each command.
- **The fresh-install default is "reads allowed, writes ask".** `policy.yaml` ships
  `full_access: true`. On Linux, full access is offered only after the sandbox probe passes.
- **The policy tables learn Linux.** The never-writable paths already hold `/etc`, `/usr` (except
  `/usr/local`), `/bin` and `/sbin`; Linux adds `/boot`, `/proc`, `/sys`, `/dev`, `/run`,
  `/var/lib` and `/opt`. The shell floor already blocks `sudo`, `su`, `doas`, `pkexec`, `mkfs`,
  `dd`, `fdisk`, `shutdown`, `reboot` and `halt`; Linux adds `systemctl` (poweroff, reboot, isolate,
  mask, disable), `cryptsetup`, `wipefs`, `parted`, the install and remove verbs of apt, dnf,
  zypper, pacman, flatpak and snap, and `/dev/nvme*` and `/dev/mmcblk*` to the device-write rule.
  A key in the Linux policy file replaces the built-in list, so each key carries the full list.
  Path comparison stops assuming a case-insensitive disk.

### The vault

The Mac's encrypted sparse bundle on `~/.moe` becomes a gocryptfs directory (AES-256-GCM, FUSE, no
root) mounted at the same place, with the key in the keyring. The recovery key is the gocryptfs
master key, which Harbor generates and passes in rather than relying on `gocryptfs -init` to print
it. The turn-on state machine, tree verification and rollback are kept. Without FUSE the vault
says "not available here" and recommends disk encryption. It is off by default, as on the Mac.

### State on disk

`~/.moe` stays the data root in v1: the security code checks its owner and mode, the vault mounts
over it, and `HARBOR_HOME` already redirects it. Sockets, the app lock and per-launch tokens go to
`$XDG_RUNTIME_DIR/harbor` (0700), or `$XDG_STATE_HOME/harbor/run` when that is unset. Logs go to
`$XDG_STATE_HOME/harbor`; shell-only settings to `$XDG_CONFIG_HOME/harbor/settings.json` (0600, no
secrets). The macOS build writes its log and sockets to a temporary directory that is private per
user; on Linux `/tmp` is shared, so moving them is required, not a tidy-up.

### Releases

No Apple signing exists here. Integrity is: SHA-256 sums in the release body; one OpenPGP key that
signs the apt and rpm repositories and the tarball; build provenance from CI. The ML-DSA
signatures used for the mini node are not part of the Linux build.

## 9. Packaging and distribution

**One relocatable tree per architecture, shipped two ways in v1 from the same bytes.**

```
harbor/
  bin/harbor            launcher (shell script; resolves its own location)
  bin/harbor-shell      the GTK shell (Python source, runs on system python3)
  bin/harbor-jail       sandbox helper
  bin/harbor-wl-helper  Wayland idle and frontmost-app helper
  bin/uv, bin/uvx       for the Google Workspace connector
  lib/                  Harbor's own libgtk4-layer-shell and its typelib
  backend/.venv/        bundled CPython 3.13 and locked dependencies, precompiled
  backend/service/      the service
  engine/               llama-server, its backend plugins beside it, the test model
  share/                desktop entry, icons, metainfo, D-Bus service, GNOME extension
```

1. **The release archive**, `Harbor-<version>-<build>-linux-x86_64.tar.xz`, with an install script
   that installs per user under `~/.local/share/harbor` with no root. It cannot install an
   AppArmor profile, so on Ubuntu it sandboxes with form B (section 8).
2. **Native packages** built from that tree with nfpm: `.deb`, `.rpm`, and an Arch package, in
   signed apt and dnf/zypper repositories, plus an AUR recipe. These declare the system libraries
   the shell needs, which is the main reason to prefer them: `python3-gi`, pycairo
   (`python3-gi-cairo` on Debian and Ubuntu, `python3-cairo` on Fedora, RHEL and openSUSE,
   `python-cairo` on Arch), GTK 4, libadwaita 1.4 or newer, a Vulkan loader and driver,
   `bubblewrap`; and as recommendations PipeWire tools, Tesseract, `gocryptfs`, `ffmpeg` and KDE
   Connect. A Secret Service provider (GNOME Keyring, KWallet or KeePassXC) is a recommendation,
   not a library dependency: the service talks to it over D-Bus. gtk4-layer-shell is declared
   only where the distro packages it (Debian 13, Ubuntu 26.04 and later, Fedora, Arch,
   Tumbleweed). On Ubuntu 24.04, Mint 22, Pop!_OS 24.04, RHEL-family 10 and Leap 16 the tree's
   own copy in `lib/` is used. Two package sources disagree about Ubuntu 25.04 and 25.10, so the
   `.deb` does not declare it there; the run-time rule in section 4 picks the system copy if one
   is present. The `.deb` also installs the AppArmor profile that form A needs (**as built:** not
   yet; `SHIP_APPARMOR_PROFILE = False`). **As built:** the three packages are made and tried in CI,
   but no repository, signing key or AUR recipe exists yet; those wait for the owner (RELEASE.md).
3. **A Flatpak, after v1, as a reduced sandboxed edition.** It brings its own GTK, so it is the
   answer for old LTS releases. Bubblewrap cannot run inside it; tool sandboxing there, the GNOME
   extension, FUSE and the GPU are confirmed only on a real build (section 14).

Not used: AppImage (it cannot declare or bundle the GTK and PyGObject the shell needs), Snap
(classic confinement review, and the same GTK problem).

The bundled Python is python-build-standalone, whose builds need glibc 2.17. The tree's floor is
glibc 2.28, set by the manylinux_2_28 wheels in the lock and by the manylinux_2_28 container that
builds `harbor-jail`, `harbor-wl-helper` and `llama-server`. Every listed distro is well above it.
Linux gets its own lock and toolchain files; the macOS ones are hashed together in `locks.json` and
adding to them would invalidate every Mac build. Bundled wheels carry their own libraries
(OpenSSL among them), so a security fix in one means a full tree rebuild.

Updates come from the package manager for native packages and from `harbor update` (download,
verify signature, swap the `current` link) for the archive. There is no in-app updater daemon.

## 10. Changes the shared service needs

The port is mostly new files, but these existing behaviours are wrong on Linux today and each
would break silently. M0 fixes the rows that need no later piece; the rest land with the
milestone that owns them.

| Where | What happens on Linux today | Fix | When |
|---|---|---|---|
| `setup/guide.py`, `config/__init__.py`, `config/provider_credentials.py` | `platform.machine() == "x86_64"` means "Intel Mac": every x86-64 Linux PC gets Intel-Mac behaviour (including five-minute credential reuse); aarch64 Linux is told to install oMLX. The Rosetta test reads `sysctl`, fails and falls through to the same branch | `platform/info.py` with explicit facts | M0 |
| `inference/throughput.py` | The chip name comes from `sysctl`, which fails, so every machine gets the cautious `unknown` speed class: budgets stay safe but far too long on a fast GPU | Speed class from the stored self-test result for the chosen device | M5 |
| `setup/hardware.py` | `sysctl` fails: RAM reads 0, the chip "Apple silicon"; setup says it could not read memory, rates every model "good", and re-runs `sysctl` on every status request | Linux detector (`/proc/meminfo`, sysfs, engine device list) | M0 |
| `config/provider_credentials.py`, `config/keychain_legacy.py` | Cloud keys are read only through `/usr/bin/security`, so every cloud request fails; no service route can save a key | Secret Service backend and a save route | M0 |
| `config/google_tokens.py`, `gmail_source.py` | Refresh tokens stay in `~/.moe/gmail.json` (0600); the client secret is there on macOS too | Secret Service; no plain-file fallback | M0 |
| `skills/sandbox.py`, `documents.py`, `safety/shell_sandbox.py` | No `sandbox-exec`: skill tools, readers and `run_shell` run uncontained | Fail closed (M0); `harbor-jail` form A (M1), form B (M6) | M0, M1, M6 |
| `config/policy.yaml`, `safety/policy.py` | `full_access: true` default; tables lack Linux system paths and commands | Linux profile and safer default (section 8) | M0 |
| `proactive/cycle.py`, `mail_memory/runner.py`, `inference/power_tier.py`, `tools/system_control.py` | Idle from `ioreg`, power from `pmset`: idle reads "in use" forever and power "on AC", so the idle refresh never runs and nothing backs off on battery | `platform/linux/signals.py`: logind and UPower (M0); `harbor-wl-helper` for idle on other Wayland desktops (M4) | M0, M4 |
| `attention/detectors.py` | Works where `/etc/localtime` links into zoneinfo (all supported distros); no time zone where it is a copied file and `TZ` is unset | Fall back to `/etc/timezone` or `timedatectl` | M0 |
| `inference/local_peer.py`, `attributed_transport.py`, `bundled_peer.py`, `harbor_reset.py`, `personal_style.py` | Read Darwin kernel structures through `libproc`, or run `lsof` to attest oMLX | `platform/linux/peers.py` (M0); engine trust over the engine socket (M5) | M0, M5 |
| `parent_watch.py`, `harbor_reset.caller_is_parent_app` | The parent read fails: the watch turns off, so an orphaned service keeps running; Reset Harbor refuses every caller | Launch-frame identity, `PR_SET_PDEATHSIG` (section 3) | M1 |
| `credential_pipe.py` | Rejects unknown frame fields; its `pid` is the service's own | Version 2 frame | M1 |
| `main.py` (`_require_harbor_app`), `harbor_reset.py`, `proactive/api.py`, `assistant/daily_workspace_api.py` | App-only checks compare the client and server to `127.0.0.1`; on a Unix socket they are `None`, so every app-only route (Full access, reset) answers 403 | Peer identity from the protocol subclass, compared with the launch frame | M1 |
| `local_http.py` (`browser_request_problem`) | Refuses a request with no loopback `Host` | Shell sends `Host: 127.0.0.1:8765`; guard unchanged | M1 |
| `engine/mode.py`, `engine/manager.py`, `engine/runtime.py` | Any bundled engine is "unsupported" (`minimum_macos` against an empty string); the manager runs one oMLX process on TCP | Platform-keyed compatibility (M0); multi-process manager (M5) | M0, M5 |
| `main.py` | Gmail sync starts only with the local-engine profile or cloud-parity mode | One provider sync loop, always on | M4 |
| Every `hub.has_subscribers` use (outbox, mail memory, proactive cycle and more), and `text_me.py`, whose flush waits for `outbox.app_connected` | Refuse or stall when no app is subscribed | In-service executors and providers; the gate stays only for notifications | M4 |
| `assistant/hub.py` delivery receipts | A failed delivery returns false so the service retries; on Linux neither the daemon nor the portal confirms a notification was shown | Treat an accepted call as delivered; retry D-Bus errors twice, then put it in the card | M4 |
| `google_calendar_source.py` | Never writes Day's calendar receipt, so Day shows Calendar as not current; scope is read-only | Write the receipt after each refresh; add the write path | M4 |
| `attachment_save.py` | The folder check uses `F_GETPATH`, which Linux lacks, so every save stops before writing; the quarantine mark would fail next | Verify the folder through `/proc/self/fd`; record origin in `user.xdg.origin.url` | M4 |
| `mail_auth.py` | Only Gmail's authentication header is trusted | Per-provider trusted servers, default "unauthenticated" | M4 |
| `tools/timers_alarms.py`, `tools/notes_write.py`, `tools/speech_tools.py` | Timers fire but the `osascript` alert fails silently, so no alert and no sound; notes and speech raise `FileNotFoundError` | Platform notifier and notes provider (M4), TTS backend (M6) | M4, M6 |
| `tools/browser_history_tools.py` | Requires a snapshot for exactly Safari and Chrome | Versioned snapshot per Linux browser | M6 |
| Tool descriptions, refusal strings, tests | Say "Full Disk Access", "System Settings", "on this Mac", "Apple Reminders" to the person and the model | A wording layer keyed by platform; changed descriptions re-benchmarked, since the tuned model was trained on Mac wording | M0 |

Hard-coded folder names (`~/Desktop`, `~/Downloads`) are replaced by `xdg-user-dirs` lookups,
which also handles localised folder names. The subsystem files list smaller changes.

## 11. Setup on Linux

The Mac's onboarding steps are Model, Permissions, Google, About you, You, How to use and Get
more. On Linux, About you, You (the choice of tabs) and How to use carry over unchanged. The rest
change:

- **Model** runs the engine self-test, shows the measured result ("Radeon 780M, 24 tokens a
  second") and the recommended model, or recommends a cloud provider and says why.
- **Permissions becomes This computer:** desktop, session type, surface rung, hardware, the hotkey
  (registered and shown), and "What Harbor can reach" in three plain tiers: what the person's
  account can already read (Linux has no per-app permission, said in one row); what the system
  asks about when used (screen capture, global shortcut, autostart); what Harbor detected or did
  not (keyring, notification server, tray, microphone, sandbox form). On GNOME it offers the
  extension and says a log-out is needed.
- **Google becomes Accounts:** Google (with the consent sets in section 6), Microsoft, IMAP,
  CalDAV. Harbor detects GNOME Online Accounts, Evolution Data Server and KDE Connect and offers
  them; it does not read them unasked. New here: picking the Markdown notes folder and pairing an
  Android phone through KDE Connect, both skippable.
- **Get more becomes Voice and extras:** optional downloads with their sizes (speech model,
  voices, OCR, the NVIDIA pack).

With no network on first run, setup finishes the steps that need none (the self-test uses the
shipped test model; This computer, About you, You, How to use, the notes folder), says that
answering needs a model download or a cloud provider, and resumes when the network returns. Every
missing piece is named with the command to add it on this distro.

## 12. Proving it works

"Everything works" is defined as: every feature in the subsystem files is in exactly one of four
states on every supported desktop (works, works with a stated limit, hidden with a reason, or
dropped) and an automated test or a named manual check backs that state. A row marked "later"
counts as hidden with a reason in v1, and the reason names what it waits for.

| Layer | What | Where it runs |
|---|---|---|
| 1. Shared logic vectors | The Swift pure-logic checks (`DisplayGeometryChecks`, `NotchDayChecks` and the rest) export their cases as JSON. The Python ports must produce the same outputs. | macOS CI writes, Linux CI reads |
| 2. Service suite on Linux | The existing Python tests on `ubuntu-24.04`, each classified once in a manifest as run, skip (Darwin-only, with reason) or port. New code may not add an unclassified test. | Every pull request |
| 3. Fakes for the desktop | `python-dbusmock` for Secret Service, logind, UPower, NetworkManager, KDE Connect, the notification server and the portals. Dovecot and Radicale for accounts. A local fake OpenAI-style server for cloud mode. Hostile files for the readers and canaries for the sandbox. | Every pull request |
| 4. Shell under real compositors, headless | The shell opens the card, takes focus, closes and reports geometry under sway headless and Xvfb with a window manager; weston headless, KWin's virtual backend and GNOME nested inside headless sway run nightly. **As built:** no job runs weston. GNOME Shell runs the extension's checks on every pull request (GNOME 46, and GNOME 50 in a container). KWin 5.27 drives the card with layer-shell on every pull request, in the shell workflow's `kwin` job, which is required; typed keys are not covered there, as KWin 5.27 gives a program like wtype no keyboard. The distro job also opens the packaged window on GNOME Shell and KWin. An AT-SPI client checks names and roles in the card. | Every pull request for sway and Xvfb; nightly for the rest |
| 5. Distro matrix | The built packages are installed in containers of each supported distro. `harbor doctor` exits with its "reduced desktop" code and names each missing piece; a cloud-mode Ask goes to the fake server. | Nightly and on release candidates |
| 6. Engine | The CPU path runs with a tiny model (tool call, thinking off, embeddings). Vulkan runs on the software rasteriser only, which proves the plugin loads and nothing about GPUs. | Every pull request |
| 7. Real hardware | A manual matrix before each release, with the open list in section 14 as its checklist. | Release candidates |

What CI cannot do: use a real GPU, a real keyring prompt or a tray host, or prove GNOME; the
nested GNOME job is unproven until its first green run. The real-hardware layer covers one NVIDIA,
one AMD and one Intel GPU machine, a CPU-only x86-64 machine, a hybrid-graphics laptop and an
aarch64 machine; GNOME 46 and the newest GNOME with and without the extension, KDE, COSMIC, one
wlroots compositor and one X11 desktop. There it also checks Orca reading the card, keyboard-only
use, IBus and Fcitx5 candidate windows in the card, and HiDPI placement
(fractional scaling on Wayland, `GDK_SCALE=2` on X11).

`harbor doctor` is part of the product: it prints the capability probe (surface rung, tray,
hotkey, keyring, sandbox form, runtime directory, engine devices, audio, delegated cgroup
controllers) and is what a bug report attaches. The existing required checks are left alone;
Linux gets its own workflow and becomes required only after it has been green for a while.

## 13. Milestones

Each one ships something a person can use and has an exit test. Section 10's "When" column says
which shared-service fixes land where.

| | Delivers | Exit test |
|---|---|---|
| **M0 Service on Linux, cloud mode** | Platform layer skeleton; the section 10 rows marked M0, including the provider-key store and save route and fail-closed sandboxing; Linux CI running the service suite. `harbor-service` plus a terminal Ask over the developer listener. | Service suite green on Ubuntu 24.04; a cloud Ask round-trips (fake server in CI, a real provider by hand) with its key saved through the new route; no plain-text secret on disk |
| **M1 The card, everywhere** | `harbor-shell` on the floor rung: plain window, tray, hotkey, `harbor ctl`, Ask tab. Unix-socket transport, version 2 frame, new parent check. `harbor-jail` form A and its probe. | Opens and answers under sway, weston and KWin headless and Xvfb; a skill runs under form A where bubblewrap works and is refused where no form passes; security review of the transport |
| **M2 Notchless** | Layer-shell backend (with Harbor's own library where needed), focus policy, the fade; X11 backend; surface logic ports. | Geometry vectors match Swift; the card opens from the hotkey and `harbor ctl` under sway and Xvfb in CI and on KDE by hand |
| **M3 GNOME** | The extension: placement, edge, panel button, keybinding. | One code base works on GNOME 46 and the newest release, or the releases it misses are named and get the floor; stock GNOME still passes M1's test |
| **M4 Your data** | Providers: Gmail read and send, Graph, IMAP and SMTP, Google Calendar write, CalDAV, Google Tasks (the existing reader and writer), Markdown notes, contacts. In-service executors. Brief, Day and Ideate tabs, with the Brief and Day client logic ports. Notifications with actions. Attachment reading through `harbor-jail`. `harbor-wl-helper`. | Brief and Day logic matches the Swift vectors and renders from a fixture account; a send and a calendar write complete against test servers with confirmation. Graph may slip without blocking Gmail and IMAP. |
| **M5 Local engine** | First, record the merged checkpoint (or rerun the merge). Then llama-server packs, process manager, engine socket trust, device self-test, model download, GGUF of the tuned model, embeddings, vision. | Engine smoke, qualification and tool bench pass for each quant on one NVIDIA, one AMD, one Intel and one CPU-only machine, within the agreed margin of a recorded Mac baseline, and the tuned quant is compared with the base model |
| **M6 The rest of the desktop** | System tools per desktop, `harbor-jail` form B, voice in and out, OCR, Look, Meet, Search, browser extension, history and Study, KDE Connect texts and Text me, vault, the GNOME extension's window list. | Every tool is in one of the four states on every desktop, enforced by the capability manifest; form B keeps a sandboxed command off the session bus, the keyring socket and Harbor's sockets on an Ubuntu archive install |
| **M7 Release** | Packages, signed repositories, AppArmor profile, install script, release-page layout, `harbor doctor`, docs. | Distro matrix green; a clean install on each family answers a first cloud Ask in under ten minutes |

M0 to M3 need no model work and no account work beyond a cloud key. M4 and M5 are independent of
each other and can run in parallel after M1. Until form B lands in M6, an archive install on Ubuntu
refuses skills, reads only plain-text and HTML attachments, and asks before each command.

## 14. What is not yet proven, and open decisions

Documentation and upstream source were checked for every mechanism above (section 15). These
remain unproven until someone runs them:

- **Surface.** Focus hand-off between `exclusive` and `on_demand`, per compositor (niri in
  particular). Fullscreen layering, and fullscreen detection, on Hyprland, labwc, river, Wayfire
  and COSMIC. Whether the 2 px sensor or a top panel on the same layer gets the pointer. Harbor's
  own gtk4-layer-shell next to the distro GTK 4 on the five distros that lack it, and the ctypes
  load inside a `Gio.Application`. Layer-shell in Cinnamon's Wayland session. One extension code
  base for GNOME 46 to 51, and the extension over fullscreen windows. The tray on COSMIC and bars
  other than Waybar; notification action buttons; portal dialogs opened from a layer-shell card.
  GlobalShortcuts in a tagged niri release, and on Hyprland and KDE beyond secondary sources.
  PyGObject frame pacing on a weak iGPU at 4K.
- **Access and input.** Orca and keyboard-only use of the card; IBus and Fcitx5 candidate windows
  on each layer-shell compositor and on X11; right-to-left mirroring; HiDPI on X11
  (`GDK_SCALE=2`) and fractional scaling on Wayland.
- **Transport and security.** `SO_PEERCRED` through a uvicorn protocol subclass. Form B of
  `harbor-jail`: that Landlock plus the seccomp filter keeps a sandboxed tool off the session bus,
  the keyring socket, Harbor's sockets and the X server's abstract socket, that ordinary commands
  still work with `AF_UNIX` refused, and which Landlock version each distro has. Which executable
  Ubuntu's AppArmor rule must name for form A, and whether stock Ubuntu already ships a
  bubblewrap profile. `/proc/self/fd` in a non-dumpable process. SecretStorage against
  gnome-keyring, oo7, KWallet and KeePassXC, including a locked keyring at autostart. Whether the
  packaged gocryptfs prints its master key. Every Flatpak statement in section 9. Native
  messaging from Snap and Flatpak browsers.
- **Engine and hardware.** NVK on Kepler and newer, per generation. Intel integrated graphics per
  generation, including hasvk; AMD integrated graphics with default memory limits. CPU-only
  decode and prefill speed, with and without AVX2, on a 3,000-token tool prompt. Minimum Mesa and
  NVIDIA driver versions. The CUDA pack beside the Vulkan pack, and its first-load compile time on
  Maxwell, Pascal and Volta. Behaviour with no Vulkan loader (release builds log nothing). The
  15-second self-test limit on slow machines. The weights and KV split at 6 and 8 GB of VRAM. The
  tuned model as GGUF: tool calls, thinking on and off, vision, Brief safety, and the comparison
  with the base model.
- **Apps.** KDE Connect's SMS D-Bus methods across versions (Ubuntu 24.04 ships 23.08); KDE
  Connect and EDS packages on Leap 16. Whether a text the phone sends to its own number reaches
  the person (Text me). Speech-to-text latency on CPU; which sherpa-onnx version to
  pin (before 2.0 Kokoro needs GPL espeak-ng data; 2.x has reported number-reading errors);
  Moonshine sizes. The Screenshot portal's active-window option. Tools in section 6 not yet run
  against upstream: `wpctl`, MPRIS, BlueZ, NetworkManager, speech-dispatcher, `plocate`, `grim`
  and `slurp`, PipeWire monitor capture, `xdg-email`, and Graph's Mail.Send, Contacts and Tasks
  consent.

Open decisions: the application id; release asset names and where the tarball's signature lives,
given the release page's one-asset rule, and which release environment holds the OpenPGP key;
whether the GNOME extension is also published on extensions.gnome.org; whether to add a Gmail
triage choice (`gmail.modify`, a second restricted scope); Google verification of the built-in
client and Microsoft publisher verification for Graph.

## 15. How this design was checked

- Eleven subsystems were mapped against the code at `afe1e35` and researched against upstream
  sources: documentation, protocol specifications, source code and release notes.
- Three complete architectures (GTK, Qt, web) were written independently and compared.
- Seventeen independent reviewers then checked about 1,000 individual claims across these twelve
  files against the code and primary sources. About 600 held. About 400 were corrected or moved to
  "not yet proven". The corrections are applied in this page and the subsystem files.
- A correction rate that high means errors certainly remain.
- After 18 pull requests landed (Harbor 0.1.8 to 0.1.10, `1b8499a`), readers compared the twelve
  files with the new code and reviewers checked each finding. 79 statements were out of date and
  were corrected, and answers were added for the features that landed in that time.
- None of it has run on Linux. M0 is where that starts.

## Subsystem detail

- [Surface, windows, hotkeys, tray](subsystems/surface-ui.md)
- [Mail](subsystems/mail.md)
- [Messages, contacts, phone link](subsystems/messages-contacts-phone.md)
- [Calendar, reminders, notes](subsystems/calendar-reminders-notes.md)
- [System tools and the command sandbox](subsystems/system-tools.md)
- [Engine, models, hardware](subsystems/inference-engine.md)
- [Credentials, vault, permissions, trust](subsystems/security-credentials-vault.md)
- [Build, packaging, lifecycle](subsystems/build-packaging-lifecycle.md)
- [Voice, vision, screen, documents](subsystems/voice-vision-screen.md)
- [Browser, Study, Ideate, nodes](subsystems/browser-study-ideate-nodes.md)
- [Activity, power, notifications](subsystems/activity-power-notifications.md)
