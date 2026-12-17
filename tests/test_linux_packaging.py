"""The Linux package builder against small fake archives (no network, no real wheels)."""
from __future__ import annotations

import copy
import hashlib
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "linux" / "packaging"))
import build_tarball  # noqa: E402
import build_native  # noqa: E402
import engine_files  # noqa: E402  (build_tarball put its folder on the path)
import check_python_licences as licence_check  # noqa: E402
from harbor_shell import lock as shell_lock  # noqa: E402  (build_tarball put linux/ on the path)
from harbor_shell.surface import gnome  # noqa: E402

BUILD_TIME = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)


def _tar(path: Path, entries: list[tuple]) -> Path:
    """entries: (name, bytes, mode) for files, (name, None, target) for symlinks."""
    with tarfile.open(path, "w:gz") as tar:
        for name, data, extra in entries:
            info = tarfile.TarInfo(name)
            if data is None:
                info.type, info.linkname = tarfile.SYMTYPE, extra
                tar.addfile(info)
            else:
                info.size, info.mode = len(data), extra
                tar.addfile(info, io.BytesIO(data))
    return path


def _pin(doc: dict, section: str, arch: str, archive: Path) -> None:
    data = archive.read_bytes()
    doc[section]["assets"][arch].update(size=len(data), sha256=hashlib.sha256(data).hexdigest())


# Longer than the 4000 characters an earlier notice kept, ending in a line that must survive.
PYTHON_LICENSE = b"Invented PSF licence text.\n" + b"x" * 5000 + b"\nInvented last licence line.\n"
JSON_LICENSE = b"Invented JSON for Modern C++ licence.\n"


def _engine_entries(left_out: set[str] = set(), extra: tuple = ()) -> list[tuple]:
    """llama.cpp's archive for this processor, by every name engine_files.py knows."""
    names = engine_files.NEEDED | engine_files.PROCESSORS["x86_64"] | engine_files.LEFT_OUT
    texts = {"LICENSE": (b"MIT License\n\nCopyright (c) invented\n", 0o644)}
    entries = []
    for name in sorted(names - left_out):
        real = next((other for other in sorted(names) if other.startswith(name + ".") and other[len(name) + 1:][:1].isdigit()), None)
        data, extra_field = (None, real) if real else texts.get(name, (b"\x7fELF invented\n", 0o755))
        entries.append((f"llama-b12977/{name}", data, extra_field))
    return entries + list(extra)


@pytest.fixture
def inputs(tmp_path, monkeypatch):
    python = _tar(tmp_path / "python.tar.gz", [
        ("python/bin/python3.13", b"#!/bin/sh\necho invented interpreter\n", 0o755),
        ("python/bin/python3", None, "python3.13"),
        ("python/lib/python3.13/LICENSE.txt", PYTHON_LICENSE, 0o644),
    ])
    engine = _tar(tmp_path / "engine.tar.gz", _engine_entries())
    doc = json.loads((ROOT / "linux" / "engine.lock.json").read_text())
    _pin(doc, "python", "x86_64", python)
    _pin(doc, "engine", "x86_64", engine)
    repo = tmp_path / "repo"
    for name, text in (("service/main.py", "app = None\n"), ("service/config/models.yaml", "a: 1\n"),
                       ("LICENSE", "Apache License\n")):
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text)
    requirements = tmp_path / "requirements.lock"
    requirements.write_text("invented==1.0 \\\n    --hash=sha256:" + "0" * 64 + "\n")
    llama_licenses = tmp_path / "llama.cpp-licenses"
    llama_licenses.mkdir()
    (llama_licenses / "LICENSE-jsonhpp").write_bytes(JSON_LICENSE)
    monkeypatch.setitem(build_tarball.LLAMA_VENDORED_LICENSES, "b12977",
                        {"LICENSE-jsonhpp": build_tarball._git_blob_id(JSON_LICENSE)})
    return {"python": python, "engine": engine, "lock": shell_lock.validate(doc), "repo": repo,
            "requirements": requirements, "doc": doc, "llama_licenses": llama_licenses}


def _fake_wheels(*, python_dir, arch, requirements, target, wheel_dir):
    assert (python_dir / "bin" / "python3").exists() and arch == "x86_64"
    (target / "fastapi").mkdir()
    (target / "fastapi" / "__init__.py").write_text("")


def _build(inputs, out: Path, **overrides):
    values = dict(arch="x86_64", version="9.8.7", commit="a" * 40, build_time=BUILD_TIME, out=out,
                  python_archive=inputs["python"], engine_archive=inputs["engine"], lock=inputs["lock"],
                  sources=["service/config/models.yaml", "service/main.py"], repo=inputs["repo"],
                  requirements=inputs["requirements"], wheel_installer=_fake_wheels,
                  llama_licenses=inputs["llama_licenses"])
    values.update(overrides)
    return build_tarball.build(**values)


def test_the_shell_package_tree_ships_with_its_data_files_and_without_development_ones(tmp_path):
    shell = tmp_path / "harbor_shell"
    ships = {"cli.py", "pages/__init__.py", "pages/day/__init__.py", "pages/day/view.py", "pages/day/look.css",
             "kit/widgets.py", "kit/images/mark.svg", "card/preview.py",
             "pages/day/parts/preview.py"}
    stays = {"pages/day/preview.py", "pages/day/fixtures/day.json", "pages/day/tests/test_day.py",
             "pages/day/__pycache__/view.cpython-312.pyc", "kit/fake.py", "kit/gallery.py", "kit/preview.py",
             "kit/shot.py", "kit/notes.txt"}
    for name in ships | stays:
        (shell / name).parent.mkdir(parents=True, exist_ok=True)
        (shell / name).write_text(name)
    (shell / "kit" / "link.py").symlink_to(shell / "cli.py")
    out = tmp_path / "out"
    build_tarball.copy_shell(out, shell)
    assert {str(p.relative_to(out)) for p in out.rglob("*") if p.is_file()} == ships
    assert (out / "pages/day/look.css").read_text() == "pages/day/look.css"


NATIVE_PARTS = ("harbor-wl-helper", "layer-shell/libgtk4-layer-shell.so.0",
                "layer-shell/girepository-1.0/Gtk4LayerShell-1.0.typelib", "licenses/gtk4-layer-shell.txt",
                "licenses/wayland.txt")


@pytest.fixture
def native(tmp_path, monkeypatch):
    """Compiled parts, and a repository that names exactly these."""
    files, sums = tmp_path / "native", tmp_path / "sums"
    sums.mkdir()
    for name in NATIVE_PARTS:
        (files / name).parent.mkdir(parents=True, exist_ok=True)
        (files / name).write_text(name)
    (sums / "SHA256SUMS.x86_64").write_text(build_native.written(build_native.sums(files)))
    monkeypatch.setattr(build_native.check, "__defaults__", (sums,))
    return files


def test_the_compiled_parts_ship_with_their_notices(inputs, tmp_path, native):
    tarball, _ = _build(inputs, tmp_path / "dist", native=native)
    with tarfile.open(tarball) as tar:
        top = "harbor-linux-9.8.7-x86_64"
        assert tar.getmember(f"{top}/lib/harbor/harbor-wl-helper").mode == 0o755
        tar.getmember(f"{top}/lib/harbor/layer-shell/girepository-1.0/Gtk4LayerShell-1.0.typelib")
        tar.getmember(f"{top}/share/doc/harbor/native-licenses/wayland.txt")
        assert "gtk4-layer-shell 1.3.0" in tar.extractfile(f"{top}/share/doc/harbor/THIRD-PARTY-NOTICES.md").read().decode()


@pytest.mark.parametrize("change", ["missing", "extra", "changed", "link", "no sums"])
def test_compiled_parts_the_repository_does_not_name_stop_the_build(inputs, tmp_path, native, change):
    helper = native / "harbor-wl-helper"
    if change == "missing":
        (native / "licenses" / "wayland.txt").unlink()
    elif change == "extra":
        (native / "harbor-other").write_text("")
    elif change == "changed":
        helper.write_text("other bytes")
    elif change == "link":
        helper.unlink()
        helper.symlink_to("/bin/sh")
    else:
        (tmp_path / "sums" / "SHA256SUMS.x86_64").unlink()
    with pytest.raises(build_tarball.BuildError):
        _build(inputs, tmp_path / "dist", native=native)
    assert not list((tmp_path / "dist").glob("*.tar.xz"))


def test_everything_the_compiled_parts_are_made_from_is_pinned(tmp_path, monkeypatch):
    pins = json.loads((ROOT / "linux/packaging/native/pins.json").read_text())
    assert re.fullmatch(r"ubuntu@sha256:[0-9a-f]{64}", pins["image"])
    assert re.fullmatch(r"[0-9]{8}T[0-9]{6}Z", pins["snapshot"])
    pin = pins["gtk4-layer-shell"]
    assert re.fullmatch(r"[0-9a-f]{64}", pin["sha256"]) and re.search(r"/[0-9a-f]{40}\.tar\.gz$", pin["url"])
    monkeypatch.setattr(build_native.urllib.request, "urlopen", lambda *_a, **_k: io.BytesIO(b"something else"))
    with pytest.raises(build_native.NativeError, match="not the pinned source"):
        build_native.source(pin, tmp_path / "source")
    assert not (tmp_path / "source").exists()


def _main_with_fake_docker(tmp_path, monkeypatch, fail_step=None):
    """build_native.main with docker replaced: each step's command is recorded, "fetch" writes a
    package and each suite's InRelease into /mirror, and "build" writes the parts the fake
    repository names."""
    runs = []

    def run(command, check):
        step = command[-1].split("inside.sh ", 1)[1].split()[0]
        runs.append((step, command))
        mirror = Path(next(arg for arg in command if arg.endswith(":/mirror:rw") or arg.endswith(":/mirror:ro"))
                      .rsplit(":", 2)[0])
        if step == fail_step:
            (mirror / "pool").mkdir(exist_ok=True)
            (mirror / "pool" / "half.deb").write_text("half")
            raise subprocess.CalledProcessError(100, command)
        if step == "fetch":
            (mirror / "pool").mkdir()
            (mirror / "pool" / "gcc.deb").write_text("gcc")
            for suite in SUITES:
                (mirror / "dists" / suite).mkdir(parents=True)
                (mirror / "dists" / suite / "InRelease").write_text(f"signed {suite}")
        else:
            out = Path(next(arg for arg in command if arg.endswith(":/out:rw")).rsplit(":", 2)[0])
            for name in NATIVE_PARTS:
                (out / "files" / name).parent.mkdir(parents=True, exist_ok=True)
                (out / "files" / name).write_text(name)
        return subprocess.CompletedProcess(command, 0)

    sums = tmp_path / "sums"
    sums.mkdir()
    files = tmp_path / "expected"
    for name in NATIVE_PARTS:
        (files / name).parent.mkdir(parents=True, exist_ok=True)
        (files / name).write_text(name)
    (sums / "SHA256SUMS.x86_64").write_text(build_native.written(build_native.sums(files)))
    monkeypatch.setattr(build_native.check, "__defaults__", (sums,))
    monkeypatch.setattr(build_native.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(build_native, "source", lambda _pin, into: into.write_bytes(b"source") and into)
    monkeypatch.setattr(build_native.subprocess, "run", run)
    pins = json.loads((ROOT / "linux/packaging/native/pins.json").read_text())
    pins["inrelease"] = {suite: hashlib.sha256(f"signed {suite}".encode()).hexdigest() for suite in SUITES}
    monkeypatch.setattr(build_native, "load_pins", lambda: pins)
    return runs


SUITES = ("noble", "noble-updates", "noble-security")


def test_only_fetching_ubuntus_packages_uses_the_network_and_the_build_reads_them_read_only(tmp_path, monkeypatch):
    runs = _main_with_fake_docker(tmp_path, monkeypatch)
    mirror = tmp_path / "apt-mirror"
    assert build_native.main(["--out", str(tmp_path / "native"), "--apt-mirror", str(mirror)]) == 0
    (fetch_step, fetch), (build_step, build) = runs
    assert (fetch_step, build_step) == ("fetch", "build")
    assert "--network" not in fetch and f"{mirror}:/mirror:rw" in fetch
    assert build[build.index("--network") + 1] == "none"
    assert f"{mirror}:/mirror:ro" in build and "/ca.crt" not in " ".join(build)
    assert (mirror / "pool" / "gcc.deb").read_text() == "gcc"      # kept for the next run

    runs.clear()
    assert build_native.main(["--out", str(tmp_path / "again"), "--apt-mirror", str(mirror)]) == 0
    assert [step for step, _ in runs] == ["build"]                  # a kept copy: Ubuntu's archive is not asked


def test_a_failed_fetch_keeps_nothing(tmp_path, monkeypatch):
    runs = _main_with_fake_docker(tmp_path, monkeypatch, fail_step="fetch")
    mirror = tmp_path / "apt-mirror"
    assert build_native.main(["--out", str(tmp_path / "native"), "--apt-mirror", str(mirror)]) == 1
    assert not mirror.exists() and [step for step, _ in runs] == ["fetch"]



def _kept(mirror, **inrelease):
    (mirror / "pool").mkdir(parents=True)
    (mirror / "pool" / "gcc.deb").write_text("gcc")
    for suite in SUITES:
        (mirror / "dists" / suite).mkdir(parents=True)
        (mirror / "dists" / suite / "InRelease").write_text(inrelease.get(suite.replace("-", "_"), f"signed {suite}"))
    return mirror


@pytest.mark.parametrize("change", ["another day", "missing", "extra suite", "link"])
def test_a_kept_copy_that_is_not_the_pinned_days_stops_before_anything_is_built(tmp_path, monkeypatch, change):
    runs = _main_with_fake_docker(tmp_path, monkeypatch)
    mirror = _kept(tmp_path / "apt-mirror")
    inrelease = mirror / "dists" / "noble-updates" / "InRelease"
    if change == "another day":
        inrelease.write_text("signed noble-updates, a day earlier")     # Ubuntu's signature alone would allow it
    elif change == "missing":
        inrelease.unlink()
    elif change == "extra suite":
        (mirror / "dists" / "noble-proposed").mkdir()
    else:
        (mirror / "elsewhere").write_text("signed noble-updates")
        inrelease.unlink()
        inrelease.symlink_to(mirror / "elsewhere")
    assert build_native.main(["--out", str(tmp_path / "native"), "--apt-mirror", str(mirror)]) == 1
    assert runs == []


def test_the_pinned_suites_are_the_ones_the_build_reads():
    pins = json.loads((ROOT / "linux/packaging/native/pins.json").read_text())
    script = (ROOT / "linux/packaging/native/inside.sh").read_text()
    assert re.search(r'^SUITES="([^"]*)"', script, re.M).group(1).split() == list(pins["inrelease"])
    assert all(re.fullmatch(r"[0-9a-f]{64}", digest) for digest in pins["inrelease"].values())


def test_a_kept_copy_apt_refuses_fails_the_build_and_is_not_fetched_around(tmp_path, monkeypatch):
    runs = _main_with_fake_docker(tmp_path, monkeypatch, fail_step="build")
    mirror = _kept(tmp_path / "apt-mirror")
    (mirror / "pool" / "gcc.deb").write_text("not Ubuntu's")
    assert build_native.main(["--out", str(tmp_path / "native"), "--apt-mirror", str(mirror)]) == 1
    assert [step for step, _ in runs] == ["build"]


def test_without_a_mirror_folder_the_fetched_packages_are_not_left_behind(tmp_path, monkeypatch):
    _main_with_fake_docker(tmp_path, monkeypatch)
    assert build_native.main(["--out", str(tmp_path / "native")]) == 0
    assert not (tmp_path / "native-apt-mirror").exists()


def test_the_build_trusts_only_ubuntus_signature_and_has_no_network():
    script = (ROOT / "linux/packaging/native/inside.sh").read_text()
    code = re.sub(r"(?m)^\s*#.*$", "", script)
    for loosening in ("trusted=yes", "allow-insecure", "AllowInsecureRepositories", "AllowDowngradeToInsecure",
                      "AllowUnauthenticated", "allow-unauthenticated", "check-valid-until=no", "--force-yes"):
        assert loosening.lower() not in code.lower(), loosening
    assert "signed-by=$KEYS" in code and "KEYS=/usr/share/keyrings/ubuntu-archive-keyring.gpg" in code
    build = code[code.index("build) ;;"):]
    assert "sources file:/mirror" in build and "https://" not in build
    assert 'Acquire::http::Timeout "30"' in code and 'Acquire::https::Timeout "30"' in code
    fetch = code[code.index("fetch)"):code.index("build) ;;")]
    assert "tries 90 apt-get -q update" in fetch and "tries 200 sh -c 'cat /tmp/lists /tmp/debs | xargs" in fetch
    assert 3 * (90 + 10) + 3 * (200 + 10) + 4 * 15 < 17 * 60      # gives up inside the job's 20 minutes


def test_every_shipped_shell_module_finds_the_harbor_modules_it_imports(tmp_path):
    import ast

    out = tmp_path / "harbor_shell"
    build_tarball.copy_shell(out)
    here = {(".".join(p.relative_to(tmp_path).with_suffix("").parts)).removesuffix(".__init__")
            for p in out.rglob("*.py")}
    names = {}
    for path in out.rglob("*.py"):
        inside = path.relative_to(tmp_path)
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                wanted = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                base = ".".join(inside.parts[:-node.level]) if node.level else ""
                module = ".".join(part for part in (base, node.module) if part)
                # "from .kit import tokens" names a module; "from .client import Client" does not.
                folder = ROOT / "linux" / module.replace(".", "/")
                wanted = [module] + [f"{module}.{a.name}" for a in node.names
                                     if (folder / f"{a.name}.py").is_file() or (folder / a.name).is_dir()]
            else:
                continue
            for name in wanted:
                # Search is offered only where this is (pages/search/__init__.py); once it is, it must ship.
                if name == "harbor_shell.desktop.document" and not (ROOT / "linux/harbor_shell/desktop").is_dir():
                    continue
                if name.split(".")[0] == "harbor_shell" and name not in here:
                    names.setdefault(str(inside), set()).add(name)
    assert names == {}


def test_layout_and_metadata(inputs, tmp_path):
    tarball, digest = _build(inputs, tmp_path / "dist")
    assert tarball.name == "harbor-linux-9.8.7-x86_64.tar.xz"
    assert digest == hashlib.sha256(tarball.read_bytes()).hexdigest()
    assert (tmp_path / "dist" / (tarball.name + ".sha256")).read_text().startswith(digest)
    with tarfile.open(tarball) as tar:
        members = {m.name: m for m in tar.getmembers()}
        top = "harbor-linux-9.8.7-x86_64"
        assert all(name == top or name.startswith(top + "/") for name in members)
        for path in ("bin/harbor", "install.sh", "lib/harbor/shell/harbor_shell/cli.py",
                     "lib/harbor/shell/harbor_shell/window.py", "lib/harbor/backend/service/main.py",
                     "lib/harbor/backend/service/config/models.yaml", "lib/harbor/build-info.json",
                     "lib/harbor/python/bin/python3.13", "lib/harbor/site-packages/fastapi/__init__.py",
                     "lib/harbor/engine/llama-server", "lib/harbor/engine/libllama.so.1.1.1",
                     "share/harbor/engine.lock.json", "lib/harbor/shell/harbor_doctor/__main__.py",
                     "share/applications/com.harbor.assistant.desktop",
                     "share/dbus-1/services/com.harbor.assistant.service",
                     "share/metainfo/com.harbor.assistant.metainfo.xml",
                     "share/icons/hicolor/256x256/apps/com.harbor.assistant.png",
                     "share/icons/hicolor/scalable/apps/com.harbor.assistant.svg",
                     "share/icons/hicolor/symbolic/apps/com.harbor.assistant-symbolic.svg",
                     "share/doc/harbor/LICENSE", "share/doc/harbor/THIRD-PARTY-NOTICES.md",
                     "share/doc/harbor/requirements-linux-runtime.lock", "share/doc/harbor/README.md"):
            assert f"{top}/{path}" in members, path
        shell = f"{top}/lib/harbor/shell/harbor_shell"
        for path in ("kit/__init__.py", "kit/widgets.py", "pages/__init__.py"):
            assert f"{shell}/{path}" in members, path
        assert not {f"{shell}/kit/{name}.py" for name in ("fake", "gallery", "preview", "shot")} & set(members)
        assert members[f"{top}/bin/harbor"].mode == 0o755
        assert members[f"{top}/lib/harbor/engine/llama-server"].mode == 0o755
        assert members[f"{top}/lib/harbor/backend/service/main.py"].mode == 0o644
        assert members[f"{top}/lib/harbor/engine/libllama.so.1"].issym()
        assert members[f"{top}/lib/harbor/engine/libllama.so.1"].linkname == "libllama.so.1.1.1"
        assert members[f"{top}/lib/harbor/python/bin/python3"].linkname == "python3.13"
        assert {m.uid for m in members.values()} == {0}
        assert {m.mtime for m in members.values()} == {int(BUILD_TIME.timestamp())}
        assert not any(name.endswith((".pyc", ".db")) or "__pycache__" in name for name in members)
        info = json.loads(tar.extractfile(f"{top}/lib/harbor/build-info.json").read())
        notices = tar.extractfile(f"{top}/share/doc/harbor/THIRD-PARTY-NOTICES.md").read().decode()
    assert info == {"version": "9.8.7", "commit": "a" * 40, "arch": "x86_64",
                    "build_time": "2026-01-02T03:04:05Z", "engine": "b12977",
                    "model": "gemma-4-E2B-it-qat-q4_0"}
    assert "Copyright (c) invented" in notices and "Invented PSF licence" in notices
    assert "Apache" in notices


def test_notices_ship_every_bundled_licence_in_full(inputs, tmp_path):
    tarball, _ = _build(inputs, tmp_path / "dist")
    top = "harbor-linux-9.8.7-x86_64/share/doc/harbor"
    components = list(build_tarball.PYTHON_COMPONENT_LICENSES[("3.13.18", "20261201")])
    for name in ("LICENSE.openssl-3.txt", "LICENSE.sqlite.txt", "LICENSE.bdb.txt", "LICENSE.libX11.txt",
                 "LICENSE.libXau.txt", "LICENSE.libxcb.txt", "LICENSE.zlib-ng.txt"):
        assert name in components
    with tarfile.open(tarball) as tar:
        names = set(tar.getnames())
        notices = tar.extractfile(f"{top}/THIRD-PARTY-NOTICES.md").read().decode()
        # The whole CPython licence, not its first 4000 characters.
        assert PYTHON_LICENSE.decode().strip() in notices
        # llama.cpp's own licence and the licences of the code built into it.
        assert tar.extractfile(f"{top}/llama.cpp/LICENSE").read() == b"MIT License\n\nCopyright (c) invented\n"
        assert tar.extractfile(f"{top}/llama.cpp/LICENSE-jsonhpp").read() == JSON_LICENSE
        assert JSON_LICENSE.decode().strip() in notices
        # The licences of the libraries python-build-standalone links into CPython, unchanged.
        for name in components:
            shipped = tar.extractfile(f"{top}/python-licenses/{name}").read()
            assert shipped == (build_tarball.PYTHON_LICENSE_SOURCE / name).read_bytes(), name
            assert f"python-licenses/{name}" in notices
        assert f"{top}/python-licenses/LICENSE.cpython.txt" not in names
        assert sorted(n for n in names if n.startswith(f"{top}/python-licenses/")) == sorted(
            f"{top}/python-licenses/{name}" for name in components)
        # Berkeley DB's licence asks for the way to its source and to its users' source.
        assert "db-6.0.19.tar.gz" in notices and "Python-3.13.18.tar.xz" in notices
        assert "https://github.com/astral-sh/python-build-standalone/tree/20261201" in notices
        assert "https://github.com/adjad/Harbor/tree/" + "a" * 40 in notices
        assert "macOS build ships" not in notices and "that set lacks" not in notices


def test_a_missing_or_changed_licence_stops_the_build(inputs, tmp_path):
    (inputs["llama_licenses"] / "LICENSE-jsonhpp").write_bytes(b"changed\n")
    with pytest.raises(build_tarball.BuildError, match="LICENSE-jsonhpp"):
        _build(inputs, tmp_path / "changed")
    (inputs["llama_licenses"] / "LICENSE-jsonhpp").write_bytes(JSON_LICENSE)
    with pytest.raises(build_tarball.BuildError, match="pins b99999"):
        build_tarball.llama_vendored_licences("b99999", inputs["llama_licenses"])
    (inputs["llama_licenses"] / "LICENSE-jsonhpp").unlink()
    with pytest.raises(build_tarball.BuildError, match="LICENSE-jsonhpp is missing or changed"):
        _build(inputs, tmp_path / "missing")
    (inputs["llama_licenses"] / "LICENSE-jsonhpp").symlink_to("nothing-here")
    with pytest.raises(build_tarball.BuildError, match="LICENSE-jsonhpp is missing or changed"):
        build_tarball.llama_vendored_licences("b12977", inputs["llama_licenses"])
    (inputs["llama_licenses"] / "LICENSE-jsonhpp").unlink()
    (inputs["llama_licenses"] / "LICENSE-jsonhpp").write_bytes(JSON_LICENSE)
    pin = ("3.13.18", "20261201")
    with pytest.raises(build_tarball.BuildError, match="LICENSE.bdb.txt is missing or changed"):
        build_tarball.python_component_licences(pin, tmp_path / "empty")
    copied = tmp_path / "python-licenses"
    shutil.copytree(build_tarball.PYTHON_LICENSE_SOURCE, copied)
    assert len(build_tarball.python_component_licences(pin, copied)) == 17
    with open(copied / "LICENSE.zlib.txt", "ab") as changed:
        changed.write(b"\n")
    with pytest.raises(build_tarball.BuildError, match="LICENSE.zlib.txt is missing or changed"):
        _build(inputs, tmp_path / "changed-python", python_licenses=copied)
    shutil.copy(build_tarball.PYTHON_LICENSE_SOURCE / "LICENSE.zlib.txt", copied / "LICENSE.zlib.txt")
    (copied / "LICENSE.tcl.txt").rename(copied / "kept.txt")
    (copied / "LICENSE.tcl.txt").symlink_to("kept.txt")       # the right text behind a link
    with pytest.raises(build_tarball.BuildError, match="LICENSE.tcl.txt is missing or changed"):
        build_tarball.python_component_licences(pin, copied)
    with pytest.raises(build_tarball.BuildError, match="the engine archive lacks LICENSE"):
        _build_with_engine(inputs, tmp_path, _engine_entries({"LICENSE"}))


def _build_with_engine(inputs, tmp_path, entries):
    engine = _tar(tmp_path / "other-engine.tar.gz", entries)
    doc = copy.deepcopy(inputs["doc"])
    _pin(doc, "engine", "x86_64", engine)
    return _build(inputs, tmp_path / "other-engine", engine_archive=engine, lock=shell_lock.validate(doc))


# Written out on its own: what a package may hold of llama.cpp. Not llama-connect, not ggml-rpc-server.
ENGINE_FILES = """LICENSE llama-server libllama-server-impl.so
    libllama-common.so.1 libllama-common.so.1.1.1 libllama.so.1 libllama.so.1.1.1 libmtmd.so.1 libmtmd.so.1.1.1
    libggml.so.1 libggml.so.1.2.0 libggml-base.so.1 libggml-base.so.1.2.0""".split()
ENGINE_PROCESSOR_FILES = {
    "x86_64": """x64 sse42 sandybridge ivybridge piledriver haswell alderlake skylakex cannonlake cascadelake icelake
        cooperlake zen4 sapphirerapids""".split(),
    "aarch64": "armv8.0_1 armv8.2_1 armv8.2_2 armv8.2_3 armv8.6_1 armv8.6_2 armv9.2_1 armv9.2_2".split(),
}


def test_the_package_holds_the_engines_server_and_none_of_its_other_programs(inputs, tmp_path):
    tarball, _ = _build(inputs, tmp_path / "dist")
    folder = "harbor-linux-9.8.7-x86_64/lib/harbor/engine/"
    with tarfile.open(tarball) as tar:
        held = {name.removeprefix(folder) for name in tar.getnames() if name.startswith(folder)}
    assert held == {*ENGINE_FILES, *(f"libggml-cpu-{name}.so" for name in ENGINE_PROCESSOR_FILES["x86_64"])}
    for arch, names in ENGINE_PROCESSOR_FILES.items():
        assert engine_files.NEEDED | engine_files.PROCESSORS[arch] == {
            *ENGINE_FILES, *(f"libggml-cpu-{name}.so" for name in names)}
    assert engine_files.GRAPHICS == {"libggml-vulkan.so"}
    assert {"llama-connect", "ggml-rpc-server", "libggml-rpc.so"} <= engine_files.LEFT_OUT


def test_the_engine_names_come_from_the_nvidia_engines_list(tmp_path):
    source = engine_files.CUDA.read_text(encoding="utf-8")
    assert "_NEEDED = {" in source and "libggml-cuda.so" in source
    assert engine_files.NEEDED | engine_files.PROCESSORS["x86_64"] == engine_files._cuda_needed() - {"libggml-cuda.so"}
    invented = tmp_path / "cuda.py"
    invented.write_text('_OTHER = 1\n_NEEDED = {"a", *(f"b-{n}" for n in ("x", "y"))}\n')
    assert engine_files._cuda_needed(invented) == {"a", "b-x", "b-y"}
    invented.write_text('_NEEDED = set(open("/invented").read().split())\n')
    with pytest.raises(ValueError, match="no longer a plain set of names"):
        engine_files._cuda_needed(invented)
    invented.write_text('_NEEDED = {"a", 1}\n')
    with pytest.raises(ValueError, match="not a set of names"):
        engine_files._cuda_needed(invented)
    invented.write_text('NEEDED = {"a"}\n')
    with pytest.raises(ValueError, match="has no _NEEDED"):
        engine_files._cuda_needed(invented)


def test_an_engine_file_nobody_looked_at_or_a_missing_one_stops_the_build(inputs, tmp_path):
    with pytest.raises(build_tarball.BuildError, match="has llama-invented, which engine_files.py does not know"):
        _build_with_engine(inputs, tmp_path, _engine_entries(extra=(("llama-b12977/llama-invented", b"new", 0o755),)))
    with pytest.raises(build_tarball.BuildError, match="lacks libggml-cpu-x64.so"):
        _build_with_engine(inputs, tmp_path, _engine_entries({"libggml-cpu-x64.so"}))


def test_only_the_sandbox_itself_ships_of_its_folder(tmp_path):
    folder = tmp_path / "jail"
    (folder / "apparmor").mkdir(parents=True)
    for name in ("harbor_jail.py", "jail_live_check.py", "with_test_keyring.sh", "apparmor/profile"):
        (folder / name).write_text("invented\n")
    build_tarball.copy_jail(tmp_path / "lib", folder)
    assert [str(p.relative_to(tmp_path / "lib")) for p in (tmp_path / "lib").rglob("*") if p.is_file()] == ["jail/harbor_jail.py"]


def test_a_package_is_never_built_without_the_compiled_parts(capsys):
    with pytest.raises(SystemExit):
        build_tarball.main(["--arch", "x86_64", "--commit", "a" * 40, "--out", "unused"])
    assert "--native" in capsys.readouterr().err


def test_the_pinned_engine_has_its_licence_pins_and_every_vendored_file_is_here_and_matches():
    """The real pins, for the engine tag engine.lock.json pins."""
    tag = json.loads((ROOT / "linux" / "engine.lock.json").read_text())["engine"]["tag"]
    found = build_tarball.llama_vendored_licences(tag)
    assert set(found) == set(os.listdir(build_tarball.LLAMA_LICENSE_SOURCE)) == {
        "LICENSE-cpp-httplib", "LICENSE-jsonhpp", "LICENSE-rotate-bits", "LICENSE-sgemm", "LICENSE-yarn"}
    assert b"Copyright (c) 2017 yhirose" in found["LICENSE-cpp-httplib"]
    notices = build_tarball.third_party_notices(
        shell_lock.validate(json.loads((ROOT / "linux" / "engine.lock.json").read_text())),
        "engine licence", "python licence", found, [])
    for name, text in found.items():
        assert text.decode().strip() in notices


def test_the_pinned_python_has_its_licence_set_and_the_folder_holds_exactly_that_set():
    """The real pins, for the Python engine.lock.json pins: every pinned text is in the
    repository and matches, nothing else is in the folder, and both full archives are named."""
    python = json.loads((ROOT / "linux" / "engine.lock.json").read_text())["python"]
    pin = (python["version"], python["release"])
    found = build_tarball.python_component_licences(pin)
    pinned = build_tarball.PYTHON_COMPONENT_LICENSES[pin]
    assert [name for _, name, _ in found] == list(pinned) and len(pinned) == 17
    assert sorted(path.name for path in build_tarball.PYTHON_LICENSE_SOURCE.iterdir()) == sorted(pinned)
    for label, name, data in found:
        assert label and hashlib.sha256(data).hexdigest() == pinned[name][1]
        assert data == (build_tarball.PYTHON_LICENSE_SOURCE / name).read_bytes()
    # The texts came from these archives of the same release, one per packaged architecture.
    archives = build_tarball.PYTHON_LICENSE_ARCHIVES[pin]
    assert set(archives) == set(python["assets"]) == {"x86_64", "aarch64"}
    for arch, (name, sha256) in archives.items():
        assert name == f"cpython-{pin[0]}+{pin[1]}-{arch}-unknown-linux-gnu-pgo+lto-full.tar.zst"
        assert len(sha256) == 64 and sha256 != python["assets"][arch]["sha256"]
    # CPython's own licence is the interpreter's file, not a second copy here.
    assert "LICENSE.cpython.txt" not in pinned
    notes = "\n".join(build_tarball.python_source_notes(pin, "c" * 40))
    for part in ("Berkeley DB 6.0.19", "db-6.0.19.tar.gz", "Python-3.13.18.tar.xz",
                 f"python-build-standalone/tree/{pin[1]}", "https://github.com/adjad/Harbor/tree/" + "c" * 40):
        assert part in notes
    assert build_tarball.python_source_notes(("3.99.0", "20990101"), "c" * 40) == []


def test_another_python_in_the_lock_stops_the_build_until_its_licences_are_taken(inputs, tmp_path):
    doc = json.loads(json.dumps(inputs["doc"]).replace("3.13.18", "3.13.19").replace("20261201", "20270101"))
    assert (doc["python"]["version"], doc["python"]["release"]) == ("3.13.19", "20270101")
    with pytest.raises(build_tarball.BuildError) as stopped:
        _build(inputs, tmp_path / "other-python", lock=shell_lock.validate(doc))
    message = str(stopped.value)
    assert "holds the licences of Python 3.13.18 build 20261201" in message
    assert "pins Python 3.13.19 build 20270101" in message and "pgo+lto-full" in message


def _imports_dbm(source: str) -> bool:
    """`import dbm`, `from dbm import ...`, `import os, dbm`, or a module named in a call to
    __import__ or import_module. `shelve` counts: it opens its files through `dbm`."""
    import ast

    def named(module: str | None) -> bool:
        return (module or "").split(".")[0] in ("dbm", "shelve")

    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import) and any(named(alias.name) for alias in node.names):
            return True
        if isinstance(node, ast.ImportFrom) and node.level == 0 and named(node.module):
            return True
        if isinstance(node, ast.Call) and node.args:
            called = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
            first = node.args[0]
            if (called in ("__import__", "import_module") and isinstance(first, ast.Constant)
                    and isinstance(first.value, str) and named(first.value)):
                return True
    return False


def test_harbor_does_not_import_the_module_that_uses_berkeley_db():
    """The package's notices say so."""
    for source in ("import dbm", "import os, dbm.gnu", "from dbm import ndbm", "import shelve as s",
                   "import importlib\nimportlib.import_module('dbm')", "__import__('shelve')",
                   "def f():\n    from dbm.sqlite3 import open"):
        assert _imports_dbm(source), source
    for source in ("import os", "from . import dbm", "text = 'import dbm'", "import dbmx", "import_module(name)"):
        assert not _imports_dbm(source), source
    found = [str(path.relative_to(ROOT)) for folder in ("service", "linux")
             for path in sorted((ROOT / folder).rglob("*.py"))
             if _imports_dbm(path.read_text(encoding="utf-8", errors="replace"))]
    assert found == []


@pytest.fixture
def checkout(tmp_path):
    repo = tmp_path / "checkout"
    for name in ("linux/harbor_shell/a.py", "service/main.py", "build-support/toolchain.json", "LICENSE", "docs/x.md"):
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text("x\n")
    (repo / ".gitignore").write_text("*.png\n__pycache__/\n")
    return repo, lambda: _commit(repo)


def _commit(repo):
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-qm", "x"], check=True)
    return subprocess.run([*git, "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()


def test_only_what_the_named_commit_holds_is_packaged(checkout):
    repo, commit = checkout
    head = commit()
    build_tarball.check_checkout(repo, head)
    (repo / "linux/harbor_shell/__pycache__").mkdir()
    (repo / "linux/harbor_shell/__pycache__/a.pyc").write_bytes(b"x")
    (repo / "docs/x.md").write_text("not shipped\n")
    build_tarball.check_checkout(repo, head)
    with pytest.raises(build_tarball.BuildError, match="not the commit checked out"):
        build_tarball.check_checkout(repo, "a" * 40)
    for name, text in (("linux/harbor_shell/new.py", "x"), ("linux/harbor_shell/ignored.png", "x"), ("service/main.py", "y")):
        before = (repo / name).read_text() if (repo / name).exists() else None
        (repo / name).write_text(text)
        with pytest.raises(build_tarball.BuildError, match=name):
            build_tarball.check_checkout(repo, head)
        (repo / name).unlink() if before is None else (repo / name).write_text(before)
    (repo / "service/main.py").unlink()
    with pytest.raises(build_tarball.BuildError, match="service/main.py"):
        build_tarball.check_checkout(repo, head)


@pytest.mark.parametrize("name", ["service/.env", "linux/harbor_shell/.notes/a.py"])
def test_a_tracked_file_with_a_hidden_name_stops_the_build(checkout, name):
    repo, commit = checkout
    (repo / name).parent.mkdir(exist_ok=True)
    (repo / name).write_text("x")
    with pytest.raises(build_tarball.BuildError, match="begins with a dot"):
        build_tarball.check_checkout(repo, commit())


def test_build_is_reproducible(inputs, tmp_path):
    _, first = _build(inputs, tmp_path / "one")
    _, second = _build(inputs, tmp_path / "two")
    assert first == second


def test_archive_checksum_mismatch_stops_the_build(inputs, tmp_path):
    doc = copy.deepcopy(inputs["doc"])
    doc["engine"]["assets"]["x86_64"]["sha256"] = "1" * 64
    with pytest.raises(build_tarball.BuildError, match="SHA-256"):
        _build(inputs, tmp_path / "dist", lock=shell_lock.validate(doc))
    doc = copy.deepcopy(inputs["doc"])
    doc["python"]["assets"]["x86_64"]["size"] += 1
    with pytest.raises(build_tarball.BuildError, match="bytes"):
        _build(inputs, tmp_path / "dist", lock=shell_lock.validate(doc))
    assert not (tmp_path / "dist" / "harbor-linux-9.8.7-x86_64.tar.xz").exists()


def test_archive_with_an_unexpected_root_or_an_escaping_link_is_refused(inputs, tmp_path):
    wrong = _tar(tmp_path / "wrong.tar.gz", [("other/llama-server", b"x", 0o755)])
    with pytest.raises(build_tarball.BuildError, match="expected everything under"):
        build_tarball.unpack_single_root(wrong, tmp_path / "engine", "llama-b12977")
    escaping = _tar(tmp_path / "escape.tar.gz", [("llama-b12977/llama-server", b"x", 0o755),
                                                 ("llama-b12977/evil", None, "../../outside")])
    with pytest.raises(tarfile.TarError):
        build_tarball.unpack_single_root(escaping, tmp_path / "engine2", "llama-b12977")


def test_sources_refuse_databases_bytecode_and_symlinks(inputs, tmp_path):
    repo = inputs["repo"]
    (repo / "service" / "state.db").write_text("x")
    with pytest.raises(build_tarball.BuildError, match="databases"):
        build_tarball.copy_sources(repo, ["service/state.db"], tmp_path / "a")
    (repo / "service" / "link.py").symlink_to(repo / "service" / "main.py")
    with pytest.raises(build_tarball.BuildError, match="regular file"):
        build_tarball.copy_sources(repo, ["service/link.py"], tmp_path / "b")
    with pytest.raises(build_tarball.BuildError, match="refusing source path"):
        build_tarball.copy_sources(repo, ["LICENSE"], tmp_path / "c")


def test_cross_install_pins_platform_and_hashes(inputs, tmp_path, monkeypatch):
    commands = []
    monkeypatch.setattr(build_tarball.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(build_tarball.subprocess, "run", lambda command, **kw: commands.append((command, kw)))
    target = tmp_path / "site"
    (target / "bin").mkdir(parents=True)
    build_tarball.install_wheels(python_dir=tmp_path / "python", arch="aarch64",
                                 requirements=inputs["requirements"], target=target, wheel_dir=None)
    (command, kw), = commands
    assert command[:3] == [sys.executable, "-m", "pip"]
    for flag in ("--require-hashes", "--only-binary=:all:", "--no-compile"):
        assert flag in command
    assert command[command.index("--target") + 1] == str(target)
    assert command[command.index("--python-version") + 1] == "3.13"
    assert "manylinux_2_28_aarch64" in command and "manylinux2014_aarch64" in command
    assert not any("x86_64" in part for part in command)
    assert kw["env"]["PIP_CONFIG_FILE"] == os.devnull
    assert not (target / "bin").exists()


def test_native_install_writes_no_bytecode_into_the_package(inputs, tmp_path, monkeypatch):
    commands = []
    target = tmp_path / "site"
    target.mkdir()

    def run(command, **kw):
        # Stand-ins for pip and the smoke import that leave bytecode behind anyway.
        commands.append((command, kw))
        cache = target / ("pkg" if len(commands) == 1 else "fastapi") / "__pycache__"
        cache.mkdir(parents=True, exist_ok=True)
        (cache / "x.cpython-313.pyc").write_bytes(b"")

    monkeypatch.setattr(build_tarball.platform, "system", lambda: "Linux")
    monkeypatch.setattr(build_tarball, "host_arch", lambda: "x86_64")
    monkeypatch.setattr(build_tarball.subprocess, "run", run)
    python = tmp_path / "python"
    build_tarball.install_wheels(python_dir=python, arch="x86_64", requirements=inputs["requirements"],
                                 target=target, wheel_dir=None)
    (pip, pip_kw), (smoke, smoke_kw) = commands
    assert pip[:5] == [str(python / "bin" / "python3"), "-I", "-B", "-m", "pip"]
    assert smoke[:4] == [str(python / "bin" / "python3"), "-I", "-B", "-c"] and "import fastapi" in smoke[4]
    # -B is what stops bytecode under -I; the variable only covers a child without -I.
    assert pip_kw["env"]["PYTHONDONTWRITEBYTECODE"] == "1"
    assert smoke_kw["env"]["PYTHONDONTWRITEBYTECODE"] == "1"
    assert not list(target.rglob("__pycache__")) and not list(target.rglob("*.pyc"))


def _shell_tools_refusal(scratch: Path) -> str | None:
    """Why this process cannot run the small tools the packaged scripts call, or None.
    The macOS Simulation QA sandbox refuses to execute them; the tests that run those
    scripts skip there and run for real on Linux."""
    harmless = (("readlink", "/"), ("dirname", "/"), ("rm", "-f", str(scratch / "absent")), ("env",))
    for tool, *arguments in harmless:
        path = shutil.which(tool)
        if path is None:
            return f"needs {tool} (not found, or hidden by this sandbox)"
        try:
            subprocess.run([path, *arguments], capture_output=True, timeout=30)
        except (OSError, subprocess.SubprocessError):
            return f"needs to run {tool} (refused by this sandbox)"
    return None


def test_shell_tools_probe_reports_a_refused_tool(tmp_path, monkeypatch):
    def refuse(*args, **kwargs):
        raise PermissionError("denied")
    # The Simulation QA sandbox hides the tools as well, so the lookup is faked too.
    monkeypatch.setattr(shutil, "which", lambda tool: "/usr/bin/" + tool)
    monkeypatch.setattr(subprocess, "run", refuse)
    assert "refused" in _shell_tools_refusal(tmp_path)
    monkeypatch.setattr(shutil, "which", lambda tool: None)
    assert _shell_tools_refusal(tmp_path) == "needs readlink (not found, or hidden by this sandbox)"


def test_packaged_command_runs_from_a_path_with_spaces(inputs, tmp_path):
    reason = _shell_tools_refusal(tmp_path)
    if reason:
        pytest.skip(reason)
    tarball, _ = _build(inputs, tmp_path / "dist")
    place = tmp_path / "My Apps"
    place.mkdir()
    with tarfile.open(tarball) as tar:
        tar.extractall(place, filter="data")
    command = place / "harbor-linux-9.8.7-x86_64" / "bin" / "harbor"
    env = {key: value for key, value in os.environ.items() if not key.startswith("PYTHON")}
    result = subprocess.run([str(command), "version"], capture_output=True, text=True, env=env, timeout=60)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "9.8.7"


def test_packaged_command_ignores_the_working_directory(inputs, tmp_path):
    reason = _shell_tools_refusal(tmp_path)
    if reason:
        pytest.skip(reason)
    tarball, _ = _build(inputs, tmp_path / "dist")
    with tarfile.open(tarball) as tar:
        tar.extractall(tmp_path / "unpacked", filter="data")
    command = tmp_path / "unpacked" / "harbor-linux-9.8.7-x86_64" / "bin" / "harbor"
    hostile = tmp_path / "hostile"
    (hostile / "harbor_shell").mkdir(parents=True)
    (hostile / "json.py").write_text("raise RuntimeError('picked up the working directory')\n")
    (hostile / "harbor_shell" / "__init__.py").write_text("raise RuntimeError('shadowed')\n")
    env = {key: value for key, value in os.environ.items() if not key.startswith("PYTHON")}
    result = subprocess.run([str(command), "version"], capture_output=True, text=True, env=env,
                            timeout=60, cwd=hostile)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "9.8.7"


# -- the per-user installer --------------------------------------------------------------------

APP = "com.harbor.assistant"


def _fake_package(parent: Path, name: str = "harbor-linux-2.0-x86_64", commit: str = "b" * 40) -> Path:
    package = parent / name
    version = name.split("-")[2]
    (package / "lib" / "harbor" / "shell" / "harbor_shell").mkdir(parents=True)
    (package / "lib" / "harbor" / "build-info.json").write_text(
        json.dumps({"arch": "x86_64", "commit": commit, "version": version}, indent=2))
    (package / "bin").mkdir()
    (package / "bin" / "harbor").write_text("#!/bin/sh\necho \"ran $*\"\n")
    (package / "bin" / "harbor").chmod(0o755)
    build_tarball.copy_desktop_files(package / "share", version, BUILD_TIME)
    shutil.copy(ROOT / "linux" / "packaging" / "install.sh", package / "install.sh")
    return package


class _Home:
    def __init__(self, folder: Path):
        self.path = folder / "home"
        (self.path / ".local" / "bin").mkdir(parents=True)
        self.data = self.path / ".local" / "share"
        self.link = self.path / ".local" / "bin" / "harbor"
        self.current = self.data / "harbor" / "current"
        self.desktop = self.data / "applications" / f"{APP}.desktop"
        # The installer asks for Linux; these tests also run on a Mac.
        tools = folder / "tools"
        tools.mkdir()
        (tools / "uname").write_text('#!/bin/sh\n[ "$1" = -s ] && echo Linux || echo ${FAKE_MACHINE:-x86_64}\n')
        (tools / "uname").chmod(0o755)
        # What a desktop's update-desktop-database does: it writes the cache into the folder it is
        # given. Here on every machine, so a computer's own copy never decides what a test sees.
        (tools / "update-desktop-database").write_text(
            '#!/bin/sh\nfor folder; do :; done\n[ -z "${MENU_LOG:-}" ] || echo "$folder" >> "$MENU_LOG"\n'
            'printf \'[MIME Cache]\\n\' > "$folder/mimeinfo.cache"\n')
        (tools / "update-desktop-database").chmod(0o755)
        if shutil.which("flock") is None:       # a Mac has none; the same lock on the same open folder
            (tools / "flock").write_text(f"""#!{sys.executable}
import fcntl, sys, time
end = time.time() + float(sys.argv[2])
while True:
    try:
        sys.exit(fcntl.flock(int(sys.argv[3]), fcntl.LOCK_EX | fcntl.LOCK_NB))
    except BlockingIOError:
        if time.time() > end:
            sys.exit(1)
        time.sleep(0.02)
""")
            (tools / "flock").chmod(0o755)
        self.env = {"PATH": f"{tools}{os.pathsep}{os.environ.get('PATH', '/usr/bin:/bin')}",
                    "HOME": str(self.path)}

    def run(self, package: Path, *args: str, umask: str = "0002", **env: str) -> subprocess.CompletedProcess:
        # Under a desktop login's umask, 0002 on Ubuntu, unless a test asks for another.
        return subprocess.run(["sh", "-c", f'umask {umask} && exec sh "$0" "$@"', str(package / "install.sh"), *args],
                              capture_output=True, text=True, env={**self.env, **env}, timeout=60)

    def versions(self) -> list[str]:
        folder = self.data / "harbor" / "versions"
        return sorted(os.listdir(folder)) if folder.is_dir() else []

    def left(self) -> list[str]:
        return sorted(str(p.relative_to(self.path)) for p in self.path.rglob("*") if not p.is_dir() or p.is_symlink())


@pytest.fixture
def home(tmp_path):
    reason = _shell_tools_refusal(tmp_path)
    if reason:
        pytest.skip(reason)
    return _Home(tmp_path)


def test_install_copies_harbor_and_the_unpacked_folder_can_go(home, tmp_path):
    package = _fake_package(tmp_path / "My Downloads")
    result = home.run(package)
    assert result.returncode == 0, result.stderr
    shutil.rmtree(package)
    assert home.versions() == ["2.0-bbbbbbbb"]
    assert subprocess.run([home.link, "hello"], capture_output=True, text=True).stdout == "ran hello\n"
    assert f'Exec="{home.current}/bin/harbor" window' in home.desktop.read_text()
    assert (home.data / "icons" / "hicolor" / "48x48" / "apps" / f"{APP}.png").is_file()
    # It ends with what this computer still needs.
    assert "ran doctor --brief" in result.stdout


@pytest.mark.parametrize("umask", ["0002", "0022", "0077"])
def test_harbors_folder_is_closed_to_other_accounts_whatever_the_umask(home, tmp_path, umask):
    store = home.data / "harbor"
    bin_mode = stat.S_IMODE(home.link.parent.stat().st_mode)
    assert home.run(_fake_package(tmp_path), umask=umask).returncode == 0
    assert stat.S_IMODE(store.stat().st_mode) == 0o700
    assert stat.S_IMODE(home.link.parent.stat().st_mode) == bin_mode, "~/.local/bin is shared and keeps its mode"


def test_a_linked_folder_is_left_as_it_is_and_said_so(home, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir(mode=0o755)
    home.data.mkdir(parents=True, exist_ok=True)
    (home.data / "harbor").symlink_to(elsewhere)
    result = home.run(_fake_package(tmp_path))
    assert result.returncode == 0, result.stderr
    assert "is a link, so its access is left as it is" in result.stderr
    assert stat.S_IMODE(elsewhere.stat().st_mode) == 0o755


def test_an_update_closes_a_folder_an_older_install_left_open(home, tmp_path):
    store = home.data / "harbor"
    store.mkdir(parents=True)
    store.chmod(0o775)
    assert home.run(_fake_package(tmp_path)).returncode == 0
    assert stat.S_IMODE(store.stat().st_mode) == 0o700


def test_an_update_keeps_one_version_to_go_back_to(home, tmp_path):
    for index, version in enumerate(("1.0", "2.0", "3.0")):
        package = _fake_package(tmp_path / version, f"harbor-linux-{version}-x86_64", "abc"[index] * 40)
        assert home.run(package).returncode == 0
    assert home.versions() == ["2.0-bbbbbbbb", "3.0-cccccccc"]
    assert os.readlink(home.current) == "versions/3.0-cccccccc"


def test_installs_and_removals_at_the_same_time_take_turns(home, tmp_path):
    """Without the lock, two versions at once could each remove what the other had just put in use."""
    packages = [_fake_package(tmp_path / str(n), f"harbor-linux-{n}.0-x86_64", "abc"[n] * 40) for n in range(3)]

    def together(*runs) -> None:
        started = [subprocess.Popen(["sh", str(package / "install.sh"), *args], env=home.env, text=True,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE) for package, *args in runs]
        for one in started:
            _, said = one.communicate(timeout=120)
            assert one.returncode == 0, said

    for _ in range(8):
        together(*((package,) for package in packages))
        assert subprocess.run([home.link, "x"], capture_output=True, text=True).stdout == "ran x\n"
        assert len(home.versions()) == 2 and home.current.resolve().name in home.versions()
    for _ in range(4):
        together((packages[0],), (packages[1], "--uninstall"))
        assert home.link.exists() == home.desktop.exists() == bool(home.versions()) == home.current.is_symlink()
    assert home.run(packages[0], "--uninstall").returncode == 0
    assert home.left() == []


@pytest.mark.parametrize("args", [(), ("--uninstall",)])
def test_an_install_that_cannot_have_its_turn_changes_nothing(home, tmp_path, args):
    package = _fake_package(tmp_path)
    assert home.run(package).returncode == 0
    before = home.left()
    flock = Path(home.env["PATH"].split(os.pathsep)[0]) / "flock"
    flock.write_text("#!/bin/sh\nexit 1\n")
    flock.chmod(0o755)
    result = home.run(package, *args)
    assert result.returncode == 1 and "still running" in result.stderr
    assert home.left() == before
    flock.write_text("#!/bin/sh\nexit 71\n")       # a network folder that has no locks
    result = home.run(package, *args)
    assert result.returncode == 0 and "Could not lock" in result.stderr


def test_installing_the_same_version_twice_keeps_the_one_before_it(home, tmp_path):
    old = _fake_package(tmp_path / "1", "harbor-linux-1.0-x86_64", "a" * 40)
    new = _fake_package(tmp_path / "2", "harbor-linux-2.0-x86_64", "b" * 40)
    for package in (old, new, new, new):
        assert home.run(package).returncode == 0
    assert home.versions() == ["1.0-aaaaaaaa", "2.0-bbbbbbbb"]


def test_a_reinstall_that_cannot_finish_leaves_the_version_that_was_there(home, tmp_path):
    package = _fake_package(tmp_path / "new")
    assert home.run(package).returncode == 0
    tools = Path(home.env["PATH"].split(os.pathsep)[0])
    (tools / "mv").write_text('#!/bin/sh\ncase "$*" in *.partial-*) echo "disk full" >&2; exit 1 ;; esac\nexec /bin/mv "$@"\n')
    (tools / "mv").chmod(0o755)
    result = home.run(package)
    assert result.returncode == 1 and "the one before is back" in result.stderr
    assert home.versions() == ["2.0-bbbbbbbb"]
    assert subprocess.run([home.link, "x"], capture_output=True, text=True).stdout == "ran x\n"


def test_what_a_killed_install_left_is_put_back_or_cleared(home, tmp_path):
    """A process number above any a system gives out, so none of these installs is still running."""
    old = _fake_package(tmp_path / "1", "harbor-linux-1.0-x86_64", "a" * 40)
    new = _fake_package(tmp_path / "2", "harbor-linux-2.0-x86_64", "b" * 40)
    assert home.run(old).returncode == 0
    versions = home.data / "harbor" / "versions"

    def killed() -> None:
        (versions / "1.0-aaaaaaaa").rename(versions / ".replaced-99999999")
        (versions / ".partial-99999999").mkdir()

    killed()
    assert home.run(new).returncode == 0
    assert home.versions() == ["1.0-aaaaaaaa", "2.0-bbbbbbbb"]
    killed()
    running = versions / f".partial-{os.getpid()}"
    running.mkdir()
    assert home.run(new, "--uninstall").returncode == 0
    assert home.versions() == [running.name]        # another install, still at work


def test_installing_the_same_version_again_repairs_it(home, tmp_path):
    package = _fake_package(tmp_path)
    assert home.run(package).returncode == 0
    (home.current / "bin" / "harbor").write_text("broken")
    assert home.run(package).returncode == 0
    assert home.versions() == ["2.0-bbbbbbbb"]
    assert "ran" in subprocess.run([home.link], capture_output=True, text=True).stdout
    # From inside the installed copy: the links are refreshed and the copy stays.
    home.link.unlink()
    assert home.run(home.current.resolve()).returncode == 0
    assert home.link.exists() and home.versions() == ["2.0-bbbbbbbb"]


def test_uninstall_removes_everything_but_the_persons_data(home, tmp_path):
    package = _fake_package(tmp_path)
    (home.path / ".moe").mkdir()
    (home.path / ".moe" / "kept.db").write_text("data")
    (home.path / ".moe.harbor-lock").write_text("")      # One Harbor per data folder; kept too.
    other = home.data / "icons" / "hicolor" / "48x48" / "apps" / "other.png"
    other.parent.mkdir(parents=True)
    other.write_text("someone else's")
    assert home.run(package).returncode == 0
    assert f'Exec="{home.current}/bin/harbor" window --hidden' in (
        home.data / "dbus-1" / "services" / f"{APP}.service").read_text()
    # What the card itself writes when somebody turns on starting at login.
    from harbor_shell.card import autostart
    assert autostart.set_enabled(True, {**home.env, "PATH": str(home.link.parent), "XDG_CURRENT_DESKTOP": "GNOME"}) == ""
    assert (home.path / ".config" / "autostart" / f"{APP}.desktop").is_file()
    result = home.run(package, "--uninstall")
    assert result.returncode == 0, result.stderr
    assert home.left() == [".local/share/icons/hicolor/48x48/apps/other.png", ".moe.harbor-lock", ".moe/kept.db"]


def test_uninstall_takes_away_the_menu_cache_the_install_made(home, tmp_path):
    package = _fake_package(tmp_path)
    cache = home.data / "applications" / "mimeinfo.cache"
    assert home.run(package).returncode == 0 and cache.is_file()
    assert home.run(package).returncode == 0, "an update keeps the record"
    log = tmp_path / "menu.log"
    assert home.run(package, "--uninstall", MENU_LOG=str(log)).returncode == 0
    assert not cache.exists() and not log.exists()
    assert home.left() == []


def test_uninstall_keeps_a_menu_cache_that_was_there_and_makes_it_again(home, tmp_path):
    package = _fake_package(tmp_path)
    cache = home.data / "applications" / "mimeinfo.cache"
    cache.parent.mkdir(parents=True)
    cache.write_text("the desktop's own\n")
    assert home.run(package).returncode == 0
    log = tmp_path / "menu.log"
    assert home.run(package, "--uninstall", MENU_LOG=str(log)).returncode == 0
    assert cache.is_file() and log.read_text() == f"{cache.parent}\n"
    assert home.left() == [".local/share/applications/mimeinfo.cache"]


@pytest.mark.parametrize("where", ["other.desktop", "wine/Programs/notepad.desktop"])
def test_uninstall_makes_the_cache_again_when_another_entry_came_since(home, tmp_path, where):
    package = _fake_package(tmp_path)
    assert home.run(package).returncode == 0
    applications = home.data / "applications"
    other = applications / where
    other.parent.mkdir(parents=True, exist_ok=True)
    other.write_text("[Desktop Entry]\nName=Other\n")
    log = tmp_path / "menu.log"
    assert home.run(package, "--uninstall", MENU_LOG=str(log)).returncode == 0
    assert (applications / "mimeinfo.cache").is_file() and log.read_text() == f"{applications}\n"
    assert home.left() == [".local/share/applications/mimeinfo.cache", f".local/share/applications/{where}"]


def test_uninstall_with_nothing_installed_makes_no_cache(home, tmp_path):
    log = tmp_path / "menu.log"
    (home.data / "applications").mkdir(parents=True)
    assert home.run(_fake_package(tmp_path), "--uninstall", MENU_LOG=str(log)).returncode == 0
    assert not log.exists() and home.left() == []


def _login_entry(home, command: str) -> Path:
    entry = home.path / ".config" / "autostart" / f"{APP}.desktop"
    entry.parent.mkdir(parents=True, exist_ok=True)
    entry.write_text(f'[Desktop Entry]\nTryExec={command}\nExec="{command}" window --hidden\nX-Harbor-Linux=true\n')
    return entry


@pytest.mark.parametrize("installed", [True, False])
def test_uninstall_leaves_the_login_entry_of_a_harbor_installed_for_everyone(home, tmp_path, installed):
    package = _fake_package(tmp_path)
    if installed:
        assert home.run(package).returncode == 0
    entry = _login_entry(home, "/usr/bin/harbor")
    assert home.run(package, "--uninstall").returncode == 0
    assert entry.is_file()


@pytest.mark.parametrize("command", ["link", "current", "bare", "link already gone"])
def test_uninstall_removes_the_login_entry_that_starts_this_install(home, tmp_path, command):
    package = _fake_package(tmp_path)
    assert home.run(package).returncode == 0
    entry = _login_entry(home, {"current": f"{home.current}/bin/harbor", "bare": "harbor"}.get(command, str(home.link)))
    if command == "link already gone":
        home.link.unlink()
    assert home.run(package, "--uninstall").returncode == 0
    assert not entry.exists()


def test_uninstall_leaves_the_login_entry_of_another_program_at_the_same_command(home, tmp_path):
    home.link.symlink_to(tmp_path / "gone" / "bin" / "harbor")
    entry = _login_entry(home, str(home.link))
    assert home.run(_fake_package(tmp_path), "--uninstall").returncode == 0
    assert entry.is_file()


def test_uninstall_says_what_stays_and_how_to_remove_it(home, tmp_path):
    package = _fake_package(tmp_path)
    assert home.run(package).returncode == 0
    assert "extension" not in home.run(package, "--uninstall").stdout
    # A copy where the shell does not put it, under another data folder, is named, not deleted.
    other = tmp_path / "other-data"
    assert home.run(package, XDG_DATA_HOME=str(other)).returncode == 0
    (other / "gnome-shell" / "extensions" / gnome.UUID).mkdir(parents=True)
    (home.path / ".config" / "harbor").mkdir(parents=True)
    said = home.run(package, "--uninstall", XDG_DATA_HOME=str(other)).stdout
    assert f"gnome-extensions uninstall {gnome.UUID}" in said
    assert (other / "gnome-shell" / "extensions" / gnome.UUID).is_dir()
    assert f"  {home.path}/.moe\n" in said and f"  {home.path}/.config/harbor\n" in said
    assert f"  {home.path}/.moe.harbor-lock (empty;" in said


def _extension_copy(home) -> Path:
    copy = home.data / "gnome-shell" / "extensions" / gnome.UUID
    copy.mkdir(parents=True)
    (copy / "metadata.json").write_text(json.dumps({"uuid": gnome.UUID}))
    return copy


def _with_gnome_module(package: Path, text: "str | None" = None) -> Path:
    surface = package / "lib" / "harbor" / "shell" / "harbor_shell" / "surface"
    surface.mkdir(parents=True)
    (surface.parent / "__init__.py").write_text("")
    (surface / "__init__.py").write_text("")
    if text is None:
        shutil.copy(ROOT / "linux" / "harbor_shell" / "surface" / "gnome.py", surface / "gnome.py")
    else:
        (surface / "gnome.py").write_text(text)
    return package


def test_uninstall_has_the_shell_remove_the_gnome_extension(home, tmp_path):
    package = _with_gnome_module(_fake_package(tmp_path))
    assert home.run(package).returncode == 0
    copy = _extension_copy(home)
    result = home.run(package, "--uninstall")
    assert result.returncode == 0, result.stderr
    assert not copy.exists()
    assert "Removed Harbor's GNOME extension" in result.stdout
    assert "gnome-extensions uninstall" not in result.stdout
    assert (home.data / "gnome-shell" / "extensions").is_dir(), "other extensions' folder stays"


def test_uninstall_removes_the_gnome_extension_itself_where_the_shell_cannot(home, tmp_path):
    package = _fake_package(tmp_path)       # its shell has no GNOME module to ask
    assert home.run(package).returncode == 0
    copy = _extension_copy(home)
    neighbour = copy.parent / "other@example.com"
    neighbour.mkdir()
    result = home.run(package, "--uninstall")
    assert result.returncode == 0, result.stderr
    assert not copy.exists() and neighbour.is_dir()
    assert f"Removed {copy}" in result.stdout


def test_uninstall_takes_a_linked_extension_away_but_not_what_it_points_at(home, tmp_path):
    package = _fake_package(tmp_path)
    assert home.run(package).returncode == 0
    mine = tmp_path / "my-own-checkout"
    mine.mkdir()
    (mine / "metadata.json").write_text("{}")
    copy = home.data / "gnome-shell" / "extensions" / gnome.UUID
    copy.parent.mkdir(parents=True)
    copy.symlink_to(mine)
    assert home.run(package, "--uninstall").returncode == 0
    assert not copy.is_symlink() and (mine / "metadata.json").is_file()


def test_uninstall_passes_on_what_the_shell_says_when_it_cannot_remove_the_extension(home, tmp_path):
    package = _with_gnome_module(_fake_package(tmp_path),
                                 'import sys\nsys.exit("Harbor could not delete its GNOME extension.")\n')
    assert home.run(package).returncode == 0
    copy = _extension_copy(home)
    result = home.run(package, "--uninstall")
    assert result.returncode == 0
    assert "Harbor could not delete its GNOME extension." in result.stderr
    assert copy.is_dir(), "the installer does not force what the shell refused"
    assert home.versions() == []


def test_root_is_refused_for_installing_and_for_removing(home, tmp_path):
    package = _fake_package(tmp_path)
    assert home.run(package).returncode == 0
    before = home.left()
    tool = tmp_path / "tools" / "id"
    tool.write_text("#!/bin/sh\necho 0\n")
    tool.chmod(0o755)
    for args in ((), ("--uninstall",)):
        result = home.run(package, *args)
        assert result.returncode == 1 and "not as root" in result.stderr
    assert home.left() == before


@pytest.mark.parametrize("machine", ["aarch64"])
def test_install_refuses_the_other_processors_build(home, tmp_path, machine):
    result = home.run(_fake_package(tmp_path), FAKE_MACHINE=machine)
    assert result.returncode == 1 and "this is the x86_64 build, and this computer is aarch64" in result.stderr
    assert home.left() == []


def _stranger(folder: Path) -> Path:
    (folder / "bin").mkdir(parents=True)
    (folder / "bin" / "harbor").write_text("#!/bin/sh\n")
    return folder / "bin" / "harbor"


@pytest.mark.parametrize("target", ["elsewhere", "gone/elsewhere", "gone/my-harbor-linux-tool"])
def test_another_programs_command_is_never_replaced_or_removed(home, tmp_path, target):
    """Present or dangling, and even where a folder's name only contains harbor-linux-."""
    package = _fake_package(tmp_path)
    stray = tmp_path / target / "bin" / "harbor"
    if not target.startswith("gone"):
        _stranger(tmp_path / target)
    home.link.symlink_to(stray)
    result = home.run(package)
    assert result.returncode == 1
    assert str(home.link) in result.stderr and str(stray) in result.stderr and "not a Harbor package" in result.stderr
    assert home.versions() == [] and not home.desktop.exists()
    assert home.run(package, "--uninstall").returncode == 0
    assert os.readlink(home.link) == str(stray)


def test_another_programs_menu_entry_is_never_replaced(home, tmp_path):
    package = _fake_package(tmp_path)
    home.desktop.parent.mkdir(parents=True)
    foreign = "[Desktop Entry]\nName=Harbor Charts\nExec=/opt/charts/run\n"
    home.desktop.write_text(foreign)
    result = home.run(package)
    assert result.returncode == 1 and str(home.desktop) in result.stderr
    assert home.desktop.read_text() == foreign
    assert not home.link.is_symlink() and home.versions() == []


@pytest.mark.parametrize("deleted", [False, True])
def test_an_older_in_place_install_is_taken_over(home, tmp_path, deleted):
    """0.2.2 and earlier linked into the unpacked folder and named the menu entry harbor.desktop."""
    old = _fake_package(tmp_path / "old", "harbor-linux-0.2.2-x86_64", "a" * 40)
    home.link.symlink_to(old / "bin" / "harbor")
    before = home.data / "applications" / "harbor.desktop"
    before.parent.mkdir(parents=True)
    before.write_text("[Desktop Entry]\nExec=/old/bin/harbor\nX-Harbor-Linux=true\n")
    if deleted:
        shutil.rmtree(old)
    result = home.run(_fake_package(tmp_path / "new"))
    assert result.returncode == 0, result.stderr
    assert home.link.resolve().is_relative_to(home.data.resolve())
    assert not before.exists() and home.desktop.is_file()
    assert deleted or old.is_dir()          # the person's own folder is theirs to delete


def test_install_refuses_a_version_name_that_is_a_path(home, tmp_path):
    package = _fake_package(tmp_path)
    info = package / "lib" / "harbor" / "build-info.json"
    info.write_text(info.read_text().replace('"2.0"', '"../../x"'))
    assert home.run(package).returncode == 1
    assert home.left() == []


def test_repo_version_comes_from_the_toolchain():
    assert build_tarball.repo_version() == json.loads((ROOT / "build-support" / "toolchain.json").read_text())["version"]


# -- the smoke job's answer checks -------------------------------------------------------------

_FALLBACK_LOAD = r"""printf '%s\n' "$HARBOR_FALLBACK_PHRASES" | sed '/^[[:space:]]*$/d' > "$phrases" """.strip()
_FALLBACK_CHECK = 'if grep -iF -f "$phrases" "$answer"; then'
_TIMING_CHECK = """if ! grep -hF 'eval time =' "$HARBOR_HOME/logs/engine.log"; then"""
_TOOL_TRACE = "[Using calculate"
_TOOL_TRACE_CHECK = f"""if grep -qF '{_TOOL_TRACE}' "$answer.err"; then used=1; else used=0; fi"""


def _smoke_job() -> dict:
    import yaml
    return yaml.safe_load((ROOT / ".github" / "workflows" / "linux-build.yml").read_text())["jobs"]["linux-smoke"]


def _step_lines(job: dict, name: str) -> list[str]:
    step, = [step for step in job["steps"] if step.get("name") == name]
    return [line.strip() for line in step["run"].splitlines()]


def _fails_after(lines: list[str], check: str) -> None:
    at = lines.index(check)
    block = lines[at + 1:lines.index("fi", at)]
    assert block[-1] == "exit 1" and any(line.startswith("echo ") and ">&2" in line for line in block)


def _shell_matches(phrase_list: str, answer: str) -> bool:
    """What the steps decide: printf and sed keep the non-blank lines of the list, and
    grep -iF matches any of them as a fixed string, case-insensitive, within one line."""
    phrases = [line for line in phrase_list.split("\n") if line.strip()]
    return any(phrase.lower() in line.lower() for phrase in phrases for line in answer.split("\n"))


@pytest.mark.parametrize("name", ["harbor ask", "harbor window self-test"])
def test_smoke_answer_steps_fail_on_the_services_fixed_replies(name):
    lines = _step_lines(_smoke_job(), name)
    answer = [line for line in lines if line.startswith('answer="$RUNNER_TEMP/')]
    assert len(answer) == 1
    assert any(line.endswith('| tee "$answer"') and "bin/harbor" in line for line in lines)
    assert lines.index(_FALLBACK_LOAD) < lines.index(_FALLBACK_CHECK)
    _fails_after(lines, _FALLBACK_CHECK)


def test_smoke_ask_requires_an_engine_generation_timing_line():
    from harbor_shell.launcher import Launcher
    lines = _step_lines(_smoke_job(), "harbor ask")
    assert "|| true" not in _TIMING_CHECK
    _fails_after(lines, _TIMING_CHECK)
    # Only this launch's log: the name the launcher writes, not the whole folder with
    # the log an earlier launch left behind.
    logs = Path("/invented/harbor-home/logs")
    launcher = Launcher.__new__(Launcher)
    launcher.s = type("S", (), {"logs": logs})()
    assert launcher.engine_log == logs / "engine.log"
    assert '"$HARBOR_HOME/logs/engine.log"' in _TIMING_CHECK and "grep -r" not in _TIMING_CHECK


def test_smoke_tool_question_needs_the_calculator_call_and_the_product():
    from harbor_shell import cli
    from harbor_shell.client import TurnState
    from service.tools import registry
    import re
    from harbor_shell import launcher
    job = _smoke_job()
    lines = _step_lines(job, "Tool question")
    # stderr of each attempt is kept apart from the answer, and is what the check reads.
    ask, = [line for line in lines if '> "$answer" 2> "$answer.err"' in line and "bin/harbor" in line]
    # The question names the tool and gives the two numbers whose product is expected.
    question = re.search(r' ask "([^"]+)"', ask).group(1)
    left, right = (int(number) for number in re.findall(r"\d+", question))
    assert "calculate tool" in question and f"expected={left * right}" in lines
    # Temperature 0 for this step only: the other steps run as a person's Harbor does.
    step, = [step for step in job["steps"] if step.get("name") == "Tool question"]
    assert launcher.engine_temperature({"HARBOR_ENGINE_TEMPERATURE": step["env"]["HARBOR_ENGINE_TEMPERATURE"]}) == 0
    assert "HARBOR_ENGINE_TEMPERATURE" not in job.get("env", {})
    assert not any("HARBOR_ENGINE_TEMPERATURE" in str(other.get("env", {})) + str(other.get("run", ""))
                   for other in job["steps"] if other is not step)
    at = lines.index(_TOOL_TRACE_CHECK)
    passes = lines[at + 2]
    assert passes == 'if [ "$status" = 0 ] && [ "$used" = 1 ] && [ "${hits:-0}" -ge 1 ]; then'
    assert lines[lines.index(passes) + 1] == "passed=$attempt"
    # The line the check looks for is the one harbor ask prints when the service reports
    # a call of the calculator, under the name the service registers that tool by.
    import service.tools.conversions  # noqa: F401  (registers the tool)
    assert "calculate" in registry.REGISTRY
    printed = []
    state = TurnState()
    change = state.apply({"type": "tool_call", "name": "calculate"})
    original, cli._err = cli._err, printed.append
    try:
        cli._print_turn_status(state, change, None)
    finally:
        cli._err = original
    assert len(printed) == 1 and _TOOL_TRACE in printed[0]
    other = TurnState()
    other.apply({"type": "tool_call", "name": "web_search"})
    assert _TOOL_TRACE not in f"[{other.status}]"


def test_smoke_phrase_list_matches_every_fixed_reply_and_not_an_answer():
    from service.agent import loop
    from service.linux import wording
    phrase_list = _smoke_job()["env"]["HARBOR_FALLBACK_PHRASES"]
    for reply in (loop._ASK_GUARD_MESSAGE, loop._ASK_NOTHING_MESSAGE, loop._ASK_TOO_LONG_MESSAGE,
                  loop._EMPTY_MESSAGE, loop._TRUNCATED_MESSAGE, loop._STUCK_MESSAGE,
                  wording.about(), loop._ask_too_long_text("m", 8192, True),
                  loop._ask_too_long_text("m", 8192, False),
                  # What Linux says: its engine's window has no setting to raise.
                  loop._ask_too_long_text("m", 8192, True, ""), loop._ask_too_long_text("m", 8192, False, "")):
        assert _shell_matches(phrase_list, reply), reply
        assert _shell_matches(phrase_list, "Sure.\n" + reply.upper() + "\n"), reply
    assert not _shell_matches(phrase_list, "The sky is blue because air scatters blue light more.")
    assert not _shell_matches(phrase_list, "Paris")


# -- the licence texts are read once ----------------------------------------------------------

def test_the_package_gets_the_licence_bytes_that_were_checked(inputs, tmp_path):
    """A licence file that changes on disk after its check does not reach the package: the
    build keeps the bytes it checked."""
    copied = tmp_path / "python-licenses"
    shutil.copytree(build_tarball.PYTHON_LICENSE_SOURCE, copied)
    zlib = (copied / "LICENSE.zlib.txt").read_bytes()

    def swap_then_install(**kwargs):
        (copied / "LICENSE.zlib.txt").write_bytes(b"swapped after the check\n")
        (inputs["llama_licenses"] / "LICENSE-jsonhpp").write_bytes(b"swapped after the check\n")
        _fake_wheels(**kwargs)

    tarball, _ = _build(inputs, tmp_path / "dist", python_licenses=copied, wheel_installer=swap_then_install)
    top = "harbor-linux-9.8.7-x86_64/share/doc/harbor"
    with tarfile.open(tarball) as tar:
        assert tar.extractfile(f"{top}/python-licenses/LICENSE.zlib.txt").read() == zlib
        assert tar.extractfile(f"{top}/llama.cpp/LICENSE-jsonhpp").read() == JSON_LICENSE
        notices = tar.extractfile(f"{top}/THIRD-PARTY-NOTICES.md").read().decode()
    assert JSON_LICENSE.decode().strip() in notices and "swapped after the check" not in notices


def test_an_unrecorded_engine_stops_the_build_before_anything_is_unpacked(inputs, tmp_path, monkeypatch):
    monkeypatch.delitem(build_tarball.LLAMA_VENDORED_LICENSES, "b12977")
    monkeypatch.setattr(build_tarball, "unpack_single_root",
                        lambda *args, **kwargs: pytest.fail("an archive was unpacked"))
    with pytest.raises(build_tarball.BuildError, match="pins b12977"):
        _build(inputs, tmp_path / "dist")


def test_only_a_regular_file_is_read_as_a_licence(tmp_path):
    (tmp_path / "text").write_bytes(b"invented licence\n")
    (tmp_path / "link").symlink_to("text")
    (tmp_path / "folder").mkdir()
    os.mkfifo(tmp_path / "pipe")          # opening it for reading must not wait for a writer
    assert build_tarball._read_regular(tmp_path / "text") == b"invented licence\n"
    for name in ("link", "folder", "pipe", "nothing-here"):
        assert build_tarball._read_regular(tmp_path / name) is None, name


# -- check_python_licences.py: the records against the upstream files -------------------------

LICENCE_PIN = ("3.13.18", "20261201")
FULL_BASE = "https://github.com/astral-sh/python-build-standalone/releases/download/20261201/"
DB_SOURCE = b"invented Berkeley DB source archive\n"
PYTHON_SOURCE = b"invented CPython source archive\n"
DB_URL = "https://sources.example.test/db-9.9.9.tar.gz"
PYTHON_URL = "https://sources.example.test/Python-9.9.9.tar.xz"
BUILD_URL = "https://sources.example.test/build/tree/20261201"


def _python_json(named: dict[str, list[str]]) -> bytes:
    """A PYTHON.json whose modules name these licence files; `named` is {module: [file name]}."""
    extensions = {module: [{"variant": "default", "license_paths": [f"licenses/{name}" for name in names]}]
                  for module, names in named.items()}
    extensions["_invented_plain"] = [{"variant": "default"}]
    return json.dumps({"license_path": "licenses/LICENSE.cpython.txt",
                       "build_info": {"core": {"links": []}, "extensions": extensions}}).encode()


def _full_archive(path: Path, *, named: dict[str, list[str]] | None = None,
                  texts: dict[str, bytes] | None = None) -> Path:
    """A full archive as a plain tar (the tests read it without zstd): the repository's own
    licence texts under python/licenses/, CPython's licence beside them, and a PYTHON.json."""
    pinned = build_tarball.PYTHON_COMPONENT_LICENSES[LICENCE_PIN]
    if texts is None:
        texts = {name: (build_tarball.PYTHON_LICENSE_SOURCE / name).read_bytes() for name in pinned}
    if named is None:
        named = {f"_invented_{index}": [name] for index, name in enumerate(pinned)}
    entries = [("python/PYTHON.json", _python_json(named))]
    entries += [(f"python/licenses/{name}", data) for name, data in texts.items()]
    entries += [("python/licenses/LICENSE.cpython.txt", b"invented CPython licence\n"),
                ("python/install/bin/python3", b"invented interpreter\n")]
    with tarfile.open(path, "w") as tar:
        for name, data in entries:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return path


class _Web:
    """urlopen for the check: {address: bytes, or an exception to raise, or a list of those
    used one per request}. Records every address asked for."""
    def __init__(self, pages: dict):
        self.pages, self.asked = pages, []

    def __call__(self, request, timeout):
        url = request.full_url
        self.asked.append(url)
        page = self.pages[url]
        if isinstance(page, list):
            page = page.pop(0) if len(page) > 1 else page[0]
        if isinstance(page, Exception):
            raise page
        return io.BytesIO(page)


def _plain_tar(path: Path):
    return open(path, "rb")


@pytest.fixture
def licence_records(tmp_path, monkeypatch):
    """The real licence set and lock, with invented full archives and source addresses."""
    served = tmp_path / "served"
    served.mkdir()
    archives, pages = {}, {DB_URL: DB_SOURCE, PYTHON_URL: PYTHON_SOURCE, BUILD_URL: b"<html>invented</html>"}
    for arch in ("x86_64", "aarch64"):
        name = f"cpython-3.13.18+20261201-{arch}-unknown-linux-gnu-pgo+lto-full.tar.zst"
        data = _full_archive(served / name).read_bytes()
        archives[arch] = (name, hashlib.sha256(data).hexdigest())
        pages[FULL_BASE + name.replace("+", "%2B")] = data
    monkeypatch.setitem(build_tarball.PYTHON_LICENSE_ARCHIVES, LICENCE_PIN, archives)
    monkeypatch.setitem(build_tarball.PYTHON_SOURCES, LICENCE_PIN, {
        "berkeley_db": ("9.9.9", DB_URL, hashlib.sha256(DB_SOURCE).hexdigest()),
        "cpython": ("9.9.9", PYTHON_URL, hashlib.sha256(PYTHON_SOURCE).hexdigest()),
        "build": BUILD_URL})
    lock = shell_lock.load(ROOT / "linux" / "engine.lock.json")
    assert (lock.doc["python"]["version"], lock.doc["python"]["release"]) == LICENCE_PIN
    return {"lock": lock, "web": _Web(pages), "archives": archives, "served": served,
            "dir": tmp_path / "archives"}


def _check(records, **overrides) -> tuple[list[str], list[str]]:
    lines: list[str] = []
    values = dict(urlopen=records["web"], opener=_plain_tar, sleep=lambda seconds: None, report=lines.append)
    values.update(overrides)
    return licence_check.check(records["lock"], records["dir"], **values), lines


def test_the_licence_check_passes_when_every_record_holds(licence_records):
    problems, lines = _check(licence_records)
    assert problems == [], lines
    assert sum(line.startswith("ok ") for line in lines) == 1 + 2 * 2 + 3 and not any("FAIL" in line for line in lines)
    assert sorted(licence_records["web"].asked) == sorted(licence_records["web"].pages)
    # CPython's own licence is in the archive and named by no module: reported, not a problem.
    assert sum("named by no module: LICENSE.cpython.txt" in line for line in lines) == 2
    # A second run finds both archives where the first left them and asks only for the sources.
    licence_records["web"].asked.clear()
    problems, lines = _check(licence_records)
    assert problems == [] and sum("was already here" in line for line in lines) == 2
    assert sorted(licence_records["web"].asked) == sorted([BUILD_URL, DB_URL, PYTHON_URL])
    assert not list(licence_records["dir"].glob("*.partial"))


def test_the_licence_check_names_a_changed_text_in_the_repository(licence_records, tmp_path, monkeypatch):
    copied = tmp_path / "python-licenses"
    shutil.copytree(build_tarball.PYTHON_LICENSE_SOURCE, copied)
    with open(copied / "LICENSE.zlib.txt", "ab") as changed:
        changed.write(b"\n")
    monkeypatch.setattr(build_tarball, "PYTHON_LICENSE_SOURCE", copied)
    problems, lines = _check(licence_records)
    assert problems == ["linux/packaging/python-licenses/LICENSE.zlib.txt is missing or changed"]
    assert "FAIL  " + problems[0] in lines and not any("recorded texts" in line for line in lines)
    # The archives and the sources are still checked.
    assert sum(line.startswith("ok ") for line in lines) == 2 * 2 + 3


def test_the_licence_check_names_an_archive_that_is_no_longer_the_recorded_one(licence_records):
    name = licence_records["archives"]["aarch64"][0]
    url = FULL_BASE + name.replace("+", "%2B")
    licence_records["web"].pages[url] += b"\0" * 512
    problems, lines = _check(licence_records)
    assert len(problems) == 1 and url in problems[0] and "PYTHON_LICENSE_ARCHIVES records" in problems[0]
    # Its contents are not read, the other archive and the sources still are.
    assert sum("names exactly the 17 recorded licences" in line for line in lines) == 1
    # What was saved is not taken for the recorded archive next time.
    problems, _ = _check(licence_records)
    assert len(problems) == 1 and url in problems[0]


def test_the_licence_check_compares_what_an_archive_names_and_holds():
    pinned = {"LICENSE.one.txt": ("One (_one)", hashlib.sha256(b"one\n").hexdigest()),
              "LICENSE.two.txt": ("Two (_two)", hashlib.sha256(b"two\n").hexdigest())}
    held = {name: sha256 for name, (_, sha256) in pinned.items()}
    both = json.loads(_python_json({"_one": ["LICENSE.one.txt"], "_two": ["LICENSE.two.txt"],
                                    "_also_two": ["LICENSE.two.txt"]}))
    assert licence_check.named_licences(both) == {"LICENSE.one.txt": {"_one"},
                                                  "LICENSE.two.txt": {"_two", "_also_two"}}
    assert licence_check.archive_problems(both, held, pinned) == []
    more = json.loads(_python_json({"_one": ["LICENSE.one.txt"], "_two": ["LICENSE.two.txt"],
                                    "_three": ["LICENSE.three.txt"]}))
    assert licence_check.archive_problems(more, held, pinned) == [
        "LICENSE.three.txt is named by _three and is not in PYTHON_COMPONENT_LICENSES"]
    fewer = json.loads(_python_json({"_one": ["LICENSE.one.txt"]}))
    assert licence_check.archive_problems(fewer, held, pinned) == [
        "LICENSE.two.txt is in PYTHON_COMPONENT_LICENSES and no module names it"]
    changed = {**held, "LICENSE.one.txt": hashlib.sha256(b"another one\n").hexdigest()}
    assert licence_check.archive_problems(both, changed, pinned) == [
        f"python/licenses/LICENSE.one.txt has SHA-256 {changed['LICENSE.one.txt']}, "
        f"recorded {held['LICENSE.one.txt']}"]
    assert licence_check.archive_problems(both, {"LICENSE.one.txt": held["LICENSE.one.txt"]}, pinned) == [
        "python/licenses/LICENSE.two.txt is not in the archive"]
    # The interpreter core can name a licence too; a path outside licenses/ is not guessed at.
    core = {"build_info": {"core": {"license_paths": ["licenses/LICENSE.one.txt"]},
                           "extensions": {"_two": [{"license_paths": ["licenses/LICENSE.two.txt"]}]}}}
    assert licence_check.named_licences(core) == {"LICENSE.one.txt": {"core"}, "LICENSE.two.txt": {"_two"}}
    for odd in ({"build_info": {"extensions": {"_x": [{"license_paths": ["elsewhere/LICENSE.x.txt"]}]}}},
                {"build_info": {"extensions": {"_x": [{"license_paths": ["licenses/"]}]}}},
                {"build_info": {}}, {"build_info": {"extensions": {"_x": "not a list of variants"}}}, []):
        with pytest.raises(licence_check.CheckError):
            licence_check.named_licences(odd)


def test_the_licence_check_reads_an_archive_whose_contents_differ(licence_records, monkeypatch):
    """Through the whole check: an archive with the recorded SHA-256 that names another licence
    and holds a changed text. Its SHA-256 is recorded here as it would be after a wrong update."""
    pinned = build_tarball.PYTHON_COMPONENT_LICENSES[LICENCE_PIN]
    texts = {name: (build_tarball.PYTHON_LICENSE_SOURCE / name).read_bytes() for name in pinned}
    texts["LICENSE.zlib.txt"] += b"\n"
    named = {f"_invented_{index}": [name] for index, name in enumerate(pinned)}
    named["_zstd"] = ["LICENSE.zstd.txt"]
    name = licence_records["archives"]["x86_64"][0]
    data = _full_archive(licence_records["served"] / name, named=named, texts=texts).read_bytes()
    licence_records["web"].pages[FULL_BASE + name.replace("+", "%2B")] = data
    monkeypatch.setitem(build_tarball.PYTHON_LICENSE_ARCHIVES[LICENCE_PIN], "x86_64",
                        (name, hashlib.sha256(data).hexdigest()))
    problems, _ = _check(licence_records)
    assert len(problems) == 2 and all(problem.startswith(name + ": ") for problem in problems)
    assert "LICENSE.zstd.txt is named by _zstd and is not in PYTHON_COMPONENT_LICENSES" in problems[0]
    assert "python/licenses/LICENSE.zlib.txt has SHA-256" in problems[1]
    # Not a tar at all, with the recorded SHA-256: said so, and the check goes on.
    licence_records["web"].pages[FULL_BASE + name.replace("+", "%2B")] = b"not an archive"
    monkeypatch.setitem(build_tarball.PYTHON_LICENSE_ARCHIVES[LICENCE_PIN], "x86_64",
                        (name, hashlib.sha256(b"not an archive").hexdigest()))
    problems, lines = _check(licence_records)
    assert len(problems) == 1 and problems[0].startswith(name + ": ")
    assert sum("names exactly the 17 recorded licences" in line for line in lines) == 1


def test_the_licence_check_names_a_source_address_that_fails_or_serves_another_file(licence_records):
    import urllib.error
    web = licence_records["web"]
    gone = urllib.error.HTTPError(DB_URL, 404, "Not Found", None, None)
    web.pages[DB_URL] = gone
    web.pages[PYTHON_URL] = b"another file\n"
    web.pages[BUILD_URL] = urllib.error.URLError("invented: no such host")
    waits: list[float] = []
    problems, _ = _check(licence_records, sleep=waits.append)
    assert len(problems) == 3
    by_key = {key: next(p for p in problems if marker in p) for key, marker in
              (("db", "PYTHON_SOURCES['berkeley_db']"), ("python", PYTHON_URL), ("build", "PYTHON_SOURCES['build']"))}
    assert f"{DB_URL}: HTTP 404" in by_key["db"] and "record another address" in by_key["db"]
    assert "PYTHON_SOURCES records" in by_key["python"] and hashlib.sha256(b"another file\n").hexdigest() in by_key["python"]
    assert "no such host" in by_key["build"]
    # An address that fails is asked three times, with a wait between; a wrong file once.
    assert web.asked.count(DB_URL) == web.asked.count(BUILD_URL) == 3 and web.asked.count(PYTHON_URL) == 1
    assert waits == [5, 10, 5, 10]
    # One failure, then the file: no problem.
    web.pages[DB_URL] = [gone, DB_SOURCE]
    web.pages[PYTHON_URL] = [OSError("invented: connection reset"), PYTHON_SOURCE]
    web.pages[BUILD_URL] = b"<html>invented</html>"
    problems, lines = _check(licence_records)
    assert problems == [], lines


def test_the_licence_check_asks_only_https_addresses_and_needs_every_record(licence_records, monkeypatch):
    monkeypatch.setitem(build_tarball.PYTHON_SOURCES[LICENCE_PIN], "build", "http://sources.example.test/build")
    problems, _ = _check(licence_records)
    assert len(problems) == 1 and "not an HTTPS address" in problems[0]
    assert "http://sources.example.test/build" not in licence_records["web"].asked
    # A Python the records do not cover is one problem, and nothing is downloaded for it.
    monkeypatch.delitem(build_tarball.PYTHON_SOURCES, LICENCE_PIN)
    licence_records["web"].asked.clear()
    problems, _ = _check(licence_records)
    assert len(problems) == 1 and "PYTHON_SOURCES in build_tarball.py does not record" in problems[0]
    assert licence_records["web"].asked == []


class _Page(io.BytesIO):
    """A response with a status and headers, as urllib gives."""
    def __init__(self, data: bytes, status: int = 200, headers: dict | None = None, fails_with=None):
        super().__init__(data)
        self.status, self.headers, self.fails_with = status, headers or {}, fails_with

    def read(self, size=-1):
        block = super().read(size)
        if not block and self.fails_with is not None:
            raise self.fails_with
        return block


def test_a_download_that_did_not_arrive_whole_is_a_failure_and_leaves_nothing(tmp_path, monkeypatch):
    import http.client
    url = "https://sources.example.test/file.tar.gz"
    quiet = lambda seconds: None    # noqa: E731

    def serving(*pages):
        left = list(pages)
        return lambda request, timeout: left.pop(0) if len(left) > 1 else left[0]

    whole = hashlib.sha256(b"invented file\n").hexdigest()
    assert licence_check.served_sha256(url, serving(_Page(b"invented file\n", headers={"Content-Length": "14"})), quiet) == whole
    # Another status, a body shorter than announced, a body that breaks off: each is a failed
    # download, tried again, and never a file with another SHA-256.
    for page in (lambda: _Page(b"invented file\n", status=206),
                 lambda: _Page(b"invented", headers={"Content-Length": "14"}),
                 lambda: _Page(b"invented", fails_with=http.client.IncompleteRead(b"", 6)),
                 lambda: _Page(b"invented", fails_with=ConnectionResetError("invented"))):
        with pytest.raises(licence_check.CheckError):
            licence_check.served_sha256(url, lambda request, timeout: page(), quiet)
        assert licence_check.served_sha256(url, serving(page(), _Page(b"invented file\n")), quiet) == whole
        with pytest.raises(licence_check.CheckError):
            licence_check.download(url, tmp_path / "saved" / "file.tar.gz", lambda request, timeout: page(), quiet)
        assert not list((tmp_path / "saved").iterdir())
    # A body past the limit is not read to its end.
    monkeypatch.setattr(licence_check, "MAX_DOWNLOAD", 8)
    with pytest.raises(licence_check.CheckError, match="more than 8 bytes"):
        licence_check.served_sha256(url, lambda request, timeout: _Page(b"invented file\n"), quiet)


def test_only_regular_members_and_files_are_read_for_the_licence_check(licence_records, tmp_path, monkeypatch):
    def tar_of(*members) -> io.BytesIO:
        raw = io.BytesIO()
        with tarfile.open(fileobj=raw, mode="w") as tar:
            for name, data, link in members:
                info = tarfile.TarInfo(name)
                if link:
                    info.type, info.linkname = tarfile.SYMTYPE, link
                    tar.addfile(info)
                else:
                    info.size = len(data)
                    tar.addfile(info, io.BytesIO(data))
        raw.seek(0)
        return raw

    plain = ("python/PYTHON.json", _python_json({"_one": ["LICENSE.one.txt"]}), None)
    python_json, licences = licence_check.read_full_archive(tar_of(
        plain, ("python/licenses/LICENSE.one.txt", b"one\n", None),
        ("python/licenses/LICENSE.linked.txt", None, "LICENSE.one.txt"),
        ("python/licenses/deeper/LICENSE.two.txt", b"two\n", None)))
    assert licences == {"LICENSE.one.txt": hashlib.sha256(b"one\n").hexdigest()}
    assert licence_check.named_licences(python_json) == {"LICENSE.one.txt": {"_one"}}
    with pytest.raises(licence_check.CheckError, match="no python/PYTHON.json"):
        licence_check.read_full_archive(tar_of(("python/PYTHON.json", None, "elsewhere.json")))
    with monkeypatch.context() as patch:
        patch.setattr(licence_check, "MAX_MEMBER", 8)
        with pytest.raises(licence_check.CheckError, match="more than a licence or PYTHON.json takes"):
            licence_check.read_full_archive(tar_of(plain))
    # A link in the archive folder is not taken for an archive that is already there.
    name = licence_records["archives"]["x86_64"][0]
    licence_records["dir"].mkdir()
    (licence_records["dir"] / name).symlink_to(licence_records["served"] / name)
    problems, lines = _check(licence_records)
    assert problems == [] and sum("was already here" in line for line in lines) == 0
    assert FULL_BASE + name.replace("+", "%2B") in licence_records["web"].asked


def test_the_licence_check_wants_a_full_archive_for_every_packaged_architecture(licence_records, monkeypatch):
    archives = dict(build_tarball.PYTHON_LICENSE_ARCHIVES[LICENCE_PIN])
    del archives["aarch64"]
    monkeypatch.setitem(build_tarball.PYTHON_LICENSE_ARCHIVES, LICENCE_PIN, archives)
    problems, _ = _check(licence_records)
    assert problems == ["PYTHON_LICENSE_ARCHIVES names no full archive for aarch64"]


def test_the_licence_check_command_exits_1_and_lists_what_differs(licence_records, monkeypatch, capsys):
    web = licence_records["web"]
    monkeypatch.setattr(licence_check.fetch, "_default_urlopen", web)
    monkeypatch.setattr(licence_check, "open_zstd", _plain_tar)
    monkeypatch.setattr(licence_check.time, "sleep", lambda seconds: None)
    assert licence_check.main(["--archive-dir", str(licence_records["dir"])]) == 0
    assert "everything recorded still holds" in capsys.readouterr().out
    web.pages[PYTHON_URL] = b"another file\n"
    assert licence_check.main([]) == 1
    captured = capsys.readouterr()
    assert "FAIL  " + PYTHON_URL in captured.out and "1 problem(s)" in captured.err


def _zstd_file(path: Path, data: bytes) -> bool:
    """Write `data` zstd-compressed to `path`; False when this machine has no way to."""
    try:
        from compression import zstd
    except ImportError:
        tool = shutil.which("zstd")
        if tool is None:
            return False
        subprocess.run([tool, "-q", "-o", str(path)], input=data, check=True)
        return True
    path.write_bytes(zstd.compress(data))
    return True


@pytest.mark.parametrize("reader", ["module", "command"])
def test_a_zstd_archive_is_read_as_a_stream(reader, tmp_path, monkeypatch):
    plain = _full_archive(tmp_path / "full.tar").read_bytes()
    if not _zstd_file(tmp_path / "full.tar.zst", plain):
        pytest.skip("no zstd on this machine")
    if reader == "module":
        pytest.importorskip("compression.zstd")
    else:
        if shutil.which("zstd") is None:
            pytest.skip("no zstd command on this machine")
        monkeypatch.setattr(licence_check, "_zstd_module", lambda: None)     # as on Python 3.13
    with licence_check.open_zstd(tmp_path / "full.tar.zst") as stream:
        python_json, licences = licence_check.read_full_archive(stream)
    pinned = build_tarball.PYTHON_COMPONENT_LICENSES[LICENCE_PIN]
    assert licence_check.archive_problems(python_json, licences, pinned) == []
    (tmp_path / "broken.tar.zst").write_bytes((tmp_path / "full.tar.zst").read_bytes()[:200])
    with pytest.raises(licence_check.CheckError):
        with licence_check.open_zstd(tmp_path / "broken.tar.zst") as stream:
            licence_check.read_full_archive(stream)
    if reader == "command":
        # The whole tar, then bytes zstd cannot read: the tar is read to its end, and the
        # command's failure is still reported.
        (tmp_path / "tail.tar.zst").write_bytes((tmp_path / "full.tar.zst").read_bytes() + b"not zstd" * 64)
        with pytest.raises(licence_check.CheckError, match="zstd ended with exit code"):
            with licence_check.open_zstd(tmp_path / "tail.tar.zst") as stream:
                licence_check.read_full_archive(stream)


def test_reading_a_zstd_archive_without_any_reader_says_what_is_needed(tmp_path, monkeypatch):
    monkeypatch.setattr(licence_check, "_zstd_module", lambda: None)
    monkeypatch.setattr(licence_check.shutil, "which", lambda name: None)
    with pytest.raises(licence_check.CheckError, match="Python 3.14 or the zstd command"):
        with licence_check.open_zstd(tmp_path / "full.tar.zst"):
            pass


def test_the_licence_workflow_runs_the_check_when_a_record_changes():
    import yaml
    document = yaml.safe_load((ROOT / ".github" / "workflows" / "linux-licence-sources.yml").read_text())
    triggers = document.get("on", document.get(True))        # YAML reads a bare `on` as true
    assert set(triggers) == {"pull_request", "schedule", "workflow_dispatch"}
    paths = triggers["pull_request"]["paths"]
    # Every file that holds a record or reads one, and nothing that is not in the repository.
    for needed in ("linux/engine.lock.json", "linux/packaging/build_tarball.py",
                   "linux/packaging/check_python_licences.py", "linux/packaging/python-licenses/**",
                   ".github/workflows/linux-licence-sources.yml"):
        assert needed in paths
    for path in paths:
        assert list(ROOT.glob(path)), f"{path} matches nothing in the repository"
    assert document["permissions"] == {"contents": "read"}
    steps = document["jobs"]["licence-sources"]["steps"]
    runs = "\n".join(step.get("run", "") for step in steps)
    assert "python3 -I -B linux/packaging/check_python_licences.py" in runs
    assert 'test "$(git rev-parse HEAD)" = "$CANDIDATE_SHA"' in runs
    assert not any("secrets." in json.dumps(step) for step in steps)
