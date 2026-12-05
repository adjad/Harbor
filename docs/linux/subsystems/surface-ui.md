# Surface, windows, hotkeys, tray

This page covers everything the person sees and touches before any answer appears: the card, the
status icon, the keys and pointer gestures that open it, the other windows, notifications, and the
shell process that owns them. The outcome: on Linux the shell is a GTK 4 program in Python that draws
the notchless card on every desktop that allows it, and falls back to a plain window on the rest.
Cross-cutting choices (processes, transport, toolkit, packaging) are in [../DESIGN.md](../DESIGN.md);
this page does not repeat them.

## Today on macOS

The Swift app is a thin native shell around the loopback Python service. `AppDelegate.swift` (about
3,900 lines) owns everything visible. All paths below are under `app/Sources/HarborApp/` unless noted.

- **One panel.** `OverlayPanel.swift` is a borderless, non-activating `NSPanel` hosting SwiftUI
  (`OverlayView.swift`, `OverlayModel.swift`). Its tabs are Ask, Brief, Day, up to two of Meet, Study
  and Ideate, plus a Research mode of Ask. Settings has five sections inside the panel (General,
  Brief, Models, Privacy, Advanced; Voice, Power and Google were merged into them, and Advanced is
  six groups that start closed) (`QuickSettingsView.swift`, `QuickSettingsText.swift`); there is no
  Settings window.
- **Skins.** `Theme.swift` computes the accent, selected fill, raised card and orb colours from a
  chosen skin (Classic, Daybreak, Tide, Dusk) and an optional animated water decal across the panel
  (`SkinDecal.swift`), chosen in Settings > General > Look. The decal is off by default and stops
  under Reduce Motion. The surface stays black under every skin.
- **Three styles, one used on Linux.** `DisplayGeometry.swift` picks `.notch`, `.menuBar` or
  `.floating` per display. Only a built-in display with no camera housing gets `.menuBar`; every
  external monitor gets the drawn `.floating` capsule. Only one display hosts Harbor: the built-in
  one, else the first.
- **`.menuBar` numbers.** Nothing is drawn at rest; the collapsed window is a 64 by 12 point seed that
  ignores the mouse. The card is 640 wide (840 when the Brief and Day show two columns and the work
  area is 800 or more once a 12 point margin is taken off each side), hangs 8 points under the menu
  bar, has 24 point corners on all four sides, and is at most as tall as the space from its top down
  to 12 points above the screen's bottom edge (`maxPanelHeight`). That is measured to the screen
  edge, not to the work area, so a bottom Dock does not shorten it.
- **Three ways to open.** The pointer pushed into a 240 by 4 point strip at top-centre (a global
  `mouseMoved` monitor, 0.2 second dwell, `HoverIntent` rules); a click on the status item; four
  Carbon hotkeys in `GlobalHotKey.swift` (Option+Space, Option+Shift+Space, Option+Shift+L,
  Command+Shift+F). The keys are fixed in code. There is no rebinding.
- **Reveal.** A `CALayer` mask grows from the seed to the card on `NotchSpring` and `RevealMotion`
  spring samples. Content fades in after 0.07 seconds.
- **Focus.** `PanelKeyPolicy.swift` makes Harbor frontmost on an asked-for open and hands the keyboard
  back to the previous app on close. `OverlayTransition.swift` serialises bar, chat, search and hidden.
  The card closes 5 seconds after the pointer leaves or focus moves, unless a hold applies (pin, typed
  input, voice, an answer in flight and others).
- **The status item** is the only visible anchor. It carries working (a 1 second pulse), ready, due
  count, not-set-up and a download ring (`MenuBarStatus` in `DisplayGeometry.swift`).
- **Other windows.** A titled Harbor window (`HarborWindow.swift`: chats, Today, Memory, Research), a
  first-run window (`Onboarding.swift`, `FirstRunSetupView.swift`), and a second panel for Smart Search
  (`SearchPanel.swift`).
- **Wire.** The app talks JSON and server-sent events to `127.0.0.1:8765`. `BackendTrust.swift` checks
  the listener before every request (`lsof`, `proc_pidinfo`) and adds `X-Harbor-App-Key`.
  `service/local_http.py` enforces the key and a loopback `Host`. The service also drives the app as an
  actuator over the hub stream (`service/assistant/hub.py`).
- **Checks.** `tests/DisplayGeometryChecks.swift` holds 28 placements (11 notched, 3 with a forced
  style, 7 notchless, 7 monitor) plus hover and width cases. `scripts/test_display_geometry.sh` compiles the whole app for
  macOS 14 to run them.

About 73% of the Swift is bound to SwiftUI or AppKit and is written again in GTK. About 18% is
Foundation-only logic and is ported to Python.

## Decisions

The State column uses the four states from DESIGN section 12: works, works with a limit, hidden when
unavailable, dropped. It gives the state on the best desktop for the feature. Where a feature is
missing on a particular desktop (edge push on stock GNOME, the status icon with no tray host), the
"By desktop" table below is the per-desktop answer.

| Feature | macOS today | Linux | State |
|---|---|---|---|
| Collapsed state | Undrawn 64 by 12 seed, ignores mouse | Card surface unmapped; nothing drawn, nothing takes input | works |
| Card geometry | 640 or 840 wide, 8 below the bar, 24 point corners | Same numbers, ported unchanged; compositor offsets the card below a top bar | works |
| Card placement | One `NSPanel` at floating level on one display | Layer-shell overlay surface (KDE, COSMIC, wlroots family and any compositor where `is_supported()` is true); EWMH window (X11); GNOME extension places a toplevel; stock GNOME and unknown compositors get a centred window | works with a limit |
| Edge push | Global mouse monitor, 240 by 4 point strip, 0.2 s dwell | Per-output input-only strip, 240 by 2 px, `top` layer (layer-shell); XInput2 raw motion (X11); extension barrier (GNOME). None on stock GNOME | works with a limit |
| Reveal animation | `CALayer` mask on spring samples | Fixed-size transparent surface; rounded clip and input region animated on the same samples | works with a limit |
| Keyboard focus | Make key, remember previous app, hand back | Layer-shell keyboard mode driven by `PanelKeyPolicy`; `_NET_ACTIVE_WINDOW` on X11; extension activates on GNOME | works with a limit |
| Auto-collapse and holds | 5 s after pointer or focus leaves, holds | Same state machine, new event sources (GTK pointer and focus signals) | works |
| Full-screen handling | Dead code for `.menuBar`; panel uses a high level | Sensor on `top`, card on `overlay`. The protocol only says full-screen windows are "typically" on `top`, with order inside a layer undefined, so the sensor may stay live over full-screen video on some compositors (see Not yet proven 4) | works with a limit |
| Multi-monitor | One host display | Sensor on every output; card opens on the output that triggered it | works |
| Global hotkeys (Ask, Ask by voice, Look, Search) | Four fixed Carbon keys | GlobalShortcuts portal, then `XGrabKey`, then extension key (GNOME before 48), then compositor binding running `harbor ctl` | works with a limit |
| Hotkey rebinding | None | Through the portal's own dialog (`ConfigureShortcuts` on portal version 2 and later). On X11 Harbor needs its own key-capture row. Under a compositor binding the person edits the compositor's config. Defaults start at `Ctrl+Alt+Space` | works with a limit |
| `harbor ctl` | None | `harbor ctl ask\|voice\|look\|search\|toggle\|quit` over the session bus | works |
| Status icon | `NSStatusItem` with title text and pulse | Hand-written StatusNotifierItem and `dbusmenu`; state drawn into the icon | works with a limit |
| Status icon, no tray host | Not applicable | Setup says the icon is unavailable and names the hotkey | hidden when unavailable |
| Status icon menu | `NSMenu` with Edit and Window menus | `dbusmenu` with the Harbor items; Edit and Window menus not carried | works |
| GNOME extension | Not applicable | Optional; placement, edge sensor, panel button with count, key for GNOME before 48 | works with a limit |
| Tabs, pages, in-card keys | Ask, Brief, Day, wildcards; Command+1 to 5 | Same model; Ctrl replaces Command | works |
| Settings in the card (5 sections: General, Brief, Models, Privacy, Advanced) | SwiftUI rows over service endpoints | Same sections and endpoints, Advanced as six closed groups, and the map from old saved section names; rows tied to Mac features replaced | works with a limit |
| Skins (Classic, Daybreak, Tide, Dusk) | Colours computed in `Theme.swift` from the chosen skin | Four GTK CSS colour sets; the provider is reloaded when the skin changes | works |
| Water decal across the panel | Animated SwiftUI view, off by default | Not in v1; the Decal row is hidden | later |
| Brief email cards and the Emails board (Act now, This week, Whenever); Day's "emails and texts wait in the Brief" line | SwiftUI views over service data | GTK views over the same data; Send goes through the Linux mail provider and is hidden where none is connected | works |
| Rolling answers and Ask scroll position | `RollingMarkdown` reveals a checked reply over at most 2 s, off under Reduce Motion; Ask scrolls to the start of the newest reply (to the question when it is 280 characters or fewer) | Same rules on a `GLib` timeout over the laid-out text; follows the portal `reduced-motion` value | works |
| Harbor window fitted to the display | `HarborWindow.swift` fits the window to the visible area and pulls a saved frame back on screen | Same rule from the monitor's work area | works |
| Panel wording | `SurfaceLayout.placeName` says "the notch" only on a notch display, else "Harbor's panel" | Always the non-notch form | works |
| Onboarding and Harbor window | Titled windows, Dock reopen | `Adw.ApplicationWindow` toplevels (needs libadwaita 1.4 for `Adw.NavigationSplitView`), D-Bus activation; permission step replaced by detection | works |
| Smart Search panel | Second `NSPanel` | Second layer-shell surface, exclusive with the card; reading tiers are in the voice and screen file | works with a limit |
| Report a problem | Inline card, `NSSavePanel` | Inline card, `Gtk.FileDialog`, folder reveal over D-Bus | works |
| Notifications | `UserNotifications`, delivery receipts | `Gio.Notification` (daemon or portal); no delivery receipt | works with a limit |
| Theme, fonts, icons | Dark panel; SF Symbols | Dark card from the same tokens; window follows the portal colour scheme; Adwaita symbolic icons plus bundled SVG | works with a limit |
| Single instance, quit, login item | `SingleInstance` (in `PortGuard.swift`), Apple Events, Login Item | `Gio.Application`, `app.quit`, XDG autostart (Sway, Hyprland and niri need a config line) | works with a limit |
| Run in Terminal | Opens Terminal on a 0700 script | `xdg-terminal-exec`, then `x-terminal-emulator`; "Copy command" where neither exists | works with a limit |
| Voice, Look, Meet, Study entry points | Buttons and hotkeys | Same buttons and hotkeys; capture and reading live in other subsystem files | works with a limit |
| Notch and floating styles | `.notch`, `.floating`, debug override | Not ported; one style | dropped |
| Ideate tab | Wildcard tab: creative chat with four modes (brainstorm, refine, sketch, write) | Ported with the other tabs; same `/ideate` routes; shown when the service reports it can answer | works |
| Hybrid-notch full-screen probe | `FullScreenProbe`, `CGWindowList` | Not ported | dropped |
| Card blur and vibrancy | `NSVisualEffectView` | Solid surface | dropped |
| Move to Applications, translocation, Quit and Reopen | `MoveToApplications.swift` and others | Not ported | dropped |
| Automatic "sensitive window" refusal | Reads other apps' window titles | Not possible on Wayland; the person picks | dropped |

## How

### The shell program

`harbor-shell` is Python on the distro's `python3` with PyGObject, GTK 4, pycairo and
`gtk4-layer-shell`. It may import the standard library, `gi` and pycairo only (DESIGN section 3):
no httpx, aiohttp, python-xlib or dbus-fast. D-Bus from the shell is Gio; Xlib and XInput2 are
reached through ctypes. Four adapters sit behind one
interface each: `SurfaceBackend`, `EdgeSensor`, `HotkeyBackend`, `TrayBackend`.

```
harbor_shell/
  core/            ported logic: surface_layout, hover_intent, menubar_status, collapsed,
                   reveal_motion, overlay_transition, panel_key_policy, notch_tab, notch_page,
                   tab_memory, wildcard_tabs, notch_command, route, single_instance
  backends/        layer_shell.py  gnome_ext.py  x11.py  plain.py
  tray_sni.py      hotkeys.py      notify.py     settings_store.py
  views/           the GTK views (about 55,000 lines of SwiftUI are written again here)
extension/harbor-shell@<domain>/   GNOME Shell extension (JavaScript)
```

Backend choice at start-up, first match wins:

1. `Gtk4LayerShell.is_supported()` is true: `layer_shell`.
2. `XDG_CURRENT_DESKTOP` contains `GNOME` and the extension owns its bus name: `gnome_ext`.
3. The GDK display is X11 (not Xwayland): `x11`.
4. Otherwise: `plain`.

`harbor doctor` prints the choice. The C function is `gtk_layer_is_supported()`; upstream documents it
as true only on Wayland with a compositor that offers `zwlr_layer_shell_v1`, and says the first call
may block for one Wayland round trip. The Python typelib namespace is `Gtk4LayerShell` version 1.0
(upstream's example uses `gi.require_version('Gtk4LayerShell', '1.0')`). The Python spelling
`Gtk4LayerShell.is_supported()` follows the example's naming but has not been run here. The shell also
reads `Gtk4LayerShell.get_protocol_version()` (0 when unsupported) to know whether `ON_DEMAND`
keyboard mode exists (version 4 or later).

Library load order. `gtk4-layer-shell` must be linked before `libwayland-client`. Upstream's own
Python example does this inside the process: its first lines are `from ctypes import CDLL` and
`CDLL('libgtk4-layer-shell.so')`, before `import gi`. Harbor does the same at the top of the
`harbor-shell` entry script. Two details differ from the upstream line. The unversioned
`libgtk4-layer-shell.so` exists only in the `-dev` package; the runtime package
(`libgtk4-layer-shell0` on Debian) ships `libgtk4-layer-shell.so.0`, so Harbor loads the `.so.0`
name. There is no `LD_PRELOAD`: it leaks into every child process, and the in-process `CDLL` load
does the job.

Where the library comes from. gtk4-layer-shell is not packaged on Ubuntu 24.04, Linux Mint 22,
Pop!_OS 24.04, RHEL-family 10 or openSUSE Leap 16. Harbor ships its own build of
`libgtk4-layer-shell` and its typelib in the Harbor tree and loads that copy where the distro has
none; the system copy is used where the loader finds one (packaged on Debian 13, Ubuntu 26.04 and
later, Fedora, Arch and Tumbleweed; two package sources disagree about Ubuntu 25.04 and 25.10, so
the choice is made at run time, not per distro). When Harbor's own copy is used, the launcher adds
Harbor's `lib/girepository-1.0` to `GI_TYPELIB_PATH` for the shell so `gi` finds the typelib. The shell probes the library at start (`CDLL` load, then `is_supported()`); if the probe
fails it drops to the floor rung (a plain centred window). The bundled copy against each GTK 4
version is unproven (Not yet proven).

Service I/O. The shell reads the service over the Unix socket in DESIGN section 3 with
`http.client` over a socket connection (a small `HTTPConnection` subclass that connects to the socket
path, since `http.client` has no Unix socket support of its own), run on worker threads that hand
results to the GTK loop with `GLib.idle_add`. Server-sent events are read by hand: take only
`data: {json}` lines, stop at a JSON `type` of `done` or `error`, treat a stream that closes without a
terminal event as a dropped error, retry once only when the Swift `AgentSend.retryable` rule says the
server never ran the turn, keep the 600 second turn timeout. These rules are in `AgentSend.swift` and
`HarborClient.swift`. They are the rules for `POST /agent`. `POST /search` is a different stream: its
events carry the name under `event`, not `type` (`HarborClient.search`), so the Smart Search reader is
a second, small parser that stops at `event` of `done` or `error` and has a 60 second timeout.

### Ported logic and shared vectors

The Foundation-only types move to `harbor_shell/core/`, about 600 lines of Python:

| Swift | Python module |
|---|---|
| `SurfaceLayout` (`.menuBar` only), `DisplayMetrics`, `HoverIntent`, `MenuBarStatus`, `CollapsedPresentation` (all in `DisplayGeometry.swift`) | `surface_layout`, `hover_intent`, `menubar_status`, `collapsed` |
| `NotchSpring`, `RevealMotion` (`OverlayPanel.swift`) | `reveal_motion` |
| `OverlayTransition.swift`, hold sources from `OverlayModel.holdsOpenBesidesAnswer` | `overlay_transition` |
| `PanelKeyPolicy.swift` | `panel_key_policy` |
| `NotchTab.swift` (including `NotchTabMemory`), `WildcardTabs.swift`, `NotchPageDeck.swift` and `NotchPageDeckState.swift` state, `NotchCommand.swift` | `notch_tab`, `notch_page`, `tab_memory`, `wildcard_tabs`, `notch_command` |
| `HarborRoute.swift`, `SingleInstance` in `PortGuard.swift` | `route`, `single_instance` |

`SingleInstance` decides whether a second Mac copy yields, waits or asks, from bundle paths and
process ids. `Gio.Application` already gives one instance per application id, so `single_instance`
shrinks to the "another copy from a different folder is running" question, and may not be needed.

The Python side reads JSON written by macOS CI from the Foundation-only checks:
`tests/DisplayGeometryChecks.swift` (layout, hover, `MenuBarStatus`, `CollapsedPresentation`),
`OverlayTransitionChecks.swift` (also holds the `RevealMotion` and `NotchSpring` cases),
`PanelKeyPolicyChecks.swift`, `NotchTabChecks.swift`, `NotchCommandChecks.swift`,
`NotchPageDeckChecks.swift`, `WildcardTabsChecks.swift` and `PortGuardChecks.swift`
(`SingleInstance`). `NotchMotionChecks.swift` is not a source: it imports AppKit and QuartzCore and
drives a real panel. `HarborRoute` has no checks file today, so `route` has no shared vectors until
one is written. Several of these files import AppKit or SwiftUI and assert in place, so each needs
the export step in "Changes to existing code". Two cases differ on purpose and are marked
`linux_differs` in the export, not asserted equal: the edge zone (Swift centres it on the display,
the card on the work area; Linux anchors both to the same edge) and style choice (only `.menuBar`
exists).

The 0.2 second dwell used below is `SurfaceLayout.hoverDwell` for `.menuBar`. `HoverIntent.dwell` is
0.12 seconds, the value for a drawn bar, and is not used on Linux; the port reads the layout's
value, not the constant.

### Layer-shell backend (KDE Plasma, COSMIC, Sway, Hyprland, niri, labwc, river, Wayfire)

Any other Wayland compositor where `is_supported()` is true also lands here. Cinnamon's Wayland
session is not listed: Muffin is a fork of Mutter, Mutter does not offer layer-shell, and no source
found says Muffin does. The run-time probe decides: if `is_supported()` is false there, it takes the floor backend.

**The card.** One `Gtk.Window`, undecorated, transparent background, fixed size, about 840 by
`min(maxHeight, 1000)` logical pixels, where `maxHeight` is bounded by the monitor's work area (a deliberate difference from the Mac, which goes to 12 points above the screen bottom). It is a clip: the content keeps its measured height inside and
the animation draws inside the surface, so no configure round trip happens per frame.

```python
LayerShell.init_for_window(win)
LayerShell.set_namespace(win, "harbor-card")
LayerShell.set_layer(win, LayerShell.Layer.OVERLAY)
LayerShell.set_anchor(win, LayerShell.Edge.TOP, True)      # other edges False: centred
LayerShell.set_margin(win, LayerShell.Edge.TOP, 8)
LayerShell.set_exclusive_zone(win, 0)                      # sits below a bar, pushes nothing
LayerShell.set_monitor(win, monitor)                       # the output that triggered it
LayerShell.set_keyboard_mode(win, ...)                     # see Focus
```

Exclusive zone 0 means the compositor places the surface inside other surfaces' exclusive zones, so
a top bar offsets the card and no work-area query is needed. The card's input region is set to the
visible card rectangle every animation frame with `Gdk.Surface.set_input_region(cairo.Region(rect))`
(in PyGObject the rectangle is a `cairo.RectangleInt`; the surface comes from `win.get_surface()` and
exists only after the window is realised), so the transparent margin never takes clicks. Collapsed
means `win.set_visible(False)` after the close animation, not an empty region. GDK documents
`Gdk.Display.supports_input_shapes()` as always true on modern displays, so the old plan of mapping
the surface only while open, when it is false, is a guard that should never run.

**The edge sensor.** One `Gtk.Window` per output, 240 by 2 px, fully transparent, input only,
anchored to the top edge only (centred), on the `top` layer with exclusive zone -1. It is 2 px, not
the Mac's 4 points, on purpose.

```python
LayerShell.set_layer(w, LayerShell.Layer.TOP)
LayerShell.set_anchor(w, LayerShell.Edge.TOP, True)
LayerShell.set_exclusive_zone(w, -1)        # drawn at the true edge, over a bar
LayerShell.set_keyboard_mode(w, LayerShell.KeyboardMode.NONE)
LayerShell.set_namespace(w, "harbor-edge")
```

`Gtk.EventControllerMotion` `enter` starts the 0.2 second dwell (`HoverIntent.begin_dwell`); `leave`
cancels it. The ported `HoverIntent` keeps its armed flag (a pointer that stayed in the zone after the
card closed does not reopen it). The "no button held" rule needs no code: with a button down the
pointer stays grabbed by the surface it started on and never enters the sensor (Wayland behaviour;
not yet tested here). The Mac's "one point above the edge" workaround is not needed because the sensor
is a real surface. The sensor list follows `Gdk.Display.get_monitors()` (`items-changed`), and a change
cancels any dwell, as `displaysChanged` does today. If the compositor closes a layer surface when an
output goes away, the shell recreates it on the next `items-changed`. A strip on an output that has
another output above it is unreachable; the shell skips it.

The layer-shell text says full-screen surfaces are "typically" drawn on the `top` layer, and that the
order of surfaces inside one layer is undefined. That is the same layer the sensor is on, so the
design cannot assume the sensor goes dead over full-screen video. Whether it does depends on the
compositor (some hide `top` layer surfaces while a window is full-screen, some stack the full-screen
window above them). Fullscreen ordering is confirmed only for Sway, KWin and niri; it is not proven
for any other compositor. If the sensor stays live over full-screen
video, an edge push can open the card on top of the video. The planned answer is to measure it per
compositor (Not yet proven 4) and, where it stays live, to turn the sensor off when the compositor
reports a full-screen window (for example through `wlr-foreign-toplevel-management`, which is
unchecked here). The card, on `overlay`, is expected to show over full-screen windows when the person
asked for it by key or icon; that is not proven on every compositor.

### Keyboard focus

`PanelKeyPolicy` ports unchanged. Its answers drive `LayerShell.set_keyboard_mode`:

| Situation | Mode |
|---|---|
| Opened by key or icon; pointer inside the card | `EXCLUSIVE` |
| Pointer left, a hold keeps the card open (answer streaming, voice, pin) | `ON_DEMAND` (layer-shell protocol 4 or later) |
| The single "reveal without key" open (a permission page returning, a know-you offer) | `NONE` |
| Any press inside the card | back to `EXCLUSIVE` (`Gtk.GestureClick`) |

The mode is double-buffered and applies on the next commit, so it can change while the card is open.
The shell expects the compositor to return focus to the previous window when the surface unmaps, so
it keeps no "previous app" handle. The protocol does not require that; it is how the common
compositors behave and is checked per compositor (Not yet proven 1). A compositor on protocol 3
(phoc and Qtile, per the protocol page's support table) has no `ON_DEMAND`;
`Gtk4LayerShell.get_protocol_version()` says which case applies. `ON_DEMAND` needs protocol 4; on 3
the shell uses `EXCLUSIVE` while the card has focus and `NONE` otherwise. Why not `EXCLUSIVE` the whole time: holds last up to 600 seconds while an answer
streams and would block typing in every other app.

X11: before opening, read the root `_NET_ACTIVE_WINDOW` and store it. On close, send a
`_NET_ACTIVE_WINDOW` client message (source indication 2) for the stored window. On GNOME the
extension calls `Main.activateWindow` on open; Mutter restores focus on hide.

### Reveal animation

Layer-shell and X11 can resize or clip a surface but not mask it, so the `CALayer` mask becomes a
custom `Gtk.Widget` (`CardClip`). It holds the content at full measured height and, in
`snapshot()`, calls `push_rounded_clip` with a rectangle `(width(t), height(t))` anchored top-centre
and a corner radius going from 6 (the seed) to 24. Per frame it also updates the input region.

The samples are the ones `RevealMotion` produces today, driven by `add_tick_callback` on the frame
clock, sampled every 1/120 s. Open: `NotchSpring.open` is a response of 0.5 s played at speed 1.2, so
its response is 0.5 / 1.2, about 0.417 s (the 1.2 is a speed, not a tail), damping 0.7, damped
further so it overshoots by at most 1 point, ending when what is left is under 1 point of travel.
Close: response 0.35 s, damping 1, settled to 0.002 of travel. Port `NotchSpring.position(at:)`,
`capped(overshoot:)` and `settleTime(tolerance:)` as they are; the vectors cover them. Content veil: fade in from 0.07 s over 0.16 s;
close fades in 0.05 s and hides layers at 0.08 s. A shrink waits 0.4 seconds and applies to the clip,
not the surface. Reduce Motion (portal key `org.freedesktop.appearance` `reduced-motion` = 1) applies
every change at once. On X11 with no compositing manager the card opens at once with square corners.
There is no compositor animation hint to use; the frame clock follows the display refresh and Harbor
cannot ask for a frame rate range.

### Auto-collapse and holds

`OverlayTransition` and the hold list port to `core/overlay_transition.py` and `core/holds.py`. New
event sources:

- pointer leave: `Gtk.EventControllerMotion` `leave` on the card;
- focus lost: `notify::is-active` on the window (on layer-shell this follows keyboard enter and
  leave; on X11 and the GNOME toplevel it follows the window manager's active window);
- either starts a 5 second `GLib.timeout_add` (the Mac's `autoCollapseDelay`).

Holds are booleans summed in the model, as `OverlayModel.holdsOpenBesidesAnswer` does: pin, typed
input, a message draft, voice, setup card, report card, a Day or Study field or job, know-you, a file
dialog in flight (`Gtk.FileDialog`), a tray menu open (`dbusmenu` `AboutToShow` seen within the last
few seconds), an answer in flight (up to 600 s, then 60 s of reading time).

`stepAside()` stays: opening the Harbor window closes the card first, because the card is on the
overlay layer. `lowerForQuestion` (the 120 second drop to normal level for a permission dialog) is
removed; Linux has no such dialog. Portal dialogs (file chooser, screenshot picker) should appear
above the card; where a compositor stacks them below it, the shell hides the card while the dialog is
open. This is untested.

### X11 backend (Xfce, MATE, Cinnamon on X11, i3 and other tiling window managers, Plasma X11)

Used only on a real X11 session, not Xwayland. The shell calls Xlib and XInput2 through `ctypes`
against `libX11` and `libXi` (python-xlib is outside the standard library and is not used).

- **Window.** Undecorated `Gtk.Window`. Once mapped, take the id from `GdkX11.X11Surface.get_xid()` and
  set `_NET_WM_WINDOW_TYPE` to `_NET_WM_WINDOW_TYPE_UTILITY` (a dock does not take keyboard focus),
  `_NET_WM_STATE` to `ABOVE`, `STICKY`, `SKIP_TASKBAR`, `SKIP_PAGER`, and `WM_HINTS` input true. Not
  override-redirect: it skips the window manager and gets no focus. The EWMH text says `ABOVE` is
  "mainly meant for user preferences" and should not be used by applications, and says
  `SKIP_TASKBAR` and `SKIP_PAGER` should not be set when the window type already says the same.
  Window managers may therefore ignore them; this is the X11 part of Not yet proven 11.
- **Position.** `XMoveWindow` to `(monitor.x + (monitor.w - card_w) / 2, work_area.top + 8)` from
  `_NET_WORKAREA` and RandR, for the monitor under the pointer.
- **Corners.** Transparent corners need a compositing manager (`_NET_WM_CM_S<n>` has an owner).
  Without one the card is drawn square and opens without animation.
- **Hotkeys.** `XGrabKey` on the root window, once per lock-mask variant (none, NumLock, CapsLock, both).
- **Edge sensor.** Select `XI_RawMotion` on the root window through XInput2. A raw event carries only
  device-native valuator data, with no root or window coordinates (the XI2 protocol puts those in
  device events, not raw events), so each raw event is only a prompt: on it, call `XIQueryPointer`
  (or `XQueryPointer`) and fire when `y <= monitor_top + 1` and `x` is within 120 px of the monitor
  centre. Raw events keep arriving while the pointer is pinned at the edge, which is why they are
  used. Fallback if XI2 is missing: poll `XQueryPointer` every 33 ms while armed (a fast flick can
  skip a 2 px zone at that rate).
- **Full screen.** Watch `_NET_ACTIVE_WINDOW` and the active window's `_NET_WM_STATE`; switch the
  sensor off while it is full-screen. A key or icon open still raises the card with `ABOVE`; whether
  that stacks over a full-screen window depends on the window manager.

### GNOME Shell extension (`harbor-shell@<domain>`)

Mutter has no layer-shell, no client positioning (xdg-shell has no position or always-on-top
request) and no pointer position for clients. The extension supplies those on GNOME and nothing else.
It contains no logic of its own and is optional.

- **Files.** Plain JavaScript (no TypeScript, no build step). `metadata.json` with `shell-version`
  listing only the releases that have been tested. The target is GNOME 46 and newer; covering 46
  through 51 from one code base is an M3 exit criterion, and a release not covered gets the floor.
  `extension.js` is an ES module with `enable()` and `disable()` that create and
  destroy everything (the review guidelines require every signal connection to be disconnected in
  `disable()`). The guidelines forbid bundled binaries and libraries and say external scripts and
  binaries are strongly discouraged; Harbor's extension spawns nothing, which keeps it clear of both.
- **Placement.** Watch `global.window_manager` `map`. Find the card window by its title (a fixed
  title such as "Harbor card"), not by app id: a `Gtk.Window` in a `Gio.Application` takes the
  application's id as its Wayland app id, so the card, the Harbor window and onboarding all share
  one. (GDK has `gdk_wayland_toplevel_set_application_id` for a per-window override; not tried.) Then
  call `move_frame(true, x, y)` from the monitor work area, `make_above()`, `stick()`, and keep it
  out of the overview and Alt-Tab (not yet verified). On `PlaceCard` from the shell, position then
  `Main.activateWindow(window)`.
- **Edge sensor.** Per monitor that has no monitor above it, a `Meta.Barrier` on the top edge or a
  2 px reactive actor in `Main.layoutManager.addTopChrome` with fullscreen tracking, with the pressure
  and timeout design Shell's own hot corner uses. Hidden while
  `global.display.get_monitor_in_fullscreen(i)` is true.
- **Key for GNOME 46 and 47.** These have no GlobalShortcuts portal. Either the extension's
  keybinding, `Main.wm.addKeybinding(name, settings, Meta.KeyBindingFlags.NONE,
  Shell.ActionMode.NORMAL, handler)`, or a Custom Shortcut (Settings > Keyboard) running
  `harbor ctl ask`.
- **Window list.** The extension will supply a window list for the window tools later (M6); the
  card does not need it.
- **Panel button.** `PanelMenu.Button` in `Main.panel`'s right box: the Harbor icon plus an
  `St.Label` with the due count. GNOME can show text beside an icon; StatusNotifierItem cannot.
- **Bus contract** (proposed; owned by the extension, name `org.harbor.Shell`, exported with
  `Gio.DBusExportedObject`):

| Direction | Member | Data |
|---|---|---|
| extension to shell | `EdgeTriggered(i monitor)` | monitor index |
| extension to shell | `HotkeyActivated(s id)` | `ask`, `ask-voice`, `look`, `search` |
| shell to extension | `PlaceCard(i monitor)` | place and raise the card |
| shell to extension | `SetStatus(s state, i count, d progress)` | drives the panel button |
| shell to extension | `WorkAreas() -> a(iiii)` | x, y, width, height per monitor |

- **Per-release cost.** Extension APIs change each GNOME release. CI runs the extension in a nested
  session per supported release: `dbus-run-session gnome-shell --devkit --wayland` on GNOME 49 and
  later (it needs the separate `mutter-devkit` package), and `dbus-run-session gnome-shell --nested
  --wayland` on GNOME 48 and earlier, where `--devkit` does not exist (gjs.guide). Until a new
  release is listed in `shell-version`, that GNOME runs the stock (floor) experience.
- **Delivery.** `extensions.gnome.org`, and a package `gnome-shell-extension-harbor` that installs to
  `/usr/share/gnome-shell/extensions`. Setup offers to enable it (DESIGN section 11).
  `org.gnome.Shell.Extensions` has `InstallRemoteExtension(uuid)` and `EnableExtension(uuid)`, but
  reports say GNOME Shell scans extensions at start-up, and on Wayland the shell cannot be
  restarted without logging out. So setup says "log out and back in once" after a first
  install on Wayland, whatever the app can do over D-Bus. Not tried.

### Floor backend (`plain`)

An undecorated `Gtk.Window` at the card's fixed width and a fixed title ("Harbor card"; its app id is
the application's, see the extension's Placement item), which the compositor places (usually
centred). It opens from the hotkey, the launcher, the tray where one exists
and `harbor ctl`. No edge push, no "above others" request. All in-card behaviour is the same. Used on
stock GNOME, on Weston and Cage (no layer-shell), and on any compositor the shell does not recognise.

### Multi-monitor

The macOS rule ("built-in display, else first") and the forced `.menuBar` override are replaced by:
every output gets an edge sensor, and the card opens on the output that triggered it. The edge
sensor knows its output. The tray reports click coordinates in `Activate(x, y)`, and the shell picks
the output containing that point. A hotkey passes `set_monitor(None)`, which leaves the choice to the
compositor (upstream: "let the compositor choose"; which output that is, is not specified and is
usually the focused one); on GNOME the extension passes the focused monitor. Settings > General
gets "Show Harbor on: the active display, or the primary display only", which keeps the Mac's old
behaviour as a choice. Fractional scale is GTK's job; geometry comes from `Gdk.Monitor` in logical
pixels.

### Hotkeys

Four actions: `ask`, `ask-voice`, `look`, `search`. Suggested defaults, because Option+Space and
Super+Space are taken on most Linux desktops (KRunner, xfwm4, input-method switching):
`Ctrl+Alt+Space`, `Ctrl+Alt+Shift+Space`, `Ctrl+Alt+L`, `Ctrl+Alt+F`. These are a product choice and
need testing with real users.

The chain, first that works wins, and the same `registered` flag drives setup as on the Mac:

1. **GlobalShortcuts portal**, version 2: bus `org.freedesktop.portal.Desktop`, path
   `/org/freedesktop/portal/desktop`, interface `org.freedesktop.portal.GlobalShortcuts`.
   - `CreateSession(options{handle_token, session_handle_token})`, wait for `Request::Response`
     with `session_handle`.
   - `ListShortcuts(session)` first. If all four ids come back, skip the bind.
   - `BindShortcuts(session, [("ask", {description, preferred_trigger}), ...], parent_window="", {})`.
     The spec allows one bind attempt per session, and it normally shows a dialog. The response lists
     a subset of the requested shortcuts, possibly none. `registered` is true for an action only when
     its id is in the response and its `trigger_description` is non-empty (the spec does not say an
     empty description means "not bound"; this is Harbor's rule, to be checked per backend). Settings
     shows that string, not the preferred one. `preferred_trigger` follows the XDG shortcuts
     specification, which has not been read here; `CTRL+ALT+space` is a guess at its spelling.
   - Subscribe to `Activated(session, shortcut_id, timestamp, options)`; `options` may carry
     `activation_token`, which GTK needs when the card is a toplevel.
   - `ConfigureShortcuts` (portal version 2 and later) backs "Change shortcuts" in Settings; on an
     older portal Settings opens the desktop's keyboard panel instead.
   - A later re-bind needs a new session.
2. **X11:** `XGrabKey` (above).
3. **GNOME 46 and 47 (no portal):** the extension's keybinding, or a Custom Shortcut running `harbor ctl ask`.
4. **Compositor binding that runs `harbor ctl`.** `harbor ctl` calls
   `org.freedesktop.Application.ActivateAction` on the shell's application id with action `ask`,
   `voice`, `look`, `search`, `toggle` or `quit`:
   `gdbus call --session --dest <app-id> --object-path /<app/id> --method org.freedesktop.Application.ActivateAction 'ask' '[]' '{}'`
   (shown for people; `harbor ctl` itself makes the call from Python).

Lines for setup to print, per compositor:

| Compositor | Line |
|---|---|
| Sway, i3 | `bindsym ctrl+alt+space exec harbor ctl ask` |
| Hyprland | Hyprland 0.55 (May 2026) made Lua the main config and deprecated the old syntax, which upstream says stays for one to two releases. The old line is `bind = CTRL ALT, space, exec, harbor ctl ask` in `hyprland.conf`; a `hyprland.lua` uses `hl.bind(...)` with a different spelling, which is not checked here, so setup reads which file the person has and prints the matching form. Alternative: bind the portal shortcut with the `global` dispatcher (`hyprctl globalshortcuts` lists ids; it works only with xdg-desktop-portal-hyprland) |
| niri | Inside the `binds { }` block: `Ctrl+Alt+Space { spawn "harbor" "ctl" "ask"; }` |
| COSMIC | Settings > Keyboard > Custom shortcut, type Spawn; stored under `~/.config/cosmic/com.system76.CosmicSettings.Shortcuts/v1/custom` |
| Xfce, MATE, Cinnamon, KDE | Settings > Keyboard > Custom shortcuts |

A shortcut that did not register is shown as failed in Settings with its line. The hotkey runs on the
shell, so it works only while the shell is running; the autostart entry keeps it running.

### Status icon

A StatusNotifierItem written directly against D-Bus. The GTK `libappindicator` and
`libayatana-appindicator` are GTK 3 libraries and cannot share a process with GTK 4. A GTK-free
successor, `libayatana-appindicator-glib`, exists, but it is new, is not packaged everywhere, and one
report says GNOME's AppIndicator extension did not recognise its protocol; Harbor does not depend on
it. Writing the protocol by hand is the choice, and it is the larger piece of work.

- **Names.** The freedesktop wiki spec names the interface `org.freedesktop.StatusNotifierItem` and
  the watcher `org.freedesktop.StatusNotifierWatcher`. The names in use are the KDE ones, and Harbor
  uses them: own bus name `org.kde.StatusNotifierItem-<pid>-1`. Export `/StatusNotifierItem`
  (`org.kde.StatusNotifierItem`) and `/MenuBar` (`com.canonical.dbusmenu`). Call
  `org.kde.StatusNotifierWatcher.RegisterStatusNotifierItem` on `/StatusNotifierWatcher`; its one
  argument is the item's full bus name. Watch the watcher name: re-register when a host starts later.
  (The wiki spec does not state the watcher's object path; the KDE one is `/StatusNotifierWatcher`.)
- **Properties.** `Category=ApplicationStatus`, `Id="harbor"`, `Title="Harbor"`, `Status`
  (`Passive`, `Active`, `NeedsAttention`), `IconPixmap` (`a(iiay)`, ARGB32 in network byte order, sizes
  16, 22, 24, 32, 48 and the 2x of each), `ToolTip` (`(s a(iiay) s s)`: icon name, icon data, title,
  text), `ItemIsMenu=false`, `Menu="/MenuBar"`. Send `IconPixmap`, not `IconName` plus
  `IconThemePath`, so no file has to be readable by the host (needed in a sandbox).
- **Methods.** `Activate(x, y)`: toggle the card on the output containing the point (x and y are
  screen coordinates, offered as hints). `SecondaryActivate(x, y)`: open Day. `ContextMenu(x, y)`:
  hosts that render `dbusmenu` use the `Menu` path instead, so Harbor implements it as a no-op for
  the ones that do not. `Scroll` unused. Signals: `NewIcon`, `NewToolTip`, `NewStatus`.
- **State.** `MenuBarStatus` precedence is ported unchanged: working, then ready (dot), then due(N)
  (only if setup is not set aside), then not-set-up (`!`), then none. A tray item has no text beside
  the icon, so the count, the dot and the `!` are drawn as a corner badge on the pixmap, and the
  download ring as an arc. On GNOME's AppIndicator host the due count also goes in the
  `XAyatanaLabel` property, which that host shows as text beside the icon. The tooltip carries the words ("2 due", "Working", "Downloading model
  43%"). A badge may be unreadable at 16 px.
- **Working pulse.** Two pixmaps (alpha 1.0 and 0.35) swapped through `NewIcon` once a second, only
  while working. With `reduced-motion` = 1, one static pixmap at alpha 0.55. If a host flickers or
  burns CPU on swaps, the fallback is `Status=NeedsAttention` with an attention pixmap.
- **Menu.** Open Harbor window, Settings, Finish Setup (only while setup is unfinished), a download
  progress line, Change setup, Demo mode, Report a Problem, Export Chat Debug Log, Quit. Each is a
  `GAction`. `dbusmenu` `AboutToShow` is the only "menu is opening" signal; it feeds the auto-collapse
  hold.
- **No host.** If no `StatusNotifierWatcher` owner appears within 3 seconds, the shell keeps running,
  setup says the icon is unavailable on this desktop and names the hotkey, and a notification with a
  default action opens the card. Because the Harbor window stays resident when closed
  (`Gio.Application.hold()`), a machine with no tray host defaults to quit-on-close so that the
  program does not run invisibly.
- **Accessibility.** Tooltip title and `Title`, using the existing `MenuBarStatus` strings.
- **Flatpak.** Needs `--talk-name=org.kde.StatusNotifierWatcher`. Flatpak's desktop-integration page
  says an own-name permission for `org.kde.StatusNotifierItem-<pid>-<id>` was needed by some older
  implementations (it names Electron before 23.3.0) and is not needed by current ones; it also says
  the pid is often the same in every sandbox, so two apps can collide on the name, and that
  `--own-name=org.kde.*` is the broad, risky way to grant it. Harbor should therefore not rely on
  owning that name inside a sandbox. One report (OTPClient) avoided the permission by registering
  under the connection's unique name; whether hosts accept that is not verified.

### Windows, single instance, login

- **Application id.** The shell is a `Gio.Application` with a reverse-DNS id (not yet chosen; it must
  match the `.desktop` file, the AppStream metainfo and the D-Bus service file) and flags
  `HANDLES_COMMAND_LINE`. A second launch, a desktop-file click, a notification click and
  `harbor ctl` all arrive as activation and go through the one `route.open(HarborRoute)` switch that
  mirrors `HarborRouter`.
- **Harbor window and onboarding.** `Adw.ApplicationWindow` with `Adw.NavigationSplitView` and
  `Adw.ViewStack`, following the portal colour scheme through `Adw.StyleManager`. Sizes 1120 by 740
  where that fits in the monitor's work area less 20 px on each side, otherwise the work area less
  that margin; minimum 820 by 560, or the opening size if smaller. GTK 4 has no geometry autosave,
  so the shell stores the frame, and a stored frame is moved back inside the monitor it opens on. Closing the window
  hides it and the application stays resident. On tiling compositors these windows tile, as normal
  windows do. The 7-step onboarding keeps `FirstRunSetup`, `OnboardingStep`, `HarborReopen` and
  `modelGateHolds` unchanged. "Setup unfinished: edge and hover do nothing, a click brings the setup
  window forward" is kept.
- **Login item.** The Settings row writes `~/.config/autostart/<app-id>.desktop` and removes it when
  unticked. In a sandbox it calls the Background portal (`RequestBackground`, autostart true). On
  Sway, Hyprland and niri, which do not run XDG autostart by default, setup prints the one line for
  their config (DESIGN section 3).
- **Quit.** `app.quit`. The Apple Event quit handler, Move to Applications, App Translocation and
  Quit and Reopen after a permission grant are not ported.

### Notifications

`Gio.Notification` through the application. In a sandbox GLib uses the Notification portal. Outside
one it picks a backend itself: from memory, the GTK `org.gtk.Notifications` service where the shell
offers it (GNOME Shell does), otherwise `org.freedesktop.Notifications`. Not read from GLib's source.

```python
n = Gio.Notification.new(title)
n.set_body(body)
n.set_priority(Gio.NotificationPriority.NORMAL)
# set_default_action_and_target() is not available to language bindings (GLib docs); in Python it is
# the _value form, with a GLib.Variant:
n.set_default_action_and_target_value("app.open-day", GLib.Variant("s", event_id))
n.add_button("Not now", "app.nudge-not-now")      # Harbor's nudges carry up to five buttons
app.send_notification(event_id, n)        # same id replaces: the replaces_id equivalent
```

Harbor's nudge notifications have these buttons today (`registerNudgeCategories`): Undo, Do it,
Useful, Not now, Wrong, in sets of three to five. Many notification servers show fewer than five
buttons or hide the rest; that is not measured. The buttons that matter (Do it, Undo) go first, and
every action is also in the card.

A click arrives as an `app.` action through `ActivateAction`. That reactivates Harbor even when it
had exited only where the server or the portal activates the application by its desktop entry (not
checked for each server; a bare dunst or mako will not). `withdraw_notification(id)` clears one. The shell keeps its own store of delivered event
ids for replay de-duplication, because Linux has no delivered list. Neither API says whether a
notification was shown, so the shell treats a D-Bus error as a failed delivery and anything else as
delivered. The service's "failed delivery returns false so it retries" rule is therefore weaker than on
the Mac. Action buttons show on GNOME and KDE (memory). Mako and dunst put them behind a menu or a
launcher, and COSMIC's daemon is unchecked; every action is also in the card. A bare compositor needs
`dunst`, `mako` or `swaync` installed.

### Theme, icons, settings store, accessibility

- **Tokens.** `Theme.swift` colours, text roles and motion constants are exported as JSON by macOS CI
  and applied with a `Gtk.CssProvider`. The colours that depend on the skin (accent, selected fill,
  raised card, orb core, decal inks) are exported once per skin (Classic, Daybreak, Tide, Dusk), and
  the provider is reloaded when the skin changes. The card stays black under every skin. Text size scales through the Pango font
  scale on the card's provider.
- **Portal Settings.** Read `org.freedesktop.portal.Settings` `ReadOne` and watch `SettingChanged`
  for `org.freedesktop.appearance`: `color-scheme` (0 none, 1 dark, 2 light), `contrast` (0 or 1),
  `reduced-motion` (0 or 1), `accent-color` (`(ddd)`). Contrast switches to the high-contrast token
  set. Older portals lack `contrast` and `reduced-motion`; fall back to GTK settings, then dark.
- **Fonts.** The system UI font, with Inter bundled as the fallback.
- **Icons.** About 60 SF Symbols map to Adwaita symbolic names plus custom SVGs in a `GResource`, with
  one lookup table. The Daybreak orb is drawn from the vector mark, coloured from the skin's orb core.
- **Accessibility.** GTK 4 widgets expose AT-SPI roles. Set labels with
  `Gtk.Accessible.update_property`, using the existing `MenuBarStatus` strings.
- **Settings store.** The Mac keeps about 54 `harbor.*` keys in `UserDefaults` (for example
  `harbor.quickSettings.section`). On Linux they live in `$XDG_CONFIG_HOME/harbor/shell.json`, same key
  names, written atomically, read by the shell only. Service-side settings stay behind their endpoints
  (`/mode`, `/power`, `/config`, `/models` and the rest).
- **Settings rows that change.** Open at login (XDG autostart); Privacy "Mac permissions" becomes "What
  Harbor can reach" (DESIGN section 6); Vault in Advanced > Privacy and data (security file); voices
  (voice file); Models and the Advanced > Models and memory group (service side, different engine).
  Brief > Text me goes through the phone link (see [messages-contacts-phone.md](messages-contacts-phone.md))
  and is shown as unavailable, with the reason, when no phone is paired. General > Look (Skin,
  Decal) is ported as CSS colour sets; the Decal row is hidden in v1.
- **In-card keys.** `Gtk.ShortcutController`: Ctrl+1 to 5 tabs, Ctrl+N new chat, Ctrl+O Harbor window,
  Ctrl+P pin, Ctrl+comma Settings, Escape closes. They apply only while Harbor has focus.
- **Markdown.** Rendered to GTK widgets and Pango markup by a port of `MarkdownView.swift`, no web
  view (DESIGN section 5). The rolling reveal (`RollingMarkdown`) is ported too: the full text is
  laid out hidden so the card height settles once, and a `GLib` timeout reveals it, off when the
  portal `reduced-motion` value is 1. Ask scrolls to the start of the newest reply, as on the Mac.
- **Wording.** Strings built from `SurfaceLayout.placeName` (About you, onboarding, Save memory help)
  always use the non-notch form, "Harbor's panel", and are part of the shared vectors.

### Report a problem, dialogs, opening things

The report card stays inline. Save uses `Gtk.FileDialog` (the FileChooser portal when sandboxed) with
the same "file dialog open" hold. "Show in folder" calls `org.freedesktop.FileManager1.ShowItems`, or
`OpenURI.OpenDirectory` through the portal. A dialog opened from a layer surface has no `xdg_toplevel`
to attach to and may appear unparented. Links and files open through
`Gio.AppInfo.launch_default_for_uri` (OpenURI portal when sandboxed). Run in Terminal keeps the Mac's
confirmation (the whole script shown, Cancel as the default), writes the 0700 script into a 0700
directory under `$XDG_RUNTIME_DIR/harbor`, not the shared `/tmp`, and runs `xdg-terminal-exec <script>`
if present, else `x-terminal-emulator -e`, else shows "Copy command". A Flatpak build never reaches
out to the host terminal.

### Smart Search panel

A second layer-shell surface on the same backend, mutually exclusive with the card (the same rule as
two `OverlayPanel`s today), opened by the `search` action. Which page is read, by AT-SPI, by the
browser extension or by portal screenshot and OCR, is decided in
[voice-vision-screen.md](voice-vision-screen.md) and
[browser-study-ideate-nodes.md](browser-study-ideate-nodes.md). This file owns only the surface, the
key, and the rule that search calls `POST /search` unchanged.

## By desktop

Cells carry the four states from the Decisions table in words ("Yes" = works, a stated limit = works
with a limit, "None" = hidden or absent on that desktop). "Floor" is the plain window in the Floor
backend.

| | GNOME Wayland | KDE Plasma Wayland | COSMIC | wlroots family and others | X11 |
|---|---|---|---|---|---|
| Backend | Extension if enabled, else floor | Layer-shell | Layer-shell | Layer-shell (niri, Hyprland, labwc, river, Wayfire, Sway); floor on Weston and Cage | X11 |
| Layer-shell version seen | None (Mutter unsupported) | 5 | 5 | Sway 4, Hyprland 5, niri 5, labwc 4, river 4, Wayfire 4 | Not applicable |
| Card above others, top-centre | With extension; otherwise centred window | Yes | Yes | Yes | Yes (EWMH); square corners with no compositing manager |
| Nothing drawn at rest | Yes | Yes | Yes | Yes | Yes |
| Keyboard on open, return on close | Extension activates; Mutter restores | Yes; handoff untested | Yes; handoff untested | Yes; niri behaviour unverified | `_NET_ACTIVE_WINDOW`; window manager focus rules may refuse |
| Edge push | Extension only; none without it | Yes | Yes; z-order against the panel unverified | Yes; a top bar on the `top` layer may cover the strip | Yes on real X11 (XI2); none on Xwayland |
| Hotkey | Portal (GNOME 48 and later); GNOME 46 and 47 have no portal: extension key, or a Custom Shortcut running `harbor ctl ask` | Portal (re-registration bugs reported on recent KDE) | Custom Spawn shortcut running `harbor ctl` (no portal) | Hyprland: portal (xdg-desktop-portal-hyprland), or a bind. niri: portal only on builds that include it (the change merged to its main branch on 2026-11-07 and goes through xdg-desktop-portal-gnome, which also needs `gnome-control-center`); otherwise a config binding. Sway, labwc, river, Wayfire: binding plus `harbor ctl` | `XGrabKey` |
| Status icon | None without the AppIndicator extension; Harbor's extension adds its own panel button | Native | Reported to host SNI; unverified | The bar must host SNI (Waybar and swaybar do, from memory; others do not) | Xfce panel (SNI is built into its systray since 4.15); Cinnamon (from memory); MATE needs a plugin such as `mate-sntray-plugin` (MATE 1.28 native SNI not confirmed); i3bar has an XEmbed-only tray, so no icon unless `snixembed` runs |
| Count beside the icon | Only in Harbor's panel button | Badge in pixmap | Badge | Badge | Badge |
| Over full-screen windows | Sensor off (extension checks `get_monitor_in_fullscreen`); card likely cannot show | Sensor may stay live (same layer as full-screen windows; unproven); card expected to show | Same as KDE (verify) | Same as KDE (verify per compositor) | Sensor off (watches `_NET_WM_STATE`); card depends on window manager |
| Follows the active monitor | Yes (extension) | Yes | Yes | Yes | Yes (RandR) |
| Notification actions | Yes | Yes | Daemon support unverified | mako and dunst partial | Desktop daemon |
| Session availability | X11 session removed in GNOME 50 | X11 session ends after Plasma 6.7; 6.8 Wayland only | Wayland | Wayland | Xfce, MATE, Cinnamon, i3, Plasma 6.7 and earlier, LTS distros |

Honest reading: KDE, wlroots compositors and X11 get the design as drawn. COSMIC does too, except the
hotkey is a compositor binding and the tray is unverified. GNOME gets it with the extension and a
centred window without. Setup says which row applies in one sentence (DESIGN section 11).

### By distro

Package names for the shell. The desktop does not change them; the distro's library versions do.

| Distro family | Packages | Caveat |
|---|---|---|
| Debian 13, Ubuntu 26.04 and later (25.04 and 25.10: unsettled, decided at run time) | `python3-gi`, `python3-gi-cairo`, `gir1.2-gtk-4.0`, `gir1.2-adw-1`, `gir1.2-gtk4layershell-1.0`, `libgtk4-layer-shell0`; `gir1.2-atspi-2.0` for Search | The system copy is used where it is packaged. `gtk4-layer-shell` is 1.0.4 in Debian 13 and (per the version list) Ubuntu 25.10, 1.3.0 in Debian 14 and Ubuntu 26.04 and 26.10. The Ubuntu package search checked in the build file shows no package for 25.04 or 25.10; until that is settled on a real install, those two take the private copy (the packaging step uses the system copy only if it exists) |
| Ubuntu 24.04, Mint 22, Pop!_OS 24.04 | `python3-gi`, `python3-gi-cairo`, `gir1.2-gtk-4.0`, `gir1.2-adw-1`; `gir1.2-atspi-2.0` for Search | Not packaged: Harbor's own build of the library and typelib in the Harbor tree is used, and the package lists do not declare it |
| Fedora | `gtk4-layer-shell`, `python3-gobject`, `libadwaita` | 1.3.0 in the updates for Fedora 42 and 43 and in the Fedora 44 release; the 42 and 43 release packages are 1.0.3 |
| Arch, Manjaro | `gtk4-layer-shell` (extra, 1.3.0), `python-gobject`, `libadwaita` | |
| openSUSE Tumbleweed | `gtk4-layer-shell` (1.3.0) | The system copy is used |
| openSUSE Leap 16, RHEL, Alma, Rocky 10 | The distro's PyGObject, GTK 4 and libadwaita packages; no layer-shell package | Not packaged: Harbor's own build is used |
| GNOME on any distro | `gnome-shell-extension-appindicator` for stock tray icons; `gnome-shell-extension-harbor` for Harbor's | Ubuntu enables the AppIndicator extension by default; Fedora, Arch and plain Debian do not. The extension version must match the GNOME release |
| Hotkey portal | `xdg-desktop-portal` plus the backend: `-gnome`, `-kde` or `-hyprland` | `xdg-desktop-portal-wlr` has no GlobalShortcuts (its README lists Screenshot and ScreenCast only). COSMIC's portal file lists Access, FileChooser, RemoteDesktop, Screenshot, Settings and ScreenCast: no GlobalShortcuts. niri needs `-gnome` plus `gnome-control-center`, and an unreleased niri |
| Bare window managers | `dunst`, `mako` or `swaync`; a bar with a tray | Without them there is no notification or tray |

The shell's whole dependency list is in DESIGN section 9. A distro older than the table (Ubuntu 22.04,
Debian 12, RHEL 9) gets the service, the CLI and cloud mode only in v1, and no card. A Flatpak
edition comes after v1 and is a reduced one (DESIGN section 1).

## Dropped

| Feature | Reason | What the person gets |
|---|---|---|
| `.notch` and `.floating` styles, camera housing, debug style override | Linux is notchless by design (DESIGN section 1) | One style on every output |
| Hybrid-notch full-screen probe (`FullScreenProbe`, `CGWindowList`) | Dead code for `.menuBar` even on the Mac (`watchesFullScreen` is true only for a notched display) | Layer choice may do the job on layer-shell (unproven, Not yet proven 4); extension and EWMH checks cover GNOME and X11 |
| Undrawn 64 by 12 seed with click-through | A layer surface cannot be visible and click-through the same way; an unmapped surface is equivalent | Unmapped card plus the separate edge sensor |
| `CALayer` mask reveal | No mask on a Wayland or X11 surface | Rounded clip and input region animated inside a fixed surface |
| Edit and Window menus, `NSApp.mainMenu`, menu-tracking notifications | macOS plumbing | GTK text widgets bring copy and paste; `AboutToShow` is the only menu hint |
| `stepAside` for System Settings, `lowerForQuestion` for permission dialogs | Linux has no permission dialogs of that kind | Portal dialogs; the card hides while one is open if the compositor stacks it below |
| Move to Applications, translocation, Quit and Reopen, Apple Event quit | No Linux counterpart | `Gio.Application`, `app.quit` |
| Card blur and vibrancy | The card is solid black; blur is compositor-specific | Solid surface |
| Automatic "leave the password manager out" in Look | Wayland gives no foreign window titles | The person picks in the portal dialog, then confirms a preview |
| Apple GPU power limits (Models settings) | Apple silicon only | Engine settings on the Linux engine (DESIGN section 7) |
| Command-based shortcuts (Command+Shift+F, Command+1 to 5) | No Command key | Ctrl in the card; portal keys outside it |
| Hover or edge push on stock GNOME | Mutter gives a client no pointer position and no layer surface | Icon (with the AppIndicator extension), hotkey, launcher, `harbor ctl`; the extension adds the edge |

## Changes to existing code

Swift changes affect only the macOS build and exist to make the logic shareable. Python changes are
needed for the Linux shell to talk to the service safely.

| Where | What is wrong or missing for Linux | Fix |
|---|---|---|
| `app/Sources/HarborApp/DisplayGeometry.swift` | Pure value types (`SurfaceLayout`, `DisplayMetrics`, `HoverIntent`, `MenuBarStatus`, `CollapsedPresentation`) sit in a file that imports AppKit and SwiftUI (`RevealMotion` is in `OverlayPanel.swift`, which is AppKit too). `windowLevel`, `maskedCorners` and shape helpers leak Apple types. `DisplayMetrics.menuBarHeight` uses the reported bar height and falls back to a fixed 24 when the menu bar is hidden; on Linux the bar height is not known to the card at all (the compositor offsets it) | Split into a Foundation-only file; keep the AppKit adapters beside it. No behaviour change on the Mac |
| Same file, `HoverIntent` and `edgeZone` | The edge zone is centred on `frame.midX`, the card on `usableFrame.midX`. They differ whenever a side panel shrinks the work area (common on Linux) | Port centres both on the same x. The exported vector for this case carries `linux_differs` |
| `tests/DisplayGeometryChecks.swift`, `OverlayTransitionChecks.swift`, `PanelKeyPolicyChecks.swift`, `NotchTabChecks.swift`, `NotchCommandChecks.swift`, `NotchPageDeckChecks.swift`, `WildcardTabsChecks.swift`, `PortGuardChecks.swift` | The checks assert in place; nothing exports cases. `scripts/test_display_geometry.sh` compiles the whole app for macOS 14 (and `test_overlay_transition.sh` the overlay one). `NotchMotionChecks.swift` drives a real panel and is left out | Add an export step that writes the cases as JSON (inputs and outputs) for Linux CI to read. Keep the checks as they are. Write a `HarborRoute` check, since none exists |
| `app/Sources/HarborApp/OverlayPanel.swift` (`NotchSpring`, `RevealMotion`), `PanelKeyPolicy.swift`, `OverlayTransition.swift`, `NotchTab.swift`, `WildcardTabs.swift`, `HarborRoute.swift` | Some are Foundation-only already but live beside AppKit code | Move into the same Foundation-only module so the export can reach them |
| `app/Sources/HarborApp/Theme.swift` | Tokens are Swift constants | Export colours, text roles and motion constants to JSON for the CSS provider |
| `service/local_http.py`, `browser_request_problem` | The guard needs exactly one `Host` header that names a loopback address. Over a Unix socket a client has no natural host name; a request without one is refused with 403 | The shell sends `Host: 127.0.0.1:8765` on every request (the socket is `$XDG_RUNTIME_DIR/harbor/backend.sock`; DESIGN section 3). Do not relax the guard. Add a test for the Unix-socket path |
| `service/local_http.py`, app key | The key reaches the service on the private credential pipe; on Linux the pipe is the credential frame on stdin (DESIGN section 3) | No change to the guard. The shell adds the `X-Harbor-App-Key` header to each request; `SO_PEERCRED` is the new second check |
| `service/assistant/hub.py`, `events(rotate_after=...)`, `RECONNECT_WINDOW_S` | The shell must re-subscribe within `RECONNECT_WINDOW_S` (60 s) of the server ending a stream, as the Swift app does 3 s later. A shell that is slower looks absent and publishers stall | The shell reconnects after 3 s, same as `OverlayModel.startAssistant`. Test it with a killed stream |
| `service/assistant/hub.py`, delivery receipts | A notification the shell sent returns "delivered" even if the daemon dropped it. On macOS a failed delivery returns false and the service retries | The shell returns false on a D-Bus error only. The service must not rely on a stronger signal on Linux; note it in the outbox and proactive tests |
| Swift `AssistantDelivery` receipts and event-id de-duplication | Receipts live in the Swift app | Ported to `notify.py` with a persisted event-id store under `$XDG_STATE_HOME/harbor` |
| `tests/test_settings_in_notch.py`, `test_notch_*` (four files), `test_rc3_notch_contract.py` | Six files. Five read Swift source files and assert Mac UI contracts, not Linux behaviour (`test_settings_in_notch.py`, `test_notch_settings_complete.py`, `test_notch_overlay_audit_fixes.py`, `test_notch_ui_hit_targets_and_states.py`, `test_rc3_notch_contract.py`); they need the `app/` tree present. `test_notch_rows_keep_unanswered.py` reads no Swift and imports the service, so it is an ordinary service test | Classify each once in the test manifest (DESIGN section 12, layer 2): the five as run only where the Swift tree is checked out, the other as run. Add Linux shell equivalents beside them, not in them |

## Tests

Mapped to the layers in DESIGN section 12.

| Layer | What proves it |
|---|---|
| 1. Shared vectors | Python ports of `surface_layout`, `hover_intent`, `menubar_status`, `collapsed`, `reveal_motion`, `overlay_transition`, `panel_key_policy`, `notch_tab` and `notch_command` reproduce every exported Swift case, except the ones marked `linux_differs`, which have their own Linux expectations. Includes 840 width at 800 usable, 24 point corners, 8 point gap, max height, hover re-arm after collapse, 0.2 s dwell |
| 2. Service suite | The Unix-socket `Host` and app-key tests; hub reconnect inside 60 s; notification error mapping; the existing notch source checks classified in the manifest |
| 3. Fakes | `python-dbusmock` for `org.kde.StatusNotifierWatcher` (item registers, re-registers when the watcher restarts, `Activate` toggles the card), the GlobalShortcuts portal (`CreateSession`, `ListShortcuts`, `BindShortcuts` once, empty `trigger_description` means not registered, `Activated` maps to actions), the Settings portal (colour scheme, reduced motion), `org.freedesktop.Notifications` and the Notification portal (actions, replace by id), `org.freedesktop.FileManager1` |
| 4. Compositors, headless | **sway headless:** card maps top-centre under a bar, edge strip dwell opens it, collapse unmaps, input region passes clicks outside the card, keyboard modes change, `harbor ctl` opens it. **Xvfb with a window manager:** EWMH hints present, `XGrabKey` fires, raw-motion sensor fires, no-compositor card is square. **Nested GNOME Shell with the extension** (`--devkit` on GNOME 49 and later, `--nested` on 48): placement, barrier, panel button count, `harbor ctl` and portal key. **KWin virtual:** layer-shell card and sensor. **Weston headless:** the floor window opens and takes focus. Screenshot compare is loose (layout, not pixels). Per-release extension job for each GNOME release in `shell-version` |
| 5. Distro matrix | In each container, `harbor doctor` reports the backend chosen, the layer-shell library found, the tray host (or none), the hotkey route, and the notification path. A desktop session in the container opens the floor card |
| 6. Engine | Not touched by this subsystem |
| 7. Real hardware | The checks listed under "Not yet proven" below, one row per compositor in the manual matrix: KDE, GNOME with the extension, GNOME stock, COSMIC, one wlroots compositor, one X11 desktop |

## Not yet proven

### Needs a real machine

1. Keyboard hand-off. Does a newly mapped `ON_DEMAND` surface get keyboard focus without a click on
   Sway, KWin, COSMIC, niri, Hyprland and labwc? After `EXCLUSIVE` to `ON_DEMAND`, does each keep or
   drop focus? niri's layer-shell behaviour could not be read.
2. Edge sensor. Does a 2 px `top`-layer strip at exclusive zone -1 receive `wl_pointer.enter` when a
   fast flick pins the pointer? How does it stack against a top Waybar, COSMIC panel or Plasma panel,
   which share its layer (order is undefined by the protocol)? Whether a Plasma panel's exclusive zone
   is honoured for the card's margin.
3. Pass-through. Is an empty or shrunk `Gdk` input region full pass-through on every compositor?
   (GDK documents `NULL` as the whole surface; the empty-region behaviour is inferred.)
4. Full-screen stacking. The protocol text says full-screen is "typically" on `top` and orders
   surfaces inside a layer by nothing. So two questions, per compositor (KWin, COSMIC, Sway,
   Hyprland, niri, including windows the compositor unredirects): is the edge sensor on `top` hidden
   or covered while a window is full-screen, and is the `overlay` card drawn above it?
5. GNOME extension. Placing a Wayland toplevel at `map` before its first frame, hiding it from Alt-Tab
   and the overview, activating it past focus-stealing prevention, appearing above a full-screen
   window (Mutter normally keeps full-screen above "above"), and whether the app can install and
   enable it through `org.gnome.Shell.Extensions`. Whether one code base covers GNOME 46 through 51 (an M3 exit criterion; a release not covered gets the floor).
6. GlobalShortcuts. The exact `preferred_trigger` syntax (the shortcuts specification), behaviour after
   the KDE 6.7 re-registration changes, persistence across upgrades, and whether COSMIC gains the
   portal after the June 2026 reports (COSMIC's portal file lists no GlobalShortcuts today). niri's
   portal support merged to its main branch on 2026-11-07; it is used only on builds that include
   it, otherwise a config binding. Whether an
   empty or missing `trigger_description` really means "not bound" on KDE, GNOME and Hyprland.
7. Tray. Does the AppIndicator extension call `Activate` on left click when `ItemIsMenu` is false?
   Does a once-a-second `IconPixmap` swap flicker or cost CPU on GNOME, KDE and Waybar? How do hosts
   recolour on light and dark panels? Is COSMIC's status area a real SNI host? Do hosts accept an item
   registered under the connection's unique name, so a Flatpak app needs no own-name permission?
   Does Harbor's hand-written item work with the GNOME AppIndicator extension at all (one report says
   the GTK-free Ayatana library's protocol does not)?
8. Is Ubuntu 26.04 still shipping the AppIndicator extension on by default, and which flavours do?
9. Which GNOME release Ubuntu 24.04, RHEL-family 10 and openSUSE Leap 16 ship. That decides which need
   the extension key (before GNOME 48). Harbor's own build of `gtk4-layer-shell` is used on all
   three; the lowest version the shell's calls need (1.0.4 versus 1.3.0) is not determined, and the
   bundled build against each distro's GTK 4 version is unproven (the probe falls back to the floor
   if it fails).
10. Python and GTK specifics: whether `CDLL('libgtk4-layer-shell.so.0')` before `import gi` is enough
    inside a `Gio.Application`, with both the system and the bundled copy (there is no `LD_PRELOAD`); the Python
    spelling of `Gtk4LayerShell.is_supported()` and `get_protocol_version()`; whether
    `gdk_wayland_toplevel_set_application_id` gives the card its own app id; transparent surfaces
    under software rendering (llvmpipe, virtual machines); GTK frame pacing for the reveal on a weak
    integrated GPU at 4K.
11. X11. Per window manager behaviour of `UTILITY` + `ABOVE` + `STICKY` + `SKIP_TASKBAR` windows for
    focus and stacking over full-screen (xfwm4, Muffin, Marco, i3, openbox), and the square-corner
    look with no compositing manager.
12. Portal dialogs from a layer-shell card: whether they appear above it, and where a file dialog
    parents.
13. The default keys (`Ctrl+Alt+Space` family) against real desktops and input methods.
14. Pointer behaviour at the top edge under pointer constraints, per compositor.
15. Cinnamon's Wayland session (Linux Mint's June 2026 summary says it stops being experimental in
    the next Mint release): whether Muffin offers layer-shell. Nothing found says it does. If it does,
    it moves to the layer-shell backend; the probe decides at run time either way.
16. Notifications: which backend GLib picks on each desktop; how many of Harbor's up to five nudge
    buttons each server shows; whether a click reactivates an exited Harbor on KDE, GNOME, dunst,
    mako and COSMIC.
17. Hyprland's Lua config: the spelling of an `exec` bind in `hyprland.lua`.
18. MATE: whether mate-panel 1.28 hosts StatusNotifierItem without a plugin.

### Evidence was a search result or memory

These appear above as design, not as fact, and are not confirmed by a fetched primary source:

- Mutter's maintainers do not want third-party panels (issues 1053 and 973): search result.
- Hyprland's `global` dispatcher binding portal shortcuts and `hyprctl globalshortcuts`: search
  result (wiki snippets; the old `bind =` and the new Lua spelling both appear). That only
  xdg-desktop-portal-hyprland serves it: same search result.
- KDE bugs 523063 and 507332 (shortcut re-registration and loss on upgrade): search result.
- Fedora not enabling the AppIndicator extension by default; Ubuntu 24.04 including it: search result.
  The AppIndicator extension's own README does not say Ubuntu enables it.
- MATE hosting SNI: not confirmed; a search found only the third-party `mate-sntray-plugin`.
- Cinnamon's Wayland session leaving experimental (search result and a news article); Xfce's Wayland
  roadmap: search results. Xfce 4.15 and later having SNI in its panel's systray: search result.
- GNOME 50 removing the X11 session: search results (secondary coverage). The release note page
  that was fetched does not mention it.
- `_NET_ACTIVE_WINDOW` client messages and their source indication values (2 means a pager), the
  `_NET_WORKAREA` property and the focus rules for `UTILITY` windows: memory. The EWMH page fetched
  covers window types and states only.
- XInput2 raw events carrying no coordinates: confirmed by the XI2 protocol text. Raw motion
  arriving while the pointer is pinned at the screen edge: memory.
- A pointer held down staying grabbed by its original surface, so it never enters the sensor: memory.
- Waybar, swaybar and Cinnamon (through xapp) hosting StatusNotifierItem: memory. i3bar's tray being
  XEmbed-only (so it needs `snixembed`): search result.
- GLib choosing the GTK notification backend before the freedesktop one: memory.
- The `org.kde` StatusNotifier names being the ones hosts implement, where the wiki spec says
  `org.freedesktop`: memory.
- COSMIC's status area hosting StatusNotifierItem and its notification daemon's action support:
  unverified.
- Ubuntu 24.04 shipping GNOME 46: memory.
- `Adw.SpringAnimation` needing libadwaita 1.3 (not used here, the samples are ported instead):
  memory. (`Gtk.FileDialog` needing GTK 4.10 and `Adw.NavigationSplitView` needing libadwaita 1.4 are
  confirmed from the API docs; Ubuntu 24.04's libadwaita version is not checked.)
- Package names for Inter (`fonts-inter`, `rsms-inter-fonts`, `inter-font`) and for the Fedora, Arch
  and openSUSE typelibs: memory or the version-list page only. The Debian names `libgtk4-layer-shell0`
  and `gir1.2-gtk4layershell-1.0` are confirmed from packages.debian.org.
- systemd user units as an alternative to the Background portal for autostart: memory.
- AT-SPI access from a Flatpak (`--talk-name=org.a11y.Bus`), speech and audio sandbox permissions,
  GStreamer capture pipelines, native-messaging paths: memory (these belong to other files).
- `xdg-desktop-portal-wlr`'s interactive screenshot support: unchecked.
- KWin not exposing `wlr-foreign-toplevel` to ordinary clients: memory (not needed by this design).

## Sources

Fetched and confirmed:

- gtk4-layer-shell, supported compositors and load order: https://github.com/wmww/gtk4-layer-shell
- Upstream Python example (library loaded before `gi`): https://raw.githubusercontent.com/wmww/gtk4-layer-shell/main/examples/simple-example.py
- Package versions per distro: https://repology.org/project/gtk4-layer-shell/versions
- wlr-layer-shell protocol (layers, anchors, exclusive zone, keyboard modes, support table): https://wayland.app/protocols/wlr-layer-shell-unstable-v1
- xdg-shell (no client position, no always-on-top): https://wayland.app/protocols/xdg-shell
- Protocol index (no ext layer-shell, no pointer position request): https://wayland.app/protocols/
- `Gdk.Surface.set_input_region`: https://docs.gtk.org/gdk4/method.Surface.set_input_region.html
- LayerShellQt (no Python binding found): https://github.com/KDE/layer-shell-qt
- GlobalShortcuts portal: https://flatpak.github.io/xdg-desktop-portal/docs/doc-org.freedesktop.portal.GlobalShortcuts.html
- Settings portal: https://flatpak.github.io/xdg-desktop-portal/docs/doc-org.freedesktop.portal.Settings.html
- Notification portal: https://flatpak.github.io/xdg-desktop-portal/docs/doc-org.freedesktop.portal.Notification.html
- GNOME 48 developer notes (global shortcuts supported): https://release.gnome.org/48/developers/
- GNOME 50 developer notes (Mutter devkit, reduced motion): https://release.gnome.org/50/developers/
- GNOME 51 release date; Ubuntu 26.04 on GNOME 50 and 26.10 on GNOME 51 (it does not cover the X11 removal): https://www.omgubuntu.co.uk/2026/09/gnome-51-released
- gtk4-layer-shell API (`is_supported`, `get_protocol_version`, `ON_DEMAND` needs version 4, `set_monitor` NULL): https://wmww.github.io/gtk4-layer-shell/gtk4-layer-shell-GTK4-Layer-Shell.html
- gtk4-layer-shell linking notes (`CDLL` before `gi`, `LD_PRELOAD`): https://github.com/wmww/gtk4-layer-shell/blob/main/linking.md
- Debian package contents (`libgtk4-layer-shell.so.0`, typelib package): https://packages.debian.org/trixie/amd64/libgtk4-layer-shell0/filelist
- GLib: `set_default_action_and_target` not available to bindings: https://docs.gtk.org/gio/method.Notification.set_default_action_and_target.html
- GDK: `supports_input_shapes` always true on modern displays: https://docs.gtk.org/gdk4/method.Display.supports_input_shapes.html
- Background portal options: https://flatpak.github.io/xdg-desktop-portal/docs/doc-org.freedesktop.portal.Background.html
- Flatpak desktop integration (StatusNotifier permissions): https://docs.flatpak.org/en/latest/desktop-integration.html
- StatusNotifierItem and Watcher interface pages: https://wiki.freedesktop.org/Specifications/StatusNotifierItem/StatusNotifierItem/ and https://wiki.freedesktop.org/Specifications/StatusNotifierItem/StatusNotifierWatcher/
- XInput 2 protocol (raw events carry no coordinates): https://xorg.freedesktop.org/archive/X11R7.7/doc/inputproto/XI2proto.txt
- Hyprland 0.55 Lua config and hyprlang deprecation: https://hypr.land/news/26_lua/
- Extension testing, `--devkit` versus `--nested`: https://gjs.guide/extensions/development/creating.html
- Portal implementers for GlobalShortcuts: https://github.com/mumble-voip/mumble/pull/5976
- `xdg-desktop-portal-wlr` scope: https://github.com/emersion/xdg-desktop-portal-wlr
- COSMIC portal interfaces: https://raw.githubusercontent.com/pop-os/xdg-desktop-portal-cosmic/master/data/cosmic.portal and https://github-users.yhajoa.workers.dev/pop-os/cosmic-epoch/discussions/3333
- niri GlobalShortcuts through the GNOME portal: https://github.com/niri-wm/niri/pull/4744
- StatusNotifierItem architecture: https://wiki.freedesktop.org/Specifications/StatusNotifierItem/
- GNOME's Status Icons extension is XEmbed only: https://www.omgubuntu.co.uk/2024/08/gnome-official-status-icons-extension
- AppIndicator extension: https://github.com/ubuntu/gnome-shell-extension-appindicator
- Flatpak tray permission: https://discourse.flathub.org/t/permissions-for-showing-tray-icon/10785
- Xfce panel on Wayland shows only app-indicator icons: https://gitlab.xfce.org/xfce/xfce4-panel/-/issues/877
- GNOME Shell layout code (barriers, top chrome, full-screen tracking): https://raw.githubusercontent.com/GNOME/gnome-shell/main/js/ui/layout.js
- Hot Edge extension (pressure barriers, per-monitor edges): https://github.com/jdoda/hotedge
- Extension review guidelines: https://gjs.guide/extensions/review-guidelines/review-guidelines.html
- Writing an extension (ES modules, `enable` and `disable`): https://gjs.guide/extensions/development/creating.html
- `Adw.SpringAnimation`: https://gnome.pages.gitlab.gnome.org/libadwaita/doc/main/class.SpringAnimation.html
- Plasma 6.8 Wayland only, 6.7 last with X11: https://blogs.kde.org/2025/11/26/going-all-in-on-a-wayland-future/
