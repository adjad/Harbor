"""The Day's problem report (linux/harbor_shell/logic/problem_report.py): the journal it reads, what it scrubs,
its size cap, the private file it saves, and the draft the Day shows. Every value here is invented."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "linux"))

from harbor_shell.logic import problem_report as pr  # noqa: E402

TRACE = "0123456789abcdef0123456789abcdef"


def journal_file(folder: Path, body: dict, mode: int = 0o600, name: str = TRACE) -> Path:
    folder.mkdir(mode=0o700, exist_ok=True)
    os.chmod(folder, 0o700)
    path = folder / (name + ".json")
    path.write_text(json.dumps(body), encoding="utf-8")
    os.chmod(path, mode)
    return path


def plan_journal() -> dict:
    return {"schema_version": 1, "trace_id": TRACE, "kind": "today", "status": "completed", "started_at": 1.5,
            "client_terminal_event": "done", "note": "Dinner with Sam at Lupa",
            "events": [{"stage": "plan", "tasks": 4, "blocks": 6, "source": "calendar", "title": "Dinner with Sam",
                        "error_kind": "SecretError", "tool_name": "make_plan"},
                       {"stage": "Dinner with Sam", "tasks": 1},
                       {"stage": "result", "elapsed_ms": float("inf"), "ok": 1}],
            "backend_build": {"commit": "a" * 40, "python_version": "3.12.4", "host": "my-laptop"}}


def test_the_journal_keeps_labels_and_counts_and_drops_every_word(tmp_path):
    folder = tmp_path / "diagnostics"
    journal_file(folder, plan_journal())
    found = pr.journal(TRACE, folder)
    assert found == {"schema_version": 1, "trace_id": TRACE, "kind": "today", "status": "completed",
                     "started_at": 1.5, "client_terminal_event": "done",
                     "events": [{"stage": "plan", "tasks": 4, "blocks": 6, "source": "calendar",
                                 "tool_name": "make_plan"},
                                {"stage": "result", "ok": 1}],
                     "backend_build": {"commit": "a" * 40, "python_version": "3.12.4"}}
    assert "Sam" not in json.dumps(found)


def test_a_journal_that_isnt_the_persons_own_and_private_is_not_read(tmp_path):
    folder = tmp_path / "diagnostics"
    path = journal_file(folder, plan_journal())
    assert pr.journal(TRACE, folder, uid=os.getuid() + 1) is None
    os.chmod(path, 0o640)
    assert pr.journal(TRACE, folder) is None
    os.chmod(path, 0o600)
    os.chmod(folder, 0o750)
    assert pr.journal(TRACE, folder) is None
    os.chmod(folder, 0o700)
    assert pr.journal(TRACE, folder) is not None
    for trace in ("../" + TRACE, TRACE.upper(), TRACE[:-1], None, 7):
        assert pr.journal(trace, folder) is None, trace
    linked = tmp_path / "linked"
    linked.symlink_to(folder)
    assert pr.journal(TRACE, linked) is None, "the folder itself is not followed through a link"
    other = "f" * 32
    elsewhere = journal_file(tmp_path / "elsewhere", {**plan_journal(), "trace_id": other}, name=other)
    assert pr.journal(other, tmp_path / "elsewhere") is not None
    (folder / (other + ".json")).symlink_to(elsewhere)
    assert pr.journal(other, folder) is None, "a journal is not followed through a link"
    journal_file(folder, {**plan_journal(), "trace_id": other}, name="e" * 32)
    assert pr.journal("e" * 32, folder) is None, "a journal names its own trace"
    journal_file(folder, {**plan_journal(), "schema_version": True})
    assert pr.journal(TRACE, folder) is None
    assert pr.journal(TRACE, tmp_path / "missing") is None


@pytest.mark.parametrize("text", [
    "password=hunter2-invented", "api_key: 'zz-invented-value'", "Authorization: Bearer abcdefghijkl",
    "token = \"q1w2e3r4t5\"", "my secret is opensesame", "https://alex:pw-invented@example.test/x",
    "sk-inventedinventedinvented", "ghp_inventedinvented1234",
    # Put together here, so no line of this file looks like a real key to the secret scan.
    "AKIA" + "ABCDEFGHIJKLMNOP", "-----BEGIN " + "PRIVATE KEY-----\nMIIinvented\n-----END " + "PRIVATE KEY-----"])
def test_credential_shapes_are_redacted(text):
    out = pr.scrub_text(text)
    assert pr.REDACTED in out and out != text


def test_ordinary_text_comes_back_exactly_as_it_was():
    for text in ("Café ☕ at 3, then the token budget talk", "Plan: 4 tasks, 6 blocks", "éclair"):
        assert pr.scrub_text(text) is text


def test_scrub_redacts_secret_keys_but_keeps_token_counts():
    assert pr.is_sensitive("access_token", "x") and pr.is_sensitive("x-api-key", "x") and pr.is_sensitive("auth", "x")
    assert pr.is_sensitive("openrouterApiKey", 5)
    assert not pr.is_sensitive("max_tokens", 512) and not pr.is_sensitive("author", "Sam")
    assert pr.is_sensitive("max_tokens", "512"), "only a number is a counter"
    clean = pr.scrub({"client_secret": "s", "max_tokens": 3, "nested": {"cookie": "c"}, "raw": '{"password":"p"}',
                      "nan": float("nan"), "list": ["Bearer abcdefghijkl"]})
    assert clean == {"client_secret": pr.REDACTED, "max_tokens": 3, "nested": {"cookie": pr.REDACTED},
                     "raw": '{"password":"[REDACTED]"}', "nan": "[non-finite number]",
                     "list": ["Bearer " + pr.REDACTED]}


def test_keys_that_scrub_to_the_same_name_are_both_kept():
    clean = pr.scrub({"sk-inventedAAAA1111": 1, "sk-inventedBBBB2222": 2})
    assert clean == {pr.REDACTED: 1, pr.REDACTED + "#2": 2}


def test_details_are_in_only_when_ticked_and_there_are_some():
    meta = {"surface": "today", "client_outcome": "completed"}
    off = pr.payload(meta, {"blocks": ["Gym"]}, "note", False, system="Linux", version="0.2.3")
    assert "details" not in off and off["details_included"] is False
    on = pr.payload(meta, {"blocks": ["Gym"]}, "note", True, system="Linux", version="0.2.3")
    assert on["details"] == {"blocks": ["Gym"]} and on["details_included"] is True
    assert on["app_build"] == {"version": "0.2.3"} and on["os_version"] == "Linux"
    assert "details" not in pr.payload(meta, None, "", True, system="Linux", version="0.2.3")
    assert pr.payload(meta, None, "my password is opensesame", False, system="L", version="v")["expected_result"] \
        == "my password is " + pr.REDACTED


def test_a_report_over_two_megabytes_is_not_saved():
    with pytest.raises(pr.ReportError, match="too large"):
        pr.encoded({"expected_result": "x" * pr.MAX_BYTES})
    assert pr.encoded({"a": 1}).endswith("\n")


def test_save_is_private_replaces_and_never_makes_a_folder(tmp_path):
    target = tmp_path / "report.json"
    target.write_text("old", encoding="utf-8")
    os.chmod(target, 0o644)
    assert pr.save(str(target), "{}\n") == ""
    assert target.read_text(encoding="utf-8") == "{}\n" and os.stat(target).st_mode & 0o777 == 0o600
    assert [p.name for p in tmp_path.iterdir()] == ["report.json"], "no temporary file is left"
    assert pr.save(str(tmp_path / "missing" / "report.json"), "{}\n").startswith("Couldn't save")
    assert not (tmp_path / "missing").exists()


def test_the_draft_keeps_one_report_and_saves_what_it_previews(tmp_path):
    calls = []
    draft = pr.ReportDraft(lambda: calls.append(1), system=lambda: "Linux", version=lambda: "0.2.3")
    with pytest.raises(pr.ReportError):
        draft.encoded()
    draft.open(key="today:a", metadata={"surface": "today"}, details={"api_key": "zz", "blocks": 2})
    assert draft.snapshot.has_details and draft.snapshot.details == {"api_key": pr.REDACTED, "blocks": 2}
    draft.set_note("Gym was moved")
    draft.set_include_details(True)
    draft.open(key="today:a", metadata={"surface": "other"})
    assert draft.note == "Gym was moved" and draft.include_details, "the same plan keeps the draft"
    assert draft.write(str(tmp_path / "r.json"), draft.generation + 1) is False and not (tmp_path / "r.json").exists()
    assert draft.write(str(tmp_path / "r.json"), draft.generation) is True
    assert (tmp_path / "r.json").read_text(encoding="utf-8") == draft.preview
    assert json.loads(draft.preview)["details"] == {"api_key": pr.REDACTED, "blocks": 2}
    assert draft.status.startswith("Saved r.json")
    draft.set_note("Gym was moved!")
    assert draft.status == "", "Saved is no longer true of what is previewed"
    draft.open(key="today:b", metadata={"surface": "today"})
    assert (draft.note, draft.include_details, draft.status) == ("", False, "")
    assert "details" not in json.loads(draft.preview)
    draft.close()
    assert draft.snapshot is None and len(calls) == 4


def test_a_save_answered_for_an_earlier_report_writes_nothing(tmp_path):
    """The dialog was asked for one report: closed and opened again on the same plan, or replaced by another,
    its late answer saves nothing."""
    draft = pr.ReportDraft(system=lambda: "Linux", version=lambda: "0.2.3")
    draft.open(key="today:a", metadata={"surface": "today"})
    first = draft.generation
    draft.close()
    draft.open(key="today:a", metadata={"surface": "today"})
    assert draft.generation != first
    assert draft.write(str(tmp_path / "reopened.json"), first) is False
    second = draft.generation
    draft.open(key="today:b", metadata={"surface": "today"})
    assert draft.write(str(tmp_path / "replaced.json"), second) is False
    assert list(tmp_path.iterdir()) == []
    assert draft.write(str(tmp_path / "current.json"), draft.generation) is True


def test_a_trace_id_that_isnt_one_is_left_out():
    for hostile in ("Dinner with Sam", "../" + TRACE, TRACE.upper(), TRACE + "0", 7, None, ["x"]):
        body = pr.payload({"surface": "today", "trace_id": hostile, "refresh_trace_id": hostile}, None, "", False,
                          system="Linux", version="0.2.3")
        assert "trace_id" not in body and "refresh_trace_id" not in body, hostile
    body = pr.payload({"trace_id": TRACE, "refresh_trace_id": "f" * 32}, None, "", False, system="L", version="v")
    assert body["trace_id"] == TRACE and body["refresh_trace_id"] == "f" * 32


def test_saving_at_a_link_replaces_the_link_and_leaves_what_it_pointed_at(tmp_path):
    kept = tmp_path / "kept.txt"
    kept.write_text("not mine to change", encoding="utf-8")
    link = tmp_path / "report.json"
    link.symlink_to(kept)
    assert pr.save(str(link), "{}\n") == ""
    assert not link.is_symlink() and link.read_text(encoding="utf-8") == "{}\n"
    assert kept.read_text(encoding="utf-8") == "not mine to change"
