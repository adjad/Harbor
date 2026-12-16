"""The menu entry and the software centre's record pass the desktops' own validators."""
from datetime import datetime, timezone
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "linux" / "packaging"))

import build_tarball  # noqa: E402
from tests.linux.harness import need  # noqa: E402

ID = "com.harbor.assistant"


def _share(tmp_path) -> Path:
    build_tarball.copy_desktop_files(tmp_path, "1.2.3", datetime(2026, 1, 2, tzinfo=timezone.utc))
    return tmp_path


def _passes(*command) -> None:
    done = subprocess.run([str(part) for part in command], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0 and "error" not in done.stdout.lower(), done.stdout + done.stderr


def test_the_menu_entry_is_valid(tmp_path):
    need("desktop-file-validate")
    entry = _share(tmp_path) / "applications" / f"{ID}.desktop"
    entry.write_text(entry.read_text().replace("@EXEC@", "/usr/bin/harbor"))
    _passes("desktop-file-validate", entry)


def test_the_software_centre_record_is_valid(tmp_path):
    need("appstreamcli")
    _passes("appstreamcli", "validate", "--no-net", _share(tmp_path) / "metainfo" / f"{ID}.metainfo.xml")


def test_every_icon_size_is_there(tmp_path):
    icons = _share(tmp_path) / "icons" / "hicolor"
    sizes = {path.parts[-3] for path in icons.rglob(f"{ID}*")}
    assert {"48x48", "128x128", "256x256", "512x512", "scalable", "symbolic"} <= sizes
