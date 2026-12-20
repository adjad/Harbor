"""Resolve this computer's Tailscale identity and decide where the gateway may bind."""
from __future__ import annotations

import ipaddress
import json
import os
import shutil
import subprocess
from dataclasses import dataclass

from service import hostplatform

LOOPBACK_OVERRIDES = ("127.0.0.1", "::1")
_TAILSCALE_V4 = ipaddress.ip_network("100.64.0.0/10")
_CANDIDATES = (
    "/usr/local/bin/tailscale",
    "/opt/homebrew/bin/tailscale",
    "/Applications/Tailscale.app/Contents/MacOS/Tailscale",
)
# Linux installs put the program in /usr/bin or /usr/sbin; a service unit's PATH may not.
_LINUX_CANDIDATES = (
    "/usr/bin/tailscale",
    "/usr/sbin/tailscale",
    "/usr/local/bin/tailscale",
    "/usr/local/sbin/tailscale",
    "/snap/bin/tailscale",
)


class BindError(Exception):
    """The gateway refuses to start; the message says why."""


def find_binary() -> str | None:
    found = shutil.which("tailscale")
    if found:
        return found
    for candidate in (_LINUX_CANDIDATES if hostplatform.IS_LINUX else _CANDIDATES):
        if os.access(candidate, os.X_OK):
            return candidate
    return None


def _run(args: list[str], timeout: float = 8.0) -> str | None:
    binary = find_binary()
    if binary is None:
        return None
    try:
        proc = subprocess.run([binary, *args], capture_output=True, text=True,
                              timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return proc.stdout if proc.returncode == 0 else None


def tailscale_ipv4() -> str | None:
    """The first valid Tailscale IPv4 from `tailscale ip -4`, or None."""
    out = _run(["ip", "-4"])
    if not out:
        return None
    for line in out.splitlines():
        try:
            addr = ipaddress.IPv4Address(line.strip())
        except ValueError:
            continue
        if addr in _TAILSCALE_V4:
            return str(addr)
    return None


def magicdns_name() -> str | None:
    """`Self.DNSName` from `tailscale status --json`, trailing dot removed."""
    out = _run(["status", "--json"])
    if not out:
        return None
    try:
        name = json.loads(out).get("Self", {}).get("DNSName")
    except (ValueError, AttributeError):
        return None
    if isinstance(name, str):
        name = name.strip().rstrip(".")
        return name or None
    return None


def resolve_bind_host(override: str | None) -> str:
    """The address `serve` binds. Never 0.0.0.0, `::` or a LAN address."""
    if override is not None:
        if override not in LOOPBACK_OVERRIDES:
            raise BindError(
                f"--host {override!r} refused: only 127.0.0.1 or ::1 may be forced "
                "(for tests/debugging). Without --host the gateway binds the Tailscale address.")
        return override
    ip = tailscale_ipv4()
    if ip is None and hostplatform.IS_LINUX:
        raise BindError(f"{status().message} The gateway never binds anything else.")
    if ip is None:
        raise BindError(
            "no Tailscale IPv4 address (`tailscale ip -4` returned nothing). Start Tailscale "
            "and sign in; the gateway never binds anything else.")
    return ip


# -- status for a settings screen --------------------------------------------

NOT_INSTALLED = "not_installed"
NOT_RUNNING = "not_running"
SIGNED_OUT = "signed_out"
READY = "ready"


@dataclass(frozen=True)
class TailscaleStatus:
    state: str              # one of the four names above
    message: str            # one plain sentence for the person
    ip: str | None = None   # the Tailscale IPv4, only when ready
    name: str | None = None  # the MagicDNS name, when known


def _first_tailscale_ip(*lists: object) -> str | None:
    for items in lists:
        if not isinstance(items, list):
            continue
        for item in items:
            try:
                addr = ipaddress.IPv4Address(str(item).strip())
            except ValueError:
                continue
            if addr in _TAILSCALE_V4:
                return str(addr)
    return None


def status(timeout: float = 8.0) -> TailscaleStatus:
    """Which of four things is true of Tailscale. Runs one short program: call it off
    the event loop. It only reads; ready needs an address in 100.64.0.0/10."""
    binary = find_binary()
    if binary is None:
        msg = ("Tailscale isn't installed. Install it from tailscale.com, then sign in."
               if hostplatform.IS_LINUX else
               "Tailscale isn't installed. Install Tailscale on this Mac and your iPhone, then sign both in to the same account.")
        return TailscaleStatus(NOT_INSTALLED, msg)
    try:
        proc = subprocess.run([binary, "status", "--json"], capture_output=True, text=True,
                              timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        return TailscaleStatus(NOT_RUNNING, "Tailscale didn't answer in time. Check that it is running.")
    except OSError:
        return TailscaleStatus(NOT_INSTALLED, "Tailscale can't be started. Reinstall it from tailscale.com.")
    try:
        data = json.loads(proc.stdout)
    except ValueError:
        data = None
    if not isinstance(data, dict):
        if "denied" in (proc.stderr or "").lower():
            return TailscaleStatus(NOT_RUNNING, "Tailscale won't let Harbor read its status. "
                                   "Run \"sudo tailscale set --operator=$USER\" once, then try again.")
        msg = ("Tailscale is installed but isn't running. Start it, then try again."
               if hostplatform.IS_LINUX else
               "Tailscale is installed but turned off. Open Tailscale and connect, then check again.")
        return TailscaleStatus(NOT_RUNNING, msg)
    backend = data.get("BackendState")
    if backend == "NeedsLogin":
        msg = ("Tailscale is running but you're signed out. Run \"tailscale up\" to sign in."
               if hostplatform.IS_LINUX else
               "Tailscale is running, but you're signed out. Open Tailscale to sign in.")
        return TailscaleStatus(SIGNED_OUT, msg)
    if backend == "NeedsMachineAuth":
        return TailscaleStatus(SIGNED_OUT, "This computer is waiting for approval in your Tailscale admin page.")
    if backend == "Stopped":
        msg = ("Tailscale is turned off. Run \"tailscale up\" to turn it on."
               if hostplatform.IS_LINUX else
               "Tailscale is installed but turned off. Open Tailscale and connect, then check again.")
        return TailscaleStatus(NOT_RUNNING, msg)
    if backend != "Running":
        return TailscaleStatus(NOT_RUNNING, "Tailscale is still starting. Try again in a moment.")
    me = data.get("Self") if isinstance(data.get("Self"), dict) else {}
    ip = _first_tailscale_ip(me.get("TailscaleIPs"), data.get("TailscaleIPs"))
    if ip is None:
        return TailscaleStatus(NOT_RUNNING, "Tailscale is on but has no address for this computer yet.")
    name = me.get("DNSName")
    name = name.strip().rstrip(".") if isinstance(name, str) else None
    return TailscaleStatus(READY, "Tailscale is ready.", ip=ip, name=name or None)
