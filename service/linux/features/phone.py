"""Harbor on the person's phone, on Linux: the phone app's link to this computer
(service/phone_gateway). The gateway is a program of its own, started by a systemd user unit
while a phone is paired; it reaches the service only on the phone's own Unix socket
(service/linux/phone_socket.py), which the service opens only while a phone is paired.

The area offers the model nothing, so TOOLS is empty. It puts "Harbor on your phone" in
Settings, keeps the phone's socket open exactly while a phone is paired, and on Reset Harbor
stops and removes the unit, which is kept outside Harbor's own folder.
"""
from __future__ import annotations

import importlib.util

AREA = "phone"
TOOLS = {}
NAME = "phone app"
NONE_PAIRED = "No phone is paired. Pair one in Harbor's Settings to use Harbor from your phone over Tailscale."


def tools() -> dict[str, str]:
    return {}


def doctor() -> list[tuple[str, str, str]]:
    """Only looks: reads the list of phones in Harbor's folder, runs nothing."""
    from service.phone_gateway.backend import linux_problem
    if problem := linux_problem():
        return [(NAME, "missing", problem)]
    from service.phone_gateway import linux_setup
    try:
        phones = linux_setup.saved_devices()
    except Exception:  # noqa: BLE001 - an unreadable list is said, not raised
        return [(NAME, "limited", "Harbor couldn't read its list of paired phones.")]
    if not phones:
        return [(NAME, "ok", NONE_PAIRED)]
    count = "1 phone is" if len(phones) == 1 else f"{len(phones)} phones are"
    return [(NAME, "ok", f"{count} paired. Each reaches Harbor over your own Tailscale network.")]


def start(app) -> None:
    from service.linux import capabilities
    from service.phone_gateway import connection
    if importlib.util.find_spec("service.setup.connections") is not None:     # the Settings screens' part
        connection.register()
    capabilities.background(connection.watch_port(), "phone-socket")


def forget() -> list[str]:
    """Reset Harbor: the phones go with Harbor's folder; the unit that runs the gateway is
    outside it, so it is stopped and removed here."""
    from service.phone_gateway import unit
    if not unit.is_installed():
        return []
    done = unit.remove()
    return [] if done.ok else [done.message]
