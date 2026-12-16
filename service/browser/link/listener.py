"""The loopback port the extension connects to, and what is said on it.

IMPORTANT rules:
- Nothing happens in a build without the link (turn.available): no code, no port.
- The port is open only while a pairing code is showing or a browser is paired.
- A request is refused before the WebSocket upgrade unless it has exactly one Host, our own,
  and exactly one Origin, a paired extension's (while a code is showing: any extension's).
- After a wrong proof nothing is sent but a refusal. Wrong codes are counted for the code,
  whatever connection they come on.
- On connecting, Harbor proves itself first; nothing is asked until the extension has too.
- Everything after the proofs is sealed. One message out of place ends the connection.
- An action whose answer was lost is reported as unknown. Nothing here repeats it.
Runs on the service's event loop, apart from the pairing records and keys.
"""
from __future__ import annotations

import asyncio
import itertools
import json
import logging
import secrets
import time
from dataclasses import dataclass, field
from http import HTTPStatus
from typing import Any

from service.browser.link import pairings, turn, wire
from service.browser.link.wire import EXTENSION, HARBOR, WireError

log = logging.getLogger(__name__)

# Not 8765 (the service), 8766-8767 (the Air node), 8770, 8775 or 8779 (test tools). The
# extension tries the same list; tests/test_linux_browser_link.py guards both.
PORTS = (8768, 8769, 8771, 8772)
CODE_S = 120.0
TRIES = 3
PROVE_S = 5.0
MAX_UNPROVEN = 4
MAX_HELLO = 4096
MAX_WAITING = 8
KEEPALIVE_S = 20.0


class NotConnected(Exception):
    """No browser could be asked, so nothing was done. str() is for the person."""


class LostAnswer(Exception):
    """The browser was asked and no answer came: it may or may not have happened."""


class Refused(Exception):
    """The extension answered that it did not do it. `code` is one of its own words."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass
class _Code:
    text: str
    ends: float
    tries: int = TRIES


@dataclass
class Session:
    pairing: pairings.Pairing
    socket: Any
    sealer: wire.Sealer
    opener: wire.Opener
    waiting: dict[int, asyncio.Future] = field(default_factory=dict)
    numbers: Any = field(default_factory=lambda: itertools.count(1))
    sending: asyncio.Lock = field(default_factory=asyncio.Lock)


def _read(raw: Any, kind: str, fields: set[str]) -> dict:
    """One message of the opening exchange, with exactly these fields."""
    try:
        value = json.loads(raw) if isinstance(raw, str) and len(raw) <= MAX_HELLO else None
    except ValueError:
        value = None
    if not isinstance(value, dict) or set(value) != {"t", *fields} or value["t"] != kind:
        raise WireError("unexpected message")
    return value


class Listener:
    def __init__(self, ports: tuple[int, ...] = PORTS):
        self.ports = ports
        self.port: int | None = None
        self.sessions: dict[str, Session] = {}
        self.paired: asyncio.Event = asyncio.Event()    # set when the code on the card was used
        self.known: dict[str, pairings.Pairing] = {}        # the paired browsers
        self.no_keys = ""               # why the keys can't be read now, for Settings
        self.on_change = lambda: None                       # told when that changes
        self._code: _Code | None = None
        self._server = None
        self._unproven = 0
        self._changing = asyncio.Lock()
        self._expiry: asyncio.TimerHandle | None = None

    # -- the port ------------------------------------------------------------------

    async def start(self) -> None:
        """Open the port if a browser is paired. Called once when the service starts."""
        for old in await asyncio.to_thread(pairings.lapsed):
            try:
                await self.remove(old.id)
            except Exception as error:  # noqa: BLE001 - such as a locked keyring: the next start tries again
                log.info("browser link: an old key could not be deleted yet (%s)", type(error).__name__)
        await self._settle()

    async def stop(self) -> None:
        self._end_code()
        await self._close_port()

    async def _settle(self) -> None:
        """Open or close the port to match whether anything may use it."""
        async with self._changing:
            before = set(self.known)
            listed = await asyncio.to_thread(pairings.listed) if turn.available() else []
            self.known = {p.id: p for p in listed}
            if set(self.known) != before:
                self.on_change()
            if self.known or self._showing():
                await self._open_port()
            else:
                await self._close_port()

    async def _open_port(self) -> None:
        if self._server is not None:
            return
        from websockets.asyncio.server import serve
        for port in self.ports:
            try:
                self._server = await serve(
                    self._serve, "127.0.0.1", port, process_request=self._gate, compression=None,
                    max_size=wire.MAX_MESSAGE, max_queue=4, open_timeout=PROVE_S, close_timeout=2,
                    ping_interval=KEEPALIVE_S, ping_timeout=KEEPALIVE_S, server_header=None, logger=_QUIET)
            except OSError:
                continue
            self.port = port
            return
        raise OSError("every port the browser link may use is taken")

    async def _close_port(self) -> None:
        server, self._server, self.port = self._server, None, None
        if server is not None:
            server.close()
            await server.wait_closed()

    def _gate(self, connection, request):
        """Before the upgrade. Anything else on this port is a 404, with no header that
        would let a page read even that."""
        hosts, origins = request.headers.get_all("Host"), request.headers.get_all("Origin")
        wanted = {p.origin for p in self.known.values()}
        if (request.path != "/link" or hosts != [f"127.0.0.1:{self.port}"] or len(origins) != 1
                or not (origins[0] in wanted or (self._showing() and pairings.ORIGIN.fullmatch(origins[0])))
                or self._unproven >= MAX_UNPROVEN):
            return connection.respond(HTTPStatus.NOT_FOUND, "")
        return None

    async def _serve(self, socket) -> None:
        origin = socket.request.headers["Origin"]
        session = None
        if self._unproven >= MAX_UNPROVEN:
            return
        self._unproven += 1
        try:
            async with asyncio.timeout(PROVE_S):
                session = await self._open_up(socket, origin)
        except (WireError, TimeoutError):
            return
        except Exception as error:  # noqa: BLE001 - the other side went away, or the keyring is locked
            log.info("browser link: a connection ended early (%s)", type(error).__name__)
            return
        finally:
            self._unproven -= 1
        if session is not None:
            await self._listen(session)

    async def _open_up(self, socket, origin: str) -> Session | None:
        first = await socket.recv()
        try:
            kind = json.loads(first).get("t") if isinstance(first, str) and len(first) <= MAX_HELLO else None
        except (ValueError, AttributeError):
            kind = None
        if kind == "pair":
            await self._pair(socket, origin, _read(first, "pair", {"v", "public", "nonce", "name"}))
            return None
        return await self._greet(socket, origin, _read(first, "hello", {"v", "id", "nonce"}))

    # -- pairing -------------------------------------------------------------------

    def _showing(self) -> bool:
        return self._code is not None and self._code.tries > 0 and time.monotonic() < self._code.ends

    async def show_code(self) -> tuple[str, int]:
        """A new code for the card, and how many seconds it lives. An older one dies.
        NotConnected, with a sentence, in a build without the link."""
        if not turn.available():
            raise NotConnected(turn.NOT_IN_BUILD)
        self._end_code()
        self.paired.clear()
        self._code = _Code(wire.new_code(), time.monotonic() + CODE_S)
        self._expiry = asyncio.get_running_loop().call_later(CODE_S + 0.1, self._code_ran_out)
        try:
            await self._settle()
        except OSError:
            self._end_code()
            raise
        return self._code.text, int(CODE_S)

    async def hide_code(self) -> None:
        self._end_code()
        await self._settle()

    def _end_code(self) -> None:
        self._code = None
        if self._expiry is not None:
            self._expiry.cancel()
            self._expiry = None

    def _code_ran_out(self) -> None:
        self._code = None
        self._closing = asyncio.ensure_future(self._settle())

    async def _pair(self, socket, origin: str, said: dict) -> None:
        code = self._code
        name = said["name"]
        if (code is None or not self._showing() or said["v"] != 1 or not isinstance(name, str)
                or not 0 < len(name) <= 40 or not name.isprintable()):
            raise WireError("not pairing")
        made = wire.pair(code.text, wire.unb64(said["public"], 65), wire.unb64(said["nonce"], wire.NONCE), origin)
        await socket.send(json.dumps({"t": "pair", "public": wire.b64(made.public), "nonce": wire.b64(made.nonce)}))
        sent = wire.unb64(_read(await socket.recv(), "proof", {"mac"})["mac"], 32)
        # From here to the end of the check nothing waits, so two connections cannot share a try.
        if self._code is not code or not self._showing():
            raise WireError("the code is no longer shown")
        if not wire.same(sent, wire.proof(made.proof_key, EXTENSION, made.said, name)):
            code.tries -= 1
            if code.tries <= 0:
                self._end_code()
                self._closing = asyncio.ensure_future(self._settle())
            await socket.send('{"t": "no"}')
            return
        self._end_code()            # used once, whatever happens next
        pairing_id = secrets.token_hex(16)
        try:
            await asyncio.to_thread(pairings.add, pairing_id, name, origin, made.link_key)
        except Exception:
            self._closing = asyncio.ensure_future(self._settle())
            raise
        await self._settle()
        await socket.send(json.dumps({
            "t": "paired", "id": pairing_id,
            "mac": wire.b64(wire.proof(made.proof_key, HARBOR, made.said, pairing_id))}))
        self.paired.set()

    # -- a paired browser ------------------------------------------------------------

    async def _greet(self, socket, origin: str, said: dict) -> Session:
        pairing = self.known.get(said["id"]) if isinstance(said["id"], str) else None
        if said["v"] != 1 or pairing is None or pairing.origin != origin:
            raise WireError("not paired")
        theirs = wire.unb64(said["nonce"], wire.NONCE)
        from service.linux.secrets import SecretsError
        try:
            key = await asyncio.to_thread(pairings.key, pairing.id, origin)
        except SecretsError as why:
            self.no_keys = str(why)         # such as a locked keyring: still paired, it tries again
            raise
        self.no_keys = ""
        if key is None:
            raise WireError("no key")
        mine = secrets.token_bytes(wire.NONCE)
        proof_key, words, sealer, opener = wire.connection(key, pairing.id, theirs, mine, origin)
        await socket.send(json.dumps({"t": "hello", "nonce": wire.b64(mine),
                                      "mac": wire.b64(wire.proof(proof_key, HARBOR, words))}))
        sent = wire.unb64(_read(await socket.recv(), "proof", {"mac"})["mac"], 32)
        if not wire.same(sent, wire.proof(proof_key, EXTENSION, words)) or pairing.id not in self.known:
            raise WireError("wrong proof")
        return Session(pairing, socket, sealer, opener)

    async def _listen(self, session: Session) -> None:
        old, self.sessions[session.pairing.id] = self.sessions.get(session.pairing.id), session
        try:                # from here on, whatever fails also takes the session off the list
            if old is not None:
                await old.socket.close()
            await asyncio.to_thread(pairings.used, session.pairing.id)
            async for frame in session.socket:
                if not isinstance(frame, bytes):
                    raise WireError("not sealed")
                answer = json.loads(session.opener.open(frame))
                waiting = session.waiting.pop(answer["id"], None) if type(answer["id"]) is int else None
                if waiting is None:
                    raise WireError("an answer nobody asked for")
                if not waiting.done():
                    waiting.set_result(answer)
        except (WireError, ValueError, KeyError, TypeError):
            log.warning("browser link: a message was refused, so the connection was closed")
        except Exception as error:  # noqa: BLE001 - the browser went away
            log.info("browser link: disconnected (%s)", type(error).__name__)
        finally:
            if self.sessions.get(session.pairing.id) is session:
                del self.sessions[session.pairing.id]
            for waiting in session.waiting.values():
                if not waiting.done():
                    waiting.set_exception(LostAnswer())
            session.waiting.clear()
            await session.socket.close()

    async def ask(self, session: Session, do: str, args: dict, timeout: float) -> Any:
        """One command and its answer. NotConnected: nothing was asked. Refused: the extension
        did not do it. LostAnswer: it may have."""
        if self.sessions.get(session.pairing.id) is not session or len(session.waiting) >= MAX_WAITING:
            raise NotConnected("The browser isn't connected to Harbor right now.")
        number = next(session.numbers)
        raw = json.dumps({"id": number, "do": do, "args": args}, separators=(",", ":")).encode("utf-8")
        if len(raw) > wire.MAX_MESSAGE - 64:
            raise NotConnected("That is too long to hand to the browser.")
        waiting = session.waiting[number] = asyncio.get_running_loop().create_future()
        try:
            async with asyncio.timeout(timeout):
                async with session.sending:         # sealed and sent in one order
                    await session.socket.send(session.sealer.seal(raw))
                answer = await waiting
        except LostAnswer:
            raise
        except Exception:  # noqa: BLE001 - too late, or the connection broke while sending
            # The answer may still be on its way and would then match nothing.
            await session.socket.close()
            raise LostAnswer() from None
        finally:
            session.waiting.pop(number, None)
        if answer.get("ok") is True:
            return answer.get("data")
        code = answer.get("error")
        raise Refused(code if isinstance(code, str) and len(code) <= 40 else "refused")

    async def remove(self, pairing_id: str) -> None:
        """Disconnect a browser for good: the key, the record, the connection, and the port
        when none is left."""
        if self.known.pop(pairing_id, None) is not None:
            self.on_change()
        session = self.sessions.pop(pairing_id, None)
        try:
            await asyncio.to_thread(pairings.remove, pairing_id)
        finally:
            if session is not None:
                await session.socket.close()
            await self._settle()


_QUIET = logging.getLogger("service.browser.link.socket")       # the library logs addresses and headers
_QUIET.addHandler(logging.NullHandler())
_QUIET.propagate = False
_QUIET.setLevel(logging.CRITICAL)


LINK = Listener()
