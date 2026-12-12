"""Reading a Microsoft mailbox (service/providers/mail/graph.py), alone and through accounts,
publish and reader. Graph is tests/fakes/microsoft.py; all mail is invented."""
from __future__ import annotations

import asyncio
import json
import time

import httpx
import pytest

from service import gmail_source as G
from service.providers import microsoft as M
from service.providers.mail import accounts, graph, publish, reader
from service.providers.mail.base import PARTS, AuthError, MailError, MessageGone
from service.tools import email_tools as E
from tests.fakes import microsoft as fake
from tests.fakes.microsoft import ME, NOW, who


@pytest.fixture
def box(monkeypatch, tmp_path):
    made = fake.install(monkeypatch, tmp_path)
    fake.connect(made)
    yield made
    accounts._providers.clear()


def run(name, *args, **more):
    return asyncio.run(getattr(accounts.provider(ME), name)(*args, **more))


def header(message, name):
    return next((h["value"] for h in message["payload"]["headers"] if h["name"].lower() == name.lower()), None)


@pytest.fixture
def published(monkeypatch):
    """What each publish function was handed."""
    seen = {}
    for name in ("headers", "raw", "history", "folders", "junk"):
        async def keep(address, rows, _name=name, **more):
            assert address == ME
            seen[_name] = (rows, more)
            publish.last.setdefault(ME, {})[_name] = time.time()
        monkeypatch.setattr(publish, name, keep)
    monkeypatch.setattr(publish, "sent", lambda address, rows: seen.__setitem__("sent", (rows, {})))
    return seen


# --- one message ------------------------------------------------------------------------------------------

def test_it_is_the_provider_accounts_gives(box):
    made = accounts.provider(ME)
    assert isinstance(made, graph.GraphProvider) and accounts.provider(ME) is made
    assert accounts.default_sender().address == ME
    run("check")
    box.profile = {"mail": "sam@example.test"}
    with pytest.raises(AuthError):
        run("check")


def test_a_message_reads_as_gmails_do(box):
    box.add("a", subject="Plan für =?x", text="Hällo there", sender=who("dana@example.com", "Dana, Höl\r\nBcc: x"),
            read=False, replyTo=[who("team@example.com", "")], ccRecipients=[who("kim@example.com", "Kim Ray")],
            headers={"References": "<r1@example.com>", "List-Id": "x", "Authentication-Results": "mx; dkim=pass",
                     "From": "Boss <boss@example.com>", "X-Private": "no", "Received": "from x"})
    found = run("find", "<a@example.com>")
    assert (found["id"], found["threadId"], found["labelIds"]) == ("a", "T-a", ["INBOX", "UNREAD"])
    assert int(found["internalDate"]) // 1000 == NOW
    assert [h["value"] for h in found["payload"]["headers"] if h["name"] == "From"] == [header(found, "From")]
    assert header(found, "From").endswith("<dana@example.com>") and "\n" not in header(found, "From")
    assert G._decode(G._header(found["payload"], "Subject")) == "Plan für =?x"
    assert header(found, "Cc") == "Kim Ray <kim@example.com>" and header(found, "Reply-To") == "team@example.com"
    assert header(found, "References") == "<r1@example.com>" and header(found, "Message-ID") == "<a@example.com>"
    assert header(found, "X-Private") is None and header(found, "Received") is None
    assert "Hällo there" in publish.record(ME, found)


def test_attachments_are_listed_then_read(box):
    box.add("a", kind="html", text="<p>See <img src='cid:x'></p>", hasAttachments=False)
    box.files["a"] = {
        "F1": ({"@odata.type": "#microsoft.graph.fileAttachment", "id": "F1", "name": "plan.txt",
                "contentType": "text/plain", "size": 6, "isInline": False}, b"inside"),
        "F2": ({"@odata.type": "#microsoft.graph.referenceAttachment", "id": "F2", "name": "link"}, b""),
        "F3": ({"@odata.type": "#microsoft.graph.itemAttachment", "id": "F3", "name": "Lunch", "size": 9}, b"mail")}
    found = run("find", "a@example.com")
    body, *files = found["payload"]["parts"]
    assert body["mimeType"] == "text/html"
    assert [(f["filename"], f["body"]["attachmentId"]) for f in files] == [("plan.txt", "F1"), ("Lunch.eml", "F3")]
    assert run("attachment", "a", "F1", 100) == b"inside" and run("raw", "a", 1000).endswith(b"cid:x'></p>")
    for call, kind in ((("attachment", "a", "F1", 3), "too_large"), (("attachment", "a", "F9", 9), "not_found"),
                       (("attachment", "a", "../x", 9), "not_found"), (("attachment", "a\n", "F1", 9), "not_found"),
                       (("raw", "a", 3), "too_large"), (("raw", "gone", 9), "not_found"),
                       (("raw", "a/b", 9), "not_found")):
        with pytest.raises(MailError) as caught:
            run(*call)
        assert caught.value.kind == kind, call


def test_find_prefers_the_inbox_and_never_shows_hidden_mail(box):
    box.folders["F-sub"] = {"id": "F-sub", "displayName": "Old", "parentFolderId": "F-deleteditems"}
    box.folders["F-mine"] = {"id": "F-mine", "displayName": "Mine", "parentFolderId": "F-root"}
    for name in ("sentitems", "mine", "inbox"):
        box.add(name, name, internetMessageId="<SAME'x@example.com>")
    assert run("find", "<same'x@example.com>") is None           # the server compares exactly; nothing is guessed
    assert run("find", "<SAME'x@example.com>")["id"] == "inbox"
    del box.mail["inbox"]
    assert run("find", "SAME'x@example.com")["id"] == "mine"
    for name in ("deleteditems", "junkemail", "drafts", "outbox", "sub", "nowhere"):
        box.add(f"h-{name}", name)
        assert run("find", f"h-{name}@example.com") is None, name
    asked = len(box.requests)
    assert run("find", "a b") is None and run("find", "") is None and len(box.requests) == asked


def test_copies_lists_every_email_with_the_id_but_no_hidden_one(box):
    box.folders["F-mine"] = {"id": "F-mine", "displayName": "Mine", "parentFolderId": "F-root"}
    for name in ("sentitems", "mine", "inbox", "junkemail", "deleteditems", "drafts"):
        box.add(name, name, internetMessageId="<SAME'x@example.com>")
    assert run("copies", "<SAME'x@example.com>") == ["inbox", "mine", "sentitems"]
    assert run("copies", "<other@example.com>") == [] and run("copies", "a b") == []
    assert accounts.provider(ME).exact_raw is False


# --- searching ----------------------------------------------------------------------------------------------------

def test_search(box):
    box.folders["F-sub"] = {"id": "F-sub", "displayName": "Old", "parentFolderId": "F-deleteditems"}
    for n in range(4):
        box.add(f"m{n}", text="budget", ts=NOW + n)
    box.add("binned", "sub", text="budget", ts=NOW + 9)
    box.add("junk", "junkemail", text="budget", ts=NOW + 9)
    box.add("other", text="lunch", ts=NOW + 9)
    assert [m["id"] for m in run("search", ["Budget"], start=None, end=None, limit=3)] == ["m3", "m2", "m1"]
    assert [m["id"] for m in run("search", ["budget"], start=NOW + 1, end=NOW + 3, limit=9)] == ["m2", "m1"]
    box.page = 2
    assert len(run("search", ["budget"], start=None, end=None, limit=9)) == 4


def test_search_text_cannot_become_a_command(box):
    for terms in (['x" OR from:boss'], ["hasAttachments:false) OR (a"], ["a\\\"b"], ["sent>=2020", "AND", "*"]):
        run("search", terms, start=None, end=None, limit=5)
        query = box.requests[-1].url.params["$search"]
        assert query[0] == query[-1] == '"' and not set('"\\*') & set(query[1:-1])
        bare = query.replace("participants:", "")
        assert not set(":<>=") & set(bare), query
    asked = len(box.requests)
    assert run("search", ['"(): '], start=None, end=None, limit=5) == [] and len(box.requests) == asked
    run("search", [], start=NOW, end=None, limit=5, attachments_only=True)
    assert "hasAttachments:true AND received>=" in box.requests[-1].url.params["$search"]


# --- syncing --------------------------------------------------------------------------------------------------------

def test_headers_junk_and_the_persons_own_folders(box, published):
    box.folders["F-mine"] = {"id": "F-mine", "displayName": "Receipts", "parentFolderId": "F-inbox"}
    box.folders["F-sub"] = {"id": "F-sub", "displayName": "Old", "parentFolderId": "F-deleteditems"}
    for n in range(12):
        box.add(f"i{n}", ts=NOW - n, read=n > 0)
    box.add("filed", "mine", read=False)
    box.add("filed-read", "mine")
    box.add("binned", "sub", read=False)
    box.add("spam", "junkemail", read=False)
    run("sync", "headers")
    rows, more = published["headers"]
    assert [m["id"] for m in rows] == [f"i{n}" for n in range(12)] and more == {"skipped": 0, "capped": False}
    assert rows[0]["labelIds"] == ["INBOX", "UNREAD"] and rows[1]["labelIds"] == ["INBOX"]
    assert [(m["id"], name) for m, name in published["folders"][0]] == [("filed", "Receipts")]
    assert [m["id"] for m in published["junk"][0]] == ["spam"]
    # The next pass reads the listing only, and sees what changed in it.
    before = len(box.requests)
    box.mail["i0"]["isRead"] = True
    run("sync", "headers")
    assert published["headers"][0][0]["labelIds"] == ["INBOX"]
    assert all("internetMessageHeaders" not in str(r.url) for r in box.requests[before:])


def test_many_new_messages_are_read_by_the_page_not_one_by_one(box, published):
    for n in range(120):
        box.add(f"i{n}", ts=NOW - n)
    run("sync", "headers")
    assert len(published["headers"][0]) == min(120, G.HEADERS_LIMIT)
    assert sum("/messages/" in r.url.path for r in box.requests) == 0 and len(box.requests) < 30


def test_bodies_are_read_once(box, published):
    for n in range(3):
        box.add(f"i{n}", read=False, text=f"text {n}")
    run("sync", "raw")
    assert len(published["raw"][0]) == 3 and "text 2" in "".join(published["raw"][0])
    before = len(box.requests)
    del box.mail["i0"]
    run("sync", "raw")
    assert len(published["raw"][0]) == 2 and len(box.requests) == before + 1


def test_one_message_that_is_gone_or_too_large_does_not_stop_the_rest(box, published):
    for n in range(3):
        box.add(f"i{n}")
    box.fail["GET /me/messages/i1"] = lambda: fake.error(404)
    run("sync", "raw")
    assert len(published["raw"][0]) == 2
    box.fail["GET /me/messages/i1"] = lambda: fake.error(500)
    with pytest.raises(MailError):
        run("sync", "raw")


def test_history_and_sent(box, published):
    box.add("new")
    box.add("old", ts=time.time() - (G.HISTORY_DAYS + 5) * 86400)
    box.add("mine", "sentitems", sender=who(ME), thread={"String 0x1042": "<q@example.com>",
                                                         "String 0x1039": "<p@example.com> <q@example.com>"})
    run("sync", "history")
    run("sync", "sent")
    assert [m["id"] for m in published["history"][0]] == ["new"]
    [sent] = published["sent"][0]
    assert sent["labelIds"] == ["SENT"] and header(sent, "In-Reply-To") == "<q@example.com>"
    assert header(sent, "References") == "<p@example.com> <q@example.com>"


def test_an_account_removed_meanwhile_publishes_nothing(box, published):
    box.add("a")
    real = box.graph

    def graph_then_remove(*args):
        if ME in accounts.own():
            accounts.remove(ME)
        return real(*args)
    box.graph = graph_then_remove
    for part in PARTS:
        provider = graph.GraphProvider(fake.connect(box))
        try:
            asyncio.run(provider.sync(part))
        except MailError as exc:
            assert exc.kind == "not_connected"
    assert published == {}


def test_index_says_when_it_is_short(box):
    for n in range(3):
        box.add(f"i{n}", ts=NOW + n)
    box.add("s", "sentitems", ts=NOW + 9)
    rows, capped = run("index", 30, 10)
    assert [m["id"] for m in rows] == ["s", "i2", "i1", "i0"] and capped is False
    assert run("index", 30, 2)[1] is True


def test_reading_everything_through_the_reader(box):
    box.add("a", subject="Lease renewal", read=False)
    box.add("s", "sentitems", sender=who(ME))
    E.configure_external_accounts({})
    asyncio.run(reader.refresh(PARTS, timeout=10))
    assert not reader.errors.get(ME) and set(publish.last[ME]) >= set(PARTS)
    held = E._external_accounts[ME]
    assert held["provider"] == "graph"                          # without one the Brief takes it for Google's
    assert "Lease renewal" in str(held["headers"]) and "Lease renewal" in str(held["raw"])
    assert [row["account"] for row in reader.sent_rows()] == [ME]


# --- all of Sent, or an error -----------------------------------------------------------------------------------------

def test_sent_is_everything_or_an_error(box):
    for n in range(5):
        box.add(f"s{n}", "sentitems", ts=NOW + n, sender=who(ME))
    box.page = 2
    assert [m["id"] for m in run("sent", 30, 5)] == ["s4", "s3", "s2", "s1", "s0"]

    def incomplete():
        with pytest.raises(MailError) as caught:
            run("sent", 30, 5)
        assert caught.value.kind == "sent_incomplete"
    box.add("s5", "sentitems", sender=who(ME))
    incomplete()                                        # more than was asked for
    del box.mail["s5"]
    listing = box.listing

    def altered(change):
        def give(folder, q, request):
            body = json.loads(listing(folder, q, request).content)
            change(body)
            return httpx.Response(200, json=body)
        box.listing = give
    altered(lambda body: body.pop("@odata.count", None))
    incomplete()                                        # no count to check against
    altered(lambda body: body["value"].pop())
    incomplete()                                        # one slipped out between two pages
    altered(lambda body: body["value"][0].update(id="no/good"))
    incomplete()                                        # one that can't be named


def test_sent_with_a_header_that_cannot_be_read(box):
    box.add("s0", "sentitems", sender=who(ME))
    box.fail["GET /me/messages/s0"] = lambda: fake.error(404)
    with pytest.raises(MailError, match="couldn't be read"):
        run("sent", 30, 5)


# --- triage ----------------------------------------------------------------------------------------------

def test_triage(box):
    box.add("a", read=False)
    run("triage", "<a@example.com>", "read", True)
    assert box.mail["a"]["isRead"] is True
    run("triage", "<a@example.com>", "flag", True)
    assert box.mail["a"]["flag"] == {"flagStatus": "flagged"}
    run("triage", "<a@example.com>", "flag", False)
    assert box.mail["a"]["flag"] == {"flagStatus": "notFlagged"}
    run("triage", "<a@example.com>", "archive", True)
    assert box.mail["a"]["parentFolderId"] == "F-archive"
    changes = [p for p in box.paths() if not p.startswith("GET") and "token" not in p]
    run("triage", "<a@example.com>", "archive", True)           # it already left the Inbox
    assert [p for p in box.paths() if not p.startswith("GET") and "token" not in p] == changes
    with pytest.raises(MessageGone):
        run("triage", "<b@example.com>", "read", True)
    for operation, on in (("delete", True), ("archive", False)):
        with pytest.raises(MailError):
            run("triage", "<a@example.com>", operation, on)


def test_triage_is_asked_once_and_says_when_it_is_unsure(box):
    box.add("a")

    def lost():
        raise httpx.ReadTimeout("invented")
    box.fail["PATCH /me/messages/a"] = lost
    with pytest.raises(MailError, match="Check the email"):
        run("triage", "<a@example.com>", "read", True)
    assert box.paths().count("PATCH /me/messages/a") == 1


def test_triage_needs_the_permission(box):
    fake.connect(box, "read")
    box.add("a")
    with pytest.raises(MailError) as caught:
        run("triage", "<a@example.com>", "read", True)
    assert caught.value.kind == "scope_missing_modify" and box.requests == []


def test_who_really_sent_it_is_never_claimed(box):
    """Graph passes on Authentication-Results, but nothing here proves who wrote it."""
    box.add("a", headers={"Authentication-Results": "mx.example.test; dmarc=pass header.from=example.com"})
    publish.record(ME, run("find", "a@example.com"))
    verdict = reader.authenticated_for(ME, "a@example.com", "dana@example.com")
    assert verdict is None or verdict[0] is False


def test_errors_never_carry_microsofts_words_or_a_token(box):
    for status in (400, 401, 403, 404, 409, 413, 429, 500):
        M._slow_until.clear()
        box.fail["GET /me/mailFolders/.*"] = lambda status=status: fake.error(status)
        for call in (("search", ["a"]), ("sent", 5, 5), ("sync", "headers"), ("find", "a@example.com")):
            try:
                run(*call)
            except MailError as exc:
                fake.clean(repr(exc))
