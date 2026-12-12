"""Account servers on loopback with one invented person: IMAP, SMTP, CalDAV and CardDAV."""
from __future__ import annotations

import base64
import os
from pathlib import Path
import getpass
import shutil
import socketserver
import threading

from . import Child, free_port, need, port_open, wait_for

USER, PASSWORD = "robin@example.test", "invented-password"


class Dovecot:
    """IMAP on ``port``. Mail lives in ``maildir`` (drop files in new/).

    Without TLS, unless ``tls`` gives (certificate file, key file): then ``port`` offers
    STARTTLS and refuses a password before it, and ``tls_port`` starts encrypted."""

    def __init__(self, folder: Path, tls: tuple[str, str] | None = None):
        need("doveconf")
        binary = shutil.which("dovecot") or "/usr/sbin/dovecot"
        self.user, self.password, self.port = USER, PASSWORD, free_port()
        base, me = folder / "dovecot", getpass.getuser()
        self.maildir = base / "mail"
        self.tls_port = free_port() if tls else 0
        security = (f"ssl = required\nssl_cert = <{tls[0]}\nssl_key = <{tls[1]}\ndisable_plaintext_auth = yes" if tls
                    else "ssl = no\ndisable_plaintext_auth = no")
        for name in ("run", "mail/cur", "mail/new", "mail/tmp"):
            (base / name).mkdir(parents=True, exist_ok=True)
        config = base / "dovecot.conf"
        config.write_text(f"""
protocols = imap
base_dir = {base}/run
state_dir = {base}/run
log_path = {base}/dovecot.log
{security}
default_internal_user = {me}
default_login_user = {me}
default_internal_group =
mail_location = maildir:{self.maildir}
first_valid_uid = 0
passdb {{
  driver = static
  args = password={PASSWORD}
}}
userdb {{
  driver = static
  args = uid={os.getuid()} gid={os.getgid()} home={base}
}}
namespace inbox {{
  inbox = yes
  mailbox Drafts {{
    special_use = \\Drafts
    auto = create
  }}
  mailbox Sent {{
    special_use = \\Sent
    auto = create
  }}
  mailbox Trash {{
    special_use = \\Trash
    auto = create
  }}
}}
service imap-login {{
  chroot =
  inet_listener imap {{
    address = 127.0.0.1
    port = {self.port}
  }}
  inet_listener imaps {{
    address = 127.0.0.1
    port = {self.tls_port}
    ssl = yes
  }}
}}
service anvil {{
  chroot =
}}
""")
        log = base / "dovecot.log"
        log.touch()
        self._child = Child([binary, "-F", "-c", config], log=base / "start.log")
        try:
            wait_for(lambda: port_open(self.port), "dovecot", self._child.process, base / "start.log")
        except RuntimeError as error:
            raise RuntimeError(f"{error}\n{log.read_text(errors='replace')[-3000:]}") from None

    def deliver(self, message: bytes, name: str) -> None:
        """Put one RFC 5322 message in the inbox, as a mail server would."""
        staged = self.maildir / "tmp" / name
        staged.write_bytes(message)
        staged.rename(self.maildir / "new" / name)

    def stop(self) -> None:
        self._child.stop()


class SmtpSink:
    """Accepts mail and keeps it in ``messages``; nothing leaves this machine."""

    def __init__(self):
        self.user, self.password = USER, PASSWORD
        self.messages: list[dict] = []
        sink = self

        class Session(socketserver.StreamRequestHandler):
            def say(self, line: str) -> None:
                self.wfile.write(line.encode() + b"\r\n")

            def login(self, token: str) -> None:
                if not token:
                    self.say("334 ")
                    token = self.rfile.readline().decode().strip()
                try:
                    _, user, password = base64.b64decode(token).decode().split("\0")
                except ValueError:
                    return self.say("501 bad credentials")
                good = (user, password) == (sink.user, sink.password)
                self.ready = good
                self.say("235 ok" if good else "535 wrong name or password")

            def handle(self) -> None:
                self.ready, sender, to = False, "", []
                self.say("220 test")
                while line := self.rfile.readline():
                    text = line.decode(errors="replace").strip()
                    verb = text.upper()
                    if verb.startswith("EHLO"):
                        self.say("250-test")
                        self.say("250 AUTH PLAIN")
                    elif verb.startswith("AUTH PLAIN"):
                        self.login(text[10:].strip())
                    elif verb.startswith("QUIT"):
                        return self.say("221 bye")
                    elif verb.startswith(("HELO", "NOOP", "RSET")):
                        self.say("250 ok")
                    elif not self.ready:
                        self.say("530 sign in first")
                    elif verb.startswith("MAIL FROM:"):
                        sender, to = text[10:], []
                        self.say("250 ok")
                    elif verb.startswith("RCPT TO:"):
                        to.append(text[8:].strip().strip("<>"))
                        self.say("250 ok")
                    elif verb == "DATA":
                        self.say("354 go on")
                        data = b""
                        while (part := self.rfile.readline()) and part != b".\r\n":
                            data += part[1:] if part.startswith(b"..") else part
                        sink.messages.append({"from": sender.split()[0].strip("<>"), "to": to,
                                              "data": data})
                        self.say("250 kept")
                    else:
                        self.say("502 not here")

        self._server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Session)
        self._server.daemon_threads = True
        self.port = self._server.server_address[1]
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()


class Radicale:
    """CalDAV and CardDAV at ``url``; any collection can be made under /robin@example.test/."""

    def __init__(self, folder: Path):
        need("radicale")
        self.user, self.password, port = USER, PASSWORD, free_port()
        base = folder / "radicale"
        base.mkdir()
        (base / "users").write_text(f"{USER}:{PASSWORD}\n")
        config = base / "config"
        config.write_text(f"""
[server]
hosts = 127.0.0.1:{port}
[auth]
type = htpasswd
htpasswd_filename = {base}/users
htpasswd_encryption = plain
[storage]
filesystem_folder = {base}/collections
""")
        log = base / "radicale.log"
        self.url = f"http://127.0.0.1:{port}/"
        self._child = Child(["radicale", "--config", config], log=log)
        wait_for(lambda: port_open(port), "radicale", self._child.process, log)

    def stop(self) -> None:
        self._child.stop()
