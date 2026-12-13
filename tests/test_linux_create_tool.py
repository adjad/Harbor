"""create_tool on Linux: the folders a new tool may reach are the person's own, on the card and in
the tool alike, when "~/Downloads" is called something else on this computer. Invented homes only."""
from __future__ import annotations

import asyncio
import os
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


def _form(ports: bool):
    from service.linux import sandbox
    return sandbox.Form(name="landlock", bwrap="/usr/bin/bwrap", ports=ports, scope=False)


def test_create_tool_is_offered_exactly_when_run_shell_is(monkeypatch):
    from service.linux import sandbox
    from service.linux.features import security
    monkeypatch.setattr(sandbox, "_found", None)
    monkeypatch.setattr(sandbox, "_checked_at", None)
    before = security.tools()
    assert before["create_tool"] == before["run_shell"] == sandbox.NOT_YET
    monkeypatch.setattr(sandbox, "_checked_at", 1.0)
    assert security.tools()["create_tool"] == security.tools()["run_shell"] == sandbox.NOT_HERE
    monkeypatch.setattr(sandbox, "_found", _form(True))
    assert security.tools()["create_tool"] == security.tools()["run_shell"] == ""


# -- a swapped folder never reaches further than the English one ---------------------------------

@pytest.fixture
def elsewhere(tmp_path, monkeypatch):
    """Downloads on another disk, as XDG_DOWNLOAD_DIR=/data/dl would put it."""
    home = tmp_path / "home" / "ana"
    (home / ".config").mkdir(parents=True)
    (home / ".ssh").mkdir()
    disk = tmp_path / "data"
    (disk / "dl" / "Factures").mkdir(parents=True)
    (home / ".config" / "user-dirs.dirs").write_text(f'XDG_DOWNLOAD_DIR="{disk}/dl"\n')
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    return home, disk


@pytest.mark.parametrize("typed", ["~/Downloads/..", "~/Downloads/../", "~/Downloads/Factures/../..",
                                   "~/Downloads/../.ssh", "~/Downloads/./../.."])
def test_a_folder_above_the_swapped_one_is_never_reached(elsewhere, typed):
    from service.skills.scopes import parse_scopes
    home, disk = elsewhere
    args = {"name": "x", "read_scopes": [typed], "write_scopes": [typed]}
    assert dirs.in_args("create_tool", args) is args             # left as written...
    for key in ("read_scopes", "write_scopes"):
        paths, why = parse_scopes(args[key])
        assert why and paths == [], typed                         # ...where the usual check refuses it
    assert dirs.resolve(typed) == Path(os.path.expanduser(typed))


def test_a_link_out_of_the_swapped_folder_is_left_as_written(elsewhere):
    home, disk = elsewhere
    from service.skills.scopes import parse_scopes
    (disk / "dl" / "out").symlink_to(home / ".ssh")
    args = {"name": "x", "read_scopes": ["~/Downloads/out", "~/Downloads/out/keys"]}
    assert dirs.in_args("create_tool", args) is args              # never turned into the link's target
    paths, why = parse_scopes(args["read_scopes"])
    assert not any(p.is_relative_to(home / ".ssh") for p in paths), (paths, why)


@pytest.mark.parametrize("typed, wanted", [("~/Downloads", "dl"), ("~/Downloads/Factures/", "dl/Factures"),
                                           ("~/Downloads/Factures/../Factures", None)])
def test_a_folder_inside_is_still_swapped(elsewhere, typed, wanted):
    from service.skills.scopes import parse_scopes
    home, disk = elsewhere
    moved = dirs.in_args("create_tool", {"name": "x", "read_scopes": [typed]})["read_scopes"]
    if wanted is None:
        assert moved == [typed]                                   # any ".." at all: not swapped
        return
    paths, why = parse_scopes(moved)
    assert not why and paths == [(disk / wanted).resolve()]


@pytest.mark.parametrize("typed", ["~", "/", "~/.ssh", "~/Downloads/.."])
def test_what_the_check_refuses_it_still_refuses_after_the_swap(elsewhere, typed):
    from service.skills.scopes import parse_scopes
    moved = dirs.in_args("create_tool", {"name": "x", "read_scopes": [typed, "~/Downloads"]})["read_scopes"]
    assert moved[0] == typed
    paths, why = parse_scopes(moved)
    assert why and paths == []


# -- the agent loop swaps before it drafts -------------------------------------------------------

def test_the_loop_drafts_with_the_person_s_own_folder(french, monkeypatch):
    """Through run_agent itself: moving in_args after prepare_draft makes this fail."""
    import json
    from unittest.mock import AsyncMock
    from service.agent import loop
    from service.tools import tool_authoring
    from service.tools.registry import REGISTRY
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setattr(REGISTRY["create_tool"], "unavailable_reason", None)
    drafted = []

    async def prepare_draft(args, **kwargs):
        drafted.append(json.loads(json.dumps(args)))
        return "invented: stop here"                              # no card, nothing written
    monkeypatch.setattr(tool_authoring, "prepare_draft", prepare_draft)
    steps = []

    class Model:
        async def ensure_only(self, *args, **kwargs):
            pass

        async def stream_events(self, *args, **kwargs):
            steps.append(1)
            message = {"role": "assistant", "content": "Finished."}
            if len(steps) == 1:
                message = {"role": "assistant", "content": "", "tool_calls": [{
                    "id": "invented-call", "type": "function", "function": {
                        "name": "create_tool", "arguments": json.dumps({
                            "name": "count_invoices", "description": "Counts invoices",
                            "task": "count the PDF files", "parameters": [],
                            "read_scopes": ["~/Downloads/Factures"], "write_scopes": ["~/Downloads/out/"]})}}]}
            yield {"kind": "final", "message": message}

    class Approver:
        async def confirm(self, *args, **kwargs):
            pytest.fail("a draft that failed raised a card")
    asyncio.run(loop.run_agent(
        Model(), "invented-model", [{"role": "user", "content": "Make a tool that counts my invoices."}],
        AsyncMock(), Approver(), tools=["create_tool"], include_memory_context=False, max_steps=2))
    real = str(french / "Téléchargements")
    assert drafted and drafted[0]["read_scopes"] == [real + "/Factures"]
    assert drafted[0]["write_scopes"] == [real + "/out/"]


# -- the card says "internet" only when the tool gets it --------------------------------------

@pytest.mark.parametrize("ports", [True, False, None])
def test_the_card_mentions_the_internet_only_when_the_tool_gets_it(monkeypatch, tmp_path, ports):
    from service.linux import sandbox
    from service.skills.scopes import describe
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setattr(sandbox, "_found", None if ports is None else _form(ports))
    for line in (describe([], []), describe([tmp_path], [])):
        assert ("internet" in line) is bool(ports), line
