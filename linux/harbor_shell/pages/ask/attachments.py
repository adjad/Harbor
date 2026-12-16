"""Turns a file or a picture into something a question can carry. Nothing is written to disk."""
from __future__ import annotations

import base64
from pathlib import Path

from .rules import Attachment

MAX_BYTES = 20 * 1024 * 1024
MAX_SIDE = 1568
MAX_PIXELS = 80_000_000
IMAGES = {"png", "jpg", "jpeg", "gif", "webp", "bmp", "tif", "tiff", "heic", "heif", "avif"}
DOCUMENTS = {"pdf", "docx", "doc", "xlsx", "pptx", "odt", "rtf", "html", "htm", "txt", "text", "md",
             "markdown", "csv", "tsv", "json", "log"}
CLIPS = {"mp4", "mov", "m4v", "webm", "mkv", "avi"}
PATTERNS = [f"*.{end}" for end in sorted(IMAGES | DOCUMENTS)]

TOO_LARGE = "That document is too large for Harbor to read (20 MB at most)."
LEGACY = "Harbor can't read old .xls or .ppt files. Save it as .xlsx or .pptx and try again."
OTHER = "Harbor can read pictures, PDFs and documents."
CLIP = "Harbor can't read video clips here yet. Try a picture from it."
UNREADABLE = "Harbor couldn't read that file."


class Refused(Exception):
    """One sentence for the person."""


def kind(name: str) -> str:
    end = Path(name).suffix.lower().lstrip(".")
    if end in IMAGES:
        return "image"
    if end in DOCUMENTS:
        return "document"
    return "legacy" if end in ("xls", "ppt") else "clip" if end in CLIPS else "other"


def document(name: str, data: bytes) -> Attachment:
    if len(data) > MAX_BYTES:
        raise Refused(TOO_LARGE)
    if not data:
        raise Refused("That file is empty.")
    end = Path(name).suffix.lstrip(".").upper()
    return Attachment("document", name, f"{name} · {end or 'Document'}",
                      {"document": {"name": name, "data": base64.b64encode(data).decode("ascii")}})


def fitted(width: int, height: int, side: int = MAX_SIDE) -> tuple[int, int]:
    scale = min(1.0, side / max(width, height, 1))
    return max(1, round(width * scale)), max(1, round(height * scale))


def picture(name: str, pixbuf, *, screen: str | None = None) -> Attachment:
    """A JPEG no more than 1568 px on its longer side. `screen`: what a screen capture shows."""
    from gi.repository import GdkPixbuf

    width, height = fitted(pixbuf.get_width(), pixbuf.get_height())
    if (width, height) != (pixbuf.get_width(), pixbuf.get_height()):
        pixbuf = pixbuf.scale_simple(width, height, GdkPixbuf.InterpType.HYPER)
    if pixbuf.get_has_alpha():      # JPEG has none, and would show it black
        pixbuf = pixbuf.composite_color_simple(width, height, GdkPixbuf.InterpType.NEAREST, 255, 64,
                                               0xFFFFFF, 0xFFFFFF)
    done, data = pixbuf.save_to_bufferv("jpeg", ["quality"], ["80"])
    if not done:
        raise Refused(UNREADABLE)
    fields = {"image": "data:image/jpeg;base64," + base64.b64encode(data).decode("ascii")}
    if screen is not None:
        fields["image_source"] = "screen"
        if screen:
            fields["image_label"] = screen
    return Attachment("image" if screen is None else "screen", name, name, fields)


def from_png(data: bytes, name: str, *, screen: str | None = None) -> Attachment:
    from gi.repository import GdkPixbuf, Gio, GLib

    try:
        stream = Gio.MemoryInputStream.new_from_bytes(GLib.Bytes.new(data))
        return picture(name, GdkPixbuf.Pixbuf.new_from_stream(stream, None), screen=screen)
    except GLib.Error as error:
        raise Refused(UNREADABLE) from error


def load(path: str) -> Attachment:
    """Reads a file the person chose. Slow for a large picture: call it off the main thread."""
    file = Path(path)
    what = kind(file.name)
    if what in ("legacy", "clip", "other"):
        raise Refused({"legacy": LEGACY, "clip": CLIP}.get(what, OTHER))
    try:
        if not file.is_file():
            raise Refused(UNREADABLE)
        if what == "document":
            if file.stat().st_size > MAX_BYTES:
                raise Refused(TOO_LARGE)
            return document(file.name, file.read_bytes())
    except OSError as error:
        raise Refused(UNREADABLE) from error

    from gi.repository import GdkPixbuf, GLib

    try:
        found, width, height = GdkPixbuf.Pixbuf.get_file_info(str(file))
        if found is None:
            raise Refused(UNREADABLE)
        if width * height > MAX_PIXELS:
            raise Refused("That picture is too large for Harbor to read.")
        pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(file), *fitted(width, height), True)
        return picture(file.name, pixbuf.apply_embedded_orientation() or pixbuf)
    except GLib.Error as error:
        raise Refused(UNREADABLE) from error
