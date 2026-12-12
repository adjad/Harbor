"""Connecting and removing contacts in Settings on Linux (service/providers/contacts/connect.py)
and the contacts feature (service/linux/features/contacts.py). Invented accounts; no network."""
from __future__ import annotations

import asyncio
import importlib.util
import sys
import types
from pathlib import Path

import pytest

from service.providers.contacts import carddav, connect, sync
from service.providers.contacts.base import ContactsError, Person
from tests.fakes import carddav_server as fake

URL, KEY = "https://dav.example.org/dav/", ("com.harbor.caldav", "carddav:sam@dav.example.org")
_SPEC = importlib.util.spec_from_file_location(
    "linux_contacts_feature", Path(__file__).resolve().parents[1] / "service/linux/features/contacts.py")
feature = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(feature)


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def world(monkeypatch, tmp_path):
    vault = fake.install_fake_secrets(monkeypatch)
    monkeypatch.setattr(sync, "config_path", lambda: tmp_path / "contacts.json")
    monkeypatch.setattr(sync, "_sync", None)
    monkeypatch.setattr(sync, "_instances", {})

    async def read(self):
        if vault.get(KEY) != fake.PASSWORD:
            raise ContactsError("The server didn't accept that password.", "auth")
        return [Person(uid="1", source=self.id, name="Ann Lee")]
    monkeypatch.setattr(carddav.CardDavSource, "read", read)
    return vault


class Registry(types.ModuleType):
    """service/setup/connections.py as far as the rows use it."""
    class Refused(Exception):
        def __init__(self, status, message):
            super().__init__(message)
            self.status = status

    def __init__(self):
        super().__init__("service.setup.connections")
        self.kinds = {}

    @staticmethod
    def _record(**values):
        return types.SimpleNamespace(**values)

    def Field(self, id, label, kind="text", **rest):
        return self._record(id=id, label=label, kind=kind, **rest)

    def Account(self, id, label, state="ok", detail=""):
        return self._record(id=id, label=label, state=state, detail=detail)

    def Result(self, state="ok", detail=""):
        return self._record(state=state, detail=detail)

    def Kind(self, **values):
        return self._record(**values)

    def register(self, kind):
        self.kinds[kind.id] = kind


@pytest.fixture
def rows(world, monkeypatch):
    made = Registry()
    package = types.ModuleType("service.setup")
    package.__path__ = []
    package.connections = made
    monkeypatch.setitem(sys.modules, "service.setup", package)
    monkeypatch.setitem(sys.modules, "service.setup.connections", made)
    monkeypatch.setattr(sys.modules["service"], "setup", package, raising=False)
    connect.register()
    return made.kinds


def test_a_mistyped_password_keeps_the_one_that_worked(world):
    run(sync.connect_carddav(URL, "sam", fake.PASSWORD))
    with pytest.raises(ContactsError):
        run(sync.connect_carddav(URL, "sam", "mistyped"))
    assert world[KEY] == fake.PASSWORD and len(sync._read_config()) == 1


def test_a_first_wrong_password_is_not_kept(world):
    with pytest.raises(ContactsError):
        run(sync.connect_carddav(URL, "sam", "mistyped"))
    assert not world and not sync._read_config()


def test_disconnecting_deletes_the_password_and_the_people(world):
    source_id = run(sync.connect_carddav(URL, "sam", fake.PASSWORD))
    holder = sync.instance()
    holder._good[source_id], holder._status[source_id] = [Person(uid="1", source=source_id, name="Ann")], None
    run(sync.disconnect(source_id))
    assert not world and source_id not in sync._read_config()
    assert source_id not in holder._good and source_id not in holder._status
    with pytest.raises(ContactsError):
        run(sync.disconnect(source_id))


def test_a_password_that_cannot_be_deleted_is_said(world, monkeypatch):
    source_id = run(sync.connect_carddav(URL, "sam", fake.PASSWORD))
    secrets = sys.modules["service.linux.secrets"]

    async def locked(*_a):
        raise secrets.SecretsLocked("locked")
    monkeypatch.setattr(secrets, "adelete", locked)
    with pytest.raises(ContactsError, match="password couldn't be deleted"):
        run(sync.disconnect(source_id))
    assert source_id not in sync._read_config()


def test_the_rows_connect_show_and_remove(rows, world, tmp_path):
    dav, folder = rows["carddav"], rows["contacts_folder"]
    wrong = run(dav.start({"url": URL, "username": "sam", "password": "mistyped"}, None))
    assert wrong.state == "retry" and "mistyped" not in wrong.detail
    assert run(dav.start({"url": URL, "username": "sam", "password": fake.PASSWORD, "title": "Work"}, None)).state == "ok"
    [row] = dav.accounts()
    assert (row.label, row.state) == ("Work", "working") and folder.accounts() == []
    sync.instance()._status[row.id] = sync.SourceStatus(row.id, "Work", ok=True, count=1)
    assert dav.accounts()[0].detail == "1 contact"
    run(dav.remove(row.id))
    assert dav.accounts() == []
    with pytest.raises(Registry.Refused):
        run(dav.remove(row.id))
    assert run(folder.start({"path": str(tmp_path / "missing")}, None)).state == "retry"
    assert run(folder.start({"path": str(tmp_path)}, None)).state == "ok" and len(folder.accounts()) == 1


def test_the_feature(world):
    import service.tools  # noqa: F401 - registers every tool
    from service.tools.registry import REGISTRY
    assert set(feature.tools()) == set(feature.TOOLS) <= set(REGISTRY) and set(feature.tools().values()) == {""}
    assert feature.doctor() == [("Contacts", "ok", "Not read yet.")]
    holder = sync.instance()
    holder._status["a"] = sync.SourceStatus("a", "Harbor", ok=True, count=2)
    assert feature.doctor()[0][1:] == ("ok", "2 contacts read.")
    holder._status["b"] = sync.SourceStatus("b", "Work", error="It didn't answer.")
    assert feature.doctor()[0][1:] == ("limited", "2 contacts read. Work: It didn't answer.")
