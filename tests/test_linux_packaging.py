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
    components = [name for name in build_tarball.engine_licenses.PYTHON_LICENSES if name != "LICENSE.cpython.txt"]
    assert "LICENSE.openssl-3.txt" in components and "LICENSE.sqlite.txt" in components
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
            assert shipped == (build_tarball.engine_licenses.PYTHON_LICENSE_SOURCE / name).read_bytes(), name
            assert f"python-licenses/{name}" in notices
        assert f"{top}/python-licenses/LICENSE.cpython.txt" not in names


def test_a_missing_or_changed_licence_stops_the_build(inputs, tmp_path):
    (inputs["llama_licenses"] / "LICENSE-jsonhpp").write_bytes(b"changed\n")
    with pytest.raises(build_tarball.BuildError, match="LICENSE-jsonhpp"):
        _build(inputs, tmp_path / "changed")
    (inputs["llama_licenses"] / "LICENSE-jsonhpp").write_bytes(JSON_LICENSE)
    with pytest.raises(build_tarball.BuildError, match="pins b99999"):
        build_tarball.llama_vendored_licences("b99999", inputs["llama_licenses"])
    with pytest.raises(build_tarball.BuildError, match="LICENSE.bzip2.txt"):
        build_tarball.python_component_licences(tmp_path / "empty")
    engine = _tar(tmp_path / "engine-no-licence.tar.gz", [
        ("llama-b12977/llama-server", b"\x7fELF invented\n", 0o755)])
    doc = copy.deepcopy(inputs["doc"])
    _pin(doc, "engine", "x86_64", engine)
    with pytest.raises(build_tarball.BuildError, match="no LICENSE"):
        _build(inputs, tmp_path / "no-licence", engine_archive=engine, lock=shell_lock.validate(doc))


def test_the_pinned_engine_has_its_licence_pins_and_any_vendored_file_matches():
    """The real pins, for the engine tag engine.lock.json pins. A vendored file that differs from
    its pin raises here; one not in the repository yet is None and is named in the notices."""
    tag = json.loads((ROOT / "linux" / "engine.lock.json").read_text())["engine"]["tag"]
    found = build_tarball.llama_vendored_licences(tag)
    assert set(found) == set(build_tarball.LLAMA_VENDORED_LICENSES[tag])
    notices = build_tarball.third_party_notices(
        shell_lock.validate(json.loads((ROOT / "linux" / "engine.lock.json").read_text())),
        "engine licence", "python licence", found, [])
    for name, text in found.items():
        assert (text.strip() if text is not None else build_tarball.llama_licence_url(tag, name)) in notices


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


def test_repo_version_comes_from_the_toolchain():
    assert build_tarball.repo_version() == json.loads((ROOT / "build-support" / "toolchain.json").read_text())["version"]
