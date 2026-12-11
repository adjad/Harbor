"""Slack and Discord on Linux: tokens kept in the keyring through one Linux-only route,
the same rules on what may be read and messaged, Linux's own wording, and no WhatsApp.
Runs on a Mac too, with the platform switched by hand and an invented keyring."""
from __future__ import annotations

import asyncio
import logging
import subprocess
import sys
import types
from pathlib import Path

import pytest

from service import hostplatform
from service.platforms import api, base, credentials, registry, selection
from tests.test_platforms import (FAKE_DISCORD, FAKE_SLACK_APP, FAKE_SLACK_USER,  # noqa: F401
                                  clean_state, client, connect_fake)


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


@pytest.fixture
def linux(monkeypatch):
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


def save(tokens, **more):
    return client().post("/platforms/slack/tokens", json={"tokens": tokens}, **more)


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
    assert client().post("/platforms/slack/tokens", content=b"{}",
                         headers={"Content-Type": "text/plain"}).status_code == 415
    assert client().post("/platforms/slack/tokens", content=b"not json",
                         headers={"Content-Type": "application/json"}).status_code == 422
    assert client().post("/platforms/slack/tokens", json={"tokens": good, "extra": 1}).status_code == 422
    assert save({"slack-user": "x" * 40_000}).status_code == 413
    # 404 in a build without WhatsApp, 422 in one that has it: it takes no token either way.
    assert client().post("/platforms/whatsapp/tokens", json={"tokens": good}).status_code in (404, 422)
    assert not linux.saved


def test_a_locked_keyring_says_so_and_saves_nothing(linux, monkeypatch):
    connect_fake(monkeypatch)
    linux.locked = True
    reply = save({"slack-user": FAKE_SLACK_USER})
    assert reply.status_code == 409 and reply.json()["detail"] == "Your keyring is locked."


def test_the_token_route_does_not_exist_on_a_mac(monkeypatch):
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    connect_fake(monkeypatch)
    ran = []
    monkeypatch.setattr(credentials, "_security", lambda args: ran.append(args))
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
