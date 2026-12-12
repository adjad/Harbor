"""Which distribution this is, and its name for each thing Harbor can use."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
import re
import shlex

# Fedora keeps the cairo bindings GTK's need in gobject-introspection.
# want: (Debian and Ubuntu, Fedora and RHEL, openSUSE, Arch). "" means the distribution has
# no package for it; dnf also takes the name of a library. tests/linux/packages/ checks these names in each distribution's container.
PACKAGES: dict[str, tuple[str, str, str, str]] = {
    "gi": ("python3-gi", "python3-gobject", "python3-gobject", "python-gobject"),
    "cairo": ("python3-gi-cairo", "python3-cairo", "python3-cairo", "python-cairo"),
    # PyGObject's bridge to pycairo (gi._gi_cairo), without which GTK cannot hand the window cairo
    # to draw with. Ubuntu 26.04's python3-gi no longer pulls it in; Fedora and Arch keep it in the
    # main package, openSUSE in a package of its own.
    "gi-cairo": ("python3-gi-cairo", "python3-gobject", "python3-gobject-cairo", "python-gobject"),
    "Gtk-4.0": ("gir1.2-gtk-4.0", "gtk4 gobject-introspection", "typelib-1_0-Gtk-4_0", "gtk4"),
    "Adw-1": ("gir1.2-adw-1", "libadwaita", "typelib-1_0-Adw-1", "libadwaita"),
    "Gtk4LayerShell-1.0": ("gir1.2-gtk4layershell-1.0", "gtk4-layer-shell",
                           "typelib-1_0-Gtk4LayerShell-1_0", "gtk4-layer-shell"),
    "bwrap": ("bubblewrap", "bubblewrap", "bubblewrap", "bubblewrap"),
    "libgomp.so.1": ("libgomp1", "libgomp", "libgomp1", "gcc-libs"),
    "libstdc++.so.6": ("libstdc++6", "libstdc++", "libstdc++6", "gcc-libs"),
    "libgcc_s.so.1": ("libgcc-s1", "libgcc", "libgcc_s1", "gcc-libs"),
    "libssl.so.3": ("libssl3t64", "libssl.so.3()(64bit)", "libopenssl3", "openssl"),
    "libcrypto.so.3": ("libssl3t64", "libcrypto.so.3()(64bit)", "libopenssl3", "openssl"),
    "libvulkan.so.1": ("libvulkan1", "vulkan-loader", "libvulkan1", "vulkan-icd-loader"),
    "vulkan-driver": ("mesa-vulkan-drivers", "mesa-vulkan-drivers", "libvulkan_lvp", "vulkan-swrast"),
    "secret-service": ("gnome-keyring", "gnome-keyring", "gnome-keyring", "gnome-keyring"),
    "gocryptfs": ("gocryptfs", "gocryptfs", "gocryptfs", "gocryptfs"),
    "fusermount3": ("fuse3", "fuse3", "fuse3", "fuse3"),
    "gio": ("libglib2.0-bin", "glib2", "glib2-tools", "glib2"),
    "xdg-open": ("xdg-utils", "xdg-utils", "xdg-utils", "xdg-utils"),
    "wpctl": ("wireplumber", "wireplumber", "wireplumber", "wireplumber"),
    "pw-record": ("pipewire-bin", "pipewire-utils", "pipewire-tools", "pipewire-audio"),
    "pactl": ("pulseaudio-utils", "pulseaudio-utils", "pulseaudio-utils", "libpulse"),
    "spd-say": ("speech-dispatcher", "speech-dispatcher-utils", "speech-dispatcher", "speech-dispatcher"),
    "ffmpeg": ("ffmpeg", "ffmpeg-free", "ffmpeg", "ffmpeg"),
    "wl-copy": ("wl-clipboard", "wl-clipboard", "wl-clipboard", "wl-clipboard"),
    "xclip": ("xclip", "xclip", "xclip", "xclip"),
    "grim": ("grim", "grim", "grim", "grim"),
    "slurp": ("slurp", "slurp", "slurp", "slurp"),
    "maim": ("maim", "maim", "maim", "maim"),
    "plocate": ("plocate", "plocate", "plocate", "plocate"),
    "brightnessctl": ("brightnessctl", "brightnessctl", "brightnessctl", "brightnessctl"),
    "kdeconnect-cli": ("kdeconnect", "kdeconnectd", "kdeconnect-kde", "kdeconnect"),
    "tesseract": ("tesseract-ocr", "tesseract", "tesseract-ocr", "tesseract"),
}
# What to call them where the distribution is not one of the four.
PLAIN = {"gi": "PyGObject", "cairo": "pycairo", "gi-cairo": "PyGObject's cairo support", "Gtk-4.0": "GTK 4", "Adw-1": "libadwaita",
         "Gtk4LayerShell-1.0": "gtk4-layer-shell", "bwrap": "bubblewrap",
         "secret-service": "a keyring such as GNOME Keyring", "vulkan-driver": "a Vulkan driver"}
FAMILIES = ("debian", "fedora", "suse", "arch")
COMMANDS = {"debian": "sudo apt install", "fedora": "sudo dnf install", "suse": "sudo zypper install",
            "arch": "sudo pacman -S --needed"}


@dataclass(frozen=True)
class Distro:
    name: str
    family: str | None
    image_based: bool = False           # the system is an image; packages are layered onto it

    def packages(self, wants) -> list[str]:
        """This distribution's package names, without repeats, in the order first wanted."""
        if self.family is None:
            return []
        column = FAMILIES.index(self.family)
        found: list[str] = []
        for want in wants:
            for name in PACKAGES.get(want, ("", "", "", ""))[column].split():
                if name not in found:
                    found.append(name)
        return found

    def command(self, wants) -> str:
        names = self.packages(wants)
        if not names:
            return ""
        start = COMMANDS[self.family]
        if self.image_based:
            start = {"fedora": "rpm-ostree install", "suse": "sudo transactional-update pkg install"}.get(
                self.family, start)
        return f"{start} {' '.join(shlex.quote(name) for name in names)}"


def detect(root: Path = Path("/")) -> Distro:
    fields: dict[str, str] = {}
    for where in ("etc/os-release", "usr/lib/os-release"):
        try:
            text = (root / where).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for line in text.splitlines():
            match = re.fullmatch(r"([A-Z_]+)=(.*)", line.strip())
            if match:
                fields[match.group(1)] = match.group(2).strip().strip("\"'")
        break
    ids = [fields.get("ID", "").lower(), *fields.get("ID_LIKE", "").lower().split()]
    family = None
    for name in ids:
        if name in ("debian", "ubuntu"):
            family = "debian"
        elif name in ("fedora", "rhel", "centos"):
            family = "fedora"
        elif name in ("arch", "archlinux"):
            family = "arch"
        elif name == "suse" or name.startswith("opensuse"):
            family = "suse"
        if family:
            break
    image = (root / "run/ostree-booted").exists() or (
        family == "suse" and os.path.exists(root / "usr/sbin/transactional-update"))
    return Distro(fields.get("PRETTY_NAME") or "Linux", family, image)
