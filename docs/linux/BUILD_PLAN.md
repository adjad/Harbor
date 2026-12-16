# Harbor for Linux: full build plan

Started 2026-12-11. [DESIGN.md](DESIGN.md) says what to build and why; the files under
[subsystems/](subsystems/) carry the detail. This page says who builds which part, the
interfaces the parts meet at, and the rules they share. Where this page and DESIGN.md differ,
this page wins.

## Goal

Everything Harbor does on a Mac that makes sense on Linux, in one installable package:
Ask, Brief, Day, Emails, Ideate, Study, Meet, Settings, setup, voice, vision, mail, calendar,
reminders, notes, contacts, messages, system control, skills and the GPU engine.

Left out, because it is Apple-only or has no Linux use: iMessage, AppleScript and Shortcuts, the
Safari extension, the notch itself (Linux opens only from its hotkey, command or icon: no edge push), the MLX style adapter, the
Air and mini nodes, GPU watt caps, macOS privacy-permission screens, Apple Maps arrival times.
Everything else ends in one of four states: works, works with a stated limit, hidden with a
reason, dropped with a reason. Nothing is offered to the model and then fails.

## Branches

- `linux/full` is the integration branch, cut from `main` at `a0d778bd`. `main` stays releasable.
- Each part works on `linux/<part>` and opens pull requests into `linux/full`, in slices that each
  pass on their own. Small slices, merged often.
- Pushing any `linux/**` branch runs the Linux workflow only. Opening a pull request also runs the
  macOS checks, whose runners are scarce: open one when a slice is ready, not before.
- The coordinator merges `main` into `linux/full`, and `linux/full` into `main` at each milestone.
- No force pushes. No history rewrites after a push.

## Parts and the paths they own

Only the owner edits a path. To change someone else's path, ask its owner, or add a hook there
that the owner agrees to. New files go under your own paths.

| Part | Owns |
|---|---|
| `foundation` | `service/linux/__init__.py`, `service/linux/{features/__init__,capabilities,executors,peers,signals,hardware,notify,dirs,wording}.py`, `service/hostplatform.py`, `service/main.py`, `service/local_http.py`, `service/credential_pipe.py`, `service/parent_watch.py`, `service/agent/**`, `service/assistant/hub.py`, `linux/harbor_shell/{launcher,client,paths,cli}.py` |
| `security` | `linux/jail/**`, `service/linux/{secrets,sandbox,vault}.py`, `service/safety/**`, `service/skills/**`, `service/documents.py`, `service/attachment_child.py`, `service/config/{provider_credentials,keychain_legacy,google_tokens}.py`, `service/config/policy*` |
| `shell` | `linux/harbor_shell/card/**`, `linux/harbor_shell/kit/**`, `linux/harbor_shell/surface/**`, `linux/harbor_shell/pages/{__init__.py,ask}`, `linux/harbor_shell/window.py`, `linux/gnome-extension/**`, `linux/wl-helper/**`, `.github/workflows/linux-shell.yml` |
| `today` | `linux/harbor_shell/pages/{brief,day,emails,ready}/**`, `linux/harbor_shell/logic/{brief,day,proactive}*`, `service/proactive/**` |
| `pages` | `linux/harbor_shell/pages/{settings,setup,ideate,study,meet,research,learned}/**`, `linux/harbor_shell/logic/study*`, `service/setup/**`, `service/study/**` |
| `mail` | `service/providers/{mail,contacts}/**`, `service/linux/features/{mail,contacts}.py`, `service/mail_memory/**`, the existing mail, Gmail and contacts modules and tools |
| `calendar` | `service/providers/{calendar,tasks,notes}/**`, `service/linux/features/{calendar,reminders,notes,timers}.py`, the existing calendar, reminder, Google Tasks, notes and timer modules and tools |
| `engine` | `service/engine/**`, `service/inference/**`, `service/config/{endpoints,__init__}.py`, `linux/engine/**`, `linux/engine.lock.json`, `linux/harbor_shell/{fetch,lock}.py` |
| `desktop` | `service/linux/desktop/**`, `service/linux/bus.py` (the shared D-Bus helper), `linux/harbor_shell/desktop/**` (reads the on-screen document for Search), `service/linux/features/{system,files,screen}.py`, the existing system-control, window, clipboard, capture and file-search tools |
| `voice` | `service/linux/voice/**`, `service/linux/features/{voice,meeting}.py`, the existing speech, OCR and meeting modules |
| `connect` | `service/providers/messages/**`, `service/linux/features/{messages,browser}.py`, `service/platforms/**`, `service/phone_gateway/**`, `service/browser/**`, `browser-extension/**`, browser-history tools |
| `release` | `linux/packaging/**`, `linux/bin/**`, `linux/README.md`, `linux/doctor/**`, `.github/workflows/linux-*.yml` except `linux-shell.yml`, `build-support/requirements-linux-*`, `tests/linux_skips.py`, `tests/linux/**` shared fixtures, `CHANGELOG.md` for Linux |

Dependencies: any part may add one to the `.in` file, in a commit of its own, with the lock
recompiled. After a merge conflict in a lock, recompile it; never merge it by hand.

## Interface 1: what this machine can do

`service/linux/` is the platform package. (`service/platforms/` is the unrelated package for
WhatsApp, Slack and Discord, so DESIGN.md's `service/platform/` is not used.) The service never
imports `gi`.

Each area has one file, `service/linux/features/<area>.py`, found automatically:

```python
AREA = "calendar"

def tools() -> dict[str, str]:
    """Tool name -> "" when it works on this machine now, else one whole sentence saying
    why not and what would make it work. Fast (cached probes only), never raises."""

def doctor() -> list[tuple[str, str, str]]:
    """(name, "ok" | "limited" | "missing", plain sentence) rows for `harbor doctor`."""

def start(app) -> None: ...        # optional: background work, called once at startup
def routers() -> list: ...         # optional: FastAPI routers mounted by service/main.py
```

A tool named by a feature file takes its state from there; any other name in
`hostplatform.MAC_ONLY_TOOLS` stays hidden with its present reason. So a part turns its tools on
by adding its own file, and nobody edits a shared list. States are re-read when
`capabilities.changed(area)` is called (an account connected, a phone paired).

`foundation` lands this first. Until then, write your feature file to this shape.

## Interface 2: providers

`service/providers/<kind>/` holds an abstract base and one file per backend. Providers run inside
the service. They feed the same stores and receipts the Mac app feeds today, so Brief, Day, search
and the tools keep reading what they read now. Every write keeps its existing confirmation and
sealed-envelope rules. A send whose result is unknown is reported as unknown and never retried.

Sends and writes that go through the outbox and the app hub on a Mac run through
`service.linux.executors.register(kind, handler)` on Linux (owned by `foundation`).

## Interface 3: cards and pages

The shell uses the system `python3`: standard library, `gi` and pycairo only. Each page is a
package `linux/harbor_shell/pages/<id>/` exporting:

```python
PAGE = PageSpec(id="day", title="Day", order=30, wide=True,
                build=build)          # build(ctx: PageContext) -> Gtk.Widget
```

`PageContext` gives a page everything it may use:

| Member | Does |
|---|---|
| `ctx.api.get/post/delete(path, body, done)` | Calls the service off the main thread; `done(status, json)` runs on it |
| `ctx.api.stream(path, body, event, done)` | The same for server-sent events; returns a handle with `cancel()` |
| `ctx.events.on(kind, handler)` | Hub events from `/assistant/events` |
| `ctx.on_show(fn)`, `ctx.on_hide(fn)` | The page came on or went off screen |
| `ctx.hold(reason)` / `ctx.release(reason)` | Keeps the card open |
| `ctx.open(page_id, **args)` | Switches page |
| `ctx.confirm(card)` | Shows a confirmation card and returns the answer |
| `ctx.resize()` | The content's height changed |

Shared widgets and the design tokens are in `linux/harbor_shell/kit/`. `shell` lands `PageSpec`,
`PageContext`, the kit and a fake `PageContext` for tests first. Logic ported from Swift goes in
`linux/harbor_shell/logic/` with no `gi` import, checked against vectors exported from the Swift
checks.

## Decisions made for this build

- Application id: `com.harbor.assistant`, the same as the Mac bundle id.
- Engine order: Vulkan, then CPU; CUDA as an optional download. A cloud provider is offered where
  no local model fits. Default model is Google's Gemma 4 E2B or E4B by memory; the tuned model
  replaces it only after it passes the same safety checks as GGUF.
- Linux has three tools the Mac does not: `set_level`, `media_control` and `lock_or_sleep`, because volume,
  brightness, media keys, lock and sleep are not on/off switches. They are registered only on Linux.
- Every tool in `hostplatform.MAC_ONLY_TOOLS` has one owner, who turns it on or states for good why not.
  Assigned late: `today` (`features/today.py`) has daily_brief, get_my_day_plan, get_recent_activity,
  collect_task_evidence, search_coverage, predict_my_day, my_patterns, correct_pattern and describe_me;
  `mail` (`features/contacts.py`) has list_contacts, lookup_contact, contact_dates and manage_contacts;
  `calendar` has route_to_arrive, worked out from the drive time Harbor already looks up, with no live traffic
  claimed; `foundation` drops run_applescript, which only a Mac can run, and adds the test that no tool is unowned.
- Full access is off on a fresh Linux install, and is offered only where the sandbox works.
- Ubuntu 24.04 x86-64 comes first, then Fedora, Debian 13 and Arch. arm64 is second tier.
- Microsoft accounts are built but stay hidden until a Microsoft client id exists. IMAP, SMTP,
  CalDAV and CardDAV need no registration and come first beside Google.
- Wording never mentions the notch, the Mac, System Settings or Apple apps on Linux.

## Rules for every part

- The Mac build must not change. Linux branches are taken only when `hostplatform.IS_LINUX`.
- Tests use fakes: `python-dbusmock`, Dovecot, Radicale, a local OpenAI-style server. No real
  accounts, no real sends, invented test data only.
- Each part lists its new tests in its own `tests/linux/<part>/simqa.txt`, which
  `scripts/run_simulation_qa.py` reads. Tests whose real branches skip in Simulation QA's sandbox,
  and threads or timers a test's teardown need not wait for, go in the same folder's
  `sockets.txt`, `threads.txt` and `timers.txt` (format in `scripts/linux_part_lists.py`).
  Mac-only modules go in `tests/linux_skips.py`.
- Secrets never reach a log, a command line, a test or a plain file.
- Say what was not tested. A headless compositor in CI is not a real desktop.
- User-facing words are short and plain. No unfinished-sounding labels in the interface.

## Milestones

| | Contains | Proof |
|---|---|---|
| **L1** | Interfaces 1 to 3, the card with Ask, confirmation cards, notifications, keyring, sandbox, Vulkan engine | Opens, answers, confirms and runs a skill under headless sway and Xvfb |
| **L2** | Mail, calendar, reminders, notes, contacts, Brief, Day, Emails, Settings, setup | A fixture account fills Brief and Day; a send and an event write complete against test servers |
| **L3** | System control, voice, Look, Meet, Study, Ideate, messages, browser, vault | Every tool is in one of the four states, checked by a test |
| **L4** | deb, rpm and Arch packages, distro matrix, `harbor doctor`, docs | Clean install and first answer on each distro family |
