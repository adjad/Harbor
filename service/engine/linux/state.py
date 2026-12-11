"""What Harbor remembers about this computer's engine, in <data>/engine/linux.json:
the person's choices, each device's result and speed, and the drivers they were
measured with. A driver or engine change drops the results, never the choices."""
from __future__ import annotations

import json
import logging
import math
import threading
from pathlib import Path

from .choose import Speed
from .process import write_private

log = logging.getLogger(__name__)

SCHEMA = 1
AUTO = "auto"


class State:
    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.RLock()
        self.keep = True            # False: this process only looks (harbor doctor)
        self.model = self.device = AUTO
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
            text = json.dumps({"schema": SCHEMA, "model": self.model, "device": self.device, "vision": self.vision,
                               "stamp": self.stamp, "results": self.results}, indent=1)
            write_private(self.path, text)

    def choose(self, *, model: str | None = None, device: str | None = None, vision: bool | None = None) -> None:
        with self._lock:
            before = self.model, self.device, self.vision
            self.model = model if model is not None else self.model
            self.device = device if device is not None else self.device
            self.vision = vision if vision is not None else self.vision
            try:
                self.save()
            except OSError:
                self.model, self.device, self.vision = before
                raise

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
