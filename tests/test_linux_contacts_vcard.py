"""vCard reading and writing, and Harbor's own card store (service/providers/contacts/{vcard,store}.py)."""
from __future__ import annotations

import asyncio
import os
import stat
import time

import pytest

from service import paths
from service.providers.contacts import store, vcard
from service.providers.contacts.base import ContactsError, clean_text, normalize_handle


def read(text: str | bytes, **kw):
    return vcard.parse(text.encode() if isinstance(text, str) else text, **kw)


def card(*lines: str, eol: str = "\r\n") -> str:
    return eol.join(["BEGIN:VCARD", *lines, "END:VCARD"]) + eol


# --- reading --------------------------------------------------------------------------------

def test_version_21_quoted_printable_charset_and_bare_types():
    data = card("VERSION:2.1", "N;CHARSET=UTF-8;ENCODING=QUOTED-PRINTABLE:L=C3=A9e;S=C3=A1m",
                "TEL;CELL;PREF:+1 555 010 0100", "EMAIL;INTERNET:sam@example.org",
                "NOTE;ENCODING=QUOTED-PRINTABLE:first line=0D=0A=\r\nsecond")
    [p] = read(data)
    assert (p.given, p.family, p.name) == ("Sám", "Lée", "Sám Lée")
    assert p.phones == ["+1 555 010 0100"] and p.emails == ["sam@example.org"]


def test_quoted_printable_in_latin1_charset():
    [p] = read(card("VERSION:2.1", "FN;CHARSET=ISO-8859-1;ENCODING=QUOTED-PRINTABLE:Ren=E9 Dupont", "TEL:555 0100"))
    assert p.name == "René Dupont"


def test_a_file_that_is_not_utf8_falls_back_to_latin1():
    [p] = read(card("VERSION:3.0", "FN:Ren\xe9 Dupont").encode("latin-1"))
    assert p.name == "René Dupont"


def test_version_30_folding_groups_escapes_and_type_forms():
    data = ("BEGIN:VCARD\r\nVERSION:3.0\r\nitem1.TEL;TYPE=CELL,VOICE;TYPE=pref:+44 20 7946 0958\r\n"
            "FN:Dana\\, the \\\"Great\\\"\r\nN:Reyes\\; Jr;Dana;Q;;\r\nNICKNAME:Dee,D\r\nORG:Acme\\, Inc;Sales\r\n"
            "EMAIL;TYPE=\"home,internet\":Dana@Example.org\r\n"
            "NOTE:a very\r\n long folded\r\n\t note\r\nEND:VCARD\r\n")
    [p] = read(data)
    assert p.family == "Reyes; Jr" and p.given == "Dana" and p.middle == "Q"
    assert p.nicknames == ["Dee", "D"] and p.organization == "Acme, Inc"
    assert p.phones == ["+44 20 7946 0958"] and p.emails == ["Dana@Example.org"]


def test_version_40_tel_uri_and_mailto():
    [p] = read(card("VERSION:4.0", "FN:Sam Lee", "TEL;VALUE=uri;TYPE=\"voice,cell\":tel:+1-555-010-0100;ext=22",
                    "EMAIL:mailto:sam@example.org?subject=hi", "KIND:individual"))
    assert p.phones == ["+1-555-010-0100"] and p.emails == ["sam@example.org"]


@pytest.mark.parametrize("value, expected", [
    ("1990-05-17", "05-17"), ("19900517", "05-17"), ("--0517", "05-17"), ("--05-17", "05-17"),
    ("1604-05-17", "05-17"), ("1990-05-17T00:00:00Z", "05-17"), ("0229", "02-29"), ("1990-02-30", ""),
    ("1990-13-01", ""), ("May 17", ""), ("1990-05", ""), ("", "")])
def test_birthday_with_and_without_a_year(value, expected):
    [p] = read(card("VERSION:3.0", "FN:Sam Lee", f"BDAY:{value}"))
    assert p.birthday == expected


def test_related_names_from_every_form():
    data = card("VERSION:3.0", "FN:Sam Lee",
                "RELATED;TYPE=spouse;VALUE=text:Anna Lee",
                "RELATED;TYPE=friend:urn:uuid:11111111-1111-1111-1111-111111111111",
                "item1.X-ABRELATEDNAMES:Mia Lee", "item1.X-ABLabel:_$!<Mother>!$_",
                "X-ABRELATEDNAMES:Pat", "X-SPOUSE:Jo Lee")
    [p] = read(data)
    assert p.relations == ["Spouse: Anna Lee", "Mother: Mia Lee", "Pat", "Spouse: Jo Lee"]


def test_name_falls_back_to_full_name_then_nickname_then_organization():
    people = read(card("VERSION:3.0", "FN:Just FN", "TEL:555 0100") + card("VERSION:3.0", "N:;;;;", "NICKNAME:Moe", "TEL:555 0101")
                  + card("VERSION:3.0", "ORG:Sprouts", "TEL:555 0102"))
    assert [p.name for p in people] == ["Just FN", "Moe", "Sprouts"]


def test_groups_and_cards_without_anything_usable_are_left_out():
    people = read(card("VERSION:4.0", "KIND:group", "FN:Family", "MEMBER:urn:uuid:x") + card("VERSION:3.0", "NOTE:empty")
                  + card("VERSION:3.0", "X-ADDRESSBOOKSERVER-KIND:group", "FN:Apple group"))
    assert people == []


def test_several_cards_in_one_file_and_junk_outside_them():
    data = "garbage\r\n" + card("VERSION:3.0", "FN:A One", "TEL:555 0100") + "more garbage\r\n" + card(
        "VERSION:3.0", "FN:B Two", "TEL:555 0101")
    assert [p.name for p in read(data)] == ["A One", "B Two"]


def test_nested_begin_restarts_instead_of_merging_cards():
    data = "BEGIN:VCARD\r\nFN:Outer\r\nBEGIN:VCARD\r\nFN:Inner\r\nTEL:555 0100\r\nEND:VCARD\r\n"
    assert [p.name for p in read(data)] == ["Inner"]


# --- hostile cards ---------------------------------------------------------------------------

def test_a_name_cannot_carry_a_second_line_or_a_header():
    names = [
        "FN:Sam\\nBcc: evil@example.org",
        "FN;ENCODING=QUOTED-PRINTABLE:Sam=0D=0ABcc=3A evil@example.org",
        "FN:Sam Bcc: evil@example.org",
        "FN:Sam\x00\x1b[31mBcc: evil@example.org",
    ]
    for line in names:
        [p] = read(card("VERSION:3.0", line, "TEL:555 0100"))
        assert not any(c in p.name for c in "\r\n\x00\x1b "), repr(p.name)
        assert p.name.startswith("Sam ")


def test_a_huge_line_is_skipped_and_the_rest_of_the_card_survives():
    data = card("VERSION:3.0", "FN:Sam Lee", "NOTE:" + "x" * 200_000, "TEL:555 0100")
    [p] = read(data)
    assert p.name == "Sam Lee" and p.phones == ["555 0100"]


def test_deep_folding_is_bounded_in_time_and_size():
    folded = "NOTE:" + "\r\n x" * 300_000
    started = time.monotonic()
    [p] = read("BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Sam Lee\r\n" + folded + "\r\nTEL:555 0100\r\nEND:VCARD\r\n")
    assert time.monotonic() - started < 5
    assert p.name == "Sam Lee" and p.phones == ["555 0100"]


def test_a_binary_photo_is_not_read_and_can_be_stripped():
    photo = "PHOTO;ENCODING=b;TYPE=JPEG:" + "/9j/4AAQSkZJRg" * 20000
    folded = "\r\n ".join(photo[i:i + 70] for i in range(0, len(photo), 70))
    data = card("VERSION:3.0", "FN:Sam Lee", folded, "TEL:555 0100")
    [p] = read(data)
    assert p.name == "Sam Lee"
    cards, skipped = vcard.split_cards(data.encode())
    assert skipped == 0 and len(cards) == 1 and b"PHOTO" not in cards[0] and len(cards[0]) < 1000


def test_too_many_properties_and_cards_are_cut_off():
    many = card("VERSION:3.0", "FN:Sam Lee", *[f"X-K{i}:v" for i in range(2000)], "TEL:555 0100")
    assert read(many)[0].phones == []                      # the TEL was past the property limit
    big = "".join(card("VERSION:3.0", f"FN:P{i}", "TEL:555 0100") for i in range(vcard.MAX_CARDS + 50))
    assert len(read(big)) == vcard.MAX_CARDS


def test_odd_charset_and_encoding_never_raise():
    data = card("VERSION:2.1", "FN;ENCODING=QUOTED-PRINTABLE;CHARSET=no-such-charset:Sam =FF", "TEL;ENCODING=BASE64:AAAA",
                "EMAIL;CHARSET=base64:sam@example.org", "BDAY;ENCODING=b:AAAA", "TEL:555 0100")
    [p] = read(data)
    assert p.name and p.phones == ["555 0100"]


def test_garbage_bytes_do_not_raise():
    assert read(os.urandom(5000)) == []
    assert read(b"BEGIN:VCARD\r\n" + os.urandom(5000)) == []


def test_lines_with_other_separators_are_not_line_breaks():
    # str.splitlines would split on U+2028, VT, FF and NEL; a vCard line ends only at CR or LF
    [p] = read(card("VERSION:3.0", "FN:Sam\x0bLee\x0c\x85Jr", "TEL:555 0100"))
    assert p.name == "Sam Lee Jr"


# --- writing ---------------------------------------------------------------------------------

def test_new_card_round_trips_and_escapes():
    raw = vcard.new_card("u-1", "Sam", "Lee, Jr; the \\ third")
    assert raw.endswith(b"END:VCARD\r\n") and b"VERSION:3.0" in raw
    [p] = read(raw)
    assert p.given == "Sam" and p.family == "Lee, Jr; the \\ third"


def test_new_card_cannot_be_given_extra_lines():
    raw = vcard.new_card("u-1", "Sam\r\nEND:VCARD\r\nBEGIN:VCARD\r\nFN:Evil", "Lee", phone="555 0100\r\nTEL:666",
                         email="a@example.org")
    lines = raw.split(b"\r\n")
    assert lines.count(b"BEGIN:VCARD") == 1 and lines.count(b"END:VCARD") == 1 and not any(
        line.startswith((b"FN:Evil", b"TEL:666")) for line in lines)
    assert [p.name for p in read(raw)] == ["Sam END:VCARD BEGIN:VCARD FN:Evil Lee"]


def test_long_values_fold_without_splitting_a_character():
    name = "é" * 200
    raw = vcard.new_card("u", name, "")
    assert max(len(line) for line in raw.split(b"\r\n")) <= 75
    assert read(raw)[0].given == name[:100]


def test_adding_a_property_changes_nothing_else_byte_for_byte():
    original = (b"BEGIN:VCARD\nVERSION:3.0\nPRODID:-//Someone Else//EN\nFN:Sam Lee\nN:Lee;Sam;;;\n"
                b"X-CUSTOM;FOO=bar:value with = and \\n escapes\nPHOTO;ENCODING=b;TYPE=JPEG:/9j/4AAQ\n SkZJRg==\n\t more\n"
                b"item1.URL:https://example.org\nitem1.X-ABLabel:_$!<HomePage>!$_\nNOTE:weird \xff\xfe bytes\n"
                b"END:VCARD\n")
    edited = vcard.add_property(original, "TEL", "+1 555 010 0100")
    at = original.index(b"END:VCARD")
    assert edited[:at] == original[:at] and edited[at + len(b"TEL;TYPE=VOICE:+1 555 010 0100\n"):] == original[at:]
    assert b"TEL;TYPE=VOICE:+1 555 010 0100\nEND:VCARD\n" in edited
    twice = vcard.add_property(edited, "EMAIL", "sam@example.org")
    assert twice.startswith(edited[:edited.index(b"END:VCARD")]) and twice.endswith(b"END:VCARD\n")


def test_adding_keeps_crlf_and_the_version_21_form():
    crlf = vcard.add_property(b"BEGIN:VCARD\r\nVERSION:2.1\r\nFN:Sam\r\nEND:VCARD\r\n", "TEL", "555 0100")
    assert crlf == b"BEGIN:VCARD\r\nVERSION:2.1\r\nFN:Sam\r\nTEL:555 0100\r\nEND:VCARD\r\n"
    v4 = vcard.add_property(b"BEGIN:VCARD\r\nVERSION:4.0\r\nFN:Sam\r\nEND:VCARD", "EMAIL", "a@example.org")
    assert b"EMAIL;TYPE=INTERNET:a@example.org\r\nEND:VCARD" in v4


def test_adding_refuses_a_card_without_an_end_and_values_that_inject():
    with pytest.raises(ContactsError) as exc:
        vcard.add_property(b"BEGIN:VCARD\r\nFN:Sam\r\n", "TEL", "555 0100")
    assert exc.value.kind == "invalid"
    with pytest.raises(ContactsError):
        vcard.add_property(b"BEGIN:VCARD\r\nEND:VCARD\r\n", "NOTE", "x")
    out = vcard.add_property(b"BEGIN:VCARD\r\nFN:Sam\r\nEND:VCARD\r\n", "TEL", "555\r\nEND:VCARD\r\nBEGIN:VCARD")
    assert out.split(b"\r\n").count(b"END:VCARD") == 1 and out.count(b"\r\n") == 4


def test_a_file_with_an_end_line_inside_a_folded_value_is_not_cut_there():
    card_bytes = b"BEGIN:VCARD\r\nFN:Sam\r\nNOTE:one\r\n END:VCARD\r\nEND:VCARD\r\n"
    out = vcard.add_property(card_bytes, "TEL", "555 0100")
    assert out == b"BEGIN:VCARD\r\nFN:Sam\r\nNOTE:one\r\n END:VCARD\r\nTEL;TYPE=VOICE:555 0100\r\nEND:VCARD\r\n"


def test_normalize_handle_matches_the_mac_rule():
    from service.tools import imessage_tools
    for handle in ["+1 (555) 010-0142", "555-010-0142", "+44 20 7946 0958", "0044 20 7946 0958", "Sam@Example.ORG",
                   " 555.010.0142 ", "ext", ""]:
        assert normalize_handle(handle) == imessage_tools._norm_handle(handle)


def test_clean_text_replaces_every_control_character():
    assert clean_text("a\r\nb\tc\x00d e") == "a b c d e"


# --- Harbor's own store ----------------------------------------------------------------------

@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "MOE_DIR", tmp_path / "moe")
    return tmp_path / "moe" / "contacts"


def run(coro):
    return asyncio.run(coro)


def test_create_writes_a_private_card_named_by_a_random_id(home):
    source = store.StoreSource()
    person = run(source.create("Sam Lee\r\nBcc: x"))
    files = list(home.iterdir())
    assert len(files) == 1 and files[0].suffix == ".vcf" and "sam" not in files[0].name.lower()
    assert stat.S_IMODE(files[0].stat().st_mode) == 0o600 and stat.S_IMODE(home.stat().st_mode) == 0o700
    assert person.name == "Sam Lee Bcc: x" and person.writable
    assert [p.name for p in run(source.read())] == ["Sam Lee Bcc: x"]
    with pytest.raises(ContactsError):
        run(source.create("  \r\n "))


def test_add_phone_and_email_edit_the_one_card_atomically(home):
    source = store.StoreSource()
    person = run(source.create("Sam Lee"))
    run(source.add_phone(person, "+1 555 010 0100"))
    [again] = run(source.read())
    assert again.phones == ["+1 555 010 0100"] and again.etag != person.etag
    run(source.add_email(again, "sam@example.org"))
    run(source.add_phone(run(source.read())[0], "(555) 010-0100"))           # the same number: nothing new
    [final] = run(source.read())
    assert final.emails == ["sam@example.org"] and final.phones == ["+1 555 010 0100"]
    assert not [f for f in home.iterdir() if f.name.startswith(".")]          # no temp file left


def test_an_edit_of_a_card_that_changed_is_refused(home):
    source = store.StoreSource()
    person = run(source.create("Sam Lee"))
    run(source.add_phone(person, "555 0100"))                                  # the person row is now stale
    with pytest.raises(ContactsError) as exc:
        run(source.add_email(person, "sam@example.org"))
    assert exc.value.kind == "conflict"


def test_bad_values_and_odd_ids_are_refused(home):
    source = store.StoreSource()
    person = run(source.create("Sam Lee"))
    with pytest.raises(ContactsError):
        run(source.add_phone(person, "not a number"))
    with pytest.raises(ContactsError):
        run(source.add_email(person, "nobody"))
    for uid in ["../x", "a/b", ".hidden", "x" * 300]:
        person.uid = uid
        with pytest.raises(ContactsError):
            run(source.add_phone(person, "555 0100"))


def test_a_symlink_in_the_folder_is_never_followed(home, tmp_path):
    home.mkdir(parents=True)
    outside = tmp_path / "outside.vcf"
    outside.write_bytes(card("VERSION:3.0", "FN:Outside", "TEL:555 0199").encode())
    (home / "link.vcf").symlink_to(outside)
    assert run(store.StoreSource().read()) == []


def test_import_adds_cards_once_and_reports_counts(home):
    data = (card("VERSION:3.0", "FN:Sam Lee", "TEL:+1 555 010 0100", "X-KEEP:me") + card("VERSION:2.1", "FN:Dana", "EMAIL:d@example.org")
            + card("VERSION:3.0", "NOTE:nothing usable")).encode()
    report = store.import_vcf(data)
    assert (report.added, report.duplicates, report.skipped) == (2, 0, 1)
    again = store.import_vcf(data.replace(b"+1 555 010 0100", b"(555) 010-0100"))   # same person, number written differently
    assert (again.added, again.duplicates, again.skipped) == (0, 2, 1)
    assert sorted(p.name for p in run(store.StoreSource().read())) == ["Dana", "Sam Lee"]
    assert any(b"X-KEEP:me" in f.read_bytes() for f in home.iterdir())          # unknown lines kept
    changed = store.import_vcf(card("VERSION:3.0", "FN:Sam Lee", "TEL:+1 555 010 0999").encode())
    assert changed.added == 1


def test_import_from_a_path_and_its_refusals(home, tmp_path):
    path = tmp_path / "in.vcf"
    path.write_bytes(card("VERSION:3.0", "FN:Sam Lee", "TEL:555 0100").encode())
    assert store.import_vcf(path).added == 1
    with pytest.raises(ContactsError) as exc:
        store.import_vcf(tmp_path / "missing.vcf")
    assert exc.value.kind == "not_found"
    with pytest.raises(ContactsError) as exc:
        store.import_vcf(b"this is not a vcard")
    assert exc.value.kind == "invalid"
    with pytest.raises(ContactsError) as exc:
        store.import_vcf(b"x" * (vcard.MAX_BYTES + 1))
    assert exc.value.kind == "too_large"


def test_import_drops_a_photo_only_when_the_card_is_too_big(home):
    photo = "PHOTO;ENCODING=b;TYPE=JPEG:" + "A" * 400_000
    big = card("VERSION:3.0", "FN:Big Photo", "TEL:555 0100", photo)
    small = card("VERSION:3.0", "FN:Small Photo", "TEL:555 0101", "PHOTO;ENCODING=b:AAAA")
    assert store.import_vcf((big + small).encode()).added == 2
    contents = {p.name: f.read_bytes() for f in home.iterdir() for p in vcard.parse(f.read_bytes())}
    assert b"PHOTO" not in contents["Big Photo"] and b"PHOTO" in contents["Small Photo"]


def test_a_folder_source_reads_recursively_and_never_writes(tmp_path):
    folder = tmp_path / "vdir"
    (folder / "sub").mkdir(parents=True)
    (folder / "a.vcf").write_bytes(card("VERSION:3.0", "FN:Alpha One", "TEL:555 0100").encode())
    (folder / "sub" / "b.vcf").write_bytes(card("VERSION:4.0", "FN:Beta Two", "TEL:555 0101").encode())
    (folder / "ignore.txt").write_text("x")
    source = store.FolderSource(folder, "folder:test", "Phone")
    people = run(source.read())
    assert [p.name for p in people] == ["Alpha One", "Beta Two"] and not any(p.writable for p in people)
    assert not source.writable
    with pytest.raises(ContactsError):
        run(source.add_phone(people[0], "555 0102"))
    with pytest.raises(ContactsError) as exc:
        run(store.FolderSource(tmp_path / "gone", "folder:x").read())
    assert exc.value.kind == "not_found"
