"""Interface 3 (docs/linux/BUILD_PLAN.md): page discovery, confirmation answers, the fake
context, icons and tokens. Plain Python: no display and no GTK."""
from __future__ import annotations

import re
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

LINUX = Path(__file__).resolve().parents[1] / "linux"
sys.path.insert(0, str(LINUX))

from harbor_shell.kit import icons, tokens  # noqa: E402
from harbor_shell.kit.fake import FakeContext  # noqa: E402
from harbor_shell.pages import Answer, ConfirmCard, PageSpec, discover  # noqa: E402


def spec(**changes) -> PageSpec:
    return PageSpec(**{"id": "day", "title": "Day", "order": 30, "build": lambda _ctx: None, **changes})


def test_a_page_spec_takes_exactly_what_the_build_plan_shows():
    page = PageSpec(id="day", title="Day", order=30, wide=True, build=lambda _ctx: None)
    assert page.tab and not page.optional and page.unavailable() == ""


@pytest.mark.parametrize("changes", [{"id": "My Day"}, {"id": ""}, {"max_height": 0}, {"max_height": 1.5}])
def test_a_bad_page_spec_is_refused(changes):
    with pytest.raises(ValueError):
        spec(**changes)


def make_pages(tmp_path, monkeypatch, name, **pages) -> str:
    root = tmp_path / name
    root.mkdir()
    (root / "__init__.py").write_text("")
    for page, body in pages.items():
        (root / page).mkdir()
        (root / page / "__init__.py").write_text(textwrap.dedent(body))
    monkeypatch.syspath_prepend(str(tmp_path))
    return name


def test_pages_are_found_in_order_and_a_broken_one_is_reported_not_fatal(tmp_path, monkeypatch):
    head = "from harbor_shell.pages import PageSpec\n"
    package = make_pages(
        tmp_path, monkeypatch, "pages_under_test",
        late=head + "PAGE = PageSpec(id='late', title='Late', order=20, build=lambda c: None)",
        early=head + "PAGE = PageSpec(id='early', title='Early', order=10, build=lambda c: None)",
        broken="raise RuntimeError('no such thing')",
        leaves="raise SystemExit(3)",
        empty="", misnamed=head + "PAGE = PageSpec(id='other', title='X', order=1, build=lambda c: None)")
    pages, problems = discover(package)
    assert [p.id for p in pages] == ["early", "late"]
    assert set(problems) == {"broken", "leaves", "empty", "misnamed"}
    assert "no such thing" in problems["broken"]


def test_ctrl_c_while_a_page_loads_still_stops_harbor(tmp_path, monkeypatch):
    package = make_pages(tmp_path, monkeypatch, "pages_stopped", stopped="raise KeyboardInterrupt")
    with pytest.raises(KeyboardInterrupt):
        discover(package)


def test_every_real_page_loads():
    pages, problems = discover()
    assert problems == {}
    assert len({p.order for p in pages}) == len(pages), "two pages share an order"


def test_listing_pages_and_using_the_fake_never_loads_gtk():
    code = ("import sys; from harbor_shell.pages import discover; from harbor_shell.kit import fake, icons, tokens; "
            "discover(); sys.exit('gi' in sys.modules or 'cairo' in sys.modules)")
    assert subprocess.run([sys.executable, "-c", code], env={"PYTHONPATH": str(LINUX)}).returncode == 0


def test_an_answer_is_a_no_unless_someone_said_yes():
    assert not Answer() and not Answer(always=True) and Answer(allowed=True)
    assert not Answer(allowed=False, always=True).always and Answer(allowed=True, always=True).always
    ctx = FakeContext(answers=[Answer(True)])
    assert ctx.confirm(ConfirmCard("Send it?"))
    assert not ctx.confirm(ConfirmCard("Send it again?")), "with no answer left, the answer is no"
    heard = []
    assert ctx.confirm(ConfirmCard("Later?"), heard.append) is None
    assert heard == [Answer()]


def test_the_fake_service_records_calls_and_can_answer_late():
    ctx, seen = FakeContext(), []
    ctx.api.reply("GET", "/day", {"n": 1})
    ctx.api.reply("GET", "/day", {"n": 2})
    for _ in range(3):
        ctx.api.get("/day", None, lambda status, body: seen.append((status, body["n"])))
    assert seen == [(200, 1), (200, 2), (200, 2)]
    ctx.api.post("/missing", {"a": 1}, lambda status, _body: seen.append(status))
    assert seen[-1] == 404 and ctx.api.sent("POST", "/missing") == [{"a": 1}]
    ctx.api.hold = True
    ctx.api.get("/day", None, lambda *_: seen.append("late"))
    assert seen[-1] == 404
    ctx.api.flush()
    assert seen[-1] == "late"


def test_a_cancelled_stream_says_nothing_more():
    ctx, seen = FakeContext(), []
    handle = ctx.api.stream("/agent", {}, seen.append, lambda *_: seen.append("done"))
    assert handle.method == "POST" and ctx.api.calls[-1].http_method == "POST"
    handle.send({"type": "text", "text": "a"})
    handle.cancel()
    handle.send({"type": "text", "text": "b"})
    handle.finish()
    assert seen == [{"type": "text", "text": "a"}]
    get_handle = ctx.api.stream("/research/jobs/j1/events?after=0", None, seen.append, method="GET")
    assert get_handle.method == "GET" and ctx.api.calls[-1].http_method == "GET"


def test_showing_hiding_events_and_timers():
    ctx, seen = FakeContext(), []
    ctx.on_show(lambda: seen.append(dict(ctx.args)))
    ctx.on_hide(lambda: seen.append("hidden"))
    stop = ctx.events.on("sync", lambda e: seen.append(e["n"]))
    ctx.show(item="x")
    ctx.events.emit("sync", n=1)
    stop()
    ctx.events.emit("sync", n=2)
    ctx.after(5, lambda: seen.append("five"))
    ctx.after(1, lambda: seen.append("one"))
    ctx.after(2, lambda: seen.append("never"))()
    ctx.run_timers()
    ctx.after(1, lambda: seen.append("left"))
    ctx.hide()
    ctx.run_timers()
    assert seen == [{"item": "x"}, 1, "one", "five", "hidden"]


def test_every_icon_name_resolves():
    assert all(icons.resolve(name) in icons.ICONS for name in [*icons.ICONS, *icons.SF])
    with pytest.raises(KeyError):
        icons.resolve("no.such.icon")


def test_the_stylesheet_follows_text_size_contrast_and_motion():
    plain, large = tokens.css(), tokens.css(tokens.Tokens(scale=1.3))
    assert ".h-text-reading { font-size: 14px; }" in plain
    assert ".h-text-reading { font-size: 18.2px; }" in large
    assert tokens.Tokens(contrast=True).muted != tokens.Tokens().muted
    assert "120ms" in plain and "120ms" not in tokens.css(tokens.Tokens(reduced_motion=True))
    assert plain.count("{") == plain.count("}") and not re.search(r"\{\{|\}\}|None", plain)


def test_the_tokens_are_the_mac_apps():
    """The same numbers as HarborTextRole and Theme, read from the Swift source."""
    swift = (LINUX.parent / "app/Sources/HarborApp/Theme.swift").read_text()
    for role, size in re.findall(r"case \(\.(\w+), \.notch\): return (\d+)", swift):
        assert tokens.TEXT[role] == float(size), role
    for name in ("danger", "attention", "ok", "teal", "blue"):
        dark = re.search(rf"let {name}:.*0x(\w{{6}})\)\s*$", swift, re.M).group(1)
        mine = {"danger": "bad", "attention": "warn"}.get(name, name)
        assert getattr(tokens.Tokens, mine) == f"#{dark}", name
