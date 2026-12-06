#!/usr/bin/env python3
"""Check a pull request for leaked credentials and an unconfigured git identity.

    python3 -I -B build-support/hygiene_scan.py --base <base sha> --head <head sha>

Two checks over the commits in base..head, which CI runs on every pull request:

- Every author and committer email must be one a person chose: an address with no domain, or one
  on a machine-local domain (.local, .lan, .home, .internal, ...), is what git makes up from the
  account and host name when no identity is set, and it would publish both.
- No line the pull request adds may hold a credential: Google OAuth client secrets and client ids,
  Google API keys, OpenRouter, Anthropic, GitHub, AWS and Slack tokens, or a private key block.
  Matches are reported by rule, file and line only; the matched text is never printed.

A line that adds an absolute home folder path (/Users/<name>/...) is reported as a warning and
does not fail. A test fixture that must hold a fake credential is listed in ALLOWED_FILES, or the
line carries the marker `hygiene-scan: allow`.

Stdlib and git only; no network. Exit 1 on a finding, 2 when the scan cannot be completed (git
cannot answer, or its diff is not in the shape the scan reads).
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys

RULES = (
    ("Google OAuth client secret", re.compile(r"GOCSPX-[A-Za-z0-9_-]{20,}")),
    ("Google OAuth client id", re.compile(r"\b\d{6,}-[a-z0-9]{32}\.apps\.googleusercontent\.com\b")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("OpenRouter key", re.compile(r"\bsk-or-v1-[0-9a-f]{32,}")),
    ("Anthropic key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}")),
    ("GitHub token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{40,})")),
    ("AWS access key id", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("Slack token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("Private key", re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----")),
)
# Fake credentials the redaction tests need, checked by hand when they were added.
ALLOWED_FILES = frozenset({
    "tests/DiagnosticReportChecks.swift",
    "tests/browser_dom/live-private-filter.test.cjs",
    "test_fixtures/browser_pages/live/private-fields.json",
})
ALLOW_MARKER = "hygiene-scan: allow"
HOME_PATH = re.compile(r"/Users/(?!Shared/|you/|your-name/|name/|example/|someone/|username/|USER/|<|\$|\{)"
                       r"[A-Za-z][A-Za-z0-9._-]*/")
LOCAL_DOMAINS = (".local", ".localdomain", ".lan", ".home", ".home.arpa", ".internal", ".localhost", ".(none)")
_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


class GitError(RuntimeError):
    pass


def _git(*args: str, config: tuple[str, ...] = ()) -> str:
    """git's output, every byte kept: bytes that are not UTF-8 become lone surrogates.

    Read as bytes, not text: text mode would also turn a lone carriage return into a line break."""
    options = [part for setting in config for part in ("-c", setting)]
    try:
        result = subprocess.run(["git", *options, *args], capture_output=True, timeout=300,
                                env=dict(os.environ, GIT_CONFIG_NOSYSTEM="1", LC_ALL="C"))
    except (OSError, subprocess.SubprocessError) as exc:
        raise GitError(f"git {args[0]} failed ({type(exc).__name__})") from None
    if result.returncode:
        stderr = result.stderr.decode("utf-8", "backslashreplace").strip()
        raise GitError(f"git {args[0]} failed: {stderr[-300:]}")
    return result.stdout.decode("utf-8", "surrogateescape")


def identity_problem(email: str) -> str | None:
    """Why this commit email must not be published, or None."""
    email = email.strip().lower()
    if "@" not in email:
        return "has no domain"
    domain = email.rsplit("@", 1)[1]
    if "." not in domain:
        return "uses a bare host name as its domain"
    if domain.endswith(LOCAL_DOMAINS):
        return "uses a machine-local domain"
    return None


def commit_findings(base: str, head: str, log=None) -> list[str]:
    log = _git("log", "--format=%H%x00%ae%x00%ce", f"{base}..{head}") if log is None else log
    findings = []
    for row in log.split("\n"):
        if not row.strip():
            continue
        sha, author, committer = (row.split("\0") + ["", ""])[:3]
        for role, email in (("author", author), ("committer", committer)):
            problem = identity_problem(email)
            if problem:
                # The address itself is what must not spread, so only the commit is named.
                findings.append(f"commit {sha[:12]}: the {role} email {problem}; set user.email "
                                "(for example your GitHub noreply address) and rewrite the commit")
    return findings


_C_ESCAPES = {"a": 7, "b": 8, "t": 9, "n": 10, "v": 11, "f": 12, "r": 13, '"': 34, "\\": 92}


def diff_path(target: str) -> str:
    """A ---/+++ file name as git wrote it, decoded.

    git C-quotes a name with a quote, backslash or control character (and, without
    core.quotePath=false, any non-ASCII byte): "b/caf\\303\\251.md". It ends a plain name
    that holds a space with a tab, quoted or not, so the tab goes first."""
    if target.endswith("\t"):      # a name's own tab is always written quoted, as \t
        target = target[:-1]
    if not (len(target) >= 2 and target.startswith('"') and target.endswith('"')):
        return target
    body, out, index = target[1:-1], bytearray(), 0
    while index < len(body):
        char = body[index]
        if char != "\\":
            out += char.encode("utf-8", "surrogateescape")
            index += 1
            continue
        escape = body[index + 1:index + 2]
        if escape in _C_ESCAPES:
            out.append(_C_ESCAPES[escape])
            index += 2
        elif len(body[index + 1:index + 4]) == 3 and all(c in "01234567" for c in body[index + 1:index + 4]):
            out.append(int(body[index + 1:index + 4], 8) & 0xFF)
            index += 4
        else:                       # not a form git writes; keep the text as it is
            out += b"\\"
            index += 1
    return out.decode("utf-8", "surrogateescape")


class DiffError(ValueError):
    """The diff is not in the shape git writes, so some added line could go unscanned."""


_HEADER_LINES = ("index ", "old mode ", "new mode ", "deleted file mode ", "new file mode ",
                 "similarity index ", "dissimilarity index ", "rename from ", "rename to ",
                 "copy from ", "copy to ")


def printable(path: str) -> str:
    """A file name safe to print: undecodable bytes and control characters shown as escapes."""
    text = path.encode("utf-8", "surrogateescape").decode("utf-8", "backslashreplace")
    return "".join(c if c.isprintable() else c.encode("unicode_escape").decode("ascii") for c in text)


def diff_findings(diff: str) -> tuple[list[tuple[str, int, str]], list[tuple[str, int, str]]]:
    """(failures, warnings) as (path, line, rule) for the added lines of a git diff --unified=0.

    Read by structure, not by prefix: file names come only from the header block after a
    "diff --git" line, and inside a hunk the old and new line counts from its "@@" header say
    which lines are content, so an added line that reads "++ b/..." is content, not a header.
    Lines end at "\n" only, as git counts them. Anything else raises DiffError."""
    failures, warnings = [], []
    path, line, old_left, new_left = None, 0, 0, 0
    state = "start"                 # start | header | hunk (counts left) | between (hunk used up)
    lines = diff.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    for number, raw in enumerate(lines, 1):
        if state == "hunk":
            tag, text = raw[:1], raw[1:]
            if tag == "\\":            # "\ No newline at end of file"
                continue
            if tag == "+" and new_left:
                new_left -= 1
                if path not in ALLOWED_FILES and ALLOW_MARKER not in text:
                    for rule, pattern in RULES:
                        if pattern.search(text):
                            failures.append((path, line, rule))
                    if HOME_PATH.search(text):
                        warnings.append((path, line, "absolute home folder path"))
                line += 1
            elif tag == "-" and old_left:
                old_left -= 1
            elif tag == " " and old_left and new_left:
                old_left, new_left, line = old_left - 1, new_left - 1, line + 1
            else:
                raise DiffError(f"diff line {number} does not fit its hunk")
            if not (old_left or new_left):
                state = "between"
            continue
        bare = raw[:-1] if raw.endswith("\r") else raw
        if bare.startswith("diff --git "):
            state, path, seen_target = "header", None, False
            continue
        if state == "start":
            raise DiffError(f"diff line {number} comes before any file")
        if state == "between" and bare.startswith("\\ "):     # "\ No newline" after a hunk's last line
            continue
        hunk = _HUNK.match(bare)
        if hunk:
            if not seen_target and state == "header":
                raise DiffError(f"diff line {number}: a hunk with no file name")
            line = int(hunk.group(3))
            old_left = 1 if hunk.group(2) is None else int(hunk.group(2))
            new_left = 1 if hunk.group(4) is None else int(hunk.group(4))
            if new_left and path is None:
                raise DiffError(f"diff line {number}: added lines with no file name")
            state = "hunk" if old_left or new_left else "between"
            continue
        if state != "header":
            raise DiffError(f"diff line {number} is outside any hunk")
        if bare.startswith("+++ "):
            target = diff_path(bare[4:])
            if target == "/dev/null":
                path = None
            elif target.startswith("b/"):
                path = target[2:]
            else:
                raise DiffError(f"diff line {number}: a file name without the b/ prefix")
            seen_target = True
        elif bare.startswith("--- ") or bare.startswith(_HEADER_LINES):
            continue
        elif bare.startswith("Binary files ") or bare == "GIT binary patch":
            raise DiffError(f"diff line {number}: a file shown as binary was not scanned")
        else:
            raise DiffError(f"diff line {number} is not a diff header")
    if state == "hunk":
        raise DiffError("the diff ends inside a hunk")
    return failures, warnings


def _property(path: str) -> str:
    """A file name escaped for a GitHub Actions workflow command property."""
    name = printable(path)
    for char, code in (("%", "%25"), ("\r", "%0D"), ("\n", "%0A"), (":", "%3A"), (",", "%2C")):
        name = name.replace(char, code)
    return name


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--base", required=True, help="the pull request's base commit")
    parser.add_argument("--head", required=True, help="the pull request's head commit")
    args = parser.parse_args(argv)
    try:
        merge_base = _git("merge-base", args.base, args.head).strip()
        identities = commit_findings(merge_base, args.head)
        # quotePath=false keeps non-ASCII names readable; diff_path decodes the names git still quotes.
        # --submodule=short, --inter-hunk-context=0 and suppressBlankEmpty=false undo user settings that
        # change the diff's shape (a "log" submodule section, merged hunks, blank context without its space).
        # --text scans files git would call binary (a NUL byte, a "binary" attribute) like any other.
        diff = _git("diff", "--no-color", "--no-ext-diff", "--no-textconv", "--text", "--unified=0",
                    "--no-renames", "--no-relative", "--src-prefix=a/", "--dst-prefix=b/",
                    "--submodule=short", "--inter-hunk-context=0",
                    f"{merge_base}..{args.head}", config=("core.quotePath=false", "diff.suppressBlankEmpty=false"))
        failures, warnings = diff_findings(diff)
    except (GitError, DiffError) as exc:
        print(f"HYGIENE SCAN NOT COMPLETED: {exc}", file=sys.stderr)
        return 2
    actions = os.environ.get("GITHUB_ACTIONS") == "true"
    for path, line, rule in warnings:
        print(f"::warning file={_property(path)},line={line}::{rule}" if actions
              else f"warning: {printable(path)}:{line}: {rule}")
    for path, line, rule in failures:
        print(f"::error file={_property(path)},line={line}::Possible {rule}; remove it and revoke it if it is real"
              if actions else f"FAIL: {printable(path)}:{line}: possible {rule}")
    for finding in identities:
        print(("::error::" if actions else "FAIL: ") + finding)
    print(f"{len(failures)} possible credentials, {len(identities)} unusable commit identities, "
          f"{len(warnings)} warnings.")
    return 1 if failures or identities else 0


if __name__ == "__main__":
    raise SystemExit(main())
