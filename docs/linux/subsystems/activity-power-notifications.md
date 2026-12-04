# Activity, power, notifications

This file covers the operating-system signals Harbor reads (idle time, sleep and wake, battery,
power profile, memory pressure, hardware), how the service stays alive and catches up after sleep,
and how reminders, nudges and timers reach the user as desktop notifications. On Linux every
signal has a source on at least one desktop, the notification path works everywhere with a card
fallback, and three Apple-only features are dropped. Cross-cutting decisions (processes, transport,
platform layer, test layers) are in [../DESIGN.md](../DESIGN.md) and are not repeated here.

## Today on macOS

There is no operating-system scheduler. One asyncio loop in the service ticks every 30 seconds
(`service/assistant/scheduler.py`, `run()`, `TICK_S`) and starts single-flight jobs: reminders,
the daily Brief, scheduled sends, the attention runner, mail gists, the proactive cycle
(`service/proactive/cycle.py`), mail memory, the attachment index and check-ins. Sleep and wake are
never observed by Python. They are inferred when the wall clock jumps ahead of `time.monotonic()`,
which stops during sleep (`proactive/brief_warmup.py`, `proactive/followups.py`,
`tools/timers_alarms.py`).

The service reads four signals, each by running a macOS binary:

| Signal | Command | Consumers |
|---|---|---|
| Idle time | `ioreg -c IOHIDSystem ... HIDIdleTime`, copied in `mail_memory/runner.py` (`_read_hid_idle_s`) and `proactive/cycle.py` (`hid_idle_seconds`); `attachment_index.py` and `inference/power_tier.py` reuse the runner's | Brief idle refresh, mail-memory walk, attachment index. Threshold 600 s. |
| Power | `pmset -g batt`, `pmset -g` (`mail_memory/runner.py`, `_power`, returns `(on_ac, pct, low_power)`) | Stand-down under 30%, away runs need AC or over 50%, attachment pace |
| Wake time | `sysctl -n kern.waketime` (`proactive/followups.py`, `_kernel_waketime`) | Follow-up trust window |
| Memory pressure | `sysctlbyname kern.memorystatus_vm_pressure_level` through ctypes (`memory_saver.py`, `pressure_level`) | Park the chat model after idle or under pressure |

`inference/power_tier.py` also reads other apps' GPU use (`ioreg ... AGXDeviceUserClient`) and
sends oMLX per-request GPU power caps. There is no thermal reading anywhere.

The Swift app owns the rest. `ActivityReader.swift` samples every 15 seconds, only under a server
consent lease (`service/behavior/activity.py`), and reads idle time, the frontmost app, display
sleep and console session state. `TodayView.swift` picks the Day refresh pace from idle time and
refreshes on wake. `StageMode.swift` holds a `ProcessInfo` activity (system sleep, display sleep and
`.latencyCritical`) for demo mode; `SetupGuideView.swift` holds a separate one (system sleep only)
during the model download. `FirstRunSetupView.swift` registers the login item.

Notifications are posted by the app, not the service. The service publishes hub events
(`service/assistant/hub.py`); the app receives them on `GET /assistant/events` (the stream rotates
about every 25 s) and posts through `UNUserNotificationCenter` in `Notifications.swift`, with four
action categories for nudges (`NudgeViews.swift`). Quiet hours (`service/quiet_hold.py`), the
three-per-day urgent cap and dedupe keys are server side. The one exception is timers and alarms,
which call `osascript display notification` from `tools/timers_alarms.py`; the same file's sleep
timer pauses Music or Spotify with `osascript` too. If the app fails to post, the event is not
acknowledged and replays on every stream rotation.

## Decisions

| Feature | macOS today | Linux | State |
|---|---|---|---|
| Idle seconds | `ioreg` HID idle, three copies | One provider: Mutter D-Bus on GNOME, `ext-idle-notify-v1` through a small helper on other Wayland compositors, XScreenSaver on native X11, logind `IdleHint` last, else unknown | works with a limit |
| Session lock, active, screen on or off | CoreGraphics session and display state, in the app | logind `Active` and `LockedHint`; screen state only where a source exists, otherwise null | works with a limit |
| Sleep and wake | `kern.waketime` plus clock-jump heuristics | `CLOCK_BOOTTIME` minus `CLOCK_MONOTONIC` in the 30 s tick; logind `PrepareForSleep` as the precise event | works |
| Power source and battery percent | `pmset -g batt` | `/sys/class/power_supply`, same tuple | works |
| Ask `battery_status` tool | `ioreg AppleSmartBattery` | UPower `DisplayDevice`; sysfs fields where UPower is absent | works with a limit |
| Low Power Mode (read) | `pmset -g` | power-profiles-daemon or tuned-ppd `ActiveProfile == power-saver` | works with a limit |
| Low Power Mode (set, Ask tool) | `pmset -a lowpowermode` | Same daemon, approval-gated | hidden when unavailable |
| Save power (GPU watt caps) | oMLX per-request cap, GPU-busy watch | None | dropped |
| Memory pressure and parking | `kern.memorystatus_vm_pressure_level` | PSI `/proc/pressure/memory`, `MemAvailable` fallback | works with a limit |
| Thermal state | not used | Not built | dropped |
| Hardware profile for setup and engine ceiling | `sysctl hw.memsize`, `machdep.cpu.brand_string` | `/proc/meminfo`, `/proc/cpuinfo`, sysfs DRM, NVML, amdgpu sysfs | works with a limit |
| Frontmost app (opt-in activity source) | `NSWorkspace` in the app | X11, wlroots family, COSMIC, KDE through a script; none on GNOME | works with a limit |
| Day refresh pace | `CGEventSource` idle in the app | Same rule, reads idle from the service | works |
| Clock-change refresh (wake, zone, day) | `NSWorkspace`, `NSSystemTimeZoneDidChange` | Wake event, tick comparison, `timedate1`, next-midnight timer | works |
| Sleep timer (pause Music or Spotify) | `osascript` in `_pause_media` | MPRIS `Pause` on each `org.mpris.MediaPlayer2.*` name on the session bus; owned by the system-tools subsystem (DESIGN section 6 lists MPRIS) | works with a limit |
| Notification posting | `UNUserNotificationCenter` | `org.freedesktop.Notifications` from the shell; Notification portal when sandboxed; in-card fallback | works with a limit |
| Nudge actions and click routing | Four static categories, `userInfo` | Per-notification action lists plus an id map; the card stays primary | works with a limit |
| Hub stream, replay, quiet hours | SSE to the app | Unchanged; shell is the subscriber; replay capped | works |
| Scheduler loop and autostart | Child of the app, `SMAppService` | Unchanged loop; XDG autostart or Background portal | works with a limit |
| Keep awake (demo mode, downloads) | `ProcessInfo.beginActivity` | logind inhibitor plus ScreenSaver inhibit; Inhibit portal when sandboxed | works with a limit |
| Mail resync after wake or network return | `NWPathMonitor`, wake notification | Wake event; NetworkMonitor portal or NetworkManager | works with a limit |
| Edge sensor and fullscreen | `CGWindowListCopyWindowInfo` | Owned by [surface-ui](surface-ui.md); this file only supplies the active-window state it shares | works with a limit |
| Orb animation on low power | `isLowPowerModeEnabled` | Tray icon stops animating on power-saver, screen off or reduced motion | works |
| Ideate free-memory read and GPU limit prompt | `vm_stat`, `sudo sysctl iogpu.wired_limit_mb` | Free-memory read moves to `/proc/meminfo` when Ideate is ported; prompt removed | dropped |
| Wake the machine for an alarm or Brief | not done | Not possible without privileges | dropped |
| Provisional authorization and "Get alerts" chip | `requestAuthorization` | No such state; capability readout and a test button | dropped |

## How

Every provider returns a reading, never a bare number. A reading is `(value, backend, confidence)`
and `value` is `None` when the source is unknown. A provider that returns 0 on failure is a bug,
because 0 idle seconds reads as "the user is here" and silently disables idle work.

### Where the code lives

`service/platform/linux/signals.py` holds the providers and one facade, named as in
[../DESIGN.md](../DESIGN.md) section 3. The facade methods are `idle_seconds()`, `power()`
returning `(on_ac, pct | None, low_power)`, `pressure_level()` returning the lowercase strings
`memory_saver.py` already uses (`normal`, `warn`, `critical`, `unknown`), `session_state()`
returning `(active, locked, screen_awake)` with each `bool | None`, `foreground_app()` returning a
string (`''` when unknown) and `last_wake_epoch()`. `hardware()` lives in
`service/platform/linux/hardware.py`, where DESIGN section 3 puts it, and is re-exported by the
facade. The existing macOS code moves
unchanged into `service/platform/darwin/`. The existing injection points stay and are pointed at
the facade: `cycle.idle_probe`, `runner._power` and `_hid_idle_s`, `memory_saver.pressure_level()`,
`followups.awake_since(waketime=...)`, `setup.hardware.detect_hardware(run)`.

The service uses `dbus-fast` (asyncio, MIT, Python 3.11 or newer) for D-Bus. The bundled CPython
3.13 satisfies that. The shell may not use it (it is standard library and `gi` only) and talks to
D-Bus through `Gio`. The service is a child of the shell and inherits `DBUS_SESSION_BUS_ADDRESS`,
`WAYLAND_DISPLAY`, `DISPLAY` and `XDG_RUNTIME_DIR`.

A new route, `GET /platform/signals`, returns every current value with the chosen backend per
signal. The Day tab's pace logic, Settings ("why is this unavailable") and `harbor doctor` read it,
so no second process re-implements a probe. Each backend probe has a 2 second timeout so a broken
bus cannot stall startup. Polled backends cache for 5 seconds; the mail-memory `_cached` helper
keeps its existing 30 second TTL for the power tuple.

### Idle seconds

Probe chain, first source that answers wins. Selection is by what answers, not by distro name.

1. **GNOME, Wayland or X11.** Session bus, name `org.gnome.Mutter.IdleMonitor`, path
   `/org/gnome/Mutter/IdleMonitor/Core`, method `GetIdletime()`, returns `uint64` milliseconds
   (unit not confirmed; see Not yet proven, item 1). Same-user processes may call it.
2. **Other Wayland compositors.** A small helper, `harbor-wl-helper` (Rust, `wayland-client`, one
   build per architecture), binds `ext_idle_notifier_v1` and creates input-only notifications with
   `get_input_idle_notification` (interface version 2). That variant ignores idle inhibitors, so a
   playing video does not hide the fact that nobody touched the keyboard, which matches
   `HIDIdleTime`. The helper registers timeouts of 30 s, 120 s and 600 s and prints one JSON line
   per `idled` and `resumed` event. The service turns events into a lower bound: after `idled`
   at time T, idle is `T + (now - idled_at)`; after `resumed`, idle is `now - resumed_at` while
   that is under 30 s. Harbor only compares against 600 s (`AWAY_AFTER_S`, `IDLE_AFTER_S`, the Day
   pace), so a lower bound is enough. Any new consumer that needs exact seconds under 30 would get
   a wrong answer; do not add one. If the compositor offers only version 1, use
   `get_idle_notification`, which is inhibitor-aware, and report confidence `low`. Version 1 only
   is the case for Wayfire and Louvre, and for KWin before the release that added version 2: the
   KWin source on its master branch advertises version 2 and the protocol table lists KWin 6.7, but
   no earlier release was checked, so assume Plasma 6.6 and older answers with version 1.
3. **Native X11 only.** `XScreenSaverQueryInfo` through `ctypes` on `libXss.so.1`, `idle` in
   milliseconds. Check the extension exists first; when it is missing the call returns 0 without
   filling the struct. Never use this when `XDG_SESSION_TYPE` is `wayland`: under Xwayland it sees
   only X clients' input and native Wayland use looks like idleness.
4. **Last resort.** logind session `IdleHint` and `IdleSinceHint` on the system bus. Treat as
   idle only when `IdleHint` is true, with `idle = now - IdleSinceHint`. Many desktops never set
   it, so it is never preferred over a direct source.
5. Otherwise `None`. The consumers already treat `None` as "in use", so the Brief is never
   regenerated on idle. That is safe and also the worst degradation.

The three macOS copies collapse into `facade.idle_seconds`. `libXss` is loaded with `dlopen`, so
it is never a hard dependency.

Not used: `org.freedesktop.ScreenSaver GetSessionIdleTime` (not in the freedesktop spec; unreliable
on KDE Wayland), libinput or `/dev/input` (needs root or the input group and is keylogger-class
access), `xprintidle` (X11 only, extra package), KIdleTime (pulls Qt into the service).

### Session state

System bus, name `org.freedesktop.login1`. Find the session with `Manager.GetSessionByPID` or
`XDG_SESSION_ID`. Read `Session.Active` and `Session.LockedHint`; subscribe to the session's `Lock`
and `Unlock` signals and to `PropertiesChanged`. `session_active = Active and not LockedHint`.
`LockedHint` is advisory and set by the desktop, so locked state may be missing; report `None`
then. Screen on or off: X11 through `DPMSInfo`; GNOME through
`org.gnome.Mutter.DisplayConfig` power-save mode; wlroots through `wlr-output-power-management` in
the helper; KDE and COSMIC have no known source and report `None` (all but DPMS are unconfirmed;
Not yet proven, item 5). The activity lease schema already allows null for both fields. Screen
state is never a reason to stop work on its own; Harbor gates on idle.

### Sleep and wake

Two layers, both in the service.

- **No dependencies.** On each 30 s tick record `clock_gettime(CLOCK_BOOTTIME) - time.monotonic()`.
  Growth above 1 second since the previous tick means the machine slept, and the wake instant is
  now. At startup with no history, the wake time is service start. This replaces
  `followups._kernel_waketime`. `time.monotonic()` on Linux is `CLOCK_MONOTONIC`, which pauses in
  suspend, so every existing wall-clock-versus-monotonic check (`SLEEP_GAP_S = 3 h` in
  `brief_warmup.py`, `SLEEP_JUMP_S = 120 s` in `followups.py`, the 30 s re-read in
  `timers_alarms.py`) keeps working unchanged. Do not switch the service to `CLOCK_BOOTTIME`;
  use it only to measure suspend time.
- **Precise.** The shell subscribes to `org.freedesktop.login1.Manager.PrepareForSleep(start)` on
  the system bus. On `false` it calls `POST /platform/wake`, which arms the existing return
  refresh (`proactive/return_refresh.py`) and triggers the 20 s mail resync.

For model downloads the service takes a logind delay inhibitor (`Inhibit("sleep", "Harbor",
"Saving download progress", "delay")`), writes its byte counters when `PrepareForSleep(true)`
arrives, then closes the file descriptor. Delay inhibitors are ignored after `InhibitDelayMaxSec`,
which defaults to 5 seconds in `logind.conf`, so the snapshot must finish well inside that.

`followups.apple_mail_current` (`pgrep Mail`, `ps -o etime=`) is Mail.app specific. It is replaced
by the Linux mail provider's own sync receipt; the mail subsystem owns that.

False wakes exist. An NTP or manual clock step over two minutes looks like a wake to the existing
wall-versus-monotonic checks (`awake_since`, `brief_warmup`), because they compare the wall clock.
It does not fool the `CLOCK_BOOTTIME` minus `CLOCK_MONOTONIC` comparison, which the wall clock
does not enter. A paused VM may fool either, depending on how the host presents guest time (not
measured). Hibernate may not advance `CLOCK_BOOTTIME` on every kernel and clock; the
wall-versus-monotonic check stays as the fallback.

### Power source and battery

`_power()` on Linux iterates `/sys/class/power_supply/*`:

- skip entries whose `scope` is `Device` (Bluetooth mice, game pads);
- type `Mains` or `USB*` with `online` = 1 means AC;
- type `Battery` gives `capacity` (percent) and `status`;
- type `UPS` counts as battery, keeping today's rule;
- no `Battery` entry means `pct = None`, which already counts as AC, so desktops are unchanged.

`low_power` comes from the power-profile reader below. This path needs no daemon and works inside
Flatpak. Two batteries, USB-PD charger type strings and docks vary by driver; the filter needs
fixtures from real laptops (Not yet proven, item 8).

The Ask `battery_status` tool (`service/tools/system_control.py`) uses UPower:
`org.freedesktop.UPower`, `GetDisplayDevice`, then `Percentage`, `State`, `TimeToEmpty`, `Energy`,
`EnergyFull`, `EnergyFullDesign`, `Capacity` (health percent) and `ChargeCycles`. Only
`ChargeCycles` documents `-1` as unknown; for the other properties the UPower page says `0` or an
empty value means "not set", so treat `0` from `TimeToEmpty`, `Energy` and `Capacity` as unknown.
The cycle-count property is `ChargeCycles` (int32). The UPower Device page has no `CycleCount`.
Without UPower the tool falls back to `energy_full`, `energy_full_design` and `cycle_count` in
sysfs where the driver reports them, and omits the rest.
The service also subscribes to UPower `PropertiesChanged` on `OnBattery` so the state updates
before the 30 s cache expires. UPower is a Recommends.

### Power profile (Low Power Mode)

System bus. Try `org.freedesktop.UPower.PowerProfiles` at `/org/freedesktop/UPower/PowerProfiles`
first, and `net.hadess.PowerProfiles` at `/net/hadess/PowerProfiles` if the new name has no owner.
Read `ActiveProfile` (`power-saver`, `balanced`, `performance`); `low_power` is
`ActiveProfile == "power-saver"`. Subscribe to `PropertiesChanged`. The new name has been in use
since power-profiles-daemon 0.20 (February 2024); the old name still works in 0.21 but some
distributions removed its service file, so the code must not require it. Fedora uses `tuned-ppd`.
At the time of KDE bug 498590 it answered only to the old name, which is why the old name must
stay in the chain; whether current `tuned-ppd` also owns the new name is not confirmed (item 9).
Where no daemon answers, `low_power` is `False`. The `ActiveProfile` property name is from memory
(Not yet proven, item 9).

Power-saver is not macOS Low Power Mode. Harbor treats it only as a hint to back off.

The setter (the `pmset -a lowpowermode` branch of `tools/system_extras.py`) becomes an
approval-gated Ask tool that writes `ActiveProfile` (`power-saver` or `balanced`). It is hidden
when no daemon answers. Whether polkit allows it for an active local session is from memory.

### Memory pressure

`pressure_level()` reads `/proc/pressure/memory` on every 30 s tick. Format: a `some` and a `full`
line, each with `avg10`, `avg60`, `avg300` and `total`. Starting thresholds, not measured:

- `WARN`: `some avg10 >= 10`, or `MemAvailable < 15%` of `MemTotal`.
- `CRITICAL`: `full avg10 >= 5`, or `some avg10 >= 40`; two consecutive samples.

When the file is absent (kernel built without PSI, or shipped with it off until `psi=1`), fall back
to `MemAvailable` below 10% (warn) or 5% (critical) plus a rising `pswpin` in `/proc/vmstat`. When
neither readable, return `UNKNOWN`, which never parks. Parking needs hysteresis and a minimum
resident time, because Harbor's own engine can raise the pressure that parks it.

A PSI trigger (write `some 150000 2000000` to the file and poll the descriptor) gives lower latency.
The kernel accepts windows of 500 ms to 10 s, but an unprivileged trigger needs a window that is a
multiple of 2 seconds, so a 1 second window would be refused. Not used in v1.

`memory_saver.py` and `idle_unloader.py` call the oMLX HTTP client directly. They move behind the
engine adapter in [../DESIGN.md](../DESIGN.md) section 7 (`status`, `unload`, `load`). On a machine
with a discrete GPU, VRAM is the scarce resource, so `decide()` also takes
`hardware().free_vram_bytes`. The Apple rationale ("Metal cannot swap wired memory") and
`PARK_AFTER_S` of 5 minutes were measured on Apple unified memory and are placeholders here.

To keep systemd-oomd from killing the model first, the engine is started in its own `systemd
--user` scope with `ManagedOOMPreference=avoid`. The property and value exist. The systemd
documentation limits it: it needs extended attributes, it is not recursive, and for memory-pressure
kills it is honoured only when the unit's cgroup is owned by root or by the same user as the
monitored ancestor cgroup. For swap-based kills it is honoured only for root-owned cgroups, so a
user scope gets no protection there. Whether it helps depends on which cgroup the distribution has
oomd monitor (item 10).

### Hardware profile

`detect_hardware()` replaces the `sysctl` calls in `service/setup/hardware.py`.

- RAM total: `MemTotal` in `/proc/meminfo`. RAM available: `MemAvailable` (also replaces
  `vm_stat` in `ideate/engine.available_bytes` when Ideate returns).
- CPU model: `model name` in `/proc/cpuinfo` on x86-64; `Model` or the device-tree model on
  aarch64; `lscpu` as fallback. Architecture is normalised (`aarch64` becomes `arm64`) in
  `service/platform/info.py`.
- GPU identity: `/sys/class/drm/card*/device/{vendor,device,driver}`. Device enumeration for
  engine selection stays with `llama-server --list-devices` as in
  [../DESIGN.md](../DESIGN.md) section 7; this file only reads sizes.
- AMD memory: `mem_info_vram_total`, `mem_info_vram_used`, `mem_info_gtt_total` under the device
  directory. APUs count as unified (VRAM is a carve-out, GTT is shared system memory).
- NVIDIA memory: `nvidia-ml-py` (`nvmlDeviceGetMemoryInfo`) when `libnvidia-ml.so.1` loads. Every
  call is wrapped in `try/except`, because a driver and library mismatch fails with an
  undefined-symbol error; on failure the profile keeps sysfs identity only. `nouveau` shows
  identity only.
- Intel memory: identity from sysfs only. Arc VRAM reporting is unconfirmed.
- Each GPU is classed discrete, integrated or unified. Fit rule for the setup tier: discrete uses
  free VRAM plus a bounded share of RAM for offload; unified uses a share of `MemTotal`; CPU-only
  uses a share of `MemAvailable`. The shares are not measured and are set from engine runs
  (inference-engine owns the numbers). The 0.90 `MEMORY_CEILING_SHARE` in `engine/manager.py` is
  wrong for a discrete GPU box and uses the same profile-aware figure.
- Ask `system_status`: `/etc/os-release` `PRETTY_NAME`, `uname -r`, `os.statvfs` on `/` and
  `$HOME`, `/proc/uptime`, memory from above.

`vulkaninfo`, `lspci` and `nvidia-smi` are not dependencies. `nvidia-smi --query-gpu` is a last
fallback if NVML fails.

### Frontmost app (opt-in activity source)

Default off, consent-leased, and it collects only an app id, never a window title. The lease
protocol, 90 s expiry and 15 s sampling cadence do not change; `service/behavior/activity.py`
accepts any id matching `^[A-Za-z0-9._-]{0,180}$`. The collector is the shell (or a small process
it owns), because only the session can see windows.

| Desktop | Source |
|---|---|
| X11 | `_NET_ACTIVE_WINDOW`, then `WM_CLASS` (second field) |
| Sway, Hyprland, niri, river, labwc, Wayfire | `wlr-foreign-toplevel-management` v3 in `harbor-wl-helper`; track toplevels whose state includes `activated` (value 2), read `app_id` |
| COSMIC | `zcosmic_toplevel_info_v1` (v3) in the helper; `activated` state and `app_id` |
| KDE Plasma Wayland | A short KWin script written to `$XDG_RUNTIME_DIR`, loaded with `org.kde.KWin` `/Scripting` `loadScript` and run; it connects `workspace.windowActivated` (Plasma 6; `clientActivated` on Plasma 5) and calls a Harbor session-bus name with `resourceClass` only. Unloaded when the source is switched off. |
| GNOME Wayland | None. Reports `''`. |

The id is the `.desktop` id or `app_id`, lowercased (for example `org.mozilla.firefox`); anything
that does not match the regex becomes `''`. The helper keeps `activated` state in memory, so a 15 s
sample needs no Wayland round trip. Without app names, the availability prototypes in
`service/behavior/availability.py` lose their `app:` support and inference quality drops. The
feature is off by default, so shipping degraded is acceptable. The KWin script route has no stable
external contract across Plasma releases.

### Day pace and clock changes

`DayRefreshPace.interval(notchOpen:secondsSinceInput:)` is ported unchanged (shared vectors, see
Tests). The rule is 30 s when the card is open or there was input in the last 600 s, and 300 s
otherwise. The second condition needs an idle reading while the card is closed, so the pace is
decided in the service, which already has the idle facade, or the shell reads
`GET /platform/signals` every 30 s. If the shell polled only while the card is open, a user at the
keyboard with the card closed would get the 300 s pace, which differs from macOS. Clock events come from the service: wake (above), time-zone change (`timedate1`
`PropertiesChanged` on `Timezone`, system bus, from memory), clock step (the 30 s tick compares
wall time against monotonic, so detection can lag 30 s, which is fine for Day), and day rollover (a
timer to the next local midnight, recomputed each tick). `os.timerfd_create` with
`TFD_TIMER_CANCEL_ON_SET` would detect steps exactly but is not needed in v1.

The status icon stops animating when `low_power` is true, the screen is off, or reduced motion is
set (read through the Settings portal, `org.freedesktop.portal.Settings.Read`, so it works in a
sandbox).

### Posting a notification

The service never posts. It publishes hub events, the shell is the subscriber and the notifier.

The shell holds one `NotificationBackend` with two implementations:

- **Unsandboxed:** `org.freedesktop.Notifications` on the session bus through `Gio`. At startup call
  `GetServerInformation` and `GetCapabilities`. No owner for the name means "no server" mode.
- **Flatpak (after v1, a reduced edition):** `org.freedesktop.portal.Notification` v2, `AddNotification(id=event_id,
  {title, body, priority, default-action, buttons, display-hint, category})`. Reusing the id
  updates in place, so no id map is needed. The portal cannot report whether the notification was
  shown. Notifications flagged persistent are removed when the app's last window closes. Portal
  button purposes (`call.accept` and the like) match none of Harbor's actions, so plain labels are
  used.

Per event on the direct path:

```
Notify(app_name="Harbor", replaces_id=ids.get(event_id, 0), app_icon="harbor",
       summary, body, actions, hints, expire_timeout=-1)
```

| Event | Hints |
|---|---|
| reminder, nudge, urgent_notice, checkin, attention_added, google_signin_expired | `urgency=1`, `desktop-entry=harbor` |
| timer or alarm ringing | `urgency=2`, `resident=true`, `expire_timeout=0`, `category=alarm.ringing` on the portal |
| `harbor_did`, `scheduled_send_missed`, `scheduled_send_unknown`, the "unknown outcome" notices | `urgency=1`, `transient=true` |

`OverlayModel.handleAssistantEvent` is the list of what the macOS app posts, and the shell's
handler must cover every case in it that calls `Notifications.deliver`; the table names the
common ones, not all. The new `timer_fired` event is published durable with `expires_at`, so a
ring that the shell was not running to show is dropped rather than replayed hours late, and it is
not added to `quiet_hold.HELD_TYPES`, because timers and alarms ring during quiet hours today.

`desktop-entry` needs an installed `harbor.desktop`; without it a click may not focus Harbor on
GNOME Wayland. Titles keep their emoji prefixes; they are cosmetic and every notification must read
correctly as plain text, because servers may ignore markup, icons, sound and actions.

**Id map.** The spec has no query for delivered notifications. The shell keeps
`event_id -> notification id` (a `uint32`) and drops an entry on `NotificationClosed`. The map is
saved at `$XDG_STATE_HOME/harbor/notifications.json` (mode 0600) and pruned after 24 hours, so a
restarted shell still matches `ActionInvoked` for notifications the server kept. Server restarts
invalidate ids. Entry shape:

```json
{"evt_123": {"nid": 42, "nudge_id": "n_9", "kind": "nudge", "act_index": 0, "at": 1764720000}}
```

The nudge prompt text stays in memory unless the service cannot rebuild it from `nudge_id`; check
that when the executor is written.

**Sound.** If `GetCapabilities` lists `sound`, send the `sound-name` hint using freedesktop
sound-theme names: `message-new-instant` for nudges and other notifications (macOS uses its
default sound there) and `alarm-clock-elapsed` for timers and alarms, the only place macOS uses
`Glass`. The sound naming specification has no bare `complete` name, only `complete-download` and
similar, so none is used. Otherwise the shell plays the sound itself (a short file in
`share/`, played with `pw-play` or `paplay`, whichever exists) and sets `suppress-sound=true`. Do
Not Disturb must silence it; the shell checks the server's DND state only where readable (see
Do Not Disturb below).

**Failure policy.** On a D-Bus error retry twice with backoff, then show the card and return
handled. On "no server" return handled at once, show the in-card notice and put a count badge on
the status icon (on GNOME's AppIndicator host the due count goes in `XAyatanaLabel`). `deliver()` must never return "not handled" for a missing server, because that is
the macOS behaviour that replays an event forever.

**Setup page.** The "Get alerts for reminders" chip becomes a capability readout (server name,
actions yes or no, sound yes or no) and a "Send a test notification" button. There is no first-ask
prompt on Linux.

**Do Not Disturb.** The server enforces it; Harbor keeps its own quiet hours as the policy owner.
Harbor does not read DND state except where the system-tools subsystem already does.

### Actions and click routing

Notify actions are a flat `[key, label, key, label, ...]` list, offered only when the server lists
the `actions` capability. The four macOS categories become per-notification lists:

These are the sets registered in `Notifications.registerNudgeCategories`:

| Old category | Actions (key: label) |
|---|---|
| `HARBOR_NUDGE` | `useful`: Useful, `not_now`: Not now, `wrong`: Wrong |
| `HARBOR_NUDGE_UNDO` | `undo`: Undo, then the three above |
| `HARBOR_NUDGE_ACT` | `do_it`: Do it, then the three above |
| `HARBOR_NUDGE_UNDO_ACT` | `undo`: Undo, `do_it`: Do it, then the three above |

Five actions is more than many servers show. Where the server shows fewer, keep the first two
(Undo or Do it first, then Useful) and leave the rest to the card.

Key `default` is the body click. It opens the same place as today: Day for reminders, Brief for
urgent notices (title suffix `:Needs your attention`), Ask for "Harbor is ready".

On `ActionInvoked(id, key)` the shell looks up the id map, posts to the service exactly as
`NudgeResponse.from` does in `NudgeViews.swift` (ported), and closes the notification unless it is
resident. If the server emits `ActivationToken` before `ActionInvoked`, pass the token to the
focus request. The shell must be alive to receive the signal. If it is not running the action is
lost, so Undo and Useful stay available in the card after the next launch. Nudge cards in the
panel duplicate every action and are the primary UI; the notification is a courtesy.

### Hub, subscribers, quiet hours

Transport, replay, `quiet_hold`, caps and dedupe keys are unchanged and nothing on Linux holds
events locally. The shell keeps `GET /assistant/events` open for its whole life, over the Unix socket in
[../DESIGN.md](../DESIGN.md) section 3. The hub carries only per-session things to the shell
(notifications, clipboard, portal dialogs, capture); account providers and their send and write
executors run inside the service and do not go through it.
[../DESIGN.md](../DESIGN.md) section 10 removes the "has a subscriber" gate from the proactive
cycle, mail memory and the outbox, so a crashed shell no longer silently stops the Brief; the
subscriber check remains only to decide whether a notification can be delivered. `claim` and `ack`
already stop two subscribers from double-delivering. A cap on `event_attempt` (see Changes) means
a notifier that cannot deliver gives up after 5 tries instead of replaying every 25 seconds.

### Autostart and lifetime

The scheduler loop stays in-process. First-run setup writes `~/.config/autostart/harbor.desktop`
(the setting toggles `Hidden=true`), replacing `SMAppService`. In a Flatpak, call
`org.freedesktop.portal.Background` `RequestBackground` with `autostart=true` and a command line;
`SetStatus` takes a message of up to 96 characters. On Sway, Hyprland and niri, setup shows the one
line to put in the compositor config (`exec` or `spawn-at-startup`), as
[../DESIGN.md](../DESIGN.md) section 3 says. Harbor never runs while logged out; a scheduled send
due while it is not running still becomes `scheduled_send_missed`.

The machine is never woken. An alarm will not ring in suspend (same as macOS), so the alarm
confirmation says when the machine may be asleep. Missed schedules catch up on resume through the
existing pending-slot logic (`scheduler.py` around lines 515-545).

Time zone: `attention/detectors.local_timezone` gains `timedatectl show -p Timezone --value` and
`/etc/timezone` as candidates. Without them, a regular-file `/etc/localtime` (some containers,
NixOS, Ubuntu on WSL) yields no zone and blocks time-sensitive actions.

### Keep awake

Held by the service, which owns demo mode (`service/stage_mode.py`, 4 hour maximum) and downloads.

- **Unsandboxed.** `org.freedesktop.login1.Manager.Inhibit("sleep:idle", "Harbor", "Demo mode",
  "block")` returns a file descriptor; the lock lasts until every copy is closed. Also
  `org.freedesktop.ScreenSaver.Inhibit("Harbor", "Demo mode")` and keep the cookie; it ends on
  `UnInhibit` or when the client leaves the bus. Do not take `handle-lid-switch`: a closed lid
  still sleeps, as on macOS.
- **Downloads.** Take only the sleep inhibitor. Release it on completion or failure.
- **Sandboxed.** Inhibit portal v3, `Inhibit(window, flags=4|8, {reason})` (4 suspend, 8 idle),
  released by `Request.Close()`. The call takes a window identifier, so the shell makes it; whether
  an empty identifier is accepted from the service is not confirmed (item 14).
- **Bare compositors.** Sway and similar blank the screen through `swayidle` or `hypridle`.
  `hypridle` also honours D-Bus idle inhibitors and `systemd-inhibit --what=idle` locks by default
  (its `ignore_dbus_inhibit` and `ignore_systemd_inhibit` options default to false), so the
  `ScreenSaver.Inhibit` and logind calls above already reach it. `swayidle` is believed to honour
  only Wayland `idle-inhibit-unstable-v1`; that was not confirmed. The helper creates an inhibitor
  tied to a surface for this case.

Auto-release after 4 hours. `harbor doctor` shows which route succeeded; a keep-awake that fails
silently on a bare compositor would let the screen blank mid-demo.

### Network return

The service subscribes to `org.freedesktop.portal.NetworkMonitor` (`changed`, `GetStatus`) and
emits `network_up`; mail resyncs 10 seconds later, as `MailReader` does today. Where the portal is
absent it falls back to NetworkManager `StateChanged` on the system bus. This layer only emits the
event; sync logic belongs to the mail subsystem. Portal behaviour with VPNs and captive portals,
and whether it serves unsandboxed callers, is unverified (item 17).

## By desktop

Legend: Full works as on macOS. Partial works with a stated limit. None reports unknown or hides.

| Feature | GNOME Wayland | KDE Plasma Wayland | COSMIC | wlroots (Sway, Hyprland, niri, river, labwc) | X11 (Xfce, Cinnamon, MATE, KDE X11, i3) |
|---|---|---|---|---|---|
| Idle seconds | Full (Mutter D-Bus) | Partial (helper; v2 only on newer Plasma, otherwise v1 and inhibitor-aware) | Full (helper, v2) | Full (helper, v2); Wayfire v1 is Partial | Full (XScreenSaver, native X only) |
| Session lock and active | Full | Partial (`LockedHint` unverified) | Partial | Partial (locker may not set hint) | Partial |
| Screen on or off | Partial (unverified) | None | None | Partial (unverified) | Full (DPMS) |
| Sleep and wake | Full | Full | Full | Full | Full |
| Battery and AC | Full | Full | Full | Full (sysfs; UPower if installed) | Full |
| Low power mode | Full | Full | Partial (daemon not confirmed) | Partial (needs daemon) | Partial (needs daemon) |
| Memory pressure | Full (kernel dependent) | Full | Full | Full | Full |
| Hardware profile | Full | Full | Full | Full | Full |
| GPU power caps | None (dropped) | None | None | None | None |
| Frontmost app | None, `''` | Partial (KWin script) | Full | Full | Full |
| Notification posting | Full | Full | Partial (capabilities unverified) | Partial (needs mako, dunst, swaync or fnott) | Full |
| Notification buttons | Partial (banner only, unverified) | Partial (unverified) | Partial (unverified) | Partial (default action; others by menu or keybind) | Partial (unverified) |
| Notification sound | Partial (shell plays it) | Partial | Partial | Partial | Partial |
| Keep awake | Full | Partial (`ScreenSaver.Inhibit` needs a retest; logind is used too) | Partial (unverified) | Partial (logind yes; screen via helper) | Full |
| Autostart | Full | Full | Full | Partial (config line) | Full |
| Wake from sleep for alarms | None | None | None | None | None |
| Network-return trigger | Full | Full | Full | Full | Full |

The network row assumes the NetworkMonitor portal answers an unsandboxed caller on every
desktop; the portal page only describes sandboxed callers (item 17).

GNOME 50 removed the X11 session, so on GNOME the X11 column applies only to older releases
(Ubuntu 24.04 LTS).

### By distro

Signals do not depend on the distro. Only package names and defaults differ.

- **Ubuntu, Debian, Mint:** `upower` (Recommends), `power-profiles-daemon`, `libxss1` for X11 idle
  (Suggests). Ubuntu ships a GNOME notification server and AppIndicator; Debian and Mint use their
  desktop's own.
- **Fedora, RHEL-family:** `upower`, `libXScrnSaver`. Fedora 41 moved Workstation and the KDE and
  Budgie spins to `tuned-ppd` instead of power-profiles-daemon (other editions were not checked).
  The old bus name must stay in the probe chain for it. Fedora enables systemd-oomd by default
  (from memory).
- **Arch, Manjaro:** `upower` and `power-profiles-daemon` are optional; `libxss`. Minimal installs
  have no notification server on wlroots; recommend `mako` or `dunst`.
- **openSUSE:** `upower`, `power-profiles-daemon`, `libXss1`. Tumbleweed had a packaging problem
  when the legacy `net.hadess` service file was removed, which is why the new name is tried first.
- **Pop!_OS:** `power-profiles-daemon` or `system76-power` (unverified); COSMIC session.
- **Minimal wlroots setups on any distro:** a notification server is a hard recommendation;
  without one, notifications appear only as the in-card notice and a status icon badge.
- NVML library name varies (`libnvidia-ml1`, `nvidia-utils`, `xorg-x11-drv-nvidia-cuda-libs`); the
  names are from memory (item 11).

Flatpak (the later reduced edition) needs explicit D-Bus permissions for each system-bus name used
above (`login1`, `UPower`, both power-profile names, `timedate1`, `--device=dri` for GPU nodes),
or the signal degrades to a portal route or `None`. `/sys/class` is shared read-only, so sysfs
power-supply and DRM reads work. Snap interface names are not verified at all.

## Dropped

| Feature | Why | What the user gets instead |
|---|---|---|
| Save power: GPU power caps (15 W battery, 10 W background), other-app GPU-busy watch, oMLX cap lift | These use an Apple-silicon firmware cap through oMLX. No Linux engine takes a per-request cap, vendor caps need root, and the numbers were measured on Apple unified memory. | `capping_engine()` returns false, `/power` reports `applies=false`, and the Save power row is hidden. CPU-side gating stays (`idle.foreground_busy`, stand-down under 30% battery, away runs need AC or over 50%). A laptop on battery running a local model is not throttled on the GPU. |
| Thermal-state gate | It does not exist on macOS either, and Linux has no single thermal-state API. | Optionally a plain temperature in Ask `system_status` from `/sys/class/thermal` or hwmon, never presented as throttle state. |
| Ideate GPU wired-limit prompt | A macOS kernel setting, no general Linux equivalent (an AMD APU analogue exists and is too narrow). | Nothing is shown. When Ideate returns, it reads free RAM and VRAM headroom. |
| Waking the machine for an alarm, Brief or scheduled send | Needs privileges (`WakeSystem=` is for the system manager, `rtcwake` needs root); macOS does not do it either. | Catch-up on resume; the alarm confirmation says a sleeping machine will not ring. |
| Provisional authorization and the "Get alerts" chip | No authorization state exists in the freedesktop spec or the portal. | Capability readout and a test notification button. |
| Static notification categories and `userInfo` | Not in the spec. | Per-notification action lists and a persisted id map; portal targets in sandboxes. |
| GNOME Wayland frontmost-app capture | `org.gnome.Shell.Introspect.GetWindows` is denied to ordinary clients, and unsafe mode would weaken a security setting. | An empty app id; the feature is opt-in and degrades by design. The GNOME extension supplies a window list later (M6). |
| App Nap and `.latencyCritical` | GNOME and KDE do not throttle background apps by default. | Sleep and idle inhibitors only. |
| Lid state as a Harbor input | No behaviour uses it. | UPower `LidIsClosed` and `LidIsPresent` stay readable for a later docked mode. |
| `osascript display notification` | macOS only. | Hub event `timer_fired`, posted by the shell. |

## Changes to existing code

Paths are under `service/` unless noted. Fixes marked "(also in DESIGN section 10)" repeat that
table so this file is complete on its own.

| Where | What is wrong on Linux | Fix |
|---|---|---|
| `mail_memory/runner.py` (`_read_hid_idle_s`, `_power`), `proactive/cycle.py` (`hid_idle_seconds`, `idle_probe`) | Spawn `ioreg` and `pmset`. A missing binary returns `None`, so idle work never runs. | Both read the facade. Keep the tuple contracts. |
| `inference/power_tier.py` (`capping_engine`, `refresh_away`), `power_api.py` | GPU baseline loop calls `ioreg` and `proc_pidpath`; `local_peer.process_path` is Darwin only. | `capping_engine()` returns false off Darwin; `refresh_away` reads nothing; `/power` reports `applies=false`. Keep `idle.foreground_busy()`. |
| `memory_saver.py`, `idle_unloader.py` | `pressure_level()` uses a Darwin sysctl; both call the oMLX client. | PSI reader; engine-neutral client; hysteresis. |
| `proactive/followups.py` (`_kernel_waketime`, `apple_mail_current`) | `kern.waketime` missing; `apple_mail_current` needs Mail.app. | `facade.last_wake_epoch()`; the mail provider's sync receipt. |
| `tools/timers_alarms.py` (`_notify` at line 103, called from `_fire` at lines 299 to 304; `_pause_media` at line 363) | Calls `osascript`. The missing binary is caught (`except Exception: pass`), so nothing raises and nothing rings: a timer fails silently. The sleep timer's media pause fails the same way. | Publish a durable hub event `timer_fired` with `expires_at`; the shell posts it. MPRIS `Pause` replaces `_pause_media`. |
| `assistant/store.py` (`event_attempt`, line 1807) | Counts attempts with no cap, so an undeliverable event replays forever and holds reminders pending. | Cap at 5, then mark undeliverable and surface it in the card. |
| `assistant/store.py` (`native_alarm_covers`, line 1814) | Suppresses Harbor's own alert when an Apple Reminders alarm exists. | Return false on Linux unless a Linux reminders integration is explicitly on. |
| `has_subscribers` gates: `assistant/scheduler.py` (324, 727, 808), `proactive/cycle.py` (1551, 1569), `proactive/autoadd.py` (844), `attachment_index.py` (330), `mail_memory/runner.py` (894), `assistant/mail_gists.py` (1021), `assistant/sync_status.py` (269), `assistant/day_plan_email.py` (362, 395), `mail_attachments.py` (2716), `assistant/outbox.py` (127, `app_connected`) | A tray shell that is not connected stops the Brief, mail gists, attachment index and check-ins. | Classify each: keep the gate only where it protects delivery of a notification; remove it elsewhere (also in DESIGN section 10 for outbox, bridge and cycle). |
| `setup/hardware.py`, `setup/guide.py` (`host_macos_major` at 93-98 returns `None` off macOS; the `x86_64` test at about 162), `config/__init__.py` (`_intel_mac`, 1190-1192), `config/provider_credentials.py` (`_reuse_enabled`, 41-42) | `sysctl` fails, RAM reads 0; `platform.machine() == "x86_64"` means Intel Mac, so every Linux PC is told it needs Apple silicon. | `platform/info.py`, `detect_hardware()` above (also in DESIGN section 10). Chip default `Apple silicon` goes. |
| `engine/manager.py` (`MEMORY_CEILING_SHARE`, around line 186) | 90% of RAM as an engine ceiling. | Profile-aware figure from `hardware()`; inference-engine sets the numbers. |
| `tools/system_control.py` (`battery_status`), `tools/system_extras.py` (183, 455-495) | `ioreg`, `pmset -a`, `sw_vers`, `memory_pressure`, `df /System/Volumes/Data`. | UPower and sysfs; `ActiveProfile` setter; `/etc/os-release`, `statvfs`, `/proc/uptime`. |
| `attention/detectors.py` (`local_timezone`, 62-112) | No zone unless `/etc/localtime` resolves as on macOS; quiet hours then misfire. | Add `timedatectl` and `/etc/timezone`; watch `timedate1` (also in DESIGN section 10). |
| `behavior/activity.py`, `behavior/availability.py` | Accept `''` for the app id, but `availability.has_active_app_support` then lacks `app:` descriptors. | No change to the schema; add a test that GNOME-style empty ids degrade cleanly. |
| `ideate/engine.py` (`available_bytes`, 67-85) | Parses `vm_stat`. | `/proc/meminfo` and free VRAM, when Ideate is ported. |
| Tool descriptions and setup copy | Mention Full Disk Access, System Settings, "on this Mac". | Wording layer keyed by platform (DESIGN section 10); re-benchmark changed descriptions. |
| Swift `Notifications.swift`, `ActivityReader.swift`, `StageMode.swift`, `TodayView.swift` (`DayRefreshPace`) | Apple frameworks. | Not ported; their pure logic (`ActivityIntervals.take`, `DayRefreshPace.interval`, `NudgeResponse.from`, `StageMode` timing) is ported to Python with shared vectors. |

A new `harbor-wl-helper` binary is needed for idle on non-GNOME Wayland, frontmost-app on wlroots
and COSMIC, and bare-compositor idle inhibit. It is not in the process list or the package tree in
[../DESIGN.md](../DESIGN.md); see Not yet proven, item 20.

## Tests

Layer numbers refer to [../DESIGN.md](../DESIGN.md) section 12.

| Layer | What | Proves |
|---|---|---|
| 1. Shared logic vectors | `DayRefreshPace.interval`, `ActivityIntervals.take`, `NudgeResponse.from`, quiet-hour and urgent-cap cases exported from the Swift checks | Python ports behave like the originals |
| 2. Service suite on Linux | Classify each existing test touching `ioreg`, `pmset`, `sysctl`, `osascript` as skip (Darwin-only) or port. New unit tests: idle chain order and `None` handling; `_power()` against fixture `/sys/class/power_supply` trees (laptop, desktop, UPS, two batteries, Bluetooth device scope); PSI parser with and without the file; boot-time wake bookkeeping with an injected clock; event-attempt cap; `native_alarm_covers` false; `capping_engine` false; a provider that returns 0 is rejected by a contract test | Provider logic and the failure-safe rules |
| 3. Fakes for the desktop | `python-dbusmock` for logind (`PrepareForSleep`, `Lock`, `Active`), UPower, power-profiles-daemon under both bus names, `org.freedesktop.Notifications` (with and without `actions` and `sound`, and with no owner), the Notification and NetworkMonitor portals, Mutter IdleMonitor | The D-Bus call shapes and the fallbacks |
| 3. Notification flow | Fake server records `Notify` arguments; test fires `ActionInvoked` and `NotificationClosed`; restart the shell and replay | Id map, replace-in-place, no infinite replay, action reaches the service |
| 4. Shell under headless compositors | `sway` headless: the helper's idle events with scripted input (`wtype`, `swaymsg`), `wlr-foreign-toplevel` active-window events. Xvfb: XScreenSaver idle after synthetic input, `_NET_ACTIVE_WINDOW` | Wayland and X11 backends |
| 5. Distro matrix | `harbor doctor` prints the chosen backend per signal in each container | Package and runtime assumptions |
| 6. Engine | Memory-saver park and reload against `llama-server` with a tiny model, with PSI injected | Parking works with the engine adapter |
| 7. Real hardware | The open list below: one GNOME, one KDE, one wlroots, one X11 machine; a laptop with a real battery; suspend and resume; hibernate; each notification server | Everything marked unverified |

Hosted CI covers layers 1 to 6. Nothing here is proven on real hardware until layer 7 runs.

## Not yet proven

Needs a real machine. Numbers refer to the notes above.

1. Mutter `GetIdletime` returns milliseconds in current GNOME (50). The interface XML could not be
   fetched and the Mutter class page gives no unit ("similar to X's IDLETIME"). A `dbus-send`
   example in a mailing-list post shows a `uint64` reply. Method and signal names (`GetIdletime`,
   `AddIdleWatch`, `AddUserActiveWatch`, `RemoveWatch`, `WatchFired`) come from the Phosh bindings
   page, which gives no return types. Check Budgie and Cinnamon on Wayland.
2. KDE `GetSessionIdleTime` returns 0 or an error on Wayland and Plasma does not set logind
   `IdleHint` (bug-tracker search snippets; one April 2026 mailing-list report).
3. XScreenSaver under Xwayland sees only X clients' input (search snippet). GNOME 50 removing the
   X11 session is confirmed by several news reports and the Fedora change page; Ubuntu 26.04
   shipping GNOME 50 is from one news report.
4. Whether distro-packaged compositors implement `ext-idle-notify-v1` at version 2. The protocol
   table is confirmed (COSMIC, Hyprland, KWin 6.7, niri, Sway 1.11, river, labwc, Cage at v2;
   Wayfire and Louvre at v1; Mutter, Weston, Mir and Gamescope not supported), but those versions
   may be newer than stable distro packages. KWin is the case that matters: a search result showed
   an indexed KWin snapshot from November 2025 advertising version 1, and master advertises 2. Which
   Plasma release first advertised version 2 is not known.
5. Screen on or off sources: that Mutter `DisplayConfig` has a read-write `PowerSaveMode` property
   is confirmed by usage reports (`busctl` writes 0 and 1), but its value meanings, whether it
   reflects blanking caused by idle, and its change signal are not. `wlr-output-power-management`
   is from memory.
6. Whether GNOME, KDE and the wlroots lockers (swaylock, hyprlock) set logind `LockedHint`.
7. Whether `CLOCK_BOOTTIME` advances across hibernate on common hardware. Also a suspend that
   never emits `PrepareForSleep` (firmware-triggered). (The delay-inhibitor limit is confirmed: 5
   seconds by default.)
8. sysfs `power_supply` file names and `scope=Device` filtering are from memory. Two-battery
   laptops, USB-PD chargers, docks and UPS devices need fixtures from real hardware. The kernel
   power-supply class page did not list `scope`, `online` or `cycle_count`; the ABI file was not
   read. UPower's `ChargeCycles` name is confirmed.
9. Power-profile property names (`ActiveProfile`, `PerformanceDegraded`) and object paths under
   both bus names: the new bus name, path and interface are confirmed (Powerdevil merge request),
   `ActiveProfile` and `PerformanceDegraded` are from memory. Fedora 41's move to `tuned-ppd` is
   confirmed by several sources. Whether current `tuned-ppd` serves the new name is not (KDE bug
   498590 says it did not). What Pop!_OS and COSMIC use, and whether polkit lets an active session
   set the profile, are unverified.
10. PSI thresholds are placeholders and need calibration with a loaded model. PSI is confirmed to
    exist from kernel 4.20 and to have a build-time default-off option; whether Debian, Fedora, Arch
    and openSUSE enable it by default is unverified (Ubuntu's kernel team said yes in 2020, a search
    snippet). Whether `/proc/pressure/memory` is readable inside Flatpak or Snap is unverified.
    `ManagedOOMPreference=avoid` exists, with the ownership limits in the Memory pressure section.
    Which cgroups each distribution has systemd-oomd monitor, and whether the engine scope falls
    under a monitored one, are not checked.
11. NVIDIA library package names per distro, `nvidia-ml-py` failure behaviour on mismatched
    drivers (search snippet), `gpu_busy_percent`, and Intel Arc VRAM reporting.
12. The KWin script route (`loadScript`, `windowActivated`) on current Plasma 6 releases, and its
    stability across 6.x. Forum and bug reports show `loadScript` returning an id, the script
    started with `run`, and `workspace.windowActivated` on Plasma 6.0. The `clientActivated` name for
    Plasma 5 and a script's ability to call a Harbor bus name are from memory.
13. Which notification servers render action buttons (GNOME Shell 50, Plasma 6.x,
    cosmic-notifications, swaync, fnott, xfce4-notifyd, Cinnamon, MATE), which ignore `default`, and
    whether collapsed GNOME notifications keep buttons. KDE's `Inhibited` property and
    `x-kde-show-when-inhibited` hint, GNOME's `show-banners` setting, and the mako and dunst action
    commands are search snippets or memory. Whether a click focuses Harbor without an activation
    token on GNOME, KDE and COSMIC, and whether `ActivationToken` arrives.
14. Whether the Notification portal serves unsandboxed apps; whether the Inhibit portal accepts an
    empty window identifier from the service (the page says only "identifier for the window");
    all Snap interface names and plugs;
    Flathub's view of `--talk-name=org.gnome.Mutter.IdleMonitor`. The only sandboxed idle signal
    found is the Inhibit portal's screensaver-active boolean, which is coarse.
15. XDG autostart on GNOME, KDE, Xfce, Cinnamon, MATE and COSMIC is from memory. The `timedate1`
    `Timezone` property signal is from memory. `os.timerfd_create` in Python 3.13 is from memory.
16. KDE Plasma 6 `org.freedesktop.ScreenSaver.Inhibit` was reported ignored at one point (search
    snippet); retest. `xdg-desktop-portal-wlr` not providing Inhibit and `swayidle` honouring only
    Wayland idle-inhibit are from memory. (`hypridle` was checked: it honours D-Bus and systemd
    inhibitors by default.) That `dbus-fast` can pass the logind file descriptor is
    from memory; the fallback is a `Gio` call in the shell.
17. NetworkMonitor portal behaviour with VPNs and captive portals, and its backend coverage on
    systemd-networkd and iwd systems.
18. The memory fit rule shares (VRAM versus RAM per tier) and the 0.90 engine ceiling replacement
    need measurement with the chosen engine.
19. Sound playback on servers that report no `sound` capability: `pw-play` and `paplay` fallback
    is untested.
20. `harbor-wl-helper` is new. Rust and `wayland-client` are the proposal; a second binary to
    build, sign and ship per architecture, and protocol versions move quickly. Without it, idle on
    KDE, COSMIC and wlroots is `None` and the Brief never refreshes on idle there. A Python Wayland
    binding was not evaluated for current maintenance.

## Sources

Confirmed by fetching the page:

- dbus-fast package: https://pypi.org/project/dbus-fast/
- Flatpak sandbox permissions: https://docs.flatpak.org/en/latest/sandbox-permissions.html
- `ext-idle-notify-v1` and compositor support: https://wayland.app/protocols/ext-idle-notify-v1
- Mutter IdleMonitor is same-user only: https://discourse.gnome.org/t/idlemonitor-dbus-and-unprivileged-user/1120
- freedesktop idle-inhibit specification: https://specifications.freedesktop.org/idle-inhibit/latest/
- logind D-Bus API (sessions, `PrepareForSleep`, `Inhibit`): https://www.freedesktop.org/software/systemd/man/latest/org.freedesktop.login1.html
- Inhibit portal v3: https://flatpak.github.io/xdg-desktop-portal/docs/doc-org.freedesktop.portal.Inhibit.html
- systemd timers, clock behaviour in suspend, `WakeSystem=`, `Persistent=`: https://www.freedesktop.org/software/systemd/man/latest/systemd.timer.html
- UPower: https://upower.freedesktop.org/docs/UPower.html and https://upower.freedesktop.org/docs/Device.html
- power-profiles-daemon bus-name move (Powerdevil merge request): https://invent.kde.org/plasma/powerdevil/-/merge_requests/424
- Kernel PSI: https://docs.kernel.org/accounting/psi.html
- systemd-oomd: https://www.freedesktop.org/software/systemd/man/latest/systemd-oomd.service.html
- amdgpu sysfs memory files: https://docs.kernel.org/gpu/amdgpu/driver-misc.html
- DRM fdinfo usage statistics: https://docs.kernel.org/gpu/drm-usage-stats.html
- `ext-foreign-toplevel-list-v1`: https://wayland.app/protocols/ext-foreign-toplevel-list-v1
- `wlr-foreign-toplevel-management`: https://wayland.app/protocols/wlr-foreign-toplevel-management-unstable-v1
- COSMIC toplevel info: https://wayland.app/protocols/cosmic-toplevel-info-unstable-v1
- Desktop notifications specification, protocol and hints: http://specifications.freedesktop.org/notification/latest/protocol.html and http://specifications.freedesktop.org/notification/latest/hints.html
- Notification portal v2: https://flatpak.github.io/xdg-desktop-portal/docs/doc-org.freedesktop.portal.Notification.html
- Background portal v2: https://flatpak.github.io/xdg-desktop-portal/docs/doc-org.freedesktop.portal.Background.html
- `logind.conf` (`InhibitDelayMaxSec`, default 5): https://www.freedesktop.org/software/systemd/man/latest/logind.conf.html
- `systemd.resource-control` (`ManagedOOMPreference`): https://www.freedesktop.org/software/systemd/man/latest/systemd.resource-control.html
- Sound naming specification: http://specifications.freedesktop.org/sound-naming/latest/
- Screen saver inhibit specification (`Inhibit`, `UnInhibit` only): https://specifications.freedesktop.org/idle-inhibit/latest/
- NetworkMonitor portal v3: https://flatpak.github.io/xdg-desktop-portal/docs/doc-org.freedesktop.portal.NetworkMonitor.html
- Wayland protocol pages used for versions and state values: https://wayland.app/protocols/cosmic-toplevel-info-unstable-v1
- hypridle options (`ignore_dbus_inhibit`, `ignore_systemd_inhibit`): https://wiki.hypr.land/Hypr-Ecosystem/hypridle/
- KDE bug 498590, tuned-ppd and the new power profile names: https://bugs.kde.org/show_bug.cgi?id=498590
