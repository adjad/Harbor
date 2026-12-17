#!/usr/bin/env python3
"""Builds Harbor's own compiled parts, from sources and tools that are all pinned.

    python3 linux/packaging/native/build_native.py --out DIR

DIR/files gets harbor-wl-helper (linux/wl-helper), gtk4-layer-shell for the distributions that
do not package it, and their licence texts. Everything is compiled in a container named by its
digest, with Ubuntu's archive as it was on one day, from a source archive whose SHA-256 is in
pins.json. The result must be what SHA256SUMS.<arch> says, or this fails.

A changed source, tool or pin changes the sums. Then, in the same pull request: run this on each
processor (or take the workflow's harbor-native-<arch> artifact), see that two separate runs give
the same sums, and commit DIR/SHA256SUMS as SHA256SUMS.<arch> with a line on what changed.

    --apt-mirror MIRROR   keep Ubuntu's packages here between runs

The compiler and libraries come from Ubuntu's archive in two steps. When MIRROR is empty, a first
container copies that day's signed package lists and the packages the build needs into it; that
is the only step that uses the network. The build itself always runs in a container with no
network, reading MIRROR as an archive, and apt there checks it all against the Ubuntu keys in the
pinned image. Each suite's InRelease, the signed file every list and package is checked against,
must also have the SHA-256 that pins.json names, so a kept MIRROR is that day's and no other. A
kept MIRROR lets the build run while Ubuntu's archive is down, and one that is not Ubuntu's own,
or not that day's, stops the build."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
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


def load_pins() -> dict:
    return json.loads((HERE / "pins.json").read_text())


def check_mirror(mirror: Path, pins: dict) -> None:
    """The kept or fetched copy holds exactly the suites pins.json names, each with its pinned InRelease."""
    want = pins["inrelease"]
    have = sorted(path.name for path in (mirror / "dists").iterdir()) if (mirror / "dists").is_dir() else []
    if have != sorted(want):
        raise NativeError(f"{mirror} holds the suites {have}, not {sorted(want)}; remove it to fetch again")
    for suite, digest in want.items():
        path = mirror / "dists" / suite / "InRelease"
        if path.is_symlink() or not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise NativeError(f"{path} is not the InRelease pins.json names for {suite}; remove {mirror} to fetch again")


def docker(image: str, step: str, mounts: dict[str, tuple[Path | str, str]], env: dict[str, str] | None = None,
           network: bool = False) -> list[str]:
    """The `docker run` for one inside.sh step. Only "fetch" may use the network."""
    command = ["docker", "run", "--rm"]
    if not network:
        command += ["--network", "none"]
    for name, value in (env or {}).items():
        command += ["-e", f"{name}={value}"]
    for inside, (outside, mode) in mounts.items():
        command += ["-v", f"{outside}:{inside}:{mode}"]
    owner = f"{os.getuid()}:{os.getgid()}"
    writable = " ".join(inside for inside, (_, mode) in mounts.items() if mode == "rw")
    return command + [image, "sh", "-c", f"sh /repo/linux/packaging/native/inside.sh {step} && chown -R {owner} {writable}"]


def fetch(pins: dict, mirror: Path) -> None:
    """Fills an empty `mirror` from Ubuntu's archive. Nothing is left in it when that fails."""
    print(f"build_native: fetching Ubuntu's {pins['snapshot']} packages into {mirror}", flush=True)
    try:
        subprocess.run(docker(pins["image"], "fetch", {"/repo": (REPO, "ro"), "/ca.crt": (CERTIFICATES, "ro"),
                                                       "/mirror": (mirror, "rw")},
                              env={"SNAPSHOT": pins["snapshot"]}, network=True), check=True)
    except BaseException:
        shutil.rmtree(mirror, ignore_errors=True)
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--apt-mirror", type=Path)
    args = parser.parse_args(argv)
    pins, arch = load_pins(), platform.machine()
    out = args.out.resolve()
    mirror = (args.apt_mirror or out.with_name(f"{out.name}-apt-mirror")).resolve()
    try:
        out.mkdir(parents=True)     # a folder with something in it already would be checked as built here
        archive = source(pins["gtk4-layer-shell"], out / "source.tar.gz")
        if mirror.is_dir() and any(mirror.iterdir()):
            print(f"build_native: using the Ubuntu packages kept in {mirror}; apt checks them against Ubuntu's keys",
                  flush=True)
        else:
            mirror.mkdir(parents=True, exist_ok=True)
            fetch(pins, mirror)
        check_mirror(mirror, pins)
        subprocess.run(docker(pins["image"], "build", {"/repo": (REPO, "ro"), "/source.tar.gz": (archive, "ro"),
                                                       "/mirror": (mirror, "ro"), "/out": (out, "rw")}),
                       check=True)
        archive.unlink()
        if args.apt_mirror is None:
            shutil.rmtree(mirror)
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
