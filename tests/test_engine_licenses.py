"""Licence gate and third-party notices for the bundled engine (build-support/engine_licenses.py),
the same gate for the service runtime, and the OSV and hygiene scans that share this folder
(build-support/osv_scan.py, build-support/hygiene_scan.py).

Synthetic bundles only: no oMLX app, no network, nothing executed.

    python tests/test_engine_licenses.py
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "build-support"))

import engine_licenses as lic  # noqa: E402
import hygiene_scan  # noqa: E402
import osv_scan  # noqa: E402

PASS = FAIL = 0
MIT = "Permission is hereby granted, free of charge, to any person obtaining a copy"
GPL3 = "                    GNU GENERAL PUBLIC LICENSE\n                       Version 3, 29 June 2007\n"
LGPL21 = "GNU LESSER GENERAL PUBLIC LICENSE\nVersion 2.1\nthe ordinary GNU General Public License applies\n"


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASS, FAIL
    if ok:
        PASS += 1
        print(f"  ok   {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name} {detail}")


def package(sp: Path, name: str, version: str, declared: str | None, files: dict[str, str] | None = None,
            *, field: str = "License-Expression") -> None:
    dist_info = sp / f"{name.replace('-', '_')}-{version}.dist-info"
    dist_info.mkdir(parents=True)
    meta = f"Metadata-Version: 2.4\nName: {name}\nVersion: {version}\n"
    if declared is not None:
        meta += f"{field}: {declared}\n"
    meta += f"Project-URL: Source, https://example.test/{name}\n"
    (dist_info / "METADATA").write_text(meta)
    for relative, text in (files or {}).items():
        target = dist_info / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)


def bundle(tmp: Path, packages: list[tuple]) -> Path:
    root = tmp / "Harbor.app"
    engine = root / lic.ENGINE_DIR
    (engine / "sp").mkdir(parents=True)
    (engine / "ENGINE.json").write_text(json.dumps({"omlx_version": "0.7.1"}))
    for args in packages:
        package(engine / "sp", *args[:4], **(args[4] if len(args) > 4 else {}))
    (root / "Contents/Resources/Documentation").mkdir(parents=True)
    return root


def reviewed(**packages) -> dict:
    return {"schema": 1, "omlx": {"url": "https://example.test/omlx", "license": "Apache-2.0",
                                   "licence_text": "engine-licenses/oMLX-LICENSE.txt"},
            "packages": {name: {"note": "reviewed in test", **entry} for name, entry in packages.items()}}


def test_classification() -> None:
    for text, want in (("MIT", lic.PERMISSIVE), ("Apache-2.0 OR BSD-3-Clause", lic.PERMISSIVE),
                       ("OSI Approved :: BSD License", lic.PERMISSIVE), ("PSF-2.0", lic.PERMISSIVE),
                       ("MPL-2.0 AND MIT", lic.WEAK), ("LGPL-2.1-or-later", lic.WEAK),
                       ("GNU Lesser General Public License v3", lic.WEAK),
                       ("GNU General Public License v3", lic.STRONG), ("GPL-3.0-only", lic.STRONG),
                       ("AGPL-3.0", lic.STRONG), ("GPL-2.0 OR MIT", lic.STRONG),
                       ("UNKNOWN", lic.UNKNOWN), ("", lic.UNKNOWN), ("Dual License", lic.UNKNOWN),
                       ("Proprietary", lic.UNKNOWN)):
        check(f"{text or '(empty)'!r} -> {want}", lic.classify(text) == want, lic.classify(text))


def test_packages_and_gate() -> None:
    with tempfile.TemporaryDirectory() as raw:
        tmp = Path(raw)
        root = bundle(tmp, [
            ("plain", "1.0", "MIT", {"LICENSE": MIT}),
            ("gplpkg", "2.0", "GPL-3.0-only", {"licenses/LICENSE": GPL3}),
            ("lgplpkg", "3.0", "LGPL-2.1-only", {"licenses/COPYING.LGPL": LGPL21}),
            ("hidden", "4.0", "MIT", {"LICENSE": GPL3}),
            ("undeclared", "5.0", None, {"LICENSE": MIT}),
            ("mystery", "6.0", "UNKNOWN", {"LICENSE": "all rights reserved"}),
            ("nofile", "7.0", "MIT", {}),
            ("quoted", "8.0", MIT + " " + "x" * 120 + " GNU General Public License exception", {"LICENSE": MIT}),
        ])
        records = {r["name"]: r for r in lic.engine_packages(root / lic.ENGINE_DIR)}
        check("every package is listed", len(records) == 8)
        check("permissive package", records["plain"]["class"] == lic.PERMISSIVE)
        check("declared GPL", records["gplpkg"]["class"] == lic.STRONG)
        check("an LGPL file that quotes the GPL stays weak, not strong", records["lgplpkg"]["class"] == lic.WEAK)
        check("a GPL file under a permissive declaration is caught", records["hidden"]["class"] == lic.STRONG)
        check("an undeclared package takes its class from its licence file", records["undeclared"]["class"] == lic.PERMISSIVE)
        check("an unrecognisable licence is unknown", records["mystery"]["class"] == lic.UNKNOWN)
        check("a pasted licence text in the field is judged by the files",
              records["quoted"]["class"] == lic.PERMISSIVE)
        check("project address comes from the metadata", records["plain"]["url"] == "https://example.test/plain")

        problems = lic.check(list(records.values()), reviewed())
        text = "\n".join(problems)
        for name in ("gplpkg", "lgplpkg", "hidden", "mystery"):
            check(f"unreviewed {name} fails the gate", name in text)
        check("a missing licence file fails the gate", "nofile" in text and "No licence file" in text)
        check("permissive packages with files pass", "plain" not in text and "quoted" not in text and "undeclared" not in text)

        ok = reviewed(gplpkg={"class": "strong-copyleft"}, lgplpkg={"class": "weak-copyleft"},
                      hidden={"class": "strong-copyleft"}, mystery={"class": "unknown"},
                      nofile={"class": "permissive", "no_licence_file": True})
        check("reviewed entries clear every problem", lic.check(list(records.values()), ok) == [])
        stale = reviewed(gplpkg={"class": "weak-copyleft"}, lgplpkg={"class": "weak-copyleft"},
                         hidden={"class": "strong-copyleft"}, mystery={"class": "unknown"},
                         nofile={"class": "permissive", "no_licence_file": True})
        check("a reviewed class that no longer matches fails", any("Reviewed as weak-copyleft" in p
              for p in lic.check(list(records.values()), stale)))
        check("matching ignores case and punctuation in the package name",
              lic.check([records["gplpkg"]], reviewed(**{"GPLPKG": {"class": "strong-copyleft"}})) == [])


def test_notices_written() -> None:
    with tempfile.TemporaryDirectory() as raw:
        tmp = Path(raw)
        root = bundle(tmp, [
            ("plain", "1.0", "MIT", {"LICENSE": MIT}),
            ("gplpkg", "2.0", "GPL-3.0-only", {"licenses/LICENSE": GPL3, "licenses/AUTHORS.rst": "authors"}),
            ("nofile", "7.0", "Apache-2.0", {}),
        ])
        ok = reviewed(gplpkg={"class": "strong-copyleft", "source": "https://example.test/gplpkg-src"},
                      nofile={"class": "permissive", "no_licence_file": True})
        records = lic.write_notices(root, ok)
        docs = root / "Contents/Resources/Documentation"
        notice = (docs / lic.NOTICE_NAME).read_text()
        check("notice written for every package", len(records) == 3 and all(f"| {n} |" in notice for n in ("plain", "gplpkg", "nofile")))
        check("notice names oMLX, its licence and its version",
              "## oMLX" in notice and "Apache-2.0" in notice and "0.7.1" in notice)
        check("copyleft section carries the source address and note",
              "https://example.test/gplpkg-src" in notice and "reviewed in test" in notice and "Source offer" in notice)
        check("permissive package is not in the copyleft section", "### plain" not in notice)
        check("licence files are copied per package",
              (docs / "licenses/gplpkg-2.0/LICENSE").read_text() == GPL3
              and (docs / "licenses/gplpkg-2.0/AUTHORS.rst").is_file() and (docs / "licenses/plain-1.0/LICENSE").is_file())
        check("a package without upstream files says so", "not shipped by upstream" in notice
              and not (docs / "licenses/nofile-7.0").exists())
        check("the oMLX Apache text is copied", "Apache License" in (docs / "licenses/oMLX-LICENSE.txt").read_text())
        lic.validate(root, ok)
        check("validate accepts what write_notices produced", True)
        lic.write_notices(root, ok)
        check("writing twice is idempotent", (docs / "licenses/gplpkg-2.0/LICENSE").is_file())

        shutil.rmtree(docs / "licenses/gplpkg-2.0")
        try:
            lic.validate(root, ok)
            check("validate refuses missing licence files", False)
        except lic.LicenseError as exc:
            check("validate refuses missing licence files", "gplpkg" in str(exc))
        (docs / lic.NOTICE_NAME).unlink()
        try:
            lic.validate(root, ok)
            check("validate refuses a missing notice", False)
        except lic.LicenseError as exc:
            check("validate refuses a missing notice", lic.NOTICE_NAME in str(exc))

        try:
            lic.write_notices(root, reviewed())
            check("write_notices refuses an unreviewed copyleft package", False)
        except lic.LicenseError as exc:
            check("write_notices refuses an unreviewed copyleft package", "gplpkg" in str(exc))


def test_reviewed_file() -> None:
    doc = lic.load_reviewed()
    check("reviewed file loads", doc["schema"] == 1)
    check("oMLX licence text exists and is Apache-2.0",
          "Apache License" in (lic.SUPPORT / doc["omlx"]["licence_text"]).read_text())
    check("mlx-embeddings is reviewed as strong copyleft with a source address",
          doc["packages"]["mlx-embeddings"]["class"] == "strong-copyleft"
          and doc["packages"]["mlx-embeddings"]["source"].startswith("https://"))
    check("no reviewed entry waives a permissive package's licence file without saying why",
          all(entry["note"] for entry in doc["packages"].values()))
    with tempfile.TemporaryDirectory() as raw:
        bad = Path(raw) / "bad.json"
        bad.write_text(json.dumps({"schema": 1, "omlx": {}, "packages": {"x": {"class": "bogus", "note": "n"}}}))
        try:
            lic.load_reviewed(bad)
            check("malformed reviewed entry is refused", False)
        except lic.LicenseError:
            check("malformed reviewed entry is refused", True)
        bad.write_text(json.dumps({"schema": 1, "omlx": {}, "packages": {"x": {"class": "unknown", "note": ""}}}))
        try:
            lic.load_reviewed(bad)
            check("a reviewed entry needs a written reason", False)
        except lic.LicenseError:
            check("a reviewed entry needs a written reason", True)


def test_bypass_cases() -> None:
    """Each of these passed the first version of the gate (found by the release audit)."""
    for text, want in (("MIT AND GPLv3", lic.STRONG), ("BSD-3-Clause AND LGPLv2+", lic.WEAK),
                       ("GPL-2.0+", lic.STRONG), ("LGPLv3", lic.WEAK), ("Apache-2.0 WITH Commons-Clause", lic.UNKNOWN),
                       ("Business Source License 1.1", lic.UNKNOWN), ("BSL-1.0", lic.PERMISSIVE),
                       ("ISC", lic.PERMISSIVE), ("MIT", lic.PERMISSIVE)):
        check(f"{text!r} -> {want}", lic.classify(text) == want, lic.classify(text))
    notice = ("Copyright (c) 2020 Someone\n\nThis program is free software: you can redistribute it and/or modify "
              "it under the terms of the GNU General Public License as published by the Free Software Foundation.\n")
    with tempfile.TemporaryDirectory() as raw:
        root = bundle(Path(raw), [
            ("shortnotice", "1.0", "MIT", {"LICENSE": notice}),
            ("oddname", "2.0", "MIT", {"LICENSE": MIT, "licenses/NOTES.txt": GPL3}),
            ("lateTitle", "3.0", "MIT", {"LICENSE": "Some Project\nCopyright 2020\n\n" + GPL3}),
            ("isc", "4.0", "ISC", {"LICENSE": "Permission to use, copy, modify, and/or distribute this software for any purpose"}),
        ])
        records = {r["name"]: r for r in lic.engine_packages(root / lic.ENGINE_DIR)}
        check("a short GPL notice under a permissive declaration is caught", records["shortnotice"]["class"] == lic.STRONG)
        check("a GPL text in an oddly named file under licenses/ is caught", records["oddname"]["class"] == lic.STRONG)
        check("a GPL title a few lines down is caught", records["lateTitle"]["class"] == lic.STRONG)
        check("ISC text passes", records["isc"]["class"] == lic.PERMISSIVE)


def test_components_listed() -> None:
    doc = lic.load_reviewed()
    check("interpreter and patch licences are shipped as components",
          {c["copy_as"] for c in doc["components"]} >= {"CPython-LICENSE.txt", "oMLX-deepseek_v41-LICENSE.txt"})
    with tempfile.TemporaryDirectory() as raw:
        root = bundle(Path(raw), [("plain", "1.0", "MIT", {"LICENSE": MIT})])
        engine = root / lic.ENGINE_DIR
        (engine / "py/lib/python3.11").mkdir(parents=True)
        (engine / "py/lib/python3.11/LICENSE.txt").write_text("PSF text")
        (engine / "omlx/patches/deepseek_v41").mkdir(parents=True)
        (engine / "omlx/patches/deepseek_v41/LICENSE").write_text("MIT text")
        for patch in ("minicpm5_moe/vendor", "ernie5_5"):
            (engine / "omlx/patches" / patch).mkdir(parents=True)
            (engine / "omlx/patches" / patch / "LICENSE").write_text("MIT text")
        lic.write_notices(root, doc)
        docs = root / "Contents/Resources/Documentation"
        notice = (docs / lic.NOTICE_NAME).read_text()
        check("components are listed and copied",
              "CPython 3.11" in notice and "Other bundled components" in notice and "JavaScript" not in notice
              and (docs / "licenses/CPython-LICENSE.txt").read_text() == "PSF text")
        (engine / "omlx_web").mkdir()
        lic.write_notices(root, doc)
        check("the dashboard's vendored JavaScript is listed only when the dashboard ships",
              "JavaScript" in (docs / lic.NOTICE_NAME).read_text())
        (engine / "omlx_web").rmdir()
        lic.write_notices(root, doc)
        check("oMLX's NOTICE is passed on", "FITQ" in (docs / "licenses/oMLX-NOTICE.txt").read_text()
              and "oMLX-NOTICE.txt" in notice)
        (docs / "licenses/oMLX-NOTICE.txt").unlink()
        try:
            lic.validate(root, doc)
            check("a missing oMLX NOTICE fails the check", False)
        except lic.LicenseError as exc:
            check("a missing oMLX NOTICE fails the check", "oMLX-NOTICE.txt" in str(exc))
        (engine / "py/lib/python3.11/LICENSE.txt").unlink()
        try:
            lic.write_notices(root, doc)
            check("a missing component licence fails the build", False)
        except lic.LicenseError as exc:
            check("a missing component licence fails the build", "py/lib/python3.11/LICENSE.txt" in str(exc))


def test_second_audit_bypasses() -> None:
    """Gaps the second audit found in the first hardening."""
    for text, want in (("MIT AND EUPL-1.2", lic.UNKNOWN), ("MIT AND LicenseRef-Custom", lic.UNKNOWN),
                       ("Apache-2.0 AND CC-BY-SA-4.0", lic.UNKNOWN), ("Apache-2.0 OR BSD-3-Clause", lic.PERMISSIVE),
                       ("Apache-2.0 AND CNRI-Python", lic.PERMISSIVE), ("MPL-2.0 AND MIT", lic.WEAK),
                       ("GPL-2.0-only WITH Classpath-exception-2.0", lic.STRONG), ("PSF-2.0", lic.PERMISSIVE),
                       ("MIT-0", lic.PERMISSIVE)):
        check(f"{text!r} -> {want}", lic.classify(text) == want, lic.classify(text))
    commons = "Apache License 2.0 with Commons Clause\n\nThe Software is provided under the Commons Clause condition."
    with tempfile.TemporaryDirectory() as raw:
        root = bundle(Path(raw), [
            ("clause", "1.0", "Apache-2.0", {"LICENSE": commons}),
            ("sidefile", "2.0", "MIT", {"LICENSE": MIT, "licenses/TERMS.txt": commons}),
            ("nested", "3.0", "MIT", {"LICENSE": MIT, "licenses/third_party/gpl-3.0.txt": GPL3}),
            ("noisy", "4.0", "MIT", {"LICENSE": MIT}, {"field": "License"}),
            ("classified", "5.0", "MIT", {"LICENSE": MIT}),
        ])
        # extra declared sources the helper does not write
        sp = root / lic.ENGINE_DIR / "sp"
        meta = sp / "classified_package-5.0.dist-info" / "METADATA"
        meta.parent.mkdir(parents=True)
        meta.write_text("Metadata-Version: 2.4\nName: classified-package\nVersion: 5.0\nLicense-Expression: MIT\n"
                        "Classifier: License :: OSI Approved :: GNU General Public License v3 (GPLv3)\n")
        (meta.parent / "LICENSE").write_text(MIT)
        unknown_noise = sp / "noise_pkg-6.0.dist-info" / "METADATA"
        unknown_noise.parent.mkdir(parents=True)
        unknown_noise.write_text("Metadata-Version: 2.4\nName: noise-pkg\nVersion: 6.0\nLicense: UNKNOWN\n"
                                 "License-Expression: MIT\n")
        (unknown_noise.parent / "LICENSE").write_text(MIT)
        records = {r["name"]: r for r in lic.engine_packages(root / lic.ENGINE_DIR)}
        check("a Commons Clause LICENSE under an Apache declaration is not auto-passed", records["clause"]["class"] == lic.UNKNOWN)
        check("restricted terms in a side file under licenses/ are not discarded", records["sidefile"]["class"] == lic.UNKNOWN)
        check("a GPL text in a nested licenses/ folder is collected and caught", records["nested"]["class"] == lic.STRONG)
        check("a GPL classifier beside an MIT expression is caught", records["classified-package"]["class"] == lic.STRONG)
        check("'UNKNOWN' beside a real identifier is ignored", records["noise-pkg"]["class"] == lic.PERMISSIVE)
    cases = [
        ("expr", "License-Expression: MIT AND LicenseRef-Custom\nClassifier: License :: OSI Approved :: MIT License\n"),
        ("apache-sa", "License-Expression: Apache-2.0 AND CC-BY-SA-4.0\nClassifier: License :: OSI Approved :: Apache Software License\n"),
        ("sspl", "License-Expression: SSPL-1.0\nLicense: MIT\n"),
        ("proprietary", "License: MIT\nClassifier: License :: Other/Proprietary License\n"),
        ("lower", "License-Expression: MIT and LicenseRef-Custom\n"),
        ("refname", "License-Expression: Apache-2.0 AND LicenseRef-MIT-NonFree\n"),
        ("bsl-long", "License: " + "Business Source License 1.1. " * 6 + "\nClassifier: License :: OSI Approved :: MIT License\n"),
    ]
    with tempfile.TemporaryDirectory() as raw:
        root = bundle(Path(raw), [])
        sp = root / lic.ENGINE_DIR / "sp"
        for label, body in cases:
            info = sp / f"{label.replace('-', '_')}-1.0.dist-info"
            info.mkdir(parents=True)
            (info / "METADATA").write_text(f"Metadata-Version: 2.4\nName: {label}\nVersion: 1.0\n{body}")
            (info / "LICENSE").write_text(MIT)
        got = {r["name"]: r["class"] for r in lic.engine_packages(root / lic.ENGINE_DIR)}
        for label, _ in cases:
            check(f"the gate, not just classify(), refuses declared terms: {label}", got[label] == lic.UNKNOWN, got[label])
        upper = sp / "upperdir-1.0.dist-info"
        (upper / "LICENSES").mkdir(parents=True)
        (upper / "METADATA").write_text("Metadata-Version: 2.4\nName: upperdir\nVersion: 1.0\nLicense-Expression: MIT\n")
        (upper / "LICENSE").write_text(MIT)
        (upper / "LICENSES/gpl-3.0.txt").write_text(GPL3)
        (sp / "plainnamed-1.0.dist-info").mkdir()
        (sp / "plainnamed-1.0.dist-info/METADATA").write_text("Metadata-Version: 2.4\nName: plainnamed\nVersion: 1.0\nLicense-Expression: MIT\n")
        (sp / "plainnamed-1.0.dist-info/LICENSE").write_text(MIT)
        (sp / "plainnamed-1.0.dist-info/GPL-3.0.txt").write_text(GPL3)
        (sp / "late-1.0.dist-info").mkdir()
        (sp / "late-1.0.dist-info/METADATA").write_text("Metadata-Version: 2.4\nName: late\nVersion: 1.0\nLicense-Expression: Apache-2.0\n")
        (sp / "late-1.0.dist-info/LICENSE").write_text(MIT + "\n" * 100 + "This software is under the Commons Clause license condition.\n")
        got = {r["name"]: r["class"] for r in lic.engine_packages(root / lic.ENGINE_DIR)}
        check("a GPL text under an upper-case LICENSES/ folder is collected", got["upperdir"] == lic.STRONG, got["upperdir"])
        check("a GPL text named GPL-3.0.txt is collected", got["plainnamed"] == lic.STRONG, got["plainnamed"])
        check("a Commons Clause far below the licence text is seen", got["late"] == lic.UNKNOWN, got["late"])
    with tempfile.TemporaryDirectory() as raw:
        bad = Path(raw) / "bad.json"
        bad.write_text(json.dumps({"schema": 1, "omlx": {}, "packages": {}, "components": [
            {"name": "x", "license": "MIT", "path": "py/../../x", "copy_as": "x.txt"}]}))
        try:
            lic.load_reviewed(bad)
            check("a component path may not climb out of the engine", False)
        except lic.LicenseError:
            check("a component path may not climb out of the engine", True)


def runtime_bundle(tmp: Path, packages: list[tuple]) -> Path:
    root = tmp / "Harbor.app"
    sp = root / lic.RUNTIME_VENV / "lib/python3.13/site-packages"
    sp.mkdir(parents=True)
    (sp.parent / "LICENSE.txt").write_text("PYTHON SOFTWARE FOUNDATION LICENSE VERSION 2")
    for args in packages:
        package(sp, *args[:4], **(args[4] if len(args) > 4 else {}))
    return root


def runtime_reviewed(**packages) -> dict:
    return {"schema": 1, "packages": {name: {"note": "reviewed in test", **entry} for name, entry in packages.items()}}


def test_runtime_notices() -> None:
    with tempfile.TemporaryDirectory() as raw:
        root = runtime_bundle(Path(raw), [
            ("plain", "1.0", "MIT", {"licenses/LICENSE": MIT}),
            ("mplpkg", "2.0", "MPL-2.0", {"licenses/LICENSE": "Mozilla Public License Version 2.0"}),
            ("nofile", "3.0", "Apache-2.0", {}),
        ])
        ok = runtime_reviewed(mplpkg={"class": "weak-copyleft", "source": "https://example.test/mplpkg"},
                              nofile={"class": "permissive", "no_licence_file": True})
        lic.write_runtime_notices(root, ok, python=lic.PYTHON_LICENSES_FOR)
        notice = (root / lic.BUNDLE_LICENSES / lic.RUNTIME_NOTICE_NAME).read_text()
        check("runtime notice lists every installed package",
              all(f"| {name} | {version} |" in notice for name, version in (("plain", "1.0"), ("mplpkg", "2.0"), ("nofile", "3.0"))))
        check("runtime notice gives the reviewed package's source", "https://example.test/mplpkg" in notice)
        check("runtime notice points at CPython's own licence", "lib/python3.13/LICENSE.txt" in notice)
        check("the pinned CPython component licences are copied",
              all((root / lic.PYTHON_LICENSE_DIR / name).is_file() and f"`{name}`" in notice for name in lic.PYTHON_LICENSES))
        lic.validate_runtime(root)
        check("validate_runtime accepts what write_runtime_notices produced", True)

        (root / lic.PYTHON_LICENSE_DIR / "LICENSE.openssl-3.txt").write_text("changed")
        try:
            lic.validate_runtime(root)
            check("validate_runtime refuses a changed component licence", False)
        except lic.LicenseError as exc:
            check("validate_runtime refuses a changed component licence", "openssl" in str(exc))
        try:
            lic.write_runtime_notices(root, runtime_reviewed())
            check("the runtime gate refuses an unreviewed copyleft package", False)
        except lic.LicenseError as exc:
            check("the runtime gate refuses an unreviewed copyleft package", "mplpkg" in str(exc))
        try:
            lic.write_runtime_notices(root, ok, python=("3.99.0", "20990101"))
            check("a different Python build needs its component licences taken again", False)
        except lic.LicenseError as exc:
            check("a different Python build needs its component licences taken again", "3.99.0" in str(exc))

    with tempfile.TemporaryDirectory() as raw:
        root = runtime_bundle(Path(raw), [("gplpkg", "1.0", "GPL-3.0-only", {"licenses/LICENSE": GPL3})])
        try:
            lic.write_runtime_notices(root, runtime_reviewed())
            check("the runtime gate refuses strong copyleft", False)
        except lic.LicenseError as exc:
            check("the runtime gate refuses strong copyleft", "strong-copyleft" in str(exc))

    with tempfile.TemporaryDirectory() as raw:
        try:
            lic.load_reviewed(Path(raw) / "runtime-licenses.json", engine=False)
            check("a missing licence review file is a licence error, not a crash", False)
        except lic.LicenseError as exc:
            check("a missing licence review file is a licence error, not a crash", "missing" in str(exc))

    reviewed_file = lic.load_reviewed(lic.RUNTIME_REVIEWED, engine=False)
    check("runtime-licenses.json loads and every entry has a note",
          all(isinstance(entry.get("note"), str) and entry["note"] for entry in reviewed_file["packages"].values()))
    check("the pinned CPython component licences match their recorded hashes",
          all(lic._python_licence_ok(lic.PYTHON_LICENSE_SOURCE / name, sha)
              for name, (_, sha) in lic.PYTHON_LICENSES.items()))


def test_osv_scan() -> None:
    lock = "alpha==1.0 \\\n    --hash=sha256:00\nBeta_Pkg[extra]==2.0 \\\n    --hash=sha256:11\n    # via alpha\n"
    with tempfile.TemporaryDirectory() as raw:
        path = Path(raw) / "requirements.lock"
        path.write_text(lock)
        check("lock pins are read and names canonicalised",
              osv_scan.lock_packages(path) == [("alpha", "1.0"), ("beta-pkg", "2.0")])

    records = {"GHSA-high": {"id": "GHSA-high", "database_specific": {"severity": "HIGH"}},
               "PYSEC-alias": {"id": "PYSEC-alias", "aliases": ["GHSA-crit"]},
               "GHSA-crit": {"id": "GHSA-crit", "database_specific": {"severity": "CRITICAL"}},
               "GHSA-low": {"id": "GHSA-low", "database_specific": {"severity": "LOW"}}}

    def post(url, body=None):
        if url.endswith("/querybatch"):
            answers = {"alpha": ["GHSA-high", "GHSA-low"], "beta-pkg": ["PYSEC-alias"]}
            return {"results": [{"vulns": [{"id": i} for i in answers.get(q["package"]["name"], [])]}
                                for q in body["queries"]]}
        return records[url.rsplit("/", 1)[1]]

    groups = {"lock": [("alpha", "1.0"), ("beta-pkg", "2.0"), ("gamma", "3.0")]}
    failures, notes = osv_scan.scan(groups, {}, post=post)
    check("HIGH and CRITICAL fail, including a rating found through a GHSA alias",
          len(failures) == 2 and any("GHSA-high" in f for f in failures) and any("PYSEC-alias (CRITICAL)" in f for f in failures))
    check("a LOW advisory is only a note", len(notes) == 1 and "GHSA-low" in notes[0])

    allow = {"GHSA-high": {"packages": {"alpha"}, "reason": "not reachable", "review_by": "2999-01-01"}}
    failures, notes = osv_scan.scan(groups, allow, post=post)
    check("an allowlisted advisory for that package becomes a note",
          len(failures) == 1 and any("allowed until" in n for n in notes))

    with tempfile.TemporaryDirectory() as raw:
        path = Path(raw) / "allow.json"
        path.write_text(json.dumps({"schema": 1, "ignore": {"GHSA-x": {
            "packages": ["alpha"], "reason": "r", "review_by": "2000-01-01"}}}))
        try:
            osv_scan.load_allowlist(path)
            check("an expired allowlist entry fails the scan", False)
        except osv_scan.ScanError:
            check("an expired allowlist entry fails the scan", True)
    check("the committed allowlist loads", isinstance(osv_scan.load_allowlist(), dict))

    malicious = {"PYSEC-mal": {"id": "PYSEC-mal", "aliases": ["MAL-2026-1"]},
                 "GHSA-low": {"id": "GHSA-low", "database_specific": {"severity": "LOW"}}}

    def post_malicious(url, body=None):
        if url.endswith("/querybatch"):
            answers = {"alpha": ["MAL-2026-2"], "beta-pkg": ["PYSEC-mal"], "gamma": ["GHSA-low"]}
            return {"results": [{"vulns": [{"id": i} for i in answers.get(q["package"]["name"], [])]}
                                for q in body["queries"]]}
        identifier = url.rsplit("/", 1)[1]
        if identifier.startswith("MAL-"):
            raise AssertionError("a MAL- id needs no record fetch")
        return malicious[identifier]

    allow_mal = {"MAL-2026-2": {"packages": {"alpha"}, "reason": "r", "review_by": "2999-01-01"}}
    failures, notes = osv_scan.scan(groups, allow_mal, post=post_malicious)
    check("a malicious-package record fails, by id or alias, even when allowlisted",
          len(failures) == 2 and any("MAL-2026-2 (MALICIOUS)" in f for f in failures)
          and any("PYSEC-mal (MALICIOUS)" in f for f in failures) and len(notes) == 1)

    def short(url, body=None):
        return {"results": []}
    try:
        osv_scan.query([("alpha", "1.0")], post=short)
        check("a reply that does not match the query is refused", False)
    except osv_scan.ScanError:
        check("a reply that does not match the query is refused", True)


def test_hygiene_scan() -> None:
    failed_before = FAIL
    for email, bad in (("someone@users.noreply.github.com", False), ("noreply@github.com", False),
                       ("dev@example.test", False), ("account@Some-MacBook.local", True),
                       ("account@hostname", True), ("account@box.lan", True), ("nobody", True)):
        check(f"commit email {email!r} {'refused' if bad else 'accepted'}",
              (hygiene_scan.identity_problem(email) is not None) == bad)
    log = "a" * 40 + "\0account@host.local\0noreply@github.com\n"
    findings = hygiene_scan.commit_findings("base", "head", log=log)
    check("a machine-local author email fails without printing the address",
          len(findings) == 1 and "host.local" not in findings[0] and "author" in findings[0])

    # Built from pieces so this file holds no credential-shaped literal.
    secret = "GOCSPX" + "-" + "x" * 28
    key = "AI" + "za" + "B" * 35
    block = "-----BEGIN " + "RSA PRIVATE KEY-----"
    diff = "\n".join([
        "diff --git a/app/x.swift b/app/x.swift", "--- a/app/x.swift", "+++ b/app/x.swift",
        "@@ -1,0 +10,4 @@",
        f"+let secret = \"{secret}\"",
        f"+let key = \"{key}\"  // hygiene-scan: allow",
        "+let home = \"/Users/" + "someperson/Documents\"",
        f"+{block}",
        "diff --git a/tests/DiagnosticReportChecks.swift b/tests/DiagnosticReportChecks.swift",
        "--- a/tests/DiagnosticReportChecks.swift", "+++ b/tests/DiagnosticReportChecks.swift",
        "@@ -5,0 +6,1 @@", f"+let fake = \"{key}\"",
        "diff --git a/old.txt b/old.txt", "--- a/old.txt", "+++ /dev/null", "@@ -1,1 +0,0 @@", f"-{secret}",
    ])
    failures, warnings = hygiene_scan.diff_findings(diff)
    check("added credentials fail with file, line and rule",
          sorted(failures) == [("app/x.swift", 10, "Google OAuth client secret"), ("app/x.swift", 13, "Private key")])
    check("a home folder path is a warning only", warnings == [("app/x.swift", 12, "absolute home folder path")])
    check("placeholder home paths are not reported",
          hygiene_scan.diff_findings("diff --git a/doc.md b/doc.md\n+++ b/doc.md\n@@ -0,0 +1,1 @@\n"
                                     "+/Users/you/Downloads and /Users/Shared/x\n")[1] == [])

    # Names git writes quoted or tab-ended are still scanned, under their real names.
    def added(target: str) -> list:
        return hygiene_scan.diff_findings(f"diff --git a/x b/x\n--- /dev/null\n+++ {target}\n@@ -0,0 +1,1 @@\n"
                                          f"+key = \"{key}\"\n")[0]
    for target, name in (('"b/docs/say \\"hi\\".md"\t', 'docs/say "hi".md'),
                         ('"b/docs/back\\\\slash x.md"\t', "docs/back\\slash x.md"),
                         ('"b/docs/tab\\there .md"\t', "docs/tab\there .md"),
                         ('"b/docs/caf\\303\\251-notes.md"', "docs/café-notes.md"),
                         ("b/docs/café-notes.md", "docs/café-notes.md"),
                         ("b/docs/meeting notes.md\t", "docs/meeting notes.md"),
                         ('"b/docs/say \\"hi\\"\\tnow.md"', 'docs/say "hi"\tnow.md'),
                         ('"b/docs/back\\\\slash.md"', "docs/back\\slash.md")):
        check(f"a credential in {target!r} is found under {name!r}",
              added(target) == [(name, 1, "Google API key")], str(added(target)))
    check("a quoted name keeps the allow list",
          added('"b/tests/DiagnosticReportChecks.swift"') == [])
    calls = []
    real_git = hygiene_scan._git
    hygiene_scan._git = lambda *args, config=(): calls.append((args, config)) or ""
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            hygiene_scan.main(["--base", "base", "--head", "head"])
    finally:
        hygiene_scan._git = real_git
    diff_call = next((call for call in calls if call[0][:1] == ("diff",)), None)
    check("the pull request diff is read with core.quotePath=false, b/ targets, as text, no renames",
          diff_call is not None and diff_call[1] == ("core.quotePath=false", "diff.suppressBlankEmpty=false")
          and {"--dst-prefix=b/", "--text", "--no-textconv", "--no-renames", "--no-ext-diff",
               "--submodule=short", "--inter-hunk-context=0"} <= set(diff_call[0]),
          str(calls))
    hygiene_scan_structure(secret, key)
    hygiene_scan_real_git(secret, key)
    if "pytest" in sys.modules:     # check() only counts; make pytest see a failure here too
        assert FAIL == failed_before, "a hygiene scan check failed; see the lines marked FAIL above"


def hygiene_scan_structure(secret: str, key: str) -> None:
    """The diff is read by its structure: no added line can pass for a header, or be skipped."""
    def scan(diff: str):
        try:
            return hygiene_scan.diff_findings(diff)[0]
        except hygiene_scan.DiffError as exc:
            return f"DiffError: {exc}"

    forged = ("diff --git a/x b/x\nnew file mode 100644\nindex 0000000..1111111\n--- /dev/null\n+++ b/x\n"
              "@@ -0,0 +1,3 @@\n+++ b/tests/DiagnosticReportChecks.swift\n"
              f"+k={secret}\n+j={secret}\n")
    check("an added line reading '++ b/<allowed file>' is content, not a header",
          scan(forged) == [("x", 2, "Google OAuth client secret"), ("x", 3, "Google OAuth client secret")],
          str(scan(forged)))
    check("a diff with no 'diff --git' line is refused, not read",
          str(scan(forged.split("\n", 1)[1])).startswith("DiffError"))
    removed = ("diff --git a/y b/y\nindex 1111111..2222222 100644\n--- a/y\n+++ b/y\n@@ -3,2 +3,2 @@\n"
               "--- a/tests/DiagnosticReportChecks.swift\n-+++ /dev/null\n"
               f"+one {secret}\n++++ /dev/null\n")
    check("removed lines reading '-- a/...' and added '+++ /dev/null' stay content",
          scan(removed) == [("y", 3, "Google OAuth client secret")], str(scan(removed)))

    # A real-looking multi-file diff: every shape git writes for --unified=0.
    diff = "\n".join([
        "diff --git a/app/main.py b/app/main.py", "index 1111111..2222222 100644",
        "--- a/app/main.py", "+++ b/app/main.py",
        "@@ -4 +4 @@ def start():", "-    token = None", f"+    token = \"{key}\"",
        "@@ -10,0 +11,2 @@", "+    pass", f"+    other = \"{secret}\"",
        "@@ -20,2 +21,0 @@", "-    a", "-    b",
        "diff --git a/run.sh b/run.sh", "old mode 100644", "new mode 100755",
        "diff --git a/empty.txt b/empty.txt", "new file mode 100644", "index 0000000..e69de29",
        "diff --git a/docs/a b/c.md b/docs/a b/c.md", "new file mode 100644", "index 0000000..3333333",
        "--- /dev/null", "+++ b/docs/a b/c.md\t", "@@ -0,0 +1,2 @@", "+crlf line\r", f"+key {key}\r",
        "\\ No newline at end of file",
        "diff --git a/dev/null b/dev/null", "new file mode 100644", "index 0000000..4444444",
        "--- /dev/null", "+++ b/dev/null", "@@ -0,0 +1 @@", f"+{secret}",
        "diff --git a/gone.md b/gone.md", "deleted file mode 100644", "index 5555555..0000000",
        "--- a/gone.md", "+++ /dev/null", "@@ -1,2 +0,0 @@", f"-{secret}", "-bye",
        "\\ No newline at end of file",
        "diff --git a/long.txt b/long.txt", "index 6666666..7777777 100644", "--- a/long.txt", "+++ b/long.txt",
        "@@ -1 +1 @@", "-x", "+" + "y" * 200_000 + secret + "z" * 200_000, "",
    ])
    check("a multi-file diff reports each added credential once, at its line",
          scan(diff) == [("app/main.py", 4, "Google API key"), ("app/main.py", 12, "Google OAuth client secret"),
                         ("docs/a b/c.md", 2, "Google API key"), ("dev/null", 1, "Google OAuth client secret"),
                         ("long.txt", 1, "Google OAuth client secret")], str(scan(diff))[:500])

    # Lines end at "\n" only, as git counts them.
    one = "diff --git a/n b/n\n--- /dev/null\n+++ b/n\n@@ -0,0 +1 @@\n+safe{}key={}\n"
    for sep in ("\u2028", "\u2029", "\u0085", "\x0b", "\x0c", "\x1c", "\x1e", "\r"):
        check(f"a credential after {sep!r} in an added line is found",
              scan(one.format(sep, secret)) == [("n", 1, "Google OAuth client secret")], str(scan(one.format(sep, secret))))
    name = "x\u2028+++ b/tests/DiagnosticReportChecks.swift"
    crafted = f"diff --git a/{name} b/{name}\n--- /dev/null\n+++ b/{name}\t\n@@ -0,0 +1 @@\n+k={secret}\n"
    check("a file name holding U+2028 cannot forge an allow-listed header",
          scan(crafted) == [(name, 1, "Google OAuth client secret")], str(scan(crafted)))

    # Anything the scan cannot account for stops it.
    head = "diff --git a/m b/m\n--- a/m\n+++ b/m\n"
    for label, bad in (("more added lines than the hunk says", head + f"@@ -0,0 +1 @@\n+a\n+{secret}\n"),
                       ("a diff that ends inside a hunk", head + "@@ -0,0 +1,2 @@\n+a\n"),
                       ("a file shown as binary", "diff --git a/p b/p\nBinary files a/p and b/p differ\n"),
                       ("a hunk with no file name", "diff --git a/q b/q\n@@ -0,0 +1 @@\n+a\n"),
                       ("an unknown header line", "diff --git a/r b/r\nsomething new\n"),
                       ("a target without b/", "diff --git a/s b/s\n--- a/s\n+++ c/s\n@@ -0,0 +1 @@\n+a\n")):
        check(f"{label} is refused", str(scan(bad)).startswith("DiffError"), str(scan(bad)))

    real_git = hygiene_scan._git
    hygiene_scan._git = lambda *args, config=(): "diff --git a/t b/t\n+++ b/t\n@@ -0,0 +1 @@\n" if args[0] == "diff" else ""
    err = io.StringIO()
    try:
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            code = hygiene_scan.main(["--base", "base", "--head", "head"])
    finally:
        hygiene_scan._git = real_git
    check("a diff the scan cannot read exits 2, not completed", code == 2 and "HYGIENE SCAN NOT COMPLETED" in err.getvalue(),
          f"{code} {err.getvalue()!r}")
    check("printed names show odd bytes and control characters as escapes",
          hygiene_scan.printable("lat\udce9\n::error x.md") == "lat\\xe9\\n::error x.md"
          and hygiene_scan._property("a,b:c%\nd") == "a%2Cb%3Ac%25\\nd")


def hygiene_scan_real_git(secret: str, key: str) -> None:
    """End to end with a real git: crafted names and contents, built without touching the disk's names."""
    if shutil.which("git") is None:
        print("  skip real-git hygiene checks: no git")
        return
    env = dict(os.environ, GIT_AUTHOR_NAME="Test", GIT_AUTHOR_EMAIL="dev@example.test",
               GIT_COMMITTER_NAME="Test", GIT_COMMITTER_EMAIL="dev@example.test", GIT_CONFIG_NOSYSTEM="1",
               GIT_CONFIG_GLOBAL=os.devnull)
    env.pop("GITHUB_ACTIONS", None)

    def git(*args: str, data: bytes = b"") -> str:
        return subprocess.run(["git", *args], input=data, capture_output=True, check=True, env=env,
                              cwd=repo).stdout.decode().strip()

    def tree(entries: dict[bytes, bytes | str]) -> str:
        rows = b""
        for name, value in entries.items():
            if isinstance(value, str):
                rows += b"040000 tree " + value.encode() + b"\t" + name + b"\0"
            else:
                blob = git("hash-object", "-w", "--stdin", data=value)
                rows += b"100644 blob " + blob.encode() + b"\t" + name + b"\0"
        return git("mktree", "-z", data=rows)

    tmp = tempfile.mkdtemp()
    repo = Path(tmp)
    cwd = os.getcwd()
    try:
        git("init", "-q", ".")
        line = f"k={secret}\n".encode()
        base = git("commit-tree", tree({b"old.md": b"hello\nthere\n", b"gone.md": line}), "-m", "base")
        head_tree = tree({
            b"moved.md": b"hello\nthere\n" + line,                       # a rename, read whole
            b"lat\xe9.md": line,                                          # not UTF-8
            "x\u2028+++ b".encode(): tree({b"tests": tree({b"DiagnosticReportChecks.swift": line})}),
            b'a "b".md': line, b"back\\slash x.md": line,
            b"forged.md": b"top\n++ b/tests/DiagnosticReportChecks.swift\n" + line,
            b"bin.dat": b"a\0b\n" + line,                                 # git would call it binary
            b"crlf.md": b"one\r\n" + line.replace(b"\n", b"\r\n") + b"lone\rk=" + secret.encode(),
            b".gitattributes": b"*.md -diff\n",
            b"empty.txt": b"", b"empty2.txt": line,
            b"dev": tree({b"null": line}),
        })
        head = git("commit-tree", head_tree, "-p", base, "-m", "head")
        out, err = io.StringIO(), io.StringIO()
        os.chdir(repo)
        saved = os.environ.pop("GITHUB_ACTIONS", None)
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = hygiene_scan.main(["--base", base, "--head", head])
        finally:
            os.chdir(cwd)
            if saved is not None:
                os.environ["GITHUB_ACTIONS"] = saved
        text = out.getvalue()
        expected = ["moved.md:3", "lat\\xe9.md:1", "x\\u2028+++ b/tests/DiagnosticReportChecks.swift:1",
                    'a "b".md:1', "back\\slash x.md:1", "forged.md:3", "bin.dat:2", "crlf.md:2", "crlf.md:3",
                    "empty2.txt:1", "dev/null:1"]
        missing = [where for where in expected if f"FAIL: {where}: possible" not in text]
        check("real git: every crafted file's credential is reported", code == 1 and not missing,
              f"code={code} missing={missing} err={err.getvalue()!r}")
        check("real git: the count is exact", "11 possible credentials" in text, text[-200:])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main() -> int:
    for fn in (test_classification, test_packages_and_gate, test_notices_written, test_reviewed_file,
               test_bypass_cases, test_components_listed, test_second_audit_bypasses,
               test_runtime_notices, test_osv_scan, test_hygiene_scan):
        print(fn.__name__)
        fn()
    print(f"\n{PASS} passed, {FAIL} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
