"""Slack and Discord on Linux: tokens kept in the keyring through one Linux-only route,
the same rules on what may be read and messaged, Linux's own wording, and no WhatsApp.
Runs on a Mac too, with the platform switched by hand and an invented keyring."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
import sys
import types
from pathlib import Path

import pytest

from service import hostplatform
from service.platforms import api, base, credentials, registry, selection
from tests.test_platforms import (FAKE_DISCORD, FAKE_SLACK_APP, FAKE_SLACK_USER,  # noqa: F401
                                  clean_state, client, connect_fake)

# Invented tokens, built in pieces so secret scanners don't read them as real ones.
OWN_TOKEN = "-".join(["xox" + "p", "the", "persons", "own", "0000"])
EARLIER_TOKEN = "-".join(["xox" + "p", "was", "there", "before", "0000"])


class SecretsError(Exception):
    pass


class Keyring:
    """What service/linux/secrets.py offers the platforms, in memory."""

    def __init__(self):
        self.saved: dict[tuple[str, str], str] = {}
        self.locked = False
        self.listeners = []

    def security_command(self, args):
        key = (args[args.index("-s") + 1], args[args.index("-a") + 1])
        answer = lambda code, out=b"": subprocess.CompletedProcess(["security"], code, out, b"")  # noqa: E731
        if self.locked:
            return answer(51)
        if key not in self.saved:
            return answer(44)
        if args[0] == "delete-generic-password":
            del self.saved[key]
            return answer(0)
        return answer(0, self.saved[key].encode() + b"\n" if "-w" in args else b"")

    def set(self, service, account, value, label=""):
        if self.locked:
            raise SecretsError("Your keyring is locked.")
        self.saved[service, account] = value


def tokens_client():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    app = FastAPI()
    app.include_router(api.router)
    app.include_router(api.linux_router)
    return TestClient(app)


@pytest.fixture
def harbors_window(monkeypatch):
    """The kernel's answer, set by hand: the request came from Harbor's own window."""
    proven = {"yes": True}
    monkeypatch.setattr("service.harbor_reset.caller_is_shell", lambda request: proven["yes"])
    return proven


@pytest.fixture
def linux(monkeypatch, harbors_window):
    ring = Keyring()
    module = types.ModuleType("service.linux.secrets")
    module.SecretsError = SecretsError
    module.security_command, module.set = ring.security_command, ring.set
    module.on_change = ring.listeners.append
    package = sys.modules.get("service.linux") or types.ModuleType("service.linux")
    monkeypatch.setitem(sys.modules, "service.linux", package)
    monkeypatch.setitem(sys.modules, "service.linux.secrets", module)
    monkeypatch.setattr(package, "secrets", module, raising=False)
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    return ring


def save(tokens, platform="slack", **more):
    return tokens_client().post(f"/platforms/{platform}/tokens", json={"tokens": tokens}, **more)


def test_tokens_go_to_the_keyring_and_connect_without_being_shown(linux, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    fake = connect_fake(monkeypatch)
    reply = save({"slack-user": f" {FAKE_SLACK_USER}\n"})
    assert reply.status_code == 200, reply.text
    assert linux.saved == {(credentials.SERVICE, "slack-user"): FAKE_SLACK_USER}
    assert fake.token_seen == FAKE_SLACK_USER          # read back from the keyring by connect()
    assert FAKE_SLACK_USER not in reply.text + caplog.text
    # Nothing is readable until the person picks a chat, as on a Mac.
    assert selection.selected("slack") == frozenset()


@pytest.mark.parametrize("tokens", [
    {}, None, [], "x", {"slack-user": ""}, {"slack-user": 5}, {"slack-user": "two words"},
    {"discord-bot": FAKE_DISCORD}, {"github": FAKE_SLACK_USER},
    {"slack-user": FAKE_SLACK_APP},                      # the wrong one of the two
    {"slack-user": FAKE_SLACK_USER, "nope": "x"},       # one bad field saves neither
])
def test_a_wrong_token_saves_nothing_and_is_not_quoted(linux, monkeypatch, tokens):
    connect_fake(monkeypatch)
    reply = save(tokens)
    assert reply.status_code == 422 and not linux.saved
    for secret in (FAKE_SLACK_USER, FAKE_SLACK_APP, FAKE_DISCORD):
        assert secret not in reply.text


def test_the_token_route_refuses_pages_other_bodies_and_long_ones(linux, monkeypatch):
    connect_fake(monkeypatch)
    good = {"slack-user": FAKE_SLACK_USER}
    assert save(good, headers={"Origin": "https://example.com"}).status_code == 403
    assert tokens_client().post("/platforms/slack/tokens", content=b"{}",
                         headers={"Content-Type": "text/plain"}).status_code == 415
    assert tokens_client().post("/platforms/slack/tokens", content=b"not json",
                         headers={"Content-Type": "application/json"}).status_code == 422
    assert tokens_client().post("/platforms/slack/tokens", json={"tokens": good, "extra": 1}).status_code == 422
    assert save({"slack-user": "x" * 40_000}).status_code == 413
    # 404 in a build without WhatsApp, 422 in one that has it: it takes no token either way.
    assert tokens_client().post("/platforms/whatsapp/tokens", json={"tokens": good}).status_code in (404, 422)
    assert not linux.saved


def test_a_locked_keyring_says_so_and_saves_nothing(linux, monkeypatch):
    connect_fake(monkeypatch)
    linux.locked = True
    reply = save({"slack-user": FAKE_SLACK_USER})
    assert reply.status_code == 409 and reply.json()["detail"].startswith("Your keyring is locked.")
    assert not linux.saved


def test_the_token_route_does_not_exist_on_a_mac(monkeypatch, harbors_window):
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    connect_fake(monkeypatch)
    ran = []
    monkeypatch.setattr(credentials, "_security", lambda args: ran.append(args))
    # Not on the router every system serves; only the Linux "chats" area serves linux_router.
    assert all(getattr(route, "path", "") != "/platforms/{platform}/tokens" for route in api.router.routes)
    assert client().post("/platforms/slack/tokens", json={"tokens": {"slack-user": FAKE_SLACK_USER}}).status_code == 404
    assert save({"slack-user": FAKE_SLACK_USER}).status_code == 404 and not ran
    with pytest.raises(RuntimeError):
        credentials.save("slack-user", FAKE_SLACK_USER)


def test_other_routes_still_refuse_a_token(linux, monkeypatch):
    connect_fake(monkeypatch)
    reply = client().post("/platforms/slack/channels", json={"selected": [FAKE_SLACK_USER]})
    assert reply.status_code == 400 and "notch" not in reply.text and FAKE_SLACK_USER not in reply.text


def test_disconnect_removes_the_token_from_the_keyring(linux):
    credentials.save("slack-user", FAKE_SLACK_USER)
    assert credentials.has_token("slack-user") and credentials.read_token("slack-user") == FAKE_SLACK_USER
    credentials.delete("slack-user")
    assert not linux.saved and not credentials.has_token("slack-user")


def test_saved_apps_connect_once_the_keyring_is_unlocked(linux, monkeypatch):
    tried = []

    async def reconnect(platform):
        tried.append((platform, credentials.has_token("slack-user")))
        return False
    monkeypatch.setattr(registry, "reconnect_saved", reconnect)
    linux.saved[credentials.SERVICE, "slack-user"] = FAKE_SLACK_USER
    linux.locked = True

    async def run():
        await registry.start_all()
        assert ("slack", False) in tried
        tried.clear()
        linux.locked = False
        await asyncio.to_thread(linux.listeners[0])
        for _ in range(50):
            await asyncio.sleep(0.01)
            if tried:
                break
        assert ("slack", True) in tried
    asyncio.run(run())


def test_setup_and_status_name_linux_places(linux, monkeypatch):
    monkeypatch.setitem(registry._reconnect_problems, "slack",
                        "Slack didn't answer when Harbor started. Open Settings › Apps to connect again.")
    text = client().get("/platforms").text
    assert "Harbor's Settings" in text
    for mac in ("notch", "Keychain", "the Mac", "this Mac", "› Apps"):
        assert mac not in text, mac


def test_words_are_unchanged_on_a_mac(monkeypatch):
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    for said, _ in base._LINUX_WORDS:
        assert base.words(said) == said


def test_whatsapp_is_not_offered_on_linux():
    """In a process of its own: the list of apps is made at import."""
    code = ("from service import build_features, hostplatform\n"
            "build_features.whatsapp_enabled = lambda: True\n"
            "for linux in (True, False):\n"
            "    hostplatform.IS_LINUX = linux\n"
            "    import sys; sys.modules.pop('service.platforms.base', None)\n"
            "    from importlib import import_module\n"
            "    base = import_module('service.platforms.base')\n"
            "    print(*base.PLATFORM_IDS, '|', base.NO_WHATSAPP)\n")
    out = subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).resolve().parents[1],
                         capture_output=True, text=True, check=True).stdout.splitlines()
    assert out[0].startswith("slack discord |") and "on Linux" in out[0]
    assert out[1] == "whatsapp slack discord | WhatsApp isn't part of this build of Harbor"


WHATSAPP_CHILD = """
import asyncio, json, os, sys
from pathlib import Path
from service import build_features, hostplatform
from service.paths import MOE_DIR
assert MOE_DIR.resolve().is_relative_to(Path(os.environ["HARBOR_HOME"]).resolve())
linux = sys.argv[1] == "linux"
# PLATFORM_IDS is fixed when service.platforms.base is imported: it must not be yet.
loaded_early = sorted(name for name in sys.modules if name.startswith("service.platforms"))
hostplatform.IS_LINUX, hostplatform.IS_MACOS = linux, not linux
build_features.whatsapp_enabled = lambda: True
chat = "15550100200@s.whatsapp.net"
folder = MOE_DIR / "platforms" / "whatsapp"
folder.mkdir(parents=True)
(folder / "enabled").write_text("1")
(folder.parent / "selection.json").write_text(json.dumps({"whatsapp": {
    "channels": [{"id": chat, "label": "Sam", "kind": "dm"}], "selected": [chat], "missing": [], "revision": 1}}))
from service.assistant import outbox
asked = []
async def request(event, payload, **more):
    asked.append([event, payload["to"]])
    return {"ok": True, "delivery": "sent", "action_id": "a1"}
outbox.request = request
from service.platforms import base, registry, whatsapp
from service.platforms.slack import ADAPTER as slack
from service.tools import action_tools
from service.tools.registry import REGISTRY
tool = REGISTRY["send_chat"]
out = {"loaded_early": loaded_early, "ids": list(base.PLATFORM_IDS),
       "turned_on": whatsapp.ADAPTER.enabled(), "connected": registry.connected_ids(),
       "reason": registry.sync_tool_availability(), "hidden": tool.unavailable_reason,
       "apps": tool.parameters["properties"]["app"]["enum"]}
def send(**more):
    return str(asyncio.run(action_tools.send_chat("WhatsApp", "Sam", "running late", **more)))
out["alone"] = send()
out["approved"] = send(resolved_to=chat)                    # the chat a card had settled
type(slack).status = lambda self: base.AdapterStatus(connected=True, state="connected")
out["offered_with_slack"] = registry.sync_tool_availability() == "" and not tool.unavailable_reason
out["beside_slack"] = send()
out["asked"] = asked
print(json.dumps(out))
"""


def whatsapp_connected_on(system: str, tmp_path: Path) -> dict:
    """What send_chat does with WhatsApp turned on and one of its chats picked, in a process of
    its own because the list of apps is made at import."""
    env = {**os.environ, **{name: str(tmp_path / system) for name in ("HOME", "MOE_DIR", "HARBOR_HOME")}}
    (tmp_path / system).mkdir()
    done = subprocess.run([sys.executable, "-c", WHATSAPP_CHILD, system], env=env, capture_output=True, text=True,
                          cwd=Path(__file__).resolve().parents[1], timeout=120)
    assert done.returncode == 0, done.stderr[-2000:]
    return json.loads(done.stdout.splitlines()[-1])


def test_a_connected_whatsapp_can_neither_offer_send_chat_nor_be_sent_through_on_linux(tmp_path):
    """send_chat reaches WhatsApp's sender through its adapter, where a check that follows the
    tool's own code can't see it."""
    mac = whatsapp_connected_on("mac", tmp_path)            # the same set-up does send on a Mac
    assert mac["loaded_early"] == [] and mac["ids"] == ["whatsapp", "slack", "discord"]
    assert mac["turned_on"] and mac["connected"] == ["whatsapp"] and mac["hidden"] == ""
    assert ["send_whatsapp", "15550100200@s.whatsapp.net"] in mac["asked"]

    linux = whatsapp_connected_on("linux", tmp_path)
    assert linux["loaded_early"] == [] and linux["ids"] == ["slack", "discord"]
    assert linux["turned_on"]                               # the same saved connection
    assert linux["connected"] == [] and linux["reason"] and linux["hidden"] == linux["reason"]
    assert linux["apps"] == ["slack", "discord"]
    assert linux["offered_with_slack"]                      # the tool is offered for Slack, never for WhatsApp
    for said in (linux["alone"], linux["approved"], linux["beside_slack"]):
        assert "NOT sent" in said and "can't use WhatsApp on Linux" in said
    assert linux["asked"] == []


def test_a_saved_token_reads_back_from_the_real_password_file(monkeypatch, tmp_path):
    """No stand-in: service/linux/secrets.py itself, on a computer with no keyring."""
    pytest.importorskip("cryptography")
    from service.linux import secrets as store

    ring = types.ModuleType("secretstorage")
    for name in ("SecretStorageException", "ItemNotFoundException", "LockedException", "PromptDismissedException",
                 "SecretServiceNotAvailableException"):
        setattr(ring, name, type(name, (Exception,), {}))
    ring.check_service_availability = lambda connection: False
    monkeypatch.setitem(sys.modules, "secretstorage", ring)
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    (tmp_path / "home").mkdir()
    for name, value in (("HOME", "home"), ("XDG_DATA_HOME", "data")):
        monkeypatch.setenv(name, str(tmp_path / value))
    monkeypatch.setattr(store, "CONNECT", lambda watch: types.SimpleNamespace(close=lambda: None))
    for name, value in (("_KEYRING", store._Keyring()), ("_FILE", store._File()), ("_status", None),
                        ("_listeners", []), ("_SCRYPT", {"n": 2 ** 10, "r": 8, "p": 1})):
        monkeypatch.setattr(store, name, value)

    def on_disk():
        return any(FAKE_SLACK_USER.encode() in p.read_bytes() for p in tmp_path.rglob("*") if p.is_file())
    credentials.forget()
    try:
        with pytest.raises(store.SecretsError) as why:
            credentials.save("slack-user", FAKE_SLACK_USER)     # no safe place yet, so it goes nowhere
        assert str(why.value) and not on_disk()
        store.create_file("an invented passphrase")
        credentials.save("slack-user", FAKE_SLACK_USER)
        credentials.forget()
        assert credentials.has_token("slack-user") and credentials.read_token("slack-user") == FAKE_SLACK_USER
        assert not on_disk()
        assert credentials.delete("slack-user") and not credentials.has_token("slack-user")
    finally:
        credentials.forget()



# -- who may save a token ----------------------------------------------------------------

@pytest.mark.parametrize("proof", [False, "raises"])
def test_only_harbors_own_window_may_save_a_token(linux, monkeypatch, harbors_window, proof):
    connect_fake(monkeypatch)
    if proof == "raises":
        def unknown(request):
            raise OSError("the kernel could not say")
        monkeypatch.setattr("service.harbor_reset.caller_is_shell", unknown)
    else:
        harbors_window["yes"] = False
    linux.saved[credentials.SERVICE, "slack-user"] = OWN_TOKEN
    reply = save({"slack-user": FAKE_SLACK_USER})
    assert reply.status_code == 403 and "Harbor's own window" in reply.text
    assert linux.saved == {(credentials.SERVICE, "slack-user"): OWN_TOKEN}


def test_the_chats_area_serves_the_route_and_says_whatsapp_is_missing(linux):
    from service.linux.features import chats
    assert chats.TOOLS == {} and chats.tools() == {}
    assert chats.routers() == [api.linux_router]
    [(name, state, text)] = chats.doctor()
    assert (name, state, text) == ("WhatsApp", "missing", base.NO_WHATSAPP + ".")    # its Linux words: above


# -- several tokens, all or none --------------------------------------------------------

def test_a_second_token_that_cannot_be_saved_puts_the_first_back(linux, monkeypatch):
    connect_fake(monkeypatch)
    ring = linux
    real = ring.set
    ring.saved[credentials.SERVICE, "slack-user"] = EARLIER_TOKEN

    def set_until_the_second(service, account, value, label=""):
        if account == "slack-app":
            raise SecretsError("Your keyring is locked.")
        real(service, account, value, label)
    monkeypatch.setattr(sys.modules["service.linux.secrets"], "set", set_until_the_second)
    reply = save({"slack-user": FAKE_SLACK_USER, "slack-app": FAKE_SLACK_APP})
    assert reply.status_code == 409
    assert ring.saved == {(credentials.SERVICE, "slack-user"): EARLIER_TOKEN}


def test_a_token_that_was_not_there_before_is_removed_again(linux, monkeypatch):
    connect_fake(monkeypatch)
    ring = linux
    real = ring.set

    def set_until_the_second(service, account, value, label=""):
        if account == "slack-app":
            raise SecretsError("Your keyring is locked.")
        real(service, account, value, label)
    monkeypatch.setattr(sys.modules["service.linux.secrets"], "set", set_until_the_second)
    assert save({"slack-user": FAKE_SLACK_USER, "slack-app": FAKE_SLACK_APP}).status_code == 409
    assert ring.saved == {}



@pytest.mark.parametrize("answer", [36, "raises", "not a token"])
def test_a_saved_token_that_cannot_be_read_stops_the_save_before_any_write(linux, monkeypatch, answer):
    connect_fake(monkeypatch)
    ring = linux
    ring.saved[credentials.SERVICE, "slack-app"] = FAKE_SLACK_APP
    real = ring.security_command

    def unreadable(args):
        if args[0] == "find-generic-password" and "slack-app" in args:
            if answer == "raises":
                raise OSError("the keyring went away")
            if answer == "not a token":
                return subprocess.CompletedProcess(["security"], 0, b"two words\n", b"")
            return subprocess.CompletedProcess(["security"], answer, b"", b"")
        return real(args)
    monkeypatch.setattr(sys.modules["service.linux.secrets"], "security_command", unreadable)
    wrote = []
    monkeypatch.setattr(sys.modules["service.linux.secrets"], "set", lambda *a, **k: wrote.append(a[1]))
    reply = save({"slack-user": FAKE_SLACK_USER, "slack-app": FAKE_SLACK_APP})
    assert reply.status_code == 409 and "changed nothing" in reply.text and "locked" not in reply.text
    assert wrote == [] and ring.saved == {(credentials.SERVICE, "slack-app"): FAKE_SLACK_APP}
