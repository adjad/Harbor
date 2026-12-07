"""Settings › Models › Advanced: sampling, model folders and the GPU power caps.

Stored in Harbor's own config (HARBOR_HOME/advanced/settings.json, 0600), so the
choices survive a restart. The GPU caps are not stored here: they are the existing
"Save power" caps (service/inference/power_tier.py), saved beside its switch.

IMPORTANT rules:
- Every value is checked before anything is saved; one bad value saves nothing and
  the error is a plain sentence the notch can show as is.
- Sampling is a default, not an override. It goes only to a local engine (Harbor's
  built-in one, on a Mac or on Linux, or the person's own oMLX app), never to a cloud provider,
  and only where a call left that value unset: a call that picks its own
  temperature on purpose (a classifier at 0, say) keeps it. Unset here means the
  engine's per-model settings (service/engine/profiles.py) apply, as before.
- Model folders are what the built-in engine lists besides Harbor's own download
  folder, which always stays first so downloads and their checks are unchanged.
  Unset means the usual oMLX folders found on this Mac (manager.USER_MODEL_DIRS).
  The engine reads its folders when it starts.
"""
from __future__ import annotations

import json
import math
import os
import tempfile
from pathlib import Path
from typing import Any, Iterable

from service.paths import MOE_DIR

SETTINGS_PATH = MOE_DIR / "advanced" / "settings.json"

# Ranges oMLX accepts for these request fields; top_k 0 means no top-k cut.
TEMPERATURE_RANGE = (0.0, 2.0)
TOP_P_RANGE = (0.0, 1.0)          # exclusive of 0
TOP_K_RANGE = (0, 1000)
MAX_FOLDERS = 8
SAMPLING_KEYS = ("temperature", "top_p", "top_k")


# --- storage ----------------------------------------------------------------------

def _read(path: Path | None = None) -> dict:
    path = SETTINGS_PATH if path is None else path
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 — missing or unreadable means the defaults
        return {}
    return data if isinstance(data, dict) else {}


def _write(data: dict, path: Path | None = None) -> None:
    path = SETTINGS_PATH if path is None else path
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(path.parent, 0o700)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# --- validation (plain messages) ----------------------------------------------------

def _number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def check_temperature(value: object) -> float:
    low, high = TEMPERATURE_RANGE
    # Checked after rounding, so what is saved is what passed.
    value = round(float(value), 3) if _number(value) else None
    if value is None or not low <= value <= high:
        raise ValueError(f"Temperature must be a number from {low:g} to {high:g}.")
    return value


def check_top_p(value: object) -> float:
    low, high = TOP_P_RANGE
    value = round(float(value), 3) if _number(value) else None
    if value is None or not low < value <= high:
        raise ValueError(f"Top-p must be more than {low:g} and at most {high:g}.")
    return value


def check_top_k(value: object) -> int:
    low, high = TOP_K_RANGE
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"Top-k must be a whole number from {low} to {high} (0 means no limit).")
    return value


_CHECKS = {"temperature": check_temperature, "top_p": check_top_p, "top_k": check_top_k}


def check_sampling(values: object) -> dict[str, Any]:
    """The changes to sampling: each key a checked value, or None to go back to the model's own."""
    if not isinstance(values, dict):
        raise ValueError("Sampling must be a set of values.")
    unknown = sorted(set(values) - set(SAMPLING_KEYS))
    if unknown:
        raise ValueError(f"Unknown sampling setting: {unknown[0]}.")
    return {key: None if value is None else _CHECKS[key](value) for key, value in values.items()}


def check_folder(raw: object, *, own: Path | None = None, saved: Iterable[str] = ()) -> str:
    """`raw` as an absolute path to an existing folder, or ValueError. A folder already
    saved may be missing for now (an unplugged disk): it is kept, so other changes still save."""
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("A model folder must be a path.")
    if any(ord(ch) < 32 for ch in raw) or len(raw) > 1024:
        raise ValueError("That folder path has characters Harbor can't use.")
    path = Path(raw.strip()).expanduser()
    if not path.is_absolute():
        raise ValueError("Use the full path of the model folder.")
    try:
        missing = not path.exists() and not path.is_symlink()
    except OSError:
        missing = True
    if missing and str(path) in set(saved):
        return str(path)
    try:
        if path.is_symlink():
            raise ValueError(f"{path} is a shortcut. Pick the folder it points to.")
        if not path.is_dir():
            raise ValueError(f"{path} isn't a folder on this Mac.")
        resolved = path.resolve()
    except OSError:
        raise ValueError(f"Harbor can't open {path}.") from None
    if resolved == Path("/") or resolved == Path.home().resolve():
        raise ValueError("Pick the folder that holds your models, not the whole disk or home folder.")
    if own is not None and resolved == Path(own).resolve():
        raise ValueError("That is Harbor's own model folder; it is always listed.")
    return str(path)


def check_folders(values: object, *, own: Path | None = None,
                  saved: Iterable[str] | None = None) -> list[str]:
    if not isinstance(values, list):
        raise ValueError("Model folders must be a list of paths.")
    if len(values) > MAX_FOLDERS:
        raise ValueError(f"Harbor can list at most {MAX_FOLDERS} model folders.")
    saved = list(custom_folders() or []) if saved is None else list(saved)
    checked: list[str] = []
    seen: set[str] = set()
    for raw in values:
        path = check_folder(raw, own=own, saved=saved)
        try:
            key = str(Path(path).resolve())
        except OSError:
            key = path
        if key in seen:
            raise ValueError(f"{path} is listed twice.")
        seen.add(key)
        checked.append(path)
    return checked


# --- reads ------------------------------------------------------------------------

def sampling(path: Path | None = None) -> dict[str, Any]:
    """Every sampling key, None where the model's own setting applies. Bad saved values read as None."""
    raw = _read(path).get("sampling")
    raw = raw if isinstance(raw, dict) else {}
    found: dict[str, Any] = {}
    for key in SAMPLING_KEYS:
        value = raw.get(key)
        try:
            found[key] = None if value is None else _CHECKS[key](value)
        except ValueError:
            found[key] = None
    return found


def sampling_fields(path: Path | None = None) -> dict[str, Any]:
    """The request fields for the person's sampling: only the keys they set."""
    return {key: value for key, value in sampling(path).items() if value is not None}


def custom_folders(path: Path | None = None) -> list[str] | None:
    """The folders the person chose, or None when they never chose (the usual ones apply)."""
    raw = _read(path).get("model_folders")
    if not isinstance(raw, list):
        return None
    return [d for d in raw if isinstance(d, str) and d]


def own_folder() -> Path:
    from service.engine.mode import engine_models_dir
    return engine_models_dir()


def engine_folders(own: Path | None = None, path: Path | None = None) -> list[Path]:
    """The folders the built-in engine lists besides its own: the person's, or the usual ones.
    A chosen folder that has gone (an unplugged disk) is left out until it is back.

    Looks in those folders, which may wait for macOS's privacy prompt: never on the
    service's startup path (engine.runtime.manager defers it to the engine's prepare())."""
    own = own_folder() if own is None else own
    chosen = custom_folders(path)
    if chosen is None:
        from service.engine.manager import user_model_dirs
        return user_model_dirs(own=own)
    found: list[Path] = []
    for raw in chosen:
        folder = Path(raw)
        try:
            if folder.is_symlink() or not folder.is_dir():
                continue
            if folder.resolve() == own.resolve():
                continue
        except OSError as error:
            # Desktop, Documents, Downloads or a removable disk the person said no to.
            from service.engine.manager import folder_refused
            folder_refused(folder, error)
            continue
        found.append(folder)
    return found


def own_folders_left() -> list[Path]:
    """Harbor's own model folders besides own_folder(): with the encrypted vault on, the
    models folder an older Harbor let the engine download into the vault
    (mode.engine_model_dirs), while it still holds anything. The engine still lists it."""
    from service.engine.mode import engine_model_dirs
    return engine_model_dirs()[1:]


def folder_listing(own: Path | None = None, path: Path | None = None) -> list[dict[str, Any]]:
    """Each folder the engine lists, in its order, with the models found in it. A folder of
    Harbor's own left inside the vault (own_folders_left) comes last, so the rows the person
    chose keep their places, and it is marked own: never one of the chosen folders, never
    removed from the list, shown so its copies can be found and deleted by hand."""
    from service.setup.local_models import models_in_folder
    left = own_folders_left() if own is None else []
    own = own_folder() if own is None else own
    rows = [{"path": str(own), "own": True, "available": own.is_dir(), "models": models_in_folder(own)}]
    chosen = custom_folders(path)
    shown = [Path(d) for d in chosen] if chosen is not None else engine_folders(own, path)
    for folder in shown:
        try:
            available = folder.is_dir() and not folder.is_symlink()
        except OSError:
            available = False
        rows.append({"path": str(folder), "own": False, "available": available,
                     "models": models_in_folder(folder) if available else []})
    for folder in left:
        rows.append({"path": str(folder), "own": True, "available": folder.is_dir(),
                     "models": models_in_folder(folder)})
    return rows


# --- writes -----------------------------------------------------------------------

def save(changes: dict[str, Any], *, own: Path | None = None, path: Path | None = None) -> dict:
    """Check every change, then save them together. Keys: "sampling" (a dict; a None
    value resets that key) and "model_folders" (a list, or None for the usual folders).
    Raises ValueError with a plain message and saves nothing when any value is wrong."""
    unknown = sorted(set(changes) - {"sampling", "model_folders"})
    if unknown:
        raise ValueError(f"Unknown setting: {unknown[0]}.")
    data = _read(path)
    if "sampling" in changes:
        checked = check_sampling(changes["sampling"])
        current = {k: v for k, v in sampling(path).items() if v is not None}
        for key, value in checked.items():
            if value is None:
                current.pop(key, None)
            else:
                current[key] = value
        data["sampling"] = current
    if "model_folders" in changes:
        folders = changes["model_folders"]
        if folders is None:
            data.pop("model_folders", None)
        else:
            data["model_folders"] = check_folders(folders, own=own_folder() if own is None else own,
                                                  saved=custom_folders(path) or [])
    _write(data, path)
    return data
