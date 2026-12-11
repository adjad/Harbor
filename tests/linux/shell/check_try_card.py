"""The card for a person to try (try_card.py) opens, keeps to itself, and ends when it is told to."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPT = f"""
export GTK_A11Y=none
"{sys.executable}" -u "{HERE / 'try_card.py'}" > "$OUT/first.txt" 2>&1 & first=$!
for _ in $(seq 100); do
  gdbus call --session --dest org.freedesktop.DBus --object-path /org/freedesktop/DBus \\
    --method org.freedesktop.DBus.NameHasOwner com.harbor.assistant | grep -q true && break
  sleep 0.2
done
"{sys.executable}" -u "{HERE / 'try_card.py'}" > "$OUT/second.txt" 2>&1; echo $? > "$OUT/second.code"
sleep 1
kill -INT $first
wait $first; echo $? > "$OUT/first.code"
"""


def test_it_opens_refuses_to_run_twice_and_leaves_nothing(tmp_path):
    home, out, temporary = tmp_path / "home", tmp_path / "out", tmp_path / "tmp"
    for folder in (home, out, temporary):
        folder.mkdir()
    env = {**os.environ, "HOME": str(home), "OUT": str(out), "TMPDIR": str(temporary)}
    for name in ("XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_DATA_HOME"):
        env.pop(name, None)
    subprocess.run(["dbus-run-session", "--", "bash", "-c", SCRIPT], env=env, timeout=90, check=True)
    first, second = (out / "first.txt").read_text(), (out / "second.txt").read_text()
    assert "Harbor is open" in first and "Traceback" not in first, first
    assert (out / "first.code").read_text().strip() == "0", first
    assert "already running" in second and (out / "second.code").read_text().strip() == "1", second
    assert not (home / ".config" / "harbor").exists() and not (home / ".local" / "state" / "harbor").exists()
    assert list(temporary.iterdir()) == []
