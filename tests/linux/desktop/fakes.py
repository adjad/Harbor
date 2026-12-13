"""Stand-ins for the desktop's programs and buses, so these tests run on any computer."""
from __future__ import annotations

import contextlib
import json

from service.linux import bus as real_bus
from service.linux.bus import BusError
from service.linux.desktop import proc
from service.linux.desktop.session import Session


def session(desktop="sway", *, wayland=True, runtime_dir="/run/user/1000") -> Session:
    return Session(desktop=desktop, wayland=wayland, x11=not wayland, runtime_dir=runtime_dir)


class Programs:
    """Replaces proc.run, proc.serve and proc.which. `answers` maps an argv prefix (a tuple) to
    a Result, a string (its output) or a function of (argv, stdin); the longest prefix wins.
    A program is installed when some answer starts with it, or when it is in `installed`."""

    def __init__(self, monkeypatch, answers=None, installed=()):
        self.answers = dict(answers or {})
        self.installed = set(installed)
        self.calls: list[list[str]] = []
        self.stdin: list = []
        monkeypatch.setattr(proc, "run", self._run)
        monkeypatch.setattr(proc, "serve", self._run)
        monkeypatch.setattr(proc, "which", self._which)

    def _which(self, program):
        known = self.installed | {prefix[0] for prefix in self.answers}
        return f"/usr/bin/{program}" if program in known else ""

    def _run(self, argv, *, stdin=None, timeout=0, env=None, clean_env=None):
        assert isinstance(argv, list) and all(type(a) is str for a in argv), argv
        assert env is None or clean_env is None, argv
        self.calls.append(list(argv))
        self.stdin.append(stdin)
        plain = [argv[0].rsplit("/", 1)[-1], *argv[1:]]
        for size in range(len(plain), 0, -1):
            if (answer := self.answers.get(tuple(plain[:size]))) is not None:
                if callable(answer):
                    answer = answer(plain, stdin)
                if isinstance(answer, str):
                    answer = proc.Result(0, answer, raw=answer.encode())
                return answer
        return proc.Result(127, err=f"{plain[0]}: not found")


class FakeBus:
    """Properties and methods by address. `props[(dest, path, interface)]` is a dict;
    `methods[(dest, interface, method)]` is a value tuple, an exception or a function of
    (path, args). `signals` is what wait() hands out, in order."""

    unique_name = ":1.42"

    def __init__(self, props=None, methods=None, names=(), activatable=(), signals=()):
        self.props = dict(props or {})
        self.methods = dict(methods or {})
        self.owned = set(names) | {k[0] for k in self.props} | {k[0] for k in self.methods}
        self.activatable = set(activatable)
        self.signals = list(signals)
        self.calls: list[tuple] = []
        self.sets: list[tuple] = []
        self.owners: dict[str, str] = {}
        self.listened: list[str] = []

    def call(self, dest, path, interface, method, sig="", args=(), timeout=5.0):
        self.calls.append((dest, path, interface, method, sig, tuple(args)))
        answer = self.methods.get((dest, interface, method))
        if answer is None:
            raise BusError("org.freedesktop.DBus.Error.UnknownMethod", f"no {method} on {dest}")
        if callable(answer):
            answer = answer(path, tuple(args))
        if isinstance(answer, Exception):
            raise answer
        return tuple(answer)

    def get(self, dest, path, interface, prop, timeout=5.0):
        return self.get_all(dest, path, interface, need=prop)[prop]

    def get_all(self, dest, path, interface, timeout=5.0, need=None):
        found = self.props.get((dest, path, interface))
        if found is None or (need is not None and need not in found):
            raise BusError("org.freedesktop.DBus.Error.UnknownProperty", f"no {need} on {dest}{path}")
        return dict(found)

    def set(self, dest, path, interface, prop, sig, value, timeout=5.0):
        self.get(dest, path, interface, prop)
        self.sets.append((dest, path, interface, prop, sig, value))
        self.props[(dest, path, interface)][prop] = value

    def names(self):
        return sorted(self.owned)

    def has(self, name, *, activatable=False):
        return name in self.owned or (activatable and name in self.activatable)

    def owner(self, name):
        if name not in self.owned:
            raise BusError("org.freedesktop.DBus.Error.NameHasNoOwner", f"nobody holds {name}")
        return self.owners.get(name, ":1.9")

    @contextlib.contextmanager
    def incoming(self, *, sender, **_rule):
        """Like the real one: only what `sender` sent is handed out, the rest is dropped."""
        self.listened.append(sender)

        def wait(timeout):
            while self.signals:
                said = self.signals.pop(0)
                if said[0] == sender:
                    return said
            return None
        yield wait

    portal = real_bus.Bus.portal
    portal_call = real_bus.Bus.portal_call
    portal_get = real_bus.Bus.portal_get
    _portal_request = real_bus.Bus._portal_request

    def _ask_portal(self, question, limit):
        """The portal's program without the program; what it is told and answers stays JSON."""
        answer = real_bus.answer_portal(json.loads(json.dumps(question)), self)
        return real_bus._portal_value(json.loads(json.dumps(answer)))


def use_buses(monkeypatch, session=None, system=None):
    """Make bus.connect() hand out these; a missing one is a bus that isn't there."""
    given = {"session": session, "system": system}

    @contextlib.contextmanager
    def connect(which="session", **_options):
        if given[which] is None:
            raise BusError("", f"the {which} D-Bus is not reachable")
        yield given[which]

    monkeypatch.setattr(real_bus, "connect", connect)
