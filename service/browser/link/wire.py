"""The browser link's cryptography: pairing with a typed code, proofs, sealed messages.
browser-extension/linux/wire.js is the other end; tests/browser_linux holds vectors both must meet.

IMPORTANT rules:
- The code is part of HKDF's secret input, never of `info`.
- VERSION and the sender's role are in every proof and in every message's associated data,
  so neither side's bytes can be played back as the other's, or under another version.
- A counter is never reused under one key: each connection has fresh keys for each direction.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import secrets
from dataclasses import dataclass

VERSION = "harbor-browser-link/1"
HARBOR, EXTENSION = "harbor", "extension"
NONCE = 32
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"      # 32 letters; no I, O, 0 or 1
CODE_LENGTH = 12
MAX_MESSAGE = 256 * 1024


class WireError(Exception):
    """The other side sent something it should not have. The connection ends."""


def new_code() -> str:
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))


def b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def unb64(value, size: int) -> bytes:
    try:
        raw = base64.b64decode(value, validate=True) if isinstance(value, str) and len(value) < 1024 else b""
    except (binascii.Error, ValueError):
        raw = b""
    if len(raw) != size:
        raise WireError("bad field")
    return raw


def join(*parts: str | bytes) -> bytes:
    """The parts with their lengths, so that no two lists of parts give the same bytes."""
    out = bytearray()
    for part in parts:
        raw = part.encode("utf-8") if isinstance(part, str) else part
        out += len(raw).to_bytes(4, "big") + raw
    return bytes(out)


def hkdf(secret: bytes, salt: bytes, purpose: str, size: int = 32) -> bytes:
    from cryptography.hazmat.primitives.hashes import SHA256
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF
    return HKDF(SHA256(), size, salt, f"{VERSION} {purpose}".encode("ascii")).derive(secret)


def proof(key: bytes, role: str, *parts: str | bytes) -> bytes:
    return hmac.new(key, join(VERSION, role, *parts), hashlib.sha256).digest()


def same(a: bytes, b: bytes) -> bool:
    return hmac.compare_digest(a, b)


# -- pairing -----------------------------------------------------------------------

@dataclass(frozen=True)
class Exchange:
    """Harbor's end of one pairing attempt: the proof key, the link key and what was said."""
    public: bytes
    nonce: bytes
    proof_key: bytes
    link_key: bytes
    said: bytes


def pair(code: str, their_public: bytes, their_nonce: bytes, origin: str) -> Exchange:
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
    mine = ec.generate_private_key(ec.SECP256R1())
    try:
        theirs = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), their_public)
    except ValueError:
        raise WireError("bad public key") from None
    public = mine.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
    nonce = secrets.token_bytes(NONCE)
    return finish(mine.exchange(ec.ECDH(), theirs), code, their_public, public, their_nonce, nonce, origin)


def finish(shared: bytes, code: str, extension_public: bytes, harbor_public: bytes,
           extension_nonce: bytes, harbor_nonce: bytes, origin: str) -> Exchange:
    said = join(extension_public, harbor_public, extension_nonce, harbor_nonce, origin)
    salt, secret = hashlib.sha256(said).digest(), join(shared, code)
    return Exchange(harbor_public, harbor_nonce, hkdf(secret, salt, "pairing proof"),
                    hkdf(secret, salt, "link key"), said)


# -- a connection --------------------------------------------------------------------

def connection(link_key: bytes, pairing: str, extension_nonce: bytes, harbor_nonce: bytes,
               origin: str) -> tuple[bytes, bytes, "Sealer", "Opener"]:
    """(proof key, what was said, Harbor's sealer, Harbor's opener) for one connection."""
    said = join(pairing, extension_nonce, harbor_nonce, origin)
    salt = hashlib.sha256(said).digest()
    return (hkdf(link_key, salt, "connection proof"), said,
            Sealer(hkdf(link_key, salt, "messages from harbor"), HARBOR),
            Opener(hkdf(link_key, salt, "messages from extension"), EXTENSION))


class _Counted:
    def __init__(self, key: bytes, role: str):
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        self._aead, self._role, self._next = AESGCM(key), role, 0

    def _turn(self, count: bytes) -> tuple[bytes, bytes]:
        return b"\0\0\0\0" + count, join(VERSION, self._role, count)


class Sealer(_Counted):
    def seal(self, raw: bytes) -> bytes:
        count = self._next.to_bytes(8, "big")
        self._next += 1
        nonce, data = self._turn(count)
        return count + self._aead.encrypt(nonce, raw, data)


class Opener(_Counted):
    def open(self, frame: bytes) -> bytes:
        """The message, or WireError when it was changed, repeated, dropped or reordered."""
        from cryptography.exceptions import InvalidTag
        if len(frame) < 24 or frame[:8] != self._next.to_bytes(8, "big"):
            raise WireError("out of order")
        nonce, data = self._turn(frame[:8])
        try:
            raw = self._aead.decrypt(nonce, frame[8:], data)
        except InvalidTag:
            raise WireError("changed on the way") from None
        self._next += 1
        return raw
