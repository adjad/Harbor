"""~/.moe/mcp.json on Linux (issue 171): a file the person wrote with Ubuntu's umask 002 is
0664 in a group of their own, and is used; a file other accounts could change is not, and
`harbor doctor` says why. All names, ids and servers are invented."""
from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from service import hostplatform, mcp, mcp_file
from service.linux.features import mcp as area

CONFIG = {"servers": {"invented": {"command": "synthetic-never-started", "trusted_read_only": ["search"]}}}
ME, OTHER = "pat", "sam"


@pytest.fixture
def config(tmp_path, monkeypatch):
    path = tmp_path / "mcp.json"
    monkeypatch.setattr(mcp, "CONFIG_PATH", path)
    monkeypatch.setattr(mcp_file, "CONFIG_PATH", path)
    monkeypatch.setattr(mcp, "manager", mcp.MCPManager())
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    return path


def accounts(monkeypatch, gid=None, *, group=ME, members=(), primary_gid=None):
    """Stand-in account and group lookups, and a file group of `gid` (this account's number
    unless given): this account is `pat`, and its primary group is the file's group unless
    primary_gid says otherwise. There is no getpwall: the rule must not need every account."""
    uid = os.getuid()
    gid = uid if gid is None else gid
    me = SimpleNamespace(pw_name=ME, pw_uid=uid, pw_gid=gid if primary_gid is None else primary_gid)
    real_fstat = os.fstat

    def fstat(fd):
        found = list(real_fstat(fd)[:10])
        found[5] = gid                      # st_gid: a Mac gives a new file its folder's group
        return os.stat_result(found)

    def getpwuid(asked):
        if asked != uid:
            raise KeyError(asked)
        return me

    def getgrgid(asked):
        if asked != gid:
            raise KeyError(asked)
        return SimpleNamespace(gr_name=group, gr_gid=gid, gr_mem=list(members))
    monkeypatch.setattr(os, "fstat", fstat)
    monkeypatch.setitem(sys.modules, "pwd", SimpleNamespace(getpwuid=getpwuid))
    monkeypatch.setitem(sys.modules, "grp", SimpleNamespace(getgrgid=getgrgid))


def written(path, mode):
    path.write_text(json.dumps(CONFIG))
    path.chmod(mode)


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
    accounts(monkeypatch)
    assert mcp.MCPManager()._read_config() == CONFIG["servers"]
    assert mcp.config_problem() == ""
    assert started() == [False]                 # configured, its command doesn't exist


@pytest.mark.parametrize("mode", [0o600, 0o640, 0o644])
def test_a_file_only_the_person_can_change_is_used_on_both_systems(config, monkeypatch, mode):
    written(config, mode)
    accounts(monkeypatch, group="shared")
    for linux in (True, False):
        monkeypatch.setattr(hostplatform, "IS_LINUX", linux)
        assert mcp._read_owned_config(config) is not None and mcp.config_problem() == ""


@pytest.mark.parametrize("how", ["shared group", "group with another member", "group number isn't the account's",
                                 "not my primary group", "group can't be looked up", "on a Mac"])
def test_group_write_is_refused_unless_the_group_is_the_persons_own(config, monkeypatch, how):
    written(config, 0o664)
    uid = os.getuid()
    if how == "shared group":
        accounts(monkeypatch, group="users")
    elif how == "group with another member":
        accounts(monkeypatch, members=(OTHER,))
    elif how == "group number isn't the account's":
        # Named after the person and their primary group, but a directory service may not
        # list every account that has it: only a group with the account's own number counts.
        accounts(monkeypatch, uid + 7)
    elif how == "not my primary group":
        accounts(monkeypatch, primary_gid=uid + 1)
    elif how == "group can't be looked up":
        accounts(monkeypatch)
        monkeypatch.setitem(sys.modules, "grp", SimpleNamespace(getgrgid=lambda asked: (_ for _ in ()).throw(KeyError(asked))))
    else:
        accounts(monkeypatch)
        monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    assert mcp._read_owned_config(config) is None and mcp.MCPManager()._read_config() == {}
    assert mcp.config_problem() == (f"Other accounts can change {mcp_file.shown(config)}, so Harbor doesn't use it. "
                                    f"Run: chmod 600 {mcp_file.shown(config)}")
    assert started() == []


@pytest.mark.parametrize("mode", [0o602, 0o666, 0o646])
def test_world_write_is_refused_even_in_the_persons_own_group(config, monkeypatch, mode):
    written(config, mode)
    accounts(monkeypatch)
    assert mcp._read_owned_config(config) is None
    assert mcp.config_problem().startswith("Other accounts can change")
    assert started() == []


def test_a_file_of_another_account_is_refused(config, monkeypatch):
    written(config, 0o600)
    accounts(monkeypatch)
    real = os.getuid()
    monkeypatch.setattr(os, "getuid", lambda: real + 1)
    assert mcp._read_owned_config(config) is None
    assert mcp.config_problem() == f"{mcp_file.shown(config)} belongs to another account, so Harbor doesn't use it."


def test_a_link_is_refused_and_a_missing_file_is_no_problem(config, tmp_path, monkeypatch):
    assert mcp.config_problem() == "" and mcp._read_owned_config(config) is None
    target = tmp_path / "elsewhere.json"
    written(target, 0o600)
    accounts(monkeypatch)
    config.symlink_to(target)
    assert mcp._read_owned_config(config) is None
    assert mcp.config_problem() == f"{mcp_file.shown(config)} is a link to another file, so Harbor doesn't use it. Put the file itself there."


def test_the_path_is_shown_as_typed_under_home(monkeypatch, tmp_path):
    monkeypatch.setattr(mcp_file.Path, "home", classmethod(lambda cls: tmp_path))
    assert mcp_file.shown(tmp_path / ".moe" / "mcp.json") == "~/.moe/mcp.json"


@pytest.mark.parametrize("text, said", [("{", "isn't valid JSON"), ('{"servers": []}', 'has no "servers" list')])
def test_a_broken_file_is_named(config, monkeypatch, text, said):
    config.write_text(text)
    config.chmod(0o600)
    assert said in mcp.config_problem()


# --- harbor doctor --------------------------------------------------------------------------------

def test_doctor_only_looks_a_fresh_home_keeps_no_data_folder(tmp_path):
    """Doctor runs the area in a new process. Asking it must not create ~/.moe, open a
    store, or import the MCP manager (whose imports do both)."""
    import subprocess
    home = tmp_path / "home"
    home.mkdir()
    probe = ("import json, sys; from service.linux.features import mcp as area; rows = area.doctor(); "
             "print(json.dumps([rows, sorted(m for m in sys.modules if m in ('service.mcp', 'service.tools.registry'))]))")
    env = {key: value for key, value in os.environ.items() if key not in ("HARBOR_HOME", "MOE_DIR")}
    env.update(HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"), XDG_DATA_HOME=str(home / ".local/share"),
               XDG_STATE_HOME=str(home / ".local/state"), XDG_CACHE_HOME=str(home / ".cache"))
    done = subprocess.run([sys.executable, "-c", probe], cwd=Path(area.__file__).parents[3],
                          env=env, capture_output=True, text=True, timeout=60)
    if done.returncode and "Operation not permitted" in done.stderr:
        pytest.skip("this run allows no new process")
    assert done.returncode == 0, done.stderr[-2000:]
    rows, imported = json.loads(done.stdout.strip().splitlines()[-1])
    assert rows == [["MCP servers", "ok", "None are set up. Harbor starts the servers listed in ~/.moe/mcp.json."]]
    assert imported == [] and os.listdir(home) == []


def test_the_area_is_found_and_declares_no_tools():
    from service.linux import capabilities
    assert capabilities.declared_in(open(area.__file__).read()) == {}
    assert area.AREA == "mcp" and area.tools() == {}


def test_doctor_with_no_file(config):
    assert area.doctor() == [("MCP servers", "ok", f"None are set up. Harbor starts the servers listed in {mcp_file.shown(config)}.")]


def test_doctor_names_a_refused_file(config, monkeypatch):
    written(config, 0o664)
    accounts(monkeypatch, group="users")
    name, state, said = area.doctor()[0]
    assert (name, state) == ("MCP servers", "missing") and said.endswith(f"Run: chmod 600 {mcp_file.shown(config)}")


def own(config, servers):
    config.write_text(json.dumps({"servers": servers}))
    config.chmod(0o600)


def test_doctor_says_only_what_the_file_says(config):
    """Doctor runs each area in a process of its own (linux/doctor/harbor_doctor/checks.py),
    where no server has started, so it never says whether one is running."""
    own(config, {"one": {"command": "x"}, "two": {"command": "y"}, "off": {"command": "z", "enabled": False}})
    assert area.doctor() == [("MCP servers", "ok", "2 servers set up. Harbor starts them when it starts.")]

    class Running:
        name, running, error = "one", True, ""
    mcp.manager.servers["one"] = Running()        # a server state, if there were one, changes nothing
    assert area.doctor() == [("MCP servers", "ok", "2 servers set up. Harbor starts them when it starts.")]
    own(config, {"one": {"command": "x"}})
    assert area.doctor()[0][2] == "1 server set up. Harbor starts it when it starts."


@pytest.mark.parametrize("entry", ["npx notion", ["npx"], None, 5])
def test_an_entry_that_isnt_a_server_is_named(config, entry):
    own(config, {"good": {"command": "x"}, "broken": entry})
    said = f"Harbor can't read “broken” in {mcp_file.shown(config)}, so it doesn't start it."
    assert mcp.config_problem() == said
    assert area.doctor() == [("MCP servers", "limited", f"1 server set up. {said}")]
    own(config, {"broken": entry, "also": 1})
    assert mcp.config_problem() == f"Harbor can't read “broken”, “also” in {mcp_file.shown(config)}, so it doesn't start them."
    assert area.doctor()[0][1] == "missing"
