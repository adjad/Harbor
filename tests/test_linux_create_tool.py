"""create_tool on Linux: the folders a new tool may reach are the person's own, on the card and in
the tool alike, when "~/Downloads" is called something else on this computer. Invented homes only."""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from service import hostplatform
from service.linux import dirs


@pytest.fixture
def french(tmp_path, monkeypatch):
    home = tmp_path / "home" / "ana"
    (home / ".config").mkdir(parents=True)
    (home / ".config" / "user-dirs.dirs").write_text('XDG_DOWNLOAD_DIR="$HOME/Téléchargements"\n')
    (home / "Téléchargements" / "Factures").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    return home


def test_each_folder_in_a_list_is_the_person_s_own(french):
    real = french / "Téléchargements"
    given = {"name": "count_invoices", "read_scopes": ["~/Downloads", "~/Downloads/Factures/", "/etc", 3],
             "write_scopes": ["~/Downloads/out", "~/Documents"]}
    moved = dirs.in_args("create_tool", given)
    assert moved["read_scopes"] == [str(real), str(real) + "/Factures/", "/etc", 3]
    assert moved["write_scopes"] == [str(real) + "/out", "~/Documents"]
    assert given["read_scopes"][0] == "~/Downloads"            # the model's own call is not changed
    assert moved["name"] == "count_invoices"


def test_one_folder_as_text_is_the_person_s_own_too(french):
    moved = dirs.in_args("create_tool", {"name": "x", "read_scopes": "~/Downloads"})
    assert moved["read_scopes"] == str(french / "Téléchargements")


@pytest.mark.parametrize("args", [
    {"name": "x"}, {"name": "x", "read_scopes": []}, {"name": "x", "read_scopes": ["/etc", "~/Documents"]},
    {"name": "x", "read_scopes": [None, 3, {"a": "~/Downloads"}]}, {"name": "x", "read_scopes": {"~/Downloads": 1}}])
def test_nothing_to_change_is_left_as_it_came(french, args):
    assert dirs.in_args("create_tool", args) is args


def test_where_the_english_folder_is_there_it_stays(french):
    (french / "Downloads").mkdir()
    args = {"name": "x", "read_scopes": ["~/Downloads"]}
    assert dirs.in_args("create_tool", args) is args


def test_the_card_and_the_tool_name_the_same_folder(french, monkeypatch):
    """What the draft keeps is what the card shows and what the tool's sandbox gets."""
    from service.tools import tool_authoring as T
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setattr(T, "sandbox_available", lambda: True)

    async def generate(name, task, params, read_scopes=None, write_scopes=None, *, managed_only=False):
        seen.update(read=read_scopes, write=write_scopes)
        return "print('invented')", ""
    seen: dict = {}
    monkeypatch.setattr(T, "_generate", generate)
    monkeypatch.setattr(T, "_name_taken", lambda name: "")
    monkeypatch.setattr(T, "_capability_check", lambda *a: ("", ""))
    call = {"name": "count_invoices", "description": "Counts invoices", "task": "count the PDF files",
            "parameters": [], "read_scopes": ["~/Downloads/Factures"], "write_scopes": ["~/Downloads/out/"]}
    try:
        assert asyncio.run(T.prepare_draft(dirs.in_args("create_tool", call))) == ""
        real = (french / "Téléchargements").resolve()
        assert seen["read"] == [real / "Factures"] and seen["write"] == [real / "out"]
        draft = T._pending["count_invoices"]
        assert draft["read_scopes"] == [real / "Factures"] and draft["write_scopes"] == [real / "out"]
        line = T.draft_scope_line("count_invoices")
        assert "Téléchargements/Factures" in line and "Téléchargements/out" in line
        assert "Downloads" not in line and "NOT sandboxed" not in line
    finally:
        T._pending.pop("count_invoices", None)


def test_create_tool_is_offered_with_the_others_once_the_sandbox_works():
    """The same answer as run_shell's: refused with the sandbox's reason, offered when it works."""
    from service.linux.features import security
    assert "create_tool" in security.TOOLS and not hasattr(security, "NO_NEW_TOOLS")
    source = Path(security.__file__).read_text(encoding="utf-8")
    assert "create_tool\": why or" not in source
