"""Unit and roundtrip tests for Harbor's headless macOS DMG builder."""

from __future__ import annotations

import importlib.util
import os
import plistlib
import shutil
import struct
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
DMG_MODULE_PATH = REPO_ROOT / "build-support" / "dmg.py"
BACKGROUND_TIFF_PATH = REPO_ROOT / "build-support" / "dmg_assets" / "background.tiff"


def _load_dmg_module():
    spec = importlib.util.spec_from_file_location("harbor_dmg_builder", DMG_MODULE_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


dmg = _load_dmg_module()


class TestAliasV2:
    def test_alias_v2_roundtrip_and_alignment(self):
        raw = dmg.build_alias_v2(
            volume_name="Harbor",
            target_rel_path=".background/background.tiff",
            target_cnid=42,
            parent_cnid=17,
            volume_created_unix=1700000000.0,
            target_created_unix=1700000123.0,
        )
        assert len(raw) >= 150
        assert len(raw) % 2 == 0

        parsed = dmg.parse_alias_v2(raw)
        assert parsed["version"] == 2
        assert parsed["rec_size"] == len(raw)
        assert parsed["kind"] == 0
        assert parsed["fs_type"] == b"H+"
        assert parsed["volume_name"] == "Harbor"
        assert parsed["filename"] == "background.tiff"
        assert parsed["parent_cnid"] == 17
        assert parsed["target_cnid"] == 42
        assert parsed["posix_path"] == ".background/background.tiff"
        assert parsed["mount_point"] == "/Volumes/Harbor"
        assert parsed["carbon_path"] == "Harbor:.background:background.tiff"
        assert parsed["unicode_filename"] == "background.tiff"
        assert parsed["unicode_volume_name"] == "Harbor"

    def test_alias_v2_odd_length_strings_and_unicode(self):
        raw = dmg.build_alias_v2(
            volume_name="Harbor App 2",
            target_rel_path=".bg/img1.tiff",
            target_cnid=1001,
            parent_cnid=99,
        )
        parsed = dmg.parse_alias_v2(raw)
        assert parsed["volume_name"] == "Harbor App 2"
        assert parsed["filename"] == "img1.tiff"
        assert parsed["posix_path"] == ".bg/img1.tiff"
        assert parsed["mount_point"] == "/Volumes/Harbor App 2"


class TestDSStoreWriter:
    def test_bud1_header_and_buddy_allocator_invariants(self):
        layout = dmg.DMGLayout()
        alias = dmg.build_alias_v2("Harbor", ".background/background.tiff", 42, 17)
        blob = dmg.build_dmg_ds_store("Harbor.app", layout, alias)

        assert struct.unpack(">I", blob[:4])[0] == 1
        magic, root_off, root_sz, root_off_dup = struct.unpack(">4sIII", blob[4:20])
        assert magic == b"Bud1"
        assert root_off == root_off_dup
        assert root_sz >= 2048

        # Verify buddy allocator spans + free lists partition the entire 2^31 virtual space
        buf = blob[4:]
        rb = buf[root_off : root_off + root_sz]
        nblocks, _ = struct.unpack(">II", rb[:8])
        spans = [(0, 32)]  # Bud1 header at 0..32
        for i in range(nblocks):
            addr = struct.unpack(">I", rb[8 + 4 * i : 12 + 4 * i])[0]
            spans.append((addr & ~0x1F, 1 << (addr & 0x1F)))

        pos = 8 + ((nblocks + 255) // 256) * 256 * 4
        toc_cnt = struct.unpack(">I", rb[pos : pos + 4])[0]
        pos += 4
        for _ in range(toc_cnt):
            nlen = rb[pos]
            pos += 1 + nlen + 4

        for order in range(32):
            cnt = struct.unpack(">I", rb[pos : pos + 4])[0]
            pos += 4
            for _ in range(cnt):
                off = struct.unpack(">I", rb[pos : pos + 4])[0]
                pos += 4
                spans.append((off, 1 << order))

        spans.sort()
        cursor = 0
        for off, size in spans:
            assert off == cursor, f"Gap or overlap at {cursor:#x}, next span {(off, size)}"
            assert off % size == 0
            cursor += size
        assert cursor == (1 << 31)

    def test_dmg_ds_store_records_roundtrip(self):
        layout = dmg.DMGLayout()
        alias = dmg.build_alias_v2("Harbor", ".background/background.tiff", 101, 22)
        blob = dmg.build_dmg_ds_store("Harbor.app", layout, alias)

        parsed = dmg.parse_ds_store(blob)
        by_key = {(r.filename, r.code): r for r in parsed}

        # Verify sorted order
        keys = [r.sort_key() for r in parsed]
        assert keys == sorted(keys)

        # Verify window & view settings
        bwsp = plistlib.loads(by_key[(".", "bwsp")].value)
        assert bwsp["ContainerShowSidebar"] is False
        assert bwsp["ShowPathbar"] is False
        assert bwsp["ShowSidebar"] is False
        assert bwsp["ShowStatusBar"] is False
        assert bwsp["ShowTabView"] is False
        assert bwsp["ShowToolbar"] is False
        assert bwsp["WindowBounds"] == layout.window_bounds_str

        icvp = plistlib.loads(by_key[(".", "icvp")].value)
        assert icvp["viewOptionsVersion"] == 1
        assert icvp["backgroundType"] == 2
        assert icvp["iconSize"] == float(layout.icon_size)
        assert icvp["textSize"] == float(layout.text_size)
        assert icvp["gridSpacing"] == float(layout.grid_spacing)
        assert icvp["arrangeBy"] == "none"
        assert icvp["labelOnBottom"] is True
        assert icvp["showIconPreview"] is True
        assert icvp["showItemInfo"] is False
        assert icvp["backgroundColorRed"] < 0.1
        assert icvp["backgroundColorGreen"] < 0.1
        assert icvp["backgroundColorBlue"] < 0.1

        alias_back = dmg.parse_alias_v2(icvp["backgroundImageAlias"])
        assert alias_back["volume_name"] == "Harbor"
        assert alias_back["filename"] == "background.tiff"
        assert alias_back["target_cnid"] == 101
        assert alias_back["parent_cnid"] == 22

        assert by_key[(".", "vSrn")].value == 1
        assert by_key[(".", "icvl")].value == "icnv"
        assert by_key[(".", "vstl")].value == "icnv"

        assert dmg.decode_iloc(by_key[("Harbor.app", "Iloc")].value) == layout.app_pos
        assert dmg.decode_iloc(by_key[("Applications", "Iloc")].value) == layout.applications_pos

        for hidden in (".background", ".DS_Store", ".VolumeIcon.icns", ".fseventsd"):
            hx, hy = dmg.decode_iloc(by_key[(hidden, "Iloc")].value)
            assert hx >= layout.content_width
            assert hy >= layout.content_height

    def test_ds_store_multi_page_btree_split(self):
        # Generate > 4096 bytes of records to exercise the 2-level B-tree split path.
        records = [
            dmg.DSStoreRecord(f"item_{i:03d}.txt", "Iloc", "blob", dmg.encode_iloc(i * 10, i * 20))
            for i in range(140)
        ]
        records.append(dmg.DSStoreRecord(".", "vSrn", "long", 1))
        records.append(dmg.DSStoreRecord("notes.txt", "cmmt", "ustr", "Harbor local note"))
        records.append(dmg.DSStoreRecord("flag.txt", "ptbN", "bool", True))
        records.append(dmg.DSStoreRecord("size.txt", "lg1S", "comp", 123456789))

        blob = dmg.build_ds_store(records)
        parsed = dmg.parse_ds_store(blob)
        assert len(parsed) == len(records)
        by_key = {(r.filename, r.code): r for r in parsed}
        assert by_key[("notes.txt", "cmmt")].value == "Harbor local note"
        assert by_key[("flag.txt", "ptbN")].value is True
        assert by_key[("size.txt", "lg1S")].value == 123456789
        assert dmg.decode_iloc(by_key[("item_099.txt", "Iloc")].value) == (990, 1980)


class TestBackgroundAsset:
    def test_committed_hidpi_background_tiff(self):
        assert BACKGROUND_TIFF_PATH.is_file(), f"Missing {BACKGROUND_TIFF_PATH}"
        size_bytes = BACKGROUND_TIFF_PATH.stat().st_size
        assert 10_000 < size_bytes < 1_500_000, f"Unexpected TIFF size: {size_bytes} bytes"

        pil_image = pytest.importorskip("PIL.Image")
        with pil_image.open(BACKGROUND_TIFF_PATH) as img:
            assert getattr(img, "n_frames", 1) == 2
            img.seek(0)
            assert img.size == (660, 400)
            img.seek(1)
            assert img.size == (1320, 800)


def _can_exec_dmg_tools() -> bool:
    """Return False inside Simulation QA's Seatbelt sandbox where hdiutil/codesign exec is denied."""
    if sys.platform != "darwin" or os.environ.get("HARBOR_BUILD_FIXTURE_PREFIX"):
        return False
    try:
        subprocess.run(["/usr/bin/hdiutil", "help"], capture_output=True, timeout=5)
        if shutil.which("codesign"):
            subprocess.run(["/usr/bin/codesign", "--version"], capture_output=True, timeout=5)
    except PermissionError:
        return False
    except OSError:
        return False
    return True


@pytest.mark.skipif(sys.platform != "darwin", reason="hdiutil DMG roundtrip requires macOS")
@pytest.mark.skipif(
    not _can_exec_dmg_tools(),
    reason="hdiutil/codesign execution is blocked inside the Simulation QA Seatbelt sandbox",
)
class TestMacOSDMGRoundtrip:
    def test_headless_build_and_mount_roundtrip(self, tmp_path: Path):
        # Create a minimal ad-hoc signed dummy .app bundle with an internal symlink
        dummy_app = tmp_path / "HarborTest.app"
        macos_dir = dummy_app / "Contents" / "MacOS"
        res_dir = dummy_app / "Contents" / "Resources"
        macos_dir.mkdir(parents=True)
        res_dir.mkdir(parents=True)

        info_plist = {
            "CFBundleExecutable": "HarborTest",
            "CFBundleIdentifier": "ai.harbor.test.dmg",
            "CFBundleName": "HarborTest",
            "CFBundlePackageType": "APPL",
            "CFBundleShortVersionString": "0.1.0",
            "CFBundleVersion": "1",
        }
        (dummy_app / "Contents" / "Info.plist").write_bytes(plistlib.dumps(info_plist))

        exe = macos_dir / "HarborTest"
        exe.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
        exe.chmod(0o755)
        os.symlink("HarborTest", macos_dir / "HarborTestLink")

        if shutil.which("codesign"):
            subprocess.run(
                ["codesign", "--force", "--deep", "--sign", "-", str(dummy_app)],
                check=True,
                capture_output=True,
            )

        out_dmg = tmp_path / "HarborTest.dmg"
        layout = dmg.DMGLayout()
        built = dmg.build_dmg(
            app_path=dummy_app,
            output_path=out_dmg,
            volume_name="HarborTest",
            background_path=BACKGROUND_TIFF_PATH,
            layout=layout,
            verify=True,
        )
        assert built == out_dmg
        assert out_dmg.is_file() and out_dmg.stat().st_size > 100_000

        # Mount independently and verify symlink preservation, custom icon flag, and CNID match
        mnt = tmp_path / "verify_mnt"
        dev = dmg._attach_dmg(out_dmg, mnt, readwrite=False)
        try:
            mounted_app = mnt / "HarborTest.app"
            assert mounted_app.is_dir()
            assert (mounted_app / "Contents" / "MacOS" / "HarborTestLink").is_symlink()
            assert os.readlink(mounted_app / "Contents" / "MacOS" / "HarborTestLink") == "HarborTest"
            assert os.readlink(mnt / "Applications") == "/Applications"

            bg_file = mnt / ".background" / "background.tiff"
            assert bg_file.is_file()
            assert (mnt / ".VolumeIcon.icns").is_file()

            # Verify kHasCustomIcon (0x0400) FinderInfo bit on volume root
            xattr_out = subprocess.run(
                ["xattr", "-px", "com.apple.FinderInfo", str(mnt)],
                check=True,
                capture_output=True,
                text=True,
            ).stdout
            fi = bytes.fromhex("".join(xattr_out.split()))
            assert len(fi) == 32
            finder_flags = struct.unpack(">H", fi[8:10])[0]
            assert (finder_flags & dmg.K_HAS_CUSTOM_ICON) == dmg.K_HAS_CUSTOM_ICON

            # Verify Alias v2 CNIDs match the mounted HFS+ volume inodes
            records = dmg.parse_ds_store((mnt / ".DS_Store").read_bytes())
            by_key = {(r.filename, r.code): r for r in records}
            icvp = plistlib.loads(by_key[(".", "icvp")].value)
            alias = dmg.parse_alias_v2(icvp["backgroundImageAlias"])
            assert alias["target_cnid"] == os.stat(bg_file).st_ino
            assert alias["parent_cnid"] == os.stat(mnt / ".background").st_ino
        finally:
            dmg._detach_volume(dev)
