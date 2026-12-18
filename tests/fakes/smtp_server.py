"""An SMTP server for tests: it keeps what it is given and can be told to misbehave.

It listens on 127.0.0.1 only and delivers nothing. `authority` makes a throwaway certificate
authority and a certificate for "localhost" with the openssl command, so no key is ever kept
in the repository.
"""
from __future__ import annotations

import base64
import shutil
import socket
import ssl
import subprocess
import threading
from pathlib import Path

from tests.fakes.loopback import listen

USER, PASSWORD = "robin@example.test", "invented-app-password"


def have_openssl() -> bool:
    return shutil.which("openssl") is not None


def authority(folder: Path, name: str = "ca") -> tuple[str, str, str]:
    """(authority certificate, server certificate, server key) as file paths."""
    folder.mkdir(parents=True, exist_ok=True)
    ca_key, ca, key, request, cert, extra = (str(folder / f"{name}{end}") for end in (
        "-ca.key", "-ca.pem", "-server.key", "-server.csr", "-server.pem", "-extra.cnf"))
    Path(extra).write_text(
        "[req]\ndistinguished_name=dn\n[dn]\n"
        "[ca]\nbasicConstraints=critical,CA:TRUE\nkeyUsage=critical,keyCertSign,cRLSign\nsubjectKeyIdentifier=hash\n"
        "[server]\nbasicConstraints=CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\n"
        "extendedKeyUsage=serverAuth\nsubjectAltName=DNS:localhost\nsubjectKeyIdentifier=hash\n"
        "authorityKeyIdentifier=keyid\n", encoding="utf-8")

    def run(*arguments: str) -> None:
        subprocess.run(["openssl", *arguments], check=True, capture_output=True, timeout=60)
    run("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", ca_key, "-out", ca, "-days", "2",
        "-subj", "/CN=Harbor test authority", "-config", extra, "-extensions", "ca")
    run("req", "-newkey", "rsa:2048", "-nodes", "-keyout", key, "-out", request, "-subj", "/CN=localhost",
        "-config", extra)
    run("x509", "-req", "-in", request, "-CA", ca, "-CAkey", ca_key, "-set_serial", "2", "-days", "2",
        "-out", cert, "-extfile", extra, "-extensions", "server")
    return ca, cert, key


class SmtpServer:
    """`with SmtpServer(cert, key) as server:` then read `server.messages`.

    Faults, set as attributes before connecting:
      starttls=False             never offers encryption
      answers={"DATA": "451 x"}  a fixed answer to a command ("RCPT <address>" for one person)
      after_data="250 ok"        what it says once it holds the message; None hangs up instead
      hold_after_data            an Event it waits for before that answer
      hold_before={"RCPT": Event} waits before answering that command
    """

    def __init__(self, cert: str, key: str, *, implicit: bool = False, starttls: bool = True, size: int = 0):
        self.implicit, self.starttls, self.size = implicit, starttls, size
        self.answers: dict[str, str] = {}
        self.after_data: str | None = "250 2.0.0 queued"
        self.hold_after_data: threading.Event | None = None
        self.hold_before: dict[str, threading.Event] = {}
        self.messages: list[dict] = []
        self.commands: list[str] = []           # verbs only, with the addresses; never a password
        self.greetings: list[str] = []          # each EHLO or HELO line as the client sent it
        self.plain_auth = False                 # a sign-in was tried without encryption
        self.sessions = 0
        self._trust = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self._trust.load_cert_chain(cert, key)
        self._listener = listen()
        self.port = self._listener.getsockname()[1]
        self._open: set[socket.socket] = set()
        self.sockets: dict[int, socket.socket] = {}    # each session's current socket
        self._closing = False
        self._thread = threading.Thread(target=self._accept, daemon=True)

    def __enter__(self) -> SmtpServer:
        self._thread.start()
        return self

    def __exit__(self, *_exc) -> None:
        self._closing = True
        for event in (self.hold_after_data, *self.hold_before.values()):
            if event is not None:
                event.set()
        # A blocked accept() is not woken by close() on Linux, so it is given a visitor.
        try:
            socket.create_connection(("127.0.0.1", self.port), 1).close()
        except OSError:
            pass
        self._listener.close()
        for sock in list(self._open):
            sock.close()
        self._thread.join(5)

    def _accept(self) -> None:
        while not self._closing:
            try:
                sock, _peer = self._listener.accept()
            except OSError:
                return
            if self._closing:
                sock.close()
                return
            self.sessions += 1
            threading.Thread(target=self._serve, args=(sock,), daemon=True).start()

    def _serve(self, sock: socket.socket) -> None:
        sock.settimeout(20)
        self._open.add(sock)
        self.sockets[threading.get_ident()] = sock
        try:
            if self.implicit:
                sock = self._wrap(sock)
            self._talk(sock)
        except (OSError, ValueError):
            pass
        finally:
            # close() alone leaves the connection up while a reader made from it exists.
            sock = self.sockets.pop(threading.get_ident())
            self._open.discard(sock)
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            sock.close()

    def _wrap(self, sock: socket.socket) -> ssl.SSLSocket:
        wrapped = self._trust.wrap_socket(sock, server_side=True)
        self._open.discard(sock)
        self._open.add(wrapped)
        self.sockets[threading.get_ident()] = wrapped
        return wrapped

    def _talk(self, sock: socket.socket) -> None:
        stream = sock.makefile("rb")

        def say(line: str) -> None:
            sock.sendall(line.encode() + b"\r\n")
        say("220 localhost test server")
        sender, recipients = "", []
        while line := stream.readline():
            text = line.decode("utf-8", "replace").rstrip("\r\n")
            verb = text.split(" ", 1)[0].upper()
            address = text[text.find("<") + 1:text.rfind(">")] if "<" in text else ""
            self.commands.append(f"{verb} {address}".strip())
            if verb in self.hold_before:
                self.hold_before[verb].wait(20)
            fixed = self.answers.get(f"{verb} {address}") or self.answers.get(verb)
            if fixed:
                say(fixed)
                continue
            if verb in ("EHLO", "HELO"):
                self.greetings.append(text)
                encrypted = isinstance(sock, ssl.SSLSocket)
                offers = ["localhost"]
                if self.starttls and not encrypted:
                    offers.append("STARTTLS")
                offers.append("AUTH PLAIN LOGIN")
                if self.size:
                    offers.append(f"SIZE {self.size}")
                for offer in offers[:-1]:
                    say(f"250-{offer}")
                say(f"250 {offers[-1]}")
            elif verb == "STARTTLS":
                say("220 go ahead")
                stream.close()
                sock = self._wrap(sock)
                stream = sock.makefile("rb")
            elif verb == "AUTH":
                if not isinstance(sock, ssl.SSLSocket):
                    self.plain_auth = True
                given = text.split(" ")
                if given[1].upper() == "PLAIN" and len(given) == 3:
                    _zone, user, password = base64.b64decode(given[2]).decode().split("\0")
                else:
                    say("504 not offered")
                    continue
                say("235 welcome" if (user, password) == (USER, PASSWORD) else "535 no")
            elif verb == "MAIL":
                sender, recipients = address, []
                say("250 ok")
            elif verb == "RCPT":
                recipients.append(address)
                say("250 ok")
            elif verb == "DATA":
                say("354 go on")
                lines = []
                while (row := stream.readline()) not in (b".\r\n", b""):
                    lines.append(row[1:] if row.startswith(b".") else row)
                if row == b"":
                    return                      # cut off before the end: not a message
                self.messages.append({"from": sender, "to": recipients, "data": b"".join(lines)})
                if self.hold_after_data is not None:
                    self.hold_after_data.wait(20)
                if self.after_data is None:
                    return
                say(self.after_data)
            elif verb == "QUIT":
                say("221 bye")
                return
            else:
                say("250 ok")
