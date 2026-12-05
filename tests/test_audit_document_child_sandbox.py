"""The document and attachment reader children run under sandbox-exec (2026-11 security review).

They parse bytes from other people's mail with Pillow, pypdf and macOS's converters, and a
child of Harbor inherits its Full Disk Access and network. documents.run_child now starts
them under child_profile(): no network, no writes outside the call's own work directory,
no reads of keys, sign-ins or Harbor's data folder.

These run REAL children on small synthetic files (pure local, no model) and check that the
sandboxed result equals the unsandboxed one, and that a child cannot connect, write
outside its work directory or read Harbor's folder. Skipped where a sandbox can't be
applied (a test run that is itself sandboxed); there run_child keeps today's behaviour.
"""
from __future__ import annotations

import asyncio
import io
import json
import math
import os
import sys
import subprocess
import wave
from pathlib import Path

import pytest

from service import documents as D
from service.safety import shell_sandbox
from tests.test_documents import docx_bytes, pdf_with_text

SANDBOX = pytest.mark.skipif(not shell_sandbox.usable(), reason="a sandbox can't be applied here")


@pytest.fixture(autouse=True)
def fresh_self_test(monkeypatch, _reader_children_unsandboxed_off_macos):
    """Each test decides afresh whether this process's readers are sandboxed. The sandbox
    logic is on here on every host (the root conftest switches it off off macOS)."""
    monkeypatch.setattr(D, "CHILD_SANDBOX", True)
    monkeypatch.setattr(D, "_sandbox_ok", None)
    monkeypatch.setattr(D, "_skipped_roots_logged", set())


def run(coro):
    return asyncio.run(coro)


def both(monkeypatch, call):
    """(sandboxed result, unsandboxed result) of one real child call."""
    monkeypatch.setattr(D, "CHILD_SANDBOX", True)
    contained = run(call())
    monkeypatch.setattr(D, "CHILD_SANDBOX", False)
    plain = run(call())
    return contained, plain


def png_bytes() -> bytes:
    from PIL import Image, ImageDraw
    image = Image.new("RGB", (640, 400), "white")
    ImageDraw.Draw(image).text((20, 20), "Invoice 42", fill="black")
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


def wav_bytes(seconds: float = 2.0) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(16000)
        frames = bytearray()
        for i in range(int(16000 * seconds)):
            value = int(8000 * math.sin(2 * math.pi * 440 * i / 16000))
            frames += value.to_bytes(2, "little", signed=True)
        wav.writeframes(bytes(frames))
    return out.getvalue()


def test_the_child_command_is_wrapped_only_when_a_sandbox_applies(monkeypatch):
    argv = ["/usr/bin/python3", "-I", "-B", "-c", "pass"]
    monkeypatch.setattr(shell_sandbox, "usable", lambda: False)
    monkeypatch.setattr(D, "_already_sandboxed", lambda: False)
    with D.own_file():
        assert D._contained(argv, None) == argv
    with pytest.raises(ValueError):
        D._contained(argv, None)
    monkeypatch.setattr(D, "_sandbox_ok", None)
    monkeypatch.setattr(D, "_self_test", lambda: None)
    wrapped = D._contained(argv, "/tmp/work")
    assert wrapped[:2] == ["/usr/bin/sandbox-exec", "-p"] and wrapped[3:] == argv
    monkeypatch.setattr(D, "CHILD_SANDBOX", False)
    assert D._contained(argv, None) == argv


def test_the_profile_denies_network_writes_and_key_reads(tmp_path):
    from service.paths import MOE_DIR
    profile = D.child_profile(str(tmp_path))
    assert "(deny network*)" in profile and "(deny file-write*)" in profile
    allowed = next(line for line in profile.splitlines() if line.startswith("(allow file-write*"))
    assert str(tmp_path) in allowed and str(MOE_DIR) not in allowed
    denied = next(line for line in profile.splitlines() if line.startswith("(deny file-read*"))
    for root in (str(MOE_DIR), "/.ssh", "/.npmrc", "/Library/Keychains", "/Library/Mail", "/.omlx"):
        assert root in denied, root


@SANDBOX
@pytest.mark.parametrize("name,data", [
    ("notes.txt", b"Rent is due on the first of the month.\n"),
    ("Lease.pdf", pdf_with_text("Tenancy starts 1 March")),
    ("Lease.docx", docx_bytes("Tenancy starts 1 March")),
    ("letter.rtf", b"{\\rtf1\\ansi {\\b Hello} from an RTF letter.}"),
])
def test_document_text_is_the_same_inside_the_sandbox(name, data, monkeypatch):
    contained, plain = both(monkeypatch, lambda: D.extract_async(name, data, timeout=30))
    assert contained == plain and contained[0].strip()


@SANDBOX
@pytest.mark.parametrize("job,name,make", [
    ("inspect", "invoice.png", png_bytes),
    ("tiles", "invoice.png", png_bytes),
    ("ocr_images", "invoice.png", png_bytes),
    ("audio", "memo.wav", wav_bytes),
])
def test_attachment_jobs_are_the_same_inside_the_sandbox(job, name, make, monkeypatch):
    data = make()
    contained, plain = both(monkeypatch, lambda: D.run_attachment_child(job, name, data, timeout=30))
    assert contained == plain and "error" not in contained


@SANDBOX
def test_a_heic_picture_still_goes_through_sips_inside_the_sandbox(monkeypatch, tmp_path):
    source, heic = tmp_path / "in.png", tmp_path / "photo.heic"
    source.write_bytes(png_bytes())
    made = subprocess.run(["/usr/bin/sips", "-s", "format", "heic", str(source), "--out", str(heic)],
                          capture_output=True, timeout=30)
    if made.returncode != 0 or not heic.exists():
        pytest.skip("sips can't write HEIC here")
    data = heic.read_bytes()
    contained, plain = both(monkeypatch, lambda: D.run_attachment_child("tiles", "photo.heic", data, timeout=30))
    assert contained == plain and "error" not in contained


_PROBE = ("import sys, json, socket; sys.stdin.buffer.read(); out = {}\n"
          "def attempt(key, fn):\n"
          "    try:\n"
          "        fn(); out[key] = 'ok'\n"
          "    except OSError as e:\n"
          "        out[key] = type(e).__name__ + ':' + str(e.errno)\n"
          "attempt('net', lambda: socket.create_connection(('127.0.0.1', 9), timeout=2))\n"
          "attempt('dns', lambda: socket.getaddrinfo('example.com', 443))\n"
          "attempt('outside', lambda: open(sys.argv[1], 'w').write('x'))\n"
          "attempt('inside', lambda: open(sys.argv[2], 'w').write('x'))\n"
          "attempt('harbor', lambda: open(sys.argv[3]).read())\n"
          "print(json.dumps({'text': json.dumps(out)}))\n")


def probe(argv, work):
    async def go():
        token = D._WORKDIR.set(str(work))
        try:
            return await D.run_child(_PROBE, argv, b"", timeout=20)
        finally:
            D._WORKDIR.reset(token)
    return json.loads(run(go())["text"])


@SANDBOX
def test_inside_the_sandbox_a_child_cannot_connect_write_outside_or_read_harbor(monkeypatch, tmp_path):
    from service.paths import MOE_DIR
    work, outside = tmp_path / "work", tmp_path / "escape.txt"
    work.mkdir()
    secret = MOE_DIR / "child-sandbox-probe.txt"
    secret.parent.mkdir(parents=True, exist_ok=True)
    secret.write_text("private")
    argv = [str(outside), str(work / "ok.txt"), str(secret)]
    monkeypatch.setattr(D, "CHILD_SANDBOX", True)
    seen = probe(argv, work)
    assert seen["net"] == "PermissionError:1", seen          # EPERM from the kernel, not a refused port
    assert seen["dns"] != "ok", seen
    assert seen["outside"].startswith("PermissionError") and not outside.exists(), seen
    assert seen["inside"] == "ok" and (work / "ok.txt").read_text() == "x", seen
    assert seen["harbor"].startswith("PermissionError"), seen
    # The same child unsandboxed: the write and the read work, so the sandbox is what refused them.
    (work / "ok.txt").unlink()
    monkeypatch.setattr(D, "CHILD_SANDBOX", False)
    seen = probe(argv, work)
    assert seen["outside"] == "ok" and seen["harbor"] == "ok" and seen["net"] != "PermissionError:1", seen
    outside.unlink()
    secret.unlink()


def test_without_a_sandbox_only_the_persons_own_file_is_read_and_it_is_logged_once(monkeypatch, caplog):
    monkeypatch.setattr(shell_sandbox, "usable", lambda: False)
    monkeypatch.setattr(D, "_already_sandboxed", lambda: False)
    with caplog.at_level("WARNING", logger="service.documents"):
        with D.own_file():
            assert D._contained(["x"], None) == ["x"]
            assert D._contained(["x"], None) == ["x"]
        # Someone else's file (the default: a mail attachment, a download) is refused.
        with pytest.raises(ValueError) as refused:
            D._contained(["x"], None)
        assert str(refused.value) == D.NO_SANDBOX_FOR_OTHERS
    assert sum("without a sandbox" in r.getMessage() for r in caplog.records) == 1
    with D.own_file():
        text, _ = run(D.extract_async("notes.txt", b"plain words", timeout=20))
    assert text == "plain words"
    with pytest.raises(ValueError) as refused:
        run(D.run_attachment_child("inspect", "invoice.pdf", b"%PDF-1.4", timeout=20))
    assert str(refused.value) == D.NO_SANDBOX_FOR_OTHERS
    # Harbor itself sandboxed (Simulation QA, an App Sandbox build): the child inherits it.
    monkeypatch.setattr(D, "_already_sandboxed", lambda: True)
    assert D._contained(["x"], None) == ["x"]


def test_the_sandboxed_check_answers_without_failing():
    assert D._already_sandboxed() in (True, False)


@SANDBOX
def test_a_profile_the_reader_cannot_start_under_falls_back_once_for_own_files(monkeypatch, caplog):
    monkeypatch.setattr(D, "child_profile", lambda workdir=None: "(version 1)\n(deny default)\n")
    monkeypatch.setattr(D, "_already_sandboxed", lambda: False)
    with caplog.at_level("WARNING", logger="service.documents"):
        with D.own_file():
            text, _ = run(D.extract_async("notes.txt", b"still read", timeout=20))
            assert run(D.extract_async("Lease.pdf", pdf_with_text("Tenancy starts 1 March"), timeout=30))[0]
        with pytest.raises(ValueError) as refused:
            run(D.extract_async("Lease.pdf", pdf_with_text("Tenancy starts 1 March"), timeout=30))
    assert str(refused.value) == D.NO_SANDBOX_FOR_OTHERS
    assert text == "still read" and D._sandbox_ok is False
    assert sum("could not start inside the sandbox" in r.getMessage() for r in caplog.records) == 1


def _top_level_file() -> Path:
    return next(p for p in sorted(Path(D._ROOT).iterdir()) if p.is_file() and not p.name.startswith("."))


@SANDBOX
def test_an_interpreter_under_a_denied_root_still_starts_and_the_rest_stays_denied(monkeypatch, caplog):
    # The interpreter's own base prefix IS a denied root (left readable, logged), and the
    # backend folder CONTAINS the service package the child imports (carved out exactly).
    from service.safety import read_denials
    base, backend = Path(os.path.realpath(sys.base_prefix)), Path(D._ROOT)
    real_roots = read_denials.denied_read_roots
    monkeypatch.setattr(read_denials, "denied_read_roots", lambda: [*real_roots(), base, backend])
    with caplog.at_level("WARNING", logger="service.documents"):
        profile = D.child_profile(None)
    lines = profile.splitlines()
    deny = next(i for i, line in enumerate(lines) if line.startswith("(deny file-read*"))
    allow = next(i for i, line in enumerate(lines) if line.startswith("(allow file-read* "))
    assert allow > deny                                        # SBPL: the later rule wins
    assert f'(subpath "{backend}")' in lines[deny] and f'(subpath "{base}")' not in lines[deny]
    assert f'(subpath "{backend / "service"}")' in lines[allow]
    assert any(str(base) in r.getMessage() for r in caplog.records)

    for name, data in (("notes.txt", b"Rent is due on the first.\n"),
                       ("Lease.pdf", pdf_with_text("Tenancy starts 1 March")),
                       ("Lease.docx", docx_bytes("Tenancy starts 1 March"))):
        contained, plain = both(monkeypatch, lambda: D.extract_async(name, data, timeout=30))
        assert contained == plain and contained[0].strip(), name
    monkeypatch.setattr(D, "CHILD_SANDBOX", True)
    assert D._sandbox_ok is True                               # the self-test passed under this profile

    # Outside the carved paths the backend folder is still unreadable.
    code = ("import sys, json; sys.stdin.buffer.read()\n"
            "try:\n    open(sys.argv[1]).read(); seen = 'ok'\n"
            "except OSError as e:\n    seen = type(e).__name__\n"
            "print(json.dumps({'text': seen}))\n")
    seen = run(D.run_child(code, [str(_top_level_file())], b"", timeout=20))["text"]
    assert seen == "PermissionError", seen


def test_ask_marks_the_persons_own_document_and_picture(monkeypatch):
    """Ask's attached document and picture are the person's own (documents.own_file);
    every other reader call (mail attachments, downloads) is someone else's by default."""
    from service import vision
    seen = []

    async def extract(name, data, **kw):
        seen.append(("document", D._OWN_FILE.get()))
        return "short text", False

    async def child(job, name, data, **kw):
        seen.append((job, D._OWN_FILE.get()))
        return {}

    async def answer(prompt, name, text, **kw):
        return "answered"
    monkeypatch.setattr(D, "extract_async", extract)
    monkeypatch.setattr(D, "answer_text", answer)
    monkeypatch.setattr(D, "run_attachment_child", child)
    import base64 as b64
    document = {"name": "notes.txt", "data": b64.b64encode(b"short text").decode()}
    assert run(D.answer_request("Summarize", document, client=object(), model="m")) == "answered"
    big = io.BytesIO()
    from PIL import Image
    Image.new("RGB", (vision.TILE_WHEN_SIDE + 10, 40), "white").save(big, "PNG")
    url = "data:image/png;base64," + b64.b64encode(big.getvalue()).decode()
    run(vision.expand_picture(url))
    assert seen == [("document", True), ("tiles", True)]
    assert D._OWN_FILE.get() is False
