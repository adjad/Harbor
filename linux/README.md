# Harbor for Linux (minimum build)

This is a first, small Linux build of Harbor. It runs Harbor's own service with a
local model on the CPU and lets you ask questions in a terminal or in a small window.
It is meant for trying Harbor on Linux, not yet as a full replacement for the Mac app.

Tested target: Ubuntu 24.04 on x86-64, no GPU. An arm64 (aarch64) package is built
too, but it is not yet a required target.

## What is in the package

- `bin/harbor`: the command.
- `lib/harbor/backend/`: Harbor's Python service, unchanged from the Mac build.
- `lib/harbor/python/`: its own CPython 3.13 (python-build-standalone), so your system
  Python is not touched.
- `lib/harbor/site-packages/`: the service's Python packages, installed from a lock
  file with pinned hashes.
- `lib/harbor/engine/`: llama.cpp's `llama-server`, the release build pinned in
  `share/harbor/engine.lock.json`.

The model is **not** in the package. `harbor setup` downloads Google's Gemma 4 E2B
(QAT Q4_0 GGUF, about 3.3 GB) from Hugging Face and checks its size and SHA-256.

## Install

With the package for your system (not published yet; they are in the Linux workflow's
`harbor-linux-packages-x86_64` artifact):

| System | Command |
| --- | --- |
| Ubuntu 24.04 and later, Debian 13, Mint | `sudo apt install ./harbor-<version>-x86_64.deb` |
| Fedora | `sudo dnf install ./harbor-<version>-x86_64.rpm` |
| openSUSE | `sudo zypper install ./harbor-<version>-x86_64.rpm` |
| Arch | `sudo pacman -U ./harbor-<version>-x86_64.pkg.tar.zst` |

Or for yourself only, without root, on any of them:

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
| `harbor window` | The window. |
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

Answer questions, search and read the web, check the weather and stock prices, look up
places and drive times, do arithmetic and unit and time-zone conversions, read and write
files and documents in your home folder, and remember things you ask it to keep.

## Not there yet

- Mail, Messages, Contacts, Calendar, Reminders, timers, Notes, browser history and every
  other part that uses macOS apps or system services. On a Mac the Harbor app reads these
  and hands them to the service; there is no such reader on Linux yet. Their tools are not
  offered to the model, and a question about one is answered with "not available in the
  Linux build yet".
- Brief, Day, settings, onboarding, voice, images and documents.
- Approving actions: a request that needs confirmation is not approved.
- Shell commands, document conversion and skills that need the macOS sandbox are
  refused instead of running unguarded.
- GPU (Vulkan or CUDA) engines, other models, automatic updates and a Flatpak.
- Running two Harbors for one user at the same time.

## From a source checkout

```sh
HARBOR_ENGINE_DIR=/path/to/unpacked/llama-b12977 PYTHONPATH=linux python3 -m harbor_shell doctor
```

The service then runs on the Python you use (it needs the packages from
`build-support/requirements-linux-runtime.lock`). The package is built with
`python3 linux/packaging/build_tarball.py --native <files> --arch x86_64 --commit <sha> --out dist/`,
where `<files>` is the folder `linux/packaging/native/build_native.py` filled.
