# Installing Harbor on Linux: instructions for an assistant

This file is for an AI assistant that has a shell on someone's Linux computer and has been asked
to install Harbor there. Harbor is a private assistant that runs a language model on that computer.
"The person" below is whoever asked you to do this.

Read the whole file before running anything. Work through the sections in order. Each command here
is what Harbor's own installer, packages and checks do on this build. Do not add commands or flags
you have guessed. If something does not go as this file says, stop and tell the person what you saw.

## 0. Rules for you

These come before everything else in this file.

1. **Never paste a key, token or password into the chat.** Don't ask the person for one either.
   That covers API keys, a keyring or file passphrase, a Google sign-in and the sudo password. When
   one is needed, the person types it themself: into Harbor's window, into the keyring's own prompt,
   or into the terminal when sudo asks. Never read, print or copy anything that Harbor or the keyring
   stores.
2. **Never turn on Full access or the vault for the person.** Never change other privacy or safety
   settings for them either. If they ask, tell them where the setting is and let them do it.
3. **Never answer the keyring's or Google's prompts for them.** That includes unlocking the keyring,
   choosing a passphrase and signing in to Google. If Harbor shows such a prompt, tell the person it
   is waiting for them.
4. **Stop and ask before anything that deletes data.** That means `~/.moe` (Harbor's data: memory,
   chats, settings), the model files, `~/.config/harbor`, `~/.local/state/harbor` and anything else
   in the home folder. Say exactly what would be deleted and wait for a clear yes. Uninstalling
   Harbor (section 7) never needs any of them deleted.
5. **Use `sudo` only where this file says, and say why first.** Each place that needs it gives the
   reason. Run the per-user installer (`install.sh`) and every `harbor` command as the person, never
   as root. `install.sh` refuses root.
6. **No other software unless this file lists it.** Don't add other repositories, PPAs, Flatpaks,
   pip or npm packages. Install only the system packages named here or in `harbor doctor`'s own
   command, and only with the person's yes, since that changes their system.
7. **Don't work around a refusal.** If `install.sh`, a package manager or `harbor` refuses, report
   its message word for word. Don't force it (`--force`, `--nodeps`, `--overwrite`, removing a file
   it protects, and so on).

## What's in Harbor 0.2.5 for Linux

Harbor 0.2.5 for Linux ships the GTK 4 desktop window and terminal CLI (`harbor ask`, `harbor chat`,
`harbor window`, `harbor doctor`, `harbor setup`) backed by a local `llama.cpp` engine:

- **Pages and tabs:** Ask, Brief, Day (with missed-block rescheduling), Research, Search, Settings
  (including the GNOME extension installer and start-at-login switch), What Harbor has learned
  (memory overview and Markdown mirror), and optional Meet, Study and Ideate tabs.
- **Personal sources and desktop features:** Mail (Google and IMAP/SMTP), Calendar (Google, CalDAV,
  `.ics`), local Reminders and timers, Notes, Contacts, Slack and Discord, browser history, local
  files and document search, web lookups, MCP servers, desktop controls, local voice and meeting
  notes, SMS through a paired Android phone via KDE Connect, phone pairing over Tailscale, and
  sandboxed commands/skills via `bubblewrap`.
- **Not included or switched off in packaged Linux 0.2.5 builds:**
  - **WhatsApp** is not included in packaged Linux builds.
  - **Browser link** (the browser extension bridge) is switched off in packaged builds by default
    (browser history reading is available in Settings › Privacy).
  - **AppArmor profile:** no package installs an AppArmor profile yet (`SHIP_APPARMOR_PROFILE = False`
    in `linux/packaging/build_packages.py`).
  - **Apple-only features** (iMessage, AppleScript/Shortcuts, Safari extension, Apple Maps, Harbor Air
    / mini nodes) do not apply on Linux.

`harbor doctor` reports what works on this computer and what is optional or missing. Don't try to
switch on excluded build features; if the person asks for one, tell them clearly.

## 1. Checks first

Run these and keep the answers; later sections refer to them. None of them changes anything.

```sh
. /etc/os-release; echo "id=$ID version=$VERSION_ID like=$ID_LIKE name=$PRETTY_NAME"
uname -m
echo "desktop=$XDG_CURRENT_DESKTOP session=$XDG_SESSION_TYPE wayland=$WAYLAND_DISPLAY display=$DISPLAY"
df -h "$HOME"
free -h
/usr/bin/python3 --version
command -v gnome-shell >/dev/null && gnome-shell --version
command -v nvidia-smi >/dev/null && nvidia-smi --query-gpu=name,driver_version --format=csv,noheader
ls /usr/share/vulkan/icd.d /etc/vulkan/icd.d 2>/dev/null
```

If your shell is not inside the person's desktop session (over SSH, say), the desktop and session
variables come back empty. In that case ask the person which desktop they use and whether they log
in to "Wayland" or "X11" (most current systems use Wayland).

### Distribution and version

| What `/etc/os-release` says | What to do |
| --- | --- |
| Ubuntu 24.04 or later | Supported. Use the `.deb` (section 3a) or the per-user archive (3b). |
| Debian 13 | Supported. Use the `.deb` or the archive. |
| Fedora (a current release) | Supported. Use the `.rpm` or the archive. |
| openSUSE Tumbleweed | Supported. Use the `.rpm` or the archive. |
| Arch Linux | Supported. Use the Arch package or the archive. |
| Linux Mint 22, Pop!_OS 24.04 or another system with `like=` naming ubuntu 24.04 or debian | Not tested. Tell the person, and use the archive (3b) only if they agree. |
| Ubuntu 22.04, Debian 12 or older | **Stop and tell the person.** Their GTK is older than 4.14 and their libadwaita older than 1.4, so the `.deb` will not install and the window cannot open. Only `harbor chat` in a terminal would work, from the archive. |
| Fedora Silverblue, openSUSE MicroOS or another image-based system | Not tested. Tell the person. The archive (3b) needs no root, but system packages must be layered (`harbor doctor` gives the command). |
| openSUSE Leap, RHEL, Rocky, Alma, NixOS, Gentoo, Alpine, anything else | **Stop and tell the person.** It is not a target of this build. |

`/usr/bin/python3` must be 3.11 or newer: the `harbor` command and its window run on it. If it is
older or missing, stop and tell the person.

### Processor

- `x86_64`: supported.
- `aarch64`: only the archive exists for it, and it is built for information only, not tested as a
  target. Tell the person, and go on with the archive (3b) only if they agree. There are no `.deb`,
  `.rpm` or Arch packages for aarch64.
- Anything else: **stop and tell the person.** There is no build for it.

### Desktop and session

- GNOME 46, 47, 48, 49 or 50: supported. Harbor also has a GNOME extension for these (section 4).
- KDE Plasma: supported. The window opens on KDE's compositor.
- Other desktops (Xfce, Cinnamon, MATE and so on): the window opens as an ordinary window. Tell the
  person that this is less tested.
- No desktop at all (a server): only `harbor chat` and `harbor ask` work. Tell the person.
- Wayland and X11 both work.

### Disk and memory

- Disk: the model is about 3.3 GB. Harbor's picture reader and search model add about 1.6 GB, and
  the program itself and its download take more. If less than **8 GB** is free in the home folder,
  stop and tell the person.
- Memory: below about **7 GB** of total memory (`free -h`, the "total" column), Harbor offers no
  local model. Stop and tell the person. Harbor's larger model is offered on a graphics card it fits
  on; on the processor or built-in graphics only once Harbor has measured it answers quickly enough
  and it takes no more than 30% of the computer's memory (about 20 GB of memory or more).

### Graphics

Harbor's engine runs on the processor anywhere. It uses a graphics card instead when it finds
a working one and the card passes Harbor's own test.

- **Vulkan**: the standard engine uses Vulkan. If the `ls` above listed no `*.json` file, there is no
  Vulkan driver. Harbor then runs on the processor, which works but is slower. `harbor doctor` names
  the packages that add Vulkan. Don't install them without the person's yes.
- **NVIDIA**: Harbor can also offer a separate NVIDIA engine (about 820 MB extra), on x86_64 only. It
  needs NVIDIA's own driver, version 570.26 or newer (`nvidia-smi` above). With the open-source
  `nouveau` driver or an older one, Harbor uses Vulkan or the processor. Don't install or upgrade a
  graphics driver yourself: tell the person what you found and let them decide.

## 2. Getting the build

Nothing is published yet. The person downloads the build themself from GitHub: it is an artifact
of the **Linux build** workflow (`.github/workflows/linux-build.yml`) on the `main` branch of
`adjad/Harbor`. Downloading artifacts needs a GitHub account with access to the repository. **The
person signs in themself; you never handle their GitHub login or token.**

On the workflow's page (filter by the branch `main`), they open the run named for the build,
which the person will have been given a link to. Otherwise they take the latest run on `main`
that finished green. From that run's page they download one of these artifacts:

| Artifact | What is in it | Kept for |
| --- | --- | --- |
| `harbor-linux-packages-x86_64` | `harbor-<version>-<release>-x86_64.deb`, `.rpm` and `.pkg.tar.zst`, for everyone on the computer (a zip of about 300 MB) | 7 days |
| `harbor-linux-x86_64` | `harbor-linux-<version>-x86_64.tar.xz` and its `.sha256`, for the person only, no root (about 80 MB) | 14 days |
| `harbor-linux-aarch64` | the same archive for aarch64 (not a tested target) | 14 days |

GitHub hands an artifact over as a `.zip`. Ask the person to save it in a new, empty folder of their
own, for example `~/Downloads/harbor`, and to tell you where. Then:

```sh
cd ~/Downloads/harbor          # the folder the person named
unzip harbor-linux-*.zip       # or the packages' zip
ls -l
```

**Checksums.** The archive comes with a SHA-256 file. Check it, and stop if it fails:

```sh
sha256sum -c harbor-linux-*.tar.xz.sha256
```

It must print `OK`. The same sum is also on the run's summary page, under "Linux package (x86_64)".
Ask the person to compare the two by eye. The `.deb`, `.rpm` and Arch packages have no checksum
file of their own: they are built in the same run from that archive. If the person wants a checked
download, use the archive (3b).

## 3. Install

Pick **one** of these two ways. The system package (3a) puts Harbor in `/usr/lib/harbor` for
every account and lets the package manager install what it needs. The archive (3b) puts Harbor in
the person's home folder, needs no root, and the missing system packages are added afterwards. Ask
the person which they want. If they have no preference, use 3a on a supported distribution.

### 3a. A system package (needs sudo)

`sudo` is needed here because the package manager writes to `/usr` and installs Harbor's system
dependencies. Tell the person so before you run the command. sudo will ask them for their password
in the terminal: they type it there, never in the chat.

| Distribution | Command, from the folder with the package |
| --- | --- |
| Ubuntu 24.04+, Debian 13 | `sudo apt install ./harbor-*-x86_64.deb` |
| Fedora | `sudo dnf install ./harbor-*-x86_64.rpm` |
| openSUSE Tumbleweed | `sudo zypper install --allow-unsigned-rpm ./harbor-*-x86_64.rpm` |
| Arch | `sudo pacman -U ./harbor-*-x86_64.pkg.tar.zst` |

The `./` matters: without it, apt looks for a package of that name in its archives. The packages are
not signed yet, which is why openSUSE needs `--allow-unsigned-rpm`. Tell the person this before
running it.

What the package brings with it:

- On Debian and Ubuntu: Python 3.11+, PyGObject and its cairo part, GTK 4 (4.14+), libadwaita (1.4+),
  bubblewrap, the engine's libraries (libgomp, OpenSSL 3, libstdc++) and CA certificates.
  apt also installs its "recommends" by default: a keyring, gtk4-layer-shell, AT-SPI (for screen
  readers), the Inter typeface, GLib tools, xdg-utils, PipeWire/WirePlumber, speech-dispatcher, ffmpeg,
  Tesseract, gocryptfs, FUSE 3 and Vulkan.
- On Fedora and openSUSE: the same, under those distributions' own package names.
- On Arch: Python, PyGObject, pycairo, GTK 4, libadwaita, gtk4-layer-shell, bubblewrap, gcc-libs,
  OpenSSL and CA certificates. Arch has no "recommends"; `harbor doctor` names the rest.

What the package does when it installs: it puts the program in `/usr/lib/harbor` and the `harbor`
command in `/usr/bin`. It adds the menu entry, icons, D-Bus activation file and metainfo under
`/usr/share`. On Debian and Ubuntu it may also keep its own copy of bubblewrap for Harbor's sandbox.
It then prints "Harbor is installed."

### 3b. The per-user archive (no sudo)

```sh
cd ~/Downloads/harbor
tar -xJf harbor-linux-*.tar.xz
cd harbor-linux-*/
./install.sh
```

Run `install.sh` as the person, without `sudo`: it refuses root. What it does:

- Copies Harbor to `~/.local/share/harbor/versions/<version>-<commit>` (or under `$XDG_DATA_HOME`)
  and points `~/.local/share/harbor/current` at it. The unpacked folder can be deleted afterwards.
- Links the command `~/.local/bin/harbor`.
- Adds the menu entry `com.harbor.assistant.desktop`, a D-Bus activation file and icons under
  `~/.local/share`.
- Keeps the version before, to go back to, and deletes older ones.
- Finishes by running `harbor doctor --brief`, which says what the system still needs.

It refuses, and changes nothing, when:

- the archive is for another processor;
- `~/.local/bin/harbor` or the menu entry belongs to another program;
- the data folder's path holds one of `" ` $ \ % | &`;
- another install is still running;
- `flock` is missing (it is part of `util-linux`).

Report its message to the person; don't move the other program's files yourself.

If it says `~/.local/bin` is not on the PATH yet, use `~/.local/bin/harbor` in place of `harbor`
below, or ask the person to log out and in again.

**Then the system packages.** The archive brings its own Python and engine. The window still needs
the distribution's GTK 4 and libadwaita for `/usr/bin/python3`, and the engine needs a few system
libraries. Ask `harbor doctor` for the exact command for this distribution:

```sh
harbor doctor --missing-command
```

It prints one command, starting with `sudo apt install`, `sudo dnf install`, `sudo zypper install`
or `sudo pacman -S --needed`. On image-based systems it prints `rpm-ostree install` or
`sudo transactional-update pkg install` instead. If it prints nothing, nothing is missing. Show the
person that command and say why it needs sudo: it installs system packages. Run it only after
their yes.

On Ubuntu 24.04, for example, the window alone needs
`sudo apt install python3-gi python3-gi-cairo gir1.2-gtk-4.0 gir1.2-adw-1`. Prefer doctor's own
command over this example: it knows the names for this distribution.

## 4. First start

### The model

Harbor needs its model before it can answer: Gemma 4 E2B, about 3.3 GB, from Hugging Face. Harbor
checks its size and SHA-256 itself. Nothing is downloaded without a yes from the person, and
**the yes is theirs to give**. Tell them the size and that it comes from Hugging Face, then ask.

With their yes, either of these does it:

- `harbor setup`: downloads the model and checks it. Running it is the yes, so ask first. It ends
  with `Model ready: <path>`. The model goes to `~/.moe/engine/models/`, or to `$HARBOR_MODEL_DIR` if
  that is set.
- `harbor chat` in a terminal (or `harbor ask "..."`): with no model, it asks
  `Harbor has no model yet. Download Gemma 4 E2B (… GB) now? [y/N]`. That question is for the
  person. Let them type the answer themself; don't type `y` for them. The size it gives can be a
  little above 3.3 GB, because it adds Harbor's search model the first time.

If several Harbors start at once, only one downloads; the others wait for it.

### Opening Harbor

The person opens **Harbor** from the applications menu, or runs `harbor`. With a screen and GTK 4 it
opens the window, else `harbor chat`. Harbor has no notch on Linux: nothing waits at the top of the
screen, and it opens only when the person asks, in one of these ways:

- its icon in the dock or app grid (with Harbor already running, this opens it rather than starting a
  second copy), or Harbor's icon in the top bar or tray;
- its shortcut, Ctrl+Alt+Space unless the person changed it;
- `harbor` in a terminal, or `harbor ctl toggle` to open or close the one that is running
  (`harbor ctl` also takes `open`, `ask`, `voice`, `look` and `search`, for the person's own shortcuts).

It opens as a card at the very top middle of the screen in use, against the top bar, and closes on
Esc, the shortcut again or a click elsewhere. A quick check from the shell:

```sh
harbor version
harbor ask "Why is the sky blue? Answer in one sentence."
```

`harbor ask` exits with 0 for an answer, 1 for an empty answer, 2 when the service reported an
error, 3 when the answer was cut off, and 4 when the engine or the service could not start. With 4
it prints the last lines of its log, which is in `~/.moe/logs/`. While the window is open, `harbor ask`
says so and stops: one Harbor runs per data folder.

### The GNOME extension (GNOME only, optional)

On GNOME 46 to 50 Harbor has an extension, `harbor@adjad.github.io`, that places Harbor's card and
its keys on GNOME's screen. Harbor's window offers to add it directly in **Settings › General ›
Keys** — let the person click it there if they want it. If they ask you to install it from the
shell instead, this does the same thing: copy the bundled extension into their home folder, compile
its settings and switch it on.

```sh
src=~/.local/share/harbor/current/lib/harbor/gnome-extension/harbor@adjad.github.io   # archive install
[ -d "$src" ] || src=/usr/lib/harbor/gnome-extension/harbor@adjad.github.io            # system package
mkdir -p ~/.local/share/gnome-shell/extensions
cp -R "$src" ~/.local/share/gnome-shell/extensions/
glib-compile-schemas ~/.local/share/gnome-shell/extensions/harbor@adjad.github.io/schemas
gnome-extensions enable harbor@adjad.github.io
```

If `glib-compile-schemas` is missing, skip that line: the extension still places the card, only
without its settings. On Wayland, GNOME sees a new extension only after the person logs out and in
again. If `gnome-extensions enable` says the extension does not exist, ask them to do that, then run
the `enable` line once more. No sudo is needed: it is all in their home folder.

To check it after the log-in: `gnome-extensions info harbor@adjad.github.io` says the extension is
enabled and active; Harbor's icon is in the top bar, and a click on it opens the card right under the
top bar, in the middle; resting the pointer at the top edge of the screen does nothing.

### Starting at login (optional)

Harbor can start at login, hidden until it is called. It writes
`~/.config/autostart/com.harbor.assistant.desktop`, which runs `harbor window --hidden`. The person
can turn this on or off in **Settings › General** (`Open Harbor when you log in`). Leave the switch
to the person and leave the file to Harbor; don't write one of your own.

### harbor doctor

```sh
harbor doctor
```

It only looks: it changes nothing. It prints one row per part, marked ✓ (works), – (limited) or ✗
(missing). Then, if anything is missing, it prints the command that adds it. It exits with 1 only
when a part Harbor cannot run without is missing.

A healthy result on a desktop looks like this:

- **Harbor**
  - ✓ Package: "All its parts are here."
  - ✓ Engine: "Ready to run a model on this computer."
  - ✓ Model: "… is downloaded and checked."
  - ✓ Private folder: "Your data is in …, closed to other accounts.", naming `~/.moe`.
- **Desktop**
  - ✓ Window: "Opens on this desktop (…)", naming the desktop and Wayland or X11.
- **Engine**
  - ✓ or – Local model: "Runs on …", naming the processor or a graphics card, with its speed.
- **Security**
  - ✓ or – Passwords.
  - ✓ or – Command sandbox: "Commands, skills and document readers run in a sandbox." (or limited
    when `bubblewrap`, port filtering or memory limits are unavailable on the host).

`harbor doctor --brief` shows only what is not ✓. `harbor doctor --json` is for a bug report: it
writes the home folder as `~`. Read it before sharing it all the same.

## 5. Troubleshooting

Each row `harbor doctor` can show, when it is not ✓:

| Row | What it says | Cause, and what to do |
| --- | --- | --- |
| Package | "The package is damaged; install it again." or "Parts of the package are missing" | Files under the install are missing or changed. Install again: the same package with the package manager (`apt install --reinstall ./…deb`, `dnf reinstall ./…rpm`, `pacman -U ./…`), or `./install.sh` again from a freshly unpacked archive. |
| Engine | "The program that runs models is missing" | Same as Package: install again. |
| Engine | "It needs … from your system." (naming libraries such as libgomp.so.1) | A system library the engine loads is missing. Run doctor's printed command (sudo, after the person's yes). |
| Model | "Not downloaded yet (…). Run: harbor setup" | Expected before the first download: see section 4, and ask first. |
| Model | "The downloaded file is not complete." | A download was stopped. `harbor setup` continues it (ask first). |
| Private folder | "… belongs to another account." / "You may not write to …" / "… is not a folder." / "… is a link to a folder that is not there." / "Harbor cannot make its folder …" | `~/.moe` (or `$HARBOR_HOME`) is not a usable folder of the person's own. Often it was made by running Harbor as root. **Don't delete or change it yourself.** Show the person `ls -ld ~/.moe` and ask. |
| Private folder | "Other accounts on this computer may be able to open …" | Harbor closes the folder itself when it starts. Start Harbor once; if it stays, the disk may not keep permissions (a network or FAT disk). Tell the person. |
| Window | "Harbor's window needs GTK 4 and libadwaita." | Run doctor's printed command (sudo, after the person's yes). Meanwhile `harbor chat` works in a terminal. |
| Window | "Harbor's window needs PyGObject's cairo support to draw." | GTK is there, but not PyGObject's cairo part (`python3-gi-cairo` on Debian and Ubuntu, which Ubuntu 26.04 no longer installs with `python3-gi`; `python3-gobject-cairo` on openSUSE). Common after installing from the archive. Run doctor's printed command (sudo, after the person's yes). |
| Window | "No screen in this session" | Your shell has no display (SSH). Not a fault: the person opens Harbor from their desktop. |
| Local model | "Harbor is still looking at this computer." | Run `harbor doctor` again in a few seconds. |
| Local model | "No model is downloaded yet." | See section 4. |
| Local model | "Harbor's smallest model needs a computer with about … GB, so that your other programs keep enough to run smoothly." | Below about 7 GB of memory. Tell the person; Harbor can use a cloud provider instead, which the person sets up in Harbor's Settings with their own key. |
| Local model | limited, with a speed | Answers will be slow on this computer. Tell the person. |
| Graphics | "… didn't pass Harbor's test, so the processor is used. A newer graphics driver may fix it." | The card's driver failed Harbor's check. Tell the person; driver changes are theirs to make. |
| Graphics | (another reason) "… Harbor uses the processor." | No usable card or no Vulkan driver. doctor's command adds Vulkan if it is missing (ask first). |
| Passwords | "Harbor found no keyring to keep your passwords in. …" | No keyring service is running. doctor's command adds one (GNOME Keyring); after that the person may need to log out and in. Or the person sets a passphrase in Harbor's Settings themself. |
| Passwords | "Your keyring is locked. …" / "Harbor's saved passwords are locked. …" | **The person unlocks it, not you.** |
| Passwords | "Your keyring didn't answer." / "Harbor is waiting for your keyring to answer." | The keyring is slow or not running. Run `harbor doctor` again; if it stays, tell the person. |
| Passwords | "Harbor kept passwords in a keyring on this computer, and that keyring isn't there …" / "… can't be read. It may be damaged" | Tell the person. Don't delete or replace any store. |
| Command sandbox | "This computer can't run commands in a sandbox … Installing the bubblewrap package may fix it." | doctor's command adds bubblewrap (ask first). |
| Command sandbox | "Harbor is still checking this computer's sandbox." | Wait and run doctor again. |
| Command sandbox | limited: "Commands, skills and document readers run in a sandbox, but …" | The sandbox runs with a host limit (for example, Landlock fallback without `bubblewrap`, or no port/memory limits on an older kernel). Run doctor's command if `bubblewrap` is missing (ask first). |
| (an area) | "This part of Harbor stopped with an error (…)." or "This check stopped early (…)." | A fault in Harbor. Collect `harbor doctor --json` and the end of the newest log in `~/.moe/logs/`, read them for anything private, and give them to the person to report. |
| Features: Service | "Harbor's service could not say what works here." | As above. |

Other problems:

- **`harbor: command not found`** after 3b: `~/.local/bin` is not on the PATH yet. Use
  `~/.local/bin/harbor`, or the person logs out and in.
- **"Harbor cannot open the window: …"** (exit 4): read the reason. It names GTK 4 or libadwaita
  for `/usr/bin/python3`, or a missing display. A Python from pyenv, conda or a venv earlier in the
  PATH is not the cause: `harbor` always uses `/usr/bin/python3`.
- **"Harbor could not start: …"** with a log tail: give the person the message and the tail. Read it
  for anything private first.
- **apt says "Unable to locate package harbor-…"**: the `./` was left out.
- **zypper refuses the package as unsigned**: add `--allow-unsigned-rpm`, as in 3a.

## 6. Updating

- **System package:** install the new package the same way as in 3a. The package manager replaces
  the old version.
- **Archive:** unpack the new archive and run its `./install.sh`. The version before stays in
  `~/.local/share/harbor/versions`.

Either way, the person's data in `~/.moe` is kept.

## 7. Uninstall

Uninstalling never deletes the person's data. **Don't delete it unless they ask, and then only
after a clear yes for exactly what will go.**

- **System package** (sudo, because the package manager removes files from `/usr`):

  | Distribution | Command |
  | --- | --- |
  | Ubuntu, Debian | `sudo apt remove harbor` |
  | Fedora | `sudo dnf remove harbor` |
  | openSUSE | `sudo zypper remove harbor` |
  | Arch | `sudo pacman -R harbor` |

- **Archive** (no sudo), from an unpacked copy of the archive (unpack it again if it was deleted):

  ```sh
  ./install.sh --uninstall
  ```

  This removes the command, the menu entry, the D-Bus file, the icons, Harbor's start-at-login
  file and every installed version. Before it does, it checks that each one belongs to Harbor.
  Then it lists what it left: `~/.moe`, `~/.moe.harbor-lock` and, where present, `~/.config/harbor`,
  `~/.local/state/harbor` and `~/.local/share/harbor`.

- **The GNOME extension**, if it was added. `install.sh --uninstall` turns it off and deletes it
  from `~/.local/share/gnome-shell/extensions`. A system package cannot, since the extension is in
  the person's home folder: there, run `gnome-extensions uninstall harbor@adjad.github.io`.
- **Start at login**: after a system package is removed, a `~/.config/autostart/com.harbor.assistant.desktop`
  file may stay. The desktop skips it once Harbor is gone. Ask before deleting it.
- **Data:** `~/.moe` holds the person's memory, chats, settings and the downloaded models (several
  GB). Beside it, `~/.moe.harbor-lock` is an empty file that lets only one Harbor at a time use
  that data. Only on their explicit yes, and only while Harbor isn't running:
  `rm -rf ~/.moe ~/.moe.harbor-lock`. Say first that it cannot be undone.
