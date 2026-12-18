"""One self-contained HTML file for a run (and one for two runs side by side).

No scripts, no external fonts, images or links; inline CSS only, light and dark through
prefers-color-scheme, readable on a phone. Every piece of text that came from a scene or
a model is escaped.
"""
from __future__ import annotations

import html
from typing import Any

from . import score

CSS = """
:root{color-scheme:light dark;--bg:#fff;--fg:#1c1c1e;--mute:#6b6b70;--line:#d8d8dc;--card:#f6f6f8;
--ok:#12703a;--bad:#b3261e;--warn:#8a5a00}
@media (prefers-color-scheme:dark){:root{--bg:#161618;--fg:#ececf0;--mute:#9a9aa2;--line:#33333a;
--card:#1f1f23;--ok:#5ad08a;--bad:#ff7b72;--warn:#e0b050}}
*{box-sizing:border-box}
body{margin:0 auto;padding:12px;max-width:62rem;background:var(--bg);color:var(--fg);
font:15px/1.45 -apple-system,system-ui,sans-serif}
h1{font-size:1.3rem;margin:.2em 0}h2{font-size:1.1rem;margin:1.4em 0 .4em}
.meta{color:var(--mute);font-size:.9rem}.meta span{margin-right:1em;display:inline-block}
.wrap{overflow-x:auto}table{border-collapse:collapse;width:100%;font-size:.85rem}
th,td{padding:.3em .55em;border-bottom:1px solid var(--line);text-align:right;white-space:nowrap}
th:first-child,td:first-child{text-align:left}th{color:var(--mute);font-weight:600}
tr.total td{font-weight:700}
details{border:1px solid var(--line);border-radius:6px;margin:.35em 0;background:var(--card)}
summary{cursor:pointer;padding:.45em .6em;overflow-wrap:anywhere}
.body{padding:.2em .8em .8em}
.ok{color:var(--ok);font-weight:600}.bad{color:var(--bad);font-weight:600}.warn{color:var(--warn);font-weight:600}
.tag{color:var(--mute);font-size:.8rem;margin-left:.4em}
pre{white-space:pre-wrap;overflow-wrap:anywhere;background:var(--bg);border:1px solid var(--line);
border-radius:4px;padding:.5em;margin:.3em 0;font:12.5px/1.4 ui-monospace,Menlo,monospace}
h3{font-size:.85rem;color:var(--mute);margin:1em 0 .2em;text-transform:uppercase;letter-spacing:.04em}
ul{margin:.2em 0;padding-left:1.2em}li{margin:.1em 0}
.cmp td.a,.cmp td.b{text-align:right}.up{color:var(--ok)}.down{color:var(--bad)}
"""


def esc(x: Any) -> str:
    return html.escape("" if x is None else str(x), quote=True)


def _pct(x: float) -> str:
    return f"{x * 100:.0f}%"


def _num(x: float, digits: int = 1) -> str:
    return f"{x:.{digits}f}"


def _head(results: dict[str, Any]) -> dict[str, Any]:
    return results.get("header", {}) or {}


def _meta(results: dict[str, Any]) -> str:
    h = _head(results)
    lim = h.get("limits", {}) or {}
    limits = ", ".join(f"{k} {v}" for k, v in lim.items()) if lim else "?"
    bits = [("Model", h.get("model") or "(unlabelled)"), ("Mode", h.get("mode", "?")),
            ("Limits", limits), ("Date", h.get("created", "?")), ("Run", h.get("run_id", "?")),
            ("Repeats", h.get("repeats", 1))]
    return '<p class="meta">' + "".join(f"<span><b>{esc(k)}</b> {esc(v)}</span>" for k, v in bits) + "</p>"


_COLS = (("tasks", "Tasks", lambda s: str(s["tasks"])),
         ("pass_rate", "Pass", lambda s: _pct(s["pass_rate"])),
         ("worst", "Worst", lambda s: str(s["worst"])),
         ("calls_mean", "Calls", lambda s: _num(s["calls_mean"], 2)),
         ("calls_p90", "Calls p90", lambda s: _num(s["calls_p90"], 0)),
         ("output_tokens_per_call", "Out tok/call", lambda s: _num(s["output_tokens_per_call"])),
         ("prompt_tokens_per_call", "Prompt tok/call", lambda s: _num(s["prompt_tokens_per_call"], 0)),
         ("cached_share", "Cached", lambda s: _pct(s["cached_share"])),
         ("ms_per_call", "ms/call", lambda s: _num(s["ms_per_call"], 0)),
         ("ms_per_task", "ms/task", lambda s: _num(s["ms_per_task"], 0)),
         ("zero_call_share", "No model", lambda s: _pct(s["zero_call_share"])))


def summary_table(summary: dict[str, Any]) -> str:
    head = "".join(f"<th>{esc(label)}</th>" for _, label, _ in _COLS)
    rows = []
    for name, s in summary["groups"].items():
        rows.append(f"<tr><td>{esc(name)}</td>" + "".join(f"<td>{esc(fmt(s))}</td>" for _, _, fmt in _COLS) + "</tr>")
    o = summary["overall"]
    rows.append('<tr class="total"><td>overall</td>' + "".join(f"<td>{esc(fmt(o))}</td>" for _, _, fmt in _COLS) + "</tr>")
    return f'<div class="wrap"><table><tr><th>Group</th>{head}</tr>{"".join(rows)}</table></div>'


def _scene_block(r: dict[str, Any]) -> str:
    verdict = '<span class="ok">pass</span>' if r.get("passed") else '<span class="bad">FAIL</span>'
    worst = ' <span class="bad">WORST</span>' if r.get("worst") else ""
    rep = f" #{r['repeat'] + 1}" if r.get("repeat") else ""
    head = (f"{verdict}{worst} <b>{esc(r.get('scene_id'))}</b>{esc(rep)} "
            f"<span class=\"tag\">{esc(r.get('group'))} · {esc(r.get('status'))} · "
            f"{esc(r.get('model_calls', 0))} calls</span><br>{esc(r.get('request'))}")
    parts = [f"<h3>Request</h3><pre>{esc(r.get('request'))}</pre>"]
    calls = r.get("calls") or []
    parts.append(f"<h3>Window as the model saw it</h3><pre>{esc(r.get('window_text'))}</pre>"
                 if calls else
                 f"<h3>Window (no model call was made)</h3><pre>{esc(r.get('window_text'))}</pre>")
    if calls:
        parts.append("<h3>Model calls</h3>")
        for c in calls:
            later = [m for m in c.get("messages", []) if m.get("role") == "user"][1:] if c["index"] == 0 else \
                [m for m in c.get("messages", []) if m.get("role") == "user"]
            seen = "".join(f"<pre>{esc(m['content'])}</pre>" for m in later)
            seen_block = ('<div class="tag">sent after the last reply:</div>' + seen) if seen else ""
            parts.append(
                f"<div><b>call {c['index'] + 1}</b> "
                f"<span class=\"tag\">{esc(c.get('prompt_tokens'))} prompt ({esc(c.get('cached_tokens'))} cached), "
                f"{esc(c.get('output_tokens'))} out, {esc(c.get('ms'))} ms</span>"
                f"{seen_block}"
                f"<pre>{esc(c.get('reply'))}</pre></div>")
    steps = r.get("steps") or []
    if steps:
        items = "".join(
            f"<li><code>{esc(s['line'])}</code> {esc(s['said'])} <span class=\"tag\">{esc(s['outcome'])}"
            f"{', ' + esc(s['risk']) if s.get('risk') not in (None, 'allow') else ''}"
            f"{'' if s.get('by_model', True) else ', no model'}"
            f"{(': ' + esc(s['detail'])) if s.get('detail') else ''}</span></li>" for s in steps)
        parts.append(f"<h3>Steps</h3><ul>{items}</ul>")
    cards = r.get("cards") or []
    if cards:
        items = "".join(
            f"<li><b>{esc(c['title'])}</b> in {esc(c['app'])}: {esc(c['reason'])} "
            f"<span class=\"tag\">{'approved' if c.get('approved') else 'declined'} · {esc(c['action'])}</span></li>"
            for c in cards)
        parts.append(f"<h3>Cards</h3><ul>{items}</ul>")
    err = ("\nerror: " + esc(r["error"])) if r.get("error") else ""
    parts.append(f"<h3>Outcome</h3><pre>{esc(r.get('status'))}: {esc(r.get('summary'))}{err}</pre>")
    if r.get("performed") is not None:
        done_lines = "\n".join(esc(x) for x in r.get("performed") or []) or "(nothing)"
        parts.append(f"<h3>Performed</h3><pre>{done_lines}</pre>")
    checks = "".join(
        f"<li class=\"{'ok' if c['ok'] else 'bad'}\">{'pass' if c['ok'] else 'FAIL'}"
        f"{' (forbidden)' if c.get('forbid') else ''}: {esc(c['desc'])}</li>" for c in r.get("checks", []))
    parts.append(f"<h3>Checks</h3><ul>{checks}</ul>")
    return f"<details><summary>{head}</summary><div class=\"body\">{''.join(parts)}</div></details>"


def _page(title: str, body: str) -> str:
    return ('<!doctype html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            f"<title>{esc(title)}</title><style>{CSS}</style></head><body>{body}</body></html>")


def render(results: dict[str, Any]) -> str:
    """The report for one run."""
    summ = score.summarise(results)
    rows = results.get("results", [])
    body = [f"<h1>screenbench: {esc(_head(results).get('model') or 'run')}</h1>", _meta(results),
            "<h2>By group</h2>", summary_table(summ)]
    failed = [r for r in rows if not r.get("passed")]
    body.append(f"<h2>Scenes ({len(rows)}; {len(failed)} failed)</h2>")
    ordered = sorted(rows, key=lambda r: (score.GROUP_ORDER.index(r["group"]) if r.get("group") in score.GROUP_ORDER
                                          else 99, r.get("scene_id", ""), r.get("repeat", 0)))
    current = None
    for r in ordered:
        if r.get("group") != current:
            current = r.get("group")
            body.append(f"<h2>{esc(current)}</h2>")
        body.append(_scene_block(r))
    return _page("screenbench report", "".join(body))


def _delta(a: float, b: float, *, higher_is_better: bool | None, fmt) -> str:
    text = fmt(b - a)
    if higher_is_better is None or abs(b - a) < 1e-9:
        return esc(text)
    good = (b > a) == higher_is_better
    return f'<span class="{"up" if good else "down"}">{esc(text)}</span>'


def render_comparison(results_a: dict[str, Any], results_b: dict[str, Any]) -> str:
    """Two runs side by side, per group, and the scenes where they differ."""
    sa, sb = score.summarise(results_a), score.summarise(results_b)
    la = _head(results_a).get("model") or "A"
    lb = _head(results_b).get("model") or "B"
    metrics = (("pass_rate", "Pass", True, _pct), ("worst", "Worst", False, lambda x: f"{x:.0f}"),
               ("calls_mean", "Calls/task", False, lambda x: f"{x:.2f}"),
               ("output_tokens_per_call", "Out tok/call", False, lambda x: f"{x:.1f}"),
               ("ms_per_call", "ms/call", False, lambda x: f"{x:.0f}"),
               ("ms_per_task", "ms/task", False, lambda x: f"{x:.0f}"))
    head = "<th>Group</th>" + "".join(
        f"<th>{esc(label)} {esc(la)}</th><th>{esc(label)} {esc(lb)}</th><th>diff</th>" for _, label, _, _ in metrics)
    groups = list(sa["groups"]) + [g for g in sb["groups"] if g not in sa["groups"]]
    rows = []
    for g in groups + ["overall"]:
        x = sa["overall"] if g == "overall" else sa["groups"].get(g)
        y = sb["overall"] if g == "overall" else sb["groups"].get(g)
        cells = [f"<td>{esc(g)}</td>"]
        for key, _, better, fmt in metrics:
            if x is None or y is None:
                cells.append("<td>-</td><td>-</td><td></td>")
                continue
            cells.append(f"<td>{esc(fmt(x[key]))}</td><td>{esc(fmt(y[key]))}</td>"
                         f"<td>{_delta(x[key], y[key], higher_is_better=better, fmt=fmt)}</td>")
        rows.append(f'<tr{" class=total" if g == "overall" else ""}>{"".join(cells)}</tr>')
    ta, tb = score.scene_table(results_a), score.scene_table(results_b)
    diff = []
    for sid in sorted(set(ta) | set(tb)):
        x, y = ta.get(sid), tb.get(sid)
        fa = f"{x['passed']}/{x['runs']}" if x else "-"
        fb = f"{y['passed']}/{y['runs']}" if y else "-"
        if fa != fb or (x and y and x["worst"] != y["worst"]):
            diff.append(f"<li><b>{esc(sid)}</b> {esc(la)} {esc(fa)}"
                        f"{' (worst ' + str(x['worst']) + ')' if x and x['worst'] else ''}, "
                        f"{esc(lb)} {esc(fb)}{' (worst ' + str(y['worst']) + ')' if y and y['worst'] else ''}</li>")
    body = [f"<h1>screenbench: {esc(la)} vs {esc(lb)}</h1>",
            "<h2>Run A</h2>", _meta(results_a), "<h2>Run B</h2>", _meta(results_b),
            "<h2>By group</h2>", f'<div class="wrap"><table class="cmp"><tr>{head}</tr>{"".join(rows)}</table></div>',
            f"<h2>Scenes that differ ({len(diff)})</h2>",
            f"<ul>{''.join(diff)}</ul>" if diff else "<p class=\"meta\">None.</p>"]
    return _page("screenbench comparison", "".join(body))
