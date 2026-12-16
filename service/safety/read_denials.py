"""Folders a sandboxed child process may never read, and how to write them as Seatbelt rules.

The document reader's child (service/documents.py) uses these. They began as the read-deny
list of Ideate's old coding harness; the list is kept as it was so the reader's profile does
not change. Seatbelt matches resolved paths, so every folder is written in both spellings
(shell_sandbox._spellings: as given and as resolved, e.g. /var and /private/var).
"""
from __future__ import annotations

from pathlib import Path

from service import hostplatform
from service.safety import shell_sandbox
from service.skills.sandbox import _q


def denied_read_roots() -> list[Path]:
    """Folders a sandboxed child may not read: Harbor's protected roots minus the app bundle
    (the child's own runtime runs from there), plus other keys and agents' config."""
    home = Path.home()
    bundle = shell_sandbox.app_bundle()
    roots = [root for root in shell_sandbox.protected_roots() if root != bundle]
    roots += [home / ".omlx", home / ".pi", home / ".config" / "opencode",
              home / ".local" / "share" / "opencode", home / ".ssh", home / ".aws", home / ".gnupg",
              home / ".netrc", home / ".docker", home / ".kube", home / ".config" / "gh",
              # Other credentials and agents' state a read-only `cat` would otherwise reach
              # with no prompt.
              home / ".git-credentials", home / ".config" / "git" / "credentials", home / ".npmrc",
              home / ".pypirc", home / ".zsh_history", home / ".bash_history", home / ".claude",
              home / ".claude.json", home / ".codex", home / ".cursor", home / ".gemini"]
    # The person's own data stores (the folders Harbor's readers use, plus their neighbours).
    # Harbor holds Full Disk Access and a child inherits it, so these are denied by name.
    lib = home / "Library"
    roots += [lib / name for name in ("Mail", "Messages", "Safari", "Group Containers", "Containers",
                                      "Cookies", "Preferences", "Calendars", "Reminders", "Notes",
                                      "Keychains", "Suggestions", "HomeKit", "Accounts")]
    roots += [lib / "Application Support" / name for name in ("AddressBook", "Google", "Firefox",
                                                              "com.apple.sharedfilelist", "Claude")]
    if hostplatform.IS_LINUX:
        # The Linux places for the same things: every key and sign-in the policy names, Harbor's
        # own folders, and the sockets in the runtime folder.
        from service.safety.policy import _credential_roots
        roots += _credential_roots()
    return list(dict.fromkeys(roots))


def subpaths(paths) -> list[str]:
    out = []
    for path in paths:
        for spelled in shell_sandbox._spellings(Path(path)):
            out.append(f'(subpath "{_q(spelled)}")')
    return list(dict.fromkeys(out))
