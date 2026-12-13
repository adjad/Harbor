"""Does every Python package Harbor carries bring its licence, and that of each native library in it?

The build stops when one does not, so a new dependency cannot slip in without a record. A wheel
that leaves its texts out gets them from linux/packaging/wheel-licenses/<package>/, taken
unchanged from its source at the packaged version.
"""
from __future__ import annotations

import json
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
    # The Apache text is sherpa-onnx-core's own licence file. What is built into its libraries has
    # its text in wheel-licenses/sherpa-onnx-core/, as NOTICE-built-in.txt there says.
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

# What is compiled into the extension modules of a wheel, where no file name shows it: a line of the
# wheel's licence files (or of wheel-licenses/<package>/) for each. A wheel with extension modules that
# is not here stops the build; an empty list says that all of its code is the package's own.
COMPILED = {
    "cffi": {"libffi": "libffi 3.4.6 is built into cffi."},
    "cryptography": {"openssl": "OpenSSL 4.1.1 is built into cryptography."},       # and Rust, as below
    "httptools": {"llhttp": "Copyright © 2018 Fedor Indutny", "http-parser": "Copyright Joyent, Inc. and other Node contributors."},
    "lxml": {"libxml2": "**libxml2**: MIT", "libxslt": "**libxslt**: MIT", "zlib": "zlib 1.3.2 is built into lxml.",
             "libiconv": "GNU libiconv is built into lxml."},
    "pillow": {},           # each library is a file of its own: NATIVE
    "pydantic-core": {},    # Rust: its own list of packages is checked against RUST-PACKAGES.txt
    "pyyaml": {"libyaml": "Copyright (c) 2017-2020 Ingy döt Net"},
    "sherpa-onnx": {"pybind11": "PYBIND11", "eigen": "EIGEN", "hclust-cpp": "HCLUST-CPP", "kaldi-decoder": "KALDI-DECODER",
                    "kaldi-hmm-gmm": "KALDI-HMM-GMM", "kaldi-native-fbank": "KALDI-NATIVE-FBANK",
                    "kaldi-native-io": "KALDI-NATIVE-IO", "kaldifst": "KALDIFST", "kissfft": "KISSFFT",
                    "nlohmann-json": "NLOHMANN-JSON", "openfst": "OPENFST", "simple-sentencepiece": "SIMPLE-SENTENCEPIECE",
                    "utf8proc": "UTF8PROC"},
    "uvloop": {"libuv": "Copyright (c) 2015-present libuv project contributors."},
    "watchfiles": {},       # Rust, as above
    "websockets": {},
}

# The version of each wheel whose contents were looked up for the entries above and for
# wheel-licenses/<package>/. Another version stops the build until that is done again.
CHECKED = {"cffi": "2.1.1", "cryptography": "51.0.1", "httptools": "0.8.0", "lxml": "6.1.3", "pillow": "13.0.0",
           "pydantic-core": "2.46.4", "pyyaml": "6.0.3",
           "sherpa-onnx": "2.0.4", "sherpa-onnx-core": "2.0.4", "uvloop": "0.22.1", "watchfiles": "1.2.0", "websockets": "17.1"}

# Wheels whose own list of parts names more than is in the wheel: for each part the line of the
# licence files that covers it, or None and why it has none. A part that is not here stops the build.
PARTS = {
    "pillow": {
        "raqm": "RAQM", "FreeType": "FREETYPE2", "HarfBuzz": "HARFBUZZ", "libavif": "LIBAVIF",
        "libjpeg / libjpeg-turbo": "LIBJPEG", "libtiff": "LIBTIFF", "libwebp": "LIBWEBP", "libxcb": "XCB", "libXau": "XAU",
        "Little CMS 2": "LCMS2", "OpenJPEG": "OPENJPEG", "zlib": "ZLIB",
        "fribidi-shim": None,           # Pillow's own code
        "pythoncapi_compat": None,      # 0BSD asks for no notice
        "FriBiDi": None,                # looked for on the computer at run time; not in the wheel
        "libimagequant": None,          # GPL, and not in the published wheels: ABSENT holds them to that
        "pybind11": None,               # only builds it
    },
}
# Text that a module would hold if a part were in it that Harbor cannot carry.
ABSENT = {"pillow": {"libimagequant": b"liq_attr_create"}}


def rust_packages(listed: dict) -> list[tuple[str, str, str]]:
    """(name, version, licence) of each Rust package in a wheel's CycloneDX list, but for those that
    are folders of the wheel's own source: they are under its own licence."""
    found = set()
    for item in listed.get("components", []):
        where = item.get("purl", "pkg:cargo/")
        if not where.startswith("pkg:cargo/") or "download_url=file:" in where:
            continue
        said = [one.get("expression") or one.get("license", {}).get("id") or one.get("license", {}).get("name") or ""
                for one in item.get("licenses", [])]
        found.add((item["name"], item.get("version", ""), " / ".join(filter(None, said))))
    return sorted(found)


def other_packages(listed: dict) -> list[str]:
    """"name version" of what such a list names that is not Rust, as OpenSSL."""
    return [f"{item['name']} {item.get('version', '')}".strip() for item in listed.get("components", [])
            if not item.get("purl", "pkg:cargo/").startswith("pkg:cargo/")]


def unexplained_parts(name: str, listed: dict, lines: set[str]) -> list[str]:
    """What such a list names that PARTS does not cover; the wheel's own modules are its own."""
    problems = []
    for item in listed.get("components", []):
        if item.get("purl", "").startswith(f"pkg:pypi/{name}@"):
            continue
        if item["name"] not in PARTS[name]:
            problems.append(f"{name} says {item['name']} is part of it, which PARTS does not name")
        elif PARTS[name][item["name"]] not in {None, *lines}:
            problems.append(f"{name}'s licence files have no line {PARTS[name][item['name']]!r} for {item['name']}")
    return problems


def rust_line(name: str, version: str, licence: str) -> str:
    return f"{name} {version}: {licence}"


def _name(text: str) -> str:
    return re.sub(r"[-_.]+", "-", text).lower()


def _library(path: Path) -> str | None:
    """libpng16-1d1ba958.so.16.58.0 -> libpng16; None for a Python extension module."""
    if re.search(r"\.(cpython-[^.]+|abi3)\.so$", path.name):
        return None
    return re.sub(r"(-[0-9a-f]{8})?(\.so(\.[0-9.]+)?)?$", "", path.name)


def _is_native(path: Path) -> bool:
    """Compiled code for Linux, whatever it is called."""
    if path.is_symlink() or not path.is_file():
        return False
    if re.search(r"\.so(\.[0-9.]+)?$", path.name):
        return True
    with path.open("rb") as file:
        return file.read(4) == b"\x7fELF"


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
        problems += [f"{name} {meta['Version']}'s {path.name} is empty" for path in kept if not path.read_bytes().strip()]
        added = sorted((extra / name).glob("*")) if (extra / name).is_dir() else []
        problems += [f"wheel-licenses/{name}/{path.name} is empty" for path in added if not path.read_bytes().strip()]
        if not kept and not added:
            problems.append(f"{name} {meta['Version']} carries no licence file")
        if REFUSED.search(" ".join([says, *classifiers]).replace("LGPL", "").replace("Lesser General Public License", "")):
            problems.append(f"{name} {meta['Version']} says its licence is {says}, which Harbor cannot carry")
        boxes = [json.loads(path.read_text(encoding="utf-8")) for path in sorted((info / "sboms").glob("*.json"))]
        parts, boxes = (boxes, []) if name in PARTS else ([], boxes)
        if (added or name in COMPILED or name in NATIVE) and CHECKED.get(name) != meta["Version"]:
            problems.append(f"{name} {meta['Version']}: its entries in wheel_licences.py and its folder in wheel-licenses were "
                            f"checked against {CHECKED.get(name, 'no version')}; look them up again, then change CHECKED")
        record = {"name": name, "version": meta["Version"], "licence": says or "see its licence file",
                  "kept": kept, "added": added, "parts": parts, "native": set(), "modules": False,
                  "rust": [item for box in boxes for item in rust_packages(box)],
                  "other": [item for box in boxes for item in other_packages(box)]}
        records.append(record)
        listed = info / "RECORD"
        for line in listed.read_text(encoding="utf-8").splitlines() if listed.is_file() else []:
            owner[(site / line.rsplit(",", 2)[0].strip('"')).resolve()] = record
    for path in filter(_is_native, sorted(site.rglob("*"))):
        record = owner.get(path.resolve())
        if record is None:
            problems.append(f"{path.relative_to(site)} belongs to no package")
            continue
        data = path.read_bytes() if record["name"] in ABSENT else b""
        problems += [f"{record['name']}'s {path.name} holds {part}, which Harbor cannot carry"
                     for part, mark in ABSENT.get(record["name"], {}).items() if mark in data]
        library = _library(path)
        if library is None:
            record["modules"] = True
        else:
            record["native"].add(library)
    for record in records:
        texts = "\n".join(path.read_text(encoding="utf-8", errors="replace")
                          for path in [*record["kept"], *record["added"]]).splitlines()
        lines = {line.strip() for line in texts}
        problems += [problem for box in record["parts"] for problem in unexplained_parts(record["name"], box, lines)]
        for library in sorted(record["native"]):
            heading = NATIVE.get(record["name"], {}).get(library)
            if heading is None:
                problems.append(f"{record['name']} bundles {library}, which wheel_licences.py does not list")
            elif heading not in lines:
                problems.append(f"{record['name']}'s licence files have no line {heading!r} for {library}")
        if record["modules"]:
            inside = COMPILED.get(record["name"])
            if inside is None:
                problems.append(f"{record['name']} has compiled code; look up what is built into it and list it in COMPILED")
            for library, heading in sorted((inside or {}).items()):
                if not any(heading in line for line in lines):
                    problems.append(f"{record['name']}'s licence files have no line {heading!r} for {library}, which is built into it")
        headings = " ".join(COMPILED.get(record["name"], {}).values()).lower()
        problems += [f"{record['name']} says {item} is built into it, which COMPILED does not name"
                     for item in record["other"] if item.lower() not in headings]
        absent = [f"{name} {version}" for name, version, licence in record["rust"] if rust_line(name, version, licence) not in lines]
        if absent:
            problems.append(f"{record['name']}'s RUST-PACKAGES.txt lacks {', '.join(absent)}; run rust_notices.py")
    return records, problems


def notice_lines(records: list[dict]) -> list[str]:
    lines = ["| Package | Version | Licence | Other people's compiled code in it |", "| --- | --- | --- | --- |"]
    for record in records:
        lines.append(f"| {record['name']} | {record['version']} | {record['licence'].replace('|', '/')} "
                     f"| {', '.join(sorted({*record['native'], *COMPILED.get(record['name'], {})}) + ['Rust packages'] * bool(record['rust']))} |")
    return lines
