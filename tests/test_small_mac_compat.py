"""Harbor on any Apple-silicon Mac with 8 GB or more: a simulated 8 GB M1 end to end,
every chip generation and tier, and chips newer than the table.

Pure Python: the memory and chip readings are stubbed (HARBOR_SIMULATE_MEMORY_GB,
HARBOR_PERF_CLASS, a fake sysconf and sysctl), so this never reads the host's real RAM or
chip, starts an engine, loads a model or opens a port. What it cannot prove is how a real
8 GB or M1-M4 Mac behaves under load; see the PR notes.
"""
from __future__ import annotations

import pytest

from service.engine import manager
from service.inference import throughput as tp
from service.setup import catalog
from service.setup import hardware as hw

GIB = 2**30
E2B = catalog.GEMMA_E2B_MTP


@pytest.fixture
def m1_8gb(monkeypatch):
    """A base M1 with 8 GB, seen through every reading Harbor takes."""
    real = 8 * GIB
    page = 16384
    monkeypatch.setattr(manager.os, "sysconf",
                        lambda name: {"SC_PAGE_SIZE": page, "SC_PHYS_PAGES": real // page}[name])
    monkeypatch.delenv(hw.SIMULATE_MEMORY_ENV, raising=False)
    monkeypatch.setenv("HARBOR_PERF_CLASS", "m1")
    sysctl = {"hw.memsize": str(real), "machdep.cpu.brand_string": "Apple M1"}
    return hw.detect_hardware(lambda args: sysctl.get(args[0], ""))


def test_an_8gb_m1_is_offered_e2b_and_nothing_heavier(m1_8gb):
    assert m1_8gb.ram_gb == 8
    rec = catalog.recommend(m1_8gb.ram_gb, [])
    assert rec["get"] == E2B.id and rec["fits"] is True and rec["warning"] is None
    assert [m.id for m in catalog.PRIMARY_MODELS if catalog.fits_memory(m, 8)] == [E2B.id]


def test_e2b_with_a_full_16k_window_stays_under_the_8gb_engine_ceiling(m1_8gb):
    ceiling = manager.harbor_memory(manager.physical_memory_bytes())["memory_guard_custom_ceiling_gb"]
    assert ceiling == 7.2
    assert E2B.engine_profile["max_context_window"] == 16384
    weights_gib = E2B.size_gb * 1e9 / GIB * catalog.LOAD_OVERHEAD + catalog.LOAD_WORKING_GIB
    # KV at 16k tokens: 3 full-attention layers own a cache (K+V, 512 dims, 1 KV head, bf16);
    # 12 sliding layers keep at most 1,024 tokens of 256 dims. About 0.11 GB.
    kv_gb = (3 * 2 * 512 * 2 * 16384 + 12 * 2 * 256 * 2 * 1024) / 1e9
    assert weights_gib * GIB / 1e9 + kv_gb < ceiling - 1.0   # a gigabyte left for prefill bursts
    # Measured on the M5 Pro with the 8 GB setting: 4.8 GB engine peak.


def test_m1_budgets_are_longer_than_m5_pro_and_trim_optional_work(m1_8gb, monkeypatch):
    m1 = tp.perf_class()
    assert m1.name == "m1" and m1.slow
    m1_budget = tp.local_timeout(30, prompt_tokens=6000, out_tokens=600)
    monkeypatch.setenv("HARBOR_PERF_CLASS", "m5_pro")
    assert not tp.perf_class().slow
    assert tp.local_timeout(30, prompt_tokens=6000, out_tokens=600) < m1_budget


@pytest.mark.parametrize("gen", [1, 2, 3, 4, 5])
@pytest.mark.parametrize("tier", ["", " Pro", " Max", " Ultra"])
def test_every_generation_and_tier_resolves_to_a_known_class(gen, tier):
    found = tp.classify(f"Apple M{gen}{tier}")
    assert found.known and found.prefill_tps > 0 and found.decode_tps > 0
    assert found.name.startswith("m") and int(found.name[1:].split("_")[0]) <= gen
    if tier:
        assert found.name.endswith(tier.strip().lower())


@pytest.mark.parametrize("brand", ["Apple M6", "Apple M7 Pro", "Apple M9 Max", "Apple M12 Ultra"])
def test_a_chip_newer_than_the_table_takes_the_newest_known_of_its_tier(brand):
    found = tp.classify(brand)
    assert found.known
    newest = tp.classify(brand.replace(brand.split()[1], "M5"))
    if "Ultra" in brand:   # no M4 or M5 Ultra in the table: the newest Ultra known
        assert found.name.endswith("_ultra")
    else:
        assert found == newest


@pytest.mark.parametrize("brand", ["", "Apple processor", "Virtual Apple", "Intel(R) Core(TM) i7", "Apple M0"])
def test_an_unreadable_chip_gets_the_slowest_budgets_and_keeps_every_feature(brand):
    found = tp.classify(brand)
    assert not found.known and not found.slow
    assert found.decode_tps <= min(c.decode_tps for c in tp._CLASSES.values())
    assert found.prefill_tps <= min(c.prefill_tps for c in tp._CLASSES.values())


@pytest.mark.parametrize("gb", [8, 12, 16, 24, 32, 64, 128])
def test_every_supported_memory_size_gets_a_model_that_fits_and_a_ceiling_above_it(gb):
    rec = catalog.recommend(gb, [])
    assert rec["fits"] is True and rec["warning"] is None
    model = catalog.by_id(rec["get"])
    ceiling = manager.harbor_memory(gb * GIB)["memory_guard_custom_ceiling_gb"]
    needed_gb = (model.size_gb * 1e9 / GIB * catalog.LOAD_OVERHEAD + catalog.LOAD_WORKING_GIB) * GIB / 1e9
    assert needed_gb < ceiling
    assert (model.id == E2B.id) == (gb < 16)


# Deadlines that were fixed at M5 Pro speed now grow on a slower chip (never shrink).

def _brief_timeout(monkeypatch, perf: str, material: str) -> float:
    import asyncio

    from service.assistant import brief
    monkeypatch.setenv("HARBOR_PERF_CLASS", perf)
    monkeypatch.setattr(tp, "_slowdown", 1.0)
    seen: list[float] = []

    async def fake_wait_for(coro, timeout):
        coro.close()
        seen.append(timeout)
        raise asyncio.TimeoutError

    monkeypatch.setattr(brief.asyncio, "wait_for", fake_wait_for)
    with pytest.raises(asyncio.TimeoutError):
        asyncio.run(brief._brief_synthesis("Summarize.", material, model="fixture-model"))
    return seen[0]


def test_brief_summaries_get_an_m1_its_time_and_an_m5_pro_its_12_seconds(monkeypatch):
    material = "A message line from a group chat about Friday's plans.\n" * 200   # ~11k chars
    assert _brief_timeout(monkeypatch, "m5_pro", "short") == 12.0
    m1 = _brief_timeout(monkeypatch, "m1", material)
    assert m1 > 30.0   # 512 tokens written at 22 tok/s alone is over 23 s


def test_mail_memory_and_reply_drafts_take_their_deadline_from_the_chip():
    import inspect

    from service.assistant import email_reply_api
    from service.mail_memory import runner
    assert "throughput.local_timeout(" in inspect.getsource(runner._reply)
    reply = inspect.getsource(email_reply_api._model_reply)
    # Scaled, but never past the whole draft call, which the composer's 90 s wait allows for.
    assert "throughput.local_timeout(" in reply and "min(_DRAFT_REPLY_S" in reply
