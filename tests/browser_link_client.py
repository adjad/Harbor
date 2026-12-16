"""The extension's end of the browser link in Python, for tests: it can also misbehave."""
from __future__ import annotations

import json
import os

from websockets.asyncio.client import connect

from service.browser.link import wire

CHROME = "chrome-extension://" + "a" * 32
FIREFOX = "moz-extension://12345678-1234-1234-1234-123456789abc"


def dial(port, origin=CHROME, path="/link", **more):
    return connect(f"ws://127.0.0.1:{port}{path}", origin=origin, proxy=None, compression=None, **more)


async def offer(socket, code, origin=CHROME, name="Chrome", said_name=None):
    """Up to and including our proof. Returns the exchange as the extension sees it."""
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
    mine = ec.generate_private_key(ec.SECP256R1())
    public = mine.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
    nonce = os.urandom(32)
    await socket.send(json.dumps({"t": "pair", "v": 1, "public": wire.b64(public), "nonce": wire.b64(nonce),
                                  "name": name}))
    theirs = json.loads(await socket.recv())
    harbor = wire.unb64(theirs["public"], 65)
    shared = mine.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), harbor))
    made = wire.finish(shared, code, public, harbor, nonce, wire.unb64(theirs["nonce"], 32), origin)
    mac = wire.proof(made.proof_key, "extension", made.said, said_name or name)
    await socket.send(json.dumps({"t": "proof", "mac": wire.b64(mac)}))
    return made


async def pair(port, code, origin=CHROME, name="Chrome"):
    """(pairing id, link key), or None when Harbor refused."""
    async with dial(port, origin) as socket:
        made = await offer(socket, code, origin, name)
        answer = json.loads(await socket.recv())
        if answer["t"] != "paired":
            assert answer == {"t": "no"}, "a refusal says nothing else"
            return None
        assert wire.unb64(answer["mac"], 32) == wire.proof(made.proof_key, "harbor", made.said, answer["id"])
        return answer["id"], made.link_key


class Extension:
    """A paired browser, connected. `answer(do, args)` returns data or raises Refused-like text."""

    def __init__(self, socket, sealer, opener):
        self.socket, self.sealer, self.opener = socket, sealer, opener

    async def take(self) -> dict:
        return json.loads(self.opener.open(await self.socket.recv()))

    async def give(self, value) -> bytes:
        frame = self.sealer.seal(json.dumps(value).encode())
        await self.socket.send(frame)
        return frame


async def greet(socket, pairing, key, origin=CHROME, *, proof=None) -> Extension:
    nonce = os.urandom(32)
    await socket.send(json.dumps({"t": "hello", "v": 1, "id": pairing, "nonce": wire.b64(nonce)}))
    said = json.loads(await socket.recv())
    theirs = wire.unb64(said["nonce"], 32)
    proof_key, words, harbor_sealer, harbor_opener = wire.connection(key, pairing, nonce, theirs, origin)
    assert wire.unb64(said["mac"], 32) == wire.proof(proof_key, "harbor", words)
    await socket.send(json.dumps({"t": "proof", "mac": wire.b64(proof or wire.proof(proof_key, "extension", words))}))
    sealer, opener = wire.Sealer(b"\0" * 32, "extension"), wire.Opener(b"\0" * 32, "harbor")
    sealer._aead, opener._aead = harbor_opener._aead, harbor_sealer._aead       # the two directions, swapped
    return Extension(socket, sealer, opener)
