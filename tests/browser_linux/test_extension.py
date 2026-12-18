"""The Linux browser extension, with no browser: its scripts against made-up pages and a
made-up extension API (node --test), its cryptography against Harbor's own, its two builds,
and the real background script connected to the real listener. The real browsers are in
tests/linux/connect/test_browser_live.py."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import pytest

from scripts import build_browser_extension as builder
from scripts import run_simulation_qa as simqa

from service.browser.link import listener as link, pairings, tools, turn, wire
from service.linux import secrets as store
from tests.linux.harness import need_loopback

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SOURCE = ROOT / "browser-extension" / "linux"
VECTORS = HERE / "vectors.json"
ORIGIN = "chrome-extension://" + "a" * 32
SUITES = ("wire", "page", "background")
# The Mac's test packages have no cryptography. On Linux a missing one must fail, not skip.
sealing = pytest.mark.skipif(sys.platform == "darwin" and importlib.util.find_spec("cryptography") is None,
                             reason="no cryptography here")


def node() -> str:
    """The suite's checked Node on a Mac. On Linux, where this extension belongs, the
    system's own from a fixed place."""
    if sys.platform == "darwin":
        return str(simqa.resolve_node_runtime(os.environ.get("QA_NODE_RUNTIME")))
    for path in ("/usr/local/bin/node", "/usr/bin/node"):
        if os.access(path, os.X_OK):
            return path
    pytest.skip("no Node here")


ENV = {"PATH": simqa.TRUSTED_PATH, "LANG": "C", "LC_ALL": "C"}


@pytest.mark.parametrize("suite", SUITES)
def test_scripts(suite):
    done = subprocess.run([node(), "--test", "--test-reporter=tap", f"tests/browser_linux/{suite}.test.cjs"],
                          cwd=ROOT, capture_output=True, text=True, timeout=120, env=ENV)
    assert done.returncode == 0, done.stdout + done.stderr
    count = re.search(r"^# tests ([0-9]+)$", done.stdout, re.M)
    assert count and int(count.group(1)) >= 5 and "# fail 0" in done.stdout, done.stdout[-2000:]


# -- the same results on both sides ----------------------------------------------------------

def vectors() -> dict:
    """What wire.py makes of fixed inputs. None of these values is used anywhere else."""
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

    def fixed(name: str, size: int = 32) -> bytes:
        return hashlib.shake_256(f"harbor test vector {name}".encode()).digest(size)

    def key(name):
        return ec.derive_private_key(int.from_bytes(fixed(name)) >> 1, ec.SECP256R1())

    def point(private) -> bytes:
        return private.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)

    def url64(raw: bytes) -> str:
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()

    code, name, pairing = "ABCDEFGHJK23", "Chromium", fixed("pairing id", 16).hex()
    theirs, ours = key("extension key"), key("harbor key")
    public, harbor_public = point(theirs), point(ours)
    nonces = {n: fixed(n) for n in ("pair extension", "pair harbor", "connect extension", "connect harbor")}
    shared = ours.exchange(ec.ECDH(), theirs.public_key())
    made = wire.finish(shared, code, public, harbor_public, nonces["pair extension"], nonces["pair harbor"], ORIGIN)
    proof_key, said, harbor, opener = wire.connection(made.link_key, pairing, nonces["connect extension"],
                                                      nonces["connect harbor"], ORIGIN)
    extension = wire.Sealer(b"\0" * 32, wire.EXTENSION)
    extension._aead = opener._aead
    texts = ("{}", '{"id":2,"do":"tabs","args":{}}', "Grüße, 世界")
    return {
        "origin": ORIGIN,
        "pairing": {
            "code": code, "name": name, "shared": shared.hex(),
            "extension_jwk": {"kty": "EC", "crv": "P-256", "x": url64(public[1:33]), "y": url64(public[33:]),
                              "d": url64(theirs.private_numbers().private_value.to_bytes(32))},
            "extension_public": public.hex(), "harbor_public": harbor_public.hex(),
            "extension_nonce": nonces["pair extension"].hex(), "harbor_nonce": nonces["pair harbor"].hex(),
            "extension_mac": wire.b64(wire.proof(made.proof_key, wire.EXTENSION, made.said, name)),
            "harbor_mac": wire.b64(wire.proof(made.proof_key, wire.HARBOR, made.said, pairing)),
            "link_key": made.link_key.hex()},
        "connection": {
            "id": pairing, "extension_nonce": nonces["connect extension"].hex(),
            "harbor_nonce": nonces["connect harbor"].hex(),
            "harbor_mac": wire.b64(wire.proof(proof_key, wire.HARBOR, said)),
            "extension_mac": wire.b64(wire.proof(proof_key, wire.EXTENSION, said)),
            "from_harbor": [{"text": t, "frame": harbor.seal(t.encode()).hex()} for t in texts],
            "from_extension": [{"text": t, "frame": extension.seal(t.encode()).hex()} for t in texts]}}


@sealing
def test_the_vectors_are_what_wire_py_makes():
    """wire.test.cjs checks the same file. After a change to wire.py, write it again with
    `python tests/browser_linux/write_vectors.py`."""
    assert json.loads(VECTORS.read_text(encoding="utf-8")) == vectors()


def test_both_sides_have_the_same_ports():
    script = (SOURCE / "background.js").read_text(encoding="utf-8")
    ports = tuple(int(p) for p in re.search(r"const PORTS = \[([0-9, ]+)\]", script).group(1).split(","))
    assert ports == link.PORTS
    for browser in builder.BROWSERS:
        manifest = json.loads(builder.files(browser)["manifest.json"])
        policy = manifest["content_security_policy"]["extension_pages"]
        assert re.search(r"connect-src ([^;]+)", policy).group(1).split() == [f"ws://127.0.0.1:{p}" for p in ports]
    assert json.loads(builder.files("chromium")["manifest.json"])["host_permissions"] == \
        [f"http://127.0.0.1:{p}/*" for p in ports]


def test_both_sides_call_the_same_sites_schools():
    from service.study.canvas_parse import is_school_url
    hosts = ["school.instructure.com", "instructure.com", "canvas.example.edu", "canvas.example.org", "example.edu",
             "classroom.google.com", "google.com", "schoology.com", "district.schoology.com", "x.powerschool.com",
             "learn.blackboard.com", "uni.brightspace.com", "d2l.com", "uni.d2l.com", "us.edstem.org", "edstem.org",
             "www.gradescope.com", "gradescope.com", "moodle.example.org", "moodle2.example.ac.uk",
             "notmoodle.example.org", "portal.springfield.k12.or.us", "k12.or.us", "a.k12.us", "example.com",
             "instructure.com.evil.net", "notedu.com", "example.edu.evil.net", "mycanvas.example.org",
             "example.ac.in", "my.example.edu.au", "example.kent.sch.uk", "ac.uk", "edu.au", "example.ac.com"]
    urls = [f"{scheme}://{host}/courses/1" for host in hosts for scheme in ("https", "http")]
    # Run as the browser runs them, not with require(): that looks for a package.json in every folder
    # above this one, and the build's sandbox refuses one in the home folder.
    script = ("for (const file of ['shared/private-filter.js', 'linux/address.js']) new Function('module',"
              "require('node:fs').readFileSync('browser-extension/' + file, 'utf8'))();"
              "const A = globalThis.HarborAddress;"
              "console.log(JSON.stringify(JSON.parse(process.argv[1]).map(A.school)))")
    done = subprocess.run([node(), "-e", script, json.dumps(urls)], cwd=ROOT, capture_output=True, text=True,
                          timeout=30, env=ENV, check=True)
    assert dict(zip(urls, json.loads(done.stdout))) == {u: is_school_url(u) for u in urls}


def test_every_word_that_needs_a_form_for_harbor_needs_one_here():
    words = re.search(r"\(\?:(.+)\)\\b", tools._SENDS.pattern).group(1).split("|")
    script = (SOURCE / "page.js").read_text(encoding="utf-8")
    ours = "".join(re.findall(r"'([^']*)'", script[script.index("const SENDS"):script.index("// Code boxes")]))
    ours = re.compile(ours.replace("\\\\", "\\").removesuffix("i"), re.I)
    assert len(words) > 10 and [w for w in words if not ours.search(w)] == []


# -- the two builds ------------------------------------------------------------------------------

@pytest.fixture(scope="module")
def built(tmp_path_factory):
    return {path.name: path for path in builder.build(tmp_path_factory.mktemp("extension"))}


def test_the_same_sources_give_the_same_files(built, tmp_path):
    def contents(folder: Path) -> dict[str, bytes]:
        return {p.relative_to(folder).as_posix(): p.read_bytes() for p in sorted(folder.rglob("*")) if p.is_file()}
    for path in builder.build(tmp_path):
        assert contents(path) == contents(built[path.name]) == builder.files(path.name)
    with pytest.raises(SystemExit):
        builder.build(tmp_path)


def test_every_source_file_is_in_the_build_or_is_the_manifest():
    assert {p.name for p in SOURCE.iterdir() if not p.name.startswith(".")} == {*builder.OURS, "manifest.source.json"}


@pytest.mark.parametrize("browser", builder.BROWSERS)
def test_the_manifest_asks_for_no_more_than_this(built, browser):
    manifest = json.loads((built[browser] / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["manifest_version"] == 3
    assert manifest["permissions"] == ["activeTab", "alarms", "scripting", "storage"]
    assert manifest["optional_host_permissions"] == ["http://*/*", "https://*/*"]
    assert manifest["incognito"] == "not_allowed"
    assert not {"externally_connectable", "web_accessible_resources", "content_scripts", "optional_permissions",
                "options_ui", "commands"} & set(manifest)
    assert all(h.startswith("http://127.0.0.1:") for h in manifest.get("host_permissions", []))
    policy = manifest["content_security_policy"]["extension_pages"]
    assert policy.startswith("default-src 'none'; script-src 'self';") and "unsafe" not in policy
    named = [*manifest["icons"].values(), manifest["action"]["default_popup"],
             *(manifest["background"].get("scripts") or [manifest["background"]["service_worker"]])]
    assert all((built[browser] / name).is_file() for name in named)
    background = (built[browser] / "background.js").read_text(encoding="utf-8")
    for listed in (re.search(r"importScripts\((.+)\)", background).group(1),
                   re.search(r"PAGE_FILES = \[(.+?)\]", background, re.S).group(1)):
        assert all((built[browser] / name).is_file() for name in re.findall(r"'([^']+)'", listed))


def test_the_popup_loads_nothing_from_elsewhere_and_runs_nothing_inline():
    page = (SOURCE / "popup.html").read_text(encoding="utf-8")
    assert re.findall(r"<script(?![^>]*\bsrc=)", page) == [] and not re.search(r"\son[a-z]+=|style=|javascript:", page)
    for name in builder.OURS:
        text = (SOURCE / name).read_text(encoding="utf-8")
        assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|\beval\(|new Function", text), name
        if name.startswith("popup"):
            assert not re.search(r"https?://|@import|url\(", text), name
    ids = set(re.findall(r'\bid="([^"]+)"', page))
    assert set(re.findall(r"\bat\('([^']+)'\)", (SOURCE / "popup.js").read_text(encoding="utf-8"))) <= ids


def test_nothing_a_person_reads_names_another_system():
    for name in ("popup.html", "popup.js", "manifest.source.json"):
        assert not re.search(r"\b(?:Mac|macOS|Apple)\b", (SOURCE / name).read_text(encoding="utf-8")), name


# -- the background script and the real listener --------------------------------------------------

@pytest.fixture
def keys(monkeypatch, tmp_path):
    held = {}
    monkeypatch.setattr(turn, "available", lambda: True)            # switched on, as no build is yet
    monkeypatch.setattr("service.paths.moe_dir", lambda: tmp_path)
    monkeypatch.setattr(store, "get", lambda s, a, **k: held.get((s, a)))
    monkeypatch.setattr(store, "set", lambda s, a, v, label="", **k: held.__setitem__((s, a), v))
    monkeypatch.setattr(store, "delete", lambda s, a, **k: held.pop((s, a), None))
    return held


async def until(ready, what: str, seconds: float = 10):
    end = asyncio.get_running_loop().time() + seconds
    while not ready():
        assert asyncio.get_running_loop().time() < end, f"{what}: not in {seconds:g} s"
        await asyncio.sleep(0.02)


@sealing
def test_the_background_script_pairs_and_works_with_the_real_listener(keys):
    """Over real sockets, with Node's own WebSocket; the page and the browser are made up."""
    need_loopback()
    from tests.linux.harness import free_port

    async def go():
        ports = (free_port(), free_port())
        harbor = link.Listener((ports[1],))         # nothing answers on the first
        code, _ = await harbor.show_code()
        peer = await asyncio.create_subprocess_exec(
            node(), "tests/browser_linux/peer.cjs", json.dumps(ports), cwd=ROOT, env=ENV,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)

        async def press(**message):
            peer.stdin.write(json.dumps(message).encode() + b"\n")
            return json.loads(await asyncio.wait_for(peer.stdout.readline(), 15))
        try:
            assert await press(say="state") == "unpaired"
            assert await press(say="pair", code="A" * 12) == "code"
            assert await press(say="pair", code=code) == "paired"
            await until(lambda: harbor.sessions, "the paired browser connects")
            [pairing] = pairings.listed()
            assert pairing.origin == ORIGIN
            session = harbor.sessions[pairing.id]
            assert await harbor.ask(session, "tabs", {}, 5) == [
                {"tab": 1, "title": "A page", "url": "https://shop.example.com/cart", "active": True}]
            page = await harbor.ask(session, "read", {"tab": None}, 5)
            assert page["text"].startswith("# Cart") and page["next"] is None
            where = {"tab": 1, "page": page["page"]}
            # tools.py refuses an element whose site is not the origin of the page it read.
            assert {e["site"] for e in page["elements"]} == {"https://shop.example.com"}
            found = {tools._element(e)["label"]: e["ref"] for e in page["elements"]}
            send = tools._element(await harbor.ask(session, "describe", {**where, "ref": found["Send"]}, 5))
            assert send["form"] == {"url": "https://shop.example.com/talk", "method": "post",
                                    "fields": [{"label": "Message", "value": "Grüße 世界"}]}
            message = await harbor.ask(session, "describe", {**where, "ref": found["Message"]}, 5)
            assert await harbor.ask(session, "type", {**where, "ref": found["Message"], "text": "Hello", "expect": message}, 5) == {}
            with pytest.raises(link.Refused, match="changed"):
                await harbor.ask(session, "click", {**where, "ref": found["Send"], "expect": send}, 5)
            send = await harbor.ask(session, "describe", {**where, "ref": found["Send"]}, 5)
            assert await harbor.ask(session, "click", {**where, "ref": found["Send"], "expect": send}, 8) == \
                {"url": "https://shop.example.com/cart"}
            with pytest.raises(link.Refused, match="unsupported"):
                await harbor.ask(session, "eval", {"code": "1"}, 5)
            assert await press(say="state") == "connected"
            assert await harbor.ask(session, "forget", {}, 5) == {}
            await until(lambda: not harbor.sessions, "the connection ends")
            assert await press(say="state") == "unpaired"
        finally:
            peer.kill()
            await peer.wait()
            await harbor.stop()
    asyncio.run(asyncio.wait_for(go(), 60))
