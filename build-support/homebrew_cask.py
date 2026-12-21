#!/usr/bin/env python3
"""Fill Casks/harbor.rb from a release ZIP: version, build number and SHA-256.

Stdlib only. Reads the template (the checked-in cask, which keeps placeholders),
replaces each placeholder exactly once and refuses anything left over, so a
half-filled cask is never written.
"""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = ROOT / "Casks/harbor.rb"
PLACEHOLDERS = ("__VERSION__", "__BUILD__", "__SHA256__")
# Homebrew's names for the macOS releases Harbor could require (toolchain.json minimum_macos).
MACOS_SYMBOLS = {"13": "ventura", "14": "sonoma", "15": "sequoia", "26": "tahoe"}


class CaskError(RuntimeError):
    pass


def macos_symbol(minimum_macos: str) -> str:
    major = minimum_macos.split(".", 1)[0]
    if major not in MACOS_SYMBOLS:
        raise CaskError(f"No Homebrew macOS name for minimum_macos {minimum_macos!r}")
    return MACOS_SYMBOLS[major]


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def render(template: str, *, version: str, build_number: str, sha256: str,
           minimum_macos: str | None = None) -> str:
    if not re.fullmatch(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)", version):
        raise CaskError(f"Invalid version: {version!r}")
    if not re.fullmatch(r"[1-9]\d{0,5}", build_number):
        raise CaskError(f"Invalid build number: {build_number!r}")
    if not re.fullmatch(r"[0-9a-f]{64}", sha256):
        raise CaskError("sha256 must be 64 lowercase hex characters")
    for placeholder in PLACEHOLDERS:
        if template.count(placeholder) != 1:
            raise CaskError(f"Template must hold {placeholder} exactly once")
    if minimum_macos is not None:
        expected = f'depends_on macos: ">= :{macos_symbol(minimum_macos)}"'
        if expected not in template:
            raise CaskError(f"Cask does not say {expected} (toolchain minimum_macos {minimum_macos})")
    text = (template.replace("__VERSION__", version).replace("__BUILD__", build_number)
            .replace("__SHA256__", sha256))
    if re.search(r"__[A-Z0-9]+__", text):
        raise CaskError("Unfilled placeholder left in the cask")
    return text


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fill the Harbor Homebrew cask for a release")
    parser.add_argument("--archive", type=Path, required=True, help="the release app ZIP")
    parser.add_argument("--version", required=True)
    parser.add_argument("--build-number", required=True)
    parser.add_argument("--minimum-macos", default=None)
    parser.add_argument("--template", type=Path, default=TEMPLATE)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if not args.archive.is_file() or args.archive.stat().st_size == 0:
            raise CaskError(f"Release archive not found or empty: {args.archive}")
        text = render(args.template.read_text(encoding="utf-8"), version=args.version,
                      build_number=args.build_number, sha256=sha256_file(args.archive),
                      minimum_macos=args.minimum_macos)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text, encoding="utf-8")
    except (CaskError, OSError) as exc:
        print(f"CASK ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
