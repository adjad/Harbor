"""One plain delete of an absolute path: the look-alike and system-disk checks.

Moved verbatim from service/safety/policy.py in 5C.2 (no behaviour change); policy.py re-exports every name here.
"""
from __future__ import annotations

import os
import re
from service.safety.policy_linux import (
    _LINUX_HOME_NAMES,
    _NR_HOME_NAMES,
    _NR_TOP_NAMES,
    _nr_home,
)
from service.safety.policy_rules import (
    _on_linux,
)


# --- one plain delete of an absolute path --------------------------------------
# Owner decision (2026-11-10, after the never-run check): a recursive delete of
# an absolute path inside an ordinary folder gets a card instead of a refusal.
#
# Three attempts to exempt such a delete from inside the parser were beaten by
# pairing a harmless visible rm with a hidden one (a variable, an alias, a
# quoted string, a launcher). So nothing is exempted from inside: the WHOLE
# command has to be `rm`, its -r/-R/-f flags (one of them recursive), and paths written with plain
# characters only, single spaces between them and nothing else. No variable,
# wildcard, chain, redirect, wrapper, newline or `--`, and no quoting beyond
# the one form described below; that text has
# one reading in any shell. Anything else keeps the refusal it had.
#
# Each path, and what it resolves to on disk (a link is judged as its target),
# must sit under home below the main folders (the rule a relative delete has),
# or under one of _PLAIN_ORDINARY, or two folders down on another disk. The call still gets the destructive-delete
# card in every mode; no grant covers it.
#
# A path may also have spaces (rc2 fix): written inside one pair of single or
# double quotes that covers the whole path, or with backslash-space outside
# quotes (`~/Library/Application\ Support/App/Cache`). Its own tokenizer
# (_plain_delete_words) accepts nothing else: inside quotes only the plain
# characters, `/` and space; no other escape; no quote that starts or ends
# inside a word; nothing the shell would expand. The decoded path takes the
# same checks, and run_shell runs exactly the decoded words, without a shell.
_PLAIN_FLAG = re.compile(r"-[rRf]{1,3}")

_PLAIN_CHAR = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._+@-")

_PLAIN_QUOTED = re.compile(r"/[A-Za-z0-9._+@/ -]*")

# (folder, how many names below it a deleted path needs at least)
_PLAIN_ORDINARY = (("/tmp", 1), ("/private/tmp", 1), ("/var/folders", 4),
                   ("/private/var/folders", 4), ("/users/shared", 1),
                   ("/usr/local", 2), ("/opt", 3))

# Never carded wherever they sit: Time Machine's backups.
_PLAIN_NEVER_NAMES = frozenset({"backups.backupdb", ".timemachine", ".mobilebackups"})

# macOS's own helper volumes, when they are mounted under /Volumes.
_PLAIN_SYSTEM_DISKS = frozenset({"recovery", "preboot", "vm", "update", "xarts", "hardware",
                                 "isccache"})

_PLAIN_MAX_PATHS = 16


_PLAIN_KNOWN_NAMES = (_NR_HOME_NAMES | _NR_TOP_NAMES | _PLAIN_NEVER_NAMES | _PLAIN_SYSTEM_DISKS
                      | {"keychains", "launchagents", "launchdaemons", "volumes", "users", "shared",
                         "folders", "local", "opt", "tmp", "var"})


def _plain_look_alike(part: str) -> bool:
    """A decoded path name with a space at either end, or one that is a known
    folder's name once spaces are dropped (`Docu ments`, `Library `): refused,
    so a card never shows a name that only looks like another."""
    if part != part.strip():
        return True
    squashed = re.sub(r"\s+", "", part).casefold()
    return squashed != part.casefold() and (
        squashed in _PLAIN_KNOWN_NAMES or (_on_linux() and squashed in _LINUX_HOME_NAMES) or squashed == _nr_home().rsplit("/", 1)[-1].casefold())


def _plain_delete_words(cmd: str) -> tuple[list[str], list[str]] | None:
    """(flags, paths as written once quoting is removed) for `rm`, its flags
    and plain absolute paths separated by single spaces, else None."""
    s = cmd.strip(" ")
    if not s.startswith("rm "):
        return None
    words: list[tuple[str, bool]] = []          # (decoded word, was quoted)
    i, n = 3, len(s)
    while True:
        if i >= n or s[i] == " ":
            return None                         # two spaces, or nothing after one
        if s[i] in "'\"":
            end = s.find(s[i], i + 1)
            if end < 0 or not _PLAIN_QUOTED.fullmatch(s[i + 1:end]):
                return None
            words.append((s[i + 1:end], True))
            i = end + 1
            if i < n and s[i] != " ":
                return None                     # no quote glued to more text
        else:
            out = []
            while i < n and s[i] != " ":
                c = s[i]
                if c == "\\":
                    if s[i + 1:i + 2] != " ":
                        return None             # the only escape is backslash-space
                    out.append(" ")
                    i += 2
                    continue
                if not (c in _PLAIN_CHAR or c == "/" or (c == "~" and not out)):
                    return None
                out.append(c)
                i += 1
            words.append(("".join(out), False))
        if i >= n:
            break
        i += 1                                  # the one space between words
    flags, paths = [], []
    for word, quoted in words:
        if not quoted and not paths and _PLAIN_FLAG.fullmatch(word):
            flags.append(word)
            continue
        if not (word.startswith("/") or (not quoted and word.startswith("~/"))):
            return None
        if "//" in word or "~" in word[1:]:
            return None
        paths.append(word)
    if not flags or not paths or not any("r" in f.lower() for f in flags):
        return None                             # a delete that is not recursive never needed this
    return flags, paths


def _plain_delete_card(targets: tuple[tuple[str, str], ...]) -> str:
    """The card reason for a plain delete: every path, as the shell reads it.

    A path that is itself a link is named as one: rm removes only the link.
    One reached through a link the person made shows where it really is. The
    Mac's own spellings (/tmp is /private/tmp, /var is /private/var, home
    under another name) are not called links."""
    home = _nr_home()
    shown = []
    for full, real in targets:
        name = "~" + full[len(home):] if full.startswith(home + "/") else full
        if os.path.islink(full):
            shown.append(f"“{name}” (a link to “{real}”: this removes the link, not what it "
                         "points to)")
        elif real.rstrip("/") not in (full.rstrip("/"), _plain_system_spelling(full)):
            shown.append(f"“{name}” (reached through a link: it is really “{real}”) and "
                         "everything inside")
        else:
            shown.append(f"“{name}” and everything inside")
    return ("⚠ This permanently deletes " + ", ".join(shown) + ". It cannot be undone and does "
            "NOT go to the Trash. Check the paths before allowing it.")


def _plain_system_spelling(full: str) -> str:
    """`full` with only home, or its top folder (/tmp, /var, /etc), resolved:
    what realpath gives when no folder the person made is a link."""
    home = _nr_home()
    try:
        if full == home or full.startswith(home + "/"):
            return os.path.realpath(home).rstrip("/") + full[len(home):]
        top = "/" + full.split("/")[1]
        return os.path.realpath(top).rstrip("/") + full[len(top):]
    except (OSError, ValueError, RuntimeError):
        return full


UNKNOWN_OUTPUT_CARD = ("⚠ This hands a shell a program that includes another command's output, "
                       "so Harbor cannot see exactly what it will run. Check the command before "
                       "allowing it.")
