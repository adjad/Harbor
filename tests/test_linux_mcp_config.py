"""~/.moe/mcp.json on Linux (issue 171): a file the person wrote with Ubuntu's umask 002 is
0664 in a group of their own, and is used; a file other accounts could change is not, and
`harbor doctor` says why. All names, ids and servers are invented."""
from __future__ import annotations

import asyncio
import json
import os
import sys
from types import SimpleNamespace

import pytest

from service import hostplatform, mcp
from service.linux.features import mcp as area

CONFIG = {"servers": {"invented": {"command": "synthetic-never-started", "trusted_read_only": ["search"]}}}
ME, OTHER = "pat", "sam"


@pytest.fixture
def config(tmp_path, monkeypatch):
    path = tmp_path / "mcp.json"
    monkeypatch.setattr(mcp, "CONFIG_PATH", path)
    monkeypatch.setattr(mcp, "manager", mcp.MCPManager())
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    return path


def accounts(monkeypatch, gid, *, group=ME, members=(), primary_gid=None, others=()):
    """Stand-in account and group lookups: this account is `pat` and its primary group is
    `gid` unless primary_gid says otherwise. `others` are (name, primary gid) of other accounts."""
    uid = os.getuid()
    me = SimpleNamespace(pw_name=ME, pw_uid=uid, pw_gid=gid if primary_gid is None else primary_gid)
    everyone = [me, *(SimpleNamespace(pw_name=name, pw_uid=uid + 1 + n, pw_gid=g)
                      for n, (name, g) in enumerate(others))]

    def getpwuid(asked):
        if asked != uid:
            raise KeyError(asked)
        return me

    def getgrgid(asked):
        if asked != gid:
            raise KeyError(asked)
        return SimpleNamespace(gr_name=group, gr_gid=gid, gr_mem=list(members))
    monkeypatch.setitem(sys.modules, "pwd", SimpleNamespace(getpwuid=getpwuid, getpwall=lambda: everyone))
    monkeypatch.setitem(sys.modules, "grp", SimpleNamespace(getgrgid=getgrgid))


def written(path, mode):
    path.write_text(json.dumps(CONFIG))
    path.chmod(mode)
    return path.stat().st_gid


def started():
    async def run():
        await mcp.manager.start()
        return [row["running"] for row in mcp.manager.status()["servers"]]
    return asyncio.run(run())


def test_the_issue_a_file_written_with_umask_002_is_used(config, monkeypatch):
    before = os.umask(0o002)
    try:
        config.write_text(json.dumps(CONFIG))
    finally:
        os.umask(before)
    assert config.stat().st_mode & 0o777 == 0o664
    accounts(monkeypatch, config.stat().st_gid)
    assert mcp.MCPManager()._read_config() == CONFIG["servers"]
    assert mcp.config_problem() == ""
    assert started() == [False]                 # configured, its command doesn't exist


@pytest.mark.parametrize("mode", [0o600, 0o640, 0o644])
def test_a_file_only_the_person_can_change_is_used_on_both_systems(config, monkeypatch, mode):
    accounts(monkeypatch, written(config, mode), group="shared")
    for linux in (True, False):
        monkeypatch.setattr(hostplatform, "IS_LINUX", linux)
        assert mcp._read_owned_config(config) is not None and mcp.config_problem() == ""


@pytest.mark.parametrize("how", ["shared group", "group with another member", "another account's primary group",
                                 "not my primary group", "group can't be looked up", "on a Mac"])
def test_group_write_is_refused_unless_the_group_is_the_persons_own(config, monkeypatch, how):
    gid = written(config, 0o664)
    if how == "shared group":
        accounts(monkeypatch, gid, group="users")
    elif how == "group with another member":
        accounts(monkeypatch, gid, members=(OTHER,))
    elif how == "another account's primary group":
        accounts(monkeypatch, gid, others=((OTHER, gid),))
    elif how == "not my primary group":
        accounts(monkeypatch, gid, primary_gid=gid + 1)
    elif how == "group can't be looked up":
        accounts(monkeypatch, gid)
        monkeypatch.setitem(sys.modules, "grp", SimpleNamespace(getgrgid=lambda asked: (_ for _ in ()).throw(KeyError(asked))))
    else:
        accounts(monkeypatch, gid)
        monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    assert mcp._read_owned_config(config) is None and mcp.MCPManager()._read_config() == {}
    assert mcp.config_problem() == (f"Other accounts can change {mcp._shown(config)}, so Harbor doesn't use it. "
                                    f"Run: chmod 600 {mcp._shown(config)}")
    assert started() == []


@pytest.mark.parametrize("mode", [0o602, 0o666, 0o646])
def test_world_write_is_refused_even_in_the_persons_own_group(config, monkeypatch, mode):
    accounts(monkeypatch, written(config, mode))
    assert mcp._read_owned_config(config) is None
    assert mcp.config_problem().startswith("Other accounts can change")
    assert started() == []


def test_a_file_of_another_account_is_refused(config, monkeypatch):
    gid = written(config, 0o600)
    accounts(monkeypatch, gid)
    real = os.getuid()
    monkeypatch.setattr(os, "getuid", lambda: real + 1)
    assert mcp._read_owned_config(config) is None
    assert mcp.config_problem() == f"{mcp._shown(config)} belongs to another account, so Harbor doesn't use it."


def test_a_link_is_refused_and_a_missing_file_is_no_problem(config, tmp_path, monkeypatch):
    assert mcp.config_problem() == "" and mcp._read_owned_config(config) is None
    target = tmp_path / "elsewhere.json"
    accounts(monkeypatch, written(target, 0o600))
    config.symlink_to(target)
    assert mcp._read_owned_config(config) is None
    assert mcp.config_problem() == f"{mcp._shown(config)} is a link to another file, so Harbor doesn't use it. Put the file itself there."


def test_the_path_is_shown_as_typed_under_home(monkeypatch, tmp_path):
    monkeypatch.setattr(mcp.Path, "home", classmethod(lambda cls: tmp_path))
    assert mcp._shown(tmp_path / ".moe" / "mcp.json") == "~/.moe/mcp.json"


@pytest.mark.parametrize("text, said", [("{", "isn't valid JSON"), ('{"servers": []}', 'has no "servers" list')])
def test_a_broken_file_is_named(config, monkeypatch, text, said):
    config.write_text(text)
    config.chmod(0o600)
    assert said in mcp.config_problem()


# --- harbor doctor --------------------------------------------------------------------------------

class Server:
    def __init__(self, name, running, error=""):
        self.name, self.running, self.error = name, running, error


def test_the_area_is_found_and_declares_no_tools():
    from service.linux import capabilities
    assert capabilities.declared_in(open(area.__file__).read()) == {}
    assert area.AREA == "mcp" and area.tools() == {}


def test_doctor_with_no_file(config):
    assert area.doctor() == [("MCP servers", "ok", f"None are set up. Harbor starts the servers listed in {mcp._shown(config)}.")]


def test_doctor_names_a_refused_file(config, monkeypatch):
    accounts(monkeypatch, written(config, 0o664), group="users")
    name, state, said = area.doctor()[0]
    assert (name, state) == ("MCP servers", "missing") and said.endswith(f"Run: chmod 600 {mcp._shown(config)}")


def test_doctor_counts_servers(config, monkeypatch):
    config.write_text(json.dumps({"servers": {"one": {"command": "x"}, "two": {"command": "y"},
                                              "off": {"command": "z", "enabled": False}}}))
    config.chmod(0o600)
    assert area.doctor() == [("MCP servers", "limited", "2 servers set up, not started yet. They start with Harbor.")]
    mcp.manager.servers.update(one=Server("one", True), two=Server("two", False, "y isn't installed or isn't on PATH"))
    assert area.doctor() == [("MCP servers", "limited",
                              "1 of 2 running. “two” isn't running: y isn't installed or isn't on PATH.")]
    mcp.manager.servers["two"] = Server("two", True)
    assert area.doctor() == [("MCP servers", "ok", "2 servers running.")]
