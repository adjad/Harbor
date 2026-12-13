"""The hardware report's paste mode: it downloads nothing, refuses beside a running Harbor engine,
and ends with one block that hides the home folder. No engine runs here."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from service.engine.linux import process, report


def test_the_block_is_one_json_line_between_the_markers_with_home_hidden():
    block = report.paste_block({"reason": "no file /home/pat/.local/share/harbor/x.gguf", "n": 1}, home="/home/pat")
    first, body, last = block.split("\n")
    assert (first, last) == (report.PASTE_START, report.PASTE_END)
    assert json.loads(body) == {"reason": "no file ~/.local/share/harbor/x.gguf", "n": 1}
    assert "/home/pat" not in block


def test_a_root_home_is_not_replaced_everywhere():
    assert json.loads(report.paste_block({"p": "/usr/lib"}, home="/").split("\n")[1]) == {"p": "/usr/lib"}


def test_only_records_of_live_engines_count(tmp_path, monkeypatch):
    (tmp_path / "chat.pid").write_text(json.dumps({"pid": 4100, "started": "777"}))
    (tmp_path / "embed.pid").write_text(json.dumps({"pid": 4200, "started": "888"}))
    (tmp_path / "check.pid").write_text("not json")
    alive = {4100: "777", 4200: "999"}             # 4200's pid was taken by another program since
    monkeypatch.setattr(process, "start_time", lambda pid: alive.get(pid, ""))
    assert report.engines_running(tmp_path) == ["chat"]
    assert report.engines_running(tmp_path / "none") == []


def test_paste_refuses_while_harbors_engine_runs(monkeypatch, capsys):
    monkeypatch.setattr(report, "engines_running", lambda run=None: ["chat"])
    monkeypatch.setattr(report, "_measure", lambda options, found: pytest.fail("measured beside a running engine"))
    assert report.main(["--paste"]) == 2
    assert "Quit Harbor first" in capsys.readouterr().out


def test_paste_downloads_nothing_tests_both_models_and_always_ends_with_the_block(monkeypatch, capsys):
    seen = {}

    def measure(options, found):
        seen.update(no_download=options.no_download, models=options.models)
        found.update(engine="b1", computer={"memory_gb": 64.0})
        raise RuntimeError("a device hung")        # the block still comes, with what was found

    monkeypatch.setattr(report, "engines_running", lambda run=None: [])
    monkeypatch.setattr(report, "_measure", measure)
    with pytest.raises(RuntimeError):
        report.main(["--paste"])
    assert seen == {"no_download": True, "models": "all"}
    out = capsys.readouterr().out.strip().split("\n")
    assert out[-1] == report.PASTE_END and out[-3] == report.PASTE_START
    assert json.loads(out[-2]) == {"engine": "b1", "computer": {"memory_gb": 64.0}}


def test_without_paste_there_is_no_block_and_downloads_stay_on(monkeypatch, capsys):
    seen = {}
    monkeypatch.setattr(report, "_measure", lambda options, found: seen.update(vars(options)) or 0)
    assert report.main([]) == 0
    assert seen["no_download"] is False and seen["models"] == "small"
    assert report.PASTE_START not in capsys.readouterr().out


def test_a_model_not_downloaded_is_named_not_tested(monkeypatch, capsys):
    small = SimpleNamespace(label="Gemma 4 E2B", file="e2b")
    pinned = SimpleNamespace(engine_tag="b1", models=[small], selftest=SimpleNamespace(file="t"))
    monkeypatch.setattr(report.layout, "lock", lambda: pinned)
    monkeypatch.setattr(report.layout, "installed", lambda asset: False)
    monkeypatch.setattr(report.layout, "server", lambda: "llama-server")
    monkeypatch.setattr(report.memory, "read", lambda: report.memory.Memory(65536, 60000))
    monkeypatch.setattr(report, "_computer", lambda: {})
    monkeypatch.setattr(report.devices, "list_devices", lambda server: ([], "none"))
    monkeypatch.setattr(report.cuda, "server", lambda: None)
    monkeypatch.setattr(report.cuda, "available", lambda: None)
    monkeypatch.setattr(report.choose, "fits", lambda *a: True)
    monkeypatch.setattr(report.choose, "recommend", lambda *a: None)
    monkeypatch.setattr(report.layout, "run_dir", lambda: __import__("tempfile").gettempdir())
    found: dict = {}
    options = SimpleNamespace(memory=False, models="all", no_download=True, json=None)
    assert report._measure(options, found) == 0
    assert found["not_downloaded"] == ["Gemma 4 E2B"] and found["results"] == []
    assert "Open Harbor once" in capsys.readouterr().out
