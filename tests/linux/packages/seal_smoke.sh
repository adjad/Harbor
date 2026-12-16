#!/bin/bash
# Does the sandbox seal its hand-offs on the packaged Python, and does a form of it work here?
# Issue 165: the bundled python-build-standalone had no fcntl seal constants. Written by the
# security part; run in the smoke job on the unpacked archive.
#   bash seal_smoke.sh <unpacked archive>    exit 0 sealed and a form works, 1 otherwise

L="$1/lib/harbor"; H=$(mktemp -d); HOME="$H" "$L/python/bin/python3" -I -c '
import os, sys
sys.path[:0] = sys.argv[1:3]
from service.linux import sandbox as s
f = s.private_file("harbor-smoke", b"x")
if not s._seal(f.fileno()):
    sys.exit("FAIL: a hand-off is not sealed")
try:
    os.write(f.fileno(), b"y")
    sys.exit("FAIL: a sealed hand-off took a write")
except PermissionError:
    pass
form = s.check()
print("sealed; sandbox:", form or "none (" + s.why_not() + ")")
sys.exit(0 if form else 1)' "$L/backend" "$L/site-packages"; status=$?; rm -rf "$H"; exit $status
