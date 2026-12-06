#!/usr/bin/env python3
"""Check again what build_tarball.py records about the Linux package's Python licences.

    check_python_licences.py [--archive-dir DIR]

For the Python that linux/engine.lock.json pins, against the upstream files themselves:

- each "pgo+lto-full" archive named in PYTHON_LICENSE_ARCHIVES still has its recorded SHA-256;
- the licence files that archive's python/PYTHON.json names for its modules are exactly the set
  in PYTHON_COMPONENT_LICENSES, and each has its recorded SHA-256 in the archive's
  python/licenses/ and in linux/packaging/python-licenses;
- each source address the package's notices give (PYTHON_SOURCES) still answers, and each
  source archive among them still has its recorded SHA-256.

Every problem is listed and the exit code is 1 if there is one. The two archives are about
100 MB each and the sources about 60 MB together. An archive already in --archive-dir with the
recorded SHA-256 is not downloaded again. Nothing is unpacked or run from a download: the
archives are read as a stream. Reading them needs Python 3.14 or the zstd command.
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import http.client
import json
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable, Iterator
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_tarball  # noqa: E402  (puts linux/ on the path)
from harbor_shell import fetch  # noqa: E402
from harbor_shell.lock import Lock, load  # noqa: E402

ATTEMPTS = 3
MAX_DOWNLOAD = 1 << 30      # no recorded file is near this; a body that reaches it is not one of them
MAX_MEMBER = 16 << 20       # PYTHON.json is about 130 kB and the longest licence text about 100 kB


class CheckError(RuntimeError):
    pass


# -- downloads --------------------------------------------------------------------------------

def _open(url: str, urlopen: Callable):
    if not url.startswith("https://"):
        raise CheckError(f"{url}: not an HTTPS address")
    request = urllib.request.Request(url, headers={"User-Agent": "harbor-linux"})
    try:
        response = urlopen(request, fetch.READ_TIMEOUT)
    except urllib.error.HTTPError as error:
        raise CheckError(f"{url}: HTTP {error.code}") from None
    except (urllib.error.URLError, OSError, fetch.FetchError) as error:
        raise CheckError(f"{url}: {error}") from None
    status = getattr(response, "status", 200)
    if status != 200:
        response.close()
        raise CheckError(f"{url}: HTTP {status}")
    return response


def _body_sha256(url: str, urlopen: Callable, sink=None) -> str:
    """The SHA-256 of what `url` serves, written to `sink` as it arrives when one is given.
    A body that ends before the length the server announced is a failed download, not a file."""
    digest, size = hashlib.sha256(), 0
    with _open(url, urlopen) as response:
        announced = getattr(response, "headers", None)
        announced = announced.get("Content-Length") if announced is not None else None
        while True:
            try:
                block = response.read(fetch.CHUNK)
            except (OSError, http.client.HTTPException) as error:
                raise CheckError(f"{url}: {error!r}") from None
            if not block:
                if announced is not None and announced.strip().isdigit() and int(announced) != size:
                    raise CheckError(f"{url}: the download ended after {size} of {int(announced)} bytes")
                return digest.hexdigest()
            size += len(block)
            if size > MAX_DOWNLOAD:
                raise CheckError(f"{url}: more than {MAX_DOWNLOAD} bytes")
            digest.update(block)
            if sink is not None:
                sink.write(block)


def _retrying(action: Callable[[], str], sleep: Callable[[float], None]) -> str:
    """A mirror that fails once is tried again; the last failure is the one reported."""
    for attempt in range(1, ATTEMPTS + 1):
        try:
            return action()
        except CheckError:
            if attempt == ATTEMPTS:
                raise
            sleep(5 * attempt)
    raise AssertionError("unreachable")


def served_sha256(url: str, urlopen: Callable, sleep: Callable[[float], None] = time.sleep) -> str:
    return _retrying(lambda: _body_sha256(url, urlopen), sleep)


def download(url: str, dest: Path, urlopen: Callable,
             sleep: Callable[[float], None] = time.sleep) -> str:
    """Save what `url` serves as `dest` and return its SHA-256."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    partial = dest.with_name(dest.name + ".partial")

    def once() -> str:
        with open(partial, "wb") as sink:
            return _body_sha256(url, urlopen, sink)

    try:
        digest = _retrying(once, sleep)
    except CheckError:
        partial.unlink(missing_ok=True)
        raise
    partial.replace(dest)
    return digest


def answers(url: str, urlopen: Callable, sleep: Callable[[float], None] = time.sleep) -> None:
    """Raise unless `url` answers with HTTP 200. The body is not read."""
    def once() -> str:
        _open(url, urlopen).close()
        return ""

    _retrying(once, sleep)


# -- the full archives ------------------------------------------------------------------------

def _zstd_module():
    try:
        from compression import zstd
    except ImportError:
        return None
    return zstd


@contextlib.contextmanager
def open_zstd(path: Path) -> Iterator:
    """The decompressed bytes of a .zst file as a stream: Python 3.14's own reader, else the
    zstd command."""
    zstd = _zstd_module()
    if zstd is not None:
        with zstd.open(path, "rb") as stream:
            yield stream
        return
    tool = shutil.which("zstd")
    if tool is None:
        raise CheckError("reading a .tar.zst archive needs Python 3.14 or the zstd command")
    process = subprocess.Popen([tool, "-dc", "--", str(path)], stdout=subprocess.PIPE)
    try:
        yield process.stdout
        # tarfile stops at the end-of-archive mark; take the rest so zstd ends on its own.
        while process.stdout.read(fetch.CHUNK):
            pass
    except BaseException:
        process.kill()
        raise
    finally:
        process.stdout.close()
        code = process.wait()
    if code != 0:
        raise CheckError(f"{path.name}: zstd ended with exit code {code}")


def _member_bytes(tar: tarfile.TarFile, member: tarfile.TarInfo) -> bytes:
    if member.size > MAX_MEMBER:
        raise CheckError(f"{member.name}: {member.size} bytes, more than a licence or PYTHON.json takes")
    return tar.extractfile(member).read()


def read_full_archive(stream) -> tuple[dict, dict[str, str]]:
    """(PYTHON.json, {file name: SHA-256} of python/licenses/) from the tar stream of a full
    archive. Members are read in memory; nothing is written or unpacked."""
    python_json, licences = None, {}
    try:
        with tarfile.open(fileobj=stream, mode="r|") as tar:
            for member in tar:
                if not member.isreg():
                    continue
                parts = member.name.split("/")
                if parts == ["python", "PYTHON.json"]:
                    python_json = _member_bytes(tar, member)
                elif len(parts) == 3 and parts[:2] == ["python", "licenses"]:
                    licences[parts[2]] = hashlib.sha256(_member_bytes(tar, member)).hexdigest()
    except (tarfile.TarError, EOFError, OSError) as error:
        raise CheckError(f"not a readable archive: {error}") from None
    if python_json is None:
        raise CheckError("no python/PYTHON.json in the archive")
    try:
        return json.loads(python_json), licences
    except ValueError as error:
        raise CheckError(f"python/PYTHON.json: {error}") from None


def named_licences(python_json: dict) -> dict[str, set[str]]:
    """{licence file name: the modules that name it}, for the interpreter core and every
    extension module of the build. CPython's own licence is named at the top of PYTHON.json
    instead and is not part of this set."""
    try:
        info = python_json["build_info"]
        entries = [("core", info.get("core") or {})]
        entries += [(module, variant) for module, variants in info["extensions"].items()
                    for variant in variants]
        named: dict[str, set[str]] = {}
        for module, entry in entries:
            for path in entry.get("license_paths") or []:
                folder, _, name = path.rpartition("/")
                if folder != "licenses" or not name:
                    raise CheckError(f"PYTHON.json names a licence outside licenses/: {path}")
                named.setdefault(name, set()).add(module)
        return named
    except (KeyError, TypeError, AttributeError) as error:
        raise CheckError(f"PYTHON.json is not laid out as expected: {error!r}") from None


def archive_problems(python_json: dict, licences: dict[str, str],
                     pinned: dict[str, tuple[str, str]]) -> list[str]:
    """What a full archive's contents say against the recorded set; empty when they agree."""
    named = named_licences(python_json)
    problems = []
    for name in sorted(set(named) - set(pinned)):
        problems.append(f"{name} is named by {', '.join(sorted(named[name]))} and is not in "
                        "PYTHON_COMPONENT_LICENSES")
    for name in sorted(set(pinned) - set(named)):
        problems.append(f"{name} is in PYTHON_COMPONENT_LICENSES and no module names it")
    for name, (_, sha256) in sorted(pinned.items()):
        if name not in licences:
            problems.append(f"python/licenses/{name} is not in the archive")
        elif licences[name] != sha256:
            problems.append(f"python/licenses/{name} has SHA-256 {licences[name]}, recorded {sha256}")
    return problems


# -- the whole check --------------------------------------------------------------------------

def check(lock: Lock, archive_dir: Path, *, urlopen: Callable | None = None,
          opener: Callable | None = None, sleep: Callable[[float], None] | None = None,
          report: Callable[[str], None] = print) -> list[str]:
    """Every problem found, each a line naming what differs; `report` gets a line per check."""
    urlopen = urlopen or fetch._default_urlopen
    opener = opener or open_zstd
    sleep = sleep or time.sleep
    python = lock.doc["python"]
    pin = (python["version"], python["release"])
    where = f"Python {pin[0]} build {pin[1]}"
    problems: list[str] = []

    def failed(text: str) -> None:
        problems.append(text)
        report(f"FAIL  {text}")

    tables = {"PYTHON_COMPONENT_LICENSES": build_tarball.PYTHON_COMPONENT_LICENSES,
              "PYTHON_LICENSE_ARCHIVES": build_tarball.PYTHON_LICENSE_ARCHIVES,
              "PYTHON_SOURCES": build_tarball.PYTHON_SOURCES}
    absent = [name for name, table in tables.items() if pin not in table]
    if absent:
        failed(f"engine.lock.json pins {where}, which {', '.join(absent)} in build_tarball.py "
               f"{'does' if len(absent) == 1 else 'do'} not record")
        return problems
    pinned = build_tarball.PYTHON_COMPONENT_LICENSES[pin]

    try:
        build_tarball.python_component_licences(pin, build_tarball.PYTHON_LICENSE_SOURCE)
        report(f"ok    linux/packaging/python-licenses holds the {len(pinned)} recorded texts")
    except build_tarball.BuildError as error:
        failed(str(error))

    archives = build_tarball.PYTHON_LICENSE_ARCHIVES[pin]
    for arch in sorted(set(python["assets"]) - set(archives)):
        failed(f"PYTHON_LICENSE_ARCHIVES names no full archive for {arch}")
    for arch, (name, sha256) in sorted(archives.items()):
        url = python["base_url"] + quote(name)
        path = archive_dir / name
        try:
            if path.is_file() and not path.is_symlink() and fetch.sha256_file(path) == sha256:
                report(f"ok    {name} was already here with the recorded SHA-256")
            else:
                digest = download(url, path, urlopen, sleep)
                if digest != sha256:
                    failed(f"{url} has SHA-256 {digest}, PYTHON_LICENSE_ARCHIVES records {sha256}")
                    continue
                report(f"ok    {name} has the recorded SHA-256")
            with opener(path) as stream:
                python_json, licences = read_full_archive(stream)
            found = archive_problems(python_json, licences, pinned)
        except CheckError as error:
            failed(f"{name}: {error}")
            continue
        for text in found:
            failed(f"{name}: {text}")
        if not found:
            report(f"ok    {name} names exactly the {len(pinned)} recorded licences, each with its "
                   "recorded SHA-256")
        unnamed = sorted(set(licences) - set(pinned))
        if unnamed:
            report(f"note  {name} also has, named by no module: {', '.join(unnamed)}")

    for key, source in sorted(build_tarball.PYTHON_SOURCES[pin].items()):
        try:
            if isinstance(source, str):
                answers(source, urlopen, sleep)
                report(f"ok    {source} answers")
                continue
            _, url, sha256 = source
            digest = served_sha256(url, urlopen, sleep)
            if digest != sha256:
                failed(f"{url} has SHA-256 {digest}, PYTHON_SOURCES records {sha256}")
            else:
                report(f"ok    {url} has the recorded SHA-256")
        except CheckError as error:
            failed(f"PYTHON_SOURCES[{key!r}]: {error}. The package's notices give this address; "
                   "if it is gone for good, record another address that serves the same file.")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--archive-dir", type=Path,
                        help="where the full archives are kept; default a folder removed afterwards")
    args = parser.parse_args(argv)
    try:
        lock = load(build_tarball.LINUX / "engine.lock.json")
        if args.archive_dir is not None:
            problems = check(lock, args.archive_dir.absolute())
        else:
            with tempfile.TemporaryDirectory() as scratch:
                problems = check(lock, Path(scratch))
    except (CheckError, ValueError, OSError) as error:
        print(f"check_python_licences: {error}", file=sys.stderr)
        return 1
    if problems:
        print(f"check_python_licences: {len(problems)} problem(s), listed above", file=sys.stderr)
        return 1
    print("check_python_licences: everything recorded still holds")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
