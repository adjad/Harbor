"""The Linux package builder against small fake archives (no network, no real wheels)."""
from __future__ import annotations

import copy
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "linux" / "packaging"))
import build_tarball  # noqa: E402
from harbor_shell import lock as shell_lock  # noqa: E402  (build_tarball put linux/ on the path)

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


@pytest.fixture
def inputs(tmp_path, monkeypatch):
    python = _tar(tmp_path / "python.tar.gz", [
        ("python/bin/python3.13", b"#!/bin/sh\necho invented interpreter\n", 0o755),
        ("python/bin/python3", None, "python3.13"),
        ("python/lib/python3.13/LICENSE.txt", PYTHON_LICENSE, 0o644),
    ])
    engine = _tar(tmp_path / "engine.tar.gz", [
        ("llama-b12977/llama-server", b"\x7fELF invented\n", 0o755),
        ("llama-b12977/libllama.so.1.1.1", b"\x7fELF invented lib\n", 0o755),
        ("llama-b12977/libllama.so.1", None, "libllama.so.1.1.1"),
        ("llama-b12977/LICENSE", b"MIT License\n\nCopyright (c) invented\n", 0o644),
    ])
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
                     "share/harbor/engine.lock.json", "share/applications/harbor.desktop",
                     "share/doc/harbor/LICENSE", "share/doc/harbor/THIRD-PARTY-NOTICES.md",
                     "share/doc/harbor/requirements-linux-runtime.lock", "share/doc/harbor/README.md"):
            assert f"{top}/{path}" in members, path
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
    engine = _tar(tmp_path / "engine-no-licence.tar.gz", [
        ("llama-b12977/llama-server", b"\x7fELF invented\n", 0o755)])
    doc = copy.deepcopy(inputs["doc"])
    _pin(doc, "engine", "x86_64", engine)
    with pytest.raises(build_tarball.BuildError, match="no LICENSE"):
        _build(inputs, tmp_path / "no-licence", engine_archive=engine, lock=shell_lock.validate(doc))


def test_the_pinned_engine_has_its_licence_pins_and_every_vendored_file_is_here_and_matches():
    """The real pins, for the engine tag engine.lock.json pins. Every pinned file is in the
    repository: one that differs from its pin raises here, and one that is missing fails here,
    so the package carries each text in full and never falls back to naming its address."""
    tag = json.loads((ROOT / "linux" / "engine.lock.json").read_text())["engine"]["tag"]
    found = build_tarball.llama_vendored_licences(tag)
    assert set(found) == set(build_tarball.LLAMA_VENDORED_LICENSES[tag])
    missing = sorted(name for name, text in found.items() if text is None)
    assert not missing, f"not in linux/packaging/llama.cpp-licenses: {missing}"
    notices = build_tarball.third_party_notices(
        shell_lock.validate(json.loads((ROOT / "linux" / "engine.lock.json").read_text())),
        "engine licence", "python licence", found, [])
    for name, text in found.items():
        assert text.strip() in notices
        assert build_tarball.llama_licence_url(tag, name) not in notices
    assert "not carried in this package" not in notices


def test_the_pinned_python_has_its_licence_set_and_the_folder_holds_exactly_that_set():
    """The real pins, for the Python engine.lock.json pins: every pinned text is in the
    repository and matches, nothing else is in the folder, and both full archives are named."""
    python = json.loads((ROOT / "linux" / "engine.lock.json").read_text())["python"]
    pin = (python["version"], python["release"])
    found = build_tarball.python_component_licences(pin)
    pinned = build_tarball.PYTHON_COMPONENT_LICENSES[pin]
    assert [name for _, name, _ in found] == list(pinned) and len(pinned) == 17
    assert sorted(path.name for path in build_tarball.PYTHON_LICENSE_SOURCE.iterdir()) == sorted(pinned)
    for label, name, path in found:
        assert label and hashlib.sha256(path.read_bytes()).hexdigest() == pinned[name][1]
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


def test_a_pinned_licence_that_is_not_vendored_is_named_with_its_address(inputs, tmp_path, capsys):
    (inputs["llama_licenses"] / "LICENSE-jsonhpp").unlink()
    archive, _ = _build(inputs, tmp_path / "absent")
    assert "LICENSE-jsonhpp is not in the repository" in capsys.readouterr().err
    with tarfile.open(archive) as tar:
        names = tar.getnames()
        top = names[0].split("/")[0]
        assert not any(n.endswith("llama.cpp/LICENSE-jsonhpp") for n in names)
        notices = tar.extractfile(f"{top}/share/doc/harbor/THIRD-PARTY-NOTICES.md").read().decode()
    assert build_tarball.llama_licence_url("b12977", "LICENSE-jsonhpp") in notices
    assert "not carried in this package" in notices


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


def _uninstall(home: Path) -> subprocess.CompletedProcess:
    script = ROOT / "linux" / "packaging" / "install.sh"
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(home)}
    return subprocess.run(["sh", str(script), "--uninstall"], capture_output=True, text=True,
                          env=env, timeout=30)


def test_uninstall_removes_only_links_into_a_harbor_package(tmp_path):
    reason = _shell_tools_refusal(tmp_path)
    if reason:
        pytest.skip(reason)
    home = tmp_path / "home"
    bin_dir = home / ".local" / "bin"
    bin_dir.mkdir(parents=True)
    link = bin_dir / "harbor"

    package = tmp_path / "harbor-linux-1.0-x86_64"
    (package / "lib" / "harbor" / "shell" / "harbor_shell").mkdir(parents=True)
    (package / "bin").mkdir()
    (package / "bin" / "harbor").write_text("#!/bin/sh\n")
    link.symlink_to(package / "bin" / "harbor")
    assert _uninstall(home).returncode == 0
    assert not link.is_symlink()

    other = tmp_path / "other" / "bin"
    other.mkdir(parents=True)
    (other / "harbor").write_text("#!/bin/sh\n")
    link.symlink_to(other / "harbor")
    assert _uninstall(home).returncode == 0
    assert link.is_symlink()
    link.unlink()

    link.symlink_to(tmp_path / "gone" / "harbor-linux-1.0-x86_64" / "bin" / "harbor")
    assert _uninstall(home).returncode == 0
    assert not link.is_symlink()

    link.symlink_to(tmp_path / "gone" / "elsewhere" / "bin" / "harbor")
    assert _uninstall(home).returncode == 0
    assert link.is_symlink()


def _fake_package(parent: Path, name: str) -> Path:
    package = parent / name
    (package / "lib" / "harbor" / "shell" / "harbor_shell").mkdir(parents=True)
    (package / "bin").mkdir()
    (package / "bin" / "harbor").write_text("#!/bin/sh\n")
    (package / "bin" / "harbor").chmod(0o755)
    (package / "share" / "applications").mkdir(parents=True)
    (package / "share" / "applications" / "harbor.desktop").write_text(
        "[Desktop Entry]\nExec=@EXEC@\nIcon=@ICON@\nX-Harbor-Linux=true\n")
    shutil.copy(ROOT / "linux" / "packaging" / "install.sh", package / "install.sh")
    return package


def _install(package: Path, home: Path) -> subprocess.CompletedProcess:
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(home)}
    return subprocess.run(["sh", str(package / "install.sh")], capture_output=True, text=True,
                          env=env, timeout=30)


@pytest.fixture
def install_home(tmp_path):
    reason = _shell_tools_refusal(tmp_path)
    if reason:
        pytest.skip(reason)
    home = tmp_path / "home"
    (home / ".local" / "bin").mkdir(parents=True)
    return home


def test_first_install_links_the_command_and_writes_the_menu_entry(install_home, tmp_path):
    package = _fake_package(tmp_path / "My Apps", "harbor-linux-2.0-x86_64")
    result = _install(package, install_home)
    assert result.returncode == 0, result.stderr
    link = install_home / ".local" / "bin" / "harbor"
    assert link.resolve() == (package / "bin" / "harbor").resolve()
    assert (install_home / ".local" / "share" / "applications" / "harbor.desktop").is_file()


def test_install_refuses_a_link_to_an_unrelated_program(install_home, tmp_path):
    package = _fake_package(tmp_path, "harbor-linux-2.0-x86_64")
    other = tmp_path / "elsewhere" / "bin"
    other.mkdir(parents=True)
    (other / "harbor").write_text("#!/bin/sh\n")
    link = install_home / ".local" / "bin" / "harbor"
    link.symlink_to(other / "harbor")
    result = _install(package, install_home)
    assert result.returncode != 0
    assert str(link) in result.stderr and str(other / "harbor") in result.stderr
    assert "remove it and run this again" in result.stderr
    assert os.readlink(link) == str(other / "harbor")
    assert not (install_home / ".local" / "share" / "applications" / "harbor.desktop").exists()


def test_install_refuses_another_programs_menu_entry(install_home, tmp_path):
    package = _fake_package(tmp_path, "harbor-linux-2.0-x86_64")
    desktop = install_home / ".local" / "share" / "applications" / "harbor.desktop"
    desktop.parent.mkdir(parents=True)
    foreign = "[Desktop Entry]\nName=Harbor Charts\nExec=/opt/charts/run\n"
    desktop.write_text(foreign)
    result = _install(package, install_home)
    assert result.returncode == 1
    assert str(desktop) in result.stderr
    assert desktop.read_text() == foreign
    link = install_home / ".local" / "bin" / "harbor"
    assert not link.exists() and not link.is_symlink()


def test_install_replaces_a_previous_harbor_menu_entry(install_home, tmp_path):
    package = _fake_package(tmp_path, "harbor-linux-2.0-x86_64")
    desktop = install_home / ".local" / "share" / "applications" / "harbor.desktop"
    desktop.parent.mkdir(parents=True)
    desktop.write_text("[Desktop Entry]\nExec=\"/old/place/bin/harbor\"\nX-Harbor-Linux=true\n")
    result = _install(package, install_home)
    assert result.returncode == 0, result.stderr
    text = desktop.read_text()
    assert f'Exec="{package}/bin/harbor"' in text and "/old/place" not in text


def test_install_replaces_a_link_to_a_previous_harbor_package(install_home, tmp_path):
    old = _fake_package(tmp_path / "old", "harbor-linux-1.0-x86_64")
    new = _fake_package(tmp_path / "new", "harbor-linux-2.0-x86_64")
    link = install_home / ".local" / "bin" / "harbor"
    link.symlink_to(old / "bin" / "harbor")
    result = _install(new, install_home)
    assert result.returncode == 0, result.stderr
    assert link.resolve() == (new / "bin" / "harbor").resolve()


def test_install_replaces_a_dangling_link_left_by_a_deleted_package(install_home, tmp_path):
    package = _fake_package(tmp_path, "harbor-linux-2.0-x86_64")
    link = install_home / ".local" / "bin" / "harbor"
    link.symlink_to(tmp_path / "gone" / "harbor-linux-1.0-x86_64" / "bin" / "harbor")
    result = _install(package, install_home)
    assert result.returncode == 0, result.stderr
    assert link.resolve() == (package / "bin" / "harbor").resolve()


def test_install_leaves_a_dangling_link_to_something_else_alone(install_home, tmp_path):
    package = _fake_package(tmp_path, "harbor-linux-2.0-x86_64")
    link = install_home / ".local" / "bin" / "harbor"
    stray = tmp_path / "gone" / "elsewhere" / "bin" / "harbor"
    link.symlink_to(stray)
    result = _install(package, install_home)
    assert result.returncode != 0
    assert os.readlink(link) == str(stray)
    assert not (install_home / ".local" / "share" / "applications" / "harbor.desktop").exists()


def test_a_dangling_link_must_name_a_harbor_package_folder_exactly(install_home, tmp_path):
    """A folder whose name only contains harbor-linux- is someone else's."""
    package = _fake_package(tmp_path, "harbor-linux-2.0-x86_64")
    link = install_home / ".local" / "bin" / "harbor"
    stray = tmp_path / "gone" / "my-harbor-linux-tool" / "bin" / "harbor"
    link.symlink_to(stray)
    result = _install(package, install_home)
    assert result.returncode != 0 and "not a Harbor package" in result.stderr
    assert os.readlink(link) == str(stray)
    removed = subprocess.run(["sh", str(package / "install.sh"), "--uninstall"], text=True,
                             capture_output=True, env={**os.environ, "HOME": str(install_home),
                                                       "XDG_DATA_HOME": str(install_home / ".local" / "share")})
    assert removed.returncode == 0 and os.readlink(link) == str(stray)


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
    from service import hostplatform
    from service.agent import loop
    phrase_list = _smoke_job()["env"]["HARBOR_FALLBACK_PHRASES"]
    for reply in (loop._ASK_GUARD_MESSAGE, loop._ASK_NOTHING_MESSAGE, loop._ASK_TOO_LONG_MESSAGE,
                  loop._EMPTY_MESSAGE, loop._TRUNCATED_MESSAGE, loop._STUCK_MESSAGE,
                  hostplatform.LINUX_ABOUT, loop._ask_too_long_text("m", 8192, True),
                  loop._ask_too_long_text("m", 8192, False),
                  # What Linux says: its engine's window has no setting to raise.
                  loop._ask_too_long_text("m", 8192, True, ""), loop._ask_too_long_text("m", 8192, False, "")):
        assert _shell_matches(phrase_list, reply), reply
        assert _shell_matches(phrase_list, "Sure.\n" + reply.upper() + "\n"), reply
    assert not _shell_matches(phrase_list, "The sky is blue because air scatters blue light more.")
    assert not _shell_matches(phrase_list, "Paris")
