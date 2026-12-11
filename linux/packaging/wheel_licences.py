"""Does every Python package Harbor carries bring its licence, and that of each native library in it?

The build stops when one does not, so a new dependency cannot slip in without a record. A wheel
that leaves its texts out gets them from linux/packaging/wheel-licenses/<package>/, taken
unchanged from its source at the packaged version.
"""
from __future__ import annotations

import re
from email.parser import HeaderParser
from pathlib import Path

HERE = Path(__file__).resolve().parent
EXTRA = HERE / "wheel-licenses"
LICENCE_FILE = re.compile(r"(licen[cs]e|copying|notice)", re.IGNORECASE)
# Harbor is under the Apache licence: code under these cannot be part of it.
REFUSED = re.compile(r"(?<![A-Za-z])A?GPL|General Public License|non-?commercial", re.IGNORECASE)

# The shared libraries each wheel bundles, and the line that names each in the wheel's licence
# files (or in wheel-licenses/<package>/). Read from the files themselves, not from memory.
NATIVE = {
    # The Apache text is the wheel's own licence file. The parts built into these libraries have
    # their texts in wheel-licenses too.
    "sherpa-onnx": {"libasound": "ALSA-LIB"},
    "sherpa-onnx-core": {"libonnxruntime": "ONNXRUNTIME", "libsherpa-onnx-c-api": "Apache License",
                         "libsherpa-onnx-cxx-api": "Apache License"},
    "pillow": {
        "libXau": "XAU", "libavif": "LIBAVIF", "libbrotlicommon": "BROTLI", "libbrotlidec": "BROTLI",
        "libfreetype": "FREETYPE2", "libharfbuzz": "HARFBUZZ", "libjpeg": "LIBJPEG", "liblcms2": "LCMS2",
        "liblzma": "LIBLZMA", "libopenjp2": "OPENJPEG", "libpng16": "LIBPNG", "libsharpyuv": "LIBWEBP",
        "libtiff": "LIBTIFF", "libwebp": "LIBWEBP", "libwebpdemux": "LIBWEBP", "libwebpmux": "LIBWEBP",
        "libxcb": "XCB", "libzstd": "ZSTD",
    },
}


def _name(text: str) -> str:
    return re.sub(r"[-_.]+", "-", text).lower()


def _library(path: Path) -> str | None:
    """libpng16-1d1ba958.so.16.58.0 -> libpng16; None for a Python extension module."""
    found = re.fullmatch(r"(lib.+?)(?:-[0-9a-f]{8})?\.so(?:\.[0-9.]+)?", path.name)
    return None if found is None or ".cpython-" in path.name or ".abi3" in path.name else found[1]


def survey(site: Path, extra: Path = EXTRA) -> tuple[list[dict], list[str]]:
    """(one record per package, what is missing). A record: name, version, licence, files kept in
    its dist-info, files to add from `extra`, native libraries."""
    records, problems, owner = [], [], {}
    for info in sorted(site.glob("*.dist-info")):
        meta = HeaderParser().parsestr((info / "METADATA").read_text(encoding="utf-8", errors="replace"))
        name = _name(meta["Name"])
        says = meta["License-Expression"] or (meta["License"] or "").strip().split("\n")[0]
        classifiers = [item for item in meta.get_all("Classifier", []) if item.startswith("License ::")]
        says = says or "; ".join(item.rsplit(" :: ", 1)[-1] for item in classifiers)
        kept = [path for path in sorted(info.rglob("*")) if path.is_file() and LICENCE_FILE.search(path.name)]
        added = sorted((extra / name).glob("*")) if (extra / name).is_dir() else []
        if not kept and not added:
            problems.append(f"{name} {meta['Version']} carries no licence file")
        if REFUSED.search(" ".join([says, *classifiers]).replace("LGPL", "").replace("Lesser General Public License", "")):
            problems.append(f"{name} {meta['Version']} says its licence is {says}, which Harbor cannot carry")
        record = {"name": name, "version": meta["Version"], "licence": says or "see its licence file",
                  "kept": kept, "added": added, "native": set()}
        records.append(record)
        listed = info / "RECORD"
        for line in listed.read_text(encoding="utf-8").splitlines() if listed.is_file() else []:
            owner[(site / line.rsplit(",", 2)[0].strip('"')).resolve()] = record
    for path in sorted(site.rglob("*.so*")):
        library = _library(path)
        if library is None:
            continue
        record = owner.get(path.resolve())
        if record is None:
            problems.append(f"{path.relative_to(site)} belongs to no package")
            continue
        record["native"].add(library)
    for record in records:
        texts = "\n".join(path.read_text(encoding="utf-8", errors="replace")
                          for path in [*record["kept"], *record["added"]]).splitlines()
        lines = {line.strip() for line in texts}
        for library in sorted(record["native"]):
            heading = NATIVE.get(record["name"], {}).get(library)
            if heading is None:
                problems.append(f"{record['name']} bundles {library}, which wheel_licences.py does not list")
            elif heading not in lines:
                problems.append(f"{record['name']}'s licence files have no line {heading!r} for {library}")
    return records, problems


def notice_lines(records: list[dict]) -> list[str]:
    lines = ["| Package | Version | Licence | Native libraries in it |", "| --- | --- | --- | --- |"]
    for record in records:
        lines.append(f"| {record['name']} | {record['version']} | {record['licence'].replace('|', '/')} "
                     f"| {', '.join(sorted(record['native']))} |")
    return lines
