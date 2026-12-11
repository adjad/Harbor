"""What a screen reader would find in the running card. Prints one line per control, and fails
when a control has no name. Another process, as a screen reader is.

    python3 read_aloud.py com.harbor.assistant [--expect "Allow once" ...]

`--ready` and `--waiting` also say whether the reader calls that control available."""
import argparse
import sys
import time

import gi

gi.require_version("Atspi", "2.0")
from gi.repository import Atspi  # noqa: E402

CONTROLS = {"push button", "button", "toggle button", "check box", "switch", "text", "entry", "radio button", "link",
            "page tab", "combo box", "menu item", "slider"}

parser = argparse.ArgumentParser()
parser.add_argument("app")
parser.add_argument("--expect", nargs="*", default=[])
parser.add_argument("--ready", nargs="*", default=[])
parser.add_argument("--waiting", nargs="*", default=[])
options = parser.parse_args()
Atspi.init()


def find():
    desktop = Atspi.get_desktop(0)
    for i in range(desktop.get_child_count()):
        app = desktop.get_child_at_index(i)
        if app is not None and options.app in (app.get_name() or ""):
            return app
    return None


def walk(node, depth=0):
    if node is None or depth > 60:
        return
    yield node
    for i in range(node.get_child_count()):
        yield from walk(node.get_child_at_index(i), depth + 1)


end = time.monotonic() + 10
while (app := find()) is None and time.monotonic() < end:
    time.sleep(0.2)
if app is None:
    names = [Atspi.get_desktop(0).get_child_at_index(i).get_name() for i in range(Atspi.get_desktop(0).get_child_count())]
    sys.exit(f"no screen reader would find {options.app}; it would find {names}")

heard, unnamed, available = [], [], {}
for node in walk(app):
    states = node.get_state_set()
    if not states.contains(Atspi.StateType.SHOWING):
        continue
    role, name = node.get_role_name(), (node.get_name() or "").strip()
    if role in CONTROLS:
        print(f"  {role}: {name or '(no name)'}")
        heard.append(name)
        available[name] = states.contains(Atspi.StateType.ENABLED) and states.contains(Atspi.StateType.SENSITIVE)
        if not name:
            unnamed.append(role)
missing = [e for e in options.expect if e not in heard]
if not heard or unnamed or missing:
    sys.exit(f"{len(heard)} controls; without a name: {unnamed}; not found: {missing}")
wrong = [n for n in options.ready if available.get(n) is not True] + [n for n in options.waiting if available.get(n) is not False]
if wrong:
    sys.exit(f"said to be available, or not, when it is the other way round: {wrong}")
