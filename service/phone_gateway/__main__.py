"""CLI: python -m service.phone_gateway serve|pair|devices|revoke"""
from __future__ import annotations

import argparse
import shutil
import socket
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote, urlencode

from service import gateway_link, hostplatform

from . import DEFAULT_BACKEND, DEFAULT_PORT
from . import qr as qrmod
from . import tailscale
from .backend import default_backend, linux_problem, parse_backend
from .store import DeviceStore, StoreError, idle_expired, new_token, state_dir


def _linux_pretty_name() -> str:
    binary = shutil.which("hostnamectl") or "/usr/bin/hostnamectl"
    try:
        out = subprocess.run([binary, "--pretty"], capture_output=True, text=True,
                             timeout=5, check=False).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return " ".join("".join(c for c in out if c.isprintable() or c.isspace()).split())


def _computer_name() -> str:
    if hostplatform.IS_LINUX:
        # The "pretty" name is what the person chose ("Hollis's laptop"); the plain
        # host name is the fallback.
        return _linux_pretty_name() or socket.gethostname()
    try:
        out = subprocess.run(["/usr/sbin/scutil", "--get", "ComputerName"], capture_output=True,
                             text=True, timeout=5, check=False).stdout.strip()
        if out:
            return out
    except (OSError, subprocess.TimeoutExpired):
        pass
    return socket.gethostname()


def build_pair_url(*, host: str, ip: str, port: int, token: str, mac: str) -> str:
    query = urlencode([("host", host), ("ip", ip), ("port", str(port)), ("token", token), ("mac", mac)],
                      quote_via=quote)
    return f"harbor-pair://v1?{query}"


def _err(message: str) -> int:
    print(f"phone_gateway: {message}", file=sys.stderr)
    return 2


def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    from .app import create_app

    link_key = ""
    sock = None
    if problem := linux_problem():
        return _err(problem)
    args.backend = args.backend or default_backend()
    try:
        parse_backend(args.backend)     # before an address is opened or a link key is written
        host = tailscale.resolve_bind_host(args.host)
        # Take the port first: a run that cannot bind (another gateway holds it) must
        # not replace that gateway's link key.
        sock = socket.create_server((host, args.port), family=socket.AF_INET6 if ":" in host else socket.AF_INET)
        # A new key for every run, removed when it ends (service/gateway_link.py).
        link_key = gateway_link.start_secret()
        app = create_app(state=state_dir(), backend=args.backend, link_key=link_key,
                         model_dirs=[Path(p) for p in args.model], mac_name=_computer_name())
    except (tailscale.BindError, ValueError, StoreError, OSError) as exc:
        if link_key:
            gateway_link.end_secret(link_key)
        if sock is not None:
            sock.close()
        return _err(str(exc))
    config = uvicorn.Config(app, host=host, port=args.port, log_level="warning", access_log=False,
                            proxy_headers=False, server_header=False, ws="none")
    print(f"Harbor phone gateway listening on http://{host}:{args.port} -> {args.backend}", flush=True)
    try:
        uvicorn.Server(config).run(sockets=[sock])
    finally:
        gateway_link.end_secret(link_key)
        sock.close()
    return 0


def cmd_pair(args: argparse.Namespace) -> int:
    if problem := linux_problem():
        return _err(problem)
    ip = tailscale.tailscale_ipv4()
    if ip is None:
        if hostplatform.IS_LINUX:
            return _err(tailscale.status().message)
        return _err("no Tailscale IPv4 address; start Tailscale before pairing.")
    host = tailscale.magicdns_name() or ip
    try:
        store = DeviceStore(state_dir())
        token = new_token()
        device = store.add(args.name, token)
    except (StoreError, OSError) as exc:
        return _err(str(exc))
    url = build_pair_url(host=host, ip=ip, port=args.port, token=token, mac=_computer_name())
    print(f"Paired '{device['name']}' (id {device['id']}). Scan with the Harbor iPhone app:\n")
    art = None if args.no_qr else qrmod.render_qr(url, color=sys.stdout.isatty())
    if art:
        print(art)
    else:
        if not hostplatform.IS_LINUX:
            print("(QR code unavailable: Swift toolchain not found. Use the link below.)")
        elif args.no_qr:
            print("(QR code skipped. Use the link below.)")
        else:
            print(f"({qrmod.unavailable_reason()} Use the link below.)")
    print(f"\n{url}\n")
    print("This link contains the device's secret and is shown only once. "
          f"Revoke it with: python -m service.phone_gateway revoke {device['id']}")
    return 0


def cmd_devices(_args: argparse.Namespace) -> int:
    try:
        devices = DeviceStore(state_dir()).devices()
    except (StoreError, OSError) as exc:
        return _err(str(exc))
    if not devices:
        print("No paired devices.")
        return 0
    print(f"{'ID':<10}{'NAME':<30}{'CREATED':<22}LAST SEEN")
    for d in devices:
        print(f"{d['id']:<10}{str(d.get('name', ''))[:28]:<30}{str(d.get('created_at') or '-'):<22}"
              f"{d.get('last_seen') or 'never'}"
              f"{'  (unused 90 days: pair again)' if idle_expired(d) else ''}")
    return 0


def cmd_revoke(args: argparse.Namespace) -> int:
    try:
        removed = DeviceStore(state_dir()).revoke(args.id)
    except (StoreError, OSError) as exc:
        return _err(str(exc))
    if not removed:
        print(f"No device with id {args.id!r}.", file=sys.stderr)
        return 1
    print(f"Revoked {args.id}.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m service.phone_gateway",
                                     description="Harbor phone gateway (Tailscale-only).")
    sub = parser.add_subparsers(dest="command", required=True)

    serve = sub.add_parser("serve", help="run the gateway on the Tailscale address")
    serve.add_argument("--port", type=int, default=DEFAULT_PORT)
    serve.add_argument("--host", default=None, help="127.0.0.1 or ::1 only (tests/debugging)")
    serve.add_argument("--backend", default=None if hostplatform.IS_LINUX else DEFAULT_BACKEND,
                       help="Harbor's phone socket, unix:/absolute/path (the default)" if hostplatform.IS_LINUX
                       else "loopback backend URL")
    serve.add_argument("--model", action="append", default=[], metavar="DIR",
                       help="model bundle directory to offer the phone (repeatable)")
    serve.set_defaults(func=cmd_serve)

    pair = sub.add_parser("pair", help="pair a phone and print the link and QR code")
    pair.add_argument("--name", default="iPhone")
    pair.add_argument("--port", type=int, default=DEFAULT_PORT)
    pair.add_argument("--no-qr", action="store_true")
    pair.set_defaults(func=cmd_pair)

    sub.add_parser("devices", help="list paired devices").set_defaults(func=cmd_devices)
    revoke = sub.add_parser("revoke", help="delete a paired device")
    revoke.add_argument("id")
    revoke.set_defaults(func=cmd_revoke)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
