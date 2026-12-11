"""The built extension in real Chromium and real Firefox, against the real listener on its
real ports. Only in the linux-live job: the browsers come with GitHub's ubuntu-24.04 image.

The extension refuses pages on this computer, and the test page is on this computer. The way
round is in the browsers' own start-up settings, not in the extension: each is told that the
public-looking name HOST is 127.0.0.1 (--host-resolver-rules, network.dns.localDomains).
The extension has no switch for it and nothing here changes its code.

Nobody is there to answer the browsers' permission question. Firefox has a setting for that
(extensions.webextOptionalPermissionPrompts), so there the site is allowed as a person would
allow it. Chromium has none, so this test's own copy of the manifest is given HOST to begin
with, after the build.
"""
from __future__ import annotations

import asyncio
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import itertools
import json
import os
from pathlib import Path
import shutil
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
import zipfile

import pytest

pytest.importorskip("cryptography")
pytest.importorskip("websockets")

from scripts import build_browser_extension as builder  # noqa: E402
from service.browser.link import listener as link, pairings, tools  # noqa: E402
from service.linux import secrets as store  # noqa: E402
from tests.linux.harness import LIVE, Child, free_port, need  # noqa: E402

pytestmark = pytest.mark.skipif(not (LIVE and sys.platform.startswith("linux")), reason="only in the linux-live job")

HOST = "shop.harbor-test.example"
FIREFOX_ID = "browser-link@harbor.invalid"
FIREFOX_UUID = "6f1b8a52-3c0e-4d57-9b1a-2f6e0d9c4a71"
PAGE = """<!doctype html><meta charset="utf-8"><title>Lamps</title><h1>Lamps</h1><p>Two lamps are left.</p>
<p>Your password is hunter22x</p><div style="opacity:0"><button>Ghost</button></div>
<form action="/talk" method="post"><input name="action" type="hidden" value="ask">
<label>Message <input name="words" value="old words"></label><button>Send</button></form>
<button type="button" onclick="location.reload()">Load again</button>"""


@pytest.fixture(autouse=True)
def keys(monkeypatch, tmp_path):
    held = {}
    monkeypatch.setattr("service.paths.moe_dir", lambda: tmp_path)
    monkeypatch.setattr(store, "get", lambda s, a, **k: held.get((s, a)))
    monkeypatch.setattr(store, "set", lambda s, a, v, label="", **k: held.__setitem__((s, a), v))
    monkeypatch.setattr(store, "delete", lambda s, a, **k: held.pop((s, a), None))


@pytest.fixture
def site():
    """A shop on loopback: .url, and .posted, what its form received."""
    posted = []

    class Shop(BaseHTTPRequestHandler):
        def _page(self, text):
            raw = text.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            self._page(PAGE)

        def do_POST(self):
            raw = self.rfile.read(int(self.headers["Content-Length"]))
            posted.append(urllib.parse.parse_qs(raw.decode()))
            self._page("<!doctype html><title>Thanks</title><p>Thank you.</p>")

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Shop)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    server.posted, server.url = posted, f"http://{HOST}:{server.server_address[1]}/lamps"
    yield server
    server.shutdown()
    server.server_close()


async def until(ready, what: str, seconds: float = 20):
    """Wait for ready(), plain or async, to give something true, and return that."""
    end = asyncio.get_running_loop().time() + seconds
    while True:
        value = ready()
        if asyncio.iscoroutine(value):
            value = await value
        if value:
            return value
        assert asyncio.get_running_loop().time() < end, f"{what}: not in {seconds:g} s"
        await asyncio.sleep(0.1)


class Chromium:
    """Driven over its DevTools socket. Branded Chrome ignores --load-extension."""

    def __init__(self, folder: Path, extension: Path):
        program = shutil.which("chromium") or shutil.which("chromium-browser")
        if program is None:
            need("chromium")
        manifest = json.loads((extension / "manifest.json").read_text())
        manifest["host_permissions"].append(f"http://{HOST}/*")
        (extension / "manifest.json").write_text(json.dumps(manifest))
        # Chromium's own parts have a background.js too. An unpacked extension's id is the
        # start of its folder's hash, written with the letters a to p.
        number = hashlib.sha256(str(extension.resolve()).encode()).hexdigest()[:32]
        self.origin = "chrome-extension://" + "".join(chr(ord("a") + int(digit, 16)) for digit in number)
        self.profile = folder / "profile"
        self.child = Child([
            program, "--headless=new", "--no-sandbox", "--no-first-run", "--disable-gpu", "--disable-dev-shm-usage",
            f"--user-data-dir={self.profile}", "--remote-debugging-port=0", f"--load-extension={extension}",
            f"--disable-extensions-except={extension}", f"--host-resolver-rules=MAP {HOST} 127.0.0.1",
            "--disable-features=DisableLoadExtensionCommandLineSwitch,HttpsUpgrades", "about:blank"],
            log=folder / "chromium.log", env={**os.environ, "HOME": str(folder)})
        self.numbers, self.answers, self.socket = itertools.count(1), {}, None

    async def start(self):
        from websockets.asyncio.client import connect
        ports = self.profile / "DevToolsActivePort"
        port, path = await until(lambda: ports.exists() and len(found := ports.read_text().split()) == 2 and found,
                                 "Chromium starts", 30)
        self.socket = await connect(f"ws://127.0.0.1:{port}{path}", proxy=None, max_size=None)
        self.reader = asyncio.ensure_future(self._listen())
        await until(self._worker, "the extension loads")
        made = await self._call("Target.createTarget", url=self.origin + "/popup.html")
        self.page = (await self._call("Target.attachToTarget", targetId=made["targetId"], flatten=True))["sessionId"]

    async def _listen(self):
        async for raw in self.socket:
            value = json.loads(raw)
            if value.get("id") in self.answers:
                self.answers.pop(value["id"]).set_result(value)

    async def _call(self, method, session=None, **params):
        number = next(self.numbers)
        self.answers[number] = waiting = asyncio.get_running_loop().create_future()
        await self.socket.send(json.dumps({"id": number, "method": method, "params": params}
                                          | ({"sessionId": session} if session else {})))
        answer = await asyncio.wait_for(waiting, 20)
        assert "error" not in answer, f"{method}: {answer['error']}"
        return answer["result"]

    async def _worker(self):
        for target in (await self._call("Target.getTargets"))["targetInfos"]:
            if target["type"] == "service_worker" and target["url"] == self.origin + "/background.js":
                return target
        return None

    async def popup(self, script: str):
        """The value of an expression in the extension's own panel, open as a tab."""
        got = await self._call("Runtime.evaluate", self.page, expression=script, returnByValue=True)
        assert "exceptionDetails" not in got, got
        return got["result"].get("value")

    async def allow(self):
        pass

    async def stop_background(self):
        """As the browser does with an idle extension."""
        worker = (await until(self._worker, "the background script runs"))["targetId"]
        session = (await self._call("Target.attachToTarget", targetId=worker, flatten=True))["sessionId"]
        await self._call("Target.closeTarget", targetId=worker)
        await self._call("Target.detachFromTarget", sessionId=session)

    async def stop(self):
        if self.socket is not None:
            self.reader.cancel()
            await self.socket.close()
        self.child.stop()


class Firefox:
    """Driven through geckodriver, which also installs the extension for one session."""

    def __init__(self, folder: Path, extension: Path):
        need("firefox", "geckodriver")
        self.package = folder / "harbor.xpi"
        with zipfile.ZipFile(self.package, "w") as archive:
            for path in sorted(p for p in extension.rglob("*") if p.is_file()):
                archive.write(path, path.relative_to(extension).as_posix())
        self.origin = f"moz-extension://{FIREFOX_UUID}"
        self.port, self.session = free_port(), None
        # --allow-system-access: opening the panel takes a command in Firefox's own window.
        self.child = Child(["geckodriver", "--allow-system-access", "--host", "127.0.0.1", "--port", str(self.port)],
                           log=folder / "firefox.log", env={**os.environ, "HOME": str(folder)})

    def _send(self, method, path, body=None):
        request = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", method=method,
                                         data=None if body is None else json.dumps(body).encode(),
                                         headers={"Content-Type": "application/json"})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(request, timeout=90) as answer:
                return json.loads(answer.read())["value"]
        except urllib.error.HTTPError as error:
            raise AssertionError(f"{method} {path}: {error.read().decode(errors='replace')[:2000]}") from None

    async def _call(self, path, body):
        return await asyncio.to_thread(self._send, "POST", f"/session/{self.session}{path}", body)

    async def start(self):
        def up():
            try:
                return self._send("GET", "/status")["ready"]
            except OSError:
                return False
        await until(lambda: asyncio.to_thread(up), "geckodriver starts")
        options = {"args": ["-headless"], "prefs": {
            "network.dns.localDomains": HOST, "dom.security.https_first": False,
            "extensions.webextOptionalPermissionPrompts": False,
            "extensions.webextensions.uuids": json.dumps({FIREFOX_ID: FIREFOX_UUID})}}
        made = await asyncio.to_thread(self._send, "POST", "/session", {
            "capabilities": {"alwaysMatch": {"browserName": "firefox", "moz:firefoxOptions": options}}})
        self.session = made["sessionId"]
        await self._call("/moz/addon/install", {"path": str(self.package), "temporary": True})
        # WebDriver may not go to an extension's page, so Firefox opens it, as it opens a panel.
        await self._call("/moz/context", {"context": "chrome"})
        await self._call("/execute/sync", {"args": [self.origin + "/popup.html"], "script": (
            "gBrowser.selectedTab = gBrowser.addTab(arguments[0],"
            " {triggeringPrincipal: Services.scriptSecurityManager.getSystemPrincipal()});")})
        await self._call("/moz/context", {"context": "content"})

        async def panel():
            for handle in await asyncio.to_thread(self._send, "GET", f"/session/{self.session}/window/handles"):
                await self._call("/window", {"handle": handle})
                if await self.popup("document.location.href") == self.origin + "/popup.html":
                    return True
            return False
        await until(panel, "Firefox opens the panel")

    async def popup(self, script: str):
        return await self._call("/execute/sync", {"script": f"return ({script})", "args": []})

    async def allow(self):
        """Ask for the site from a real press, as the panel's button does. Nothing but this
        optional permission lets the extension see the site here."""
        await self.popup("(() => { const api = (window.wrappedJSObject || window).browser;"
                         "document.body.addEventListener('click', () => {"
                         f"  api.permissions.request({{origins: ['http://{HOST}/*']}})"
                         "    .then(given => { document.body.dataset.given = String(given); },"
                         "          error => { document.body.dataset.given = String(error); });"
                         "}, {once: true}); })()")
        found = await self._call("/element", {"using": "css selector", "value": "h1"})
        await self._call(f"/element/{next(iter(found.values()))}/click", {})
        assert await until(lambda: self.popup("document.body.dataset.given"), "the permission is answered") == "true"

    stop_background = None          # WebDriver has no way to do it

    async def stop(self):
        if self.session is not None:
            await asyncio.to_thread(self._send, "DELETE", f"/session/{self.session}")
        self.child.stop()


async def pair_read_act_reload_disconnect(browser, harbor, site):
    await browser.start()
    code, _ = await harbor.show_code()
    assert harbor.port in link.PORTS
    shown = "document.querySelector('#{}')?.hidden === false"
    await until(lambda: browser.popup(shown.format("unpaired")), "the panel asks for a code")
    typed = json.dumps("-".join((code[:4], code[4:8], code[8:])).lower())
    await browser.popup(f"(document.querySelector('#code').value = {typed},"
                        " document.querySelector('#unpaired').requestSubmit(), true)")
    await until(lambda: harbor.sessions, "the paired browser connects")
    [pairing] = pairings.listed()
    assert pairing.origin == browser.origin

    async def ask(do, seconds=30, /, **args):
        return await harbor.ask(next(iter(harbor.sessions.values())), do, args, seconds)

    async def refused(do, /, **args):
        with pytest.raises(link.Refused) as why:
            await ask(do, **args)
        return why.value.code

    assert await ask("tabs") == []
    await browser.allow()
    opened = await ask("open", url=site.url)
    assert opened["url"] == site.url
    tab = opened["tab"]
    assert [(t["tab"], t["title"], t["url"]) for t in await ask("tabs")] == [(tab, "Lamps", site.url)]

    async def read():
        page = await ask("read", tab=tab)
        return page, {tools._element(e)["label"]: {"tab": tab, "page": page["page"], "ref": e["ref"]} for e in page["elements"]}

    page, found = await read()
    assert page["text"].startswith("# Lamps\nTwo lamps are left.")
    assert "hunter22x" not in page["text"] and "old words" not in json.dumps(page) and page["removed"] == 1
    assert list(found) == ["Message", "Send", "Load again"]
    assert {e["site"] for e in page["elements"]} == {site.url.removesuffix("/lamps")}

    before = await ask("describe", **found["Send"])
    assert before["form"] == {"url": site.url.replace("/lamps", "/talk"), "method": "post", "fields": [
        {"label": "action", "value": "ask"}, {"label": "Message", "value": "old words"}]}
    message = await ask("describe", **found["Message"])
    assert await ask("type", **found["Message"], expect=message, text="Is one left?") == {}
    assert await refused("click", **found["Send"], expect=before) == "changed"
    assert site.posted == []

    again = await ask("describe", **found["Load again"])
    assert await ask("click", **found["Load again"], expect=again) == {"url": site.url}
    assert await refused("describe", **found["Send"]) == "changed"          # the same address, another load
    reloaded, found = await read()
    assert reloaded["page"] != page["page"]

    if browser.stop_background:
        first = next(iter(harbor.sessions.values()))
        await browser.stop_background()
        await until(lambda: harbor.sessions and next(iter(harbor.sessions.values())) is not first,
                    "the extension comes back by itself", 90)

    message = await ask("describe", **found["Message"])
    await ask("type", **found["Message"], expect=message, text="Is one left?")
    send = await ask("describe", **found["Send"])
    assert await ask("click", **found["Send"], expect=send) == {"url": site.url.replace("/lamps", "/talk")}
    assert site.posted == [{"action": ["ask"], "words": ["Is one left?"]}]
    assert (await read())[0]["text"] == "Thank you."

    await browser.popup("(document.querySelector('#forget').click(), true)")
    await until(lambda: not harbor.sessions, "the connection ends")
    await until(lambda: browser.popup(shown.format("unpaired")), "the panel asks for a code again")
    await harbor.remove(pairing.id)
    assert harbor.port is None


@pytest.mark.parametrize("browser", [Chromium, Firefox])
def test_pair_read_act_reload_disconnect(browser, site, tmp_path):
    folder = tmp_path / "browser"
    folder.mkdir()
    built = {path.name: path for path in builder.build(tmp_path / "extension")}
    driver = browser(folder, built[browser.__name__.lower()])

    async def go():
        harbor = link.Listener()
        try:
            await pair_read_act_reload_disconnect(driver, harbor, site)
        except BaseException:
            try:
                print("The panel:", await asyncio.wait_for(driver.popup(
                    "[document.location.href, document.readyState, document.body?.innerText].join(' | ')"), 10))
            except Exception as error:  # noqa: BLE001 - the test's own failure says more
                print("The panel can't be read:", repr(error)[:500])
            lines = driver.child.log.read_text(errors="replace").splitlines()
            print("\n".join(line for line in lines if "dbus/" not in line)[-4000:])
            raise
        finally:
            await harbor.stop()
            await driver.stop()
    asyncio.run(asyncio.wait_for(go(), 240))
