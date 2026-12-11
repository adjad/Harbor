#!/usr/bin/env python3
"""Builds Harbor's own compiled parts, from sources and tools that are all pinned.

    python3 linux/packaging/native/build_native.py --out DIR

DIR/files gets harbor-wl-helper (linux/wl-helper), gtk4-layer-shell for the distributions that
do not package it, and their licence texts. Everything is compiled in a container named by its
digest, with Ubuntu's archive as it was on one day, from a source archive whose SHA-256 is in
pins.json. The result must be what SHA256SUMS.<arch> says, or this fails.

A changed source, tool or pin changes the sums. Then, in the same pull request: run this on each
processor (or take the workflow's harbor-native-<arch> artifact), see that two separate runs give
the same sums, and commit DIR/SHA256SUMS as SHA256SUMS.<arch> with a line on what changed."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import urllib.request

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
CERTIFICATES = "/etc/ssl/certs/ca-certificates.crt"


class NativeError(RuntimeError):
    pass


def sums(files: Path) -> dict[str, str]:
    """Every file under `files` and its SHA-256. A link or anything else odd is refused."""
    found = {}
    for path in sorted(files.rglob("*")):
        if path.is_symlink() or not (path.is_file() or path.is_dir()):
            raise NativeError(f"{path} is not a regular file")
        if path.is_file():
            found[path.relative_to(files).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return found


def written(found: dict[str, str]) -> str:
    return "".join(f"{digest}  {name}\n" for name, digest in sorted(found.items()))


def committed(arch: str, folder: Path = HERE) -> dict[str, str]:
    path = folder / f"SHA256SUMS.{arch}"
    if not path.is_file():
        raise NativeError(f"{path.name} is not in the repository: these parts have no approved build for {arch}")
    return {name: digest for digest, name in (line.split("  ", 1) for line in path.read_text().splitlines())}


def check(files: Path, arch: str, folder: Path = HERE) -> dict[str, str]:
    """The files are exactly the committed ones: no other, none missing, every byte the same."""
    want, have = committed(arch, folder), sums(files)
    wrong = sorted(name for name in want.keys() | have.keys() if want.get(name) != have.get(name))
    if wrong:
        raise NativeError(f"these are not the files SHA256SUMS.{arch} names: {', '.join(wrong)}")
    return want


def source(pin: dict, into: Path) -> Path:
    with urllib.request.urlopen(pin["url"], timeout=120) as answer:
        data = answer.read(20_000_000)
    if hashlib.sha256(data).hexdigest() != pin["sha256"]:
        raise NativeError(f"{pin['url']} is not the pinned source")
    into.write_bytes(data)
    return into


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    pins, arch = json.loads((HERE / "pins.json").read_text()), platform.machine()
    out = args.out.resolve()
    try:
        out.mkdir(parents=True)     # a folder with something in it already would be checked as built here
        archive = source(pins["gtk4-layer-shell"], out / "source.tar.gz")
        subprocess.run(["docker", "run", "--rm", "-e", f"SNAPSHOT={pins['snapshot']}",
                        "-v", f"{REPO}:/repo:ro", "-v", f"{archive}:/source.tar.gz:ro",
                        "-v", f"{CERTIFICATES}:/ca.crt:ro", "-v", f"{out}:/out", pins["image"],
                        "sh", "-c", f"sh /repo/linux/packaging/native/inside.sh && chown -R {os.getuid()}:{os.getgid()} /out"],
                       check=True)
        archive.unlink()
        text = written(sums(out / "files"))
        (out / "SHA256SUMS").write_text(text)
        print(text, end="", flush=True)
        check(out / "files", arch)
    except (NativeError, OSError, subprocess.CalledProcessError) as error:
        print(f"build_native: {error}", file=sys.stderr)
        return 1
    print(f"These are the files SHA256SUMS.{arch} names.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
