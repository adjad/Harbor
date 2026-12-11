"""The Linux keyring interface (service/linux/secrets.py), held in memory for one test."""
from __future__ import annotations

import importlib
import sys
import types


class Keyring(types.ModuleType):
    class SecretsError(Exception):
        pass

    class SecretsLocked(SecretsError):
        pass

    class SecretsUnavailable(SecretsError):
        pass

    def __init__(self):
        super().__init__("service.linux.secrets")
        self.held: dict[tuple[str, str], str] = {}
        self.problem: Exception | None = None       # raised by every call while set

    def account_for(self, kind: str, address: str) -> str:
        return f"{kind}:{address}"

    def get(self, service: str, account: str, *, prompt: bool = False) -> str | None:
        if self.problem:
            raise self.problem
        return self.held.get((service, account))

    def set(self, service: str, account: str, value: str, label: str = "") -> None:
        if self.problem:
            raise self.problem
        self.held[(service, account)] = value

    def delete(self, service: str, account: str) -> None:
        if self.problem:
            raise self.problem
        self.held.pop((service, account), None)


def install(monkeypatch) -> Keyring:
    made = Keyring()
    try:
        package = importlib.import_module("service.linux")
    except ModuleNotFoundError:
        import service
        package = types.ModuleType("service.linux")
        package.__path__ = []
        monkeypatch.setitem(sys.modules, "service.linux", package)
        monkeypatch.setattr(service, "linux", package, raising=False)
    monkeypatch.setitem(sys.modules, "service.linux.secrets", made)
    monkeypatch.setattr(package, "secrets", made, raising=False)
    return made
