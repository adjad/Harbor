"""kit/paint.py without GTK: what a PyGObject that cannot hand cairo objects over (3.5x on Ubuntu 26.04
without the cairo bridge) does to the card's drawing and input region."""
from __future__ import annotations

import math
import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "linux"))

from harbor_shell.kit import icons, paint  # noqa: E402


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(paint, "_bridge", None)
    monkeypatch.setattr(paint, "_said_region", False)


def ends(pen):
    return [v[-2:] for verb, v in pen.ops[0][1] if verb != "close"]


def test_an_arc_is_quarter_turns_of_curves_on_the_circle():
    pen = paint.Pen()
    pen.arc(8, 8, 4, 0, 2 * math.pi)
    pen.close_path()
    pen.fill()
    verbs = [verb for verb, _ in pen.ops[0][1]]
    assert verbs == ["move", "cubic", "cubic", "cubic", "cubic", "close"]
    for x, y in ends(pen):
        assert math.isclose(math.hypot(x - 8, y - 8), 4, abs_tol=1e-9)
    mid = paint.Pen()
    mid.arc(0, 0, 1, 0, math.pi / 2)
    mid.stroke()
    (_, (x1, y1, x2, y2, x3, y3)) = mid.ops[0][1][1]
    # the curve's middle lies on the circle within cairo's own tolerance
    bx = 0.125 * 1 + 0.375 * x1 + 0.375 * x2 + 0.125 * x3
    by = 0.125 * 0 + 0.375 * y1 + 0.375 * y2 + 0.125 * y3
    assert abs(math.hypot(bx, by) - 1) < 1e-3


def test_an_arc_after_a_point_joins_it_with_a_line_and_angles_wrap_as_in_cairo():
    pen = paint.Pen()
    pen.move_to(0, 0)
    pen.arc(10, 0, 1, math.pi, math.pi / 2)        # end before start: cairo adds a full turn
    pen.stroke()
    verbs = [verb for verb, _ in pen.ops[0][1]]
    assert verbs[:2] == ["move", "line"] and verbs.count("cubic") == 3
    assert pen.ops[0][1][1][1] == pytest.approx((9, 0))


def test_translate_and_scale_reach_points_and_line_width_and_restore_undoes_them():
    pen = paint.Pen()
    pen.translate(2, 3)
    pen.save()
    pen.scale(2, 2)
    pen.set_line_width(1.5)
    pen.set_source_rgba(0.1, 0.2, 0.3, 0.4)
    pen.move_to(1, 1)
    pen.line_to(4, 1)
    assert pen.get_current_point() == (4, 1), "cairo gives the current point in user units"
    pen.stroke()
    pen.restore()
    pen.move_to(1, 1)
    pen.line_to(2, 1)
    pen.stroke()
    (_, points, colour, width, *_), (_, after, _, width_after, *_) = pen.ops
    assert points == [("move", (4, 5)), ("line", (10, 5))] and colour == (0.1, 0.2, 0.3, 0.4) and width == 3
    assert after == [("move", (3, 4)), ("line", (4, 4))] and width_after == 2
    with pytest.raises(ValueError):
        pen.scale(1, 2)


def test_every_icon_draws_on_a_pen_and_the_tick_is_cut_out_of_the_disc():
    for name in icons.ICONS:
        pen = paint.Pen()
        icons.draw(pen, name, 24, (1, 1, 1, 1))
        assert pen.ops, name
        assert all(op[3] > 0 for op in pen.ops), name
    pen = paint.Pen()
    icons.draw(pen, "done", 24, (1, 1, 1, 1))
    assert [op[6] for op in pen.ops] == [False, True] and pen.ops[0][0] == "fill" and pen.ops[1][0] == "stroke"


def fake_gi(monkeypatch, foreign):
    gi = types.ModuleType("gi")
    gi.require_foreign = foreign
    monkeypatch.setitem(sys.modules, "gi", gi)


def test_without_the_cairo_bridge_it_is_asked_once(monkeypatch):
    asked = []

    def refuse(name):
        asked.append(name)
        raise ImportError("No module named 'gi._gi_cairo'")

    fake_gi(monkeypatch, refuse)
    assert paint.bridge() is False and paint.bridge() is False and asked == ["cairo"]


class Snapshot:
    def __init__(self):
        self.asked = 0

    def append_cairo(self, _rect):
        self.asked += 1
        raise TypeError("Couldn't find foreign struct converter for 'cairo.Context'")


def test_a_snapshot_that_cannot_hand_over_its_context_draws_with_the_pen_from_then_on(monkeypatch, capsys):
    monkeypatch.setattr(paint, "_bridge", True)
    graphene = types.SimpleNamespace(Rect=lambda: types.SimpleNamespace(init=lambda *a: a))
    repository = types.ModuleType("gi.repository")
    repository.Graphene = graphene
    monkeypatch.setitem(sys.modules, "gi.repository", repository)
    emitted = []
    monkeypatch.setattr(paint.Pen, "emit", lambda pen, snapshot: emitted.append(len(pen.ops)))
    snapshot = Snapshot()
    for _frame in range(3):
        paint.draw_icon(snapshot, 16, 16, lambda cr: icons.draw(cr, "done", 16, (1, 1, 1, 1)))
    assert snapshot.asked == 1, "one try, never again each frame"
    assert emitted == [2, 2, 2]
    assert capsys.readouterr().err.count("draws without pycairo") == 1


def test_an_input_region_pycairo_cannot_pass_is_left_alone_and_said_once(monkeypatch, capsys):
    monkeypatch.setattr(paint, "_bridge", True)
    cairo = types.ModuleType("cairo")
    cairo.RectangleInt = lambda *a: a

    def region(_rect):
        raise KeyError("could not find foreign type Region")

    cairo.Region = region
    monkeypatch.setitem(sys.modules, "cairo", cairo)
    set_ = []
    surface = types.SimpleNamespace(set_input_region=set_.append)
    for _frame in range(3):
        assert paint.input_rect(surface, 1, 2, 3, 4) is False
    err = capsys.readouterr().err
    assert set_ == [] and paint._bridge is False
    assert err.count("takes presses beside the card") == 1 and err.count("draws without pycairo") == 1


def test_with_the_bridge_the_region_is_cairos(monkeypatch):
    monkeypatch.setattr(paint, "_bridge", True)
    cairo = types.ModuleType("cairo")
    cairo.RectangleInt = lambda *a: ("rect", a)
    cairo.Region = lambda rect: ("region", rect)
    monkeypatch.setitem(sys.modules, "cairo", cairo)
    set_ = []
    assert paint.input_rect(types.SimpleNamespace(set_input_region=set_.append), 1, 2, 3, 4)
    assert set_ == [("region", ("rect", (1, 2, 3, 4)))]


def test_the_pictures_job_can_draw_without_the_bridge(monkeypatch):
    monkeypatch.setenv("HARBOR_DRAW_WITHOUT_CAIRO", "1")
    fake_gi(monkeypatch, lambda _name: None)
    assert paint.bridge() is False


def test_the_orb_glow_is_rings_from_white_to_clear():
    stops = ((0.0, (1, 1, 1, 1)), (0.5, (0.85, 0.85, 0.85, 0.55)), (1.0, (0.7, 0.7, 0.7, 0)))
    pen = paint.Pen()
    paint.glow_rings(pen, 28, stops, rings=14)
    assert len(pen.ops) == 14 and all(op[0] == "stroke" for op in pen.ops)
    alphas = [op[2][3] for op in pen.ops]
    assert alphas == sorted(alphas, reverse=True) and alphas[0] > 0.9 and alphas[-1] < 0.05
    outer = max(math.hypot(x - 14, y - 14) for verb, v in pen.ops[-1][1] if verb != "close" for x, y in [v[-2:]])
    assert outer + pen.ops[-1][3] / 2 <= 14.1, "the glow stays inside its square"
