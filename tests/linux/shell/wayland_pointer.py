"""A pointer for a headless Wayland session, which has none of its own (wlr-virtual-pointer).

    python3 wayland_pointer.py WIDTH HEIGHT     then "x y" lines on standard input

The pointer is there until standard input ends. Speaks the wire protocol itself, so nothing is
installed for it. Prints "ready", then "ok" after each move the compositor has taken."""
import os
import socket
import struct
import sys
import time

MANAGER = "zwlr_virtual_pointer_manager_v1"
DISPLAY, REGISTRY, FIRST_FREE = 1, 2, 3


class Wire:
    def __init__(self) -> None:
        name = os.environ["WAYLAND_DISPLAY"]
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.connect(name if name.startswith("/") else os.path.join(os.environ["XDG_RUNTIME_DIR"], name))
        self.left, self.next = b"", FIRST_FREE
        self.names: dict[str, tuple[int, int]] = {}

    def new(self) -> int:
        self.next += 1
        return self.next - 1

    def send(self, target: int, opcode: int, body: bytes = b"") -> None:
        self.sock.sendall(struct.pack("=II", target, (8 + len(body)) << 16 | opcode) + body)

    def settle(self) -> None:
        """Waits until the compositor has handled everything sent so far."""
        done = self.new()
        self.send(DISPLAY, 0, struct.pack("=I", done))
        while True:
            while len(self.left) < 8 or len(self.left) < struct.unpack_from("=I", self.left, 4)[0] >> 16:
                more = self.sock.recv(4096)
                if not more:
                    sys.exit("the compositor closed the connection")
                self.left += more
            target, head = struct.unpack_from("=II", self.left)
            body, self.left = self.left[8:head >> 16], self.left[head >> 16:]
            if target == DISPLAY and head & 0xFFFF == 0:
                sys.exit(f"the compositor refused: {body[12:].split(bytes(1))[0].decode()}")
            if target == REGISTRY and head & 0xFFFF == 0:
                name, size = struct.unpack_from("=II", body)
                text = body[8:8 + size - 1].decode()
                self.names[text] = (name, struct.unpack_from("=I", body, 8 + (size + 3) // 4 * 4)[0])
            if target == done:
                return


def main() -> None:
    width, height = int(sys.argv[1]), int(sys.argv[2])
    wire = Wire()
    wire.send(DISPLAY, 1, struct.pack("=I", REGISTRY))
    wire.settle()
    if MANAGER not in wire.names:
        sys.exit(f"this compositor has no {MANAGER}")
    manager, pointer = wire.new(), wire.new()
    text = MANAGER.encode() + b"\0"
    wire.send(REGISTRY, 0, struct.pack("=II", wire.names[MANAGER][0], len(text)) + text.ljust((len(text) + 3) // 4 * 4, b"\0")
              + struct.pack("=II", 1, manager))
    wire.send(manager, 0, struct.pack("=II", 0, pointer))
    wire.settle()
    print("ready", flush=True)
    for line in sys.stdin:
        x, y = map(int, line.split())
        wire.send(pointer, 1, struct.pack("=IIIII", int(time.monotonic() * 1000) & 0xFFFFFFFF, x, y, width, height))
        wire.send(pointer, 4)
        wire.settle()
        print("ok", flush=True)


if __name__ == "__main__":
    main()
