# Harbor for Linux: packages, signing and updates

How a Linux release is made and kept up to date. Nothing on this page has been published: no key,
repository or release exists yet. The choices that need the owner are at the end.

## What is built

One relocatable tree per processor, built by `linux/packaging/build_tarball.py`, and four ways to
install the same files:

| File | For | Install | Remove |
|---|---|---|---|
| `harbor-<v>-<n>-x86_64.deb` | Debian 13, Ubuntu 24.04 and later, Mint, Pop!_OS | `sudo apt install ./harbor-….deb` | `sudo apt remove harbor` |
| `harbor-<v>-<n>-x86_64.rpm` | Fedora, RHEL 10 and its rebuilds | `sudo dnf install ./harbor-….rpm` | `sudo dnf remove harbor` |
| the same `.rpm` | openSUSE | `sudo zypper install ./harbor-….rpm` | `sudo zypper remove harbor` |
| `harbor-<v>-<n>-x86_64.pkg.tar.zst` | Arch, Manjaro, EndeavourOS | `sudo pacman -U harbor-….pkg.tar.zst` | `sudo pacman -R harbor` |
| `harbor-linux-<v>-x86_64.tar.xz` | Any of them without root, and image-based systems | `tar -xf …`, then `./install.sh` | `./install.sh --uninstall` |

Packages put the tree in `/usr/lib/harbor`, the command at `/usr/bin/harbor`, and the menu entry,
icons and metainfo in `/usr/share`. No package carries an AppArmor profile yet
(`SHIP_APPARMOR_PROFILE = False` in `linux/packaging/build_packages.py`) until the profile has had
its own review; on the first real Ubuntu 26.04 machine the system's own bubblewrap profile was
enough. The archive goes to `~/.local/share/harbor/versions/<version>`, with `current`
naming the one in use and the version before it kept.

No install or removal touches `~/.moe`, where a person's data lives. Removing Harbor says so.

The model is never inside a package. Setup downloads it.

## What proves it

`linux-distros` in the Linux workflow installs each package in a container of Ubuntu 24.04,
Debian 13, Fedora, openSUSE Tumbleweed and Arch, starts it as an ordinary user, gets an answer
through the whole service, opens the window, then removes it and checks nothing is left. The
answer there comes from a stand-in engine; `linux-smoke` asks the real model on Ubuntu.

A container is not a desktop: no GPU, keyring prompt, tray or login session is proved by it.

## Signing

Two things need a signature, and they are checked by different programs.

1. **Repositories** (apt, dnf, zypper, pacman) are checked by the package manager, which only
   understands OpenPGP. One OpenPGP key signs the apt `Release` file, the rpm packages and
   `repomd.xml`, and the Arch packages and database.
2. **The archive** is checked by Harbor itself before an update is used. That check must not
   depend on `gpg`, which many systems lack. It is an Ed25519 signature over a small manifest
   (version, file name, size, SHA-256), checked with the `cryptography` package in the tree. The
   public key ships in the tree.

Rules for both:

- The private halves live only in a GitHub environment named `release-linux` that needs a
  reviewer's approval, as the two macOS release environments do. The OpenPGP primary key stays
  offline; the environment holds a signing subkey that can be replaced.
- The tree carries two archive public keys: the one in use and a spare whose private half is
  offline. Losing one key then never strands installed copies.
- The job that signs never builds. It takes the exact artifacts a green run produced, checks their
  SHA-256 against that run, signs them and uploads them.
- Each archive also gets a GitHub build attestation, which needs no key
  (`gh attestation verify <file> -R adjad/Harbor`).

## Updates

- **From a repository:** the package manager updates Harbor with everything else. Harbor only says
  that a newer version exists, in Settings.
- **From a downloaded `.deb`, `.rpm` or Arch file:** Settings says so and links to the download.
- **From the archive:** `harbor update` downloads the manifest, checks its signature, refuses a
  version older than the installed one, downloads the archive, checks its size and SHA-256, and
  runs that archive's own `install.sh`. `current` changes only after everything is checked.
  `harbor update --back` returns to the version before.

Looking for a new version is a request to the internet, so it is off until the person turns it on,
and it sends nothing about them.

Bundled libraries (the Python packages, the interpreter and the engine) do not get fixes from the
distribution. A security fix in one needs a new Harbor build, so the hosted licence and
vulnerability checks cover the Linux locks as they do the macOS ones.

## What the owner decides or provides

| | Choice | Recommended |
|---|---|---|
| 1 | Publish for Linux at all, and as what: a preview or a full release | A pre-release with the archive and the three packages, once the matrix is green |
| 2 | Release page files. The current rule allows one uploaded file, the Mac zip | Allow four Linux files (`.deb`, `.rpm`, Arch, `.tar.xz`) until repositories exist |
| 3 | Repository hosting. A version is about 350 MB over all formats and both processors, too much for GitHub Pages to serve for long | Object storage with a CDN and a domain the owner controls; skip it for the first pre-release |
| 4 | The OpenPGP key and the Ed25519 archive keys: who makes them and where the offline copies live | The owner makes them on their own machine; nobody else sees the private halves |
| 5 | The `release-linux` environment with a required reviewer | Create it when the first signed release is planned |
| 6 | The contact address in the packages. Debian requires one; it now holds the public GitHub no-reply address | Keep it, or give a support address |
| 7 | An AUR recipe, which needs an AUR account and a public download address | After the first public release |
| 8 | arm64 packages. They are built, but no desktop has been tried | Publish x86-64 only at first |
| 9 | GNU libiconv, which lxml's published wheel links in (LGPL 2.1 or later). The packages carry its notice and licence text (`site-packages/lxml/NOTICE-built-in.txt`) and point to the upstream sources, which may not be enough for the LGPL | Put one source archive on each release page (libiconv 1.18, lxml 6.1.3 and what it was built with, and how to swap it), for macOS and Linux together; it needs row 2's kind of exception |
