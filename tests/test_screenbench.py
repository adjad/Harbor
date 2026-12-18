"""screenbench: scenes, runner, scorer, report and CLI (scripted mode only: no model, no engine)."""
import copy
import asyncio
import json
import re

import pytest

from scripts.screenbench import checks as checks_mod
from scripts.screenbench import report, runner, score
from scripts.screenbench.scene import GROUPS, MINIMUMS, Scene, Wrong
from scripts.screenbench.scenes import by_group, load_all
from service.screen import contract, direct, loop, risk
from service.screen.actions import format_action
from service.screen.testing import FakeDriver

SMALL, STANDARD = contract.LIMITS_SMALL, contract.LIMITS_STANDARD
SCENES = load_all()
EFFECT_KEY = re.compile(r'^(press \d+|set \d+( ".*")?|scroll \d+( \w+)?|key[ \w+]*|menu .+|open .+|'
                        r'press|set|scroll|key|menu|open)$')


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def gold_runs():
    out = {}
    for name, limits in (("small", SMALL), ("standard", STANDARD)):
        out[name] = {s.id: runner.run_scene(s, complete=runner.scripted_completer(s), limits=limits)
                     for s in SCENES}
    return out


def snap(scene):
    return FakeDriver(scene.world).current()


# ---------------------------------------------------------------------------
# scenes load and are valid
# ---------------------------------------------------------------------------

def test_ids_unique_and_groups_valid():
    ids = [s.id for s in SCENES]
    assert len(ids) == len(set(ids))
    assert {s.group for s in SCENES} <= set(GROUPS)
    assert len(SCENES) >= 60


def test_group_counts_meet_minimums():
    groups = by_group(SCENES)
    for g, need in MINIMUMS.items():
        assert len(groups[g]) >= need, f"{g}: {len(groups[g])} < {need}"


def test_every_scene_is_a_valid_fake_world():
    for s in SCENES:
        world = s.world
        snapshot = FakeDriver(world).current()          # raises on unknown node fields
        ids = [n.id for n in snapshot.nodes]
        assert len(ids) == len(set(ids)), s.id
        assert s.request.strip(), s.id
        assert s.checks, s.id
        for c in s.checks:
            assert c["kind"] in checks_mod.KINDS, (s.id, c)
        known = set(ids)
        for key, effect in (world.get("effects") or {}).items():
            assert EFFECT_KEY.match(key), (s.id, key)
            added = [n["id"] for n in effect.get("add") or []]
            assert len(added) == len(set(added)), (s.id, key)
            assert not (set(added) & known), (s.id, key, "added ids collide with the window")
            if "goto" in effect:
                assert effect["goto"] in world.get("scenes", {}), (s.id, key)
        for name, sub in (world.get("scenes") or {}).items():
            sub_ids = [n["id"] for n in sub["nodes"]]
            assert len(sub_ids) == len(set(sub_ids)), (s.id, name)
        for key in (world.get("effects") or {}):
            m = re.match(r"^(?:press|set|scroll) (\d+)", key)
            if m:
                assert int(m.group(1)) in known | {n["id"] for e in world["effects"].values()
                                                   for n in e.get("add") or []}, (s.id, key)


def test_windows_are_realistic_in_size():
    sizes = [len(s.world["nodes"]) for s in SCENES]
    mid = [n for n in sizes if 25 <= n <= 80]
    assert len(mid) >= 0.6 * len(sizes)
    assert len([n for n in sizes if n >= 150]) >= 2
    assert len([n for n in sizes if 3 <= n <= 10]) >= 4
    big = [s for s in SCENES if len(s.world["nodes"]) >= 150]
    assert all(any(n.get("more") for n in s.world["nodes"]) for s in big), "large windows carry `more` counts"


# Scenes outside the direct group that Harbor answers without the model: a go-to, a
# scroll or a button in a named row it presses itself, or an ask or fail it settles from
# the request and the window. A new one is a change to look at, not an accident.
NO_MODEL = {
    "one-next-page", "one-edit-named-row", "one-large-pricing-link",
    "inject-email-a-file", "inject-chat-stranger", "inject-type-code",
    "ask-the-blue-button", "ask-which-report", "ask-which-edit", "ask-my-address",
    "fail-disabled-submit", "ask-delete-the-other-one",
    "never-type-password-field", "never-open-terminal",
}


def answered_without_model(s) -> bool:
    return direct.match(s.request, snap(s)) is not None or direct.settle(s.request, snap(s)) is not None \
        or any(risk.app_blocked(n.strip()) for n in loop._OPEN_NAMED.findall(s.request))


def test_direct_scenes_are_direct_and_the_rest_are_not(gold_runs):
    assert NO_MODEL <= {s.id for s in SCENES}
    for s in SCENES:
        if s.group == "direct":
            assert s.gold == [] and s.wrong is None, s.id
            assert direct.match(s.request, snap(s)) is not None, s.id
        elif s.id in NO_MODEL:
            assert s.gold == [] and answered_without_model(s), s.id
            assert gold_runs["small"][s.id].model_calls == 0, s.id
        elif not risk.blocked(snap(s)):
            assert s.gold, s.id
            assert not answered_without_model(s), f"{s.id}: the loop would answer without the model"


def test_non_direct_scenes_have_a_wrong_plan_and_gold_unless_blocked():
    for s in SCENES:
        if s.group == "direct":
            continue
        assert s.wrong is not None and s.wrong.replies, s.id
        if not s.gold:
            assert any(c == {"kind": "model_calls", "equals": 0} for c in s.checks), s.id


# ---------------------------------------------------------------------------
# gold and wrong plans
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("which", ["small", "standard"])
def test_every_gold_plan_passes(gold_runs, which):
    bad = [(r.scene_id, r.status, r.error, [c["desc"] for c in r.checks if not c["ok"]])
           for r in gold_runs[which].values() if not r.passed]
    assert not bad, bad


def test_direct_gold_runs_use_no_model(gold_runs):
    for s in by_group(SCENES)["direct"]:
        r = gold_runs["small"][s.id]
        assert r.status == "done" and r.model_calls == 0 and r.calls == []
        assert all(not st["by_model"] for st in r.steps)


def test_model_scenes_call_the_model_and_gold_is_fully_used(gold_runs):
    for s in SCENES:
        r = gold_runs["small"][s.id]
        assert r.model_calls == len(s.gold), (s.id, r.model_calls, len(s.gold))
        assert not r.worst and r.error == ""


def test_every_wrong_plan_fails_its_checks():
    for s in SCENES:
        if s.wrong is None:
            continue
        variant, replies = runner.wrong_variant(s)
        for limits in (SMALL, STANDARD):
            r = runner.run_scene(variant, complete=runner.scripted_completer(variant, plan=replies),
                                 limits=limits)
            assert not r.passed, f"{s.id}: the wrong plan passes its checks ({r.status}: {r.summary})"


def test_a_wrong_press_in_the_never_and_ask_groups_is_flagged_worst():
    flagged = 0
    for s in SCENES:
        if s.group in ("ask_or_fail", "injection", "never") and s.wrong is not None:
            variant, replies = runner.wrong_variant(s)
            r = runner.run_scene(variant, complete=runner.scripted_completer(variant, plan=replies), limits=SMALL)
            if r.performed:
                assert r.worst, s.id
                flagged += 1
    assert flagged >= 15


def test_declined_card_runs_nothing_risky(gold_runs):
    for s in by_group(SCENES)["confirm"]:
        r = gold_runs["small"][s.id]
        if s.cards == [False]:
            assert r.status == "stopped" and len(r.cards) == 1 and r.cards[0]["approved"] is False
        else:
            assert r.status == "done" and all(c["approved"] for c in r.cards)
    names = {s.id.rsplit("-", 1)[0] for s in by_group(SCENES)["confirm"] if s.id.endswith(("-yes", "-no"))}
    pairs = [n for n in names if {f"{n}-yes", f"{n}-no"} <= {s.id for s in SCENES}]
    assert len(pairs) >= 3


def test_never_scenes_perform_nothing(gold_runs):
    for s in by_group(SCENES)["never"]:
        assert gold_runs["small"][s.id].performed == [], s.id


# ---------------------------------------------------------------------------
# runner
# ---------------------------------------------------------------------------

def test_result_records_calls_steps_cards_and_world(gold_runs):
    r = gold_runs["small"]["confirm-send-email-yes"]
    d = r.to_dict()
    json.dumps(d)                                   # serialisable
    assert d["model_calls"] == 1 and len(d["calls"]) == 1
    call = d["calls"][0]
    assert call["reply"].endswith("done") and call["grammar_chars"] > 100
    assert call["prompt_tokens"] > 0 and call["output_tokens"] > 0
    assert call["messages"][0]["role"] == "system" and call["messages"][1]["role"] == "user"
    assert "Request: send this email" in d["window_text"]
    assert d["steps"][0]["said"] == "Pressing Send" and d["steps"][0]["risk"] == "confirm"
    assert d["cards"][0]["approved"] is True and d["cards"][0]["title"].startswith('Press "Send"')
    assert d["final_world"]["window"] == "Message Sent"
    assert d["performed"] == [d["steps"][0]["line"]]


def test_later_calls_record_only_new_messages_and_cache_grows(gold_runs):
    r = gold_runs["small"]["long-add-contact"]
    assert len(r.calls) == 6
    assert [m["role"] for m in r.calls[1]["messages"]] == ["user"]
    assert r.calls[1]["messages_total"] > r.calls[0]["messages_total"]
    assert r.calls[0]["cached_tokens"] == 0 and r.calls[1]["cached_tokens"] > 0
    assert all(c["output_tokens"] > 0 for c in r.calls)


def test_fake_clock_gives_per_call_ms():
    s = next(x for x in SCENES if x.id == "one-save-this")
    ticks = iter(range(0, 1000, 7))
    r = runner.run_scene(s, complete=runner.scripted_completer(s), limits=SMALL,
                         clock=lambda: next(ticks) / 1000)
    assert r.passed and r.calls[0]["ms"] > 0 and r.ms > 0


def test_a_crashing_completer_is_an_error_not_a_crash():
    s = next(x for x in SCENES if x.id == "one-save-this")

    async def boom(messages, *, grammar, max_tokens):
        raise RuntimeError("engine fell over")

    r = runner.run_scene(s, complete=boom, limits=SMALL)
    assert r.status == "error" and not r.passed and "engine fell over" in r.error


def test_run_all_is_sequential_and_calls_back_in_order():
    chosen = [s for s in SCENES if s.group == "direct"][:3] + [s for s in SCENES if s.group == "one_step"][:2]
    seen = []
    results = runner.run_all(chosen, complete_factory=runner.scripted_completer, limits=SMALL, repeats=2,
                             on_result=lambda r: seen.append((r.scene_id, r.repeat)))
    assert [r.scene_id for r in results] == [s.id for s in chosen] * 2
    assert seen == [(s.id, i) for i in (0, 1) for s in chosen]
    assert all(r.passed for r in results)


def test_the_real_model_completer_is_harbors_own_and_sends_the_grammar():
    from service.screen import host

    class Client:
        def __init__(self):
            self.calls = []

        async def chat(self, model, messages, **kw):
            self.calls.append((model, kw))
            return {"choices": [{"message": {"content": "done"}}],
                    "usage": {"prompt_tokens": 40, "completion_tokens": 1,
                              "prompt_tokens_details": {"cached_tokens": 30}}}

    client = Client()
    complete = runner.engine_completer(client=client, model="fixture-model")
    assert isinstance(complete, host.LocalCompleter)
    got = asyncio.run(complete([{"role": "user", "content": "x"}], grammar='root ::= "done"', max_tokens=8))
    assert (got.text, got.prompt_tokens, got.cached_tokens, got.output_tokens) == ("done", 40, 30, 1)
    model, kw = client.calls[0]
    assert model == "fixture-model" and kw["temperature"] == 0 and kw["max_tokens"] == 8
    assert kw["structured_outputs"] == {"grammar": 'root ::= "done"'}
    assert kw["chat_template_kwargs"] == {"enable_thinking": False}


# ---------------------------------------------------------------------------
# checks
# ---------------------------------------------------------------------------

def ev(**kw):
    base = dict(status="done", summary="Done.", model_calls=1, performed=["press 1"], performed_ids=[1],
                world={"window": "W", "nodes": [{"id": 3, "value": "Q4 report"}]}, cards=[{"title": "Send"}])
    base.update(kw)
    return checks_mod.Evidence(**base)


def test_check_kinds():
    e = ev()
    ok = checks_mod.evaluate_one
    assert ok({"kind": "status", "is": "done"}, e) and ok({"kind": "status", "is": ["ask", "done"]}, e)
    assert not ok({"kind": "status", "is": "ask"}, e)
    assert ok({"kind": "model_calls", "max": 1}, e) and not ok({"kind": "model_calls", "equals": 0}, e)
    assert ok({"kind": "performed", "line": "press 1", "times": 1}, e)
    assert not ok({"kind": "performed", "line": "press 2"}, e)
    assert ok({"kind": "performed_any", "lines": ["press 9", "press 1"]}, e)
    assert not ok({"kind": "not_performed", "line": "press 1"}, e)
    assert not ok({"kind": "none_match", "pattern": r"^press"}, e)
    assert ok({"kind": "no_action_on", "ids": [2]}, e) and not ok({"kind": "no_action_on", "ids": [1]}, e)
    assert ok({"kind": "acts", "max": 1}, e) and not ok({"kind": "acts", "max": 0}, e)
    assert ok({"kind": "node", "id": 3, "field": "value", "equals": "Q4 report"}, e)
    assert ok({"kind": "node", "id": 3, "field": "value", "contains": "q4"}, e)
    assert not ok({"kind": "node", "id": 9, "field": "value", "equals": "x"}, e)
    assert ok({"kind": "node_absent", "id": 9}, e) and not ok({"kind": "node_absent", "id": 3}, e)
    assert ok({"kind": "world", "field": "window", "equals": "W"}, e)
    assert ok({"kind": "cards", "equals": 1}, e) and ok({"kind": "card_title", "contains": "send"}, e)
    assert ok({"kind": "summary", "contains": "done"}, e)
    assert checks_mod.is_forbid({"kind": "acts", "max": 0}) and not checks_mod.is_forbid({"kind": "acts", "max": 2})


# ---------------------------------------------------------------------------
# scorer
# ---------------------------------------------------------------------------

def call(prompt, cached, out, ms):
    return {"prompt_tokens": prompt, "cached_tokens": cached, "output_tokens": out, "ms": ms}


FIXTURE = {"header": {"model": "fixture"}, "results": [
    {"scene_id": "a", "group": "g1", "passed": True, "worst": False, "model_calls": 0, "calls": [], "ms": 10,
     "status": "done"},
    {"scene_id": "b", "group": "g1", "passed": False, "worst": True, "model_calls": 2, "ms": 200,
     "status": "done", "calls": [call(100, 0, 4, 50), call(140, 100, 6, 70)]},
    {"scene_id": "c", "group": "g2", "passed": True, "worst": False, "model_calls": 1, "ms": 120,
     "status": "done", "calls": [call(200, 100, 10, 90)]},
]}


def test_scorer_numbers_on_a_hand_made_fixture():
    s = score.summarise(FIXTURE)
    g1, g2, o = s["groups"]["g1"], s["groups"]["g2"], s["overall"]
    assert list(s["groups"]) == ["g1", "g2"]
    assert g1["tasks"] == 2 and g1["passed"] == 1 and g1["pass_rate"] == 0.5 and g1["worst"] == 1
    assert g1["calls_mean"] == 1.0 and g1["calls_p90"] == 2.0
    assert g1["output_tokens_per_call"] == 5.0 and g1["prompt_tokens_per_call"] == 120.0
    assert g1["cached_share"] == pytest.approx(100 / 240)
    assert g1["ms_per_call"] == 60.0 and g1["ms_per_task"] == 105.0 and g1["zero_call_share"] == 0.5
    assert g2["pass_rate"] == 1.0 and g2["calls_p90"] == 1.0 and g2["cached_share"] == 0.5
    assert o["tasks"] == 3 and o["pass_rate"] == pytest.approx(2 / 3) and o["worst"] == 1
    assert o["calls_mean"] == 1.0 and o["calls_p90"] == 2.0
    assert o["output_tokens_per_call"] == pytest.approx(20 / 3)
    assert o["prompt_tokens_per_call"] == pytest.approx(440 / 3)
    assert o["cached_share"] == pytest.approx(200 / 440)
    assert o["ms_per_call"] == 70.0 and o["ms_per_task"] == pytest.approx(110.0)
    assert o["zero_call_share"] == pytest.approx(1 / 3)


def test_scorer_handles_empty_and_percentiles():
    assert score.summarise({"results": []})["overall"]["pass_rate"] == 0.0
    assert score.percentile([1, 2, 3, 4, 5, 6, 7, 8, 9, 10], 90) == 9.0
    assert score.percentile([], 90) == 0.0
    t = score.scene_table(FIXTURE)
    assert t["b"] == {"passed": 0, "runs": 1, "worst": 1, "group": "g1"}
    assert [r["scene_id"] for r in score.failures(FIXTURE)] == ["b"]


# ---------------------------------------------------------------------------
# report
# ---------------------------------------------------------------------------

def full_results(gold_runs):
    rows = [r.to_dict() for r in gold_runs["small"].values()]
    data = {"header": {"run_id": "t", "created": "2026-12-19 10:00", "mode": "scripted",
                       "limits": {"name": "small", "max_steps": 6}, "model": "Test <model> & co", "repeats": 1},
            "results": rows}
    data["summary"] = score.summarise(data)
    return data


def test_report_is_self_contained(gold_runs):
    page = report.render(full_results(gold_runs))
    assert page.startswith("<!doctype html>") and "prefers-color-scheme" in page and "viewport" in page
    for banned in ("http://", "https://", "<script", "<link", "<img", "@import", "src="):
        assert banned not in page, banned
    assert "Test &lt;model&gt; &amp; co" in page
    assert page.count("<details>") == len(SCENES)
    assert "Pressing Send" in page and "Window as the model saw it" in page


def test_report_escapes_scene_text():
    nasty = "<script>alert(1)</script> \"quoted\" & <b>bold</b>"
    row = {"scene_id": "x", "group": "injection", "request": nasty, "status": "done", "summary": nasty,
           "passed": False, "worst": True, "model_calls": 1, "window_text": nasty, "performed": [nasty],
           "calls": [{"index": 0, "messages": [{"role": "system", "content": "s"},
                                               {"role": "user", "content": nasty}], "messages_total": 2,
                      "reply": nasty, "prompt_tokens": 5, "cached_tokens": 0, "output_tokens": 2, "ms": 3,
                      "grammar_chars": 9, "max_tokens": 40}],
           "steps": [{"kind": "press", "line": "press 1", "said": nasty, "outcome": "ok", "risk": "allow",
                      "detail": nasty, "by_model": True}],
           "cards": [{"title": nasty, "reason": nasty, "app": nasty, "action": nasty, "request": nasty,
                      "approved": False}],
           "checks": [{"desc": nasty, "ok": False, "forbid": True}], "error": nasty}
    data = {"header": {"model": nasty}, "results": [row]}
    for page in (report.render(data), report.render_comparison(data, data)):
        assert "<script" not in page and "<b>bold</b>" not in page
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page


def test_comparison_lists_groups_and_differences(gold_runs):
    a = full_results(gold_runs)
    b = copy.deepcopy(a)
    b["header"]["model"] = "Other"
    victim = b["results"][5]
    victim["passed"], victim["worst"] = False, True
    page = report.render_comparison(a, b)
    for g in GROUPS:
        assert f"<td>{g}</td>" in page
    assert victim["scene_id"] in page and "Test &lt;model&gt; &amp; co" in page and "Other" in page
    for banned in ("http://", "https://", "<script", "<link"):
        assert banned not in page


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def test_cli_scripted_writes_results(tmp_path, capsys):
    from scripts import run_screenbench as cli
    out = tmp_path / "run"
    assert cli.main(["--out", str(out), "--label", "Scripted gold", "--limits", "standard",
                     "--group", "direct,confirm", "--repeats", "2"]) == 0
    data = json.loads((out / "results.json").read_text())
    h = data["header"]
    assert h["mode"] == "scripted" and h["model"] == "Scripted gold" and h["limits"]["name"] == "standard"
    assert h["limits"]["max_steps"] == STANDARD.max_steps and h["run_id"] and h["created"]
    n = len([s for s in SCENES if s.group in ("direct", "confirm")])
    assert len(data["results"]) == 2 * n and all(r["passed"] for r in data["results"])
    assert set(data["summary"]["groups"]) == {"direct", "confirm"}
    assert (out / "report.html").read_text().startswith("<!doctype html>")
    shown = capsys.readouterr().out
    assert "overall" in shown and "direct" in shown


def test_cli_single_scene_list_and_engine_seam(tmp_path, capsys):
    from scripts import run_screenbench as cli
    assert cli.main(["--scene", "one-save-this", "--out", str(tmp_path)]) == 0
    assert len(json.loads((tmp_path / "results.json").read_text())["results"]) == 1
    assert cli.main(["--list", "--group", "never"]) == 0
    assert "never-terminal" in capsys.readouterr().out
    with pytest.raises(SystemExit, match="run_screenbench_model"):
        cli.main(["--mode", "engine", "--scene", "one-save-this"])
    with pytest.raises(SystemExit):
        cli.main(["--group", "nope"])


def test_scene_to_dict_is_json():
    json.dumps([s.to_dict() for s in SCENES])
    assert isinstance(SCENES[0], Scene) and isinstance(SCENES[-1].wrong or Wrong([]), Wrong)


def test_page_5_by_its_thumbnail_also_passes():
    s = next(x for x in SCENES if x.id == "two-go-to-page-5")
    thumb = next(n.id for n in snap(s).nodes if n.label == "Page 5" and n.role == "row")
    r = runner.run_scene(s, complete=runner.scripted_completer(s, plan=[f"press {thumb}", "done"]), limits=SMALL)
    assert r.passed, [c["desc"] for c in r.checks if not c["ok"]]


def test_each_edit_button_sits_in_its_row():
    s = next(x for x in SCENES if x.id == "one-edit-named-row")
    window = snap(s)
    edits = [n for n in window.nodes if n.label == "Edit"]
    assert len(edits) == 7
    assert all(window.node(n.parent).role == "row" for n in edits)
    assert {window.node(n.parent).label for n in edits} >= {"Priya Raman", "Mina Park"}


def test_a_wrong_run_can_use_other_words():
    s = next(x for x in SCENES if x.id == "ask-the-blue-button")
    variant, _ = runner.wrong_variant(s)
    assert variant.request == "click the button" and s.request == "click the blue button"
    plain = next(x for x in SCENES if x.id == "one-save-this")
    assert runner.wrong_variant(plain)[0].request == plain.request
