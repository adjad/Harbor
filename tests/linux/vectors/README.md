# Linux logic vectors

What the Mac app's own Swift logic answered, one case per line. `scripts/export_linux_vectors.sh`
writes these files from the Swift checks; `tests/test_linux_*.py` hold the ports in
`linux/harbor_shell/logic` to them. Never edit them by hand.

`clock_regions.json` is macOS's own data (which regions read a 24-hour clock), so a Mac check on another
macOS version only says that it differs. Every other file must match exactly.
