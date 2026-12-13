"""Text in pictures on Linux: what reaches the jailed reader and what comes back (no Tesseract here)."""
from __future__ import annotations

import asyncio
import io
import subprocess
import sys
import time
import types

import pytest
from PIL import Image

from service import attachment_child, documents, hostplatform
from service.linux.voice import ocr, readers

TSV = ("5\t1\t1\t1\t1\t1\t0\t0\t1\t1\t96\tTotal\n5\t1\t1\t1\t1\t2\t0\t0\t1\t1\t90\tdue:\n"
       "5\t1\t1\t1\t2\t1\t0\t0\t1\t1\t94\t$42.10\n4\t1\t1\t1\t2\t0\t0\t0\t1\t1\t-1\t\n"
       "5\t1\t2\t1\t1\t1\t0\t0\t1\t1\t92\tThanks\n5\t1\t2\t1\t1\t2\t0\t0\t1\t1\t12\t~|\n")


def jpeg(size=(400, 100)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, "white").save(out, "JPEG")
    return out.getvalue()


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HARBOR_HOME", str(tmp_path))
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setitem(readers.PROGRAMS, "tesseract", (sys.executable,))
    folder = tmp_path / "models" / "ocr"
    folder.mkdir(parents=True)
    return folder


@pytest.fixture
def tesseract(monkeypatch):
    """Stands in for the program: keeps what it was given and prints `tsv`."""
    seen = {"tsv": TSV, "code": 0}

    def run(argv, pixels, _env):
        head, pixels = pixels.split(b"\n", 1)
        kind, width, height, _top = head.split()
        assert kind == b"P5" and len(pixels) == int(width) * int(height)
        seen.update(argv=argv, size=(int(width), int(height)))
        if seen["code"]:
            raise ValueError("That picture couldn't be read.")
        return seen["tsv"].encode()
    monkeypatch.setattr(attachment_child, "_tesseract", run)
    return seen


@pytest.mark.parametrize("program, answer", [
    ("import sys; sys.stdout.write(sys.stdin.read()[::-1])", b"cba"),
    ("import time; time.sleep(60)", None),                                   # stuck
    ("import sys\nwhile True: sys.stdout.write('x' * 65536)", None),        # endless
    ("import sys; sys.exit(1)", None)])
def test_tesseract_is_bounded_in_time_and_in_what_it_says(monkeypatch, program, answer):
    monkeypatch.setattr(attachment_child, "_OCR_TIMEOUT_S", 1.0)
    began = time.monotonic()
    try:
        said = attachment_child._tesseract([sys.executable, "-I", "-c", program], b"abc", {"PATH": "/usr/bin:/bin"})
    except ValueError as error:
        said = None
        assert "couldn't be read" in str(error)
    assert said == answer and time.monotonic() - began < 5


def test_the_child_keeps_lines_and_drops_stains(home, tesseract):
    result = attachment_child.ocr("eng", jpeg(), str(home))
    assert result["text"] == "Total due:\n$42.10\n\nThanks" and 0.9 < result["confidence"] < 0.96
    assert tesseract["size"] == (800, 200)
    assert tesseract["argv"][1:7] == ["stdin", "stdout", "--tessdata-dir", str(home), "-l", "eng"]
    tesseract["tsv"] = ""
    assert attachment_child.ocr("eng", jpeg(), str(home)) == {"text": "", "confidence": 0.0}
    tesseract["code"] = 1
    with pytest.raises(ValueError, match="couldn't be read"):
        attachment_child.ocr("eng", jpeg(), str(home))


def test_without_tesseract_each_place_says_so(home, tesseract, monkeypatch):
    (home / "eng.traineddata").write_bytes(b"x")
    monkeypatch.setitem(readers.PROGRAMS, "tesseract", ("/nowhere/tesseract",))
    with pytest.raises(ValueError, match="Install the tesseract-ocr package"):
        attachment_child.ocr("eng", jpeg(), str(home))
    with pytest.raises(ocr.OcrError, match="not_installed"):
        asyncio.run(ocr.recognize(jpeg()))
    assert not ocr.ready()


@pytest.mark.parametrize("languages", ["", "../eng", "eng+../x", "eng --psm 0", "a+b+c+d+e", "ENG"])
def test_the_child_takes_only_language_names(home, tesseract, languages):
    with pytest.raises(ValueError):
        attachment_child.ocr(languages, jpeg(), str(home))


def test_the_child_refuses_other_files_and_big_pictures(home, tesseract, monkeypatch):
    with pytest.raises(ValueError):
        attachment_child.ocr("eng", b"GIF89a", str(home))
    monkeypatch.setattr(attachment_child, "_OCR_MAX_SIDE", 300)
    with pytest.raises(ValueError):
        attachment_child.ocr("eng", jpeg(), str(home))
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    with pytest.raises(ValueError, match="Unknown job"):
        attachment_child.ocr("eng", jpeg((10, 10)), str(home))


def test_recognize_sends_the_picture_to_the_reader(home, monkeypatch):
    (home / "eng.traineddata").write_bytes(b"x")
    (home / "deu.traineddata").write_bytes(b"x")
    (home / "evil.traineddata").write_bytes(b"x")
    asked = []

    async def child(job, name, data, *, timeout, part=None):
        asked.append((job, name, timeout))
        return {"text": "Hallo", "confidence": 1.4}
    monkeypatch.setattr(documents, "run_attachment_child", child)
    assert asyncio.run(ocr.recognize(jpeg(), timeout=9)) == ("Hallo", 1.0)
    assert asked == [("ocr", "eng+deu", 9)]


@pytest.mark.parametrize("answer, code", [
    (ValueError(documents.TOO_SLOW), "recognize_timeout"), (ValueError("x"), "recognize_failed"),
    ({"text": 5, "confidence": 1}, "recognize_failed"), ({"text": "a", "confidence": float("nan")}, "recognize_failed")])
def test_failures_have_the_codes_the_callers_know(home, monkeypatch, answer, code):
    (home / "eng.traineddata").write_bytes(b"x")

    async def child(*_, **__):
        if isinstance(answer, Exception):
            raise answer
        return answer
    monkeypatch.setattr(documents, "run_attachment_child", child)
    with pytest.raises(ocr.OcrError) as failed:
        asyncio.run(ocr.recognize(jpeg()))
    assert str(failed.value) == code


def test_time_spent_waiting_for_another_document_is_not_slowness(home, monkeypatch):
    (home / "eng.traineddata").write_bytes(b"x")
    monkeypatch.setattr(documents, "_ONE_AT_A_TIME", type(documents._ONE_AT_A_TIME)(1))

    async def go():
        async with documents._ONE_AT_A_TIME:
            await ocr.recognize(jpeg(), timeout=0.1)
    with pytest.raises(ocr.OcrError, match="recognize_busy"):
        asyncio.run(go())


def test_what_is_refused_before_the_reader(home):
    for data, code in ((b"nope", "bad_image"), (b"\xff\xd8\xff" + bytes(ocr.MAX_BYTES), "too_large"),
                       (jpeg(), "not_downloaded")):
        with pytest.raises(ocr.OcrError) as failed:
            asyncio.run(ocr.recognize(data))
        assert str(failed.value) == code


def test_the_download_is_english_and_this_computers_language(home, monkeypatch):
    monkeypatch.setattr(ocr.locale, "getlocale", lambda: ("de_AT", "UTF-8"))
    assert [file.name for file in ocr.pack().files] == ["eng.traineddata", "deu.traineddata"]
    monkeypatch.setattr(ocr.locale, "getlocale", lambda: (None, None))
    made = ocr.pack()
    assert [file.name for file in made.files] == ["eng.traineddata"] and made.shared_folder
    assert all(file.url.startswith("https://") and len(file.sha256) == 64 for file in made.files)
