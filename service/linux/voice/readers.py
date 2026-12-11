"""Linux readers for documents, recordings and video clips. Runs inside the sandboxed reader child.

service/document_extract.py sends the old word-processor formats here (odt, rtf, Word 2003 XML, doc)
and service/attachment_child.py sends the `audio` conversion and the `video` job here. Everything
comes from someone else's file, so:
- Nothing is shelled out: every program is started from an argument list with an absolute path taken
  from PROGRAMS (never found on PATH), with no input, in its own process group that is killed whole
  at the deadline, and with its error text captured to a small limit and never shown to the person.
- A file name from the person never reaches a program: the child writes the bytes to a name of its own.
- ffmpeg and ffprobe are told the container (-f, chosen from the first bytes out of a short list) and
  `-protocol_whitelist file,pipe`, so a playlist or concat file inside an upload cannot name another
  file or a network address. Anything not recognised is refused before a program starts.
- XML is read with expat and a document type declaration, which is how entity bombs are made, is refused.
  An odt goes through document_extract.zip_guard first, like docx.
- Every failure is a ValueError with a plain sentence for the person.
Standard library only (document_extract is this project's own module). Pictures in HEIC and RAW are
not read on Linux.
"""
from __future__ import annotations

import base64
import json
import math
import os
import re
import shutil
import signal
import struct
import subprocess
import tempfile
import time
import zipfile
from io import BytesIO
from pathlib import Path
from xml.parsers import expat

from service import document_extract as extract

# Where each program may be. The first existing, executable path is used; tests replace this table.
PROGRAMS: dict[str, tuple[str, ...]] = {
    "ffmpeg": ("/usr/bin/ffmpeg",),
    "ffprobe": ("/usr/bin/ffprobe",),
    "soffice": ("/usr/bin/soffice", "/usr/lib/libreoffice/program/soffice"),
    "tesseract": ("/usr/bin/tesseract",),
}
_ENV = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"}
_STDERR_KEEP = 16 * 1024       # what is read back of a program's error text
_CAPTURE_LIMIT = 1024 * 1024   # a program that writes more than this to stdout or stderr is killed
_POLL_S = 0.03

SOFFICE_TIMEOUT_S = 35.0       # under documents' 45 s for a whole document
RTF_MAX_DEPTH = 5000           # real documents nest a few dozen groups
ODT_REPEAT_MAX = 1000

AUDIO_RATE = 16000
CLIP_MAX_SECONDS = 30.0
CLIP_SLACK_SECONDS = 0.5
CLIP_MAX_FRAMES = 8
CLIP_MAX_SIDE = 1568
FRAME_MAX_BYTES = 8 * 1024 * 1024

SAVE_AS_DOCX = "Harbor can't read old .doc files. Save it as .docx and try again."
NOT_INSTALLED = ("Harbor can't read recordings or video on this computer because ffmpeg isn't installed. "
                 "Install the ffmpeg package and try again.")
NO_TESSERACT = ("Harbor can't read text in pictures because Tesseract isn't installed. "
                "Install the tesseract-ocr package (tesseract on Fedora and Arch) and try again.")
NO_SOUND = "That file has no sound Harbor can read."
NO_CODEC = "That file needs codecs your system lacks. A fuller ffmpeg package may add them."
AUDIO_UNREADABLE = "That recording couldn't be read."
CLIP_UNREADABLE = "That clip couldn't be read."
CLIP_NO_PICTURE = "Harbor couldn't find any video frames in that clip."
CLIP_TOO_LONG = "That clip is longer than 30 seconds. Harbor can read clips up to 30 seconds."


# --- running a program ------------------------------------------------------------

def _program(name: str) -> str | None:
    for path in PROGRAMS.get(name, ()):
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return None


class _Ran:
    """How a program ended: exit code, bytes it wrote, a little of its error text (lower case), and why it was stopped."""
    returncode = 0
    stdout = b""
    stderr = ""
    timed_out = False
    cut = False


def _run(argv: list[str], workdir: str, *, timeout: float, watch: str | None = None,
         max_bytes: int | None = None) -> _Ran:
    """Run `argv`, wait at most `timeout` seconds. With `watch`, stop it (cut=True) once that file passes `max_bytes`."""
    ran = _Ran()
    env = dict(_ENV, HOME=workdir, TMPDIR=workdir)
    try:
        with tempfile.TemporaryFile(dir=workdir) as out, tempfile.TemporaryFile(dir=workdir) as err:
            child = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=err, env=env,
                                     cwd=workdir, start_new_session=True)
            deadline = time.monotonic() + max(0.1, timeout)
            try:
                while child.poll() is None:
                    if watch and max_bytes is not None:
                        try:
                            if os.stat(watch).st_size > max_bytes:
                                ran.cut = True
                                break
                        except OSError:
                            pass
                    if os.fstat(out.fileno()).st_size > _CAPTURE_LIMIT or os.fstat(err.fileno()).st_size > _CAPTURE_LIMIT:
                        ran.timed_out = True       # a runaway writer is stopped like a stuck one
                        break
                    if time.monotonic() > deadline:
                        ran.timed_out = True
                        break
                    time.sleep(_POLL_S)
            finally:
                try:
                    os.killpg(child.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError, OSError):
                    pass
                child.wait()
            ran.returncode = child.returncode
            out.seek(0)
            ran.stdout = out.read(_CAPTURE_LIMIT)
            err.seek(0)
            ran.stderr = err.read(_STDERR_KEEP).decode("utf-8", "replace").lower()
    except OSError:
        raise ValueError(AUDIO_UNREADABLE) from None
    return ran


_NO_CODEC = re.compile(r"(decoder|encoder|codec)[^\n]{0,80}not found|unknown (decoder|encoder)|unsupported codec"
                       r"|could not find codec parameters")
_NO_STREAM = re.compile(r"does not contain any stream|matches no streams|no audio")


# --- what a media file is ---------------------------------------------------------

_PICTURE_BRANDS = {b"heic", b"heix", b"hevc", b"heim", b"heis", b"mif1", b"msf1", b"avif", b"avis"}


def _container(path: str) -> str:
    """The ffmpeg format name for a file from its first bytes, or ValueError when it is not one of the allowed kinds."""
    try:
        with open(path, "rb") as stream:
            head = stream.read(16)
    except OSError:
        raise ValueError(AUDIO_UNREADABLE) from None
    if head[4:8] == b"ftyp" and head[8:12] not in _PICTURE_BRANDS:
        return "mov"                                    # mp4, m4a, 3gp, mov
    if head[:4] == b"\x1a\x45\xdf\xa3":
        return "matroska"                               # mkv, webm
    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return "wav"
    if head[:4] == b"RIFF" and head[8:12] == b"AVI ":
        return "avi"
    if head[:4] == b"FORM" and head[8:12] in (b"AIFF", b"AIFC"):
        return "aiff"
    if head[:4] == b"caff":
        return "caf"
    if head[:4] == b"OggS":
        return "ogg"
    if head[:4] == b"fLaC":
        return "flac"
    if head[:5] == b"#!AMR":
        return "amr"
    if head[:3] == b"ID3":
        return "mp3"
    if len(head) >= 3 and head[0] == 0xFF and head[1] & 0xE0 == 0xE0:
        if head[1] & 0xF6 == 0xF0 and (head[2] >> 2) & 0xF < 13:
            return "aac"                                # an ADTS frame: layer bits 00
        if head[1] & 0x18 != 0x08 and head[1] & 0x06 != 0 and head[2] >> 4 != 0xF and (head[2] >> 2) & 3 != 3:
            return "mp3"
    raise ValueError(AUDIO_UNREADABLE)


def _input_args(fmt: str, source: str) -> list[str]:
    return ["-protocol_whitelist", "file,pipe", "-f", fmt, "-i", "file:" + source]


def _failure(ran: _Ran, unreadable: str) -> ValueError:
    """The plain sentence for a program that failed. Its own error text only picks which one."""
    if _NO_CODEC.search(ran.stderr):
        return ValueError(NO_CODEC)
    if _NO_STREAM.search(ran.stderr):
        return ValueError(NO_SOUND)
    return ValueError(unreadable)


# --- recordings -------------------------------------------------------------------

def audio_to_wav(source: str, workdir: str, *, max_bytes: int, timeout: float) -> str:
    """The path of `<workdir>/output.wav`: `source` as 16 kHz mono 16-bit PCM.

    ffmpeg is stopped once the output passes `max_bytes` and what it had written is kept, so the caller
    can tell a cut file by its size (larger than max_bytes). At `timeout` it is stopped and the file is
    refused, like a converter that never finished. `source` must be a file the caller wrote in `workdir`.
    """
    ffmpeg = _program("ffmpeg")
    if not ffmpeg:
        raise ValueError(NOT_INSTALLED)
    fmt = _container(source)
    target = os.path.join(workdir, "output.wav")
    try:
        os.unlink(target)
    except OSError:
        pass
    argv = [ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", *_input_args(fmt, source),
            "-vn", "-ac", "1", "-ar", str(AUDIO_RATE), "-c:a", "pcm_s16le", "-f", "wav", "-y", target]
    ran = _run(argv, workdir, timeout=timeout, watch=target, max_bytes=max_bytes)
    if ran.timed_out:
        raise ValueError(AUDIO_UNREADABLE)
    if not ran.cut and ran.returncode != 0:
        raise _failure(ran, AUDIO_UNREADABLE)
    if not os.path.isfile(target):
        raise ValueError(NO_SOUND if ran.returncode == 0 else AUDIO_UNREADABLE)
    return target


# --- video clips ------------------------------------------------------------------

def frame_times(duration: float, count: int = CLIP_MAX_FRAMES) -> list[float]:
    """The middle of each of `n` equal slices of the clip, n = about one frame per half second, 1 to `count`."""
    if not math.isfinite(duration) or duration <= 0 or count <= 0:
        return []
    n = min(count, max(1, int(duration / 0.5)))
    return [(i + 0.5) * duration / n for i in range(n)]


def wav_header(data_bytes: int) -> bytes:
    """The 44-byte header of 16 kHz mono 16-bit little-endian PCM."""
    return (b"RIFF" + struct.pack("<I", 36 + data_bytes) + b"WAVEfmt " +
            struct.pack("<IHHIIHH", 16, 1, 1, AUDIO_RATE, AUDIO_RATE * 2, 2, 16) +
            b"data" + struct.pack("<I", data_bytes))


def _pcm(raw: bytes, cap: int) -> bytes:
    """The samples of a WAV that ffmpeg wrote, found by walking its chunks, at most `cap` bytes."""
    if raw[:4] != b"RIFF" or raw[8:12] != b"WAVE":
        return b""
    pos, ok = 12, False
    for _ in range(64):
        if pos + 8 > len(raw):
            return b""
        kind, size = raw[pos:pos + 4], struct.unpack_from("<I", raw, pos + 4)[0]
        body = pos + 8
        if kind == b"fmt " and size >= 16:
            tag, channels, rate, _, _, bits = struct.unpack_from("<HHIIHH", raw, body)
            ok = tag in (1, 0xFFFE) and (channels, rate, bits) == (1, AUDIO_RATE, 16)
        elif kind == b"data":
            left = len(raw) - body
            length = left if size in (0, 0xFFFFFFFF) or size > left else size
            return raw[body:body + min(length, cap) // 2 * 2] if ok else b""
        pos = body + size + (size & 1)
    return b""


def video_sample(source: str, workdir: str, *, timeout: float) -> dict:
    """What the model takes from a short clip: {"frames": [...], "seconds": float, "audio": str | None}.

    Same fields the Mac app sends in the request's `video` object, so the result can be forwarded as is:
    - `frames`: up to 8 JPEG data URLs ("data:image/jpeg;base64,..."), each at most 1568 px on its longest
      side (never enlarged, turned upright), taken at frame_times(seconds), in order. A frame that does not
      decode is skipped.
    - `seconds`: the clip's length. Over 30.5 s is refused (CLIP_TOO_LONG) before any frame is decoded.
    - `audio`: the soundtrack as base64 of a 16 kHz mono 16-bit WAV, at most seconds + 0.5 s (30.5 s at
      most), or None when there is no sound or it can't be decoded.
    `source` must be a file the caller wrote in `workdir`. `timeout` covers the whole call.
    """
    ffmpeg, ffprobe = _program("ffmpeg"), _program("ffprobe")
    if not ffmpeg or not ffprobe:
        raise ValueError(NOT_INSTALLED)
    fmt = _container(source)
    deadline = time.monotonic() + timeout

    def left() -> float:
        return deadline - time.monotonic()

    probe = _run([ffprobe, "-v", "error", "-protocol_whitelist", "file,pipe", "-f", fmt,
                  "-show_entries", "format=duration:stream=codec_type,width,height,duration",
                  "-of", "json", "file:" + source], workdir, timeout=min(15.0, max(0.5, left())))
    if probe.timed_out or probe.returncode != 0:
        raise _failure(probe, CLIP_UNREADABLE) if not probe.timed_out else ValueError(CLIP_UNREADABLE)
    try:
        info = json.loads(probe.stdout.decode("utf-8", "replace"))
        streams = [s for s in (info.get("streams") or [])[:64] if isinstance(s, dict)]
        seconds = _number((info.get("format") or {}).get("duration"))
        if seconds is None:
            seconds = max([d for d in (_number(s.get("duration")) for s in streams) if d is not None], default=None)
    except (ValueError, AttributeError, TypeError):
        raise ValueError(CLIP_UNREADABLE) from None
    if seconds is None or seconds <= 0:
        raise ValueError(CLIP_UNREADABLE)
    if seconds > CLIP_MAX_SECONDS + CLIP_SLACK_SECONDS:
        raise ValueError(CLIP_TOO_LONG)
    if not any(s.get("codec_type") == "video" and _number(s.get("width")) and _number(s.get("height"))
               for s in streams):
        raise ValueError(CLIP_NO_PICTURE)

    scale = f"scale='min({CLIP_MAX_SIDE},iw)':'min({CLIP_MAX_SIDE},ih)':force_original_aspect_ratio=decrease"
    frames: list[str] = []
    codec_missing = False
    for index, at in enumerate(frame_times(seconds)):
        if left() <= 0:
            break
        target = os.path.join(workdir, f"frame{index}.jpg")
        ran = _run([ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-protocol_whitelist", "file,pipe",
                    "-f", fmt, "-ss", f"{at:.3f}", "-i", "file:" + source, "-map", "0:v:0", "-frames:v", "1",
                    "-vf", scale, "-q:v", "4", "-update", "1", "-f", "image2", "-y", target],
                   workdir, timeout=min(20.0, max(0.5, left())), watch=target, max_bytes=FRAME_MAX_BYTES)
        codec_missing = codec_missing or bool(_NO_CODEC.search(ran.stderr))
        try:
            if ran.returncode == 0 and not ran.cut and not ran.timed_out:
                jpeg = Path(target).read_bytes()
                if jpeg[:3] == b"\xff\xd8\xff" and len(jpeg) <= FRAME_MAX_BYTES:
                    frames.append("data:image/jpeg;base64," + base64.b64encode(jpeg).decode("ascii"))
        except OSError:
            pass
        finally:
            try:
                os.unlink(target)
            except OSError:
                pass
    if not frames:
        raise ValueError(NO_CODEC if codec_missing else CLIP_NO_PICTURE)

    sound = None
    if any(s.get("codec_type") == "audio" for s in streams) and left() > 0:
        length = min(seconds, CLIP_MAX_SECONDS) + CLIP_SLACK_SECONDS
        cap = int(length * AUDIO_RATE * 2)
        target = os.path.join(workdir, "clip.wav")
        ran = _run([ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", *_input_args(fmt, source),
                    "-vn", "-ac", "1", "-ar", str(AUDIO_RATE), "-c:a", "pcm_s16le", "-t", f"{length:.3f}",
                    "-f", "wav", "-y", target],
                   workdir, timeout=min(20.0, max(0.5, left())), watch=target, max_bytes=cap + 8192)
        try:
            if ran.returncode == 0 or ran.cut:
                pcm = _pcm(Path(target).read_bytes()[:cap + 8192], cap)
                if pcm:
                    sound = base64.b64encode(wav_header(len(pcm)) + pcm).decode("ascii")
        except OSError:
            pass
    return {"frames": frames, "seconds": round(seconds, 3), "audio": sound}


def _number(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


# --- documents --------------------------------------------------------------------

class _Full(Exception):
    """The text cap was reached."""


class _Out:
    """Text with separators held back until something follows, so a row never ends in a tab or a cell in a newline."""

    def __init__(self, limit: int | None = None):
        self.parts: list[str] = []
        self.size = 0
        # One more than the largest cap, so extract_text still sees that the text was cut.
        self.limit = (extract.LARGE_TEXT_CHARS if limit is None else limit) + 1
        self.sep = ""
        self.cells = 0               # open table cells (a paragraph inside one ends with a space)
        self.last_blank = True

    def write(self, text: str) -> None:
        if not text:
            return
        text = text[:max(0, self.limit - self.size) + 1]       # one long run can't overshoot the cap
        if self.sep and self.parts:
            self.parts.append(self.sep)
            self.size += len(self.sep)
        self.sep = ""
        self.parts.append(text)
        self.size += len(text)
        self.last_blank = text[-1].isspace()
        if self.size > self.limit:
            raise _Full

    def end_paragraph(self) -> None:
        self.sep = " " if self.cells else "\n"

    def cell_gap(self) -> None:
        self.sep = self.sep + "\t" if self.sep and set(self.sep) == {"\t"} else "\t"

    def row_gap(self) -> None:
        self.sep = "\n"

    def text(self) -> str:
        return re.sub(r"\n{3,}", "\n\n", "".join(self.parts)).strip()


def _refuse_dtd(*_args) -> None:
    raise ValueError(extract.TOO_COMPLEX)


def _parse_xml(raw: bytes, start, end, chars) -> None:
    """Walk an XML document with expat. A document type declaration or entity is refused."""
    parser = expat.ParserCreate(namespace_separator="}")
    parser.buffer_text = True
    parser.StartDoctypeDeclHandler = _refuse_dtd
    parser.EntityDeclHandler = _refuse_dtd
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = chars
    try:
        parser.Parse(raw, True)
    except expat.ExpatError:
        raise ValueError(extract.DAMAGED) from None


_TEXT = "urn:oasis:names:tc:opendocument:xmlns:text:1.0}"
_TABLE = "urn:oasis:names:tc:opendocument:xmlns:table:1.0}"
_OFFICE = "urn:oasis:names:tc:opendocument:xmlns:office:1.0}"
_ODT_SKIP = {_OFFICE + "annotation", _TEXT + "tracked-changes", _OFFICE + "automatic-styles",
             _OFFICE + "font-face-decls", _OFFICE + "scripts"}
_ODT_PARAGRAPH = {_TEXT + "p", _TEXT + "h"}
_ODT_CELL = {_TABLE + "table-cell", _TABLE + "covered-table-cell"}


def _odt(data: bytes) -> str:
    extract.zip_guard(data)
    try:
        with zipfile.ZipFile(BytesIO(data)) as archive:
            names = set(archive.namelist())
            if "META-INF/manifest.xml" in names and b"encryption-data" in archive.read("META-INF/manifest.xml")[:1 << 20]:
                raise ValueError(extract.LOCKED)
            if "content.xml" not in names:
                raise ValueError(extract.DAMAGED)
            raw = archive.read("content.xml")
    except (zipfile.BadZipFile, EOFError, NotImplementedError, KeyError):
        raise ValueError(extract.DAMAGED) from None
    out = _Out()
    state = {"skip": 0, "para": 0, "bullet": False}

    def start(tag, attrs):
        if state["skip"] or tag in _ODT_SKIP:
            state["skip"] += 1
        elif tag in _ODT_PARAGRAPH:
            state["para"] += 1
            if state["bullet"]:
                state["bullet"] = False
                out.write("- ")
        elif tag == _TEXT + "tab":
            out.write("\t")
        elif tag == _TEXT + "line-break":
            out.write("\n")
        elif tag == _TEXT + "s":
            try:
                out.write(" " * max(1, min(int(attrs.get(_TEXT + "c", "1")), ODT_REPEAT_MAX)))
            except ValueError:
                out.write(" ")
        elif tag == _TEXT + "list-item":
            state["bullet"] = True
        elif tag in _ODT_CELL:
            out.cells += 1

    def end(tag):
        if state["skip"]:
            state["skip"] -= 1
        elif tag in _ODT_PARAGRAPH:
            state["para"] -= 1
            out.end_paragraph()
        elif tag in _ODT_CELL:
            out.cells -= 1
            out.cell_gap()
        elif tag in (_TABLE + "table-row", _TABLE + "table"):
            out.row_gap()

    def chars(text):
        if state["skip"] or not state["para"]:
            return
        text = re.sub(r"[ \t\r\n]+", " ", text)      # the file's own line breaks and indents are one space
        if text.startswith(" ") and (out.last_blank or out.sep):
            text = text[1:]
        out.write(text)

    try:
        _parse_xml(raw, start, end, chars)
    except _Full:
        pass
    return out.text()


_WORDML_NAMESPACES = ("http://schemas.microsoft.com/office/word/2003/wordml}",
                      "http://schemas.openxmlformats.org/wordprocessingml/2006/main}")
# Properties, style tables and instructions hold no text for the reader (and a w:tab inside w:tabs is a stop, not a tab).
_WORDML_SKIP = {"pPr", "rPr", "tblPr", "trPr", "tcPr", "sectPr", "tabs", "styles", "fonts", "lists", "binData",
                "docPr", "instrText", "delText"}


def _wordml(data: bytes) -> str:
    out = _Out()
    state = {"skip": 0, "t": 0}

    def local(tag):
        for prefix in _WORDML_NAMESPACES:
            if tag.startswith(prefix):
                return tag[len(prefix):]
        return ""

    def start(tag, attrs):
        name = local(tag)
        if state["skip"] or name in _WORDML_SKIP:
            state["skip"] += 1
        elif name == "t":
            state["t"] += 1
        elif name == "tab":
            out.write("\t")
        elif name in ("br", "cr"):
            out.write("\n")
        elif name == "tc":
            out.cells += 1

    def end(tag):
        name = local(tag)
        if state["skip"]:
            state["skip"] -= 1
        elif name == "t":
            state["t"] -= 1
        elif name == "p":
            out.end_paragraph()
        elif name == "tc":
            out.cells -= 1
            out.cell_gap()
        elif name in ("tr", "tbl"):
            out.row_gap()

    def chars(text):
        if state["t"] and not state["skip"]:
            out.write(text)

    try:
        _parse_xml(data, start, end, chars)
    except _Full:
        pass
    return out.text()


# RTF: tokens are read one at a time with the groups kept on a list, so nesting costs a list slot, not a stack frame.
_RTF_TOKEN = re.compile(rb"\\([A-Za-z]{1,32})(-?[0-9]{1,10})? ?|\\'([0-9A-Fa-f]{2})|\\([^A-Za-z'])|([{}])"
                        rb"|([^\\{}\r\n]+)|[\r\n]+")
# Destinations that hold no body text: tables of fonts and colours, styles, document info, pictures,
# embedded objects, headers and footers, field instructions.
_RTF_SKIP = frozenset(w.encode() for w in (
    "fonttbl", "colortbl", "stylesheet", "info", "pict", "object", "listtable", "listoverridetable", "rsidtbl",
    "themedata", "datastore", "colorschememapping", "latentstyles", "generator", "template", "fldinst", "xmlnstbl",
    "header", "headerl", "headerr", "headerf", "footer", "footerl", "footerr", "footerf", "filetbl", "revtbl"))
_RTF_CHARS = {b"emdash": "—", b"endash": "–", b"bullet": "•", b"lquote": "‘", b"rquote": "’",
              b"ldblquote": "“", b"rdblquote": "”", b"tab": "\t", b"line": "\n", b"enspace": " ",
              b"emspace": " ", b"~": " ", b"_": "-", b"\\": "\\", b"{": "{", b"}": "}"}
_RTF_CODEPAGES = {b"mac": "mac_roman", b"pc": "cp437", b"pca": "cp850", b"ansi": "cp1252"}
_RTF_SYMBOL_ENDS = {b"\r": "par", b"\n": "par"}


def _codec(number: int) -> str:
    name = "mac_roman" if number == 10000 else f"cp{number}"
    try:
        "".encode(name)
        return name
    except LookupError:
        return "cp1252"


def _rtf(data: bytes) -> str:
    if not data.lstrip()[:5] == b"{\\rtf":
        raise ValueError(extract.DAMAGED)
    out = _Out()
    stack: list[tuple[bool, int]] = []
    skipping, unicode_skip, first = False, 1, False
    codepage, pending, drop, high = "cp1252", bytearray(), 0, 0
    pos, size = 0, len(data)
    token = _RTF_TOKEN.match
    try:
        while pos < size:
            found = token(data, pos)
            if not found:
                pos += 1
                continue
            pos = found.end()
            word, number, code, symbol, brace, run = found.groups()
            if pending and code is None:
                if not skipping:
                    out.write(pending.decode(codepage, "replace"))
                pending.clear()
            if brace:
                if brace == b"{":
                    if len(stack) >= RTF_MAX_DEPTH:
                        raise ValueError(extract.TOO_COMPLEX)
                    stack.append((skipping, unicode_skip))
                    first = True
                    continue
                if stack:
                    skipping, unicode_skip = stack.pop()
                first = False
                continue
            was_first, first = first, False
            if code is not None:
                if drop:
                    drop -= 1
                elif not skipping:
                    pending.append(int(code, 16))
            elif run is not None:
                if drop:
                    cut = min(drop, len(run))
                    run, drop = run[cut:], drop - cut
                if run and not skipping:
                    out.write(run.decode(codepage, "replace"))
            elif symbol is not None:
                if symbol == b"*" and was_first:
                    skipping = True
                elif skipping:
                    continue
                elif symbol in _RTF_SYMBOL_ENDS:
                    out.end_paragraph()
                elif symbol in _RTF_CHARS:
                    out.write(_RTF_CHARS[symbol])
            elif word is not None:
                if word == b"bin":
                    pos += max(0, int(number)) if number else 0          # raw bytes, not tokens
                elif was_first and word in _RTF_SKIP:
                    skipping = True
                elif word == b"ansicpg" and number:
                    codepage = _codec(int(number))
                elif word in _RTF_CODEPAGES:
                    codepage = _RTF_CODEPAGES[word] if word != b"ansi" else codepage
                elif skipping:
                    continue
                elif word == b"uc" and number:
                    unicode_skip = max(0, min(int(number), 16))
                elif word == b"u" and number:
                    value = int(number) % 65536
                    if 0xD800 <= value < 0xDC00:
                        high = value
                    elif 0xDC00 <= value < 0xE000 and high:
                        out.write(chr(0x10000 + ((high - 0xD800) << 10) + value - 0xDC00))
                        high = 0
                    elif value and not 0xD800 <= value < 0xE000:
                        out.write(chr(value))
                    drop = unicode_skip
                elif word in (b"par", b"sect", b"page"):
                    out.end_paragraph()
                elif word in (b"cell", b"nestcell"):
                    out.cell_gap()
                elif word in (b"row", b"nestrow"):
                    out.row_gap()
                elif word in _RTF_CHARS:
                    out.write(_RTF_CHARS[word])
        if pending and not skipping:
            out.write(pending.decode(codepage, "replace"))
    except _Full:
        pass
    return out.text()


def _legacy_doc(data: bytes, workdir: str | None) -> str:
    """An old .doc through LibreOffice's own converter, with a profile folder of its own in the work folder."""
    soffice = _program("soffice")
    if not soffice:
        raise ValueError(SAVE_AS_DOCX)
    made = None
    try:
        if workdir is None:
            try:
                workdir = made = tempfile.mkdtemp(prefix="harbor-doc-")
            except OSError:
                raise ValueError(SAVE_AS_DOCX) from None
        source, target = os.path.join(workdir, "input.doc"), os.path.join(workdir, "input.txt")
        try:
            with open(source, "wb") as stream:
                stream.write(data)
        except OSError:
            raise ValueError(extract.DAMAGED) from None
        ran = _run([soffice, "--headless", "--norestore", f"-env:UserInstallation={Path(workdir, 'lo').as_uri()}",
                    "--convert-to", "txt:Text (encoded):UTF8", "--outdir", workdir, source], workdir, timeout=SOFFICE_TIMEOUT_S)
        if ran.timed_out:
            raise ValueError(extract.TOO_COMPLEX)
        try:
            with open(target, "rb") as stream:
                return stream.read(extract.LARGE_TEXT_CHARS * 4 + 1).decode("utf-8", "replace")
        except OSError:
            raise ValueError(extract.DAMAGED) from None
    finally:
        if made:
            shutil.rmtree(made, ignore_errors=True)


def office_text(data: bytes, fmt: str, *, workdir: str | None = None) -> str:
    """Plain text of an odt, rtf, wordml (Word 2003 XML) or doc file, paragraphs on their own lines and table
    cells separated by tabs. ValueError with a plain sentence when it can't be read.

    `workdir` is the one folder a doc conversion may write; without it a private folder is made and removed.
    Only `doc` needs it (and LibreOffice); the rest read the bytes in memory.
    """
    if fmt == "odt":
        return _odt(data)
    if fmt == "rtf":
        return _rtf(data)
    if fmt == "wordml":
        return _wordml(data)
    if fmt == "doc":
        return _legacy_doc(data, workdir)
    raise ValueError(f"Harbor can't read .{fmt} files yet.")
