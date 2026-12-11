"""Temporary: which way of stopping speech-dispatcher is quiet soonest."""
import asyncio
import os
import socket
import subprocess
import time

import pytest

from service.linux.voice import audio, capture
from tests.linux.harness import Child, wait_for

TEXT = "This is a test of the system voice. " * 8


def ssip(path, *lines):
    link = socket.socket(socket.AF_UNIX)
    link.connect(path)
    file = link.makefile("rwb")
    said = []
    for line in lines:
        file.write(line.encode() + b"\r\n")
        file.flush()
        while True:
            reply = file.readline().decode().strip()
            said.append(reply)
            if reply[3:4] == " ":
                break
    return link, said


@pytest.mark.parametrize("how", ["stop", "cancel", "kill", "ssip-stop", "ssip-cancel", "ssip-sentences-cancel", "ssip-close"])
def test_which(sound, tmp_path, how):
    log = tmp_path / "speechd.log"
    service = Child(["speech-dispatcher", "--run-single", "--timeout", "0", "--log-level", "4"], log=log)
    path = str(sound.runtime / "speech-dispatcher" / "speechd.sock")
    try:
        wait_for(lambda: os.path.exists(path), "speech-dispatcher", service.process, log)

        async def go():
            async with capture.Recorder(system=True) as speakers:
                if how.startswith("ssip"):
                    parts = TEXT.strip().split(". ") if "sentences" in how else [TEXT]
                    lines = ["SET SELF CLIENT_NAME test:harbor:main", "SET SELF PRIORITY message" if len(parts) == 1 else "SET SELF PRIORITY text"]
                    link, said = ssip(path, *lines)
                    file = link.makefile("rwb")
                    for part in parts:
                        for chunk in ("SPEAK", part + "\r\n."):
                            file.write(chunk.encode() + b"\r\n")
                            file.flush()
                            while (reply := file.readline().decode().strip())[3:4] != " ":
                                said.append(reply)
                            said.append(reply)
                    print(said)
                else:
                    speaker = subprocess.Popen(["spd-say", "--wait", "--application-name", "Harbor", "--", TEXT])
                heard = bytearray()
                while audio.seconds(heard) < 4:
                    heard += await speakers.read()
                assert audio.level(bytes(heard[len(heard) // 2:])) > -45
                began = time.monotonic()
                if how in ("stop", "cancel"):
                    done = await asyncio.to_thread(subprocess.run, ["spd-say", f"--{how}"], capture_output=True, text=True)
                    print(done)
                elif how == "kill":
                    speaker.kill()
                elif how == "ssip-close":
                    file.close()
                    link.close()
                else:
                    file.write(b"STOP SELF\r\n" if how == "ssip-stop" else b"CANCEL SELF\r\n")
                    file.flush()
                    print(file.readline())
                told = time.monotonic() - began
                quiet = 0.0
                while quiet < 0.5 and time.monotonic() - began < 20:
                    frame = await speakers.read()
                    quiet = quiet + audio.seconds(frame) if audio.level(frame) < -60 else 0.0
                return told, time.monotonic() - began - quiet
        told, took = asyncio.run(go())
        print(f"RESULT {how}: told in {told:.2f} s, quiet after {took:.2f} s")
        print(subprocess.run("ls -R ~/.cache/speech-dispatcher /run/user/*/speech-dispatcher 2>/dev/null | head; cat /etc/speech-dispatcher/speechd.conf | grep -v '^#' | grep .; speech-dispatcher --version", shell=True, capture_output=True, text=True).stdout[-1500:])
    finally:
        service.stop()
