"""Linux publishes the person's own addresses for the Day plan email (service/providers/mail/identity.py).

On a Mac the app posts Apple Mail's accounts to /email/identity; Linux has no such reader, so the
service publishes its connected accounts' addresses itself, through the same publish_identity.
Aliases are never published, a locked Google account still is, an unreadable list revokes, and a
Mac publishes nothing. Every address is invented; nothing is sent and no keyring is read.
"""
from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest

from service import gmail_source as G
from service import hostplatform
from service.assistant import daily_workspace_api as api
from service.assistant.day_plan_email import EmailStore, SelfIdentity
from service.providers.mail import accounts, connect, identity, reader

ZONE = "America/New_York"


@pytest.fixture
def lists(monkeypatch):
    """Linux, a fresh identity state, and three account lists the test fills in."""
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    for name in ("_identity", "_identity_started", "_identity_epoch", "_identity_previous", "_identity_settled"):
        monkeypatch.setattr(api, name, getattr(api, name))
    monkeypatch.setattr(api, "_identity", SelfIdentity(epoch="start"))
    monkeypatch.setattr(api, "_identity_started", 0.0)
    monkeypatch.setattr(api, "_identity_previous", ())
    monkeypatch.setattr(api, "_identity_settled", False)
    found = {"own": {}, "google": {}, "locked": {}}
    monkeypatch.setattr(accounts, "own", lambda: dict(found["own"]))
    monkeypatch.setattr(G, "connected_accounts", lambda *a, **k: dict(found["google"]))
    monkeypatch.setattr(G, "locked_accounts", lambda: dict(found["locked"]))
    return found


def own(address, *aliases, username="", kind="imap"):
    return SimpleNamespace(address=address, aliases=aliases, kind=kind, detail={"username": username})


def test_every_connected_account_is_published_and_no_alias(lists):
    lists["own"]["sam@example.org"] = own("sam@example.org", "boss@example.org")
    lists["google"]["Sam.Lee@Example.com"] = {}
    lists["locked"]["sam.work@example.net"] = "Unlock your keyring."
    identity.publish()
    now, me = time.time(), api.self_identity()
    assert me.complete and me.addresses == ("sam.lee@example.com", "sam.work@example.net", "sam@example.org")
    assert all(me.verified(a, now) for a in me.addresses) and not me.verified("boss@example.org", now)


def test_an_imap_login_that_is_not_its_address_is_not_published(lists):
    # The server accepted login "sam", which proves nothing about the typed address.
    lists["own"]["sam@example.org"] = own("sam@example.org", username="sam")
    lists["own"]["kim@example.org"] = own("kim@example.org", username="Kim@Example.org ")
    lists["own"]["lee@example.org"] = own("lee@example.org")
    lists["own"]["pat@example.org"] = own("pat@example.org", username="sam", kind="graph")
    identity.publish()
    now, me = time.time(), api.self_identity()
    assert me.complete and me.addresses == ("kim@example.org", "lee@example.org", "pat@example.org")
    assert not me.verified("sam@example.org", now)


def test_the_same_list_again_keeps_the_consent(lists):
    lists["own"]["sam@example.org"] = own("sam@example.org")
    identity.publish()
    first = api.self_identity()
    time.sleep(0.002)
    identity.publish()
    again = api.self_identity()
    assert (again.epoch, again.signature()) == (first.epoch, first.signature())
    assert again.received_at > first.received_at


def test_a_locked_keyring_does_not_revoke(lists):
    lists["google"]["sam@example.com"] = {}
    identity.publish()
    first = api.self_identity()
    lists["google"].clear()
    lists["locked"]["sam@example.com"] = "Unlock your keyring."
    identity.publish()
    assert api.self_identity().epoch == first.epoch and api.self_identity().verified("sam@example.com", time.time())


def test_a_removed_account_stops_being_the_persons_at_once(lists):
    lists["own"]["sam@example.org"] = own("sam@example.org")
    lists["own"]["old@example.org"] = own("old@example.org")
    identity.publish()
    before = api.self_identity()
    del lists["own"]["old@example.org"]
    identity.publish()
    after = api.self_identity()
    assert after.epoch != before.epoch and not after.verified("old@example.org", time.time())
    assert after.verified("sam@example.org", time.time())


def test_no_account_is_a_complete_empty_list(lists):
    identity.publish()
    me = api.self_identity()
    assert me.complete and me.addresses == () and not me.verified("sam@example.org", time.time())


@pytest.mark.parametrize("how", ["raises", "too_many", "not_an_address"])
def test_an_unreadable_list_revokes(lists, monkeypatch, how):
    lists["own"]["sam@example.org"] = own("sam@example.org")
    identity.publish()
    before = api.self_identity()
    assert before.verified("sam@example.org", time.time())
    if how == "raises":
        def broken():
            raise OSError("unreadable")
        monkeypatch.setattr(accounts, "own", broken)
    elif how == "too_many":
        lists["google"].update({f"p{n}@example.com": {} for n in range(identity._MOST)})
    else:
        lists["google"]["not an address"] = {}
    time.sleep(0.002)
    identity.publish()
    after = api.self_identity()
    assert not after.complete and after.addresses == () and after.epoch != before.epoch
    assert not after.verified("sam@example.org", time.time())


def test_publishing_never_raises(lists, monkeypatch):
    def refused(*a, **k):
        raise ValueError("Invalid connected-account identity receipt")
    monkeypatch.setattr(api, "publish_identity", refused)
    identity.publish()


def test_a_mac_publishes_nothing(lists, monkeypatch):
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    monkeypatch.setattr(identity, "addresses", lambda: pytest.fail("read on a Mac"))
    before = api.self_identity()
    identity.publish()
    assert api.self_identity() is before


def test_an_account_change_and_every_reader_pass_publish(lists, monkeypatch):
    calls = []
    monkeypatch.setattr(identity, "publish", lambda: calls.append(1))
    from service.linux import capabilities
    monkeypatch.setattr(capabilities, "changed", lambda *a: None)
    connect._changed()
    connect.google_changed()
    assert len(calls) == 2

    async def one_pass(seconds):
        raise asyncio.CancelledError
    monkeypatch.setattr(reader.asyncio, "sleep", one_pass)
    monkeypatch.setattr(reader, "_mine", lambda: {})
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(reader.run())
    assert len(calls) == 3


def test_a_published_address_can_be_reviewed_and_turned_on(lists, tmp_path):
    lists["own"]["sam@example.org"] = own("sam@example.org")
    lists["own"]["bob@example.org"] = own("bob@example.org", username="alice")
    identity.publish()
    store = EmailStore(tmp_path / "private" / "email.sqlite3", process="test-process")
    try:
        now = time.time()
        preview = store.preview(dict(recipient="sam@example.org", timezone=ZONE, minute=480),
                                "My day plan", "A complete preview", api.self_identity(), now=now,
                                account="sam@example.org")
        assert store.enable(preview["token"], api.self_identity(), confirmed=True, now=now)["enabled"] is True
        for other in ("boss@example.org", "bob@example.org"):    # an alias; a login that isn't it
            with pytest.raises(ValueError):
                store.preview(dict(recipient=other, timezone=ZONE, minute=480),
                              "My day plan", "A complete preview", api.self_identity(), now=now,
                              account="sam@example.org")
    finally:
        store.close()
