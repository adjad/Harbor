#!/usr/bin/env python3
"""Generate an EdDSA-signed Sparkle 2.x appcast.xml for a Harbor macOS release.

Stdlib only (pure RFC 8032 Ed25519 over ``hashlib.sha512``): zero third-party
dependencies and safe in offline/sandboxed test environments.

Reads the Ed25519 private key from ``HARBOR_SPARKLE_EDDSA_KEY`` (never via CLI
argv in CI, never logged) and signs the exact release ZIP bytes so Sparkle
verifies the archive against ``SUPublicEDKey`` in ``Harbor.app/Contents/Info.plist``.

With ``--sign-update PATH`` (or ``auto``, which looks for the copy SwiftPM unpacks
with Sparkle.framework) the signature comes from Sparkle's own ``sign_update``
tool instead. The key then reaches it on stdin (``--ed-key-file -``), never as an
argument or a file; with ``--keychain`` and no key in the environment,
``sign_update`` reads the maintainer's login Keychain itself. ``auto`` hands
``sign_update`` only a plain 32-byte seed (the one form it reads) and uses the
built-in signer for a 64-byte keypair or a PKCS#8 PEM, or when ``sign_update``
fails. Whatever signs, when the key is in the environment the signature is checked
against its public key before the appcast is written.
"""
from __future__ import annotations

import argparse
import base64
from datetime import datetime, timezone
from email.utils import format_datetime
import hashlib
import os
from pathlib import Path
import re
import subprocess
import sys
import xml.etree.ElementTree as ET


SPARKLE_NS = "http://www.andymatuschak.org/xml-namespaces/sparkle"
DC_NS = "http://purl.org/dc/elements/1.1/"
ENV_PRIVATE_KEY = "HARBOR_SPARKLE_EDDSA_KEY"


class AppcastError(RuntimeError):
    pass


# --- Pure-stdlib RFC 8032 Ed25519 -------------------------------------------

_P = 2**255 - 19
_L = 2**252 + 27742317777372353535851937790883648493
_D = (-121665 * pow(121666, -1, _P)) % _P
_I = pow(2, (_P - 1) // 4, _P)
_GY = (4 * pow(5, -1, _P)) % _P


def _xrecover(y: int) -> int:
    xx = (y * y - 1) * pow(_D * y * y + 1, -1, _P) % _P
    x = pow(xx, (_P + 3) // 8, _P)
    if (x * x - xx) % _P != 0:
        x = (x * _I) % _P
    if x % 2 != 0:
        x = _P - x
    return x


_GX = _xrecover(_GY)
_G = (_GX, _GY, 1, (_GX * _GY) % _P)
_NEUTRAL = (0, 1, 1, 0)


def _point_add(p: tuple[int, int, int, int], q: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    x1, y1, z1, t1 = p
    x2, y2, z2, t2 = q
    a = ((y1 - x1) * (y2 - x2)) % _P
    b = ((y1 + x1) * (y2 + x2)) % _P
    c = (2 * _D * t1 * t2) % _P
    d = (2 * z1 * z2) % _P
    e = (b - a) % _P
    f = (d - c) % _P
    g = (d + c) % _P
    h = (b + a) % _P
    return ((e * f) % _P, (g * h) % _P, (f * g) % _P, (e * h) % _P)


def _point_mul(scalar: int, point: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    acc = _NEUTRAL
    cur = point
    while scalar > 0:
        if scalar & 1:
            acc = _point_add(acc, cur)
        cur = _point_add(cur, cur)
        scalar >>= 1
    return acc


def _encode_point(point: tuple[int, int, int, int]) -> bytes:
    x, y, z, _ = point
    zi = pow(z, -1, _P)
    x = (x * zi) % _P
    y = (y * zi) % _P
    bits = y | ((x & 1) << 255)
    return bits.to_bytes(32, "little")


def _decode_point(raw: bytes) -> tuple[int, int, int, int]:
    if len(raw) != 32:
        raise AppcastError("Invalid Ed25519 point length")
    val = int.from_bytes(raw, "little")
    y = val & ((1 << 255) - 1)
    sign = (val >> 255) & 1
    if y >= _P:
        raise AppcastError("Invalid Ed25519 point encoding")
    xx = (y * y - 1) * pow(_D * y * y + 1, -1, _P) % _P
    x = pow(xx, (_P + 3) // 8, _P)
    if (x * x - xx) % _P != 0:
        x = (x * _I) % _P
    if (x * x - xx) % _P != 0:
        raise AppcastError("Point is not on Ed25519 curve")
    if x == 0 and sign == 1:
        raise AppcastError("Invalid zero point sign")
    if (x & 1) != sign:
        x = _P - x
    return (x, y, 1, (x * y) % _P)


def _clamp_seed(seed: bytes) -> tuple[int, bytes]:
    digest = hashlib.sha512(seed).digest()
    a = int.from_bytes(digest[:32], "little")
    a &= (1 << 254) - 8
    a |= 1 << 254
    return a, digest[32:]


def _ed25519_public_bytes(seed: bytes) -> bytes:
    a, _ = _clamp_seed(seed)
    return _encode_point(_point_mul(a, _G))


def _ed25519_sign(seed: bytes, message: bytes) -> bytes:
    a, prefix = _clamp_seed(seed)
    pub = _encode_point(_point_mul(a, _G))
    r = int.from_bytes(hashlib.sha512(prefix + message).digest(), "little") % _L
    r_enc = _encode_point(_point_mul(r, _G))
    k = int.from_bytes(hashlib.sha512(r_enc + pub + message).digest(), "little") % _L
    s = (r + k * a) % _L
    return r_enc + s.to_bytes(32, "little")


def _ed25519_verify(public_bytes: bytes, signature: bytes, message: bytes) -> None:
    if len(public_bytes) != 32 or len(signature) != 64:
        raise AppcastError("Invalid Ed25519 key or signature length")
    a_pt = _decode_point(public_bytes)
    r_enc = signature[:32]
    r_pt = _decode_point(r_enc)
    s = int.from_bytes(signature[32:], "little")
    if s >= _L:
        raise AppcastError("Invalid Ed25519 signature scalar")
    k = int.from_bytes(hashlib.sha512(r_enc + public_bytes + message).digest(), "little") % _L
    lhs = _encode_point(_point_mul(s, _G))
    rhs = _encode_point(_point_add(r_pt, _point_mul(k, a_pt)))
    if lhs != rhs:
        raise AppcastError("Ed25519 signature verification failed")


# --- Key loading & appcast helpers ------------------------------------------

# Standard PKCS#8 Ed25519 DER prefix (16 bytes before the 32-byte seed).
_PKCS8_ED25519_PREFIX = bytes.fromhex("302e020100300506032b657004220420")


def _load_seed(raw_key: str) -> bytes:
    """Extract the 32-byte Ed25519 seed from Sparkle base64 or PKCS#8 PEM.

    Never echoes key material in error messages.
    """
    cleaned = raw_key.strip()
    if not cleaned:
        raise AppcastError("EdDSA private key is empty")
    if cleaned.startswith("-----BEGIN "):
        lines = [line.strip() for line in cleaned.splitlines()
                 if line.strip() and not line.strip().startswith("-----")]
        try:
            der = base64.b64decode("".join(lines), validate=True)
        except Exception:
            raise AppcastError("Could not parse PEM EdDSA private key") from None
        if len(der) == 48 and der.startswith(_PKCS8_ED25519_PREFIX):
            return der[16:]
        raise AppcastError("PEM private key is not an unencrypted PKCS#8 Ed25519 key")

    try:
        raw = base64.b64decode(cleaned, validate=True)
    except Exception:
        raise AppcastError("Could not base64-decode EdDSA private key") from None
    if len(raw) == 32:
        return raw
    if len(raw) == 64:
        # Sparkle's exported key format may store seed || public_key (64 bytes).
        return raw[:32]
    raise AppcastError("EdDSA private key must be 32-byte seed, 64-byte keypair, or PKCS#8 PEM")


def is_plain_seed(raw_key: str) -> bool:
    """True for the base64 32-byte seed Sparkle's ``generate_keys -x`` writes (the only
    form its ``sign_update`` reads); False for a 64-byte keypair, a PEM or anything else."""
    try:
        return len(base64.b64decode(raw_key.strip(), validate=True)) == 32
    except ValueError:
        return False


def public_key_b64(raw_private_key: str) -> str:
    """Return the base64 raw 32-byte Ed25519 public key for ``SUPublicEDKey``."""
    return base64.b64encode(_ed25519_public_bytes(_load_seed(raw_private_key))).decode("ascii")


def sign_archive(archive: Path, raw_private_key: str) -> str:
    """Sign ``archive`` bytes with Ed25519 and return Sparkle's base64 signature."""
    if not archive.is_file():
        raise AppcastError(f"Release archive not found: {archive}")
    data = archive.read_bytes()
    if not data:
        raise AppcastError("Release archive is empty")
    signature = _ed25519_sign(_load_seed(raw_private_key), data)
    return base64.b64encode(signature).decode("ascii")


def verify_signature(archive: Path, signature_b64: str, pubkey_b64: str) -> None:
    """Verify a Sparkle ``edSignature`` against raw base64 ``SUPublicEDKey``."""
    pub_bytes = base64.b64decode(pubkey_b64.strip(), validate=True)
    sig_bytes = base64.b64decode(signature_b64.strip(), validate=True)
    _ed25519_verify(pub_bytes, sig_bytes, archive.read_bytes())


# --- Sparkle's sign_update --------------------------------------------------

# Where SwiftPM unpacks Sparkle's binary package: build-support/pipeline.py builds
# with --scratch-path .harbor-build/swift; a plain `swift build` in app/ uses app/.build.
SIGN_UPDATE_SEARCH = (Path(".harbor-build/swift/artifacts"), Path("app/.build/artifacts"))
_SIGN_UPDATE_OUTPUT = re.compile(r'sparkle:edSignature="([A-Za-z0-9+/=]+)"\s+length="(\d+)"')


def find_sign_update(root: Path, search: tuple[Path, ...] = SIGN_UPDATE_SEARCH) -> Path | None:
    """The first executable Sparkle ``bin/sign_update`` under the SwiftPM artifact folders."""
    for base in search:
        folder = root / base
        if not folder.is_dir():
            continue
        for candidate in sorted(folder.rglob("sign_update")):
            if candidate.parent.name == "bin" and candidate.is_file() and os.access(candidate, os.X_OK):
                return candidate
    return None


def sign_with_sign_update(archive: Path, tool: Path, raw_private_key: str | None) -> str:
    """Run Sparkle's ``sign_update`` and return its base64 ``edSignature``.

    The key goes to the tool on stdin (``--ed-key-file -``); with no key the tool
    uses the login Keychain. Its output is never echoed: it is parsed, and the
    length it reports must be the archive's.
    """
    if not archive.is_file() or archive.stat().st_size == 0:
        raise AppcastError(f"Release archive not found or empty: {archive}")
    command = [str(tool)]
    if raw_private_key is not None:
        command += ["--ed-key-file", "-"]
    command.append(str(archive))
    stdin = raw_private_key.strip() + "\n" if raw_private_key is not None else None
    try:
        result = subprocess.run(command, input=stdin, capture_output=True, text=True, timeout=120, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise AppcastError(f"sign_update could not run: {type(exc).__name__}") from None
    if result.returncode != 0:
        raise AppcastError(f"sign_update failed with exit code {result.returncode}")
    match = _SIGN_UPDATE_OUTPUT.search(result.stdout)
    if not match:
        raise AppcastError("sign_update printed no edSignature")
    if int(match.group(2)) != archive.stat().st_size:
        raise AppcastError("sign_update reported a length that is not the archive's")
    return match.group(1)


def render_appcast(
    *,
    version: str,
    build_number: str,
    download_url: str,
    length: int,
    ed_signature: str,
    minimum_macos: str = "14.0",
    release_notes_url: str | None = None,
    published_at: datetime | None = None,
) -> str:
    """Render a minimal, zero-telemetry Sparkle 2.x RSS appcast XML string."""
    if not re.fullmatch(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-[A-Za-z0-9.-]+)?", version):
        raise AppcastError(f"Invalid version: {version!r}")
    if not re.fullmatch(r"[1-9]\d{0,3}(?:\.(?:0|[1-9]\d?)){0,2}", build_number):
        raise AppcastError(f"Invalid build_number: {build_number!r}")
    if not download_url.startswith("https://"):
        raise AppcastError("download_url must use https://")
    if length <= 0:
        raise AppcastError("archive length must be positive")
    if not ed_signature.strip():
        raise AppcastError("ed_signature is required")

    ET.register_namespace("sparkle", SPARKLE_NS)
    ET.register_namespace("dc", DC_NS)

    rss = ET.Element("rss", {"version": "2.0"})
    channel = ET.SubElement(rss, "channel")
    ET.SubElement(channel, "title").text = "Harbor Updates"
    ET.SubElement(channel, "language").text = "en"

    item = ET.SubElement(channel, "item")
    ET.SubElement(item, "title").text = f"Harbor {version}"
    pub_dt = (published_at or datetime.now(timezone.utc)).astimezone(timezone.utc)
    ET.SubElement(item, "pubDate").text = format_datetime(pub_dt, usegmt=True)
    ET.SubElement(item, f"{{{SPARKLE_NS}}}version").text = build_number
    ET.SubElement(item, f"{{{SPARKLE_NS}}}shortVersionString").text = version
    ET.SubElement(item, f"{{{SPARKLE_NS}}}minimumSystemVersion").text = minimum_macos
    if release_notes_url and release_notes_url.startswith("https://"):
        ET.SubElement(item, f"{{{SPARKLE_NS}}}releaseNotesLink").text = release_notes_url

    ET.SubElement(
        item,
        "enclosure",
        {
            "url": download_url,
            "length": str(length),
            "type": "application/octet-stream",
            f"{{{SPARKLE_NS}}}edSignature": ed_signature,
        },
    )

    ET.indent(rss, space="  ")
    return '<?xml version="1.0" encoding="utf-8"?>\n' + ET.tostring(rss, encoding="unicode") + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate an EdDSA-signed Sparkle appcast.xml")
    parser.add_argument("--archive", type=Path)
    parser.add_argument("--version")
    parser.add_argument("--build-number")
    parser.add_argument("--download-url")
    parser.add_argument("--minimum-macos", default="14.0")
    parser.add_argument("--release-notes-url", default=None)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--sign-update", default=None, metavar="PATH|auto",
                        help="sign with Sparkle's sign_update; 'auto' looks in SwiftPM's artifacts "
                             "and falls back to the built-in signer when none is there")
    parser.add_argument("--keychain", action="store_true",
                        help=f"with --sign-update and no {ENV_PRIVATE_KEY}: let sign_update read the Keychain")
    parser.add_argument("--public-key", default=None,
                        help="base64 SUPublicEDKey to check the signature against")
    parser.add_argument("--print-public-key", action="store_true",
                        help=f"derive and print the base64 SUPublicEDKey from {ENV_PRIVATE_KEY} and exit")
    args = parser.parse_args(argv)

    raw_key = os.environ.pop(ENV_PRIVATE_KEY, "")
    if args.print_public_key:
        try:
            print(public_key_b64(raw_key))
        except (AppcastError, ValueError) as exc:
            print(f"APPCAST ERROR: {exc}", file=sys.stderr)
            return 1
        return 0

    missing = [flag for flag, value in (
        ("--archive", args.archive),
        ("--version", args.version),
        ("--build-number", args.build_number),
        ("--download-url", args.download_url),
        ("--output", args.output),
    ) if value is None]
    if missing:
        parser.error("the following arguments are required: " + ", ".join(missing))

    tool: Path | None = None
    auto = args.sign_update == "auto"
    if auto:
        tool = find_sign_update(Path.cwd())
        if tool is None:
            print("Sparkle sign_update not found; using the built-in Ed25519 signer.", file=sys.stderr)
        elif raw_key.strip() and not is_plain_seed(raw_key):
            # sign_update reads only the base64 32-byte seed `generate_keys -x` writes; a
            # 64-byte keypair or a PKCS#8 PEM is signed by the built-in signer instead.
            print("The EdDSA key is not a plain 32-byte seed; using the built-in Ed25519 signer.",
                  file=sys.stderr)
            tool = None
    elif args.sign_update:
        tool = Path(args.sign_update)
    use_keychain = bool(args.keychain and tool is not None and not raw_key.strip())
    if not raw_key.strip() and not use_keychain:
        print(f"Skipping appcast generation: {ENV_PRIVATE_KEY} is not set.", file=sys.stderr)
        return 0
    try:
        if args.public_key is not None:
            if not args.public_key.strip():
                raise AppcastError("SUPublicEDKey (--public-key) is empty")
            public_key: str | None = args.public_key.strip()
        else:
            public_key = public_key_b64(raw_key) if raw_key.strip() else None
        signature = None
        if tool is not None:
            try:
                signature = sign_with_sign_update(args.archive, tool, None if use_keychain else raw_key)
                if public_key:
                    verify_signature(args.archive, signature, public_key)
            except (AppcastError, ValueError) as exc:
                # In auto mode the signed ZIP may already be published: with the key at hand,
                # sign it with the built-in signer rather than leave the release without a feed.
                if not (auto and raw_key.strip()):
                    raise
                print(f"sign_update did not give a valid signature ({exc}); using the built-in Ed25519 signer.",
                      file=sys.stderr)
                signature = None
        if signature is None:
            signature = sign_archive(args.archive, raw_key)
        # Whatever signed it, nothing is written unless the signature matches the public key.
        if public_key:
            verify_signature(args.archive, signature, public_key)
        xml = render_appcast(
            version=args.version,
            build_number=args.build_number,
            download_url=args.download_url,
            length=args.archive.stat().st_size,
            ed_signature=signature,
            minimum_macos=args.minimum_macos,
            release_notes_url=args.release_notes_url,
        )
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(xml, encoding="utf-8")
    except (AppcastError, OSError, ValueError) as exc:
        print(f"APPCAST ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
