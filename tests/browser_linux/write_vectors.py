"""Writes vectors.json again after a change to service/browser/link/wire.py. Harbor's own
folders are never opened: every one is a throwaway first, and that is checked."""
import json
import os
from pathlib import Path
import sys
import tempfile

with tempfile.TemporaryDirectory() as home:
    os.environ.update({name: f"{home}/{name.lower()}" for name in (
        "HOME", "MOE_DIR", "HARBOR_HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME",
        "XDG_RUNTIME_DIR")})
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from service.paths import MOE_DIR
    if not MOE_DIR.resolve().is_relative_to(Path(home).resolve()):
        raise SystemExit(f"not run: Harbor's folder would be {MOE_DIR}")
    from tests.browser_linux.test_extension import VECTORS, vectors
    VECTORS.write_text(json.dumps(vectors(), indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
