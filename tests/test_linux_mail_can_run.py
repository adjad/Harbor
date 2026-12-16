"""Whether Linux mail could send or change mail now (executors.ready), from what tools() last
found: service/linux/features/mail.py CHECKS, registered by service/providers/mail/executor.py.
Invented accounts only; nothing is sent."""
from __future__ import annotations

import importlib.util
import threading
from pathlib import Path

import pytest

from service import hostplatform
from service.linux import executors
from service.providers.mail import accounts, executor, reader
from service.providers.mail.base import MODIFY, READ, SEND, Account

_SPEC = importlib.util.spec_from_file_location(
    "linux_mail_feature_can_run", Path(__file__).resolve().parents[1] / "service/linux/features/mail.py")
mail = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(mail)

SENDING = ("send_email", "prepare_email_reply", "reply_to_email", "forward_email")
CHANGING = ("archive_email", "mark_email_read", "flag_email")


@pytest.fixture
def linux(monkeypatch):
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    for name in ("_handlers", "_checks"):
        monkeypatch.setattr(executors, name, {})
    monkeypatch.setattr(executors, "_unsure", set())
    monkeypatch.setattr(reader, "locked", lambda: {})
    monkeypatch.setattr(mail, "_could", {})
    monkeypatch.setattr(mail, "_turns", [0, 0])
    executor.register(mail.CHECKS)


def account(*capabilities, name="a@example.test", expired=False) -> Account:
    return Account(name, "imap", frozenset(capabilities), auth_expired=expired)


def found(monkeypatch, *have: Account) -> None:
    monkeypatch.setattr(accounts, "everyone", lambda: {a.address: a for a in have})
    mail.tools()


def ready() -> set[str]:
    return {kind for kind in executor.HANDLERS if executors.ready(None, kind)}


def test_every_executor_has_a_check():
    assert set(mail.RUNS_AS) == set(executor.HANDLERS) == set(mail.CHECKS)
    assert set(mail.RUNS_AS.values()) <= set(mail.TOOLS)


def test_nothing_runs_before_tools_has_answered(linux):
    assert ready() == set()


def test_a_full_account_can_send_and_change(linux, monkeypatch):
    found(monkeypatch, account(READ, SEND, MODIFY))
    assert ready() == set(executor.HANDLERS)


def test_reading_only_runs_nothing(linux, monkeypatch):
    found(monkeypatch, account(READ))
    assert ready() == set()


def test_sending_without_changing(linux, monkeypatch):
    found(monkeypatch, account(READ, SEND))
    assert ready() == set(SENDING)


def test_nothing_connected_or_expired_runs_nothing(linux, monkeypatch):
    found(monkeypatch)
    assert ready() == set()
    found(monkeypatch, account(READ, SEND, MODIFY, expired=True))
    assert ready() == set()


def test_a_locked_store_runs_nothing(linux, monkeypatch):
    """A Google account whose sign-in can't be opened is missing from everyone()."""
    monkeypatch.setattr(reader, "locked", lambda: {"g@example.test": "Your keyring is locked."})
    found(monkeypatch)
    assert ready() == set()


def test_it_follows_the_newest_answer(linux, monkeypatch):
    found(monkeypatch, account(READ, SEND, MODIFY))
    found(monkeypatch)
    assert ready() == set()
    found(monkeypatch, account(READ, SEND))
    assert ready() == set(SENDING)


def test_a_failed_answer_runs_nothing(linux, monkeypatch):
    found(monkeypatch, account(READ, SEND, MODIFY))

    def broken():
        raise OSError("the accounts file can't be read")
    monkeypatch.setattr(accounts, "everyone", broken)
    with pytest.raises(OSError):
        mail.tools()
    assert ready() == set()


def test_the_check_opens_nothing(linux, monkeypatch):
    """It runs on the event loop: no store, file or network, only what tools() found."""
    found(monkeypatch, account(READ, SEND, MODIFY))

    def opened(*_args, **_kwargs):
        raise AssertionError("a check opened something")
    monkeypatch.setattr(accounts, "everyone", opened)
    monkeypatch.setattr(accounts, "_read", opened)
    monkeypatch.setattr(reader, "locked", opened)
    assert ready() == set(executor.HANDLERS)


def test_an_older_answer_that_ends_last_is_not_kept(linux, monkeypatch):
    """Two reads at once: the one begun first, with the accounts as they were, ends last."""
    old_begun, old_go = threading.Event(), threading.Event()
    have = {"now": [account(READ, SEND, MODIFY)]}

    def everyone():
        seen = list(have["now"])
        if threading.current_thread().name == "older":
            old_begun.set()
            assert old_go.wait(5)
        return {a.address: a for a in seen}
    monkeypatch.setattr(accounts, "everyone", everyone)
    older = threading.Thread(target=mail.tools, name="older")
    older.start()
    assert old_begun.wait(5)
    have["now"] = []                    # disconnected, and read again
    mail.tools()
    old_go.set()
    older.join(5)
    assert not older.is_alive()
    assert ready() == set()


def test_registering_again_with_the_same_checks_is_allowed(linux):
    for kind in CHANGING:               # the sends wrap their handler, so these are the ones that can
        executors.register(kind, executor.HANDLERS[kind], can_run=mail.CHECKS[kind])
    with pytest.raises(ValueError):
        executors.register("archive_email", executor.HANDLERS["archive_email"], can_run=lambda: True)


def test_without_checks_being_there_is_enough(monkeypatch):
    """Tests and callers that register no checks keep the old answer."""
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    for name in ("_handlers", "_checks"):
        monkeypatch.setattr(executors, name, {})
    executor.register()
    assert ready() == set(executor.HANDLERS)


def test_a_mac_is_untouched(monkeypatch):
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)

    class Hub:
        has_subscribers = True
    assert executors.ready(Hub(), "send_email") is True
    Hub.has_subscribers = False
    assert executors.ready(Hub(), "send_email") is False


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
