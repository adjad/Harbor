#!/usr/bin/env python3
"""Build dist/harbor-linux-<version>-<arch>.tar.xz: one relocatable tree.

    build_tarball.py --arch x86_64|aarch64 [--version V] --commit SHA --out dist/
                     [--python-archive PATH] [--engine-archive PATH] [--wheel-dir PATH]
                     [--build-time ISO-8601]

Archives not given are downloaded from the URLs in linux/engine.lock.json; given or
downloaded, each is checked against the pinned size and SHA-256 before use. The
service's dependencies come from build-support/requirements-linux-runtime.lock with
--require-hashes --only-binary=:all:. Any mismatch stops the build. The model is not
packaged: `harbor setup` downloads it.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

REPO = Path(__file__).resolve().parents[2]
LINUX = REPO / "linux"
sys.path[:0] = [str(LINUX), str(LINUX / "packaging"), str(LINUX / "packaging" / "native")]
import build_native  # noqa: E402
import engine_files  # noqa: E402
import wheel_licences  # noqa: E402
from harbor_shell import fetch  # noqa: E402
from harbor_shell.lock import ARCHES, Asset, Lock, host_arch, load  # noqa: E402

RUNTIME_LOCK = REPO / "build-support" / "requirements-linux-runtime.lock"
# llama.cpp's release archive carries only its root LICENSE. The licences of third-party code
# compiled into what Harbor ships of it are kept here, each pinned by its git blob id
# (`git hash-object <file>`). A new engine tag needs them looked up again: the source's licenses/ and
# vendor/, and the copyright lines in ggml/src, src, common, tools/server and tools/mtmd. A pinned file
# that is missing, or differs from its pin, stops the build.
LLAMA_LICENSE_SOURCE = LINUX / "packaging" / "llama.cpp-licenses"
LLAMA_VENDORED_LICENSES = {
    "b12977": {
        "LICENSE-cpp-httplib": "3e5ed359a2bb16f52c383745c25f14bb7a81c9e4",     # vendor/cpp-httplib/LICENSE
        "LICENSE-jsonhpp": "b5a10275c1cdff6d2d1b4d84f51922d42499dec5",         # licenses/LICENSE-jsonhpp
        "LICENSE-rotate-bits": "4a07c57f26755bfe13453ad4a23f8ebb8b3d3d92",     # vendor/hash/rotate-bits/LICENSE.md
        "LICENSE-sgemm": "42462e8e920a422ea7dafe1633e36ac557e101fb",           # the top of ggml/src/ggml-cpu/llamafile/sgemm.cpp
        "LICENSE-yarn": "bf8c87304a63657d159dabdf69d029d035c6b639",            # of github.com/jquesnelle/yarn, which ggml-cpu/ops.cpp names
    },
}
# python-build-standalone's install_only archive keeps CPython's own LICENSE.txt beside the
# standard library, but not the licences of the libraries built into the interpreter. Those texts
# are kept here, taken unchanged from python/licenses/ in the same release's "pgo+lto-full"
# archives (PYTHON_LICENSE_ARCHIVES) and pinned by SHA-256. The list follows PYTHON.json in those
# archives: every licence file an extension module of the build names. The two architectures name
# the same files with the same texts. Another Python version or build date in engine.lock.json
# stops the build until the texts are taken from that release again. check_python_licences.py
# downloads those archives and the sources below and checks these records against them.
PYTHON_LICENSE_SOURCE = LINUX / "packaging" / "python-licenses"
PYTHON_LICENSE_ARCHIVES = {
    ("3.13.18", "20261201"): {
        "x86_64": ("cpython-3.13.18+20261201-x86_64-unknown-linux-gnu-pgo+lto-full.tar.zst",
                   "8c200ab9c362f1644fbe385b64dff5f77afb73626c3e549071dd7e9d4d956c75"),
        "aarch64": ("cpython-3.13.18+20261201-aarch64-unknown-linux-gnu-pgo+lto-full.tar.zst",
                    "5985b636f75bb1901faaba2bf31642df79590bdd1054c6eaaccdaa4a64dec0b5"),
    },
}
PYTHON_COMPONENT_LICENSES = {
    ("3.13.18", "20261201"): {
        "LICENSE.bdb.txt": ("Berkeley DB (_dbm)",
                            "3bdff06e69991c94664f2ef5c5f8096f60b7dbec071756ea6cc26b445e06ec5b"),
        "LICENSE.bzip2.txt": ("bzip2 (_bz2)",
                              "1f38bbc7caacafd65169276d759c0d88c991b753b643ce35d0e45ea1971dd441"),
        "LICENSE.expat.txt": ("Expat (pyexpat)",
                              "122f2c27000472a201d337b9b31f7eb2b52d091b02857061a8880371612d9534"),
        "LICENSE.libX11.txt": ("libX11 (_tkinter)",
                               "2daec087a88e7c9b8082557cdeebad5bbb8155a4137472f0b22e269cd99d0c1e"),
        "LICENSE.libXau.txt": ("libXau (_tkinter)",
                               "56abe29bb1d9806a9e04fa9f80fed2c0f18027594df3f098148d814aef6bddfa"),
        "LICENSE.libedit.txt": ("libedit (readline)",
                                "29cea33c32bbc9785142386377915612a2fa786482c46843383384aded2e09b1"),
        "LICENSE.libffi.txt": ("libffi (_ctypes)",
                               "deaf3a42effb551a5b140fa9afefed183a27f1341c6d1bf430d106a5e6931fc0"),
        "LICENSE.liblzma.txt": ("XZ Utils liblzma (_lzma)",
                                "9a4062de0a2c388a98cf35a35d348b62fa97c838a71c3c28ee1a2d7d0a565b02"),
        "LICENSE.libuuid.txt": ("libuuid (_uuid)",
                                "122ee1f7e258f2c3c0e538a75c037684f420454bf3850ddc74ce750bbf5fe86b"),
        "LICENSE.libxcb.txt": ("libxcb (_tkinter)",
                               "c5ffbfeaa501071ceeb97b7de2c0d703fdaa35de01c0fb6cbac1c28453a3e9fd"),
        "LICENSE.mpdecimal.txt": ("mpdecimal (_decimal)",
                                  "669512af7219f58be03a398766d7c9da11a3b3df9d3f05cb74c5ceca25c8da3b"),
        "LICENSE.ncurses.txt": ("ncurses (_curses, _curses_panel, readline)",
                                "87a4c4442337b8968ef956031c406b74f9cb7149b7ba87311bdaba534816201c"),
        "LICENSE.openssl-3.txt": ("OpenSSL 3 (_ssl, _hashlib)",
                                  "7d5450cb2d142651b8afa315b5f238efc805dad827d91ba367d8516bc9d49e7a"),
        "LICENSE.sqlite.txt": ("SQLite (_sqlite3)",
                               "38bef3d28b24f145ea293bd3b6eb4b20396982abc8303128fb493986ea5bc719"),
        "LICENSE.tcl.txt": ("Tcl/Tk (_tkinter)",
                            "c0a69a2bfd757361ec7e6143973b103c90409316b49e9c88db26ad6388e79f16"),
        "LICENSE.zlib-ng.txt": ("zlib-ng (zlib, binascii, _tkinter)",
                                "6c9f0d975b41afaa34d22f55bb8986ce69e5cb7ad327cb2b28820cd425edf5ee"),
        "LICENSE.zlib.txt": ("zlib (zlib, binascii, _tkinter)",
                             "e32ff4e00d9d94930537635291da39e7e612703334bf6fde8c7f1686fe8a45a2"),
    },
}
# Berkeley DB's licence asks that a copy come with information on how to get the source of
# Berkeley DB and of the software that uses it. These are the sources python-build-standalone
# names for that release (pythonbuild/downloads.json at the release tag).
PYTHON_SOURCES = {
    ("3.13.18", "20261201"): {
        "berkeley_db": ("6.0.19", "https://ftp.osuosl.org/pub/blfs/conglomeration/db/db-6.0.19.tar.gz",
                        "2917c28f60903908c2ca4587ded1363b812c4e830a5326aaa77c9879d13ae18e"),
        "cpython": ("3.13.18", "https://www.python.org/ftp/python/3.13.18/Python-3.13.18.tar.xz",
                    "abb0102e6d4ae027509bcb82327d9dd85515b44a3ba8ad538cfc5e9847029f68"),
        "build": "https://github.com/astral-sh/python-build-standalone/tree/20261201",
    },
}
HARBOR_SOURCE = "https://github.com/adjad/Harbor"
HERE = Path(__file__).resolve().parent
APP_ID = "com.harbor.assistant"
# Imported by the bundled interpreter after a native install: a wrong or missing
# wheel fails the build here rather than on someone's machine.
SMOKE_IMPORTS = "fastapi, uvicorn, httpx, yaml, pydantic, docx, openpyxl, pptx, pypdf"


class BuildError(RuntimeError):
    pass


# -- inputs -----------------------------------------------------------------------------------

def check_checkout(repo: Path, commit: str) -> None:
    """What ships must be what `commit` holds: the folders are copied from disk, and the package names that commit."""
    def git(*args: str) -> list[str]:
        out = subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True).stdout
        return [name for name in out.decode("utf-8").split("\0") if name]

    if git("rev-parse", "HEAD")[0].strip() != commit:
        raise BuildError(f"--commit {commit} is not the commit checked out here")
    shipped = ("linux", "service", "LICENSE", "build-support")
    changed = git("diff", "--name-only", "-z", "HEAD", "--", *shipped)
    # Ignored files too: they are copied like any other.
    added = [name for name in git("ls-files", "-z", "--others", "--", *shipped) if "__pycache__" not in Path(name).parts]
    if changed or added:
        raise BuildError("these files are not what the commit holds: " + ", ".join(sorted({*changed, *added})[:10]))
    hidden = [name for name in git("ls-files", "-z", "--", "linux", "service")
              if any(part.startswith(".") for part in Path(name).parts)]
    if hidden:
        raise BuildError("a name that begins with a dot never ships: " + ", ".join(hidden[:10]))


def service_files(repo: Path) -> list[str]:
    """Every tracked file under service/, the same set the Mac bundle takes."""
    out = subprocess.run(["git", "-C", str(repo), "ls-files", "-z", "service"],
                         check=True, capture_output=True).stdout
    return sorted(name for name in out.decode("utf-8").split("\0") if name)


def copy_sources(repo: Path, files: list[str], dest_root: Path) -> None:
    for name in files:
        source = repo / name
        if (Path(name).is_absolute() or ".." in Path(name).parts or not name.startswith("service/")):
            raise BuildError(f"refusing source path {name}")
        info = source.lstat()
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
            raise BuildError(f"refusing {name}: not a regular file")
        if name.endswith((".db", ".pyc")):
            raise BuildError(f"refusing {name}: databases and bytecode are never packaged")
        target = dest_root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        os.chmod(target, 0o755 if info.st_mode & 0o111 else 0o644)


def check_archive(path: Path, asset: Asset) -> Path:
    size = path.stat().st_size
    if size != asset.size:
        raise BuildError(f"{path.name}: {size} bytes, the lock pins {asset.size}")
    digest = fetch.sha256_file(path)
    if digest != asset.sha256:
        raise BuildError(f"{path.name}: SHA-256 {digest}, the lock pins {asset.sha256}")
    return path


def obtain(asset: Asset, given: Path | None, cache: Path, lock: Lock) -> Path:
    if given is None:
        given = fetch.fetch(asset, cache / asset.name, allowed=lock.allowed_urls())
    return check_archive(given, asset)


def unpack_single_root(archive: Path, dest: Path, expected_root: str) -> None:
    """Unpack an archive whose members all sit under `expected_root/`, moving that
    directory to `dest`. The tarfile data filter refuses absolute paths, links that
    leave the tree and device files."""
    if not hasattr(tarfile, "data_filter"):
        raise BuildError("this Python's tarfile has no extraction filters; use Python 3.12 or newer")
    with tempfile.TemporaryDirectory(dir=dest.parent) as scratch, tarfile.open(archive) as tar:
        roots = {Path(member.name).parts[0] for member in tar.getmembers() if member.name not in (".", "./")}
        if roots != {expected_root}:
            raise BuildError(f"{archive.name}: expected everything under {expected_root}/, found {sorted(roots)}")
        names = [member.name.rstrip("/") for member in tar.getmembers()]
        probe = Path(scratch) / "case-probe"
        probe.touch()
        if (Path(scratch) / "CASE-PROBE").exists() and len({n.lower() for n in names}) != len(set(names)):
            # python-build-standalone's terminfo has N/NAME -> ../n/name links; on a
            # case-insensitive disk they overwrite their own targets.
            raise BuildError(f"{archive.name} has names that differ only in case; build on Linux "
                             "or on a case-sensitive volume")
        probe.unlink()
        tar.extractall(scratch, filter="data")
        os.replace(Path(scratch) / expected_root, dest)


def _pip_env() -> dict:
    # No user or site pip configuration (an extra index, a proxy cache) reaches the build.
    # The -I interpreters ignore PYTHON* variables, so -B on each command is what stops
    # bytecode; this only reaches a child process started without -I or -E.
    return {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": os.environ.get("HOME", "/"),
            "PIP_CONFIG_FILE": os.devnull, "PYTHONNOUSERSITE": "1", "PYTHONDONTWRITEBYTECODE": "1",
            "LANG": "C.UTF-8"}


def install_wheels(*, python_dir: Path, arch: str, requirements: Path, target: Path,
                   wheel_dir: Path | None) -> None:
    common = ["install", "--disable-pip-version-check", "--no-cache-dir", "--no-compile",
              "--require-hashes", "--only-binary=:all:", "--target", str(target), "-r", str(requirements)]
    if wheel_dir is not None:
        common += ["--no-index", "--find-links", str(wheel_dir)]
    native = platform.system() == "Linux" and host_arch() == arch
    if native:
        command = [str(python_dir / "bin" / "python3"), "-I", "-B", "-m", "pip", *common]
    else:
        # Another OS or CPU: the host's pip picks wheels for the target instead.
        tags = [f"manylinux_2_{minor}_{arch}" for minor in range(28, 16, -1)] + [f"manylinux2014_{arch}"]
        command = [sys.executable, "-m", "pip", *common, "--python-version", "3.13",
                   "--implementation", "cp", "--abi", "cp313", "--abi", "abi3", "--abi", "none",
                   *[part for tag in tags for part in ("--platform", tag)]]
    subprocess.run(command, check=True, env=_pip_env())
    # Console scripts carry the build machine's interpreter path; the service runs as
    # `python -m uvicorn`, so they are not needed (pipeline.py does the same).
    shutil.rmtree(target / "bin", ignore_errors=True)
    if native:
        subprocess.run([str(python_dir / "bin" / "python3"), "-I", "-B", "-c",
                        f"import sys; sys.path.insert(0, {str(target)!r}); import {SMOKE_IMPORTS}"],
                       check=True, env=_pip_env())
    # After the smoke import too, so nothing it might have written is packaged.
    for cache in sorted(target.rglob("__pycache__"), reverse=True):
        shutil.rmtree(cache, ignore_errors=True)


# -- notices ----------------------------------------------------------------------------------

def _git_blob_id(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def _read_regular(path: Path) -> bytes | None:
    """The bytes of a regular file, read once; None for a link, anything else, or nothing there.
    The file is opened without following a link and judged by what was opened."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        blocks = []
        while True:
            block = os.read(fd, fetch.CHUNK)
            if not block:
                return b"".join(blocks)
            blocks.append(block)
    finally:
        os.close(fd)


def llama_vendored_licences(tag: str, source: Path = LLAMA_LICENSE_SOURCE) -> dict[str, bytes]:
    """{file name: bytes} of the licences of the code compiled into llama.cpp at `tag`, each checked
    against its pinned blob id. One that is missing or differs is refused.
    The package gets the bytes returned here, not a second read of the file."""
    pinned = LLAMA_VENDORED_LICENSES.get(tag)
    if pinned is None:
        raise BuildError(f"linux/packaging/llama.cpp-licenses holds the licences of llama.cpp "
                         f"{', '.join(sorted(LLAMA_VENDORED_LICENSES))}, but engine.lock.json pins {tag}. "
                         "Look them up again for that tag and update LLAMA_VENDORED_LICENSES.")
    texts = {}
    for name, blob in sorted(pinned.items()):
        data = _read_regular(source / name)
        if data is None or _git_blob_id(data) != blob:
            raise BuildError(f"linux/packaging/llama.cpp-licenses/{name} is missing or changed (git blob {blob} for "
                             f"llama.cpp {tag}). LLAMA_VENDORED_LICENSES says where it is from")
        texts[name] = data
    return texts


def python_component_licences(python: tuple[str, str],
                              source: Path = PYTHON_LICENSE_SOURCE) -> list[tuple[str, str, bytes]]:
    """(label, file name, bytes) of the licences of the libraries python-build-standalone builds
    into the CPython that engine.lock.json pins (`python` is its version and release), from
    linux/packaging/python-licenses, each checked against its pinned SHA-256. The package gets
    the bytes returned here, not a second read of the file. CPython's own licence comes from the
    packaged interpreter instead."""
    pinned = PYTHON_COMPONENT_LICENSES.get(tuple(python))
    if pinned is None:
        held = ", ".join(f"Python {version} build {release}" for version, release in sorted(PYTHON_COMPONENT_LICENSES))
        raise BuildError(f"linux/packaging/python-licenses holds the licences of {held}, but "
                         f"engine.lock.json pins Python {python[0]} build {python[1]}. Take python/licenses/ "
                         "from that release's pgo+lto-full archives again and update "
                         "PYTHON_COMPONENT_LICENSES, PYTHON_LICENSE_ARCHIVES and PYTHON_SOURCES.")
    found = []
    for name, (label, sha256) in pinned.items():
        data = _read_regular(source / name)
        if data is None or hashlib.sha256(data).hexdigest() != sha256:
            raise BuildError(f"linux/packaging/python-licenses/{name} is missing or changed")
        found.append((label, name, data))
    return found


def python_source_notes(python: tuple[str, str], commit: str) -> list[str]:
    """Where the source of Berkeley DB and of the software that uses it can be had, as its
    licence asks; nothing when the pinned Python does not build it in. `commit` is the Harbor
    commit the package is built from."""
    if "LICENSE.bdb.txt" not in PYTHON_COMPONENT_LICENSES.get(tuple(python), {}):
        return []
    sources = PYTHON_SOURCES[tuple(python)]
    db_version, db_url, db_sha256 = sources["berkeley_db"]
    python_version, python_url, python_sha256 = sources["cpython"]
    return [
        f"Berkeley DB {db_version} is built into CPython's `_dbm` module. Its licence,",
        "python-licenses/LICENSE.bdb.txt, asks that a copy come with information on how to get the",
        "complete source of Berkeley DB and of the software that uses it. Harbor's own code does not",
        "import `dbm`. The sources:",
        "",
        f"- Berkeley DB {db_version}: {db_url}",
        f"  (SHA-256 {db_sha256})",
        f"- CPython {python_version}, whose `_dbm` module uses it: {python_url}",
        f"  (SHA-256 {python_sha256})",
        f"- python-build-standalone, which builds both: {sources['build']}",
        f"- Harbor, at the commit this package was built from: {HARBOR_SOURCE}/tree/{commit}",
        "",
    ]


def third_party_notices(lock: Lock, engine_license: str, python_license: str,
                        llama_licences: dict[str, bytes] | None = None,
                        python_components: list[tuple[str, str, bytes]] | None = None,
                        python_sources: list[str] | None = None, wheels: list[str] | None = None,
                        native: bool = False) -> str:
    doc = lock.doc
    llama_licences = llama_licences or {}
    python_components = python_components or []
    lines = [
        "# Third-party notices",
        "",
        "Harbor for Linux ships the components below. Harbor's own licence is in LICENSE.",
        "",
        f"## llama.cpp {doc['engine']['tag']} (MIT)",
        "",
        "Its server and the libraries that loads, unmodified from the release build, in lib/harbor/engine/.",
        "Its licence follows and is also in llama.cpp/LICENSE beside this file.",
        "",
        "```",
        engine_license.strip(),
        "```",
        "",
    ]
    carried = {name: text.decode("utf-8", errors="replace") for name, text in llama_licences.items()}
    if carried:
        lines += [
            "Licences of third-party code built into llama.cpp. Each is also in llama.cpp/ beside this file.",
            "",
        ]
        for name, text in carried.items():
            lines += [f"### {name}", "", "```", text.strip(), "```", ""]
    lines += [
        f"## CPython {doc['python']['version']} (PSF License)",
        "",
        f"From python-build-standalone {doc['python']['release']}, in lib/harbor/python/. CPython's",
        "licence follows in full and is also in lib/harbor/python/lib/python3.13/LICENSE.txt.",
        "",
        "```",
        python_license.strip(),
        "```",
        "",
    ]
    if python_components:
        lines += [
            "python-build-standalone also builds third-party libraries into CPython. The licence of each",
            "is in python-licenses/ beside this file, unchanged from python/licenses/ in the full archives",
            f"of the same release ({doc['python']['release']}). The modules that use a library follow its name:",
            "",
        ]
        lines += [f"- {label}: python-licenses/{name}" for label, name, _ in python_components]
        lines.append("")
        lines += python_sources or []
    lines += ["## Models", "",
              "Not included in this package. Harbor downloads the ones a computer uses from",
              "Hugging Face, each under the licence named and the terms published with it:", ""]
    lines += [f"- {model['repo']}, {model['file']} (revision {model['revision']}): {model['license']}"
              for model in (*doc["models"], doc["embedding"], doc["selftest"])]
    if native:
        lines += [
            "",
            "## Compiled parts",
            "",
            "lib/harbor/layer-shell/ holds gtk4-layer-shell 1.3.0 (MIT), used where the distribution has none.",
            "A part of it comes from libwayland (MIT).",
            "lib/harbor/harbor-wl-helper is Harbor's own and is under Harbor's licence.",
            "Both have Wayland protocol definitions compiled in.",
            "Their notices are in native-licenses/ beside this file.",
            "",
        ]
    lines += [
        "",
        "## NVIDIA engine",
        "",
        "Not included in this package. Harbor offers llama.cpp's CUDA build and NVIDIA's runtime",
        f"libraries as a download on computers with an NVIDIA card ({doc['engine']['cuda']['license']}).",
        "",
        "## Python packages",
        "",
        "The service's dependencies are in lib/harbor/site-packages/, installed from",
        "requirements-linux-runtime.lock (beside this file). Each package's *.dist-info",
        "directory is kept there, with the licence files its wheel carries. Texts a wheel leaves out",
        "are in wheel-licenses/ beside this file.",
        "",
        *(wheels or []),
        "",
    ]
    return "\n".join(lines)


# -- assembly ---------------------------------------------------------------------------------

def _write(path: Path, text: str, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    os.chmod(path, mode)


def _write_bytes(path: Path, data: bytes, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    os.chmod(path, mode)


def _copy(source: Path, target: Path, mode: int = 0o644) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)
    os.chmod(target, mode)


EXTENSION_SUFFIXES = (".js", ".json", ".css", ".svg", ".xml")


def copy_tree(source: Path, dest: Path, suffixes: tuple[str, ...] = (".py",)) -> None:
    """Every file of one of linux/'s folders, caches and tests left out."""
    for path in sorted(source.rglob("*")):
        inside = path.relative_to(source)
        if any(part in ("__pycache__", "tests") or part.startswith(".") for part in inside.parts):
            continue
        if path.is_symlink() or not (path.is_file() or path.is_dir()):
            raise BuildError(f"refusing {path}: not a regular file")
        if path.is_file() and path.suffix in suffixes and not path.name.endswith("_check.py"):
            _copy(path, dest / inside, 0o755 if path.stat().st_mode & 0o111 else 0o644)


# The shell's package tree: its Python, and the data files its pages and kit load.
SHELL_SUFFIXES = {".py", ".css", ".svg", ".png", ".json"}
# Only for tests and for drawing pictures of the pages in CI.
SHELL_DEVELOPMENT_FILES = {"kit/fake.py", "kit/gallery.py", "kit/preview.py", "kit/shot.py"}
SHELL_DEVELOPMENT_NAMES = {"__pycache__", "tests", "fixtures"}


def ships_in_shell(relative: Path) -> bool:
    if relative.suffix not in SHELL_SUFFIXES or SHELL_DEVELOPMENT_NAMES & set(relative.parts):
        return False
    if relative.as_posix() in SHELL_DEVELOPMENT_FILES:
        return False
    # A page's scenes are pages/<id>/preview.py; a module of that name anywhere else is the page's own.
    return not (len(relative.parts) == 3 and relative.parts[0] == "pages" and relative.name == "preview.py")


def copy_shell(dest: Path, source: Path | None = None) -> None:
    source = source or LINUX / "harbor_shell"
    for path in sorted(source.rglob("*")):
        relative = path.relative_to(source)
        if path.is_file() and not path.is_symlink() and ships_in_shell(relative):
            _copy(path, dest / relative)


def copy_desktop_files(share: Path, version: str, build_time: datetime) -> None:
    """The menu entry (its Exec is filled in where it is installed), icons and metainfo."""
    _copy(HERE / f"{APP_ID}.desktop", share / "applications" / f"{APP_ID}.desktop")
    # Lets a press on an old notification start Harbor: the bus runs this, then passes the press on.
    _copy(HERE / f"{APP_ID}.service", share / "dbus-1" / "services" / f"{APP_ID}.service")
    metainfo = (HERE / f"{APP_ID}.metainfo.xml").read_text(encoding="utf-8")
    _write(share / "metainfo" / f"{APP_ID}.metainfo.xml",
           metainfo.replace("@VERSION@", version).replace("@DATE@", build_time.strftime("%Y-%m-%d")))
    icons = share / "icons" / "hicolor"
    for source in sorted((HERE / "icons").glob("*.png")):
        _copy(source, icons / f"{source.stem}x{source.stem}" / "apps" / f"{APP_ID}.png")
    _copy(HERE / "harbor-icon.svg", icons / "scalable" / "apps" / f"{APP_ID}.svg")
    _copy(HERE / "harbor-symbolic.svg", icons / "symbolic" / "apps" / f"{APP_ID}-symbolic.svg")


def copy_jail(lib: Path, source: Path = LINUX / "jail") -> None:
    """The sandbox's own program, and none of the checks that CI runs from beside it."""
    if (source / "harbor_jail.py").is_file():
        _copy(source / "harbor_jail.py", lib / "jail" / "harbor_jail.py")


def copy_native(native: Path, arch: str, lib: Path, doc: Path) -> None:
    """What native/build_native.py compiled, whoever ran it: the files are held to the sums in the
    repository here, not to what that build said of itself."""
    try:
        names = build_native.check(native, arch)
    except build_native.NativeError as error:
        raise BuildError(str(error)) from error
    for name in names:
        if name.startswith("licenses/"):
            _copy(native / name, doc / "native-licenses" / Path(name).name)
        else:
            _copy(native / name, lib / name, 0o755 if name == "harbor-wl-helper" else 0o644)


def compile_bytecode(python_dir: Path, stage: Path, folders: list[Path]) -> None:
    """Ship compiled Python, so a first start does not compile the whole service in a folder
    it may not write to. unchecked-hash: the files never change after the build, and no
    build time or path gets in. Only this CPU's own interpreter can make them."""
    subprocess.run([str(python_dir / "bin" / "python3"), "-I", "-B", "-m", "compileall", "-q", "-j", "0",
                    "--invalidation-mode", "unchecked-hash", "-s", str(stage), *map(str, folders)],
                   check=True, env=_pip_env())


def make_tarball(stage: Path, out: Path, mtime: int) -> str:
    """A reproducible tar.xz: sorted entries, fixed owner and time, normalised modes."""
    def entries(directory: Path):
        yield directory
        for child in sorted(directory.iterdir(), key=lambda p: p.name):
            if child.is_dir() and not child.is_symlink():
                yield from entries(child)
            else:
                yield child

    with tarfile.open(out, "w:xz", format=tarfile.PAX_FORMAT, preset=6) as tar:
        for path in entries(stage):
            info = tar.gettarinfo(str(path), arcname=str(Path(stage.name) / path.relative_to(stage)))
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            info.mtime = mtime
            if info.isreg():
                info.mode = 0o755 if info.mode & 0o100 else 0o644
                with open(path, "rb") as source:
                    tar.addfile(info, source)
            else:
                if info.isdir():
                    info.mode = 0o755
                tar.addfile(info)
    digest = fetch.sha256_file(out)
    Path(str(out) + ".sha256").write_text(f"{digest}  {out.name}\n")
    return digest


def build(*, arch: str, version: str, commit: str, build_time: datetime, out: Path,
          python_archive: Path, engine_archive: Path, lock: Lock, sources: list[str],
          repo: Path = REPO, requirements: Path = RUNTIME_LOCK,
          wheel_installer: Callable[..., None] = install_wheels, wheel_dir: Path | None = None,
          bytecode: Callable[[Path, Path, list[Path]], None] | None = None, llama_licenses: Path = LLAMA_LICENSE_SOURCE,
          python_licenses: Path = PYTHON_LICENSE_SOURCE, native: Path | None = None) -> tuple[Path, str]:
    if arch not in ARCHES:
        raise BuildError(f"unsupported architecture {arch}")
    check_archive(python_archive, lock.python_asset(arch))
    check_archive(engine_archive, lock.engine_asset(arch))
    # Before anything is unpacked: a Python or an engine whose licence set is not in the
    # repository stops here. Each text is read once, and those bytes are what the package gets.
    python_pin = (lock.doc["python"]["version"], lock.doc["python"]["release"])
    python_components = python_component_licences(python_pin, python_licenses)
    llama_licences = llama_vendored_licences(lock.doc["engine"]["tag"], llama_licenses)
    if not requirements.is_file():
        raise BuildError(f"missing {requirements}")
    out.mkdir(parents=True, exist_ok=True)
    name = f"harbor-linux-{version}-{arch}"
    tarball = out / f"{name}.tar.xz"
    with tempfile.TemporaryDirectory(dir=out) as scratch:
        stage = Path(scratch) / name
        lib = stage / "lib" / "harbor"
        lib.mkdir(parents=True)

        _copy(LINUX / "bin" / "harbor", stage / "bin" / "harbor", 0o755)
        copy_shell(lib / "shell" / "harbor_shell")
        copy_tree(LINUX / "doctor" / "harbor_doctor", lib / "shell" / "harbor_doctor")
        copy_jail(lib)
        if (LINUX / "gnome-extension").is_dir():
            copy_tree(LINUX / "gnome-extension", lib / "gnome-extension", EXTENSION_SUFFIXES)
        if native is not None:
            copy_native(native, arch, lib, stage / "share" / "doc" / "harbor")
        copy_sources(repo, sources, lib / "backend")
        if not (lib / "backend" / "service" / "main.py").is_file():
            raise BuildError("service/main.py is not among the packaged sources")
        _write(lib / "build-info.json", json.dumps({
            "version": version, "commit": commit, "arch": arch,
            "build_time": build_time.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "engine": lock.doc["engine"]["tag"], "model": lock.model_id,
        }, indent=2, sort_keys=True) + "\n")

        unpack_single_root(python_archive, lib / "python", "python")
        if not (lib / "python" / "bin" / "python3").exists():
            raise BuildError("the Python archive has no bin/python3")
        unpack_single_root(engine_archive, lib / "engine", lock.engine_root)
        if not (lib / "engine" / lock.engine_server).is_file():
            raise BuildError(f"the engine archive has no {lock.engine_server}")
        wrong = engine_files.keep_only_needed(lib / "engine", arch)
        if wrong:
            raise BuildError("the engine archive " + "; ".join(wrong))
        site = lib / "site-packages"
        site.mkdir()
        wheel_installer(python_dir=lib / "python", arch=arch, requirements=requirements,
                        target=site, wheel_dir=wheel_dir)

        wheels, missing = wheel_licences.survey(site)
        if missing:
            raise BuildError("licence records are incomplete: " + "; ".join(missing))

        share = stage / "share"
        _copy(LINUX / "engine.lock.json", share / "harbor" / "engine.lock.json")
        copy_desktop_files(share, version, build_time)
        doc = share / "doc" / "harbor"
        _copy(repo / "LICENSE", doc / "LICENSE")
        _copy(requirements, doc / "requirements-linux-runtime.lock")
        _copy(LINUX / "README.md", doc / "README.md")
        engine_license_path = lib / "engine" / "LICENSE"
        if not engine_license_path.is_file():
            raise BuildError("the engine archive has no LICENSE")
        engine_license = engine_license_path.read_text(encoding="utf-8", errors="replace")
        python_license_path = lib / "python" / "lib" / "python3.13" / "LICENSE.txt"
        if not python_license_path.is_file():
            raise BuildError("the Python archive has no lib/python3.13/LICENSE.txt")
        python_license = python_license_path.read_text(encoding="utf-8", errors="replace")
        _copy(engine_license_path, doc / "llama.cpp" / "LICENSE")
        for name, data in llama_licences.items():
            _write_bytes(doc / "llama.cpp" / name, data)
        for _, name, data in python_components:
            _write_bytes(doc / "python-licenses" / name, data)
        _write(doc / "THIRD-PARTY-NOTICES.md", third_party_notices(
            lock, engine_license, python_license, llama_licences, python_components,
            python_source_notes(python_pin, commit), wheel_licences.notice_lines(wheels), native is not None))
        for record in wheels:
            for path in record["added"]:
                _copy(path, doc / "wheel-licenses" / record["name"] / path.name)
        _copy(LINUX / "packaging" / "install.sh", stage / "install.sh", 0o755)

        if bytecode is not None:
            bytecode(lib / "python", stage, [lib / "python" / "lib", lib / "site-packages", lib / "backend"])
        digest = make_tarball(stage, tarball, int(build_time.timestamp()))
    return tarball, digest


def repo_version(repo: Path = REPO) -> str:
    """Where the Mac build reads it (build-support/pipeline.py)."""
    return json.loads((repo / "build-support" / "toolchain.json").read_text())["version"]


def _build_time(value: str | None) -> datetime:
    if value:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    epoch = os.environ.get("SOURCE_DATE_EPOCH")
    if epoch:
        return datetime.fromtimestamp(int(epoch), timezone.utc)
    return datetime.now(timezone.utc).replace(microsecond=0)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--arch", required=True, choices=ARCHES)
    parser.add_argument("--version")
    parser.add_argument("--commit", required=True)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--python-archive", type=Path)
    parser.add_argument("--engine-archive", type=Path)
    parser.add_argument("--wheel-dir", type=Path)
    parser.add_argument("--native", type=Path, required=True, help="the files folder native/build_native.py filled")
    parser.add_argument("--build-time", help="ISO-8601; default SOURCE_DATE_EPOCH, else now")
    args = parser.parse_args(argv)
    try:
        check_checkout(REPO, args.commit)
        lock = load(LINUX / "engine.lock.json")
        out = args.out.absolute()
        cache = out / ".downloads"
        python_archive = obtain(lock.python_asset(args.arch), args.python_archive, cache, lock)
        engine_archive = obtain(lock.engine_asset(args.arch), args.engine_archive, cache, lock)
        tarball, digest = build(
            arch=args.arch, version=args.version or repo_version(), commit=args.commit,
            build_time=_build_time(args.build_time), out=out, python_archive=python_archive,
            engine_archive=engine_archive, lock=lock, sources=service_files(REPO),
            wheel_dir=args.wheel_dir, native=args.native,
            bytecode=compile_bytecode if platform.system() == "Linux" and host_arch() == args.arch else None)
    except (BuildError, fetch.FetchError, ValueError, OSError, tarfile.TarError,
            subprocess.CalledProcessError) as error:
        print(f"build_tarball: {error}", file=sys.stderr)
        return 1
    print(f"{digest}  {tarball}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
