
import os, subprocess, sys, tempfile
from pathlib import Path
R = Path(__file__).resolve().parents[3]; sys.path.insert(0, str(R))
from scripts import test_replay_failure_fixes as gate
prio, renderer, cold = sys.argv[1], sys.argv[2], sys.argv[3] == "cold"
keep = tempfile.mkdtemp(); bad = 0; said = []
for i in range(8):
    state = tempfile.mkdtemp() if cold else keep
    env = gate._environment(state); env["PYTHONPATH"] = f"{R}:{R/'linux'}"; env["PROBE"] = prio
    if renderer != "default": env["GSK_RENDERER"] = renderer
    d = subprocess.run(["xvfb-run", "-a", "-s", "-screen 0 1440x900x24", "/usr/bin/python3", "-m", "pytest", "-q", "-s", "--confcutdir", str(R/"tests/linux"),
        "tests/linux/shell/old_view.py", "-k", "suggestion_is_sent", "-o", "python_files=old_view.py"], cwd=R, env=env, text=True, capture_output=True)
    bad += d.returncode != 0
    said += [l for l in d.stdout.splitlines() if l.startswith("PROBE")]
print(f"RESULT priority {prio} renderer {renderer} {'cold' if cold else 'warm'}: {bad} of 8 failed")
print(chr(10).join(said[:3]), flush=True)
