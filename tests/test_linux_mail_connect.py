"""Connecting and removing an ordinary mailbox (service/providers/mail/connect.py), and how
its sends reach the outbox. No server: the two sign-in checks are faked."""
from __future__ import annotations

import asyncio
import sys
import types

import pytest

from service import gmail_source as G
from service import hostplatform
from service.providers.mail import accounts, autoconfig, connect, executor, imap, memory, publish, reader, smtp
from service.providers.mail.base import SEND, AuthError, MailError
from service.tools import email_tools as E
from tests.fakes import linux_secrets

ADDRESS = "robin@example.test"
TYPED = {"address": " Robin@Example.test ", "password": " spaces kept "}
FOUND = autoconfig.Settings(autoconfig.Server("imap.example.test", 993, "tls"),
                            autoconfig.Server("smtp.example.test", 587, "starttls"), ADDRESS, "append", "domain")


@pytest.fixture
def world(monkeypatch, tmp_path):
    made = types.SimpleNamespace(keyring=linux_secrets.install(monkeypatch), checked=[], google={}, erased=[], remembered=[],
                                 problems={}, refreshed=[], found=FOUND)
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setattr(accounts, "PATH", tmp_path / "mail_accounts.json")
    monkeypatch.setattr(G, "connected_accounts", lambda cfg=None: dict(made.google))
    monkeypatch.setattr(G, "granted_scopes", lambda a, item=None: set())
    monkeypatch.setattr(G, "erase_account_data", lambda a, **k: made.erased.append(a) or {})
    monkeypatch.setattr(G, "_erase_attachment_text", lambda a: "erased 0")
    monkeypatch.setattr(memory, "erase", lambda a: made.remembered.append(a) or "erased 0")
    monkeypatch.setattr(E, "_external_accounts", {})
    monkeypatch.setattr(E, "_persist_composed_sources", lambda: None)

    async def discover(address, **_k):
        return made.found

    def check(which):
        async def run(account, password):
            made.checked.append((which, password))
            if which in made.problems:
                raise made.problems[which]
        return run

    async def refresh(parts=(), **_k):
        made.refreshed.append(parts)
    monkeypatch.setattr(autoconfig, "discover", discover)
    monkeypatch.setattr(imap, "check", check("imap"))
    monkeypatch.setattr(smtp, "check", check("smtp"))
    monkeypatch.setattr(reader, "refresh", refresh)
    for store in (accounts._generations, accounts._providers, publish.last, reader.errors):
        store.clear()
    return made


def run(values=TYPED, expected=None):
    async def go():
        result = await connect.connect(dict(values), expected)
        await asyncio.sleep(0)
        return result
    return asyncio.run(go())


def refused(world, match, values=TYPED, expected=None):
    with pytest.raises(connect.ConnectError, match=match) as caught:
        run(values, expected)
    assert accounts.own() == {} and world.keyring.held == {} and not connect._working
    assert "spaces kept" not in str(caught.value)


def test_both_servers_are_checked_then_the_account_is_saved(world):
    assert run() == ADDRESS
    assert world.checked == [("imap", " spaces kept "), ("smtp", " spaces kept ")]
    account = accounts.own()[ADDRESS]
    assert account.detail["smtp"] == {"host": "smtp.example.test", "port": 587, "security": "starttls"}
    assert SEND in account.capabilities and "fingerprint" not in account.detail
    assert list(world.keyring.held.values()) == [" spaces kept "] and "spaces" not in accounts.PATH.read_text()
    assert ADDRESS in E._external_accounts and world.refreshed


@pytest.mark.parametrize("which", ["imap", "smtp"])
def test_a_refused_password_saves_nothing(world, which):
    world.problems[which] = AuthError("The mail server didn't accept this password.")
    refused(world, "didn't accept")


def test_what_can_go_wrong_before_a_server_is_asked(world):
    refused(world, "isn't an email address", {**TYPED, "address": "robin"})
    refused(world, "password is needed", {**TYPED, "password": ""})
    refused(world, "Microsoft", {**TYPED, "address": "robin@outlook.com"})
    refused(world, "Sign in with other@example.test", expected="other@example.test")
    world.found = None
    refused(world, "More options")
    world.google[ADDRESS] = {}
    refused(world, "through Google")
    assert world.checked == []


def test_a_locked_keyring_saves_nothing(world):
    world.keyring.problem = world.keyring.SecretsLocked("Unlock your keyring first.")
    refused(world, "Unlock")


def test_servers_typed_by_hand(world):
    world.found = None
    run({**TYPED, "imap_host": "mail.example.test", "smtp_host": "mail.example.test", "smtp_port": "587",
         "username": "robin", "imap_port": "", "imap_security": "", "smtp_security": ""})
    detail = accounts.own()[ADDRESS].detail
    assert detail["username"] == "robin" and detail["imap"]["port"] == 993
    assert detail["smtp"] == {"host": "mail.example.test", "port": 587, "security": "starttls"}


def test_signing_in_again_uses_the_servers_that_worked(world):
    run({**TYPED, "name": "Robin Wren"})
    accounts.mark_expired(ADDRESS, accounts.generation(ADDRESS))
    assert connect.state(ADDRESS, accounts.own()[ADDRESS])[0] == "reconnect"
    world.found = None
    run({**TYPED, "password": "new"}, ADDRESS)
    account = accounts.own()[ADDRESS]
    assert not account.auth_expired and account.name == "Robin Wren" and account.detail["imap"]["host"] == "imap.example.test"


def test_a_bridge_on_this_computer_is_pinned(world, monkeypatch):
    monkeypatch.setattr(smtp, "certificate_fingerprint", lambda *_a: "ab" * 32)
    run({**TYPED, "imap_host": "127.0.0.1", "imap_port": "1143", "smtp_host": "127.0.0.1", "smtp_port": "1025"})
    assert accounts.own()[ADDRESS].detail["fingerprint"] == "ab" * 32


def test_disconnecting_erases_the_mail_and_the_password(world):
    run()
    asyncio.run(connect.disconnect(ADDRESS))
    assert accounts.own() == {} and world.keyring.held == {} and world.erased == [ADDRESS] == world.remembered
    with pytest.raises(MailError):
        asyncio.run(connect.disconnect(ADDRESS))


def test_a_password_that_could_not_be_deleted_is_said_after_the_mail_is_erased(world):
    run()
    world.keyring.problem = world.keyring.SecretsLocked("Unlock your keyring first.")
    with pytest.raises(MailError, match="couldn't delete"):
        asyncio.run(connect.disconnect(ADDRESS))
    assert world.erased == [ADDRESS] and accounts.own() == {}


def test_google_refreshes_keep_the_other_accounts(world):
    run()
    E.configure_external_accounts({"g@gmail.test": {}})
    assert set(E._external_accounts) == {ADDRESS, "g@gmail.test"}


def test_the_mac_list_is_the_callers_alone(world, monkeypatch):
    run()
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    E.configure_external_accounts({"g@gmail.test": {}})
    assert set(E._external_accounts) == {"g@gmail.test"}


# --- the outbox's rule: only a raised NotAttempted proves nothing was sent ------------------------

def test_refusals_are_raised_and_doubt_is_returned(world, monkeypatch):
    class NotAttempted(Exception):
        pass
    module = types.ModuleType("service.linux.executors")
    registered = {}
    module.NotAttempted, module.register = NotAttempted, registered.__setitem__
    monkeypatch.setitem(sys.modules, "service.linux.executors", module)
    monkeypatch.setattr(sys.modules["service.linux"], "executors", module, raising=False)
    answer = {"ok": False, "status": "unknown", "dispatch_started": True, "error": "Not confirmed."}

    async def unsure(_payload):
        return answer
    with monkeypatch.context() as patch:
        patch.setitem(executor.HANDLERS, "forward_email", unsure)
        executor.register()
    assert set(registered) == set(executor.HANDLERS)
    with pytest.raises(NotAttempted, match="Nothing was sent"):
        asyncio.run(registered["send_email"]({"to": ["a@example.org"], "subject": "x", "body": "y"}))
    assert asyncio.run(registered["forward_email"]({})) is answer
