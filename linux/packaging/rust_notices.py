#!/usr/bin/env python3
"""Writes RUST-PACKAGES.txt for a wheel built from Rust: every package its own list (sboms/*.json) names,
with the licence files that package was published with. Run it by hand after an update:

    python3 linux/packaging/rust_notices.py SBOM.json linux/packaging/wheel-licenses/<package>/RUST-PACKAGES.txt

Each package is fetched from crates.io and held to the checksum in crates.io's index. Nothing from it runs.
The build itself only reads the result (wheel_licences.py), and stops when a package is not in it.
"""
from __future__ import annotations

import hashlib
import io
import json
import re
import sys
import tarfile
import urllib.request
from pathlib import Path

import wheel_licences

LIMIT = 40 << 20


def _get(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "licence-notices (python-urllib)"})
    with urllib.request.urlopen(request, timeout=60) as answer:
        data = answer.read(LIMIT + 1)
    if len(data) > LIMIT:
        raise SystemExit(f"{url} is larger than expected")
    return data


def _index(name: str) -> str:
    low = name.lower()
    folder = {1: "1", 2: "2", 3: f"3/{low[0]}"}.get(len(low), f"{low[:2]}/{low[2:4]}")
    return f"https://index.crates.io/{folder}/{low}"


def texts(name: str, version: str) -> dict[str, str]:
    """{file name: text} of the licence files at the top of a published package."""
    rows = [json.loads(line) for line in _get(_index(name)).splitlines() if line.strip()]
    said = next(row["cksum"] for row in rows if row["vers"] == version)
    data = _get(f"https://static.crates.io/crates/{name}/{name}-{version}.crate")
    if hashlib.sha256(data).hexdigest() != said:
        raise SystemExit(f"{name} {version} is not what the index says")
    found = {}
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        for member in tar.getmembers():
            parts = member.name.split("/")
            if len(parts) == 2 and member.isfile() and re.search(r"licen[cs]e|copying|notice|copyright", parts[1], re.I):
                found[parts[1]] = tar.extractfile(member).read().decode("utf-8", errors="replace").strip()
    return found


def main() -> int:
    packages = wheel_licences.rust_packages(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")))
    texts_of: dict[str, list[str]] = {}
    out = ["The Rust packages this wheel was built from, and the licence files each was published with.",
           "Written by linux/packaging/rust_notices.py from the list in the wheel.", ""]
    bare = []
    for name, version, licence in packages:
        out.append(wheel_licences.rust_line(name, version, licence))
        found = texts(name, version)
        if not found:
            bare.append(f"{name} {version} ({licence})")
        for file, text in sorted(found.items()):
            texts_of.setdefault(text, []).append(f"{name} {version}: {file}")
    if bare:
        out += ["", "Published without a licence file of its own; its licence is the one named in the list above:", *bare]
    for text, places in texts_of.items():
        out += ["", "=" * 78, *places, "-" * 78, text]
    Path(sys.argv[2]).parent.mkdir(parents=True, exist_ok=True)
    Path(sys.argv[2]).write_text("\n".join(out) + "\n", encoding="utf-8")
    print(f"{len(packages)} packages, {len(texts_of)} different texts, without a file: {bare}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
