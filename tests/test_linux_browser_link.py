"""The browser link's port, pairing and sealed messages (service/browser/link), driven over a
real loopback socket by a client that also does what no browser would. No browser is used and
the keyring is an in-memory stand-in. Each test that opens a port skips where none may be opened,
as in Simulation QA on the Mac."""
from __future__ import annotations

import asyncio
import json
import re
import socket as sockets
import subprocess
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from websockets.exceptions import ConnectionClosed, InvalidStatus

from service.browser.link import listener as link, pairings, turn, wire
from service.browser.link.listener import Listener, LostAnswer, NotConnected, Refused
from service.linux import secrets as store
from tests.browser_link_client import CHROME, FIREFOX, dial, greet, offer, pair
from tests.linux.harness import need_loopback

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def keys(monkeypatch, tmp_path):
    held = {}
    monkeypatch.setattr(turn, "available", lambda: True)            # switched on, as no build is yet
    monkeypatch.setattr("service.paths.moe_dir", lambda: tmp_path)
    monkeypatch.setattr(store, "get", lambda s, a, **k: held.get((s, a)))
    monkeypatch.setattr(store, "set", lambda s, a, v, label="", **k: held.__setitem__((s, a), v))
    monkeypatch.setattr(store, "delete", lambda s, a, **k: held.pop((s, a), None))
    return held


def need_cryptography() -> None:
    """The Mac's test packages have none. On Linux that must fail, not skip."""
    if sys.platform == "darwin":
        pytest.importorskip("cryptography")


def free_port() -> int:
    need_loopback()
    need_cryptography()
    with sockets.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def is_open(port) -> bool:
    with sockets.socket() as s:
        return s.connect_ex(("127.0.0.1", port)) == 0


@asynccontextmanager
async def harbor():
    made = Listener((free_port(),))
    await made.start()
    try:
        yield made
    finally:
        await made.stop()


@asynccontextmanager
async def connected(made, origin=CHROME):
    code, _ = await made.show_code()
    pairing, key = await pair(made.port, code, origin)
    async with dial(made.port, origin) as socket:
        browser = await greet(socket, pairing, key, origin)
        while pairing not in made.sessions:
            await asyncio.sleep(0.01)
        yield browser, made.sessions[pairing], key


def run(work):
    return asyncio.run(asyncio.wait_for(work, 20))


async def closed(socket) -> bool:
    try:
        while True:
            await asyncio.wait_for(socket.recv(), 5)
    except ConnectionClosed:
        return True


# -- the port ----------------------------------------------------------------------------

def test_no_port_is_open_before_pairing_nor_after_the_last_browser_is_removed(keys):
    async def go():
        async with harbor() as made:
            port = made.ports[0]
            assert made.port is None and not is_open(port)
            code, seconds = await made.show_code()
            assert is_open(port) and seconds == 120
            await made.hide_code()
            assert not is_open(port)
            code, _ = await made.show_code()
            pairing, _key = await pair(port, code)
            assert is_open(port) and len(keys) == 1
            await made.remove(pairing)
            assert not is_open(port) and keys == {} and pairings.listed() == []
    run(go())


def test_the_port_closes_by_itself_when_the_code_runs_out(monkeypatch):
    monkeypatch.setattr(link, "CODE_S", 0.1)

    async def go():
        async with harbor() as made:
            await made.show_code()
            await asyncio.sleep(0.5)
            assert not is_open(made.ports[0])
    run(go())


def test_a_browser_can_be_removed_in_a_build_without_the_link(keys, monkeypatch):
    pairings.add("ab" * 16, "Chrome", CHROME, b"k" * 32)
    pairings.add("cd" * 16, "Firefox", FIREFOX, b"m" * 32)
    monkeypatch.setattr(turn, "available", lambda: False)
    made = Listener((1,))
    run(made.remove("ab" * 16))
    assert [p.name for p in pairings.held()] == ["Firefox"] and list(keys) == [(pairings.SERVICE, "cd" * 16)]
    assert made.port is None and made._server is None and made.known == {}


def test_a_key_that_cannot_be_deleted_opens_nothing_and_is_tried_again(keys, monkeypatch):
    pairings.add("ab" * 16, "Chrome", CHROME, b"k" * 32)

    def locked(*a, **k):
        raise store.SecretsError("The keyring is locked.")
    with monkeypatch.context() as patched:
        patched.setattr(store, "delete", locked)
        made = Listener(())
        with pytest.raises(store.SecretsError):
            run(made.remove("ab" * 16))
        assert made.known == {} and pairings.listed() == [] and pairings.key("ab" * 16, CHROME) is None
        run(made.start())                           # still locked: the start goes on
        assert len(keys) == 1 and [p.id for p in pairings.held()] == ["ab" * 16]
    run(Listener(()).start())
    assert keys == {} and pairings.held() == []


def test_a_build_without_the_link_shows_no_code_and_opens_no_port(keys, monkeypatch):
    """Not even for a browser that was paired while it was on."""
    pairings.add("ab" * 16, "Chrome", CHROME, b"k" * 32)
    monkeypatch.setattr(turn, "available", lambda: False)

    async def go():
        async with harbor() as made:
            with pytest.raises(NotConnected, match="can't use your browser yet"):
                await made.show_code()
            await made._settle()
            assert made.port is None and made.known == {} and not is_open(made.ports[0])
    run(go())


def test_a_taken_port_is_passed_over(monkeypatch):
    async def go():
        spare = free_port()
        with sockets.socket() as squatter:
            squatter.bind(("127.0.0.1", 0))
            squatter.listen()
            made = Listener((squatter.getsockname()[1], spare))
            await made.show_code()
            assert made.port == made.ports[1]
            await made.stop()
    run(go())


@pytest.mark.parametrize("origin", [None, "null", "https://example.com", "http://127.0.0.1", "chrome-extension://short",
                                    CHROME + ".example.com", "safari-web-extension://abc", FIREFOX + "/"])
def test_only_an_extensions_origin_reaches_the_socket(origin):
    async def go():
        async with harbor() as made:
            await made.show_code()
            with pytest.raises(InvalidStatus) as refused:
                async with dial(made.port, origin):
                    pass
            assert refused.value.response.status_code == 404
            assert "access-control-allow-origin" not in {h.lower() for h, _ in refused.value.response.headers.raw_items()}
    run(go())


@pytest.mark.parametrize("lines", [
    ["Host: localhost:{port}", f"Origin: {CHROME}"], ["Host: evil.example:{port}", f"Origin: {CHROME}"],
    ["Host: 127.0.0.1:{port}", "Host: 127.0.0.1:{port}", f"Origin: {CHROME}"],
    ["Host: 127.0.0.1:{port}", f"Origin: {CHROME}", "Origin: https://example.com"]])
def test_another_or_a_second_host_or_origin_is_refused(lines):
    async def go():
        async with harbor() as made:
            await made.show_code()
            reader, writer = await asyncio.open_connection("127.0.0.1", made.port)
            head = "\r\n".join(["GET /link HTTP/1.1", *lines, "Upgrade: websocket", "Connection: Upgrade",
                                "Sec-WebSocket-Version: 13", "Sec-WebSocket-Key: AAAAAAAAAAAAAAAAAAAAAA==", "", ""])
            writer.write(head.format(port=made.port).encode())
            status = await reader.readline()
            writer.close()
            assert b" 101 " not in status
    run(go())


def test_after_pairing_only_that_extension_may_connect():
    async def go():
        async with harbor() as made:
            code, _ = await made.show_code()
            await pair(made.port, code)
            for origin in (FIREFOX, "chrome-extension://" + "b" * 32):
                with pytest.raises(InvalidStatus):
                    async with dial(made.port, origin):
                        pass
    run(go())


def test_connections_that_prove_nothing_are_few_and_short(monkeypatch):
    monkeypatch.setattr(link, "PROVE_S", 0.4)

    async def go():
        async with harbor() as made:
            await made.show_code()
            idle = [await dial(made.port) for _ in range(link.MAX_UNPROVEN)]
            await asyncio.sleep(0.05)
            with pytest.raises(InvalidStatus):
                async with dial(made.port):
                    pass
            for socket in idle:
                assert await closed(socket)
            assert made._unproven == 0
    run(go())


# -- pairing -----------------------------------------------------------------------------

def test_a_code_works_once():
    async def go():
        async with harbor() as made:
            code, _ = await made.show_code()
            assert re.fullmatch(f"[{wire.CODE_ALPHABET}]{{12}}", code)
            assert await pair(made.port, code) is not None and made.paired.is_set()
            async with dial(made.port) as socket:
                await socket.send(json.dumps({"t": "pair", "v": 1, "public": "", "nonce": "", "name": "x"}))
                assert await closed(socket)
            assert len(pairings.listed()) == 1
    run(go())


def test_three_wrong_codes_end_it_whatever_connection_they_come_on():
    async def go():
        async with harbor() as made:
            code, _ = await made.show_code()
            for _ in range(3):
                assert await pair(made.port, "A" * 12) is None
            await asyncio.sleep(0.1)
            assert not made._showing() and not is_open(made.ports[0])
            assert pairings.listed() == []
    run(go())


def test_tries_are_shared_by_connections_open_at_the_same_time():
    async def go():
        async with harbor() as made:
            await made.show_code()
            results = await asyncio.gather(*(pair(made.port, "B" * 12) for _ in range(4)), return_exceptions=True)
            assert made._code is None
            assert sum(r is None for r in results) <= 3
    run(go())


def test_a_wrong_proof_gets_no_proof_back():
    async def go():
        async with harbor() as made:
            await made.show_code()
            async with dial(made.port) as socket:
                await offer(socket, "C" * 12)
                assert json.loads(await socket.recv()) == {"t": "no"}
                assert await closed(socket)
    run(go())


def test_the_name_and_the_origin_are_part_of_the_proof():
    async def go():
        async with harbor() as made:
            code, _ = await made.show_code()
            async with dial(made.port) as socket:
                await offer(socket, code, name="Chrome", said_name="Another name")
                assert json.loads(await socket.recv()) == {"t": "no"}
            async with dial(made.port) as socket:
                await offer(socket, code, origin=FIREFOX)       # sent from CHROME
                assert json.loads(await socket.recv()) == {"t": "no"}
    run(go())


def test_with_no_place_for_the_key_nothing_is_paired(monkeypatch):
    def refuse(*a, **k):
        raise store.SecretsUnavailable("There is no keyring.")
    monkeypatch.setattr(store, "set", refuse)

    async def go():
        async with harbor() as made:
            code, _ = await made.show_code()
            with pytest.raises(ConnectionClosed):
                await pair(made.port, code)
            assert pairings.listed() == []
    run(go())


def test_the_key_is_in_no_file_and_no_log(tmp_path, caplog):
    caplog.set_level("DEBUG")

    async def go():
        async with harbor() as made:
            code, _ = await made.show_code()
            return code, (await pair(made.port, code))[1]
    code, key = run(go())
    words = "".join(p.read_text() for p in tmp_path.rglob("*") if p.is_file()) + caplog.text
    assert key.hex() not in words and wire.b64(key) not in words and code not in words


def test_a_browser_unused_for_90_days_lapses(keys, monkeypatch):
    pairings.add("ab" * 16, "Chrome", CHROME, b"k" * 32)
    monkeypatch.setattr(pairings, "_now", lambda: time.time() + pairings.UNUSED_S + 1)

    async def go():
        async with harbor() as made:
            assert made.port is None
    run(go())
    assert keys == {} and pairings._load() == []


# -- a paired browser --------------------------------------------------------------------

def test_a_command_and_its_answer_go_sealed_both_ways():
    async def go():
        async with harbor() as made, connected(made) as (browser, session, _key):
            asking = asyncio.create_task(made.ask(session, "tabs", {}, 5))
            asked = await browser.take()
            assert asked == {"id": 1, "do": "tabs", "args": {}}
            frame = await browser.give({"id": 1, "ok": True, "data": ["invented"]})
            assert b"invented" not in frame and await asking == ["invented"]
    run(go())


def test_harbor_proves_itself_before_the_extension_says_anything():
    """greet() checks Harbor's proof first; a program on the port without the key has none."""
    async def go():
        async with harbor() as made:
            code, _ = await made.show_code()
            pairing, key = await pair(made.port, code)
            async with dial(made.port) as socket:
                with pytest.raises(AssertionError):
                    await greet(socket, pairing, b"x" * 32)
    run(go())


def test_the_wrong_key_an_echoed_proof_and_an_unknown_browser_get_nowhere():
    async def go():
        async with harbor() as made:
            code, _ = await made.show_code()
            pairing, key = await pair(made.port, code)
            async with dial(made.port) as socket:
                await greet(socket, pairing, key, proof=b"z" * 32)
                assert await closed(socket)
            async with dial(made.port) as socket:
                await socket.send(json.dumps({"t": "hello", "v": 1, "id": pairing, "nonce": wire.b64(b"n" * 32)}))
                said = json.loads(await socket.recv())
                await socket.send(json.dumps({"t": "proof", "mac": said["mac"]}))      # Harbor's own, played back
                assert await closed(socket)
            async with dial(made.port) as socket:
                await socket.send(json.dumps({"t": "hello", "v": 1, "id": "f" * 32, "nonce": wire.b64(b"n" * 32)}))
                assert await closed(socket)
            assert made.sessions == {}
    run(go())


@pytest.mark.parametrize("how", ["changed", "repeated", "skipped", "plain", "reflected", "unasked"])
def test_a_message_out_of_place_ends_the_connection(how):
    async def go():
        async with harbor() as made, connected(made) as (browser, session, _key):
            asking = asyncio.create_task(made.ask(session, "act", {}, 5))
            frame = await browser.socket.recv()
            answer = json.dumps({"id": 1, "ok": True, "data": None}).encode()
            if how == "changed":
                sealed = bytearray(browser.sealer.seal(answer))
                sealed[-1] ^= 1
                await browser.socket.send(bytes(sealed))
            elif how == "repeated":
                sealed = browser.sealer.seal(answer)
                await browser.socket.send(sealed)
                assert await asking is None
                await browser.socket.send(sealed)
            elif how == "skipped":
                browser.sealer.seal(answer)
                await browser.socket.send(browser.sealer.seal(answer))
            elif how == "plain":
                await browser.socket.send(answer.decode())
            elif how == "reflected":
                await browser.socket.send(frame)
            else:
                await browser.give({"id": 99, "ok": True, "data": None})
            assert await closed(browser.socket)
            if how != "repeated":
                with pytest.raises(LostAnswer):
                    await asking
            assert made.sessions == {}
    run(go())


def test_no_answer_and_a_lost_browser_are_unknown_and_a_refusal_is_not():
    async def go():
        async with harbor() as made:
            async with connected(made) as (browser, session, _key):
                asking = asyncio.create_task(made.ask(session, "act", {}, 5))
                await browser.take()
                await browser.give({"id": 1, "ok": False, "error": "changed"})
                with pytest.raises(Refused) as why:
                    await asking
                assert why.value.code == "changed"
                with pytest.raises(LostAnswer):
                    await made.ask(session, "act", {}, 0.1)
                assert await closed(browser.socket)
                with pytest.raises(NotConnected):
                    await made.ask(session, "act", {}, 1)
    run(go())


def test_removing_a_browser_cuts_its_connection_and_its_key_opens_nothing(keys):
    async def go():
        async with harbor() as made, connected(made) as (browser, session, key):
            await made.remove(session.pairing.id)
            assert await closed(browser.socket) and keys == {} and not is_open(made.ports[0])
    run(go())


def test_a_browser_removed_during_the_handshake_gets_no_session(keys, monkeypatch):
    """Removed after Harbor's proof and before the browser's: its own proof is right, and too late."""
    async def go():
        async with harbor() as made:
            code, _ = await made.show_code()
            pairing, key = await pair(made.port, code)
            code, _ = await made.show_code()                # keeps the port open without the pairing
            reading, real = asyncio.Event(), link._read

            def seen(raw, kind, fields):
                if kind == "proof":
                    made.known.pop(pairing, None)           # what remove() does first
                    reading.set()
                return real(raw, kind, fields)
            monkeypatch.setattr(link, "_read", seen)
            async with dial(made.port) as socket:
                await greet(socket, pairing, key)
                assert await closed(socket)
            assert reading.is_set() and made.sessions == {}
            await made.remove(pairing)
            assert keys == {} and pairings.listed() == []
    run(go())


def test_a_browser_removed_just_after_it_connected_leaves_nothing(keys, monkeypatch):
    """remove() runs while the date of use is being written."""
    async def go():
        async with harbor() as made:
            code, _ = await made.show_code()
            pairing, key = await pair(made.port, code)
            loop, real = asyncio.get_running_loop(), pairings.used

            def used(pairing_id):
                asyncio.run_coroutine_threadsafe(made.remove(pairing), loop).result(10)
                real(pairing_id)
            monkeypatch.setattr(pairings, "used", used)
            async with dial(made.port) as socket:
                await greet(socket, pairing, key)
                assert await closed(socket)
            assert made.sessions == {} and made.known == {} and keys == {} and pairings.listed() == []
    run(go())


def test_a_record_that_cannot_be_written_leaves_no_dead_connection(monkeypatch):
    def full(_pairing_id):
        raise OSError("no space left")

    async def go():
        async with harbor() as made:
            code, _ = await made.show_code()
            pairing, key = await pair(made.port, code)
            monkeypatch.setattr(pairings, "used", full)
            async with dial(made.port) as socket:
                await greet(socket, pairing, key)
                assert await closed(socket)
            assert made.sessions == {}
    run(go())


def test_a_second_connection_replaces_the_first():
    async def go():
        async with harbor() as made, connected(made) as (browser, session, key):
            async with dial(made.port) as socket:
                await greet(socket, session.pairing.id, key)
                assert await closed(browser.socket)
                assert made.sessions[session.pairing.id] is not session
    run(go())


# -- what must stay true of the code -------------------------------------------------------

def test_no_port_in_the_list_is_used_anywhere_else_in_harbor():
    files = subprocess.run(["git", "ls-files", "service", "app", "air", "ios", "linux", "scripts", "build-support",
                            ".github", "tests"], cwd=ROOT, capture_output=True, text=True).stdout.split()
    if not files:
        pytest.skip("not a git checkout")
    ours = {"service/browser/link/listener.py", "tests/test_linux_browser_link.py"}
    found, control = [], 0
    for name in files:
        path = ROOT / name
        if name in ours or path.suffix not in {".py", ".sh", ".swift", ".yml", ".yaml", ".js", ".json", ".toml", ""} \
                or path.stat().st_size > 2_000_000:
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        control += bool(re.search(r"(?<!\d)8765(?!\d)", text))
        found += [(name, p) for p in link.PORTS if re.search(rf"(?<![\d.,_a-fA-F]){p}(?![\d.,_a-fA-F])", text)]
    assert control > 10, "the search itself finds nothing"
    assert found == []
    assert not set(link.PORTS) & {8765, 8766, 8767, 8770, 8775, 8779}


def test_the_code_is_secret_input_and_both_roles_are_bound():
    need_cryptography()
    said = (b"e" * 65, b"h" * 65, b"1" * 32, b"2" * 32, CHROME)
    one, two = (wire.finish(b"s" * 32, code, *said) for code in ("A" * 12, "B" * 12))
    assert one.said == two.said and one.proof_key != two.proof_key and one.link_key != two.link_key
    assert one.proof_key != one.link_key
    assert wire.proof(b"k", "harbor", b"x") != wire.proof(b"k", "extension", b"x")
    assert wire.join("ab", "c") != wire.join("a", "bc")
