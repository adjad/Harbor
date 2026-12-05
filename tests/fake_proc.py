"""A made-up /proc/net for tests of who is listening on the Linux engine's port.

Rows are written the way the kernel prints them (each 32-bit word of the address as
this machine holds it in memory), so service.hostplatform.engine_listeners reads them
as it reads the real files. Every value in a test is invented.
"""
from __future__ import annotations

import ipaddress
import struct
from pathlib import Path

_HEADER = ("  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt"
           "   uid  timeout inode\n")
LISTEN, ESTABLISHED = "0A", "01"


def row(address: str, port: int, uid: int, inode: int, state: str = LISTEN) -> str:
    packed = ipaddress.ip_address(address).packed
    words = "".join(f"{struct.unpack('=I', packed[at:at + 4])[0]:08X}"
                    for at in range(0, len(packed), 4))
    return (f"   0: {words}:{port:04X} {'0' * len(words)}:0000 {state} 00000000:00000000 "
            f"00:00000000 00000000 {uid:5d}        0 {inode} 1 0000000000000000 100 0 0 10 0\n")


def write(root: Path, v4=(), v6=None) -> Path:
    """`root`/net/tcp with the `v4` rows, and tcp6 with the `v6` rows unless `v6` is None
    (a computer with IPv6 turned off has no tcp6). Returns `root`."""
    net = root / "net"
    net.mkdir(parents=True, exist_ok=True)
    (net / "tcp").write_text(_HEADER + "".join(v4))
    if v6 is None:
        (net / "tcp6").unlink(missing_ok=True)
    else:
        (net / "tcp6").write_text(_HEADER + "".join(v6))
    return root
