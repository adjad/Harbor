"""The exact message an approved send puts on the wire (service/providers/mail/compose.py)."""
from __future__ import annotations

from email import message_from_bytes, policy

import pytest

from service.providers.mail import compose, parse
from service.providers.mail.base import READ, SEND, Account

ME = Account("robin@example.test", "imap", frozenset({READ, SEND}), name="Robin Wren", aliases=("rw@alias.test",))


def original(headers: str, body: bytes = b"Hello\r\n", **shape) -> tuple[dict, bytes]:
    raw = headers.strip().replace("\n", "\r\n").encode() + b"\r\n\r\n" + body
    return parse.gmail_shape(raw, id="7", ts=1_700_000_000, **shape), raw


BASIC = """From: Dana Holt <dana@example.org>
To: Robin <robin@example.test>, Lee <lee@example.org>
Cc: kim@example.org, rw@alias.test
Subject: Lunch
Message-ID: <a1@example.org>
References: <root@example.org> <mid@example.org>"""


def envelope(headers: str = BASIC, *, reply_all=False, message_id="<a1@example.org>", body="Sure", account=ME) -> dict:
    message, _raw = original(headers)
    return compose.reply_envelope(account, message, body, reply_all=reply_all, message_id=message_id)


def sent(outgoing):
    return message_from_bytes(compose.wire_bytes(outgoing), policy=policy.default)


# --- who a reply goes to ------------------------------------------------------------------

def test_reply_goes_to_the_sender_only():
    got = envelope()
    assert (got["to"], got["cc"], got["bcc"]) == (["dana@example.org"], [], [])
    assert (got["subject"], got["from"], got["account"], got["account_id"]) == (
        "Re: Lunch", "robin@example.test", "robin@example.test", "robin@example.test")


def test_reply_all_keeps_everyone_but_the_person():
    got = envelope(reply_all=True)
    assert got["to"] == ["dana@example.org"]
    assert got["cc"] == ["lee@example.org", "kim@example.org"]


def test_reply_to_header_wins_over_from():
    assert envelope(BASIC + "\nReply-To: desk@example.org")["to"] == ["desk@example.org"]


def test_an_alias_answers_as_itself():
    got = envelope("From: dana@example.org\nTo: rw@alias.test\nSubject: x\nMessage-ID: <a1@example.org>")
    assert got["from"] == "rw@alias.test"


def test_following_up_on_ones_own_mail_goes_to_the_same_people():
    got = envelope("From: robin@example.test\nTo: dana@example.org\nSubject: x\nMessage-ID: <a1@example.org>")
    assert got["to"] == ["dana@example.org"]


def test_a_display_name_never_becomes_a_recipient():
    got = envelope('From: "victim@example.com" <dana@example.org>\nTo: robin@example.test\n'
                   "Subject: x\nMessage-ID: <a1@example.org>")
    assert got["to"] == ["dana@example.org"]
    encoded = envelope("From: =?utf-8?q?evil=40example=2Ecom=2C?= <dana@example.org>\nSubject: x\n"
                       "Message-ID: <a1@example.org>")
    assert encoded["to"] == ["dana@example.org"]


def test_no_sender_is_refused():
    with pytest.raises(compose.ComposeError):
        envelope("From: undisclosed\nSubject: x\nMessage-ID: <a1@example.org>")


@pytest.mark.parametrize("asked", ["<a1@example.org>", "a1@example.org", " <A1@example.org> "])
def test_the_id_comes_back_as_it_was_asked_for(asked):
    assert envelope(message_id=asked)["message_id"] == asked


@pytest.mark.parametrize("asked", ["", "<other@example.org>"])
def test_another_message_is_refused(asked):
    with pytest.raises(compose.ComposeError):
        envelope(message_id=asked)


def test_too_many_people_is_refused():
    crowd = ", ".join(f"p{i}@example.org" for i in range(150))
    with pytest.raises(compose.ComposeError):
        envelope(f"From: dana@example.org\nTo: {crowd}\nSubject: x\nMessage-ID: <a1@example.org>", reply_all=True)


# --- the reply itself ---------------------------------------------------------------------

def test_reply_stays_in_its_conversation():
    message, _raw = original(BASIC, thread_id="t9")
    approved = envelope(body="Sure, 12:30.\n\nSee you")
    out = compose.reply(ME, approved, message)
    got = sent(out)
    assert got["In-Reply-To"] == "<a1@example.org>"
    assert got["References"].split() == ["<root@example.org>", "<mid@example.org>", "<a1@example.org>"]
    assert got.get_body(("plain",)).get_content().replace("\r\n", "\n").rstrip("\n") == "Sure, 12:30.\n\nSee you"
    assert (out.recipients, out.sender, out.thread_id, out.original_id) == (
        ("dana@example.org",), "robin@example.test", "t9", "7")


def test_long_reference_chains_keep_the_root_and_the_newest():
    chain = " ".join(f"<r{i}@example.org>" for i in range(200))
    message, _raw = original(f"From: d@example.org\nSubject: x\nMessage-ID: <a1@example.org>\nReferences: {chain}")
    got = sent(compose.reply(ME, {**envelope(), "to": ["d@example.org"]}, message))["References"].split()
    assert len(got) == 50 and got[0] == "<r0@example.org>" and got[-1] == "<a1@example.org>"


def test_hidden_recipients_are_refused():
    message, _raw = original(BASIC)
    with pytest.raises(compose.ComposeError):
        compose.reply(ME, {**envelope(), "bcc": ["x@example.org"]}, message)


def test_a_sender_that_is_not_the_persons_is_refused():
    with pytest.raises(compose.ComposeError):
        compose.new_mail(ME, to=["a@example.org"], cc=[], subject="x", body="y", sender="boss@example.org")


# --- new mail -----------------------------------------------------------------------------

def test_new_mail_carries_exactly_what_was_approved():
    body = 'Café <b>not bold</b> & "quotes"\n  indented\n.\nend'
    out = compose.new_mail(ME, to=["a@example.org"], cc=["b@example.org"], subject="Plan für Juni", body=body)
    got = sent(out)
    assert got.get_body(("plain",)).get_content().replace("\r\n", "\n").rstrip("\n") == body
    assert "&lt;b&gt;not bold&lt;/b&gt; &amp;" in got.get_body(("html",)).get_content()
    assert out.recipients == ("a@example.org", "b@example.org")
    assert str(got["From"]) == "Robin Wren <robin@example.test>" and got["Bcc"] is None
    data = compose.wire_bytes(out)
    assert data.isascii() and b"\n" not in data.replace(b"\r\n", b"")
    assert compose.same_as_approved(data, sender=ME.address, to=["a@example.org"], cc=["b@example.org"],
                                    subject="Plan für Juni")
    for change in ({"to": ["c@example.org"]}, {"cc": []}, {"subject": "Plan"}, {"sender": "rw@alias.test"}):
        wanted = {"sender": ME.address, "to": ["a@example.org"], "cc": ["b@example.org"], "subject": "Plan für Juni"}
        assert not compose.same_as_approved(data, **{**wanted, **change})


@pytest.mark.parametrize("subject", ["Hi\r\nBcc: x@example.com", "Hi\nX-Evil: 1", "Hi Bcc: x@example.com"])
def test_a_subject_cannot_add_a_header(subject):
    got = sent(compose.new_mail(ME, to=["a@example.org"], cc=[], subject=subject, body="x"))
    assert got["Bcc"] is None and got["X-Evil"] is None and str(got["Subject"]).startswith("Hi ")


def test_a_name_cannot_add_a_header():
    account = Account(ME.address, "imap", name='Robin"\r\nBcc: x@example.com\r\n\\')
    got = sent(compose.new_mail(account, to=["a@example.org"], cc=[], subject="x", body="x"))
    assert got["Bcc"] is None and got["From"].addresses[0].addr_spec == ME.address


@pytest.mark.parametrize("bad", ["", "nobody", "a@b@c", "a@example.org,b@example.org", "a b@example.org",
                                 "a@example.org\r\nRCPT TO:<x@example.com>", "<a@example.org>", "jörg@example.org"])
def test_bad_addresses_are_refused(bad):
    with pytest.raises(compose.ComposeError):
        compose.new_mail(ME, to=[bad], cc=[], subject="x", body="x")


def test_an_international_domain_is_sent_in_its_ascii_form():
    out = compose.new_mail(ME, to=["a@bücher.example"], cc=[], subject="x", body="x")
    assert out.recipients == ("a@xn--bcher-kva.example",)


@pytest.mark.parametrize("shown, wire", [("faß.example", "xn--fa-hia.example"), ("βόλος.example", "xn--nxasmm1c.example"),
                                         ("Bücher.Example", "xn--bcher-kva.example")])
def test_a_domain_is_never_turned_into_somebody_elses(shown, wire):
    """The 2003 rules send faß.example's mail to fass.example."""
    out = compose.new_mail(ME, to=[f"a@{shown}"], cc=[f"b@{shown}"], subject="x", body="x")
    assert out.recipients == (f"a@{wire}", f"b@{wire}")


@pytest.mark.parametrize("domain", ["ｅvil.example", "a。bücher.example", "bu\u0308cher.example", "a\u200db.example",
                                    "\u2100.example"])
def test_a_domain_that_would_change_is_refused(domain):
    with pytest.raises(compose.ComposeError):
        compose.new_mail(ME, to=[f"a@{domain}"], cc=[], subject="x", body="x")


def test_a_reply_keeps_the_domain_it_shows():
    got = envelope("From: dana@faß.example\nTo: robin@example.test\nSubject: x\nMessage-ID: <a1@example.org>")
    if got["to"] == ["dana@faß.example"]:
        assert [compose.wire_address(a) for a in got["to"]] == ["dana@xn--fa-hia.example"]
    else:
        pytest.fail(str(got["to"]))


def test_nobody_to_send_to_is_refused():
    with pytest.raises(compose.ComposeError):
        compose.new_mail(ME, to=[], cc=[], subject="x", body="x")


def test_an_email_that_is_too_large_is_refused(monkeypatch):
    monkeypatch.setattr(compose, "MAX_SEND_BYTES", 2000)
    out = compose.new_mail(ME, to=["a@example.org"], cc=[], subject="x", body="y" * 5000)
    with pytest.raises(compose.ComposeError):
        compose.wire_bytes(out)


# --- forwarding ---------------------------------------------------------------------------

MIXED = """From: Dana Holt <dana@example.org>
To: robin@example.test
Bcc: secret@example.org
Delivered-To: robin@example.test
Received: from inside.example.org
Subject: Contract
Date: Tue, 02 Jan 2024 10:00:00 +0000
Message-ID: <a1@example.org>
MIME-Version: 1.0
Content-Type: multipart/mixed; boundary="zz" """
PARTS = (b'--zz\r\nContent-Type: text/plain; charset="utf-8"\r\nContent-Transfer-Encoding: 8bit\r\n\r\n'
         + "Grüße\r\n".encode() + b'--zz\r\nContent-Type: application/pdf; name="c.pdf"\r\n'
         b'Content-Disposition: attachment; filename="c.pdf"\r\nContent-Transfer-Encoding: base64\r\n\r\n'
         b'JVBERi0xLjQK\r\n--zz--\r\n')


def forwarded(headers=MIXED, body=PARTS, note="See below"):
    message, raw = original(headers, body)
    out = compose.forward(ME, message, raw, to=["pat@example.org"], note=note)
    return out, message_from_bytes(compose.wire_bytes(out), policy=policy.default)


def test_a_forward_keeps_the_text_and_the_attachment():
    out, got = forwarded()
    assert out.recipients == ("pat@example.org",) and str(got["Subject"]) == "Fwd: Contract"
    parts = [p for p in got.walk() if not p.is_multipart()]
    assert parts[0].get_content().startswith("See below")
    assert "From: Dana Holt <dana@example.org>" in parts[0].get_content()
    assert parts[1].get_payload(decode=True).decode("utf-8").startswith("Grüße")
    assert parts[2].get_filename() == "c.pdf" and parts[2].get_payload(decode=True) == b"%PDF-1.4\n"


def test_a_forward_leaves_routing_and_hidden_recipients_behind():
    out, got = forwarded()
    data = compose.wire_bytes(out)
    assert data.isascii()                       # the original's 8-bit text was re-encoded
    assert b"secret@example.org" not in data and b"inside.example.org" not in data
    assert got["Bcc"] is None


def test_a_forward_of_a_plain_html_message():
    _out, got = forwarded("From: d@example.org\nSubject: Fwd: x\nMessage-ID: <a1@example.org>\n"
                          "Content-Type: text/html; charset=utf-8", b"<p>Hi</p>\r\n", note="")
    assert str(got["Subject"]) == "Fwd: x"
    assert [p.get_content_type() for p in got.iter_parts()] == ["text/plain", "text/html"]


def test_a_forward_whose_parts_are_broken_still_has_one_recipient():
    out, got = forwarded('From: d@example.org\nSubject: x\nMessage-ID: <a1@example.org>\n'
                         'Content-Type: multipart/mixed; boundary="never"', b"no boundary here\r\nBcc: x@example.com\r\n")
    assert out.recipients == ("pat@example.org",) and got["Bcc"] is None
