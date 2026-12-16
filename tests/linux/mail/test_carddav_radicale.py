"""The CardDAV source over a real socket: Harbor's stand-in server, and a real Radicale (the dav_server
fixture, installed in the linux-live job). Both serve plain http on 127.0.0.1, which the source accepts for
this computer only: the https rule for any other host is tested in tests/test_linux_contacts_carddav.py."""
from __future__ import annotations

import asyncio

import httpx
import pytest

from service.providers.contacts import carddav
from service.providers.contacts.base import ContactsError
from tests.fakes import carddav_server as fake
from tests.linux.harness import need_loopback


def run(coro):
    return asyncio.run(coro)


def test_over_a_real_loopback_socket(monkeypatch):
    need_loopback()
    vault = fake.install_fake_secrets(monkeypatch)
    fake.connect(vault, host="127.0.0.1")
    srv = fake.FakeCardDav()
    srv.put("a", fake.card("a", "Ann Lee", tel="+1 555 010 0101"))
    with fake.serve(srv) as base:
        src = carddav.CardDavSource(base + "/dav/", "sam")
        assert [p.name for p in run(src.read())] == ["Ann Lee"]
        run(src.add_phone(run(src.read())[0], "555 0188"))
        assert "555 0188" in srv.cards[f"{fake.BOOK}a.vcf"][1].decode()


def test_plain_http_is_still_refused_for_a_name_that_is_not_this_computer(monkeypatch):
    need_loopback()
    vault = fake.install_fake_secrets(monkeypatch)
    fake.connect(vault, host="dav.example.org")
    srv = fake.FakeCardDav()
    with fake.serve(srv) as base:
        port = base.rsplit(":", 1)[1]
        with pytest.raises(ContactsError):
            run(carddav.CardDavSource(f"http://dav.example.org:{port}/dav/", "sam").read())
    assert srv.log == []


def test_the_same_flow_against_real_radicale(dav_server, monkeypatch):
    host = "127.0.0.1"
    vault = fake.install_fake_secrets(monkeypatch)
    fake.connect(vault, user=dav_server.user, host=host, password=dav_server.password)
    book = f"{dav_server.url}{dav_server.user}/book/"
    made = httpx.request("MKCOL", book, auth=(dav_server.user, dav_server.password), content=(
        '<?xml version="1.0"?><create xmlns="DAV:" xmlns:C="urn:ietf:params:xml:ns:carddav"><set><prop>'
        '<resourcetype><collection/><C:addressbook/></resourcetype></prop></set></create>'))
    assert made.status_code in (200, 201)
    src = carddav.CardDavSource(book, dav_server.user)
    person = run(src.create("Ann Lee"))
    run(src.add_phone(person, "+1 555 010 0101"))
    [read] = run(src.read())
    assert read.name == "Ann Lee" and read.phones == ["+1 555 010 0101"]
    run(src.add_email(read, "ann@example.org"))
    [again] = run(src.read())
    assert again.emails == ["ann@example.org"] and again.phones == ["+1 555 010 0101"]
    # discovery from the server's root, as a person would connect it
    [found] = run(carddav.CardDavSource(dav_server.url, dav_server.user).read())
    assert found.name == "Ann Lee"
