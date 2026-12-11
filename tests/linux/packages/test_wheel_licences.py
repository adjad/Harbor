"""Every bundled Python package has a licence record, or the build stops."""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "linux" / "packaging"))

import wheel_licences  # noqa: E402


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


def test_an_extension_module_is_not_a_library_and_a_stray_library_is_reported(tmp_path):
    _wheel(tmp_path / "site")
    (tmp_path / "site" / "lib.cpython-313-x86_64-linux-gnu.so").write_bytes(b"")
    (tmp_path / "site" / "libstray.so.1").write_bytes(b"")
    assert wheel_licences.survey(tmp_path / "site", tmp_path / "extra")[1] == ["libstray.so.1 belongs to no package"]
