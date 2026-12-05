"""Chip-aware time budgets (service/inference/throughput.py)."""
import pytest

from service.inference import throughput as tp


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.delenv("HARBOR_PERF_CLASS", raising=False)
    tp._reset_for_tests()
    yield
    tp._reset_for_tests()


@pytest.mark.parametrize("brand,name", [
    ("Apple M1", "m1"), ("Apple M1 Pro", "m1_pro"), ("Apple M1 Max", "m1_max"),
    ("Apple M1 Ultra", "m1_ultra"), ("Apple M2", "m2"), ("Apple M2 Pro", "m2_pro"),
    ("Apple M3", "m3"), ("Apple M3 Pro", "m3_pro"), ("Apple M3 Max", "m3_max"),
    ("Apple M4", "m4"), ("Apple M4 Pro", "m4_pro"), ("Apple M4 Max", "m4_max"),
    ("Apple M5 Pro", "m5_pro"),
    ("Apple M4 Ultra", "m3_ultra"),      # no M4 Ultra in the table: nearest older Ultra
    ("Apple M9 Max", "m5_max"),          # future generation: newest known of its tier
    ("", "unknown"), ("Intel(R) Core(TM) i5", "unknown"), ("Apple silicon", "unknown"),
])
def test_classify(brand, name):
    assert tp.classify(brand).name == name


def test_forced_class(monkeypatch):
    monkeypatch.setenv("HARBOR_PERF_CLASS", "m4_pro")
    assert tp.perf_class().name == "m4_pro"
    monkeypatch.setenv("HARBOR_PERF_CLASS", "nonsense")
    assert tp.perf_class().name == "unknown"


def test_unknown_chip_gets_slow_budgets_but_keeps_features():
    unknown, m1 = tp.classify("Apple silicon"), tp.classify("Apple M1")
    assert (unknown.prefill_tps, unknown.decode_tps) == (m1.prefill_tps, m1.decode_tps)
    assert m1.slow and not unknown.slow and not unknown.known


def test_budget_never_below_base_and_unchanged_on_m5_pro(monkeypatch):
    monkeypatch.setenv("HARBOR_PERF_CLASS", "m5_pro")
    # A 6k-token digest with 500 out tokens fits the M5 Pro's fixed 20 s.
    assert tp.local_timeout(20.0, prompt_tokens=6000, out_tokens=500) == 20.0


def test_budget_grows_on_base_m1(monkeypatch):
    monkeypatch.setenv("HARBOR_PERF_CLASS", "m1")
    t = tp.local_timeout(20.0, prompt_tokens=6000, out_tokens=500)
    assert t > 40.0
    assert tp.local_timeout(20.0, prompt_tokens=6000, out_tokens=500, cap_s=30.0) == 30.0
    assert tp.local_timeout(20.0, cap_s=5.0) == 20.0   # a cap never cuts the base


def test_chars_and_images_count(monkeypatch):
    monkeypatch.setenv("HARBOR_PERF_CLASS", "m2")
    assert tp.estimate_seconds(prompt_chars=3500) == pytest.approx(tp.estimate_seconds(prompt_tokens=1000))
    assert tp.estimate_seconds(images=2) > tp.estimate_seconds()


def test_observe_moves_the_estimate_within_bounds(monkeypatch):
    monkeypatch.setenv("HARBOR_PERF_CLASS", "m3")
    before = tp.estimate_seconds(4000, 300)
    for _ in range(50):
        tp.observe(4000, 300, before * 10)
    assert tp.slowdown() == pytest.approx(3.0)
    for _ in range(50):
        tp.observe(4000, 300, before * 0.01)
    assert tp.slowdown() == pytest.approx(0.6)
    tp._reset_for_tests()
    tp.observe(10, 2, 100.0)       # tiny call: ignored
    assert tp.slowdown() == 1.0


def test_timeout_errors_stay_timeout_errors():
    assert issubclass(tp.EngineBusy, TimeoutError)
    assert issubclass(tp.LocalTooSlow, TimeoutError)


def test_cloud_mode_defers_to_cloud_rule(monkeypatch):
    from service.inference import remote_policy
    monkeypatch.setattr(remote_policy, "cloud_everything_active", lambda: True)
    monkeypatch.setattr(remote_policy, "cloud_call_timeout",
                        lambda base, out, input_chars=0: 999.0)
    assert tp.local_timeout(20.0, out_tokens=100) == 999.0
