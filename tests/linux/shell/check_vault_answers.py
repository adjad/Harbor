"""Nothing but the vault question's own two buttons answers it, and nothing but the unlock box unlocks
the vault: not the tray, not `harbor ctl`.

Needs GTK, so it runs on Linux CI with the other check_*.py files."""
from __future__ import annotations

import sys
from pathlib import Path
from unittest import mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "linux"))

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")

from harbor_shell.card import ctl  # noqa: E402
from harbor_shell.card.app import ACTIONS, App  # noqa: E402


def answered(app) -> list:
    return [c for c in app.service.restart.call_args_list
            if c.kwargs.get("vault") is not None or c.kwargs.get("unlock") is not None]


def test_the_trays_start_harbor_again_passes_no_answer():
    app = mock.MagicMock()
    App._chosen(app, "restart")
    assert app.service.restart.call_count == 1 and answered(app) == []
    assert set(app.service.restart.call_args.kwargs) == set(), "no download, no vault answer, no unlock"


@pytest.mark.parametrize("what", ACTIONS)
def test_no_harbor_ctl_command_answers_the_vault(what):
    app = mock.MagicMock()
    App.act(app, what)
    assert answered(app) == []
    assert set(ctl.COMMANDS) - {"quit"} == set(ACTIONS), "a new command needs a look here"
