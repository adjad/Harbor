"""A private PipeWire with a pretend microphone and pretend speakers.

What a test plays into `sound.say(...)` is what the microphone hears. What Harbor plays goes to
the speakers, whose sound Harbor records as "this computer's own sound".
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

from tests.linux.harness import Child, need, wait_for

# A null sink takes what is played "into" the microphone and a loopback offers it as a source:
# a stream can't be aimed at a source directly (it would go to the speakers instead).
_DEVICES = """
context.objects = [
  { factory = adapter args = { factory.name = support.null-audio-sink node.name = "harbor-speakers"
      node.description = "Pretend speakers" media.class = Audio/Sink audio.position = [ FL FR ]
      object.linger = true monitor.channel-volumes = true priority.session = 2000 } }
]
context.modules = [
  { name = libpipewire-module-loopback args = { audio.position = [ MONO ]
      capture.props = { node.name = "harbor-mouth" node.description = "Into the microphone"
        media.class = Audio/Sink priority.session = 1 }
      playback.props = { node.name = "harbor-microphone" node.description = "Pretend microphone"
        media.class = Audio/Source priority.session = 2000 } } }
]
"""


class Sound:
    def __init__(self, folder: Path) -> None:
        need("pipewire", "wireplumber", "pipewire-pulse", "pw-play", "pw-dump", "pw-record")
        self.folder = folder
        # A socket path has a length limit that pytest's folders can pass.
        self.runtime = Path(tempfile.mkdtemp(prefix="hv-"))
        config = folder / "config" / "pipewire" / "pipewire.conf.d"
        config.mkdir(parents=True)
        (config / "devices.conf").write_text(_DEVICES)
        self.env = {"XDG_RUNTIME_DIR": str(self.runtime), "XDG_CONFIG_HOME": str(folder / "config"),
                    "XDG_STATE_HOME": str(folder / "state")}
        env = {**os.environ, **self.env}
        self._children = []
        for program in ("pipewire", "wireplumber", "pipewire-pulse"):
            log = folder / f"{program}.log"
            self._children.append(Child([program], log=log, env=env))
            if program == "pipewire":
                wait_for(lambda: (self.runtime / "pipewire-0").exists(), program, self._children[0].process, log)
        wait_for(lambda: (self.runtime / "pulse" / "native").exists(), "pipewire-pulse",
                 self._children[2].process, folder / "pipewire-pulse.log")
        wait_for(self._ready, "the pretend devices", self._children[1].process, folder / "wireplumber.log")

    def _ready(self) -> bool:
        done = subprocess.run(["pw-dump"], env={**os.environ, **self.env}, capture_output=True, text=True)
        try:
            names = {((item.get("info") or {}).get("props") or {}).get("node.name") for item in json.loads(done.stdout)}
        except ValueError:
            return False
        return {"harbor-speakers", "harbor-microphone", "harbor-mouth"} <= names

    def play(self, wav: Path, target: str) -> subprocess.Popen:
        return subprocess.Popen(["pw-play", "--target", target, str(wav)], env={**os.environ, **self.env})

    def say(self, wav: Path) -> subprocess.Popen:
        """Into the microphone."""
        return self.play(wav, "harbor-mouth")

    def stop(self) -> None:
        for child in reversed(self._children):
            child.stop()
        shutil.rmtree(self.runtime, ignore_errors=True)


@pytest.fixture
def sound(tmp_path, session_bus, monkeypatch, on_linux):
    made = Sound(tmp_path)
    for name, value in made.env.items():
        monkeypatch.setenv(name, value)
    from service.linux.voice import capture
    monkeypatch.setattr(capture, "_seen", None)
    monkeypatch.setattr(capture, "_raw_option", {})
    try:
        yield made
    finally:
        made.stop()
