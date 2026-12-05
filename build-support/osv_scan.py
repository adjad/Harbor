#!/usr/bin/env python3
"""Check Harbor's Python dependencies against the OSV vulnerability database (https://osv.dev).

    python3 -I -B build-support/osv_scan.py --lock build-support/requirements-runtime.lock
    python3 -I -B build-support/osv_scan.py --bundle dist/candidate/Harbor.app

--lock reads the `name==version` pins of a hash lock. --bundle reads what a built Harbor.app
actually ships: the service runtime (backend/.venv) and the bundled oMLX engine (engine/sp), whose
packages come from the pinned oMLX release and are in no lock file.

The run fails (exit 1) on any advisory rated HIGH or CRITICAL that build-support/osv-allowlist.json
does not list with a reason and a review date that has not passed, and on any malicious-package
record (an OSV MAL-* id, or an advisory with a MAL-* alias), which the allowlist cannot excuse.
Lower ratings and advisories with no rating are printed and do not fail. Exit 2 means the
database could not be asked: the check never passes without an answer.

Stdlib only. It sends package names and versions, nothing else, to api.osv.dev through
/usr/bin/curl (the system trust store, as the build's other downloads). CI only; never at runtime.
"""
from __future__ import annotations

import argparse
from datetime import date
import json
import os
from pathlib import Path
import re
import subprocess
import sys

SUPPORT = Path(__file__).resolve().parent
sys.path.insert(0, str(SUPPORT))

import engine_licenses  # noqa: E402  (stdlib only; reads dist-info metadata)

ALLOWLIST = SUPPORT / "osv-allowlist.json"
API = "https://api.osv.dev/v1"
FAILING = ("HIGH", "CRITICAL")
# OSV's malicious-package records (https://github.com/ossf/malicious-packages). Never allowlisted:
# a package version reported as malware must not ship, whatever its rating.
MALICIOUS = "MALICIOUS"
_RANK = {"LOW": 1, "MODERATE": 2, "MEDIUM": 2, "HIGH": 3, "CRITICAL": 4}
_PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?==([^\s;\\]+)", re.MULTILINE)


class ScanError(RuntimeError):
    pass


def canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def lock_packages(path: Path) -> list[tuple[str, str]]:
    return [(canonical(name), version) for name, version in _PIN.findall(Path(path).read_text(encoding="utf-8"))]


def bundle_packages(bundle: Path) -> dict[str, list[tuple[str, str]]]:
    """{"service runtime": [...], "engine": [...]} for a built Harbor.app; the engine only when it ships one."""
    bundle = Path(bundle)
    found = {"service runtime": [(canonical(r["name"]), r["version"])
                                 for r in engine_licenses.site_packages(engine_licenses.runtime_site_packages(bundle))]}
    engine = bundle / engine_licenses.ENGINE_DIR / "sp"
    if engine.is_dir():
        found["engine"] = [(canonical(r["name"]), r["version"]) for r in engine_licenses.site_packages(engine)]
    if not any(found.values()):
        raise ScanError(f"No installed packages found in {bundle}")
    return found


def _post(url: str, body: dict | None = None) -> dict:
    command = ["/usr/bin/curl", "-q", "--fail", "--silent", "--show-error", "--proto", "=https",
               "--max-time", "120", "--retry", "3", "--retry-all-errors", url]
    data = None
    if body is not None:
        command[1:1] = ["--header", "Content-Type: application/json", "--data-binary", "@-"]
        data = json.dumps(body).encode()
    try:
        # A minimal environment; only a configured proxy is passed on.
        env = {"PATH": "/usr/bin:/bin", **{k: v for k, v in os.environ.items()
                                           if k.lower() in ("https_proxy", "no_proxy")}}
        result = subprocess.run(command, input=data, capture_output=True, timeout=600, env=env)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ScanError(f"Could not reach the OSV database ({type(exc).__name__})") from None
    if result.returncode:
        raise ScanError("OSV request failed: " + result.stderr.decode(errors="replace")[-300:])
    try:
        return json.loads(result.stdout)
    except ValueError:
        raise ScanError("OSV returned invalid JSON") from None


def query(packages: list[tuple[str, str]], post=_post) -> dict[tuple[str, str], list[str]]:
    """Advisory ids for each (name, version), from the batch endpoint, 500 at a time."""
    found: dict[tuple[str, str], list[str]] = {}
    unique = sorted(set(packages))
    for start in range(0, len(unique), 500):
        chunk = unique[start:start + 500]
        reply = post(f"{API}/querybatch", {"queries": [
            {"package": {"name": name, "ecosystem": "PyPI"}, "version": version} for name, version in chunk]})
        results = reply.get("results")
        if not isinstance(results, list) or len(results) != len(chunk):
            raise ScanError("OSV batch reply does not match the query")
        for package, result in zip(chunk, results):
            if (result or {}).get("next_page_token"):
                raise ScanError(f"OSV has more advisories for {package[0]} than one reply holds; check it by hand")
            ids = [v["id"] for v in (result or {}).get("vulns", []) if isinstance(v, dict) and v.get("id")]
            if ids:
                found[package] = ids
    return found


def _rating(record: dict) -> str | None:
    value = str((record.get("database_specific") or {}).get("severity") or "").upper()
    if value in _RANK:
        return value
    for affected in record.get("affected", []) or []:
        value = str((affected.get("database_specific") or {}).get("severity") or "").upper()
        if value in _RANK:
            return value
    return None


def severity(advisory_id: str, get=_post, cache: dict | None = None) -> str:
    """The advisory's rating, or that of a GHSA alias when it has none of its own. "UNRATED" if neither does.
    "MALICIOUS" for a malicious-package record: a MAL-* id, or an advisory that names one as an alias."""
    cache = {} if cache is None else cache

    def record(identifier):
        if identifier not in cache:
            cache[identifier] = get(f"{API}/vulns/{identifier}")
        return cache[identifier]

    if advisory_id.startswith("MAL-"):
        return MALICIOUS
    main = record(advisory_id)
    if any(str(alias).startswith("MAL-") for alias in main.get("aliases", []) or []):
        return MALICIOUS
    rating = _rating(main)
    if rating is None:
        for alias in main.get("aliases", []) or []:
            if alias.startswith("GHSA-"):
                try:
                    rating = _rating(record(alias))
                except ScanError:
                    continue
                if rating:
                    break
    return rating or "UNRATED"


def load_allowlist(path: Path = ALLOWLIST, today: date | None = None) -> dict[str, dict]:
    doc = json.loads(Path(path).read_text(encoding="utf-8"))
    if doc.get("schema") != 1 or not isinstance(doc.get("ignore"), dict):
        raise ScanError(f"{Path(path).name} is malformed")
    today = today or date.today()
    entries = {}
    for advisory, entry in doc["ignore"].items():
        if (not isinstance(entry, dict) or not isinstance(entry.get("reason"), str) or not entry["reason"].strip()
                or not isinstance(entry.get("packages"), list) or not entry["packages"]
                or not isinstance(entry.get("review_by"), str)):
            raise ScanError(f"Allowlist entry {advisory} needs packages, a reason and a review_by date")
        try:
            review_by = date.fromisoformat(entry["review_by"])
        except ValueError:
            raise ScanError(f"Allowlist entry {advisory} has an invalid review_by date") from None
        if review_by < today:
            raise ScanError(f"Allowlist entry {advisory} expired on {review_by}; review it again")
        entries[advisory] = dict(entry, packages={canonical(name) for name in entry["packages"]})
    return entries


def scan(groups: dict[str, list[tuple[str, str]]], allowlist: dict[str, dict], post=_post) -> tuple[list[str], list[str]]:
    """(failures, notes) as printable lines."""
    every = [package for packages in groups.values() for package in packages]
    hits = query(every, post=post)
    cache: dict = {}
    failures, notes = [], []
    for group, packages in groups.items():
        for name, version in sorted(set(packages)):
            for advisory in sorted(hits.get((name, version), [])):
                rating = severity(advisory, get=post, cache=cache)
                line = f"{group}: {name} {version}: {advisory} ({rating})"
                allowed = allowlist.get(advisory)
                if rating == MALICIOUS:
                    failures.append(line + ": reported as a malicious package; remove it")
                elif rating in FAILING and not (allowed and name in allowed["packages"]):
                    failures.append(line)
                elif rating in FAILING:
                    notes.append(line + f" allowed until {allowed['review_by']}: {allowed['reason']}")
                else:
                    notes.append(line)
    return failures, notes


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--lock", action="append", type=Path, default=[], help="a hash lock (name==version pins)")
    parser.add_argument("--bundle", action="append", type=Path, default=[], help="a built Harbor.app")
    args = parser.parse_args(argv)
    if not args.lock and not args.bundle:
        parser.error("give at least one --lock or --bundle")
    try:
        groups: dict[str, list[tuple[str, str]]] = {}
        for lock in args.lock:
            groups[str(lock)] = lock_packages(lock)
        for bundle in args.bundle:
            for group, packages in bundle_packages(bundle).items():
                groups[f"{bundle.name} {group}"] = packages
        failures, notes = scan(groups, load_allowlist())
    except (ScanError, engine_licenses.LicenseError, OSError, ValueError) as exc:
        print(f"OSV SCAN NOT COMPLETED: {exc}", file=sys.stderr)
        return 2
    total = sum(len(set(packages)) for packages in groups.values())
    for line in notes:
        print("note: " + line)
    for line in failures:
        print(("::error::" if os.environ.get("GITHUB_ACTIONS") == "true" else "FAIL: ") + line)
    print(f"Checked {total} package versions in {len(groups)} sets: "
          f"{len(failures)} malicious-package or HIGH or CRITICAL advisories not allowed, {len(notes)} other notes.")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
