"""Self-signed ECDSA P-256 TLS identity and private LAN helpers for the phone gateway.

Zero extra Python dependencies: certificates are generated via the system
`/usr/bin/openssl` (compatible with both macOS LibreSSL 3.3.6 and Linux OpenSSL 3.x),
stored with mode 0600 inside Harbor's 0700 `phone_gateway` state directory, and
reused across restarts so paired iPhones remain pinned even if the Mac's DHCP IP changes.
"""
from __future__ import annotations

import base64
import contextlib
import fcntl
import hashlib
import ipaddress
import os
import re
import shutil
import socket
import subprocess
import tempfile
import threading
from pathlib import Path

from service import hostplatform

from .store import StoreError, atomic_write_bytes, ensure_private_dir

_RFC1918_NETWORKS = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
)
_TAILSCALE_V4 = ipaddress.ip_network("100.64.0.0/10")
_PEM_CERT_RE = re.compile(
    r"-----BEGIN CERTIFICATE-----\s*([A-Za-z0-9+/=\s]+?)\s*-----END CERTIFICATE-----",
    re.ASCII,
)
_LOCAL_HOST_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.local$")
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")

_CERT_DAYS = 3650
_TLS_LOCK = threading.Lock()


class TLSError(StoreError):
    """Failed to generate or read the phone gateway's pinned TLS identity."""


def cert_paths(directory: Path) -> tuple[Path, Path]:
    """Return `(cert_path, key_path)` inside `directory`."""
    return directory / "tls.crt", directory / "tls.key"


def is_valid_tls_fingerprint(value: str | None) -> bool:
    """True iff `value` is a 64-character lowercase hex SHA-256 digest."""
    return isinstance(value, str) and bool(_HEX64_RE.fullmatch(value))


def is_private_lan_ipv4(ip: str | None) -> bool:
    """True strictly for RFC1918 private LAN IPv4 addresses.

    Rejects loopback, link-local, Tailscale/CGNAT (`100.64.0.0/10`), multicast,
    unspecified (`0.0.0.0`), IPv6, leading-zero octets, and public IPs.
    """
    if not isinstance(ip, str):
        return False
    text = ip.strip()
    if not text or text != ip:
        return False
    parts = text.split(".")
    if len(parts) != 4:
        return False
    for part in parts:
        if not part or len(part) > 3 or not part.isascii() or not part.isdigit():
            return False
        if len(part) > 1 and part[0] == "0":
            return False
    try:
        addr = ipaddress.IPv4Address(text)
    except ValueError:
        return False
    if addr.is_unspecified or addr.is_loopback or addr.is_link_local or addr.is_multicast:
        return False
    if addr in _TAILSCALE_V4:
        return False
    return any(addr in net for net in _RFC1918_NETWORKS)


def _sanitize_local_label(raw: str) -> str | None:
    cleaned = re.sub(r"[^a-z0-9-]+", "-", raw.strip().lower()).strip("-")
    if not cleaned:
        return None
    cleaned = cleaned[:63].strip("-")
    if not cleaned:
        return None
    return cleaned


def local_bonjour_hostname() -> str | None:
    """Return this computer's sanitized `<LocalHostName>.local` hostname, or None."""
    raw = ""
    if not hostplatform.IS_LINUX:
        try:
            proc = subprocess.run(
                ["/usr/sbin/scutil", "--get", "LocalHostName"],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                raw = proc.stdout.strip()
        except (OSError, subprocess.TimeoutExpired):
            raw = ""
    if not raw:
        try:
            raw = socket.gethostname().split(".")[0]
        except OSError:
            return None
    label = _sanitize_local_label(raw)
    if not label:
        return None
    candidate = f"{label}.local"
    return candidate if _LOCAL_HOST_RE.fullmatch(candidate) else None


def _mac_ipconfig_lan_ipv4() -> str | None:
    for iface in ("en0", "en1", "en2", "en3", "en4"):
        try:
            proc = subprocess.run(
                ["/usr/sbin/ipconfig", "getifaddr", iface],
                capture_output=True,
                text=True,
                timeout=2,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        if proc.returncode == 0:
            candidate = proc.stdout.strip()
            if is_private_lan_ipv4(candidate):
                return candidate
    return None


def _udp_route_lan_ipv4() -> str | None:
    """Ask the kernel routing table for our local LAN source IP (sends zero packets)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("192.0.2.1", 80))
        candidate = sock.getsockname()[0]
    except OSError:
        return None
    finally:
        sock.close()
    return candidate if is_private_lan_ipv4(candidate) else None


def _hostname_lan_ipv4() -> str | None:
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
    except OSError:
        return None
    for info in infos:
        candidate = str(info[4][0])
        if is_private_lan_ipv4(candidate):
            return candidate
    return None


def detect_lan_ipv4() -> str | None:
    """Best-effort RFC1918 LAN IPv4 for this computer without sending network traffic."""
    if not hostplatform.IS_LINUX:
        found = _mac_ipconfig_lan_ipv4()
        if found:
            return found
    found = _udp_route_lan_ipv4()
    if found:
        return found
    return _hostname_lan_ipv4()


def _find_openssl() -> str:
    for candidate in ("/usr/bin/openssl", shutil.which("openssl")):
        if candidate and os.access(candidate, os.X_OK):
            return candidate
    raise TLSError("openssl executable not found; cannot create pinned TLS certificate.")


def cert_sha256_fingerprint(cert_path: Path) -> str:
    """Compute lowercase hex SHA-256 over the DER bytes of the leaf PEM certificate."""
    try:
        pem = cert_path.read_text("ascii")
    except (OSError, UnicodeDecodeError) as exc:
        raise TLSError(f"cannot read TLS certificate {cert_path}: {exc}") from exc
    return cert_sha256_fingerprint_from_pem(pem)


def cert_sha256_fingerprint_from_pem(pem: str) -> str:
    match = _PEM_CERT_RE.search(pem)
    if not match:
        raise TLSError("TLS certificate does not contain a valid PEM CERTIFICATE block.")
    body = "".join(match.group(1).split())
    try:
        der = base64.b64decode(body, validate=True)
    except ValueError as exc:
        raise TLSError(f"invalid base64 in TLS certificate: {exc}") from exc
    # DER-encoded X.509 certificate always starts with an ASN.1 SEQUENCE tag (0x30).
    if len(der) < 64 or der[0] != 0x30:
        raise TLSError("TLS certificate DER payload is malformed.")
    return hashlib.sha256(der).hexdigest()


def _key_looks_valid(key_path: Path) -> bool:
    try:
        text = key_path.read_text("ascii")
    except (OSError, UnicodeDecodeError):
        return False
    return "BEGIN " in text and "PRIVATE KEY-----" in text and "END " in text


def read_existing_fingerprint(directory: Path) -> str | None:
    """Read the existing pinned cert fingerprint without creating or modifying files."""
    cert_path, key_path = cert_paths(directory)
    if not cert_path.is_file() or not key_path.is_file():
        return None
    if not _key_looks_valid(key_path):
        return None
    try:
        return cert_sha256_fingerprint(cert_path)
    except TLSError:
        return None


def _build_openssl_config(*, lan_ip: str | None, local_host: str | None) -> str:
    alt_lines = [
        "DNS.1 = localhost",
        "IP.1 = 127.0.0.1",
    ]
    if local_host and _LOCAL_HOST_RE.fullmatch(local_host.lower()):
        alt_lines.append(f"DNS.2 = {local_host.lower()}")
    if lan_ip and is_private_lan_ipv4(lan_ip):
        alt_lines.append(f"IP.2 = {lan_ip}")
    san_block = "\n".join(alt_lines)
    return (
        "[req]\n"
        "distinguished_name = dn\n"
        "x509_extensions = v3_ext\n"
        "prompt = no\n\n"
        "[dn]\n"
        "CN = Harbor Phone Gateway\n\n"
        "[v3_ext]\n"
        "basicConstraints = critical, CA:FALSE\n"
        "keyUsage = critical, digitalSignature\n"
        "extendedKeyUsage = serverAuth\n"
        "subjectAltName = @alt_names\n\n"
        "[alt_names]\n"
        f"{san_block}\n"
    )


@contextlib.contextmanager
def _exclusive_tls_lock(directory: Path):
    with _TLS_LOCK:
        ensure_private_dir(directory)
        fd = os.open(directory / "tls.lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)


def ensure_tls_identity(
    directory: Path,
    *,
    lan_ip: str | None = None,
    local_host: str | None = None,
) -> tuple[Path, Path, str]:
    """Ensure a pinned ECDSA P-256 TLS cert + key exist in `directory`.

    Reuses an existing valid cert/key pair so paired iPhones stay pinned even
    across restarts and DHCP IP changes. Returns `(cert_path, key_path, sha256_hex)`.
    """
    cert_path, key_path = cert_paths(directory)
    with _exclusive_tls_lock(directory):
        existing_fp = read_existing_fingerprint(directory)
        if existing_fp is not None:
            try:
                os.chmod(cert_path, 0o600)
                os.chmod(key_path, 0o600)
            except OSError:
                pass
            return cert_path, key_path, existing_fp

        openssl = _find_openssl()
        config_text = _build_openssl_config(lan_ip=lan_ip, local_host=local_host)
        with tempfile.TemporaryDirectory(prefix="harbor-tls-") as tmp:
            tmp_dir = Path(tmp)
            os.chmod(tmp_dir, 0o700)
            cfg_file = tmp_dir / "openssl.cnf"
            tmp_key = tmp_dir / "tls.key"
            tmp_cert = tmp_dir / "tls.crt"
            cfg_file.write_text(config_text, encoding="ascii")

            gen_key = subprocess.run(
                [openssl, "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(tmp_key)],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            if gen_key.returncode != 0 or not tmp_key.is_file():
                raise TLSError(f"openssl ecparam failed: {(gen_key.stderr or '').strip() or gen_key.returncode}")

            gen_cert = subprocess.run(
                [
                    openssl,
                    "req",
                    "-new",
                    "-x509",
                    "-key",
                    str(tmp_key),
                    "-out",
                    str(tmp_cert),
                    "-days",
                    str(_CERT_DAYS),
                    "-sha256",
                    "-config",
                    str(cfg_file),
                    "-extensions",
                    "v3_ext",
                ],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            if gen_cert.returncode != 0 or not tmp_cert.is_file():
                raise TLSError(f"openssl req failed: {(gen_cert.stderr or '').strip() or gen_cert.returncode}")

            key_bytes = tmp_key.read_bytes()
            cert_bytes = tmp_cert.read_bytes()

        fingerprint = cert_sha256_fingerprint_from_pem(cert_bytes.decode("ascii"))
        atomic_write_bytes(key_path, key_bytes)
        atomic_write_bytes(cert_path, cert_bytes)
        return cert_path, key_path, fingerprint
