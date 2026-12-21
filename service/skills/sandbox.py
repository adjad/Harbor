"""Kernel-enforced filesystem containment for generated / installed skill tools.

Skill tools were only ever contained on paper. `_make_runner` checks that the
SCRIPT FILE lives inside its own skill folder — but once that script starts it
is an ordinary child process of a non-App-Sandboxed app, so it inherits the
user's full filesystem rights. A generated tool asked to "tidy my Downloads"
could just as easily read ~/.ssh or empty ~/Documents, and the only thing
standing between the user and that was reading the code on the confirmation
card. That is a review step, not a boundary.

macOS's `sandbox-exec` gives a real one: the kernel refuses the syscall, so it
holds regardless of what the generated code actually does — including `../..`
traversal, `os.remove`, and subprocesses it spawns itself.

The profile is deny-by-default for WRITES with an explicit allowlist, and
denies READS across the user's home except for the scopes the tool declared.
Everything else (interpreter startup, dyld cache, /usr, /System) stays allowed,
because locking those down stops Python from booting at all — verified: a
`(deny default)` profile kills the interpreter with SIGABRT before it runs a
line, which reads as "the tool is broken" rather than "the tool was contained".

`sandbox-exec` is formally deprecated by Apple but is still present and
functional on macOS 27, and is the same mechanism Chrome and others rely on.
If a future OS removes it, `available()` returns False and skill tools fall
back to running unsandboxed — the confirmation card says so explicitly rather
than implying a containment that isn't there.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

SANDBOX_EXEC = "/usr/bin/sandbox-exec"

# Always writable: these device nodes, for ordinary stdio. Scratch space is the
# tool's own folder under SCRATCH_ROOT (TMPDIR points there), not the skill's
# folder (which holds the SKILL.md and script the person approved) and not the
# shared /private/var/folders.
_ALWAYS_WRITE = [
    '(literal "/dev/null")', '(literal "/dev/stdout")', '(literal "/dev/stderr")',
    '(literal "/dev/dtracehelper")',
]

# Apple Events a BUNDLED skill tool may send, by the name a skill declares in a
# tool's `apple_events:` list, to the bundle id the kernel filters on. A closed
# set on purpose: a skill cannot name Terminal, Finder, Mail or any other app,
# and a user-installed or generated skill cannot use the key at all (see
# tools.register_skill_tools). Only the mac-controls skill declares any.
APPLE_EVENT_TARGETS = {
    "system events": "com.apple.systemevents",
    "music": "com.apple.Music",
    "spotify": "com.spotify.client",
}


def apple_event_destinations(names) -> list[str]:
    """Bundle ids for the declared target names; an unknown name is dropped, so a
    typo or an attempt to name another app grants nothing."""
    out = []
    for name in names or ():
        bundle = APPLE_EVENT_TARGETS.get(str(name).strip().lower())
        if bundle and bundle not in out:
            out.append(bundle)
    return out


# No handing work to a process outside the box (pentest #3): Launch Services
# (`open`, which can start an app or a .command file), Apple Events (osascript),
# the pasteboard, privacy grants and the secrets broker, and no new launchd jobs.
# The document reader child uses the same denies (service/documents.py).
def _mach_deny(apple_events: bool) -> list[str]:
    # Sending an Apple Event needs the Apple Events service and the privacy
    # service that checks the Automation grant. Both are opened ONLY for a tool
    # that declares destinations; the destination filter below is what limits
    # where the events may go.
    events = "" if apple_events else ' (global-name "com.apple.coreservices.appleevents")'
    tccd = "" if apple_events else ' (global-name "com.apple.tccd")'
    return [
        '(deny mach-lookup (global-name "com.apple.coreservices.launchservicesd")'
        f'{events} (global-name "com.apple.pasteboard.1")'
        ' (global-name-prefix "com.apple.lsd."))',
        '(deny mach-lookup (global-name "com.apple.SecurityServer") (global-name "com.apple.nsurlsessiond")'
        f'{tccd} (global-name-prefix "com.apple.securityd")'
        ' (global-name-prefix "com.apple.windowserver") (global-name-prefix "com.apple.screencapture"))',
        "(deny job-creation)",
        # An allow-default profile must also refuse these outright: sending an Apple
        # Event and asking Launch Services to open something do not need the
        # mach-lookups above once a port is known (checked: osascript still reached
        # System Events without them).
        "(deny appleevent-send)",
        "(deny lsopen)",
    ]


_MACH_DENY = _mach_deny(False)


def scratch_dir(skill_dir: Path) -> Path:
    """The one folder a skill tool may write without a declared scope."""
    from service.paths import MOE_DIR
    return MOE_DIR / "skill-scratch" / Path(skill_dir).name

# Where personal data actually lives. Reads are denied across these roots and
# re-allowed only for declared scopes.
#
# This is a deny-list rather than the stricter deny-everything-then-allow, for
# an empirical reason: a global `(deny file-read*)` — even `file-read-data`
# alone, with /usr, /System, /Library, /opt and the dyld cache explicitly
# allowed back — kills the interpreter with SIGABRT before it executes a line.
# The user sees "the tool is broken", not "the tool was contained". These four
# roots cover every location user data realistically sits in (all home folders,
# mounted external and network volumes, the shared temp dirs, root's home);
# what stays readable is OS and application code, which holds nothing personal.
_READ_DENY_ROOTS = [
    "/Users", "/Volumes", "/private/tmp", "/private/var/tmp", "/private/var/root",
    # Every app's per-user temp and cache folders; a tool's own temp is its scratch.
    "/private/var/folders",
]

# Read-denied even when a broader scope is granted. A tool given ~/Documents
# has no business in the user's keys or Harbor's own credential/session stores,
# and these are the paths where a mistake is unrecoverable rather than annoying.
_NEVER_READ = [
    "~/.ssh", "~/.aws", "~/.gnupg", "~/.netrc", "~/.config/gh", "~/.config/gcloud",
    "~/.kube", "~/Library/Keychains",
    "~/.moe/sessions.db", "~/.moe/sessions.db-wal", "~/.moe/sessions.db-shm", "~/.moe/sessions.db-journal",
    "~/.moe/facts.db", "~/.moe/facts.db-wal", "~/.moe/facts.db-shm", "~/.moe/facts.db-journal",
    "~/.moe/assistant.db", "~/.moe/assistant.db-wal", "~/.moe/assistant.db-shm", "~/.moe/assistant.db-journal",
    # the consolidated stores (service/storage/consolidate.py) and the older files' archive
    # (and a store's recovery backup, a full copy: service/assistant/recovery.py)
    *(f"~/.moe/{name}{backup}{sidecar}"
      for name in ("harbor_core.db", "harbor_memory.db", "harbor_cache.db", "assistant.db")
      for backup in ("", ".recovery-backup") for sidecar in ("", "-wal", "-shm", "-journal")),
    "~/.moe/.migrated-legacy",
    *(f"~/.moe/{name}" for name in (".migrated-legacy-erase-pending", ".migrated-legacy-erase-pending.tmp", ".migrated-legacy-erase-pending.lock")),
    "~/.moe/gmail.json", "~/.moe/mcp.json", "~/.moe/google_workspace", "~/.moe/grants.json",
    "~/.moe/access_mode.json", "~/.moe/act_for_me.json", "~/.moe/act_for_me_asked.json",
    "~/.moe/phone_gateway",
    "~/.moe/mail_memory", "~/.moe/cache", "~/.moe/attention",
    "~/.moe/daily-workspace", "~/.moe/use-log", "~/.moe/audit.jsonl",
]
# The same Harbor files under HARBOR_HOME, when it points somewhere else.
_NEVER_READ_HARBOR = [
    "sessions.db", "sessions.db-wal", "sessions.db-shm", "sessions.db-journal",
    "facts.db", "facts.db-wal", "facts.db-shm", "facts.db-journal",
    "assistant.db", "assistant.db-wal", "assistant.db-shm", "assistant.db-journal",
    *(f"{name}{backup}{sidecar}"
      for name in ("harbor_core.db", "harbor_memory.db", "harbor_cache.db", "assistant.db")
      for backup in ("", ".recovery-backup") for sidecar in ("", "-wal", "-shm", "-journal")),
    ".migrated-legacy",
    *(".migrated-legacy-erase-pending", ".migrated-legacy-erase-pending.tmp", ".migrated-legacy-erase-pending.lock"),
    "gmail.json", "mcp.json", "google_workspace", "grants.json", "access_mode.json",
    "act_for_me.json", "act_for_me_asked.json",
    # the phone gateway's link key and paired-device secrets (pentest #20)
    "phone_gateway",
    "mail_memory", "cache", "attention", "daily-workspace", "use-log", "audit.jsonl",
]

# Network: by default a skill tool without declared `network: true` capability
# gets NO outbound IP network access at all (blocking IPv4, IPv6, and
# IPv4-mapped IPv6 LAN bypasses like `::ffff:<lan-ip>:<port>`). Even when
# `network: true` is declared, loopback (`localhost:*`) and Harbor/engine ports
# (`*:<port>`) remain unconditionally denied across all address families.
_NETWORK_DENY = ['(deny network-outbound (remote ip "localhost:*"))']
_NETWORK_DENY_ALL = ['(deny network-outbound (remote ip "*:*"))']


_probe_cache: dict[str, str] = {}


def _probe() -> str:
    """'ready', 'missing', 'nested' (this process is already inside a sandbox, so
    a second one cannot be applied) or 'broken'. By absolute path, so a PATH
    without /usr/bin changes nothing; cached for the process."""
    if "state" in _probe_cache:
        return _probe_cache["state"]
    if not (os.path.isfile(SANDBOX_EXEC) and os.access(SANDBOX_EXEC, os.X_OK)):
        state = "missing"
    else:
        try:
            done = subprocess.run([SANDBOX_EXEC, "-p", "(version 1)(allow default)", "/usr/bin/true"],
                                  capture_output=True, text=True, timeout=10)
            err = done.stderr or ""
            if done.returncode == 0:
                state = "ready"
            elif "Operation not permitted" in err or "already sandboxed" in err:
                state = "nested"
            else:
                state = "broken"
        except (OSError, subprocess.SubprocessError):
            state = "broken"
    _probe_cache["state"] = state
    return state


def available() -> bool:
    from service import hostplatform
    if hostplatform.IS_LINUX:
        from service.linux import sandbox as linux_sandbox
        return linux_sandbox.works()
    return _probe() == "ready"


def refusal() -> str:
    """Why a skill tool must not run unsandboxed, or "" when it may. Where the
    sandbox binary is simply absent (a future OS) or this process is already
    inside a sandbox, running without a second one is the documented fallback;
    where the binary exists but does not work, running anyway would silently drop
    the containment the confirmation card promises."""
    from service import hostplatform
    if hostplatform.IS_LINUX:
        from service.linux import sandbox as linux_sandbox
        return "" if linux_sandbox.works() else linux_sandbox.NOT_HERE
    state = _probe()
    if state == "broken":
        return "the sandbox that contains skill tools exists on this Mac but could not be started"
    if state == "nested":
        # Harbor is itself inside a sandbox, so a second one cannot be applied.
        # Running the tool anyway would drop the containment the card promises.
        return "skill tools can't be contained here (Harbor is already running inside a sandbox)"
    return ""


def _q(path: Path) -> str:
    """A path as a sandbox-profile string literal."""
    return str(path).replace("\\", "\\\\").replace('"', '\\"')


def build_profile(skill_dir: Path, read_scopes: list[Path],
                  write_scopes: list[Path], apple_events: list[str] | None = None,
                  *, network: bool = False) -> str:
    """A sandbox profile allowing reads/writes only within the given scopes.

    The skill's own folder is readable but never writable: it holds the
    SKILL.md (with the tool's scopes) and the script the person approved, so a
    tool may not widen its own scopes or rewrite itself (pentest #2). Its
    writable scratch is scratch_dir().

    `apple_events` is a list of bundle ids (apple_event_destinations) the tool
    may send Apple Events to, and nothing else; empty keeps every Apple Event
    denied.

    `network` defaults to False: skills without declared `network` capability
    cannot make outbound IP connections (including IPv4-mapped IPv6 LAN
    connections such as `::ffff:<lan-ip>:<port>`). Harbor's and the local
    engines' ports stay unconditionally denied even when `network` is True.
    """
    home = Path.home()
    scratch = scratch_dir(skill_dir)
    # Both spellings: HARBOR_HOME may sit behind a link (/tmp -> /private/tmp).
    scratches = list(dict.fromkeys([scratch, scratch.resolve()]))
    # write scopes imply read — a tool that can modify a folder can obviously
    # see it, and declaring both separately for the same path is pure friction.
    readable = list(dict.fromkeys([*read_scopes, *write_scopes]))
    lines = [
        "(version 1)",
        "(allow default)",
        # --- writes: deny everything, then re-allow the declared scopes ---
        "(deny file-write*)",
        *(f"(allow file-write* {frag})" for frag in _ALWAYS_WRITE),
        *(f'(allow file-write* (subpath "{_q(p)}"))' for p in scratches),
        *(f'(allow file-write* (subpath "{_q(p)}"))' for p in write_scopes),
        # --- reads: deny the user-data roots, re-allow declared scopes ---
        *(f'(deny file-read* (subpath "{_q(p)}"))' for p in _spellings(_READ_DENY_ROOTS)),
        f'(allow file-read* (subpath "{_q(skill_dir.resolve())}"))',
        *(f'(allow file-read* (subpath "{_q(p)}"))' for p in scratches),
        *(f'(allow file-read* (subpath "{_q(p)}"))' for p in readable),
        *_mach_deny(bool(apple_events)),
    ]
    if apple_events:
        # Last matching rule wins: this narrows the blanket deny just above.
        lines.append("(allow appleevent-send (appleevent-destination "
                     + " ".join(f'"{_q(Path(b))}"' for b in apple_events) + "))")
    # Re-deny the sensitive paths LAST so they win even if a granted scope
    # (e.g. all of ~) would otherwise cover them. In SBPL the last matching
    # rule applies, so ordering here is load-bearing, not stylistic.
    from service.paths import MOE_DIR
    never = [Path(raw.replace("~", str(home), 1)) for raw in _NEVER_READ]
    never += [MOE_DIR / name for name in _NEVER_READ_HARBOR]
    for p in dict.fromkeys(_spellings(never)):
        lines.append(f'(deny file-read* (subpath "{_q(p)}"))')
        lines.append(f'(deny file-write* (subpath "{_q(p)}"))')
    # Never writable, whatever scope was granted (a scope of ~ covers them): every
    # skill's folder, this skill's included, and the record of what was approved.
    from service.skills import SKILLS_DIR
    from service.skills.trust import TRUST_PATH
    # Nor Harbor's folder (all of it but this tool's scratch) or a place whose files
    # run as code later, whatever scope reached it (candidate review #1).
    from service.safety.policy import _code_exec_roots
    protected = [MOE_DIR, home / ".moe", *_code_exec_roots()]
    for p in dict.fromkeys(_spellings(protected)):
        lines.append(f'(deny file-write* (subpath "{_q(p)}"))')
    lines += [f'(allow file-write* (subpath "{_q(p)}"))' for p in scratches]
    for p in dict.fromkeys(_spellings([skill_dir, SKILLS_DIR, TRUST_PATH])):
        lines.append(f'(deny file-write* (subpath "{_q(Path(p))}"))')
    lines.extend(_NETWORK_DENY)
    if not network:
        # Block all outbound IPv4, IPv6, and IPv4-mapped IPv6 (::ffff:0.0.0.0/96)
        # connections when the skill has not declared network capability.
        lines.extend(_NETWORK_DENY_ALL)
    # Harbor's and the engines' ports on every address, not only loopback: either
    # may listen on this Mac's LAN address too (candidate review #4), and "*"
    # covers IPv4, IPv6, and IPv4-mapped IPv6 unconditionally.
    from service.safety import shell_sandbox
    try:
        ports = dict.fromkeys([*shell_sandbox.harbor_ports(), *shell_sandbox.engine_ports()])
    except Exception:  # noqa: BLE001 - the loopback deny above still applies
        ports = {}
    # Every host. The profile language accepts just "*" or "localhost" as a host,
    # and this Mac's LAN address cannot be named, so "*:port" is the only rule
    # that keeps a skill off an engine listening on that address. The cost is
    # that an outside host on one of these ports is unreachable from a skill too.
    lines += [f'(deny network-outbound (remote ip "*:{port}"))' for port in ports]
    return "\n".join(lines) + "\n"


def _spellings(paths) -> list[Path]:
    """Each path as written and resolved: a deny for one spelling of a linked path
    does not cover the other."""
    out: list[Path] = []
    for p in paths:
        out.append(Path(p))
        try:
            out.append(Path(p).resolve())
        except (OSError, RuntimeError):
            pass
    return list(dict.fromkeys(out))


def wrap_argv(argv: list[str], profile_path: Path) -> list[str]:
    return [SANDBOX_EXEC, "-f", str(profile_path), *argv]
