"""What Harbor remembers about this computer's engine, in <data>/engine/linux.json:
the person's choices, each device's result and speed, and the drivers they were
measured with. A driver or engine change drops the results, never the choices.

The same choices can also be written by hand, in $XDG_CONFIG_HOME/harbor/engine.json
(~/.config/harbor/engine.json), for when the automatic choice is wrong and Settings can't be
reached. What is set there wins over Settings:
    {"model": "<model id>", "device": "cpu" or a device key, "layers": "all" or a number,
     "context": 32768}
A value that isn't one of these is ignored, and `harbor doctor` says so."""
from __future__ import annotations

import json
import logging
import math
import os
import re
import stat
import threading
from pathlib import Path
from typing import Mapping

from .choose import Choice, Speed
from .process import write_private

log = logging.getLogger(__name__)

SCHEMA = 1
AUTO = "auto"
LEAST_CONTEXT, MOST_CONTEXT = 8192, 1048576
FIELDS = ("model", "device", "layers", "context")


def config_path(environ: Mapping[str, str] = os.environ) -> Path:
    base = environ.get("XDG_CONFIG_HOME", "")
    folder = Path(base) if os.path.isabs(base) else Path(environ.get("HOME") or Path.home()) / ".config"
    return folder / "harbor" / "engine.json"


_DIGITS = re.compile(r"[0-9]{1,3}")         # ASCII only: str.isdigit() also takes "²" and "①"
CONFIG_MOST_BYTES = 64 * 1024


def layers_value(value) -> str | None:
    """ "auto", "all" or a number of layers, as --gpu-layers takes it; None: not one of these."""
    if type(value) is int and 0 <= value <= 999:
        return str(value)
    if isinstance(value, str) and value in (AUTO, "all"):
        return value
    if isinstance(value, str) and _DIGITS.fullmatch(value):
        return str(int(value))
    return None


def context_value(value) -> int | None:
    """0 (Harbor decides) or a context Harbor's tools fit in; None: not one of these."""
    if type(value) is int and (value == 0 or LEAST_CONTEXT <= value <= MOST_CONTEXT):
        return value
    return None


def _field(name: str, value):
    if name in ("model", "device"):
        return value if isinstance(value, str) and value.strip() and len(value) <= 300 else None
    return layers_value(value) if name == "layers" else context_value(value)


_read_cache: dict[Path, tuple[tuple, tuple[dict, list[str]]]] = {}
_read_lock = threading.Lock()


def read_config(path: Path) -> tuple[dict, list[str]]:
    """The choices set in the config file, and the names of any it sets wrongly. Read again only
    when the file changes; only a small regular file is read at all (not a pipe or a device, which
    could block, or a huge file)."""
    try:
        seen = os.stat(path)
    except FileNotFoundError:
        return {}, []
    except OSError:
        return {}, ["the file"]
    if not stat.S_ISREG(seen.st_mode) or seen.st_size > CONFIG_MOST_BYTES:
        return {}, ["the file"]
    stamp = (seen.st_ino, seen.st_mtime_ns, seen.st_size)
    with _read_lock:
        cached = _read_cache.get(path)
    if cached is not None and cached[0] == stamp:
        found, wrong = cached[1]
        return dict(found), list(wrong)
    answer = _parse_config(path)
    with _read_lock:
        _read_cache[path] = (stamp, answer)
    return dict(answer[0]), list(answer[1])


def _parse_config(path: Path) -> tuple[dict, list[str]]:
    try:
        # Not blocking, and checked again once open: a named pipe put in its place since the
        # check before can neither make the open wait nor be read.
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0))
        with open(fd, "rb") as handle:
            seen = os.fstat(handle.fileno())
            if not stat.S_ISREG(seen.st_mode) or seen.st_size > CONFIG_MOST_BYTES:
                return {}, ["the file"]
            raw = handle.read(CONFIG_MOST_BYTES + 1)
        doc = json.loads(raw.decode("utf-8")) if len(raw) <= CONFIG_MOST_BYTES else None
    except (OSError, ValueError, RecursionError):
        return {}, ["the file"]
    if not isinstance(doc, dict):
        return {}, ["the file"]
    found, wrong = {}, []
    for name in FIELDS:
        if name not in doc:
            continue
        try:
            value = _field(name, doc[name])
        except (ValueError, TypeError, OverflowError):
            value = None                # one bad field is named and left out; the others still count
        if value is None:
            wrong.append(name)
        else:
            found[name] = value
    wrong += sorted(str(name)[:40] for name in set(doc) - set(FIELDS))
    return found, wrong


class State:
    def __init__(self, path: Path, config: Path | None = None):
        self.path = path
        self.config = config if config is not None else config_path()
        self._lock = threading.RLock()
        self.keep = True            # False: this process only looks (harbor doctor)
        self.model = self.device = self.layers = AUTO
        self.context = 0
        self.vision = True
        self.stamp: list[str] = []
        self.results: dict[str, dict] = {}      # device key -> {"ok", "reason", "read_tps", "write_tps"}
        self._load()

    def _load(self) -> None:
        try:
            doc = json.loads(self.path.read_text())
        except (OSError, ValueError, RecursionError):
            return
        if not isinstance(doc, dict) or doc.get("schema") != SCHEMA:
            return
        for name in ("model", "device"):
            if isinstance(doc.get(name), str) and doc[name]:
                setattr(self, name, doc[name])
        if (layers := layers_value(doc.get("layers"))) is not None:
            self.layers = layers
        if (context := context_value(doc.get("context"))) is not None:
            self.context = context
        if isinstance(doc.get("vision"), bool):
            self.vision = doc["vision"]
        if isinstance(doc.get("stamp"), list) and all(isinstance(item, str) for item in doc["stamp"]):
            self.stamp = doc["stamp"]
        if isinstance(doc.get("results"), dict):
            self.results = {key: value for key, value in doc["results"].items()
                            if isinstance(value, dict) and isinstance(value.get("ok"), bool)}

    def _save_results(self) -> None:
        """A full disk costs another test after a restart, never the engine that just passed one."""
        try:
            self.save()
        except OSError as error:
            log.warning("the engine's results could not be saved (%s)", type(error).__name__)

    def save(self) -> None:
        if not self.keep:
            return
        with self._lock:
            text = json.dumps({"schema": SCHEMA, "model": self.model, "device": self.device, "layers": self.layers,
                               "context": self.context, "vision": self.vision, "stamp": self.stamp,
                               "results": self.results}, indent=1)
            write_private(self.path, text)

    def choose(self, *, model: str | None = None, device: str | None = None, vision: bool | None = None,
               layers: str | None = None, context: int | None = None) -> None:
        with self._lock:
            before = self.model, self.device, self.vision, self.layers, self.context
            self.model = model if model is not None else self.model
            self.device = device if device is not None else self.device
            self.vision = vision if vision is not None else self.vision
            self.layers = layers if layers is not None else self.layers
            self.context = context if context is not None else self.context
            try:
                self.save()
            except OSError:
                self.model, self.device, self.vision, self.layers, self.context = before
                raise

    def choice(self) -> Choice:
        """What the person set: the config file's values over the ones from Settings."""
        found, _ = read_config(self.config)
        with self._lock:
            mine = {"model": self.model, "device": self.device, "layers": self.layers, "context": self.context}
        return Choice(**{**mine, **found})

    def set_by_file(self) -> tuple[list[str], list[str]]:
        """The choices the config file sets, and those it sets wrongly (which are ignored)."""
        found, wrong = read_config(self.config)
        return sorted(found), wrong

    def match(self, stamp: list[str]) -> bool:
        """Whether the results still describe this computer; if not, they are dropped."""
        with self._lock:
            if self.stamp == stamp:
                return True
            self.stamp, self.results = stamp, {}
            self._save_results()
            return False

    def record(self, key: str, ok: bool, reason: str = "", speed: Speed | None = None) -> None:
        with self._lock:
            row = {"ok": ok, "reason": reason}
            if speed is not None:
                row.update(read_tps=speed.read_tps, write_tps=speed.write_tps)
            elif ok and (old := self.results.get(key)) and "read_tps" in old:
                row.update(read_tps=old["read_tps"], write_tps=old["write_tps"])
            self.results[key] = row
            self._save_results()

    def known(self) -> dict[str, dict]:
        with self._lock:
            return dict(self.results)

    def speeds(self) -> dict[str, Speed]:
        found = {}
        for key, row in self.known().items():
            values = row.get("read_tps"), row.get("write_tps")
            if row["ok"] and all(type(value) in (int, float) and math.isfinite(value) and value > 0
                                 for value in values):
                found[key] = Speed(*map(float, values))
        return found

    def refused(self) -> set[str]:
        return {key for key, row in self.known().items() if not row["ok"]}
