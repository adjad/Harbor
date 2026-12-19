"""Per-model settings Harbor seeds into its bundled engine.

Harbor omits sampling from its requests on purpose (see OmlxClient._payload), so
a model runs with whatever its entry in the engine's model_settings.json says.
A fresh engine has no entry, which means the engine's generic defaults: for
Gemma 4 E4B that is the wrong temperature, no MTP, and an 8k window. The
catalog (service/setup/catalog.py) carries each model's `engine_profile`; this
module writes it.

Two writes, because the engine caches model_settings.json at startup:

- `seed()` runs in EngineManager.prepare(), before the engine starts, so the
  profile is in the file the engine reads.
- `push()` runs once a download completes, through the engine's admin API, so a
  model that arrived after startup gets it without a restart.

A profile is applied once per version. `seeded_profiles.json` remembers the
fingerprint of what was written; a later change in the engine's admin UI is the
user's tuning and is kept until the catalog profile itself changes.

One setting is not the user's tuning, though: `trust_remote_code` lets a model
folder run its own Python. `turn_off_remote_code()` runs at every start of
Harbor's own engine (first start, restart after a crash, relaunch of Harbor) and
sets it back to off for every model in the file, seeded by Harbor or not.
"""
from __future__ import annotations

import hashlib
import json
import os
import stat
import tempfile
from pathlib import Path
from typing import Iterable

from service.setup import catalog

FILE_VERSION = 1

# Values an earlier catalog profile wrote that the current one no longer sets.
# The merge in seed() keeps keys outside the profile, so without this they would
# outlive the profile that set them. Removed only while they still hold exactly
# what Harbor wrote, so a value the person chose later in the engine's admin UI
# stays. Each cleanup runs once per install: the record notes it under
# RETIRED_KEY, so a forced reseed never takes back a value the person turned on
# again themselves. TurboQuant 6-bit KV was briefly Gemma's default and was withdrawn.
# A model-level 20 W GPU cap was briefly in Gemma's profile (8bff39bc) and was
# withdrawn: oMLX applies min(request, model), so it would cap every request,
# replies too (which must run uncapped).
# Each group is retired on its own: all of its keys must still hold Harbor's values.
RETIRED_KEY = "_retired"
RETIRED = {
    "gemma-4-E4B-it-oQ4e-mtp": (
        {"turboquant_kv_enabled": True, "turboquant_kv_bits": 6},
        {"gpu_power_limit_w": 20},
    ),
}


def fingerprint(profile: dict) -> str:
    return hashlib.sha256(json.dumps(profile, sort_keys=True).encode()).hexdigest()[:16]


def profiled_models() -> list[catalog.CatalogModel]:
    return [m for m in (*catalog.PRIMARY_MODELS, *catalog.KEPT_MODELS) if m.engine_profile]


def _read(path: Path) -> dict:
    try:
        doc = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def _write_private(path: Path, doc: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w") as handle:
            json.dump(doc, handle, indent=2)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def seed(settings_path: Path, record_path: Path,
         models: Iterable[catalog.CatalogModel] | None = None, *, force: Iterable[str] = ()) -> list[str]:
    """Merge each model's profile into its entry when that profile version is new.

    Keys outside the profile are left alone (the engine and its admin UI own
    them). `force` re-applies the named models regardless of the record, for the
    write that follows an admin-API push. Returns the model ids written.
    """
    models = profiled_models() if models is None else list(models)
    forced = set(force)
    doc = _read(settings_path)
    entries = doc.get("models") if isinstance(doc.get("models"), dict) else {}
    record = _read(record_path)
    written = []
    for model in models:
        mark = fingerprint(model.engine_profile)
        if record.get(model.id) == mark and model.id not in forced:
            continue
        entry = entries.get(model.id) if isinstance(entries.get(model.id), dict) else {}
        entry = _retire_once(model, entry, record)
        entries[model.id] = {**entry, **model.engine_profile}
        record[model.id] = mark
        written.append(model.id)
    if written:
        doc["version"] = doc.get("version", FILE_VERSION)
        doc["models"] = entries
        _write_private(settings_path, doc)
        _write_private(record_path, record)
    return written


def _retire_once(model: catalog.CatalogModel, entry: dict, record: dict) -> dict:
    """The entry without the values RETIRED lists for it, each group the first time only."""
    done = record.get(RETIRED_KEY) if isinstance(record.get(RETIRED_KEY), dict) else {}
    marks = done.get(model.id)
    # Records from before groups held one mark as a string.
    marks = [marks] if isinstance(marks, str) else list(marks) if isinstance(marks, list) else []
    for group in RETIRED.get(model.id, ()):
        retired = {k: v for k, v in group.items() if k not in model.engine_profile}
        if not retired:
            continue
        mark = fingerprint(retired)
        if mark in marks:
            continue
        marks.append(mark)
        if all(entry.get(k) == v for k, v in retired.items()):
            entry = {k: v for k, v in entry.items() if k not in retired}
    if marks:
        record[RETIRED_KEY] = {**done, model.id: marks}
    return entry


def push_body(entry: dict, allowed: set[str] | None) -> dict:
    """The admin API's PUT replaces the whole entry and rejects unknown keys:
    send the full entry, filtered to what its schema accepts when known."""
    return {k: v for k, v in entry.items() if allowed is None or k in allowed}


def entry_for(settings_path: Path, model_id: str) -> dict | None:
    entries = _read(settings_path).get("models")
    entry = entries.get(model_id) if isinstance(entries, dict) else None
    return entry if isinstance(entry, dict) else None


REMOTE_CODE_KEY = "trust_remote_code"


def _remote_code_note(why: str) -> None:
    print(f"[engine] Harbor could not check the engine's remote code setting ({why}); "
          "the engine starts with that file as it is.", flush=True)


def _is_owners_omlx(path: Path) -> bool:
    """True for the model_settings.json of the owner's separate oMLX app (~/.omlx), however
    reached. Harbor's own engine keeps its state in Harbor's data folder, never there."""
    try:
        return path.resolve().parent == (Path.home() / ".omlx").resolve()
    except (OSError, RuntimeError):
        return True      # cannot tell where it is: do not write it


def turn_off_remote_code(settings_path: Path) -> list[str]:
    """Set trust_remote_code to False in every model entry of Harbor's own engine's
    model_settings.json where the engine would read it as on. Returns the model ids changed.

    The engine takes the flag only from a model's own entry, as bool(value): so "true", 1 and
    even "false" count as on. Saved profiles (model_profiles.json) and templates can never carry
    it (the engine filters it out), and there is no global default, environment variable or
    command-line switch for it in the engine's settings (only its multi-Mac cluster launcher
    passes --trust-remote-code, which Harbor does not use). Every other value in the file is
    kept; the file is rewritten (temp file, rename, same permissions) only when something
    changes. A file that is missing needs nothing. One that cannot be read or is not the
    expected shape is left untouched with one log line: the engine cannot use it either (it
    starts with no per-model settings), so it still starts. Never touches ~/.omlx.
    A rewrite that fails raises OSError: there the engine would read the flag as set."""
    if _is_owners_omlx(settings_path):
        _remote_code_note("that file belongs to the separate oMLX app, which Harbor never changes")
        return []
    try:
        raw = settings_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as error:
        _remote_code_note(f"model_settings.json unreadable: {type(error).__name__}")
        return []
    try:
        doc = json.loads(raw)
    except ValueError:
        doc = None
    if not isinstance(doc, dict):
        _remote_code_note("model_settings.json is not a settings file")
        return []
    entries = doc.get("models", {})
    if not isinstance(entries, dict):
        _remote_code_note("model_settings.json has no model list")
        return []
    changed = [model_id for model_id, entry in entries.items()
               if isinstance(entry, dict) and bool(entry.get(REMOTE_CODE_KEY))]
    if not changed:
        return []
    for model_id in changed:
        entries[model_id][REMOTE_CODE_KEY] = False
    _rewrite_keeping_mode(settings_path, doc)
    return changed


def _rewrite_keeping_mode(path: Path, doc: dict) -> None:
    mode = stat.S_IMODE(path.stat().st_mode)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(doc, handle, indent=2)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
