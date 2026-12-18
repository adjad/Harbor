"""The Linux document, audio and video readers (service/linux/voice/readers.py) and their dispatch.

Programs are replaced through readers.PROGRAMS with small scripts, so process handling (timeouts, size
ceiling, missing codec, playlists) is tested without ffmpeg; the real ffmpeg is used only
where it is installed. All text in the fixtures is invented.
"""
from __future__ import annotations

import base64
import io
import json
import os
import random
import shutil
import struct
import subprocess
import sys
import textwrap
import time
import tracemalloc
import wave
import zipfile
import zlib

import pytest

from service import attachment_child, document_extract as extract, hostplatform
from service.linux.voice import olddoc, readers

REAL_FFMPEG = shutil.which("ffmpeg")
REAL_FFPROBE = shutil.which("ffprobe")
needs_ffmpeg = pytest.mark.skipif(not (REAL_FFMPEG and REAL_FFPROBE), reason="ffmpeg is not installed")

TEXT_NS = "urn:oasis:names:tc:opendocument:xmlns:text:1.0"
TABLE_NS = "urn:oasis:names:tc:opendocument:xmlns:table:1.0"
OFFICE_NS = "urn:oasis:names:tc:opendocument:xmlns:office:1.0"
JPEG = b"\xff\xd8\xff\xe0" + b"j" * 200


# --- builders ---------------------------------------------------------------------

def odt(body: str, *, manifest: str | None = None, content: bool = True) -> bytes:
    xml = (f'<?xml version="1.0" encoding="UTF-8"?><office:document-content xmlns:office="{OFFICE_NS}" '
           f'xmlns:text="{TEXT_NS}" xmlns:table="{TABLE_NS}"><office:body><office:text>{body}</office:text>'
           f'</office:body></office:document-content>')
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("mimetype", "application/vnd.oasis.opendocument.text", zipfile.ZIP_STORED)
        if content:
            archive.writestr("content.xml", xml)
        if manifest is not None:
            archive.writestr("META-INF/manifest.xml", manifest)
    return out.getvalue()


def wav_bytes(seconds: float = 1.0, rate: int = 16000) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(b"\x01\x00" * int(seconds * rate))
    return out.getvalue()


def make_program(tmp_path, name: str, body: str) -> str:
    """An executable Python script standing in for a program. It sees `log` (a file it may append to)."""
    path = tmp_path / name
    log = tmp_path / (name + ".log")
    path.write_text(f"#!{sys.executable}\nimport sys, os, json, time\nLOG = {str(log)!r}\n"
                    f"ARGS = sys.argv[1:]\nopen(LOG, 'a').write(json.dumps(ARGS) + '\\n')\n" + textwrap.dedent(body))
    path.chmod(0o755)
    return str(path)


def calls(tmp_path, name: str) -> list[list[str]]:
    log = tmp_path / (name + ".log")
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


@pytest.fixture
def programs(monkeypatch):
    table = {"ffmpeg": (), "ffprobe": ()}
    monkeypatch.setattr(readers, "PROGRAMS", table)
    return table


@pytest.fixture
def work(tmp_path):
    folder = tmp_path / "work"
    folder.mkdir()
    return str(folder)


@pytest.fixture
def linux(monkeypatch):
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)


# --- odt --------------------------------------------------------------------------

def test_odt_reads_paragraphs_lists_tables_and_spaces():
    body = (f'<text:h text:outline-level="1">Trip plan</text:h>'
            f'<text:p>First  line<text:tab/>after tab<text:line-break/>second<text:s text:c="3"/>x</text:p>'
            f'<text:list><text:list-item><text:p>Pack bags</text:p></text:list-item>'
            f'<text:list-item><text:p>Book train</text:p></text:list-item></text:list>'
            f'<table:table><table:table-row><table:table-cell><text:p>Name</text:p></table:table-cell>'
            f'<table:table-cell><text:p>Seat</text:p></table:table-cell></table:table-row>'
            f'<table:table-row><table:table-cell><text:p>Ada</text:p></table:table-cell>'
            f'<table:table-cell><text:p>12A</text:p></table:table-cell></table:table-row></table:table>'
            f'<text:p>Done<office:annotation><text:p>hidden remark</text:p></office:annotation></text:p>')
    text = readers.office_text(odt(body), "odt")
    lines = text.split("\n")
    assert lines[0] == "Trip plan"
    assert lines[1] == "First line\tafter tab"
    assert lines[2] == "second   x"
    assert "- Pack bags" in lines and "- Book train" in lines
    assert "Name\tSeat" in lines and "Ada\t12A" in lines
    assert lines[-1] == "Done"
    assert "hidden remark" not in text


def test_odt_with_a_password_gives_the_locked_sentence():
    manifest = ('<manifest:manifest xmlns:manifest="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0">'
                '<manifest:file-entry manifest:full-path="content.xml"><manifest:encryption-data/>'
                '</manifest:file-entry></manifest:manifest>')
    with pytest.raises(ValueError) as error:
        readers.office_text(odt("<text:p>secret</text:p>", manifest=manifest), "odt")
    assert str(error.value) == extract.LOCKED


def test_odt_zip_bomb_is_refused_before_parsing():
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("content.xml", b"<a>" + b"x" * (40 * 1024 * 1024) + b"</a>")
    started = time.monotonic()
    with pytest.raises(ValueError) as error:
        readers.office_text(out.getvalue(), "odt")
    assert str(error.value) == extract.TOO_COMPLEX
    assert time.monotonic() - started < 10


def test_odt_entity_bomb_and_any_doctype_are_refused():
    laughs = ('<!DOCTYPE lolz [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">'
              '<!ENTITY c "&b;&b;&b;&b;&b;&b;&b;&b;&b;&b;">]>')
    xml = (f'<?xml version="1.0"?>{laughs}<office:document-content xmlns:office="{OFFICE_NS}" '
           f'xmlns:text="{TEXT_NS}"><office:body><office:text><text:p>&c;&c;</text:p></office:text>'
           f'</office:body></office:document-content>')
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("content.xml", xml)
    with pytest.raises(ValueError) as error:
        readers.office_text(out.getvalue(), "odt")
    assert str(error.value) == extract.TOO_COMPLEX


def test_odt_truncated_or_without_content_is_damaged():
    whole = odt("<text:p>Hello there</text:p>")
    for broken in (whole[:len(whole) // 2], odt("<text:p>x</text:p>", content=False), b"PK\x03\x04junk"):
        with pytest.raises(ValueError) as error:
            readers.office_text(broken, "odt")
        assert str(error.value) == extract.DAMAGED


def test_odt_cut_off_xml_is_damaged():
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("content.xml", f'<office:document-content xmlns:office="{OFFICE_NS}"><office:body>')
    with pytest.raises(ValueError) as error:
        readers.office_text(out.getvalue(), "odt")
    assert str(error.value) == extract.DAMAGED


# --- rtf --------------------------------------------------------------------------

def test_rtf_text_escapes_and_skipped_destinations():
    rtf = (rb"{\rtf1\ansi\ansicpg1252\deff0{\fonttbl{\f0 Helvetica;}}{\colortbl;\red0\green0\blue0;}"
           rb"{\stylesheet{\s0 Normal;}}{\info{\title Secret title}}{\*\generator Fake 1.0;}"
           rb"{\pict\pngblip 89504e470d0a}\f0\fs24 Caf\'e9 plan\par Second\tab line\line third"
           rb" \u8364\'3f euro and \u-10179\'3f\u-8704\'3f smile \uc0\u233 done\par}")
    text = readers.office_text(rtf, "rtf")
    assert text == "Caf\u00e9 plan\nSecond\tline\nthird \u20ac euro and \U0001F600 smile \u00e9done"
    for hidden in ("Helvetica", "Secret title", "Fake", "89504e"):
        assert hidden not in text


def test_rtf_table_cells_and_rows():
    rtf = (rb"{\rtf1\ansi\trowd\cellx1000\cellx2000\intbl Name\cell Seat\cell\row"
           rb"\trowd\cellx1000\cellx2000\intbl Ada\cell 12A\cell\row After\par}")
    assert readers.office_text(rtf, "rtf") == "Name\tSeat\nAda\t12A\nAfter"


def test_rtf_uses_the_document_codepage_and_double_byte_runs():
    rtf = rb"{\rtf1\ansi\ansicpg1251 \'cf\'f0\'e8\'e2\'e5\'f2\par}"
    assert readers.office_text(rtf, "rtf") == "\u041f\u0440\u0438\u0432\u0435\u0442"
    sjis = rb"{\rtf1\ansi\ansicpg932 \'82\'a0\'82\'a2\par}"
    assert readers.office_text(sjis, "rtf") == "\u3042\u3044"


def test_rtf_hundred_thousand_nested_groups_is_refused_quickly():
    rtf = b"{\\rtf1 " + b"{" * 100_000 + b"deep" + b"}" * 100_000 + b"}"
    started = time.monotonic()
    with pytest.raises(ValueError) as error:
        readers.office_text(rtf, "rtf")
    assert str(error.value) == extract.TOO_COMPLEX
    assert time.monotonic() - started < 5


def test_rtf_huge_bin_is_skipped_without_allocating():
    rtf = b"{\\rtf1 before {\\pict\\bin2000000000 \xff\xfe{}\\par junk} \\bin99999999999 after}"
    started = time.monotonic()
    assert readers.office_text(rtf, "rtf") == "before"
    assert time.monotonic() - started < 2
    inside = b"{\\rtf1 one \\bin6 {}\\par two}"
    assert readers.office_text(inside, "rtf").split() == ["one", "two"]


def test_rtf_truncated_keeps_the_text_and_a_non_rtf_is_damaged():
    assert readers.office_text(b"{\\rtf1\\ansi Hello {\\b bold", "rtf") == "Hello bold"
    with pytest.raises(ValueError) as error:
        readers.office_text(b"just some text", "rtf")
    assert str(error.value) == extract.DAMAGED


def test_rtf_long_text_stops_at_the_cap():
    rtf = b"{\\rtf1 " + b"word " * 2_000_000 + b"}"
    text = readers.office_text(rtf, "rtf")
    assert extract.LARGE_TEXT_CHARS < len(text) <= extract.LARGE_TEXT_CHARS + 20


# --- word 2003 xml ----------------------------------------------------------------

WORDML_NS = "http://schemas.microsoft.com/office/word/2003/wordml"


def test_wordml_paragraphs_tabs_breaks_and_tables():
    xml = (f'<?xml version="1.0"?><w:wordDocument xmlns:w="{WORDML_NS}"><w:styles><w:style><w:t>style text</w:t>'
           f'</w:style></w:styles><w:body><w:p><w:pPr><w:tabs><w:tab w:val="left"/></w:tabs></w:pPr>'
           f'<w:r><w:t>Hello</w:t><w:tab/><w:t>world</w:t><w:br/><w:t>again</w:t></w:r></w:p>'
           f'<w:tbl><w:tr><w:tc><w:p><w:r><w:t>A</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>B</w:t></w:r></w:p>'
           f'</w:tc></w:tr></w:tbl><w:p><w:r><w:delText>gone</w:delText><w:t>end</w:t></w:r></w:p>'
           f'</w:body></w:wordDocument>').encode()
    assert readers.office_text(xml, "wordml") == "Hello\tworld\nagain\nA\tB\nend"


def test_wordml_entity_bomb_and_damage():
    bomb = (b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;&a;&a;">]>'
            b'<w:wordDocument xmlns:w="' + WORDML_NS.encode() + b'"><w:t>&b;</w:t></w:wordDocument>')
    with pytest.raises(ValueError) as error:
        readers.office_text(bomb, "wordml")
    assert str(error.value) == extract.TOO_COMPLEX
    with pytest.raises(ValueError) as error:
        readers.office_text(b"<w:wordDocument xmlns:w='x'><w:t>cut", "wordml")
    assert str(error.value) == extract.DAMAGED


def test_unknown_format_is_a_plain_sentence():
    with pytest.raises(ValueError, match="can't read .pages"):
        readers.office_text(b"x", "pages")


# --- extract_text on Linux --------------------------------------------------------

def test_extract_text_sends_the_old_formats_to_the_linux_reader(linux):
    text, cut = extract.extract_text("plan.rtf", rb"{\rtf1 Plan for Monday\par}")
    assert (text, cut) == ("Plan for Monday", False)
    text, _ = extract.extract_text("plan.odt", odt("<text:p>Plan for Tuesday</text:p>"))
    assert text == "Plan for Tuesday"
    xml = f'<w:wordDocument xmlns:w="{WORDML_NS}"><w:p><w:t>Plan for Friday</w:t></w:p></w:wordDocument>'.encode()
    assert extract.extract_text("plan.wordml", xml)[0] == "Plan for Friday"


def test_extract_text_odt_still_gets_the_zip_checks_and_a_cut_flag(linux):
    with pytest.raises(ValueError) as error:
        extract.extract_text("plan.odt", b"PK\x03\x04" + b"\x00" * 40)
    assert str(error.value) in (extract.DAMAGED, extract.TOO_COMPLEX)
    big = b"{\\rtf1 " + b"word " * 20_000 + b"}"
    text, cut = extract.extract_text("big.rtf", big)
    assert cut and len(text) == extract.MAX_TEXT_CHARS


# --- doc --------------------------------------------------------------------------

# An invented club notice, saved as Word 97 by macOS's textutil.
CLUB_DOC = zlib.decompress(base64.b85decode(
    'c-rlpO>7%Q6vzL&c49k}WD_7Y=?B{q0V+}C(iQ=Ns!mG-t<;nx65{A$r-@|ORz85-azTp31;l|160{;GBqT&ti4z7S)Jvd;wrYa}fm;9xQwgCW'
    'u=&sIxZc<awM#@B<^8O;GjC?+&3bm$`)0Mz7rtp<JpFOk52#{40w|UuX!ey^lpSTo0Uk7E#ZsxHid;%bSXcZq_qjQtg^tg>v)s;;YN-?Ngn(8g'
    '309#~?SP@zJekG6Q!2IHG+!pIw`YuY1~*6Tb1&-W9Ay*b3zL@lmGTpAA6I!vxpqZgpxg)HPUq{Yc_avTK7$y;D@b7+6U-%<bJ33kb(KFw?I3@P'
    'r*HyyV;G~legZkxkFoY7wG7Krn7pBnvED^iw;g876!j!6PE+5Fz1+r4`!w?jwsi40p28l)n9I>#FVj9>4_n;{-A9s^wz<7Ll0Kt_Xz?*_L+mNb'
    'Pg<8fsZ084;V*p8J$q=QYasVVHWoS7H*zxeQq09OSMZ(7zP)dh)<-=_%Nq{f=X)sUD0#|x%0<corATQFd49kjg{2?Ay*Qu$R4$qS$fkiK0lYvt'
    'cq9r${o4LrR^Ki=Hwr9O@3%HuTSbduU)VyV`uu<8n*&$OJW%KVPybi=-LDk<%Fljf-mjeZD_{DRIluD$Iy;+9bUHsMAl{AbbcegG&D~b`at!p}'
    '7M=W#ndaIR(Mn|q>c+HE$*r}$%8}|^T-Qd*e!j3Fv1AA~HXUd~3#Y*tQyT&O*$W)_tz@f|KM%*~SB=vvOXxMZtykIVW}<E-$Ia~|^IRlYYx`-$'
    '4_qsqW~!bP9HOT+LMv0WqkO*O+RIGP!&BQFJuw%Dwcj{dV`<hrCs5Cs^w#`p1&s%z@=d<HdTM1m%Nl!6vQ&fq<~Qq__QM>MjCNmL4nhjAG9Bar'
    's-ZZ=`hB!x*I{Rfu5X48bXE`Go;rJvYX>;dP@BpTtA}wx#KN;t6fW=}M|Jy!qv?l~)L!|P)`JK*R!wQS#0{X}$Q5&o%r)mjXK@xY=!mVobu|xn'
    'RxUxFr?3pUAP9mW2!bF8%PDe29c-yxU8<7B*WbH#ePGo2@U1W&efX2BYTXhwbxItw@L2j=#!(OiK@bE%5ClOG*6aG;zBGU7-QF$E+wXAw-*f#V'
    'S^o=yAP9mW2!bF8!urHAYxn@Xm*dr2^y*Fd5WN3&h%jxT+yyVXSw%>;Qrb*?J5&q-a1XrbdljkPN!e`b?`PUY*+SV$*+$t;dBD^w+3Cv{<u4ij'
    'R|a+5tcu5YR!3fpW4fXF(}^alY)j3d=7<*(k@u<(uhgcSGGp?)F^mLGAdS>5&EHne-er+*b)a93H<1i4>gbjv4l#WhQ#yQNr3jSO=z?vjYp9X_'
    ';p@K%L%P?Dj)s}W^Xz@(M#PPZs?O?Qlht^H{oCf+t+#(?S^w4Fys_hXg8er-{!w55f*=UO?cpEiFR5t'))


def test_an_old_word_file_is_read():
    assert readers.office_text(CLUB_DOC, "doc") == (
        "Riverside Garden Club\nThe spring meeting is on Tuesday 14 April at 6:30 pm. Bring \u201cseeds\u201d.\n"
        "Beds\t12\nTools\t9\nGr\u00fc\u00dfe, \u4f1a\u8b70\u306f\u4e09\u6642\u3067\u3059 \U0001f600 the list")


def test_a_doc_that_is_really_rtf_is_read():
    assert readers.office_text(b"{\\rtf1\\ansi Hello club}", "doc").strip() == "Hello club"


def test_instructions_and_markers_are_not_words():
    raw = 'See \x13 HYPERLINK "https://example.invalid" \x14the list\x15\x02.\rSoft\x1fly\x0bnext\x01'
    assert olddoc._plain(raw) == "See the list.\nSoftly\nnext"
    assert olddoc._plain("lost \x13 never ended") == "lost"
    assert olddoc._plain("a\x13 x\x13 y\x14b\x15 z\x14c\x14\x15d\x15e") == "acde"


def test_many_open_fields_cost_no_more_than_their_letters():
    raw = "\x13\x14" * 40_000 + "a" * 40_000
    began = time.monotonic()
    assert olddoc._plain(raw) == "a" * 40_000
    assert time.monotonic() - began < 2


def test_locked_old_and_broken_doc_files_have_their_sentences():
    header = CLUB_DOC.index(b"\xec\xa5")
    for at, value, sentence in ((header + 0x0B, 0x01, extract.LOCKED), (header + 2, 0x65, olddoc.TOO_OLD)):
        changed = bytearray(CLUB_DOC)
        changed[at] = changed[at] | value if sentence == extract.LOCKED else value
        with pytest.raises(ValueError) as error:
            readers.office_text(bytes(changed), "doc")
        assert str(error.value) == sentence
    chance = random.Random(4)
    for number in range(600):
        changed = bytearray(CLUB_DOC[:len(CLUB_DOC) if number % 3 else chance.randrange(len(CLUB_DOC))])
        for _ in range(chance.choice((1, 4, 30))):
            if changed:
                changed[chance.randrange(min(len(changed), chance.choice((600, 5000, 20000))))] = chance.randrange(256)
        try:
            readers.office_text(bytes(changed), "doc")
        except ValueError as error:
            assert str(error) in (extract.DAMAGED, extract.LOCKED, olddoc.TOO_OLD)


def _sectors(*changes, size=1 << 20):
    """A compound file of `size` bytes: its header, then 512-byte sectors, zero but for (sector, numbers)."""
    data = bytearray(512 + size)
    data[:8] = olddoc.MAGIC
    struct.pack_into("<HH", data, 0x1E, 9, 6)
    struct.pack_into("<109I", data, 0x4C, *[0xFFFFFFFF] * 109)
    for at, *numbers in changes:
        struct.pack_into(f"<{len(numbers)}I", data, at, *numbers)
    return bytes(data)


def _peak(data):
    """(what reading it says, the most memory it took, as a multiple of the file)."""
    tracemalloc.start()
    try:
        with pytest.raises(ValueError) as error:
            olddoc.text(data)
        return str(error.value), tracemalloc.get_traced_memory()[1] / len(data)
    finally:
        tracemalloc.stop()


def test_tables_that_go_round_in_circles_cost_no_memory():
    first = 512
    # The list of table sectors continues in sector 0, which names itself as the next one.
    itself = _sectors((0x30, 2, 0, 4096, 0xFFFFFFFE, 0, 0, 1), (0x44, 0), (first, *[1] * 127, 0))
    # Every sector is a table, and the directory's chain goes round between sectors 0 and 1.
    chain = _sectors((0x30, 0), (0x38, 4096, 0xFFFFFFFE, 0, 0xFFFFFFFE), (0x4C, *range(109)), (first, 1, 0))
    for data in (itself, chain):
        said, times = _peak(data)
        assert said == extract.DAMAGED and times < 8


def test_a_piece_cut_in_the_middle_of_a_letter_has_our_sentence():
    table = b"\x02" + struct.pack("<I", 16) + struct.pack("<II", 0, 4) + struct.pack("<HIH", 0, 0, 0)
    with pytest.raises(UnicodeDecodeError):
        olddoc._pieces(b"a\0b", table)

    class Cut:
        def __init__(self, _data):
            olddoc._pieces(b"a\0b", table)
    with pytest.MonkeyPatch.context() as patch, pytest.raises(ValueError) as error:
        patch.setattr(olddoc, "_Files", Cut)
        olddoc.text(b"")
    assert str(error.value) == extract.DAMAGED


def test_a_stopped_program_takes_its_children_with_it(tmp_path, work):
    pidfile = tmp_path / "child.pid"
    stuck = f"""
        import subprocess
        kid = subprocess.Popen([{sys.executable!r}, '-c', 'import time; time.sleep(60)'])
        open({str(pidfile)!r}, 'w').write(str(kid.pid))
        time.sleep(60)
    """
    assert readers._run([make_program(tmp_path, "stuck", stuck)], work, timeout=5).timed_out   # time to start two Pythons on a busy Mac
    pid = int(pidfile.read_text())
    for _ in range(50):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.1)
    else:
        pytest.fail("the grandchild of a stopped program was left running")


# --- what a media file is ---------------------------------------------------------

@pytest.mark.parametrize("head, name", [
    (b"\x00\x00\x00\x20ftypM4A \x00\x00\x00\x00", "mov"),
    (b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00", "mov"),
    (b"\x1a\x45\xdf\xa3\x01\x00\x00\x00", "matroska"),
    (b"RIFF\x24\x00\x00\x00WAVEfmt ", "wav"),
    (b"RIFF\x24\x00\x00\x00AVI LIST", "avi"),
    (b"FORM\x00\x00\x00\x24AIFFCOMM", "aiff"),
    (b"caff\x00\x01\x00\x00", "caf"),
    (b"OggS\x00\x02\x00\x00", "ogg"),
    (b"fLaC\x00\x00\x00\x22", "flac"),
    (b"#!AMR\n\x3c", "amr"),
    (b"ID3\x04\x00\x00\x00\x00", "mp3"),
    (b"\xff\xfb\x90\x64\x00\x00\x00\x00", "mp3"),
    (b"\xff\xf1\x50\x80\x00\x00\x00\x00", "aac"),
])
def test_known_containers_are_named_from_their_first_bytes(tmp_path, head, name):
    path = tmp_path / "f"
    path.write_bytes(head + b"\0" * 32)
    assert readers._container(str(path)) == name


@pytest.mark.parametrize("head", [
    b"#EXTM3U\nhttp://example.test/a.mp3\n", b"ffconcat version 1.0\nfile '/etc/passwd'\n",
    b"\x7fELF\x02\x01\x01\x00", b"MZ\x90\x00", b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00", b"", b"<html>",
    b"[playlist]\nFile1=/etc/passwd\n", b"\xff\xff\xff\xff",
])
def test_anything_else_is_refused_before_a_program_starts(tmp_path, programs, work, head):
    marker = make_program(tmp_path, "ffmpeg", "")
    programs["ffmpeg"], programs["ffprobe"] = (marker,), (marker,)
    source = os.path.join(work, "input")
    open(source, "wb").write(head)
    with pytest.raises(ValueError):
        readers.audio_to_wav(source, work, max_bytes=10**6, timeout=5)
    with pytest.raises(ValueError):
        readers.video_sample(source, work, timeout=5)
    assert calls(tmp_path, "ffmpeg") == []


# --- audio_to_wav with stand-in programs ------------------------------------------

def put_wav(work: str) -> str:
    path = os.path.join(work, "input")
    open(path, "wb").write(wav_bytes(0.5))
    return path


def test_audio_missing_program_is_a_plain_sentence(programs, work):
    programs["ffmpeg"] = ("/nonexistent/ffmpeg",)
    with pytest.raises(ValueError) as error:
        readers.audio_to_wav(put_wav(work), work, max_bytes=10**6, timeout=5)
    assert str(error.value) == readers.NOT_INSTALLED
    assert "Mac" not in readers.NOT_INSTALLED


def test_audio_command_line_is_fixed_and_names_the_format(tmp_path, programs, work):
    programs["ffmpeg"] = (make_program(tmp_path, "ffmpeg", "open(ARGS[-1], 'wb').write(b'RIFF')\n"),)
    source = put_wav(work)
    target = readers.audio_to_wav(source, work, max_bytes=10**6, timeout=5)
    assert target == os.path.join(work, "output.wav")
    (args,) = calls(tmp_path, "ffmpeg")
    assert args[:4] == ["-nostdin", "-hide_banner", "-loglevel", "error"]
    assert args[4:10] == ["-protocol_whitelist", "file,pipe", "-f", "wav", "-i", f"file:{source}"]
    assert args[10:] == ["-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", "-f", "wav",
                         "-fs", str(10**6 + 65536), "-y", target]


def test_audio_playlist_inside_an_upload_never_reaches_ffmpeg(tmp_path, programs, work):
    programs["ffmpeg"] = (make_program(tmp_path, "ffmpeg", "open(ARGS[-1], 'wb').write(b'RIFF')\n"),)
    source = os.path.join(work, "input")
    open(source, "wb").write(b"#EXTM3U\n#EXTINF:1,x\nfile:///etc/passwd\nhttp://198.51.100.9/a.mp3\n")
    with pytest.raises(ValueError) as error:
        readers.audio_to_wav(source, work, max_bytes=10**6, timeout=5)
    assert str(error.value) == readers.AUDIO_UNREADABLE
    assert calls(tmp_path, "ffmpeg") == []


def test_audio_timeout_kills_ffmpeg_and_refuses(tmp_path, programs, work):
    programs["ffmpeg"] = (make_program(tmp_path, "ffmpeg", "time.sleep(60)\n"),)
    started = time.monotonic()
    with pytest.raises(ValueError) as error:
        readers.audio_to_wav(put_wav(work), work, max_bytes=10**6, timeout=0.6)
    assert str(error.value) == readers.AUDIO_UNREADABLE
    assert time.monotonic() - started < 6


def test_audio_size_ceiling_stops_ffmpeg_and_keeps_what_was_written(tmp_path, programs, work):
    grow = """
        target = ARGS[-1]
        while True:
            with open(target, 'ab') as out:
                out.write(b'\\0' * 100000)
            time.sleep(0.02)
    """
    programs["ffmpeg"] = (make_program(tmp_path, "ffmpeg", grow),)
    started = time.monotonic()
    target = readers.audio_to_wav(put_wav(work), work, max_bytes=300_000, timeout=30)
    assert time.monotonic() - started < 10
    assert 300_000 < os.path.getsize(target) < 3_000_000


def test_ffmpeg_is_told_its_own_ceiling_so_a_fast_writer_cannot_outrun_the_watch(tmp_path, programs, work):
    """A stand-in that keeps to -fs as ffmpeg does, and writes far faster than the watch looks."""
    obey = """
        limit = int(ARGS[ARGS.index('-fs') + 1])
        with open(ARGS[-1], 'wb') as out:
            out.write(b'\\0' * limit)
    """
    programs["ffmpeg"] = (make_program(tmp_path, "ffmpeg", obey),)
    target = readers.audio_to_wav(put_wav(work), work, max_bytes=300_000, timeout=30)
    assert 300_000 < os.path.getsize(target) <= 300_000 + readers._PAST_CEILING


@pytest.mark.parametrize("stderr, sentence", [
    ("Decoder (codec wmapro) not found for input stream #0:0", readers.NO_CODEC),
    ("Unknown encoder 'pcm_s16le'", readers.NO_CODEC),
    ("Output file #0 does not contain any stream", readers.NO_SOUND),
    ("Invalid data found when processing input /work/secret-name.m4a", readers.AUDIO_UNREADABLE),
])
def test_audio_failures_become_plain_sentences_without_the_programs_text(tmp_path, programs, work, stderr, sentence):
    programs["ffmpeg"] = (make_program(tmp_path, "ffmpeg", f"sys.stderr.write({stderr!r})\nsys.exit(1)\n"),)
    with pytest.raises(ValueError) as error:
        readers.audio_to_wav(put_wav(work), work, max_bytes=10**6, timeout=5)
    assert str(error.value) == sentence
    assert "secret-name" not in str(error.value) and "/work" not in str(error.value)


def test_a_program_that_floods_its_error_output_is_stopped(tmp_path, programs, work):
    flood = "while True:\n    sys.stderr.write('x' * 100000)\n    sys.stderr.flush()\n"
    programs["ffmpeg"] = (make_program(tmp_path, "ffmpeg", flood),)
    started = time.monotonic()
    with pytest.raises(ValueError):
        readers.audio_to_wav(put_wav(work), work, max_bytes=10**6, timeout=30)
    assert time.monotonic() - started < 10


def test_programs_get_a_private_environment_and_no_input(tmp_path, programs, work):
    probe = f"""
        open({str(tmp_path / 'env.json')!r}, 'w').write(json.dumps({{'env': dict(os.environ), 'cwd': os.getcwd(),
            'stdin': sys.stdin.read(), 'sid': os.getsid(0) == os.getpid()}}))
        open(ARGS[-1], 'wb').write(b'RIFF')
    """
    programs["ffmpeg"] = (make_program(tmp_path, "ffmpeg", probe),)
    os.environ["HARBOR_TEST_SECRET"] = "x"
    try:
        readers.audio_to_wav(put_wav(work), work, max_bytes=10**6, timeout=5)
    finally:
        del os.environ["HARBOR_TEST_SECRET"]
    seen = json.loads((tmp_path / "env.json").read_text())
    assert seen["env"]["HOME"] == work and seen["env"]["TMPDIR"] == work
    assert "HARBOR_TEST_SECRET" not in seen["env"]
    assert seen["cwd"] == os.path.realpath(work) or seen["cwd"] == work
    assert seen["stdin"] == "" and seen["sid"] is True


# --- video_sample with stand-in programs ------------------------------------------

def fake_probe(tmp_path, programs, *, duration="10.000000", streams=None, fail=None):
    streams = [{"codec_type": "video", "width": 640, "height": 360},
               {"codec_type": "audio"}] if streams is None else streams
    body = (f"sys.stderr.write({fail!r})\nsys.exit(1)\n" if fail else
            f"print(json.dumps({{'streams': {streams!r}, 'format': {{'duration': {duration!r}}}}}))\n")
    programs["ffprobe"] = (make_program(tmp_path, "ffprobe", body),)


FFMPEG_CLIP = f"""
    out = ARGS[-1]
    if out.endswith('.wav'):
        pcm = b'\\x05\\x00' * 20000
        data = b'RIFF' + (36 + len(pcm)).to_bytes(4, 'little') + b'WAVEfmt ' + (16).to_bytes(4, 'little')
        data += (1).to_bytes(2, 'little') + (1).to_bytes(2, 'little') + (16000).to_bytes(4, 'little')
        data += (32000).to_bytes(4, 'little') + (2).to_bytes(2, 'little') + (16).to_bytes(2, 'little')
        data += b'LIST' + (4).to_bytes(4, 'little') + b'INFO' + b'data' + len(pcm).to_bytes(4, 'little') + pcm
        open(out, 'wb').write(data)
    else:
        open(out, 'wb').write({JPEG!r})
"""


def put_clip(work: str) -> str:
    path = os.path.join(work, "input")
    open(path, "wb").write(b"\x00\x00\x00\x20ftypisom\x00\x00\x02\x00" + b"\0" * 64)
    return path


def test_video_shape_times_and_limits(tmp_path, programs, work):
    fake_probe(tmp_path, programs)
    programs["ffmpeg"] = (make_program(tmp_path, "ffmpeg", FFMPEG_CLIP),)
    result = readers.video_sample(put_clip(work), work, timeout=30)
    assert set(result) == {"frames", "seconds", "audio"}
    assert result["seconds"] == 10.0
    assert len(result["frames"]) == 8
    assert all(frame == "data:image/jpeg;base64," + base64.b64encode(JPEG).decode() for frame in result["frames"])
    wav = wave.open(io.BytesIO(base64.b64decode(result["audio"])))
    assert (wav.getnchannels(), wav.getsampwidth(), wav.getframerate(), wav.getnframes()) == (1, 2, 16000, 20000)
    ffmpeg_calls = calls(tmp_path, "ffmpeg")
    times = [float(args[args.index("-ss") + 1]) for args in ffmpeg_calls if "-ss" in args]
    assert times == pytest.approx(readers.frame_times(10.0), abs=0.001)
    first = ffmpeg_calls[0]
    assert first[first.index("-protocol_whitelist") + 1] == "file,pipe" and first[first.index("-f") + 1] == "mov"
    assert "scale='min(1568,iw)':'min(1568,ih)':force_original_aspect_ratio=decrease" in first
    sound = ffmpeg_calls[-1]
    assert sound[sound.index("-t") + 1] == "10.500" and "-vn" in sound
    (probe,) = calls(tmp_path, "ffprobe")
    assert probe[probe.index("-protocol_whitelist") + 1] == "file,pipe" and "-f" in probe


def test_frame_times_follow_the_apps_rule():
    assert readers.frame_times(0) == [] and readers.frame_times(float("nan")) == []
    assert readers.frame_times(0.2) == pytest.approx([0.1])
    assert readers.frame_times(3.0) == pytest.approx([0.25, 0.75, 1.25, 1.75, 2.25, 2.75])
    assert len(readers.frame_times(30.0)) == 8
    assert readers.frame_times(30.0)[0] == pytest.approx(30.0 / 16)


def test_video_wav_header_matches_the_apps():
    header = readers.wav_header(640)
    assert len(header) == 44 and header[:4] == b"RIFF" and header[8:16] == b"WAVEfmt "
    assert struct.unpack("<I", header[4:8])[0] == 36 + 640 and struct.unpack("<I", header[40:44])[0] == 640
    assert struct.unpack("<HHIIHH", header[20:36]) == (1, 1, 16000, 32000, 2, 16)


def test_video_over_thirty_seconds_is_refused_before_any_frame(tmp_path, programs, work):
    fake_probe(tmp_path, programs, duration="31.2")
    programs["ffmpeg"] = (make_program(tmp_path, "ffmpeg", FFMPEG_CLIP),)
    with pytest.raises(ValueError) as error:
        readers.video_sample(put_clip(work), work, timeout=30)
    assert str(error.value) == readers.CLIP_TOO_LONG
    assert calls(tmp_path, "ffmpeg") == []
    fake_probe(tmp_path, programs, duration="30.4")
    assert readers.video_sample(put_clip(work), work, timeout=30)["seconds"] == 30.4


def test_video_without_sound_gives_null_audio_and_without_picture_is_refused(tmp_path, programs, work):
    fake_probe(tmp_path, programs, streams=[{"codec_type": "video", "width": 64, "height": 64}])
    programs["ffmpeg"] = (make_program(tmp_path, "ffmpeg", FFMPEG_CLIP),)
    result = readers.video_sample(put_clip(work), work, timeout=30)
    assert result["audio"] is None and result["frames"]
    fake_probe(tmp_path, programs, streams=[{"codec_type": "audio"}])
    with pytest.raises(ValueError) as error:
        readers.video_sample(put_clip(work), work, timeout=30)
    assert str(error.value) == readers.CLIP_NO_PICTURE


def test_video_with_a_soundtrack_that_fails_keeps_the_frames(tmp_path, programs, work):
    fake_probe(tmp_path, programs)
    body = FFMPEG_CLIP.replace("if out.endswith('.wav'):", "if out.endswith('.wav'):\n        sys.exit(1)")
    programs["ffmpeg"] = (make_program(tmp_path, "ffmpeg", body),)
    result = readers.video_sample(put_clip(work), work, timeout=30)
    assert result["audio"] is None and len(result["frames"]) == 8


def test_video_missing_codec_unreadable_and_missing_programs(tmp_path, programs, work):
    fake_probe(tmp_path, programs)
    programs["ffmpeg"] = (make_program(tmp_path, "ffmpeg",
                                       "sys.stderr.write('Decoder (codec av1) not found for input stream')\nsys.exit(1)\n"),)
    with pytest.raises(ValueError) as error:
        readers.video_sample(put_clip(work), work, timeout=30)
    assert str(error.value) == readers.NO_CODEC
    fake_probe(tmp_path, programs, fail="Invalid data found when processing input")
    with pytest.raises(ValueError) as error:
        readers.video_sample(put_clip(work), work, timeout=30)
    assert str(error.value) == readers.CLIP_UNREADABLE
    programs["ffprobe"] = ("/nonexistent/ffprobe",)
    with pytest.raises(ValueError) as error:
        readers.video_sample(put_clip(work), work, timeout=30)
    assert str(error.value) == readers.NOT_INSTALLED


def test_video_stuck_ffprobe_is_killed_at_the_deadline(tmp_path, programs, work):
    programs["ffprobe"] = (make_program(tmp_path, "ffprobe", "time.sleep(60)\n"),)
    programs["ffmpeg"] = (make_program(tmp_path, "ffmpeg", FFMPEG_CLIP),)
    started = time.monotonic()
    with pytest.raises(ValueError) as error:
        readers.video_sample(put_clip(work), work, timeout=0.5)
    assert str(error.value) == readers.CLIP_UNREADABLE
    assert time.monotonic() - started < 8


# --- dispatch in attachment_child -------------------------------------------------

def test_picture_converter_on_linux_never_runs_sips(linux, monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError("a program was started")
    monkeypatch.setattr(subprocess, "run", boom)
    monkeypatch.setattr(subprocess, "Popen", boom)
    with pytest.raises(ValueError) as error:
        attachment_child._through_sips(b"\x00" * 32, "/nonexistent")
    assert "can't read that kind of picture" in str(error.value) and "Mac" not in str(error.value)


def test_audio_job_on_linux_goes_through_the_reader(tmp_path, programs, work, linux):
    wav = wav_bytes(2.0)
    programs["ffmpeg"] = (make_program(tmp_path, "ffmpeg", f"open(ARGS[-1], 'wb').write({wav!r})\n"),)
    result = attachment_child.audio("recording.wav", wav, work)
    assert result["seconds"] == 2.0 and len(result["windows"]) == 1
    assert calls(tmp_path, "ffmpeg")


def test_video_job_on_linux_and_not_on_the_mac(tmp_path, programs, work, monkeypatch):
    fake_probe(tmp_path, programs)
    programs["ffmpeg"] = (make_program(tmp_path, "ffmpeg", FFMPEG_CLIP),)
    clip = b"\x00\x00\x00\x20ftypisom\x00\x00\x02\x00" + b"\0" * 64
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    with pytest.raises(ValueError, match="Unknown job"):
        attachment_child.video(clip, work)
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    result = attachment_child.video(clip, work)
    assert len(result["frames"]) == 8 and result["audio"]
    with pytest.raises(ValueError):
        attachment_child.video(clip, "")


def test_main_runs_the_video_job_and_answers_one_json_line(tmp_path, programs, work, linux, monkeypatch, capsys):
    fake_probe(tmp_path, programs)
    programs["ffmpeg"] = (make_program(tmp_path, "ffmpeg", FFMPEG_CLIP),)
    clip = b"\x00\x00\x00\x20ftypisom\x00\x00\x02\x00" + b"\0" * 64
    monkeypatch.setattr(sys, "argv", ["child", "video", "holiday.mp4", work])
    monkeypatch.setattr(sys, "stdin", type("S", (), {"buffer": io.BytesIO(clip)})())
    monkeypatch.setattr(attachment_child, "_limit_self", lambda: None)
    attachment_child.main()
    answer = json.loads(capsys.readouterr().out)
    assert answer["seconds"] == 10.0 and len(answer["frames"]) == 8


# --- the real ffmpeg --------------------------------------------------------------

@pytest.fixture
def real(programs):
    programs["ffmpeg"], programs["ffprobe"] = (REAL_FFMPEG,), (REAL_FFPROBE,)


def make_media(tmp_path, name: str, *args: str) -> str:
    path = str(tmp_path / name)
    done = subprocess.run([REAL_FFMPEG, "-loglevel", "error", "-y", *args, path], capture_output=True, timeout=120)
    if done.returncode != 0:
        pytest.skip("this ffmpeg can't make the fixture: " + done.stderr.decode()[:100])
    return path


def stage(work: str, path: str) -> str:
    target = os.path.join(work, "input")
    shutil.copy(path, target)
    return target


@needs_ffmpeg
def test_real_clip_with_sound(tmp_path, real, work):
    path = make_media(tmp_path, "clip.mp4", "-f", "lavfi", "-i", "testsrc=size=2000x1000:rate=10:duration=3",
                      "-f", "lavfi", "-i", "sine=frequency=440:duration=3", "-shortest", "-c:v", "mpeg4", "-c:a", "aac")
    result = readers.video_sample(stage(work, path), work, timeout=60)
    assert len(result["frames"]) == 6 and 2.5 < result["seconds"] < 3.5
    jpeg = base64.b64decode(result["frames"][0].split(",", 1)[1])
    assert jpeg[:3] == b"\xff\xd8\xff"
    from PIL import Image
    assert Image.open(io.BytesIO(jpeg)).size == (1568, 784)
    wav = wave.open(io.BytesIO(base64.b64decode(result["audio"])))
    assert (wav.getnchannels(), wav.getframerate(), wav.getsampwidth()) == (1, 16000, 2)
    assert 2.5 < wav.getnframes() / 16000 < 3.8
    assert not [name for name in os.listdir(work) if name.startswith("frame")]


@needs_ffmpeg
def test_real_clip_without_sound_small_picture_and_a_long_one(tmp_path, real, work):
    path = make_media(tmp_path, "silent.mkv", "-f", "lavfi", "-i", "testsrc=size=160x90:rate=5:duration=2", "-c:v", "mjpeg")
    result = readers.video_sample(stage(work, path), work, timeout=60)
    assert result["audio"] is None and result["frames"]
    from PIL import Image
    assert Image.open(io.BytesIO(base64.b64decode(result["frames"][0].split(",", 1)[1]))).size == (160, 90)
    long = make_media(tmp_path, "long.mkv", "-f", "lavfi", "-i", "testsrc=size=64x64:rate=1:duration=45", "-c:v", "mjpeg")
    with pytest.raises(ValueError) as error:
        readers.video_sample(stage(work, long), work, timeout=60)
    assert str(error.value) == readers.CLIP_TOO_LONG


@needs_ffmpeg
def test_real_recording_to_wav_and_a_sound_free_file(tmp_path, real, work):
    path = make_media(tmp_path, "tone.mp3", "-f", "lavfi", "-i", "sine=frequency=300:duration=2")
    target = readers.audio_to_wav(stage(work, path), work, max_bytes=10**7, timeout=60)
    with wave.open(target) as wav:
        assert (wav.getnchannels(), wav.getframerate(), wav.getsampwidth()) == (1, 16000, 2)
        assert 1.8 < wav.getnframes() / 16000 < 2.4
    silent = make_media(tmp_path, "silent.mkv", "-f", "lavfi", "-i", "testsrc=size=64x64:rate=5:duration=1", "-c:v", "mjpeg")
    with pytest.raises(ValueError) as error:
        readers.audio_to_wav(stage(work, silent), work, max_bytes=10**7, timeout=60)
    assert str(error.value) == readers.NO_SOUND
    with pytest.raises(ValueError) as error:
        readers.video_sample(stage(work, path), work, timeout=60)
    assert str(error.value) == readers.CLIP_NO_PICTURE


@needs_ffmpeg
def test_real_ffmpeg_never_follows_a_playlist(tmp_path, real, work):
    secret = tmp_path / "secret.wav"
    secret.write_bytes(wav_bytes(1.0))
    source = os.path.join(work, "input")
    open(source, "wb").write(f"ffconcat version 1.0\nfile '{secret}'\n".encode())
    with pytest.raises(ValueError):
        readers.audio_to_wav(source, work, max_bytes=10**7, timeout=30)
    open(source, "wb").write(f"RIFF\x00\x00\x00\x00WAVE".encode() + b"\0" * 8)
    with pytest.raises(ValueError):
        readers.audio_to_wav(source, work, max_bytes=10**7, timeout=30)


@needs_ffmpeg
def test_real_audio_job_on_linux_makes_windows(tmp_path, real, work, linux):
    path = make_media(tmp_path, "tone.wav", "-f", "lavfi", "-i", "sine=frequency=300:duration=3")
    data = open(path, "rb").read()
    result = attachment_child.audio("tone.wav", data, work)
    assert 2.5 < result["seconds"] < 3.5 and result["windows"]
