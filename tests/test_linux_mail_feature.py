"""Which mail tools Harbor offers on Linux, by what is connected (service/linux/features/mail.py)."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from service.providers.mail import accounts, reader
from service.providers.mail.base import MODIFY, READ, SEND, Account

_SPEC = importlib.util.spec_from_file_location(
    "linux_mail_feature", Path(__file__).resolve().parents[1] / "service/linux/features/mail.py")
mail = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(mail)


def connected(monkeypatch, *found: Account):
    monkeypatch.setattr(accounts, "everyone", lambda: {a.address: a for a in found})
    return mail.tools()


def account(*capabilities, name="a@example.test", expired=False) -> Account:
    return Account(name, "imap", frozenset(capabilities), auth_expired=expired)


def working(states) -> set[str]:
    return {name for name, why in states.items() if not why}


def test_nothing_connected(monkeypatch):
    states = connected(monkeypatch)
    assert working(states) == {"draft_email"}, "a draft opens in the person's own mail app"
    assert set(states.values()) == {"", mail._CONNECT}
    assert mail.doctor()[0][1] == "missing"


def test_a_locked_account_is_not_called_missing(monkeypatch):
    monkeypatch.setattr(reader, "locked", lambda: {"g@example.test": "Your keyring is locked."})
    states = connected(monkeypatch)
    assert set(states.values()) == {"", "Your keyring is locked."} and mail.doctor() == [
        ("Mail", "limited", "Your keyring is locked.")]
    connected(monkeypatch, account(READ, SEND))
    assert mail.doctor()[0][1] == "limited" and "g@example.test can't be opened" in mail.doctor()[0][2]


def test_a_full_account(monkeypatch):
    states = connected(monkeypatch, account(READ, SEND, MODIFY))
    assert working(states) == set(states) and mail.doctor()[0][1] == "ok"


def test_a_read_only_account(monkeypatch):
    states = connected(monkeypatch, account(READ))
    assert working(states) == {*mail.READS, "draft_email"}
    assert states["send_email"] == mail._NO_SENDING and states["email_triage"] == mail._NO_CHANGES
    assert mail.doctor()[0][1] == "limited"


def test_an_expired_account_keeps_its_saved_mail_but_never_sends(monkeypatch):
    states = connected(monkeypatch, account(READ, SEND, MODIFY, expired=True))
    assert working(states) == {*mail.READS, "draft_email"} and states["reply_to_email"] == mail._RECONNECT
    states = connected(monkeypatch, account(READ, SEND, MODIFY, expired=True), account(READ, name="b@example.test"))
    assert states["send_email"] == mail._NO_SENDING


def test_every_tool_named_is_one_harbor_has():
    import service.tools  # noqa: F401 - registers every tool
    from service.tools.registry import REGISTRY
    assert set(mail.tools()) <= set(REGISTRY)


def test_each_tool_names_the_executors_it_needs():
    """service/linux/capabilities.py reads TOOLS from the file's text, so it must be plain values."""
    import ast
    from pathlib import Path
    from service.linux.features import contacts
    from service.providers.mail import executor
    for module in (mail, contacts):
        tree = ast.parse(Path(module.__file__).read_text())
        written = next(node.value for node in tree.body if isinstance(node, ast.Assign) and node.targets[0].id == "TOOLS")
        assert ast.literal_eval(written) == module.TOOLS and set(module.TOOLS) == set(module.tools())
    needed = {kind for tool, kinds in mail.TOOLS.items() if tool != "draft_email" for kind in kinds}
    assert needed == set(executor.HANDLERS) and "draft_email" not in executor.HANDLERS


@pytest.mark.parametrize("word", ["notch", "Mac", "System Settings", "Apple", "Keychain", "Mail.app"])
def test_the_wording_is_for_this_computer(word):
    text = Path(_SPEC.origin).read_text(encoding="utf-8")
    assert word not in text
