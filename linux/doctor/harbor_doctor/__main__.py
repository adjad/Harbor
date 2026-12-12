"""harbor doctor [--brief | --json | --missing-command]"""
from __future__ import annotations

import argparse
import json
import os
import sys
import textwrap

from harbor_shell import paths

from . import LIMITED, MISSING, OK, checks, distro

EXIT_FINE, EXIT_CANNOT_RUN = 0, 1


def _marks(stream) -> dict[str, str]:
    if "utf" in (getattr(stream, "encoding", "") or "").lower():
        return {OK: "✓", LIMITED: "–", MISSING: "✗"}
    return {OK: "ok", LIMITED: "--", MISSING: "no"}


def _print_rows(rows, marks, width) -> None:
    label = min(max((len(row.name) for row in rows), default=0), 24)
    group = None
    for row in rows:
        if row.group != group:
            group = row.group
            print(f"\n{group}")
        lead = f"  {marks[row.state]} {row.name:<{label}}  "
        print(textwrap.fill(row.text, width, initial_indent=lead, subsequent_indent=" " * len(lead),
                            break_long_words=False, break_on_hyphens=False))


def main(argv: list[str] | None = None, environ=os.environ) -> int:
    parser = argparse.ArgumentParser(prog="harbor doctor",
                                     description="Show what works on this computer and what would add the rest.")
    how = parser.add_mutually_exclusive_group()
    how.add_argument("--brief", action="store_true", help="only what is missing or limited")
    how.add_argument("--json", action="store_true", help="for a program to read")
    how.add_argument("--missing-command", action="store_true",
                     help="print only the command that installs what is missing")
    args = parser.parse_args(argv)
    try:
        layout = paths.layout(environ)
    except paths.PathError as error:
        print(f"harbor doctor: {checks.without_home(str(error), environ)}", file=sys.stderr)
        return EXIT_CANNOT_RUN
    here = distro.detect()
    rows = checks.everything(layout, environ)
    lacking = [row for row in rows if row.state != OK]
    wants = [want for row in lacking for want in row.wants]
    command = here.command(wants)
    code = EXIT_CANNOT_RUN if any(row.needed and row.state == MISSING for row in rows) else EXIT_FINE

    if args.missing_command:
        if command:
            print(command)
        return code
    info = checks.build_info(layout)
    if args.json:
        print(json.dumps({"version": info.get("version"), "commit": info.get("commit"),
                          "distribution": here.name, "family": here.family,
                          "desktop": environ.get("XDG_CURRENT_DESKTOP"),
                          "session": environ.get("XDG_SESSION_TYPE"), "python": checks.python_note(environ),
                          "rows": [row.__dict__ for row in rows], "command": command}, indent=1))
        return code

    marks, width = _marks(sys.stdout), min(max(os.get_terminal_size().columns if sys.stdout.isatty() else 100, 60), 100)
    if args.brief:
        if not lacking:
            print("This computer has everything Harbor uses.")
            return code
        print("Harbor is ready. Some parts are limited here:" if code == EXIT_FINE
              else "Harbor cannot run yet:")
        _print_rows(lacking, marks, width)
    else:
        print(f"Harbor {info.get('version', '(unknown version)')} on {here.name}")
        _print_rows(rows, marks, width)
    if command:
        print(f"\nTo add what is missing, run:\n  {command}")
    elif wants and here.family is None:
        print(f"\nInstall these with your package manager: {', '.join(dict.fromkeys(distro.PLAIN.get(want, want) for want in wants))}")
    return code


if __name__ == "__main__":
    # Doctor only looks, but it loads each part of the service. As in `harbor` itself, nothing
    # such a part might write is open to the group, which Ubuntu's umask 002 would allow.
    os.umask(0o077)
    sys.exit(main())
