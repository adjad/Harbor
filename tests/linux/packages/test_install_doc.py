"""docs/linux/INSTALL_FOR_AN_ASSISTANT.md names files, commands and messages; each must still be what
the workflow, the installer, the packages and `harbor doctor` use."""
from __future__ import annotations

import json
import math
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
DOC = (REPO / "docs" / "linux" / "INSTALL_FOR_AN_ASSISTANT.md").read_text(encoding="utf-8")
sys.path[:0] = [str(REPO / "linux"), str(REPO / "linux" / "doctor"), str(REPO / "linux" / "packaging")]

from harbor_doctor import distro  # noqa: E402


def _text(*parts: str) -> str:
    return (REPO.joinpath(*parts)).read_text(encoding="utf-8")


def test_the_artifacts_it_names_are_the_workflows():
    workflow = _text(".github", "workflows", "linux-build.yml")
    assert "name: Linux build" in workflow
    for artifact in ("harbor-linux-packages-x86_64", "harbor-linux-${{ matrix.arch }}"):
        assert f"name: {artifact}" in workflow
    for artifact in ("harbor-linux-packages-x86_64", "harbor-linux-x86_64", "harbor-linux-aarch64"):
        assert f"`{artifact}`" in DOC
    assert "retention-days: 7" in workflow and "Linux package (" in workflow


def test_the_installer_and_package_names_match():
    install = _text("linux", "packaging", "install.sh")
    for name in ("harbor@adjad.github.io", "com.harbor.assistant", "--uninstall", "doctor --brief"):
        assert name in install
        assert name in DOC
    assert 'f"harbor-{info[\'version\']}-{release}-{info[\'arch\']}.{FORMATS[fmt]}"' in _text("linux", "packaging", "build_packages.py")
    assert "harbor-<version>-<release>-x86_64.deb" in DOC
    meta = json.loads(_text("linux", "gnome-extension", "harbor@adjad.github.io", "metadata.json"))
    assert meta["uuid"] == "harbor@adjad.github.io"
    assert "GNOME " + ", ".join(meta["shell-version"][:-1]) + " or " + meta["shell-version"][-1] in DOC


def test_the_install_commands_are_doctors_own():
    for start in distro.COMMANDS.values():
        assert start in DOC
    assert "rpm-ostree install" in DOC and "sudo transactional-update pkg install" in DOC
    debian = distro.Distro("Ubuntu 24.04", "debian")
    assert debian.command(["gi", "cairo", "Gtk-4.0", "Adw-1"]) in DOC


def test_the_doctor_messages_it_quotes_are_in_the_code():
    sources = "".join(_text(*path) for path in (
        ("linux", "doctor", "harbor_doctor", "checks.py"), ("service", "linux", "features", "engine.py"),
        ("service", "linux", "features", "security.py"), ("service", "linux", "sandbox.py"),
        ("service", "linux", "secrets.py"), ("service", "linux", "capabilities.py"),
        ("service", "engine", "linux", "runtime.py"),
        ("linux", "harbor_shell", "cli.py"), ("linux", "packaging", "install.sh"),
        ("linux", "packaging", "scripts", "postinstall.sh"), (".github", "workflows", "linux-build.yml")))
    sources = re.sub(r'"\s*\n\s*"', "", sources)      # sentences split over lines
    # Not Harbor's own words: the run's summary heading, and apt's message.
    others = {"Linux package (x86_64)", "Unable to locate package harbor-"}
    quoted = [found for found in re.findall(r'"([A-Z][^"]{20,}?)(?:\s*…)?"', DOC) if found not in others]
    assert len(quoted) > 20
    missing = [sentence for sentence in quoted
               if any(piece and piece not in sources for piece in re.split(r"\s*…\s*", sentence))]
    assert missing == []


def test_the_limits_it_gives_are_the_codes():
    lock = json.loads(_text("linux", "engine.lock.json"))
    assert f"{lock['models'][0]['size'] / 1e9:.1f} GB" in DOC
    assert lock["engine"]["cuda"]["min_driver"] in DOC
    # The floor is worked out from the smallest model, so the guide's figure is the code's figure.
    sys.path.insert(0, str(REPO))
    from service.engine.linux import choose, layout
    models = layout.lock().models
    assert f"about **{choose.floor_mb(models) / 1024:.0f} GB**" in DOC
    # The larger model on shared memory: within the share, which is about 20 GB of memory or more.
    larger = max(models, key=lambda model: model.file.size)
    share_gb = math.ceil(choose.footprint_mb(larger, choose.CONTEXT) / choose.SHARED_SHARE / 1024)
    assert f"{choose.SHARED_SHARE:.0%} of the computer's memory (about {share_gb} GB" in DOC
    assert '"gir1.2-gtk-4.0 (>= 4.14)"' in _text("linux", "packaging", "build_packages.py") and "4.14" in DOC
