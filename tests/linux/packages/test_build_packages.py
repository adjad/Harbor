"""What the .deb, .rpm and Arch packages are told to hold; nfpm itself runs in the workflow."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "linux" / "packaging"))
import build_packages as packages  # noqa: E402


@pytest.fixture
def tarball(tmp_path):
    tree = tmp_path / "source" / "harbor-linux-9.8.7-x86_64"
    files = {"bin/harbor": "#!/bin/sh\n", "install.sh": "#!/bin/sh\n",
             "lib/harbor/build-info.json": json.dumps({"version": "9.8.7", "arch": "x86_64",
                                                       "build_time": "2026-01-02T03:04:05Z"}),
             "lib/harbor/engine/libllama.so.1.1": "library",
             "share/applications/com.harbor.assistant.desktop": "[Desktop Entry]\nExec=@EXEC@ window\n",
             "share/icons/hicolor/48x48/apps/com.harbor.assistant.png": "png",
             "share/doc/harbor/LICENSE": "licence", "share/harbor/engine.lock.json": "{}"}
    for name, text in files.items():
        (tree / name).parent.mkdir(parents=True, exist_ok=True)
        (tree / name).write_text(text)
    (tree / "bin" / "harbor").chmod(0o755)
    (tree / "lib/harbor/engine/libllama.so.1").symlink_to("libllama.so.1.1")
    path = tmp_path / "harbor-linux-9.8.7-x86_64.tar.xz"
    with tarfile.open(path, "w:xz") as tar:
        tar.add(tree, tree.name)
    return path


def _configs(tarball, tmp_path, monkeypatch, formats):
    seen = {}

    def start(command):
        config = json.loads(Path(command[command.index("--config") + 1]).read_text())
        for item in config["contents"]:          # every source exists while nfpm would read it
            if item.get("type") not in ("symlink", "dir"):
                assert Path(item["src"]).is_file(), item
        seen[command[command.index("--packager") + 1]] = config
        Path(command[command.index("--target") + 1]).write_text("package")
        return SimpleNamespace(wait=lambda: 0)
    monkeypatch.setattr(packages.subprocess, "Popen", start)
    made = packages.build(tarball=tarball, release=4, out=tmp_path / "dist", formats=formats, nfpm=Path("nfpm"))
    return seen, made


def test_a_package_holds_the_tree_and_the_desktops_files(tarball, tmp_path, monkeypatch):
    seen, made = _configs(tarball, tmp_path, monkeypatch, ["deb", "rpm", "archlinux"])
    assert [path.name for path in made] == ["harbor-9.8.7-4-x86_64.deb", "harbor-9.8.7-4-x86_64.rpm",
                                            "harbor-9.8.7-4-x86_64.pkg.tar.zst"]
    for config in seen.values():
        held = {item["dst"]: item for item in config["contents"]}
        assert held["/usr/bin/harbor"] == {"type": "symlink", "src": "/usr/lib/harbor/bin/harbor", "dst": "/usr/bin/harbor"}
        assert held["/usr/lib/harbor/bin/harbor"]["file_info"]["mode"] == 0o755
        assert held["/usr/lib/harbor/lib/harbor/engine/libllama.so.1"]["src"] == "libllama.so.1.1"
        assert held["/usr/lib/harbor/share/harbor/engine.lock.json"]["file_info"]["mode"] == 0o644
        assert "/usr/share/doc/harbor/LICENSE" in held
        assert "/usr/share/icons/hicolor/48x48/apps/com.harbor.assistant.png" in held
        assert "/usr/lib/harbor/install.sh" not in held
        # Folders other packages share are never claimed as Harbor's.
        assert not {"/usr", "/usr/bin", "/usr/share", "/usr/share/icons", "/usr/lib"} & set(held)
        assert config["arch"] == "amd64" and config["release"] == "4"


def test_the_menu_entry_runs_the_installed_command(tarball, tmp_path):
    (tmp_path / "work").mkdir()
    top = packages.stage(packages.unpack(tarball, tmp_path / "work" / "tree"), tmp_path / "work")
    entry = (top / "usr/share/applications/com.harbor.assistant.desktop").read_text()
    assert "Exec=/usr/bin/harbor window" in entry
    assert os.readlink(top / "usr/bin/harbor") == "/usr/lib/harbor/bin/harbor"


def test_only_the_deb_carries_the_apparmor_profile(tarball, tmp_path, monkeypatch):
    profile = tmp_path / "linux" / "jail" / "apparmor" / "harbor-bwrap"
    profile.parent.mkdir(parents=True)
    profile.write_text("abi <abi/4.0>,\n")
    here = tmp_path / "linux" / "packaging"
    here.mkdir()
    monkeypatch.setattr(packages, "HERE", here)
    seen, _ = _configs(tarball, tmp_path, monkeypatch, ["deb", "rpm"])
    target = "/etc/apparmor.d/harbor-bwrap"
    assert {item["dst"]: item.get("type") for item in seen["deb"]["contents"]}[target] == "config"
    assert target not in {item["dst"] for item in seen["rpm"]["contents"]}


def test_an_archive_with_two_folders_is_refused(tmp_path):
    for name in ("one", "two"):
        (tmp_path / name).mkdir()
    path = tmp_path / "odd.tar.xz"
    with tarfile.open(path, "w:xz") as tar:
        tar.add(tmp_path / "one", "one")
        tar.add(tmp_path / "two", "two")
    with pytest.raises(packages.PackageError):
        packages.unpack(path, tmp_path / "into")


@pytest.mark.parametrize("word", ["upgrade", "failed-upgrade", "abort-install", "abort-upgrade", "1", "2", "10"])
@pytest.mark.parametrize("script", ["preremove.sh", "postremove.sh"])
def test_an_upgrade_never_runs_the_removal(word, script, tmp_path):
    """dpkg and rpm call the removal script for upgrades too; only "remove", "purge", rpm's 0 and
    Arch's version are one. Run with tracing: a removal goes past the first question."""
    fake = tmp_path / "rm"
    fake.write_text("#!/bin/sh\necho removed\n")
    fake.chmod(0o755)
    script = ROOT / "linux" / "packaging" / "scripts" / script
    env = {"PATH": str(tmp_path)}

    def run(argument: str) -> subprocess.CompletedProcess:
        return subprocess.run(["/bin/sh", "-x", script, argument], env=env, capture_output=True, text=True)

    upgrade = run(word)
    assert upgrade.returncode == 0 and upgrade.stdout == "" and "-f /" not in upgrade.stderr
    for removal in ("remove", "purge", "0", "0.2.3-1", ""):
        done = run(removal)
        assert done.returncode == 0 and "-f /" in done.stderr
        assert done.stdout == ("removed\n" if script.name == "postremove.sh" else "")


def _judge(tmp_path, distribution, desktop, worked, log):
    (tmp_path / "log").write_text(log)
    return subprocess.run(["/bin/sh", "-c", f". {ROOT}/tests/linux/packages/pictures.sh; "
                           f"judge {distribution} {desktop} {worked} {tmp_path}/log {tmp_path}/note"],
                          capture_output=True, text=True)


def test_only_fedora_with_kwin_may_fail_and_only_for_the_reason_on_record(tmp_path):
    reason = "kwin_wayland_x11windowed: X11 server is missing support for DRI3 1.2+, which is required\n"
    note = tmp_path / "note"
    for distribution in ("ubuntu", "fedora", "debian"):
        for desktop in ("gnome", "kwin"):
            if (distribution, desktop) != ("fedora", "kwin"):
                assert _judge(tmp_path, distribution, desktop, "yes", "").returncode == 0
                assert _judge(tmp_path, distribution, desktop, "no", reason).returncode == 1
    assert not note.exists()
    known = _judge(tmp_path, "fedora", "kwin", "no", reason)
    assert known.returncode == 0 and "NOT PROVEN" in known.stdout and "fedora kwin" in note.read_text()
    other = _judge(tmp_path, "fedora", "kwin", "no", "RuntimeError: Gtk couldn't be initialized")
    assert other.returncode == 1 and "new reason" in other.stderr
    fixed = _judge(tmp_path, "fedora", "kwin", "yes", "")
    assert fixed.returncode == 1 and "works now" in fixed.stderr


def test_the_combination_not_proven_is_said_in_the_readme_and_used_nowhere_else():
    folder = ROOT / "tests/linux/packages"
    assert "KNOWN_FAILURE=\"fedora kwin\"\n" in (folder / "pictures.sh").read_text()
    assert [path.name for path in sorted(folder.glob("*.sh")) if "judge " in path.read_text()] == [
        "pictures.sh", "try_desktop.sh"]
    assert "**Not proven: Fedora with KDE Plasma.**" in (ROOT / "linux/README.md").read_text()
