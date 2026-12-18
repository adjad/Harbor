"""What the .deb, .rpm and Arch packages are told to hold; nfpm itself runs in the workflow."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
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
             "lib/harbor/engine/libllama.so.1.1": "library", "lib/harbor/layer-shell/LIB": "library",
             "share/applications/com.harbor.assistant.desktop": "[Desktop Entry]\nExec=@EXEC@ window\n",
             "share/dbus-1/services/com.harbor.assistant.service": "[D-BUS Service]\nExec=@EXEC@ window --hidden\n",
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
    # Harbor's own gtk4-layer-shell is for the distributions without a package of it.
    own = "/usr/lib/harbor/lib/harbor/layer-shell"
    assert {fmt for fmt, config in seen.items() if any(item["dst"].startswith(own) for item in config["contents"])} == {"deb"}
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
    service = (top / "usr/share/dbus-1/services/com.harbor.assistant.service").read_text()
    assert "Exec=/usr/bin/harbor window --hidden" in service
    assert os.readlink(top / "usr/bin/harbor") == "/usr/lib/harbor/bin/harbor"


@pytest.mark.parametrize("ship", [False, True])
def test_only_the_deb_may_carry_the_apparmor_profile_and_only_once_it_is_switched_on(tarball, tmp_path, monkeypatch, ship):
    assert packages.SHIP_APPARMOR_PROFILE is False      # changes only with the sandbox part's proof
    monkeypatch.setattr(packages, "SHIP_APPARMOR_PROFILE", ship)
    profile = tmp_path / "linux" / "jail" / "apparmor" / "harbor-bwrap"
    profile.parent.mkdir(parents=True)
    profile.write_text("abi <abi/4.0>,\n")
    here = tmp_path / "linux" / "packaging"
    here.mkdir()
    monkeypatch.setattr(packages, "HERE", here)
    seen, _ = _configs(tarball, tmp_path, monkeypatch, ["deb", "rpm"])
    target = "/etc/apparmor.d/harbor-bwrap"
    assert {item["dst"]: item.get("type") for item in seen["deb"]["contents"]}.get(target) == ("config" if ship else None)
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


def _refused_tool(*tools: str) -> str | None:
    """The first of these programs that may not run here: the macOS Simulation QA sandbox allows only
    a few. Linux has them all, and there nothing is skipped."""
    for tool in () if sys.platform == "linux" else tools:
        try:
            subprocess.run([tool], stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
        except (OSError, subprocess.SubprocessError):
            return tool
    return None


def _postinstall(tmp_path, *, group=True, fails="", word="configure"):
    """postinstall.sh on a made-up system under tmp_path, with stand-ins for what needs root."""
    if tool := _refused_tool("cp", "chmod", "cut"):
        pytest.skip(f"this sandbox does not run {tool}")      # without it no test here would mean anything
    system, tools = tmp_path / "system", tmp_path / "tools"
    for name, text in {"usr/bin/bwrap": "bubblewrap", "etc/apparmor.d/harbor-bwrap": "profile"}.items():
        (system / name).parent.mkdir(parents=True, exist_ok=True)
        (system / name).write_text(text)
    (system / "usr/bin/bwrap").chmod(0o755)
    (system / "usr/lib/harbor").mkdir(parents=True, exist_ok=True)
    (system / "sys/kernel/security/apparmor").mkdir(parents=True, exist_ok=True)
    tools.mkdir(exist_ok=True)
    log = tmp_path / "log"
    log.write_text("")
    # chown notes the mode the file had until then: nobody else may open it before it has its owner.
    for name, body in {"getent": f"exit {0 if group else 2}",
                       "chown": f'echo "chown $1 $(ls -l "$2" | cut -c1-10)" >> "{log}"; exit {int(fails == "chown")}',
                       "apparmor_parser": f'echo "parser $1" >> "{log}"'}.items():
        (tools / name).write_text(f"#!/bin/sh\n{body}\n")
        (tools / name).chmod(0o755)
    script = (ROOT / "linux/packaging/scripts/postinstall.sh").read_text()
    for folder in ("/etc/", "/usr/", "/sys/"):
        script = script.replace(f" {folder}", f" {system}{folder}").replace(f"={folder}", f"={system}{folder}")
    done = subprocess.run(["/bin/sh", "-c", script, "postinst", word], capture_output=True, text=True,
                          env={"PATH": f"{tools}:/usr/bin:/bin"})
    assert done.returncode == 0, done.stderr
    return system / "usr/lib/harbor", log.read_text().splitlines()


@pytest.mark.parametrize("word", ["configure", "triggered"])
def test_only_root_and_the_sudo_group_can_start_the_sandbox_copy(tmp_path, word):
    folder, log = _postinstall(tmp_path, word=word)
    assert [path.name for path in folder.iterdir()] == ["harbor-bwrap"]
    assert (folder / "harbor-bwrap").stat().st_mode & 0o7777 == 0o750
    assert log == ["chown root:sudo -rwx------"] + (["parser -r"] if word == "configure" else [])


@pytest.mark.parametrize("how", [{"group": False}, {"fails": "chown"}])
def test_without_a_closed_copy_there_is_no_copy_and_no_profile(tmp_path, how):
    (tmp_path / "system/usr/lib/harbor").mkdir(parents=True)
    (tmp_path / "system/usr/lib/harbor/harbor-bwrap").write_text("an earlier copy")
    folder, log = _postinstall(tmp_path, **how)
    assert not list(folder.iterdir())
    assert not any(line.startswith("parser") for line in log)


def test_the_compiled_parts_are_rebuilt_every_night_and_a_difference_fails():
    """The pinned Ubuntu archive must go on giving the same bytes, on both processors. Every run
    compiles them anew, the nightly one for both, and neither may fail quietly."""
    yaml = pytest.importorskip("yaml")
    workflow = yaml.safe_load((ROOT / ".github/workflows/linux-build.yml").read_text())
    assert workflow.get("on", workflow.get(True))["schedule"]
    job = workflow["jobs"]["linux-native"]
    assert "continue-on-error" not in job
    assert not any("continue-on-error" in step for step in job["steps"])
    assert any("build_native.py --out" in step.get("run", "") for step in job["steps"])
    # A kept copy of Ubuntu's packages spares the archive on other runs; the nightly one asks it.
    restore = next(step for step in job["steps"] if step.get("id") == "apt-cache")
    assert restore["if"] == "github.event_name != 'schedule'"
    save = next(step for step in job["steps"] if "actions/cache/save" in step.get("uses", ""))
    assert "github.event_name != 'schedule'" in save["if"] and "refs/heads/main" in save["if"]
    assert [step.get("name") for step in job["steps"]].index(save["name"]) > next(
        i for i, step in enumerate(job["steps"]) if "build_native.py" in step.get("run", ""))
    plan = next(step["run"] for step in workflow["jobs"]["plan"]["steps"] if step.get("id") == "plan")
    both, pushes = plan.index('arches="$both"'), plan.index('"$EVENT" = push ] && [ "$BRANCH" != main ]')
    assert both < pushes and 'arches="$one"' not in plan[:pushes]      # only a push to a part's branch runs less
    for arch in ("x86_64", "aarch64"):
        assert (ROOT / f"linux/packaging/native/SHA256SUMS.{arch}").is_file()


def test_the_distributions_images_are_pinned_and_the_nightly_run_takes_the_newest():
    folder = ROOT / "tests/linux/packages"
    script = (folder / "try_all.sh").read_text()
    pins = dict(line.split() for line in (folder / "images.txt").read_text().splitlines() if line and line[0] != "#")
    used = re.search(r"set -- (.+)", script)[1].split()
    assert set(used) == set(pins) and len(used) == 6
    for tag, pin in pins.items():
        assert re.fullmatch(re.escape(tag.split(":")[0]) + r"@sha256:[0-9a-f]{64}", pin), pin
    function = re.search(r"^pinned\(\) \{.*?^\}", script, re.M | re.S)[0]

    def asked(image, newest=""):
        return subprocess.run(["bash", "-c", f'repo={ROOT}; NEWEST={newest}; {function}; pinned {image}'],
                              capture_output=True, text=True)
    assert asked("fedora:latest").stdout.strip() == asked("fedora:latest", "no").stdout.strip() == pins["fedora:latest"]
    assert asked("fedora:latest", "yes").stdout.strip() == "fedora:latest"
    assert asked("invented:1").returncode != 0


def test_a_change_to_what_the_desktop_runs_use_starts_them():
    workflow = (ROOT / ".github/workflows/linux-build.yml").read_text()
    pattern, = re.findall(r"""if grep -qE '([^']*)' <<< "\$changed"; then\n +desktops=true""", workflow)
    folder = "tests/linux/packages/"
    used = ["try_all.sh", "try_desktop.sh", "try_package.sh", "stand_in_model.sh", "stand_in_engine.py", "bus_start.sh",
            "pictures.sh", "window_opens.sh", "kwin_shot.py", "harbor_shown.py"]
    for name in used:
        assert (ROOT / folder / name).is_file() and re.match(pattern, folder + name), name
    assert re.match(pattern, "linux/wl-helper/main.c") and not re.match(pattern, folder + "test_doctor.py")
