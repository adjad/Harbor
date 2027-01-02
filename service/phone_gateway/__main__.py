"""CLI: python -m service.phone_gateway serve|pair|devices|revoke"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import errno
import json
import os
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode

from service import gateway_link, hostplatform

from . import DEFAULT_BACKEND, DEFAULT_PORT
from . import icloud
from . import qr as qrmod
from . import tailscale, tls
from .backend import default_backend, linux_problem, parse_backend
from .store import (
    DeviceStore,
    StoreError,
    atomic_write_json,
    ensure_private_dir,
    idle_expired,
    new_token,
    state_dir,
)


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


def build_pair_v2_url(
    *,
    port: int,
    token: str,
    mac: str,
    device_id: str | None = None,
    host: str | None = None,
    ip: str | None = None,
    lan_ip: str | None = None,
    lan_host: str | None = None,
    tls_fp: str | None = None,
    bonjour: str | None = None,
    ck_key: str | None = None,
    ck_container: str | None = None,
    ck_mac_id: str | None = None,
) -> str:
    """Build a v2 pairing link carrying pinned-TLS LAN endpoints, optional iCloud E2E, and optional Tailscale."""
    params: list[tuple[str, str]] = []
    for key, value in (
        ("lan_ip", lan_ip),
        ("lan_host", lan_host),
        ("tls_fp", tls_fp),
        ("bonjour", bonjour),
        ("host", host),
        ("ip", ip),
        ("port", str(port)),
        ("token", token),
        ("mac", mac),
        ("device_id", device_id),
        ("ck_key", ck_key),
        ("ck_container", ck_container),
        ("ck_mac_id", ck_mac_id),
    ):
        if value:
            params.append((key, value))
    query = urlencode(params, quote_via=quote)
    return f"harbor-pair://v2?{query}"


def runtime_path(directory: Path | None = None) -> Path:
    base = directory if directory is not None else state_dir(create=False)
    return base / "runtime.json"


def write_runtime(directory: Path, payload: dict[str, Any]) -> None:
    ensure_private_dir(directory)
    atomic_write_json(runtime_path(directory), payload)


def read_runtime(directory: Path | None = None) -> dict[str, Any] | None:
    path = runtime_path(directory)
    try:
        raw = json.loads(path.read_text("utf-8"))
    except (FileNotFoundError, OSError, ValueError):
        return None
    return raw if isinstance(raw, dict) else None


def remove_runtime(directory: Path, *, expected_pid: int | None = None) -> None:
    path = runtime_path(directory)
    if expected_pid is not None:
        current = read_runtime(directory)
        if current is not None and current.get("pid") != expected_pid:
            return
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    except OSError:
        pass


def _resolve_serve_targets(transport: str, host_override: str | None) -> list[tuple[str, str, bool]]:
    """Resolve one or more `(active_transport, bind_host, use_tls)` targets without ever
    binding wildcard or public IPs.

    Under `--transport auto`, when both a private LAN IPv4 address and a Tailscale IPv4
    address are present, return both (LAN with pinned TLS first, then Tailscale over
    HTTP) so `harbor-pair://v2` LAN and Tailscale fallback endpoints both stay reachable.
    """
    if transport == "tailscale":
        return [("tailscale", tailscale.resolve_bind_host(host_override), False)]
    if transport not in ("lan", "auto"):
        raise tailscale.BindError(f"unsupported transport {transport!r}")
    if host_override is not None:
        if host_override not in tailscale.LOOPBACK_OVERRIDES:
            raise tailscale.BindError(
                f"--host {host_override!r} refused: only 127.0.0.1 or ::1 may be forced "
                "(for tests/debugging). The gateway never binds 0.0.0.0, ::, or a public address."
            )
        return [("lan", host_override, True)]
    lan_ip = tls.detect_lan_ipv4()
    has_lan = bool(lan_ip and tls.is_private_lan_ipv4(lan_ip))
    if transport == "lan":
        if has_lan and lan_ip is not None:
            return [("lan", lan_ip, True)]
        raise tailscale.BindError(
            "no private local Wi-Fi IPv4 address available. Connect to Wi-Fi and try again; "
            "the gateway never binds 0.0.0.0 or a public address."
        )
    targets: list[tuple[str, str, bool]] = []
    if has_lan and lan_ip is not None:
        targets.append(("lan", lan_ip, True))
    ts_ip = tailscale.tailscale_ipv4()
    if ts_ip and ts_ip != lan_ip:
        targets.append(("tailscale", ts_ip, False))
    if targets:
        return targets
    raise tailscale.BindError(
        "no private Wi-Fi IPv4 address or Tailscale address is available. "
        "Connect to Wi-Fi (or start Tailscale); the gateway never binds 0.0.0.0 or a public address."
    )


def _resolve_serve_target(transport: str, host_override: str | None) -> tuple[str, str, bool]:
    """Resolve the primary `(active_transport, bind_host, use_tls)` target."""
    return _resolve_serve_targets(transport, host_override)[0]


def _err(message: str) -> int:
    print(f"phone_gateway: {message}", file=sys.stderr)
    return 2


def _build_uvicorn_config(
    uvicorn_mod: Any,
    app: Any,
    *,
    host: str,
    port: int,
    use_tls: bool,
    cert_path: Path | None,
    key_path: Path | None,
) -> Any:
    config_kwargs: dict[str, Any] = {
        "host": host,
        "port": port,
        "log_level": "warning",
        "access_log": False,
        "proxy_headers": False,
        "server_header": False,
        "ws": "none",
    }
    if use_tls and cert_path is not None and key_path is not None:
        config_kwargs["ssl_keyfile"] = str(key_path)
        config_kwargs["ssl_certfile"] = str(cert_path)
        config_kwargs["ssl_version"] = ssl.PROTOCOL_TLS_SERVER
    return uvicorn_mod.Config(app, **config_kwargs)


async def _serve_servers(server_sockets: list[tuple[Any, socket.socket]]) -> None:
    """Serve multiple uvicorn.Server instances concurrently in one event loop with
    unified SIGINT/SIGTERM graceful shutdown."""
    servers = [srv for srv, _ in server_sockets]
    for srv in servers:
        # Prevent uvicorn's per-server signal capture from clobbering sibling handlers.
        srv.capture_signals = contextlib.nullcontext  # type: ignore[method-assign]

    shutting_down = False

    def _handle_exit(sig: int, _frame: Any) -> None:
        nonlocal shutting_down
        shutting_down = True
        for srv in servers:
            if srv.should_exit and sig == signal.SIGINT:
                srv.force_exit = True
            else:
                srv.should_exit = True

    original_handlers: dict[int, Any] = {}
    if threading.current_thread() is threading.main_thread():
        for sig in (signal.SIGINT, signal.SIGTERM):
            original_handlers[sig] = signal.signal(sig, _handle_exit)

    async def _run_one(srv: Any, sock: socket.socket) -> BaseException | None:
        try:
            await srv.serve(sockets=[sock])
        except BaseException as exc:  # noqa: BLE001
            if not shutting_down and not isinstance(exc, (KeyboardInterrupt, SystemExit, asyncio.CancelledError)):
                print(
                    f"phone_gateway: listener on {srv.config.host}:{srv.config.port} stopped ({exc})",
                    file=sys.stderr,
                    flush=True,
                )
            return exc
        return None

    try:
        tasks = [asyncio.create_task(_run_one(srv, sock)) for srv, sock in server_sockets]
        results = await asyncio.gather(*tasks)
        errors = [
            res for res in results
            if isinstance(res, BaseException)
            and not isinstance(res, (KeyboardInterrupt, SystemExit, asyncio.CancelledError))
        ]
        if len(errors) == len(server_sockets):
            raise errors[0]
    finally:
        for sig, handler in original_handlers.items():
            signal.signal(sig, handler)


def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    from .app import create_app

    link_key = ""
    bound: list[tuple[str, str, bool, socket.socket]] = []
    directory: Path | None = None
    wrote_runtime = False
    if problem := linux_problem():
        return _err(problem)
    args.backend = args.backend or default_backend()
    transport = getattr(args, "transport", "tailscale") or "tailscale"
    cert_path: Path | None = None
    key_path: Path | None = None
    tls_fp: str | None = None
    server_sockets: list[tuple[Any, socket.socket]] = []
    try:
        parse_backend(args.backend)     # before an address is opened or a link key is written
        targets = _resolve_serve_targets(transport, args.host)
        directory = state_dir()
        # Take the port(s) first: a run that cannot bind (another gateway holds it) must
        # not replace that gateway's link key. In multi-interface auto mode, if one
        # interface is unavailable (non-EADDRINUSE), fall back cleanly to the remaining one.
        bind_errors: list[tuple[str, str, OSError]] = []
        for active_transport, host, use_tls in targets:
            family = socket.AF_INET6 if ":" in host else socket.AF_INET
            try:
                sock = socket.create_server((host, args.port), family=family)
            except OSError as exc:
                if exc.errno == errno.EADDRINUSE or len(targets) == 1:
                    raise
                bind_errors.append((active_transport, host, exc))
                continue
            bound.append((active_transport, host, use_tls, sock))
        if not bound:
            assert bind_errors
            raise bind_errors[0][2]
        for active_transport, host, exc in bind_errors:
            print(
                f"phone_gateway: skipping {active_transport} listener {host}:{args.port} ({exc}); "
                "continuing on remaining interface",
                file=sys.stderr,
                flush=True,
            )
        tls_hosts = [host for _t, host, use_tls, _s in bound if use_tls]
        if tls_hosts:
            primary_tls_host = tls_hosts[0]
            cert_path, key_path, tls_fp = tls.ensure_tls_identity(
                directory,
                lan_ip=primary_tls_host if tls.is_private_lan_ipv4(primary_tls_host) else None,
                local_host=tls.local_bonjour_hostname(),
            )
        # A new key for every run, removed when it ends (service/gateway_link.py).
        link_key = gateway_link.start_secret()
        primary_transport, primary_host, primary_tls, _ = bound[0]
        primary_scheme = "https" if primary_tls else "http"
        runtime_info: dict[str, Any] = {
            "transport": primary_transport,
            "scheme": primary_scheme,
            "host": primary_host,
            "port": args.port,
            "pid": os.getpid(),
            "transports": [t for t, _, _, _ in bound],
            "listeners": [
                {
                    "transport": t,
                    "scheme": "https" if u_tls else "http",
                    "host": h,
                    "port": args.port,
                }
                for t, h, u_tls, _ in bound
            ],
        }
        if tls_fp is not None:
            runtime_info["tls_fp"] = tls_fp
        write_runtime(directory, runtime_info)
        wrote_runtime = True
        mac_name = _computer_name()
        model_dirs = [Path(p) for p in args.model]
        for _active_transport, host, use_tls, sock in bound:
            app = create_app(
                state=directory,
                backend=args.backend,
                link_key=link_key,
                model_dirs=model_dirs,
                mac_name=mac_name,
            )
            config = _build_uvicorn_config(
                uvicorn,
                app,
                host=host,
                port=args.port,
                use_tls=use_tls,
                cert_path=cert_path,
                key_path=key_path,
            )
            server_sockets.append((uvicorn.Server(config), sock))
    except (tailscale.BindError, ValueError, StoreError, OSError) as exc:
        if wrote_runtime and directory is not None:
            remove_runtime(directory, expected_pid=os.getpid())
        if link_key:
            gateway_link.end_secret(link_key)
        for _t, _h, _u, sock in bound:
            sock.close()
        return _err(str(exc))

    for _active_transport, host, use_tls, _sock in bound:
        scheme = "https" if use_tls else "http"
        print(f"Harbor phone gateway listening on {scheme}://{host}:{args.port} -> {args.backend}", flush=True)
    try:
        if len(server_sockets) == 1:
            srv, sock = server_sockets[0]
            srv.run(sockets=[sock])
        else:
            asyncio.run(_serve_servers(server_sockets))
    finally:
        if directory is not None:
            remove_runtime(directory, expected_pid=os.getpid())
        gateway_link.end_secret(link_key)
        for _t, _h, _u, sock in bound:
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
        directory = state_dir()
        removed = DeviceStore(directory).revoke(args.id)
        icloud.ICloudKeyStore(directory).revoke(args.id)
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

    serve = sub.add_parser("serve", help="run the gateway on the Tailscale or encrypted LAN address")
    serve.add_argument("--port", type=int, default=DEFAULT_PORT)
    serve.add_argument("--host", default=None, help="127.0.0.1 or ::1 only (tests/debugging)")
    serve.add_argument(
        "--transport",
        choices=("tailscale", "lan", "auto"),
        default="tailscale",
        help="transport mode: tailscale (default), lan (pinned TLS on private Wi-Fi IP), or auto",
    )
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
