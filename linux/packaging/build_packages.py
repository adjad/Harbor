#!/usr/bin/env python3
"""Build harbor_<version>.deb, .rpm and .pkg.tar.zst from a tree build_tarball.py made.

    build_packages.py --tarball dist/harbor-linux-<v>-<arch>.tar.xz --release N --out dist/
                      [--format deb --format rpm --format archlinux] [--nfpm PATH]

The packages hold the tarball's own files under /usr/lib/harbor, plus what a desktop looks
for in /usr/share. nfpm writes all three formats; it is pinned in tools.lock.json. Nothing
is signed here.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from harbor_shell import fetch  # noqa: E402
from harbor_shell.lock import Asset, host_arch  # noqa: E402

APP_ID = "com.harbor.assistant"
PREFIX = "/usr/lib/harbor"
FORMATS = {"deb": "deb", "rpm": "rpm", "archlinux": "pkg.tar.zst"}
GOARCH = {"x86_64": "amd64", "aarch64": "arm64"}
HOMEPAGE = "https://github.com/adjad/Harbor"
MAINTAINER = "Harbor <66546259+adjad@users.noreply.github.com>"
DESCRIPTION = """Private assistant that runs on this computer.
Harbor answers questions, plans your day and works through your mail, calendar
and files with a model that runs on your own computer. The model (about 3.3 GB)
is downloaded when you first set Harbor up."""

# What the window, the sandbox and the engine cannot do without, and what a feature wants.
# Harbor opens without anything in "recommends"; `harbor doctor` names what is missing.
# The rpm is one file for Fedora and openSUSE, which split GTK differently. rpm-config-SUSE is
# on every SUSE system and no other. A plain (gtk4 or typelib-1_0-Gtk-4_0) is not enough:
# openSUSE's gtk4-tools answers to the name gtk4 and brings no bindings. The engine's libraries
# are asked for by file: which package has them differs between releases.
def _rpm(suse: str, fedora: str) -> str:
    return f"({suse} if rpm-config-SUSE else {fedora})"


DEPENDENCIES = {
    "deb": {
        "depends": ["python3 (>= 3.11)", "python3-gi", "python3-gi-cairo", "gir1.2-gtk-4.0 (>= 4.14)",
                    "gir1.2-adw-1 (>= 1.4)", "bubblewrap", "libgomp1", "libssl3t64 | libssl3",
                    "libstdc++6", "ca-certificates"],
        "recommends": ["gnome-keyring | kwalletmanager | keepassxc", "gir1.2-gtk4layershell-1.0",
                       "at-spi2-core",       # for screen readers
                       "fonts-inter",        # the typeface Harbor is drawn for; others stand in
                       "libglib2.0-bin", "xdg-utils",
                       "wireplumber", "pipewire-bin | pulseaudio-utils", "speech-dispatcher", "ffmpeg", "tesseract-ocr",
                       "gocryptfs", "fuse3", "libvulkan1", "mesa-vulkan-drivers"],
        "suggests": ["wl-clipboard", "xclip", "grim", "slurp", "maim",
                     "plocate", "brightnessctl", "kdeconnect"],
    },
    "rpm": {
        # openSUSE keeps PyGObject's cairo bridge apart; Fedora's python3-gobject holds it.
        "depends": ["python3 >= 3.11", "python3-gobject", "(python3-gobject-cairo if rpm-config-SUSE)", "python3-cairo",
                    _rpm("typelib-1_0-Gtk-4_0", "gtk4"),
                    _rpm("typelib-1_0-Gtk-4_0", "gobject-introspection"), _rpm("typelib-1_0-Adw-1", "libadwaita"),
                    "bubblewrap", "libgomp.so.1()(64bit)", "libssl.so.3()(64bit)", "libcrypto.so.3()(64bit)",
                    "libstdc++.so.6()(64bit)", "ca-certificates"],
        "recommends": ["(gnome-keyring or kwalletmanager or keepassxc)", _rpm("typelib-1_0-Gtk4LayerShell-1_0", "gtk4-layer-shell"),
                       "at-spi2-core", "(rsms-inter-fonts or inter-fonts)", "xdg-utils", "wireplumber", "pipewire-utils", "speech-dispatcher", "gocryptfs",
                       _rpm("glib2-tools", "glib2"),       # glib-compile-schemas, for the GNOME extension's keys
                       _rpm("tesseract-ocr", "tesseract"),
                       "fuse3", "(vulkan-loader or libvulkan1)"],
        "suggests": ["wl-clipboard", "xclip", "grim", "slurp", "maim", "plocate", "brightnessctl"],
    },
    "archlinux": {
        "depends": ["python>=3.11", "python-gobject", "python-cairo", "gtk4", "libadwaita", "gtk4-layer-shell",
                    "bubblewrap", "gcc-libs", "openssl", "ca-certificates"],
        "recommends": [], "suggests": [],
    },
}
# Arch has no "recommends"; its post-install note points at `harbor doctor` instead.


# Harbor's own gtk4-layer-shell is only for what has no package of it: Ubuntu 24.04, which shares
# its .deb with Debian. Harbor uses the distribution's first. Arch depends on its own; the .rpm only
# recommends it, as RHEL 10 has none and Harbor opens as a plain window there.
OWN_LAYER_SHELL = (f"{PREFIX}/lib/harbor/layer-shell",)


class PackageError(RuntimeError):
    pass


def unpack(tarball: Path, into: Path) -> Path:
    with tarfile.open(tarball) as tar:
        tar.extractall(into, filter="data")
    found = [path for path in into.iterdir() if path.is_dir()]
    if len(found) != 1 or not (found[0] / "lib" / "harbor" / "build-info.json").is_file():
        raise PackageError(f"{tarball.name} is not a Harbor archive")
    return found[0]


def stage(tree: Path, into: Path) -> Path:
    """The package's own root: the archive's tree under PREFIX, and the desktop's files
    (menu entry, icons, metainfo, licences) where a desktop reads them."""
    top = into / "root"
    home = top / PREFIX.lstrip("/")
    home.parent.mkdir(parents=True)
    shutil.move(str(tree), home)
    (home / "install.sh").unlink()          # the per-user installer; the package manager does its work here
    share = top / "usr" / "share"
    for name in ("applications", "dbus-1", "icons", "metainfo", "doc"):
        source = home / "share" / name
        if source.is_dir():
            share.mkdir(parents=True, exist_ok=True)
            shutil.move(str(source), share / name)
    # The service and `harbor doctor` look for the documents beside the tree.
    (home / "share" / "doc").symlink_to("/usr/share/doc")
    for entry in (share / "applications" / f"{APP_ID}.desktop", share / "dbus-1" / "services" / f"{APP_ID}.service"):
        entry.write_text(entry.read_text(encoding="utf-8").replace("@EXEC@", "/usr/bin/harbor"), encoding="utf-8")
    (top / "usr" / "bin").mkdir()
    (top / "usr" / "bin" / "harbor").symlink_to(f"{PREFIX}/bin/harbor")
    return top


# Off until the sandbox's part has shown on Ubuntu that the profile gives an ordinary account nothing
# new: a loaded profile may be usable by its name (aa-exec), whoever may start harbor-bwrap. Before
# it goes on, postinstall.sh must also switch the profile off where there is no copy, through
# /etc/apparmor.d/disable, and leave an administrator's own such link alone.
SHIP_APPARMOR_PROFILE = False


def apparmor(top: Path) -> bool:
    """Debian and Ubuntu: the profile that lets Harbor's sandbox make user namespaces.
    The sandbox's part keeps it in linux/jail/apparmor/."""
    source = HERE.parent / "jail" / "apparmor" / "harbor-bwrap"
    if not SHIP_APPARMOR_PROFILE or not source.is_file():
        return False
    target = top / "etc" / "apparmor.d" / "harbor-bwrap"
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)
    return True


def contents(top: Path, etc: bool = True, leave_out: tuple[str, ...] = ()) -> list[dict]:
    """Every file, link and folder of Harbor's own, listed one by one so that modes and
    links are exactly the tree's. Shared folders (/usr/share/icons) are left to the system.
    /etc holds only the AppArmor profile, which is for Debian and Ubuntu."""
    listed = []
    for path in sorted(top.rglob("*")):
        where = "/" + path.relative_to(top).as_posix()
        if not etc and (where == "/etc" or where.startswith("/etc/")):
            continue
        if any(where == folder or where.startswith(folder + "/") for folder in leave_out):
            continue
        if path.is_symlink():
            listed.append({"type": "symlink", "src": os.readlink(path), "dst": where})
        elif path.is_dir():
            if where == PREFIX or where.startswith((PREFIX + "/", "/usr/share/doc/harbor")):
                listed.append({"type": "dir", "dst": where, "file_info": {"mode": 0o755}})
        else:
            item = {"src": str(path), "dst": where,
                    "file_info": {"mode": 0o755 if path.stat().st_mode & 0o111 else 0o644}}
            if where.startswith("/etc/"):
                item["type"] = "config"
            listed.append(item)
    return listed


def config(*, fmt: str, info: dict, release: int, listed: list[dict]) -> dict:
    wants = DEPENDENCIES[fmt]
    return {
        "name": "harbor", "arch": GOARCH[info["arch"]], "platform": "linux",
        "version": info["version"], "version_schema": "semver", "release": str(release),
        "section": "utils", "priority": "optional", "maintainer": MAINTAINER, "vendor": "Harbor",
        "homepage": HOMEPAGE, "license": "Apache-2.0", "description": DESCRIPTION,
        "mtime": info["build_time"], "contents": listed, **wants,
        "disable_globbing": True,       # python-docx has a file called [Content_Types].xml
        "scripts": {"postinstall": str(HERE / "scripts" / "postinstall.sh"),
                    "preremove": str(HERE / "scripts" / "preremove.sh"),
                    "postremove": str(HERE / "scripts" / "postremove.sh")},
        "deb": {"compression": "xz",
                # A copy of bubblewrap is kept for the sandbox (scripts/postinstall.sh).
                "triggers": {"interest_noawait": ["/usr/bin/bwrap"]}},
        "rpm": {"compression": "xz", "summary": "Private assistant that runs on this computer"},
        "archlinux": {"pkgbase": "harbor"},
    }


def nfpm_binary(given: Path | None, cache: Path) -> Path:
    if given is not None:
        return given
    pin = json.loads((HERE / "tools.lock.json").read_text())["nfpm"]
    asset = pin["assets"][host_arch()]
    url = pin["base_url"] + asset["name"]
    archive = fetch.fetch(Asset(name=asset["name"], url=url, size=asset["size"], sha256=asset["sha256"]),
                          cache / asset["name"], allowed=[url])
    target = cache / "nfpm"
    with tarfile.open(archive) as tar:
        member = tar.extractfile("nfpm")
        target.write_bytes(member.read())
    target.chmod(0o755)
    return target


def build(*, tarball: Path, release: int, out: Path, formats: list[str], nfpm: Path) -> list[Path]:
    out.mkdir(parents=True, exist_ok=True)
    made = []
    with tempfile.TemporaryDirectory(dir=out) as scratch:
        work = Path(scratch)
        top = stage(unpack(tarball, work / "tree"), work)
        info = json.loads((top / PREFIX.lstrip("/") / "lib" / "harbor" / "build-info.json").read_text())
        apparmor(top)
        running = []
        for fmt in formats:
            settings = work / f"nfpm-{fmt}.json"         # YAML reads JSON
            settings.write_text(json.dumps(config(fmt=fmt, info=info, release=release,
                                                  listed=contents(top, etc=fmt == "deb", leave_out=() if fmt == "deb" else OWN_LAYER_SHELL)), indent=1))
            target = out / f"harbor-{info['version']}-{release}-{info['arch']}.{FORMATS[fmt]}"
            command = [str(nfpm), "package", "--config", str(settings), "--packager", fmt, "--target", str(target)]
            running.append((target, command, subprocess.Popen(command)))
        # Side by side: each spends a minute compressing on one core. All end before any is judged.
        codes = [process.wait() for _, _, process in running]
        for (target, command, _), code in zip(running, codes):
            if code:
                raise subprocess.CalledProcessError(code, command)
            digest = fetch.sha256_file(target)
            Path(f"{target}.sha256").write_text(f"{digest}  {target.name}\n")
            made.append(target)
    return made


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--tarball", type=Path, required=True)
    parser.add_argument("--release", type=int, default=1)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--format", action="append", choices=FORMATS, dest="formats")
    parser.add_argument("--nfpm", type=Path)
    args = parser.parse_args(argv)
    out = args.out.absolute()
    try:
        cache = out / ".downloads"
        cache.mkdir(parents=True, exist_ok=True)
        for path in build(tarball=args.tarball, release=args.release, out=out,
                          formats=args.formats or list(FORMATS), nfpm=nfpm_binary(args.nfpm, cache)):
            print(path)
    except (PackageError, fetch.FetchError, OSError, tarfile.TarError, subprocess.CalledProcessError) as error:
        print(f"build_packages: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
