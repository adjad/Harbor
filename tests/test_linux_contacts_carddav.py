"""CardDAV discovery, incremental reads, safe edits and where the password may go
(service/providers/contacts/carddav.py) against tests/fakes/carddav_server.py."""
from __future__ import annotations

import asyncio

import httpx
import pytest

from service.providers.contacts import carddav
from service.providers.contacts.base import ContactsError
from tests.fakes import carddav_server as fake

URL = "https://dav.example.org/dav/"


@pytest.fixture
def server(monkeypatch):
    vault = fake.install_fake_secrets(monkeypatch)
    fake.connect(vault)
    srv = fake.FakeCardDav()
    srv.put("a", fake.card("a", "Ann Lee", tel="+1 555 010 0101", email="ann@example.org"))
    srv.put("b", fake.card("b", "Bob Ng", tel="+1 555 010 0102"))
    srv.put("c", fake.card("c", "Cy Roe", extra="BDAY:--05-17"))
    srv.log.clear()
    return srv


def source(srv, url=URL):
    return carddav.CardDavSource(url, "sam", transport=srv.transport())


def run(coro):
    return asyncio.run(coro)


def names(people):
    return [p.name for p in people]


def test_reads_every_card_by_principal_discovery(server):
    people = run(source(server).read())
    assert names(people) == ["Ann Lee", "Bob Ng", "Cy Roe"]
    assert people[0].phones == ["+1 555 010 0101"] and people[2].birthday == "05-17"
    assert all(p.writable and p.source == "carddav:sam@dav.example.org" for p in people)
    assert [r["method"] for r in server.log][:2] == ["PROPFIND", "PROPFIND"]


def test_discovery_from_a_bare_server_through_well_known(server):
    people = run(source(server, "https://dav.example.org/").read())
    assert names(people) == ["Ann Lee", "Bob Ng", "Cy Roe"]
    assert any(r["path"] == "/.well-known/carddav" for r in server.log)


def test_discovery_from_the_address_book_url_itself(server):
    people = run(source(server, "https://dav.example.org" + fake.BOOK).read())
    assert len(people) == 3 and not any(r["path"] == "/dav/principals/sam/" for r in server.log)


def test_sync_token_makes_the_next_read_fetch_only_what_changed(server):
    src = source(server)
    run(src.read())
    server.log.clear()
    assert len(run(src.read())) == 3                      # nothing changed: one cheap PROPFIND
    assert [r["method"] for r in server.log] == ["PROPFIND"]
    server.put("b", fake.card("b", "Bob Ng", tel="+1 555 010 0199"))
    server.put("d", fake.card("d", "Di Fox"))
    server.remove(f"{fake.BOOK}a.vcf")
    server.log.clear()
    people = run(src.read())
    assert names(people) == ["Bob Ng", "Cy Roe", "Di Fox"] and people[0].phones == ["+1 555 010 0199"]
    reports = server.requests("REPORT")
    assert b"sync-collection" in reports[0]["body"] and b"addressbook-multiget" in reports[1]["body"]
    fetched = reports[1]["body"].decode()
    assert "b.vcf" in fetched and "d.vcf" in fetched and "c.vcf" not in fetched


def test_a_server_that_forgot_the_token_gets_a_full_read(server):
    src = source(server)
    run(src.read())
    server.put("d", fake.card("d", "Di Fox"))
    src._state[fake.BOOK and next(iter(src._state))].token = "tok-garbage"
    assert names(run(src.read()))[-1] == "Di Fox"


def test_without_tokens_the_ctag_and_etags_keep_reads_small(server):
    server.sync_tokens = False
    src = source(server)
    run(src.read())
    server.log.clear()
    assert len(run(src.read())) == 3
    assert server.requests("REPORT") == []                # same ctag: nothing asked
    server.put("c", fake.card("c", "Cy Roe", tel="555 0100"))
    server.log.clear()
    people = run(src.read())
    assert people[2].phones == ["555 0100"]
    multiget = [r for r in server.requests("REPORT") if b"multiget" in r["body"]][0]["body"].decode()
    assert "c.vcf" in multiget and "a.vcf" not in multiget and "b.vcf" not in multiget


def test_without_ctag_or_token_etags_alone_find_the_changes(server):
    server.sync_tokens = server.ctag = False
    src = source(server)
    run(src.read())
    server.remove(f"{fake.BOOK}b.vcf")
    server.log.clear()
    assert names(run(src.read())) == ["Ann Lee", "Cy Roe"]
    assert not [r for r in server.requests("REPORT") if b"multiget" in r["body"]]


def test_a_server_without_addressbook_query_is_listed_with_propfind(server):
    server.query_supported = False
    assert len(run(source(server).read())) == 3
    assert any(r["method"] == "PROPFIND" and r["depth"] == "1" and r["path"] == fake.BOOK for r in server.log)


def test_create_puts_a_new_card_that_may_not_overwrite(server):
    src = source(server)
    person = run(src.create("Eve Ito"))
    puts = server.requests("PUT")
    assert len(puts) == 1 and puts[0]["if_none_match"] == "*" and puts[0]["path"].startswith(fake.BOOK)
    assert person.uid.endswith(".vcf") and person.name == "Eve Ito"
    assert "Eve Ito" in names(run(src.read()))


def test_create_refuses_to_overwrite_what_is_there(server):
    server.fail["PUT"] = 412
    with pytest.raises(ContactsError) as exc:
        run(source(server).create("Eve Ito"))
    assert exc.value.kind == "conflict"


def test_add_phone_edits_one_line_and_must_match_the_version_read(server):
    src = source(server)
    [ann, *_] = run(src.read())
    server.log.clear()
    run(src.add_phone(ann, "+1 555 010 0150"))
    put = server.requests("PUT")[0]
    assert put["if_match"] == ann.etag
    stored = server.cards[f"{fake.BOOK}a.vcf"][1].decode()
    assert "TEL;TYPE=VOICE:+1 555 010 0150" in stored and "TEL;TYPE=CELL:+1 555 010 0101" in stored
    assert stored.count("BEGIN:VCARD") == 1
    assert run(src.read())[0].phones == ["+1 555 010 0101", "+1 555 010 0150"]


def test_a_card_that_changed_since_it_was_read_is_not_overwritten(server):
    src = source(server)
    [ann, *_] = run(src.read())
    server.put("a", fake.card("a", "Ann Lee", tel="+1 555 010 0101", extra="NOTE:changed elsewhere"))
    with pytest.raises(ContactsError) as exc:
        run(src.add_email(ann, "ann2@example.org"))
    assert exc.value.kind == "conflict" and not server.requests("PUT")
    # and when it changes between the check and the write the server's 412 is reported the same way
    [ann] = [p for p in run(src.read()) if p.name == "Ann Lee"]
    server.fail["PUT"] = 412
    with pytest.raises(ContactsError) as exc:
        run(src.add_email(ann, "ann2@example.org"))
    assert exc.value.kind == "conflict"


def test_adding_what_is_already_there_writes_nothing(server):
    src = source(server)
    [ann, *_] = run(src.read())
    server.log.clear()
    run(src.add_phone(ann, "(1) 555-010-0101"))
    run(src.add_email(ann, "ANN@example.org"))
    assert not server.requests("PUT")


def test_values_that_are_not_numbers_or_addresses_are_refused_before_any_request(server):
    src = source(server)
    [ann, *_] = run(src.read())
    server.log.clear()
    for call in (src.add_phone(ann, "call me"), src.add_email(ann, "no at sign")):
        with pytest.raises(ContactsError):
            run(call)
    assert server.log == []


# --- status codes -----------------------------------------------------------------------------

@pytest.mark.parametrize("status, kind", [(401, "signin_expired"), (403, "forbidden"), (429, "rate_limited"),
                                          (500, "unreachable"), (503, "unreachable")])
def test_each_status_becomes_a_short_sentence_of_our_own(server, status, kind):
    server.fail_always["PROPFIND"] = (status, {"Retry-After": "120"})
    with pytest.raises(ContactsError) as exc:
        run(source(server).read())
    assert exc.value.kind == kind and "<" not in str(exc.value) and len(str(exc.value)) < 90
    assert (exc.value.retry_after == 120) == (kind == "rate_limited")


def test_a_wrong_password_is_a_401_and_the_password_never_appears_in_the_error(server, monkeypatch):
    vault = fake.install_fake_secrets(monkeypatch)
    fake.connect(vault, password="wrong-password-xyz")
    with pytest.raises(ContactsError) as exc:
        run(source(server).read())
    assert exc.value.kind == "signin_expired" and "wrong-password-xyz" not in str(exc.value)


def test_a_missing_saved_password_is_reported_without_any_request(server, monkeypatch):
    fake.install_fake_secrets(monkeypatch)
    with pytest.raises(ContactsError) as exc:
        run(source(server).read())
    assert exc.value.kind == "signin_expired" and server.log == []


def test_a_locked_keyring_is_reported_with_its_own_words(server, monkeypatch):
    vault = fake.install_fake_secrets(monkeypatch)
    import service.linux.secrets as secrets

    async def locked(*a, **k):
        raise secrets.SecretsLocked("The password store is locked.")
    monkeypatch.setattr(secrets, "aget", locked)
    with pytest.raises(ContactsError) as exc:
        run(source(server).read())
    assert str(exc.value) == "The password store is locked." and exc.value.kind == "secret_store_locked"
    assert vault == {} and server.log == []


# --- where the password may go ----------------------------------------------------------------

def test_the_password_is_sent_to_the_connected_origin_only(server):
    run(source(server).read())
    assert server.log and all(r["host"] == "dav.example.org" and r["auth"] for r in server.log)


def test_a_well_known_redirect_to_another_origin_is_refused_before_anything_is_sent(server):
    server.wellknown_to = "https://evil.example.net/dav/"
    with pytest.raises(ContactsError) as exc:
        run(source(server, "https://dav.example.org/").read())
    assert exc.value.kind == "invalid"
    assert not [r for r in server.log if r["host"] != "dav.example.org"]


def test_a_downgrade_redirect_to_plain_http_is_refused(server):
    server.wellknown_to = "http://dav.example.org/dav/"
    with pytest.raises(ContactsError):
        run(source(server, "https://dav.example.org/").read())
    assert not [r for r in server.log if r["url"].startswith("http://")]


def test_a_principal_or_home_on_another_origin_is_refused(server):
    server.principal_href = "https://evil.example.net/principals/sam/"
    with pytest.raises(ContactsError):
        run(source(server).read())
    assert not [r for r in server.log if r["host"] != "dav.example.org"]
    server.principal_href, server.home_href = "/dav/principals/sam/", "https://evil.example.net/sam/"
    with pytest.raises(ContactsError):
        run(source(server).read())
    assert not [r for r in server.log if r["host"] != "dav.example.org"]


def test_a_card_href_on_another_origin_is_ignored_and_never_requested(server):
    server.extra_listing_hrefs = ["https://evil.example.net/steal.vcf", "//evil.example.net/x.vcf",
                                  "https://sam:pw@dav.example.org/with-userinfo.vcf"]
    people = run(source(server).read())
    assert len(people) == 3
    assert not [r for r in server.log if r["host"] != "dav.example.org" or "userinfo" in r["url"]]


def test_a_port_difference_is_another_origin(server):
    server.extra_listing_hrefs = ["https://dav.example.org:8443/x.vcf"]
    run(source(server).read())
    assert not [r for r in server.log if ":8443" in r["url"]]


def test_plain_http_is_refused_except_for_this_computer(server):
    src = carddav.CardDavSource("http://dav.example.org/dav/", "sam", transport=server.transport())
    with pytest.raises(ContactsError) as exc:
        run(src.read())
    assert "https" in str(exc.value) and server.log == []
    with pytest.raises(ContactsError):
        carddav.validate_url("http://dav.example.org/")
    for ok in ("https://dav.example.org/", "http://127.0.0.1:5232/", "http://localhost/dav/", "http://[::1]:5232/"):
        carddav.validate_url(ok)
    for bad in ("ftp://dav.example.org/", "https://user:pw@dav.example.org/", "https:///x", "not a url",
                "https://dav.example.org/?a=b"):
        with pytest.raises(ContactsError):
            carddav.validate_url(bad)


# --- hostile answers --------------------------------------------------------------------------

def test_xml_with_a_doctype_or_entity_is_refused_unparsed(server):
    for body in (b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><d:multistatus xmlns:d="DAV:">&a;</d:multistatus>',
                 b'<!doctype html><d:multistatus xmlns:d="DAV:"/>',
                 b'<d:multistatus xmlns:d="DAV:"><!ENTITY x "y"/></d:multistatus>',
                 "<d:multistatus xmlns:d='DAV:'/>".encode("utf-16")):
        server.raw_body["PROPFIND"] = body
        with pytest.raises(ContactsError) as exc:
            run(source(server).read())
        assert exc.value.kind == "invalid"


def test_a_malformed_answer_and_an_enormous_one_are_both_refused(server, monkeypatch):
    server.raw_body["PROPFIND"] = b"<d:multistatus"
    with pytest.raises(ContactsError) as exc:
        run(source(server).read())
    assert exc.value.kind == "invalid"
    server.raw_body["PROPFIND"] = b"<d:multistatus xmlns:d='DAV:'>" + b" " * 5000 + b"</d:multistatus>"
    monkeypatch.setattr(carddav, "MAX_BODY", 1000)
    with pytest.raises(ContactsError) as exc:
        run(source(server).read())
    assert exc.value.kind == "too_large"


def test_a_huge_hostile_card_is_cut_down_not_followed(server):
    server.put("big", fake.card("big", "Big Card", extra="NOTE:" + "x" * 3_000_000))
    server.put("evil", fake.card("evil", "Eve\\nBcc: x@example.org", tel="555 0100"))
    people = run(source(server).read())
    assert "Big Card" not in names(people)                 # over MAX_CARD: left out
    assert [p.name for p in people if p.name.startswith("Eve")] == ["Eve Bcc: x@example.org"]


def test_a_redirect_loop_stops(server):
    server.fail_always["PROPFIND"] = (302, {"Location": "/dav/"})
    with pytest.raises(ContactsError) as exc:
        run(source(server).read())
    assert exc.value.kind == "invalid"


def test_connection_errors_are_ours(monkeypatch):
    vault = fake.install_fake_secrets(monkeypatch)
    fake.connect(vault)

    def boom(request):
        raise httpx.ConnectError("secret detail 10.0.0.1")
    src = carddav.CardDavSource(URL, "sam", transport=httpx.MockTransport(boom))
    with pytest.raises(ContactsError) as exc:
        run(src.read())
    assert exc.value.kind == "unreachable" and "10.0.0.1" not in str(exc.value)


# --- a real listener and a real server --------------------------------------------------------

def test_over_a_real_loopback_socket(monkeypatch):
    vault = fake.install_fake_secrets(monkeypatch)
    fake.connect(vault, host="127.0.0.1")
    srv = fake.FakeCardDav()
    srv.put("a", fake.card("a", "Ann Lee", tel="+1 555 010 0101"))
    try:
        listener = fake.serve(srv)
        base = listener.__enter__()
    except OSError:
        pytest.skip("this sandbox does not allow a local listener")
    try:
        src = carddav.CardDavSource(base + "/dav/", "sam")
        assert names(run(src.read())) == ["Ann Lee"]
        run(src.add_phone(run(src.read())[0], "555 0188"))
        assert "555 0188" in srv.cards[f"{fake.BOOK}a.vcf"][1].decode()
    finally:
        listener.__exit__(None, None, None)


def test_the_same_flow_against_real_radicale(tmp_path, monkeypatch):
    radicale = pytest.importorskip("radicale")
    import threading
    from wsgiref.simple_server import WSGIRequestHandler, make_server
    vault = fake.install_fake_secrets(monkeypatch)
    fake.connect(vault, host="127.0.0.1")
    configuration = radicale.config.load()
    configuration.update({"storage": {"filesystem_folder": str(tmp_path / "col")}, "auth": {"type": "none"}}, "test")
    app = radicale.Application(configuration)
    try:
        server = make_server("127.0.0.1", 0, app, handler_class=type("Q", (WSGIRequestHandler,),
                                                                      {"log_message": lambda *a: None}))
    except OSError:
        pytest.skip("this sandbox does not allow a local listener")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{server.server_port}"
        mk = ('<?xml version="1.0"?><create xmlns="DAV:" xmlns:C="urn:ietf:params:xml:ns:carddav"><set><prop>'
              '<resourcetype><collection/><C:addressbook/></resourcetype></prop></set></create>')
        httpx.request("MKCOL", f"{base}/sam/book/", content=mk, auth=("sam", fake.PASSWORD))
        src = carddav.CardDavSource(f"{base}/sam/book/", "sam")
        person = run(src.create("Ann Lee"))
        run(src.add_phone(person, "+1 555 010 0101"))
        [read] = run(src.read())
        assert read.name == "Ann Lee" and read.phones == ["+1 555 010 0101"]
    finally:
        server.shutdown()
