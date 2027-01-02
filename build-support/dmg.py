#!/usr/bin/env python3
"""Headless, zero-third-party-dependency macOS .dmg builder for Harbor.

Builds a branded, read-only compressed macOS disk image (.dmg) with:
  - Harbor.app copied via `ditto` (preserving symlinks, permissions, and code signature)
  - `Applications` symlink pointing to `/Applications`
  - Hidden `.background/background.tiff` (Apple HiDPI multi-page TIFF)
  - Custom `.VolumeIcon.icns` with `kHasCustomIcon` (`0x0400`) FinderInfo flag
  - Pure-Python `Bud1` `.DS_Store` with exact `bwsp`, `icvp` (+ Alias v2), `Iloc`,
    `vSrn`, `icvl`, and `vstl` records — no Finder or AppleScript needed at build time,
    so it runs identically on local Macs and headless GitHub Actions runners.

CLI usage:
    python3 build-support/dmg.py /path/to/Harbor.app \\
        --output dist/Harbor.dmg \\
        [--volume-name Harbor] \\
        [--background build-support/dmg_assets/background.tiff]
"""

from __future__ import annotations

import argparse
import dataclasses
import os
import plistlib
import shutil
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

# Default geometry matching build-support/dmg_assets/render_background.py (in logical pt).
DEFAULT_WINDOW_ORIGIN = (200, 180)
DEFAULT_CONTENT_SIZE = (660, 400)
# macOS Finder titlebar height when toolbar/sidebar/pathbar/statusbar are hidden.
FINDER_TITLEBAR_HEIGHT = 28

DEFAULT_APP_POS = (185, 188)
DEFAULT_APPLICATIONS_POS = (475, 188)
DEFAULT_OFFSCREEN_POS = (880, 880)
DEFAULT_ICON_SIZE = 104
DEFAULT_TEXT_SIZE = 13
DEFAULT_GRID_SPACING = 100

# Harbor deep spruce dark background color in icvp.
DEFAULT_BG_RGB = (11 / 255.0, 24 / 255.0, 20 / 255.0)

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_BACKGROUND_TIFF = Path(__file__).resolve().parent / "dmg_assets" / "background.tiff"
DEFAULT_ICON_PNG = REPO_ROOT / "docs" / "assets" / "harbor-icon.png"

# Seconds between HFS+ epoch (1904-01-01) and Unix epoch (1970-01-01).
HFS_EPOCH_OFFSET = 2082844800

# Carbon AliasRecord v2 tag constants.
TAG_CARBON_FOLDER_NAME = 0
TAG_CNID_PATH = 1
TAG_CARBON_PATH = 2
TAG_UNICODE_FILENAME = 14
TAG_UNICODE_VOLUME_NAME = 15
TAG_POSIX_PATH = 18
TAG_POSIX_VOLUME_MOUNT_POINT = 19
TAG_END = -1

# FinderInfo kHasCustomIcon flag (big-endian uint16 at byte offset 8 of 32-byte FinderInfo).
K_HAS_CUSTOM_ICON = 0x0400

# Standard .DS_Store B-tree leaf page size (4096 bytes).
DS_STORE_PAGE_SIZE = 0x1000


@dataclasses.dataclass(frozen=True)
class DMGLayout:
    """Layout parameters for the Finder icon view inside the mounted DMG."""

    window_x: int = DEFAULT_WINDOW_ORIGIN[0]
    window_y: int = DEFAULT_WINDOW_ORIGIN[1]
    content_width: int = DEFAULT_CONTENT_SIZE[0]
    content_height: int = DEFAULT_CONTENT_SIZE[1]
    titlebar_height: int = FINDER_TITLEBAR_HEIGHT
    app_pos: Tuple[int, int] = DEFAULT_APP_POS
    applications_pos: Tuple[int, int] = DEFAULT_APPLICATIONS_POS
    offscreen_pos: Tuple[int, int] = DEFAULT_OFFSCREEN_POS
    icon_size: int = DEFAULT_ICON_SIZE
    text_size: int = DEFAULT_TEXT_SIZE
    grid_spacing: int = DEFAULT_GRID_SPACING
    bg_rgb: Tuple[float, float, float] = DEFAULT_BG_RGB

    @property
    def window_width(self) -> int:
        return self.content_width

    @property
    def window_height(self) -> int:
        return self.content_height + self.titlebar_height

    @property
    def window_bounds_str(self) -> str:
        return (
            f"{{{{{self.window_x}, {self.window_y}}}, "
            f"{{{self.window_width}, {self.window_height}}}}}"
        )


@dataclasses.dataclass(frozen=True)
class DSStoreRecord:
    """A single B-tree record in a macOS `.DS_Store` (`Bud1`) file."""

    filename: str
    code: str
    data_type: str
    value: Any

    def sort_key(self) -> Tuple[str, str]:
        return (self.filename.lower(), self.code)


# ---------------------------------------------------------------------------
# macOS Alias v2 record encoder / parser
# ---------------------------------------------------------------------------


def _unix_to_hfs_timestamp(unix_ts: Optional[float]) -> int:
    if unix_ts is None:
        unix_ts = time.time()
    val = int(round(unix_ts)) + HFS_EPOCH_OFFSET
    return max(0, min(0xFFFFFFFF, val))


def _encode_mac_roman(text: str, max_len: int) -> bytes:
    raw = text.encode("mac_roman", errors="replace")[:max_len]
    return raw


def _pack_alias_tag(tag: int, payload: bytes) -> bytes:
    chunk = struct.pack(">hH", tag, len(payload)) + payload
    if len(payload) % 2 == 1:
        chunk += b"\x00"
    return chunk


def build_alias_v2(
    volume_name: str,
    target_rel_path: str,
    target_cnid: int,
    parent_cnid: int,
    *,
    volume_created_unix: Optional[float] = None,
    target_created_unix: Optional[float] = None,
    mount_point: Optional[str] = None,
    fs_type: bytes = b"H+",
    disk_type: int = 5,
    cnid_path: Optional[Sequence[int]] = None,
) -> bytes:
    """Build a valid macOS Carbon AliasRecord v2 for `icvp.backgroundImageAlias`.

    Args:
        volume_name: HFS+ volume name (e.g. "Harbor").
        target_rel_path: Path relative to volume root, e.g. ".background/background.tiff".
        target_cnid: Catalog Node ID (inode `st_ino`) of the target file.
        parent_cnid: Catalog Node ID (inode `st_ino`) of the parent folder.
        volume_created_unix: Volume creation timestamp (Unix seconds).
        target_created_unix: Target file creation timestamp (Unix seconds).
        mount_point: POSIX volume mount point (defaults to `/Volumes/<volume_name>`).
        fs_type: 2-byte filesystem signature (`b"H+"` for HFS+).
        disk_type: Alias disk type (5 = ejectable/disk image, 0 = fixed HD).
        cnid_path: Optional full CNID path from parent up to root (defaults to `[parent_cnid]`).
    """
    rel_clean = target_rel_path.strip("/")
    parts = [p for p in rel_clean.split("/") if p]
    if not parts:
        raise ValueError("target_rel_path must not be empty")
    filename = parts[-1]
    parent_name = parts[-2] if len(parts) >= 2 else volume_name

    if mount_point is None:
        mount_point = f"/Volumes/{volume_name}"

    vol_mr = _encode_mac_roman(volume_name, 27)
    file_mr = _encode_mac_roman(filename, 63)

    vol_date = _unix_to_hfs_timestamp(volume_created_unix)
    file_date = _unix_to_hfs_timestamp(target_created_unix)

    # Tagged extra records
    extras: List[bytes] = []
    extras.append(_pack_alias_tag(TAG_CARBON_FOLDER_NAME, _encode_mac_roman(parent_name, 255)))

    cnids = list(cnid_path) if cnid_path is not None else [parent_cnid]
    if cnids:
        extras.append(_pack_alias_tag(TAG_CNID_PATH, struct.pack(f">{len(cnids)}I", *cnids)))

    carbon_path = f"{volume_name}:{':'.join(parts)}"
    extras.append(_pack_alias_tag(TAG_CARBON_PATH, _encode_mac_roman(carbon_path, 1024)))

    fname_u16 = filename.encode("utf-16-be")
    extras.append(
        _pack_alias_tag(TAG_UNICODE_FILENAME, struct.pack(">H", len(fname_u16) // 2) + fname_u16)
    )

    vname_u16 = volume_name.encode("utf-16-be")
    extras.append(
        _pack_alias_tag(TAG_UNICODE_VOLUME_NAME, struct.pack(">H", len(vname_u16) // 2) + vname_u16)
    )

    extras.append(_pack_alias_tag(TAG_POSIX_PATH, rel_clean.encode("utf-8")))
    extras.append(_pack_alias_tag(TAG_POSIX_VOLUME_MOUNT_POINT, mount_point.encode("utf-8")))
    extras.append(struct.pack(">hH", TAG_END, 0))

    extra_blob = b"".join(extras)
    header_size = 150
    total_size = header_size + len(extra_blob)
    if total_size > 0xFFFF:
        raise ValueError(f"Alias v2 record too large: {total_size} bytes")

    header = struct.pack(
        ">4sHHHB27sI2sHIB63sII4s4shhIH10s",
        b"\x00\x00\x00\x00",        # appinfo
        total_size,                 # rec_size
        2,                          # version = 2
        0,                          # kind = 0 (file)
        len(vol_mr),                # volname_len
        vol_mr.ljust(27, b"\x00"),  # volname (27 bytes)
        vol_date,                   # vol_date
        fs_type[:2].ljust(2, b"\x00"),
        disk_type,
        parent_cnid & 0xFFFFFFFF,
        len(file_mr),               # filename_len
        file_mr.ljust(63, b"\x00"), # filename (63 bytes)
        target_cnid & 0xFFFFFFFF,
        file_date,
        b"\x00\x00\x00\x00",        # file_type
        b"\x00\x00\x00\x00",        # file_creator
        -1,                         # nlvl_from
        -1,                         # nlvl_to
        0x00000D02,                 # vol_attrs
        0,                          # vol_fsid
        b"\x00" * 10,               # reserved
    )
    assert len(header) == header_size
    return header + extra_blob


def parse_alias_v2(data: bytes) -> Dict[str, Any]:
    """Parse a Carbon AliasRecord v2 back into a dictionary for verification and tests."""
    if len(data) < 150:
        raise ValueError(f"Alias record too short: {len(data)} bytes")

    (
        appinfo,
        rec_size,
        version,
        kind,
        vol_len,
        vol_raw,
        vol_date,
        fs_type,
        disk_type,
        parent_cnid,
        file_len,
        file_raw,
        target_cnid,
        target_date,
        file_type,
        file_creator,
        nlvl_from,
        nlvl_to,
        vol_attrs,
        vol_fsid,
        _reserved,
    ) = struct.unpack(">4sHHHB27sI2sHIB63sII4s4shhIH10s", data[:150])

    if version != 2:
        raise ValueError(f"Unsupported Alias record version: {version}")
    if rec_size != len(data):
        raise ValueError(f"Alias rec_size mismatch: header={rec_size}, actual={len(data)}")

    tags: Dict[int, bytes] = {}
    pos = 150
    while pos + 4 <= len(data):
        tag, length = struct.unpack(">hH", data[pos : pos + 4])
        pos += 4
        if tag == TAG_END:
            break
        payload = data[pos : pos + length]
        tags[tag] = payload
        pos += length + (length % 2)

    result: Dict[str, Any] = {
        "appinfo": appinfo,
        "rec_size": rec_size,
        "version": version,
        "kind": kind,
        "volume_name": vol_raw[:vol_len].decode("mac_roman", errors="replace"),
        "volume_date": vol_date,
        "fs_type": fs_type,
        "disk_type": disk_type,
        "parent_cnid": parent_cnid,
        "filename": file_raw[:file_len].decode("mac_roman", errors="replace"),
        "target_cnid": target_cnid,
        "target_date": target_date,
        "vol_attrs": vol_attrs,
        "tags": tags,
    }
    if TAG_POSIX_PATH in tags:
        result["posix_path"] = tags[TAG_POSIX_PATH].decode("utf-8")
    if TAG_POSIX_VOLUME_MOUNT_POINT in tags:
        result["mount_point"] = tags[TAG_POSIX_VOLUME_MOUNT_POINT].decode("utf-8")
    if TAG_CARBON_PATH in tags:
        result["carbon_path"] = tags[TAG_CARBON_PATH].decode("mac_roman", errors="replace")
    if TAG_UNICODE_FILENAME in tags and len(tags[TAG_UNICODE_FILENAME]) >= 2:
        ulen = struct.unpack(">H", tags[TAG_UNICODE_FILENAME][:2])[0]
        result["unicode_filename"] = tags[TAG_UNICODE_FILENAME][2 : 2 + ulen * 2].decode("utf-16-be")
    if TAG_UNICODE_VOLUME_NAME in tags and len(tags[TAG_UNICODE_VOLUME_NAME]) >= 2:
        ulen = struct.unpack(">H", tags[TAG_UNICODE_VOLUME_NAME][:2])[0]
        result["unicode_volume_name"] = tags[TAG_UNICODE_VOLUME_NAME][2 : 2 + ulen * 2].decode("utf-16-be")
    return result


# ---------------------------------------------------------------------------
# Record payload helpers (Iloc, bwsp, icvp, fwi0)
# ---------------------------------------------------------------------------


def encode_iloc(x: int, y: int) -> bytes:
    """Encode Finder icon coordinates (`Iloc` 16-byte blob)."""
    return struct.pack(">IIHHHH", int(x), int(y), 0xFFFF, 0xFFFF, 0xFFFF, 0x0000)


def decode_iloc(raw: bytes) -> Tuple[int, int]:
    """Decode a Finder `Iloc` 16-byte blob back to `(x, y)`."""
    if len(raw) != 16:
        raise ValueError(f"Invalid Iloc length: {len(raw)}")
    x, y = struct.unpack(">II", raw[:8])
    return (x, y)


def encode_fwi0(layout: DMGLayout) -> bytes:
    """Encode legacy Finder window info (`fwi0` 16-byte blob)."""
    top = layout.window_y
    left = layout.window_x
    bottom = layout.window_y + layout.window_height
    right = layout.window_x + layout.window_width
    return struct.pack(">HHHH4sI", top, left, bottom, right, b"icnv", 0)


def encode_bwsp(layout: DMGLayout) -> bytes:
    """Encode modern Finder browser window settings (`bwsp` binary plist)."""
    payload = {
        "ContainerShowSidebar": False,
        "ShowPathbar": False,
        "ShowSidebar": False,
        "ShowStatusBar": False,
        "ShowTabView": False,
        "ShowToolbar": False,
        "WindowBounds": layout.window_bounds_str,
    }
    return plistlib.dumps(payload, fmt=plistlib.FMT_BINARY)


def encode_icvp(
    layout: DMGLayout,
    background_alias: Optional[bytes] = None,
) -> bytes:
    """Encode modern Finder icon view settings (`icvp` binary plist)."""
    r, g, b = layout.bg_rgb
    payload: Dict[str, Any] = {
        "arrangeBy": "none",
        "backgroundColorBlue": float(b),
        "backgroundColorGreen": float(g),
        "backgroundColorRed": float(r),
        "backgroundType": 2 if background_alias is not None else 1,
        "gridOffsetX": 0.0,
        "gridOffsetY": 0.0,
        "gridSpacing": float(layout.grid_spacing),
        "iconSize": float(layout.icon_size),
        "labelOnBottom": True,
        "scrollPositionX": 0.0,
        "scrollPositionY": 0.0,
        "showIconPreview": True,
        "showItemInfo": False,
        "textSize": float(layout.text_size),
        "viewOptionsVersion": 1,
    }
    if background_alias is not None:
        payload["backgroundImageAlias"] = background_alias
    return plistlib.dumps(payload, fmt=plistlib.FMT_BINARY)


# ---------------------------------------------------------------------------
# Pure-Python Bud1 `.DS_Store` Buddy Allocator + B-Tree Writer & Reader
# ---------------------------------------------------------------------------


class _BuddyAllocator:
    """Minimal Apple `Bud1` binary buddy allocator over a 2^31 address space."""

    def __init__(self) -> None:
        self.free_lists: List[List[int]] = [[] for _ in range(32)]
        self.free_lists[31].append(0)
        # Reserve bytes 0..32 (relative to file byte 4) for the Bud1 header itself.
        hdr_off, hdr_log2 = self._alloc_raw(32)
        assert hdr_off == 0 and hdr_log2 == 5

    @staticmethod
    def _log2_size(size: int) -> int:
        width = max(32, size)
        k = 5
        while (1 << k) < width:
            k += 1
        return k

    def _alloc_raw(self, size: int) -> Tuple[int, int]:
        want = self._log2_size(size)
        order = want
        while order < 32 and not self.free_lists[order]:
            order += 1
        if order >= 32:
            raise MemoryError("Buddy allocator exhausted")
        offset = self.free_lists[order].pop(0)
        while order > want:
            order -= 1
            buddy = offset + (1 << order)
            self.free_lists[order].append(buddy)
            self.free_lists[order].sort()
        return offset, want

    def allocate(self, size: int) -> Tuple[int, int, int]:
        """Allocate a power-of-two block >= `size`. Returns `(offset, block_size, addr)`."""
        offset, log2_sz = self._alloc_raw(size)
        addr = (offset & ~0x1F) | (log2_sz & 0x1F)
        return offset, (1 << log2_sz), addr


def _serialize_record(rec: DSStoreRecord) -> bytes:
    name_u16 = rec.filename.encode("utf-16-be")
    code_b = rec.code.encode("ascii")
    dtype_b = rec.data_type.encode("ascii")
    if len(code_b) != 4 or len(dtype_b) != 4:
        raise ValueError(f"Record code/type must be 4 ASCII chars: {rec.code!r}, {rec.data_type!r}")

    header = struct.pack(">I", len(name_u16) // 2) + name_u16 + code_b + dtype_b
    dt = rec.data_type
    val = rec.value
    if dt in ("long", "shor"):
        body = struct.pack(">I", int(val) & 0xFFFFFFFF)
    elif dt == "bool":
        body = struct.pack(">B", 1 if val else 0)
    elif dt == "type":
        tb = val.encode("ascii") if isinstance(val, str) else bytes(val)
        if len(tb) != 4:
            raise ValueError(f"type payload must be 4 bytes: {val!r}")
        body = tb
    elif dt in ("comp", "dutc"):
        body = struct.pack(">Q", int(val) & 0xFFFFFFFFFFFFFFFF)
    elif dt == "ustr":
        u16 = str(val).encode("utf-16-be")
        body = struct.pack(">I", len(u16) // 2) + u16
    elif dt == "blob":
        raw = bytes(val)
        body = struct.pack(">I", len(raw)) + raw
    else:
        raise ValueError(f"Unsupported .DS_Store data_type: {dt!r}")
    return header + body


def build_ds_store(
    records: Sequence[DSStoreRecord],
    page_size: int = DS_STORE_PAGE_SIZE,
) -> bytes:
    """Serialize `DSStoreRecord` entries into a complete Apple `Bud1` `.DS_Store` binary."""
    sorted_recs = sorted(records, key=lambda r: r.sort_key())
    serialized = [_serialize_record(r) for r in sorted_recs]

    # Build B-tree leaf pages (supports both single-leaf and 2-level trees cleanly).
    leaves: List[List[bytes]] = []
    cur: List[bytes] = []
    cur_bytes = 8  # P (4B) + count (4B)
    for item in serialized:
        if cur and cur_bytes + len(item) > page_size:
            leaves.append(cur)
            cur = [item]
            cur_bytes = 8 + len(item)
        else:
            if 8 + len(item) > page_size:
                raise ValueError(
                    f"Single .DS_Store record ({len(item)} B) exceeds page_size ({page_size} B)"
                )
            cur.append(item)
            cur_bytes += len(item)
    if cur or not leaves:
        leaves.append(cur)

    alloc = _BuddyAllocator()
    # Block table index 0 is reserved for the root allocator block itself (filled after TOC/free lists).
    blocks: Dict[int, Tuple[int, int, bytes]] = {}  # block_id -> (offset, size, payload)
    block_addrs: List[int] = [0]  # index 0 placeholder

    # Block 1: DSDB superblock (20 bytes -> 32-byte buddy block)
    dsdb_off, dsdb_sz, dsdb_addr = alloc.allocate(32)
    block_addrs.append(dsdb_addr)
    dsdb_block_id = 1

    # Allocate leaf node blocks (block IDs 2 .. 2+len(leaves)-1)
    leaf_ids: List[int] = []
    for leaf_items in leaves:
        leaf_payload = struct.pack(">II", 0, len(leaf_items)) + b"".join(leaf_items)
        leaf_off, leaf_sz, leaf_addr = alloc.allocate(page_size)
        bid = len(block_addrs)
        block_addrs.append(leaf_addr)
        blocks[bid] = (leaf_off, leaf_sz, leaf_payload.ljust(leaf_sz, b"\x00"))
        leaf_ids.append(bid)

    if len(leaf_ids) == 1:
        root_node_id = leaf_ids[0]
        levels = 0
        node_count = 1
    else:
        # 2-level B-tree: promote the first record of leaves[1:] as separator keys
        # (removing each promoted separator from the right leaf so total record count stays exact).
        sep_records: List[bytes] = []
        trimmed_leaves: List[List[bytes]] = [leaves[0]]
        for idx in range(1, len(leaves)):
            sep_records.append(leaves[idx][0])
            trimmed_leaves.append(leaves[idx][1:])
        for bid, litems in zip(leaf_ids, trimmed_leaves):
            off, sz, _ = blocks[bid]
            lp = struct.pack(">II", 0, len(litems)) + b"".join(litems)
            blocks[bid] = (off, sz, lp.ljust(sz, b"\x00"))

        internal_parts = [struct.pack(">II", leaf_ids[-1], len(sep_records))]
        for child_id, sep in zip(leaf_ids[:-1], sep_records):
            internal_parts.append(struct.pack(">I", child_id))
            internal_parts.append(sep)
        internal_payload = b"".join(internal_parts)
        if len(internal_payload) > page_size:
            raise ValueError("Internal B-tree node exceeds page_size")
        int_off, int_sz, int_addr = alloc.allocate(page_size)
        root_node_id = len(block_addrs)
        block_addrs.append(int_addr)
        blocks[root_node_id] = (int_off, int_sz, internal_payload.ljust(int_sz, b"\x00"))
        levels = 1
        node_count = len(leaf_ids) + 1

    # Fill DSDB superblock
    dsdb_payload = struct.pack(
        ">IIIII",
        root_node_id,
        levels,
        len(sorted_recs),
        node_count,
        page_size,
    )
    blocks[dsdb_block_id] = (dsdb_off, dsdb_sz, dsdb_payload.ljust(dsdb_sz, b"\x00"))

    # Allocate Block 0 (allocator root block: offset table + TOC + 32 free lists).
    # Note: 256 offset entries (1024 B) + header (8 B) + TOC (13 B) + 32 free lists (~256 B) < 2048 B.
    nblocks = len(block_addrs)
    padded_slots = ((nblocks + 255) // 256) * 256
    est_root_size = 8 + padded_slots * 4 + 64 + 32 * 16
    root_off, root_sz, root_addr = alloc.allocate(max(2048, est_root_size))
    block_addrs[0] = root_addr

    # Serialize root allocator block (after allocating root_off so free lists reflect final state!)
    root_chunks: List[bytes] = [struct.pack(">II", nblocks, 0)]
    for addr in block_addrs:
        root_chunks.append(struct.pack(">I", addr))
    root_chunks.append(b"\x00" * ((padded_slots - nblocks) * 4))

    # TOC: single entry "DSDB" -> dsdb_block_id
    toc_name = b"DSDB"
    root_chunks.append(struct.pack(">IB", 1, len(toc_name)) + toc_name + struct.pack(">I", dsdb_block_id))

    # 32 free lists
    for order in range(32):
        fl = alloc.free_lists[order]
        root_chunks.append(struct.pack(">I", len(fl)))
        for free_off in fl:
            root_chunks.append(struct.pack(">I", free_off))

    root_payload = b"".join(root_chunks)
    if len(root_payload) > root_sz:
        raise RuntimeError(f"Root block overflow: {len(root_payload)} > {root_sz}")
    blocks[0] = (root_off, root_sz, root_payload.ljust(root_sz, b"\x00"))

    # Assemble flat file buffer (4-byte alignment prefix + buddy heap)
    max_end = max(off + sz for off, sz, _ in blocks.values())
    heap = bytearray(max_end)

    # Bud1 header at heap[0:32]
    bud_header = struct.pack(
        ">4sIII16s",
        b"Bud1",
        root_off,
        root_sz,
        root_off,
        b"\x00" * 16,
    )
    heap[0:32] = bud_header

    for off, sz, payload in blocks.values():
        heap[off : off + sz] = payload

    return struct.pack(">I", 1) + bytes(heap)


def parse_ds_store(data: bytes) -> List[DSStoreRecord]:
    """Parse an Apple `Bud1` `.DS_Store` binary into its list of `DSStoreRecord` entries."""
    if len(data) < 36:
        raise ValueError(f".DS_Store file too small: {len(data)} bytes")
    align = struct.unpack(">I", data[:4])[0]
    if align != 1:
        raise ValueError(f"Unexpected .DS_Store alignment header: {align:#x}")

    buf = data[4:]
    magic, root_off, root_sz, root_off_dup = struct.unpack(">4sIII", buf[:16])
    if magic != b"Bud1":
        raise ValueError(f"Invalid .DS_Store magic: {magic!r}")
    if root_off != root_off_dup:
        raise ValueError(f"Corrupt Bud1 header: root_off {root_off:#x} != {root_off_dup:#x}")

    rb = buf[root_off : root_off + root_sz]
    nblocks, _unk = struct.unpack(">II", rb[:8])
    block_spans: List[Tuple[int, int]] = []
    for i in range(nblocks):
        addr = struct.unpack(">I", rb[8 + 4 * i : 12 + 4 * i])[0]
        block_spans.append((addr & ~0x1F, 1 << (addr & 0x1F)))

    pos = 8 + ((nblocks + 255) // 256) * 256 * 4
    toc_cnt = struct.unpack(">I", rb[pos : pos + 4])[0]
    pos += 4
    toc: Dict[str, int] = {}
    for _ in range(toc_cnt):
        nlen = rb[pos]
        pos += 1
        name = rb[pos : pos + nlen].decode("ascii")
        pos += nlen
        bid = struct.unpack(">I", rb[pos : pos + 4])[0]
        pos += 4
        toc[name] = bid

    if "DSDB" not in toc:
        raise ValueError(".DS_Store missing DSDB TOC entry")

    dsdb_off, _dsdb_sz = block_spans[toc["DSDB"]]
    root_node, _levels, rec_cnt, _node_cnt, _page_sz = struct.unpack(
        ">IIIII", buf[dsdb_off : dsdb_off + 20]
    )

    records: List[DSStoreRecord] = []

    def walk(bid: int) -> None:
        o, s = block_spans[bid]
        nb = buf[o : o + s]
        p, cnt = struct.unpack(">II", nb[:8])
        cursor = 8
        for _ in range(cnt):
            if p != 0:
                child = struct.unpack(">I", nb[cursor : cursor + 4])[0]
                cursor += 4
                walk(child)
            clen = struct.unpack(">I", nb[cursor : cursor + 4])[0]
            cursor += 4
            fname = nb[cursor : cursor + clen * 2].decode("utf-16-be")
            cursor += clen * 2
            code = nb[cursor : cursor + 4].decode("ascii")
            cursor += 4
            dtype = nb[cursor : cursor + 4].decode("ascii")
            cursor += 4
            if dtype in ("long", "shor"):
                val: Any = struct.unpack(">I", nb[cursor : cursor + 4])[0]
                cursor += 4
            elif dtype == "bool":
                val = bool(nb[cursor])
                cursor += 1
            elif dtype == "type":
                val = nb[cursor : cursor + 4].decode("ascii")
                cursor += 4
            elif dtype in ("comp", "dutc"):
                val = struct.unpack(">Q", nb[cursor : cursor + 8])[0]
                cursor += 8
            elif dtype == "ustr":
                ulen = struct.unpack(">I", nb[cursor : cursor + 4])[0]
                cursor += 4
                val = nb[cursor : cursor + ulen * 2].decode("utf-16-be")
                cursor += ulen * 2
            elif dtype == "blob":
                blen = struct.unpack(">I", nb[cursor : cursor + 4])[0]
                cursor += 4
                val = nb[cursor : cursor + blen]
                cursor += blen
            else:
                raise ValueError(f"Unknown .DS_Store record type: {dtype!r}")
            records.append(DSStoreRecord(fname, code, dtype, val))
        if p != 0:
            walk(p)

    walk(root_node)
    if len(records) != rec_cnt:
        raise ValueError(f"DSDB record_count mismatch: header={rec_cnt}, parsed={len(records)}")
    return records


def build_dmg_ds_store(
    app_name: str,
    layout: DMGLayout,
    background_alias: Optional[bytes],
    hidden_names: Sequence[str] = (".background", ".DS_Store", ".VolumeIcon.icns", ".fseventsd"),
) -> bytes:
    """Create the complete `.DS_Store` payload for a Harbor DMG volume."""
    recs: List[DSStoreRecord] = [
        DSStoreRecord(".", "bwsp", "blob", encode_bwsp(layout)),
        DSStoreRecord(".", "fwi0", "blob", encode_fwi0(layout)),
        DSStoreRecord(".", "fwsw", "long", 0),
        DSStoreRecord(".", "fwvh", "shor", layout.window_height),
        DSStoreRecord(".", "icvl", "type", "icnv"),
        DSStoreRecord(".", "icvp", "blob", encode_icvp(layout, background_alias)),
        DSStoreRecord(".", "vSrn", "long", 1),
        DSStoreRecord(".", "vstl", "type", "icnv"),
        DSStoreRecord(app_name, "Iloc", "blob", encode_iloc(*layout.app_pos)),
        DSStoreRecord("Applications", "Iloc", "blob", encode_iloc(*layout.applications_pos)),
    ]
    ox, oy = layout.offscreen_pos
    for idx, name in enumerate(hidden_names):
        recs.append(DSStoreRecord(name, "Iloc", "blob", encode_iloc(ox + idx * 40, oy)))
    return build_ds_store(recs)


# ---------------------------------------------------------------------------
# macOS filesystem / hdiutil helpers
# ---------------------------------------------------------------------------


def _run(cmd: Sequence[str], *, check: bool = True, capture: bool = False) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        list(cmd),
        check=False,
        text=True,
        stdout=subprocess.PIPE if capture else None,
        stderr=subprocess.PIPE if capture else None,
    )
    if check and proc.returncode != 0:
        details = ((proc.stderr or "") + "\n" + (proc.stdout or "")).strip()
        raise RuntimeError(
            f"Command {list(cmd)!r} exited with status {proc.returncode}"
            + (f": {details}" if details else "")
        )
    return proc


def _estimate_hfs_allocated_bytes(path: Path) -> int:
    """Estimate HFS+ on-disk bytes including 4 KiB block rounding & catalog B-tree overhead."""
    block = 4096
    total = 0
    entry_count = 0
    for root, dirs, files in os.walk(path, followlinks=False):
        entry_count += 1 + len(dirs) + len(files)
        for name in files:
            p = Path(root) / name
            try:
                st = p.lstat()
                size = max(st.st_size, st.st_blocks * 512)
                total += ((size + block - 1) // block) * block if size > 0 else block
            except OSError:
                pass
        for name in dirs:
            p = Path(root) / name
            if p.is_symlink():
                total += block
    # Reserve ~2 KiB per catalog entry for HFS+ catalog, extents, and attributes B-trees.
    return total + entry_count * 2048


def _generate_icns_from_png(png_path: Path, out_icns: Path) -> Path:
    """Generate a macOS .icns file from a square PNG using `sips` and `iconutil`."""
    with tempfile.TemporaryDirectory(prefix="harbor-icns-") as tmp:
        iconset = Path(tmp) / "AppIcon.iconset"
        iconset.mkdir()
        specs = [
            (16, "icon_16x16.png"),
            (32, "icon_16x16@2x.png"),
            (32, "icon_32x32.png"),
            (64, "icon_32x32@2x.png"),
            (128, "icon_128x128.png"),
            (256, "icon_128x128@2x.png"),
            (256, "icon_256x256.png"),
            (512, "icon_256x256@2x.png"),
            (512, "icon_512x512.png"),
            (1024, "icon_512x512@2x.png"),
        ]
        for px, fname in specs:
            _run(
                ["sips", "-z", str(px), str(px), str(png_path), "--out", str(iconset / fname)],
                capture=True,
            )
        _run(["iconutil", "-c", "icns", str(iconset), "-o", str(out_icns)], capture=True)
    return out_icns


def _set_custom_icon_finder_flag(volume_root: Path) -> None:
    """Set `kHasCustomIcon` (0x0400) in `com.apple.FinderInfo` xattr on the volume root."""
    existing = bytearray(32)
    proc = _run(["xattr", "-px", "com.apple.FinderInfo", str(volume_root)], check=False, capture=True)
    if proc.returncode == 0 and proc.stdout.strip():
        hex_str = "".join(proc.stdout.split())
        raw = bytes.fromhex(hex_str)
        existing[: min(32, len(raw))] = raw[:32]

    flags = struct.unpack(">H", existing[8:10])[0]
    flags |= K_HAS_CUSTOM_ICON
    existing[8:10] = struct.pack(">H", flags)
    _run(["xattr", "-wx", "com.apple.FinderInfo", existing.hex(), str(volume_root)], capture=True)


def _hide_path(path: Path) -> None:
    if path.exists() or path.is_symlink():
        _run(["chflags", "hidden", str(path)], check=False, capture=True)


def _detach_volume(device_or_mount: str, retries: int = 8) -> None:
    """Cleanly detach a mounted DMG volume, retrying briefly if Spotlight touches it."""
    last_err = ""
    for attempt in range(retries):
        proc = _run(["hdiutil", "detach", device_or_mount], check=False, capture=True)
        if proc.returncode == 0:
            return
        last_err = (proc.stderr or proc.stdout or "").strip()
        time.sleep(0.5 * (attempt + 1))
    # Final forced detach so we never leak a mounted image
    proc = _run(["hdiutil", "detach", "-force", device_or_mount], check=False, capture=True)
    if proc.returncode != 0:
        raise RuntimeError(
            f"Failed to detach {device_or_mount}: {last_err} / {(proc.stderr or '').strip()}"
        )


def _attach_dmg(dmg_path: Path, mountpoint: Path, *, readwrite: bool) -> str:
    """Attach a DMG to an explicit private mountpoint and return the mounted device node."""
    mountpoint.mkdir(parents=True, exist_ok=True)
    cmd = [
        "hdiutil",
        "attach",
        "-plist",
        "-noverify",
        "-noautoopen",
        "-nobrowse",
        "-mountpoint",
        str(mountpoint),
    ]
    cmd.append("-readwrite" if readwrite else "-readonly")
    cmd.append(str(dmg_path))
    proc = _run(cmd, capture=True)
    plist = plistlib.loads(proc.stdout.encode("utf-8"))
    for entity in plist.get("system-entities", []):
        if entity.get("mount-point") and entity.get("dev-entry"):
            return str(entity["dev-entry"])
    for entity in plist.get("system-entities", []):
        if entity.get("dev-entry"):
            return str(entity["dev-entry"])
    raise RuntimeError(f"Could not determine device entry for mounted {dmg_path}")


def _is_codesigned(app_path: Path) -> bool:
    proc = _run(["codesign", "--verify", "--deep", "--strict", str(app_path)], check=False, capture=True)
    return proc.returncode == 0


def _stat_birthtime(st: os.stat_result) -> float:
    return float(getattr(st, "st_birthtime", st.st_ctime))


def build_dmg(
    app_path: Path,
    output_path: Path,
    *,
    volume_name: str = "Harbor",
    background_path: Optional[Path] = DEFAULT_BACKGROUND_TIFF,
    volume_icon_path: Optional[Path] = None,
    layout: DMGLayout = DMGLayout(),
    dmg_format: str = "UDZO",
    verify: bool = True,
) -> Path:
    """Build a read-only compressed macOS .dmg installer headlessly."""
    if sys.platform != "darwin":
        raise RuntimeError("build_dmg requires macOS (hdiutil/ditto/chflags/xattr)")

    app_path = app_path.resolve()
    if not app_path.is_dir() or app_path.suffix != ".app":
        raise FileNotFoundError(f"Expected a .app bundle directory: {app_path}")

    if background_path is not None:
        background_path = background_path.resolve()
        if not background_path.is_file():
            raise FileNotFoundError(f"Background image not found: {background_path}")

    output_path = output_path.resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)

    app_name = app_path.name
    source_is_signed = _is_codesigned(app_path)

    # Size the read-write HFS+ staging image cleanly with 4 KiB block & catalog headroom.
    # Unused zeroed space is stripped away when converting to compressed UDZO/ULFO.
    app_bytes = _estimate_hfs_allocated_bytes(app_path)
    bg_bytes = background_path.stat().st_size if background_path is not None else 0
    payload_mb = (app_bytes + bg_bytes) / (1024 * 1024)
    size_mb = max(48, int(payload_mb * 1.18) + 64)

    with tempfile.TemporaryDirectory(prefix="harbor-dmg-build-") as tmp:
        tmp_dir = Path(tmp)
        rw_dmg = tmp_dir / f"{volume_name}-rw.dmg"
        mountpoint = tmp_dir / "mnt"

        # 1. Create empty read-write HFS+ disk image
        _run(
            [
                "hdiutil",
                "create",
                "-size",
                f"{size_mb}m",
                "-fs",
                "HFS+",
                "-fsargs",
                "-c c=64,a=16,e=16",
                "-volname",
                volume_name,
                "-type",
                "UDIF",
                "-layout",
                "NONE",
                str(rw_dmg),
            ],
            capture=True,
        )

        # 2. Attach read-write privately (no Finder window auto-open!)
        dev_entry = _attach_dmg(rw_dmg, mountpoint, readwrite=True)
        try:
            # 3. Copy app bundle via `ditto` to preserve symlinks, permissions & code signatures
            staged_app = mountpoint / app_name
            _run(["ditto", "--rsrc", str(app_path), str(staged_app)], capture=True)

            # 4. Create `Applications` symlink -> `/Applications`
            os.symlink("/Applications", mountpoint / "Applications")

            # 5. Copy hidden background image and build real HFS+ Alias v2 record
            alias_bytes: Optional[bytes] = None
            if background_path is not None:
                bg_dir = mountpoint / ".background"
                bg_dir.mkdir(exist_ok=True)
                bg_dest = bg_dir / background_path.name
                shutil.copy2(background_path, bg_dest)
                _hide_path(bg_dir)
                _hide_path(bg_dest)

                vol_st = os.stat(mountpoint)
                dir_st = os.stat(bg_dir)
                file_st = os.stat(bg_dest)
                alias_bytes = build_alias_v2(
                    volume_name=volume_name,
                    target_rel_path=f".background/{background_path.name}",
                    target_cnid=file_st.st_ino,
                    parent_cnid=dir_st.st_ino,
                    volume_created_unix=_stat_birthtime(vol_st),
                    target_created_unix=_stat_birthtime(file_st),
                    mount_point=f"/Volumes/{volume_name}",
                )

            # 6. Install custom volume icon (.VolumeIcon.icns) + kHasCustomIcon FinderInfo flag
            resolved_icns: Optional[Path] = None
            if volume_icon_path is not None and volume_icon_path.is_file():
                resolved_icns = volume_icon_path
            else:
                bundle_icns = app_path / "Contents" / "Resources" / "AppIcon.icns"
                if bundle_icns.is_file():
                    resolved_icns = bundle_icns
                elif DEFAULT_ICON_PNG.is_file():
                    resolved_icns = _generate_icns_from_png(
                        DEFAULT_ICON_PNG, tmp_dir / "VolumeIcon.icns"
                    )

            if resolved_icns is not None:
                vol_icon_dest = mountpoint / ".VolumeIcon.icns"
                shutil.copy2(resolved_icns, vol_icon_dest)
                _hide_path(vol_icon_dest)
                _set_custom_icon_finder_flag(mountpoint)

            # 7. Suppress Spotlight / FSEvents churn on the image
            fsevents_dir = mountpoint / ".fseventsd"
            if fsevents_dir.is_dir():
                try:
                    (fsevents_dir / "no_log").touch()
                except OSError:
                    pass
                _hide_path(fsevents_dir)

            # 8. Write pure-Python Bud1 `.DS_Store`
            ds_bytes = build_dmg_ds_store(
                app_name=app_name,
                layout=layout,
                background_alias=alias_bytes,
            )
            ds_path = mountpoint / ".DS_Store"
            ds_path.write_bytes(ds_bytes)
            _hide_path(ds_path)

            # Flush filesystem buffers before detaching
            os.sync()
        finally:
            _detach_volume(dev_entry)

        # 9. Convert staging image to compressed read-only DMG atomically
        tmp_out = tmp_dir / output_path.name
        convert_cmd = ["hdiutil", "convert", str(rw_dmg), "-format", dmg_format]
        if dmg_format == "UDZO":
            convert_cmd.extend(["-imagekey", "zlib-level=9"])
        convert_cmd.extend(["-o", str(tmp_out)])
        _run(convert_cmd, capture=True)

        if output_path.exists():
            output_path.unlink()
        shutil.move(str(tmp_out), str(output_path))

    if verify:
        verify_dmg(
            output_path,
            app_name=app_name,
            volume_name=volume_name,
            expected_background_name=background_path.name if background_path else None,
            expected_layout=layout,
            verify_codesign=source_is_signed,
        )

    return output_path


def verify_dmg(
    dmg_path: Path,
    *,
    app_name: str = "Harbor.app",
    volume_name: str = "Harbor",
    expected_background_name: Optional[str] = "background.tiff",
    expected_layout: Optional[DMGLayout] = None,
    verify_codesign: bool = True,
) -> Dict[str, Any]:
    """Mount a built .dmg read-only, verify its contents, signature, and .DS_Store, and detach."""
    if sys.platform != "darwin":
        raise RuntimeError("verify_dmg requires macOS")

    with tempfile.TemporaryDirectory(prefix="harbor-dmg-verify-") as tmp:
        mountpoint = Path(tmp) / "mnt"
        dev_entry = _attach_dmg(dmg_path, mountpoint, readwrite=False)
        try:
            mounted_app = mountpoint / app_name
            if not mounted_app.is_dir():
                raise AssertionError(f"Missing {app_name} in mounted DMG")

            if verify_codesign:
                _run(["codesign", "--verify", "--deep", "--strict", str(mounted_app)], capture=True)

            apps_link = mountpoint / "Applications"
            if not apps_link.is_symlink():
                raise AssertionError("Applications entry is not a symlink")
            target = os.readlink(apps_link)
            if target != "/Applications":
                raise AssertionError(f"Applications symlink points to {target!r}, expected '/Applications'")

            if expected_background_name is not None:
                bg_file = mountpoint / ".background" / expected_background_name
                if not bg_file.is_file() or bg_file.stat().st_size == 0:
                    raise AssertionError(f"Missing or empty background image at {bg_file}")

            ds_file = mountpoint / ".DS_Store"
            if not ds_file.is_file():
                raise AssertionError("Missing .DS_Store in mounted DMG")

            records = parse_ds_store(ds_file.read_bytes())
            by_key = {(r.filename, r.code): r for r in records}

            if (".", "bwsp") not in by_key or (".", "icvp") not in by_key:
                raise AssertionError(".DS_Store missing required bwsp or icvp records")

            bwsp = plistlib.loads(by_key[(".", "bwsp")].value)
            icvp = plistlib.loads(by_key[(".", "icvp")].value)

            alias_parsed: Optional[Dict[str, Any]] = None
            if expected_background_name is not None:
                if icvp.get("backgroundType") != 2:
                    raise AssertionError(f"Expected icvp.backgroundType==2, got {icvp.get('backgroundType')}")
                alias_raw = icvp.get("backgroundImageAlias")
                if not isinstance(alias_raw, (bytes, bytearray)):
                    raise AssertionError("Missing icvp.backgroundImageAlias bytes")
                alias_parsed = parse_alias_v2(bytes(alias_raw))
                if alias_parsed["volume_name"] != volume_name:
                    raise AssertionError(
                        f"Alias volume_name mismatch: {alias_parsed['volume_name']!r} != {volume_name!r}"
                    )
                if alias_parsed["filename"] != expected_background_name:
                    raise AssertionError(
                        f"Alias filename mismatch: {alias_parsed['filename']!r} != {expected_background_name!r}"
                    )

            app_iloc = decode_iloc(by_key[(app_name, "Iloc")].value)
            apps_iloc = decode_iloc(by_key[("Applications", "Iloc")].value)
            if expected_layout is not None:
                if app_iloc != expected_layout.app_pos:
                    raise AssertionError(f"App Iloc {app_iloc} != {expected_layout.app_pos}")
                if apps_iloc != expected_layout.applications_pos:
                    raise AssertionError(f"Applications Iloc {apps_iloc} != {expected_layout.applications_pos}")
                if bwsp.get("WindowBounds") != expected_layout.window_bounds_str:
                    raise AssertionError(
                        f"WindowBounds {bwsp.get('WindowBounds')!r} != {expected_layout.window_bounds_str!r}"
                    )

            return {
                "app_name": app_name,
                "codesign_verified": verify_codesign,
                "applications_target": target,
                "record_count": len(records),
                "bwsp": bwsp,
                "icvp": icvp,
                "alias": alias_parsed,
                "app_iloc": app_iloc,
                "applications_iloc": apps_iloc,
                "has_volume_icon": (mountpoint / ".VolumeIcon.icns").is_file(),
            }
        finally:
            _detach_volume(dev_entry)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build a branded macOS .dmg drag-to-Applications installer for Harbor."
    )
    parser.add_argument("app", type=Path, help="Path to Harbor.app bundle.")
    parser.add_argument("--output", "-o", type=Path, required=True, help="Destination .dmg path.")
    parser.add_argument("--volume-name", default="Harbor", help="Mounted DMG volume name (default: Harbor).")
    parser.add_argument(
        "--background",
        type=Path,
        default=DEFAULT_BACKGROUND_TIFF,
        help="Path to HiDPI background TIFF/PNG (default: build-support/dmg_assets/background.tiff).",
    )
    parser.add_argument(
        "--volume-icon",
        type=Path,
        default=None,
        help="Optional explicit .icns for the DMG volume icon.",
    )
    parser.add_argument(
        "--format",
        choices=("UDZO", "ULFO"),
        default="UDZO",
        help="Compressed read-only DMG format (default: UDZO).",
    )
    parser.add_argument(
        "--no-verify",
        action="store_true",
        help="Skip post-build mount & integrity verification.",
    )
    args = parser.parse_args(argv)

    out = build_dmg(
        app_path=args.app,
        output_path=args.output,
        volume_name=args.volume_name,
        background_path=args.background,
        volume_icon_path=args.volume_icon,
        dmg_format=args.format,
        verify=not args.no_verify,
    )
    size_mb = out.stat().st_size / (1024 * 1024)
    print(f"Built verified DMG: {out} ({size_mb:.1f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
