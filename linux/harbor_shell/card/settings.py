"""The shell's own settings: one small JSON file, with the Mac app's key names."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Mapping


def path(environ: Mapping[str, str] = os.environ) -> Path:
    base = environ.get("XDG_CONFIG_HOME", "")
    folder = Path(base) if os.path.isabs(base) else Path(environ.get("HOME") or Path.home()) / ".config"
    return folder / "harbor" / "shell.json"


def state_dir(environ: Mapping[str, str] = os.environ) -> Path:
    base = environ.get("XDG_STATE_HOME", "")
    folder = Path(base) if os.path.isabs(base) else Path(environ.get("HOME") or Path.home()) / ".local" / "state"
    return folder / "harbor"


class Settings:
    def __init__(self, file: Path | None = None):
        self._file = file or path()
        self._values: dict[str, Any] = {}
        try:
            found = json.loads(self._file.read_text(encoding="utf-8"))
            if isinstance(found, dict):
                self._values = found
        except (OSError, ValueError):
            pass

    def get(self, key: str, default: Any = None) -> Any:
        return self._values.get(key, default)

    def clear(self) -> None:
        self._values = {}
        self._file.unlink(missing_ok=True)

    def set(self, key: str, value: Any) -> bool:
        """False when it could not be written; it still holds until Harbor quits."""
        if value is None:
            self._values.pop(key, None)
        else:
            self._values[key] = value
        temporary = self._file.with_name(f".{self._file.name}.{os.getpid()}.tmp")
        try:
            self._file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as file:
                json.dump(self._values, file, indent=2, sort_keys=True)
                file.write("\n")
            os.replace(temporary, self._file)
        except OSError:
            return False
        return True
