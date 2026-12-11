"""Text in pictures on Linux: what reaches the jailed reader and what comes back (no Tesseract here)."""
from __future__ import annotations

import asyncio
import io
import sys
import types

import pytest
from PIL import Image

from service import attachment_child, documents, hostplatform
from service.linux.voice import ocr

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
    folder = tmp_path / "models" / "ocr"
    folder.mkdir(parents=True)
    return folder


@pytest.fixture
def tesseract(monkeypatch):
    seen = {}

    class Reader:
        def __init__(self, **options):
            seen.update(options)

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return None

        def SetImage(self, picture):
            seen["size"] = picture.size

        def SetSourceResolution(self, _dpi):
            return None

        def GetTSVText(self, _page):
            return seen.get("tsv", TSV)
    module = types.SimpleNamespace(PyTessBaseAPI=Reader, PSM=types.SimpleNamespace(AUTO=3))
    monkeypatch.setitem(sys.modules, "tesserocr", module)
    return seen


def test_the_child_keeps_lines_and_drops_stains(home, tesseract):
    result = attachment_child.ocr("eng", jpeg(), str(home))
    assert result["text"] == "Total due:\n$42.10\n\nThanks" and 0.9 < result["confidence"] < 0.96
    assert tesseract["path"] == str(home) and tesseract["size"] == (800, 200)
    tesseract["tsv"] = ""
    assert attachment_child.ocr("eng", jpeg(), str(home)) == {"text": "", "confidence": 0.0}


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
    (TimeoutError(), "recognize_timeout"), (ValueError("x"), "recognize_failed"),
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
