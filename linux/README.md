# Harbor for Linux (0.2.4)

Harbor `0.2.4` for Linux runs Harbor's Python service with a local `llama.cpp` engine and a GTK 4
desktop shell (plus terminal commands). Linux packages are built in CI and not yet published
as a public release; see [docs/releases/0.2.4.md](../docs/releases/0.2.4.md),
[docs/linux/BUILD_PLAN.md](../docs/linux/BUILD_PLAN.md) and
[docs/linux/RELEASE.md](../docs/linux/RELEASE.md).

Tested CI targets: Ubuntu 24.04, Ubuntu 26.04, Debian 13, Fedora, openSUSE Tumbleweed and Arch on
x86-64 (container and headless GNOME/KWin compositor checks). System packages (`.deb`, `.rpm`,
`.pkg.tar.zst`) are produced for x86-64 where container install/upgrade verification runs; an
experimental arm64 (`aarch64`) relocatable `.tar.xz` archive is also built in CI, but has not yet
been verified on a real desktop.

## Highlights in 0.2.4

- **Research and Study:** Dedicated **Research** workflow and **Study** tab (study guides, quizzes,
  lessons and flashcards from Canvas or Drive with your own OpenRouter or Gemini API key).
- **Brief and Day upgrades:** Missed Day blocks proactively offer the next open slot later today,
  calendar conflicts and partial source coverage are flagged deterministically, and Brief sanitizes
  mail against prompt injection.
- **Memory overview and Markdown mirror:** Inspect and selectively forget what Harbor has learned in
  **What Harbor has learned**, backed by a readable local Markdown mirror.
- **Slack and Discord delegate:** Read selected channels and draft or send replies only after
  explicit confirmation.
- **Clear engine source indicator:** Status and Settings surfaces clearly show whether Harbor's
  built-in `llama.cpp` engine or your own local/cloud server is handling requests.
- **Distro packages and rootless archive:** Container-tested `.deb`, `.rpm`, `.pkg.tar.zst` (x86-64)
  and per-user `.tar.xz` (`./install.sh`) installation.

## What is in the package

- `bin/harbor`: the command.
- `lib/harbor/backend/`: Harbor's Python service, shared with the Mac build plus Linux
  platform modules (`service/linux/`).
- `lib/harbor/python/`: its own CPython 3.13 (python-build-standalone), so your system
  Python is not touched.
- `lib/harbor/site-packages/`: the service's Python packages, installed from a lock
  file with pinned hashes (`build-support/requirements-linux-runtime.lock`).
- `lib/harbor/engine/`: `llama.cpp`'s `llama-server` (Vulkan and CPU build pinned in
  `share/harbor/engine.lock.json`, with optional CUDA runtime downloads in Settings).

Models are **not** in the package. `harbor setup` (or the in-app Setup page) downloads
Google's Gemma 4 E2B or E4B GGUF (with multimodal projector) and optional Qwen3 Embedding
0.6B from Hugging Face and checks every file's size and SHA-256.

## Install

With the x86-64 package for your system (not published yet; they are in the **Linux build**
workflow's `harbor-linux-packages-x86_64` artifact):

| System | Command |
| --- | --- |
| Ubuntu 24.04 and later, Debian 13, Mint | `sudo apt install ./harbor-<version>-<release>-x86_64.deb` |
| Fedora | `sudo dnf install ./harbor-<version>-<release>-x86_64.rpm` |
| openSUSE | `sudo zypper install --allow-unsigned-rpm ./harbor-<version>-<release>-x86_64.rpm` |
| Arch | `sudo pacman -U ./harbor-<version>-<release>-x86_64.pkg.tar.zst` |

Or for yourself only, without root, on any of them (also available as an experimental `aarch64`
archive in `harbor-linux-aarch64`):

```sh
tar -xf harbor-linux-<version>-x86_64.tar.xz
cd harbor-linux-<version>-x86_64
./install.sh
```

That copies Harbor to `~/.local/share/harbor`, adds the `harbor` command and a menu entry, and
says what your system still needs. You can delete the unpacked folder afterwards. To update, run
the new version's `install.sh`; the version before is kept in `~/.local/share/harbor/versions`.
`./install.sh --uninstall` removes all of it, the GNOME extension too if you added that.

Your data in `~/.moe` stays when Harbor is updated or removed, whichever way you installed it.

Then run `harbor setup` once to download the model, and open Harbor from the applications menu.

`harbor doctor` lists what works on this computer and what does not, and ends with the one command
that installs what is missing. `harbor doctor --brief` shows only the problems, and
`harbor doctor --json` is for a bug report: your home folder is written as `~` in it. Doctor only looks:
Harbor creates and changes nothing while it runs.

The `harbor` command runs on `/usr/bin/python3`, because that is the Python the window's
libraries are installed for; a pyenv, conda or venv `python3` earlier in your `PATH` is not used.

## Commands

| Command | What it does |
| --- | --- |
| `harbor` | The window if a display and GTK 4 are available, else `harbor chat`. |
| `harbor ask "question"` | Starts Harbor, asks once, prints the answer and stops. |
| `harbor chat` | A chat in the terminal. An empty line or Ctrl-D quits. |
| `harbor window` | The GTK 4 shell (`--hidden` starts in the tray; `--self-test` verifies Send). |
| `harbor ctl <command>` | Sends a fixed control action to the running Harbor (for desktop shortcuts). |
| `harbor setup` | Downloads and checks the model. |
| `harbor doctor` | Shows what is installed and what is missing. |
| `harbor version` | Prints the version. |

`ask` and `chat` exit with 0 for an answer, 1 for an empty answer, 2 when the service
reported an error, 3 when the answer was cut off, and 4 when the engine or the service
could not start (the last lines of its log are printed). `harbor window` also exits with 4
when the window cannot open. If the engine or the service dies during a question, the code
is still 2 or 3, and a line says which one stopped and why.

## Where things are kept

- Data: `~/.moe`, or the folder named by `HARBOR_HOME`. Logs are in its `logs/` folder.
- One Harbor per data folder: an empty lock file beside it, `~/.moe.harbor-lock` (or
  `<data>.harbor-lock`), is held while Harbor runs. A second start with the same data finds it
  and says Harbor is already running. Reset Harbor keeps it; delete it only while Harbor isn't
  running.
- The model: `<data>/engine/models/`, or the folder named by `HARBOR_MODEL_DIR`. Only one
  `harbor` downloads it at a time; a second one started meanwhile waits for the first.
- Per-launch keys: `$XDG_RUNTIME_DIR/harbor` (or `<data>/run`), mode 0700, removed on exit.

Each time it starts, Harbor closes its data folder to other accounts (no access for your
group or anyone else). A file Harbor saves for you somewhere else (a document, a web page)
gets the permissions your other programs give, from the umask `harbor` was started with.
Where the data folder cannot be closed (another user owns it, or its disk does not keep
permissions), Harbor says so and makes every file it writes readable by you alone.

`HARBOR_ENGINE_TEMPERATURE` (a number from 0 to 2) sets how freely the engine picks its
words. Leave it unset for the engine's own default. At 0 it always takes the most likely
word; the package's own tests use that for one step.

## How it starts

`harbor` starts `llama-server` on a free port on 127.0.0.1 with a fresh random key in a
private file, waits until the engine reports healthy, then starts the service and hands
it the engine's address and key file. The service gets its own per-launch key on a
private pipe, the same way the Mac app does it, and every request from the window or
the terminal carries that key. Closing Harbor stops the service and then the engine. If
either of them dies while Harbor is open, the window or the terminal chat says which one
and why at your next question, with the last lines of its log, and stops the other. The
window then asks you to start Harbor again; the terminal chat ends.

Before every request to the engine, the service reads the kernel's list of listening
sockets (`/proc/net/tcp` and `/proc/net/tcp6`) and sends nothing unless this user owns
every socket that could receive it. If the engine stops while Harbor is open and another
user's program takes its port, that program gets no question, no memory and no key:
Harbor says the engine was refused, and you quit and start it again. A system that hides
`/proc/net/tcp` cannot run Harbor's local engine. A program running as you is not told
apart from the engine; it could read the key file anyway.

The window and the commands here talk to the service over a Unix socket in your runtime
folder, and the service answers only the program that started it. Port 8765 stays closed
unless you turn it on for development or pair a phone.

One Harbor runs per data folder. While it is open, `harbor ask` says so and stops; ask in the
window instead, or quit Harbor first.

## What Harbor can do here

- **Desktop shell and pages (`linux/harbor_shell/pages/`):** GTK 4 card/window with **Ask**,
  **Brief** and **Day**, optional **Meet**, **Study** and **Ideate** tabs, plus **Research**,
  **Search**, **Settings**, **What Harbor has learned** and **Set up Harbor**, inline
  confirmation cards (`ConfirmCard`), system notifications and a GNOME extension / Wayland
  helper (`linux/wl-helper/`).
- **Local and cloud models (`service/linux/features/engine.py`):** Vulkan and CPU `llama-server`
  (with optional CUDA download), Gemma 4 E2B and E4B with multimodal projectors, Qwen3
  Embedding 0.6B for Search, and optional cloud/OpenAI-compatible providers.
- **Personal sources and tools (`service/linux/features/`):** Mail (Google and IMAP/SMTP),
  Calendar (Google, CalDAV, `.ics`), local Reminders and timers, Notes, Contacts, Messages
  through a paired Android phone via KDE Connect, Slack and Discord, browser history (the browser
  extension bridge in `browser-extension/linux/` is build-switched off by default in packaged
  builds), local files and document search, web lookups, memory and Markdown mirror, MCP servers
  (`~/.moe/mcp.json`), phone linking over Tailscale, desktop controls (apps, windows,
  volume/brightness levels, media, clipboard, screenshots) and local voice / meeting notes
  (`service/linux/voice/`).
- **Safety and privacy (`linux/jail/`, `service/config/policy.linux.yaml`):** Fresh Linux
  installs start with confirm-per-action (`read_only: false`, `full_access: false`). Full
  access is offered only when the `bubblewrap` sandbox (`harbor_jail.py`) works. Secrets use
  the desktop keyring or encrypted passphrase store, with an optional encrypted vault
  ([docs/linux/vault.md](../docs/linux/vault.md)).

## Not there yet

- **Public release and signed repositories:** Packages (`.deb`, `.rpm`, `.pkg.tar.zst`,
  `.tar.xz`) are built and tested in CI containers, but no signed release, apt/rpm/pacman
  repository or AUR package has been published yet ([docs/linux/RELEASE.md](../docs/linux/RELEASE.md)).
- **Real desktop verification:** CI tests packages inside containers and headless compositors
  (sway/Xvfb), not on a real desktop with GPU drivers, keyring prompts or login sessions.
  arm64 packages are built but untested on desktop hardware.
- **Packaging gaps:** No Flatpak yet, and no package installs an AppArmor profile yet
  (`SHIP_APPARMOR_PROFILE = False` in `linux/packaging/build_packages.py`).
- **Apple-only features (out of scope on Linux):** iMessage, AppleScript and Shortcuts, the
  Safari extension, macOS notch hardware / GPU watt caps, Apple Maps arrival times, and
  Harbor Air / mini nodes.
- **Single instance per data folder:** Running two Harbors against the same `~/.moe` at the
  same time is not supported.

## From a source checkout

```sh
HARBOR_ENGINE_DIR=/path/to/unpacked/llama-b12977 PYTHONPATH=linux python3 -m harbor_shell doctor
```

The service then runs on the Python you use (it needs the packages from
`build-support/requirements-linux-runtime.lock`). The package is built with
`python3 linux/packaging/build_tarball.py --native <files> --arch x86_64 --commit <sha> --out dist/`,
where `<files>` is the folder `linux/packaging/native/build_native.py` filled.
