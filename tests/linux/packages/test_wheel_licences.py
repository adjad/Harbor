"""Every bundled Python package has a licence record, or the build stops."""
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "linux" / "packaging"))

import wheel_licences  # noqa: E402


@pytest.fixture(autouse=True)
def _invented_thing_was_checked(monkeypatch):
    monkeypatch.setitem(wheel_licences.CHECKED, "invented-thing", "1.0")


def _wheel(site: Path, name="Invented_Thing", licence="License-Expression: MIT", text="MIT License\n", libraries=()):
    info = site / f"{name}-1.0.dist-info"
    info.mkdir(parents=True)
    (info / "METADATA").write_text(f"Metadata-Version: 2.4\nName: {name}\nVersion: 1.0\n{licence}\n\nGPL is only discussed.\n")
    if text is not None:
        (info / "LICENSE").write_text(text)
    record = []
    for library in libraries:
        path = site / f"{name}.libs" / library
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(b"")
        record.append(f"{name}.libs/{library},sha256=x,0")
    (info / "RECORD").write_text("\n".join(record))


def test_a_package_with_its_licence_passes_and_is_listed(tmp_path):
    _wheel(tmp_path / "site")
    records, problems = wheel_licences.survey(tmp_path / "site", tmp_path / "extra")
    assert problems == []
    assert "| invented-thing | 1.0 | MIT |  |" in wheel_licences.notice_lines(records)


def test_a_package_without_a_licence_file_needs_one_in_the_repository(tmp_path):
    _wheel(tmp_path / "site", text=None)
    assert wheel_licences.survey(tmp_path / "site", tmp_path / "extra")[1] == [
        "invented-thing 1.0 carries no licence file"]
    (tmp_path / "extra" / "invented-thing").mkdir(parents=True)
    (tmp_path / "extra" / "invented-thing" / "LICENSE").write_text("MIT License\n")
    records, problems = wheel_licences.survey(tmp_path / "site", tmp_path / "extra")
    assert problems == [] and [path.name for path in records[0]["added"]] == ["LICENSE"]


@pytest.mark.parametrize("licence, refused", [
    ("License-Expression: GPL-3.0-or-later", True), ("License: AGPL-3.0", True),
    ("Classifier: License :: OSI Approved :: GNU General Public License v3 (GPLv3)", True),
    ("License: CC-BY-NC-4.0 (non-commercial)", True), ("License-Expression: LGPL-2.1-or-later", False),
    ("Classifier: License :: OSI Approved :: GNU Lesser General Public License v3 (LGPLv3)", False),
    ("License-Expression: Apache-2.0", False)])
def test_a_licence_harbor_cannot_carry_stops_the_build(tmp_path, licence, refused):
    _wheel(tmp_path / "site", licence=licence)
    problems = wheel_licences.survey(tmp_path / "site", tmp_path / "extra")[1]
    assert bool(problems) is refused, problems


def test_each_native_library_is_listed_and_named_in_a_licence_text(tmp_path, monkeypatch):
    _wheel(tmp_path / "site", libraries=["libtiny-0a1b2c3d.so.1.2", "libother.so"], text="MIT\n\nTINY\n")
    monkeypatch.setitem(wheel_licences.NATIVE, "invented-thing", {"libtiny": "TINY"})
    assert wheel_licences.survey(tmp_path / "site", tmp_path / "extra")[1] == [
        "invented-thing bundles libother, which wheel_licences.py does not list"]
    monkeypatch.setitem(wheel_licences.NATIVE, "invented-thing", {"libtiny": "TINY", "libother": "OTHER"})
    assert wheel_licences.survey(tmp_path / "site", tmp_path / "extra")[1] == [
        "invented-thing's licence files have no line 'OTHER' for libother"]


MODULE = "thing.cpython-313-x86_64-linux-gnu.so"


def _survey(tmp_path):
    return wheel_licences.survey(tmp_path / "site", tmp_path / "extra")[1]


def test_a_stray_library_is_reported_whatever_its_name(tmp_path):
    _wheel(tmp_path / "site")
    (tmp_path / "site" / "libstray.so.1").write_bytes(b"")
    (tmp_path / "site" / "helper").write_bytes(b"\x7fELF...")
    (tmp_path / "site" / "data").write_bytes(b"not a program")
    assert _survey(tmp_path) == ["helper belongs to no package", "libstray.so.1 belongs to no package"]


@pytest.mark.parametrize("library, name", [("tiny-0a1b2c3d.so.1.2", "tiny"), ("engine.so", "engine")])
def test_a_library_whose_name_does_not_start_with_lib_is_not_overlooked(tmp_path, library, name):
    _wheel(tmp_path / "site", libraries=[library])
    assert _survey(tmp_path) == [f"invented-thing bundles {name}, which wheel_licences.py does not list"]


def test_an_empty_licence_file_is_no_licence(tmp_path):
    _wheel(tmp_path / "site", text=" \n")
    (tmp_path / "extra" / "invented-thing").mkdir(parents=True)
    (tmp_path / "extra" / "invented-thing" / "NOTICE").write_text("")
    assert _survey(tmp_path) == ["invented-thing 1.0's LICENSE is empty", "wheel-licenses/invented-thing/NOTICE is empty"]


def test_code_built_into_a_module_needs_its_notice(tmp_path, monkeypatch):
    _wheel(tmp_path / "site", libraries=[MODULE], text="MIT\n\nTINY\n")
    assert len(_survey(tmp_path)) == 1 and "list it in COMPILED" in _survey(tmp_path)[0]
    monkeypatch.setitem(wheel_licences.COMPILED, "invented-thing", {"tiny": "TINY"})
    assert _survey(tmp_path) == []
    monkeypatch.setitem(wheel_licences.COMPILED, "invented-thing", {"tiny": "TINY", "other": "OTHER"})
    assert _survey(tmp_path) == ["invented-thing's licence files have no line 'OTHER' for other, which is built into it"]


def test_every_rust_package_a_wheel_names_is_in_the_notices(tmp_path, monkeypatch):
    _wheel(tmp_path / "site", libraries=[MODULE])
    monkeypatch.setitem(wheel_licences.COMPILED, "invented-thing", {})
    boxes = tmp_path / "site" / "Invented_Thing-1.0.dist-info" / "sboms"
    boxes.mkdir()
    (boxes / "x.cyclonedx.json").write_text(json.dumps({"components": [
        {"name": "one", "version": "1.2", "licenses": [{"expression": "MIT OR Apache-2.0"}]},
        {"name": "two", "version": "3", "licenses": [{"license": {"id": "MIT"}}]}]}))
    (tmp_path / "extra" / "invented-thing").mkdir(parents=True)
    notice = tmp_path / "extra" / "invented-thing" / "RUST-PACKAGES.txt"
    notice.write_text("one 1.2: MIT OR Apache-2.0\ntwo 2: MIT\n")
    assert _survey(tmp_path) == ["invented-thing's RUST-PACKAGES.txt lacks two 3; run rust_notices.py"]
    notice.write_text("one 1.2: MIT OR Apache-2.0\ntwo 3: MIT\n")
    assert _survey(tmp_path) == []


def test_what_a_wheel_names_besides_rust_is_listed_with_its_version(tmp_path, monkeypatch):
    _wheel(tmp_path / "site", libraries=[MODULE], text="MIT\n\nTiny 1.2 is built in.\n")
    boxes = tmp_path / "site" / "Invented_Thing-1.0.dist-info" / "sboms"
    boxes.mkdir()
    box = {"components": [{"name": "tiny", "version": "1.2", "purl": "pkg:generic/tiny@1.2"},
                          {"name": "own", "version": "1", "purl": "pkg:cargo/own@1?download_url=file://own"}]}
    (boxes / "x.json").write_text(json.dumps(box))
    monkeypatch.setitem(wheel_licences.COMPILED, "invented-thing", {"tiny": "Tiny 1.2 is built in."})
    assert _survey(tmp_path) == []
    box["components"][0]["version"] = "1.3"
    (boxes / "x.json").write_text(json.dumps(box))
    assert _survey(tmp_path) == ["invented-thing says tiny 1.3 is built into it, which COMPILED does not name"]


def test_a_notice_holds_only_for_the_wheel_version_it_was_checked_against(tmp_path, monkeypatch):
    _wheel(tmp_path / "site", libraries=[MODULE])
    monkeypatch.setitem(wheel_licences.COMPILED, "invented-thing", {})
    assert _survey(tmp_path) == []
    for checked in ("0.9", None):
        monkeypatch.setitem(wheel_licences.CHECKED, "invented-thing", checked)
        assert len(_survey(tmp_path)) == 1 and "look them up again" in _survey(tmp_path)[0]


def test_another_cffi_is_refused_with_every_text_in_place(tmp_path):
    _wheel(tmp_path / "site", name="cffi", libraries=[MODULE])
    metadata = tmp_path / "site" / "cffi-1.0.dist-info" / "METADATA"
    for version, refused in (("2.1.1", False), ("9.9.9", True)):
        metadata.write_text(f"Metadata-Version: 2.4\nName: cffi\nVersion: {version}\nLicense-Expression: MIT\n\n")
        problems = wheel_licences.survey(tmp_path / "site")[1]
        assert [problem.split(":")[0] for problem in problems] == (["cffi 9.9.9"] if refused else [])


def test_the_checked_versions_are_the_locked_ones():
    lock = (ROOT / "build-support" / "requirements-linux-runtime.lock").read_text()
    locked = dict(re.findall(r"^([A-Za-z0-9_.-]+)==([^ ;\\]+)", lock, re.M))
    checked = {name: version for name, version in wheel_licences.CHECKED.items() if name != "invented-thing"}
    assert checked == {name: locked[name] for name in checked}
    folders = {path.name for path in wheel_licences.EXTRA.iterdir() if path.is_dir()}
    assert set(checked) == {*wheel_licences.COMPILED, *wheel_licences.NATIVE, *folders}


def test_each_part_a_wheel_lists_is_covered_or_explained(tmp_path, monkeypatch):
    _wheel(tmp_path / "site", libraries=[MODULE], text="MIT\n\nTINY\n")
    boxes = tmp_path / "site" / "Invented_Thing-1.0.dist-info" / "sboms"
    boxes.mkdir()
    (boxes / "x.json").write_text(json.dumps({"components": [
        {"name": "Thing._own", "purl": "pkg:pypi/invented-thing@1.0#c-ext"}, {"name": "tiny"}, {"name": "helper"},
        {"name": "new", "purl": "pkg:rpm/new@1"}]}))
    monkeypatch.setitem(wheel_licences.COMPILED, "invented-thing", {})
    monkeypatch.setitem(wheel_licences.PARTS, "invented-thing", {"tiny": "TINY", "helper": None})
    assert _survey(tmp_path) == ["invented-thing says new is part of it, which PARTS does not name"]
    monkeypatch.setitem(wheel_licences.PARTS, "invented-thing", {"tiny": "OTHER", "helper": None, "new": None})
    assert _survey(tmp_path) == ["invented-thing's licence files have no line 'OTHER' for tiny"]


def test_a_part_harbor_cannot_carry_is_looked_for_in_the_compiled_files(tmp_path, monkeypatch):
    _wheel(tmp_path / "site", libraries=[MODULE])
    monkeypatch.setitem(wheel_licences.COMPILED, "invented-thing", {})
    monkeypatch.setitem(wheel_licences.ABSENT, "invented-thing", {"refused": b"refused_init"})
    assert _survey(tmp_path) == []
    (tmp_path / "site" / "Invented_Thing.libs" / MODULE).write_bytes(b"..refused_init..")
    assert _survey(tmp_path) == [f"invented-thing's {MODULE} holds refused, which Harbor cannot carry"]


def test_the_texts_in_the_repository_name_what_they_are_for():
    for package, inside in wheel_licences.COMPILED.items():
        folder = wheel_licences.EXTRA / package
        texts = "".join(path.read_text(encoding="utf-8") for path in folder.glob("*")) if folder.is_dir() else ""
        if package in ("cffi", "cryptography", "lxml", "pyyaml", "uvloop"):
            assert any(heading in texts for heading in inside.values()), package
    assert "version 2.1" in (wheel_licences.EXTRA / "lxml" / "libiconv-COPYING.LIB").read_text().lower()
