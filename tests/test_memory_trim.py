"""Tests for active non-model memory reclamation, lazy heavy imports, compact
Smart Search vector storage, idle Laya/MCP sleep, and /diagnostics/memory."""
from __future__ import annotations

import asyncio
from array import array
from collections import OrderedDict
import sqlite3
import sys

from service import idle, memory_trim
from service.config.endpoints import Endpoint, Target
from service.search import embedder, engine
from service.search.chunker import chunk


def test_temporal_facts_lazy_regex_compilation_and_clear():
    from datetime import datetime, timezone as dt_timezone
    from service import temporal_facts

    temporal_facts._clear_compiled_patterns()
    assert temporal_facts._EXPR_COMPILED is None
    assert temporal_facts._TIME_COMPILED is None

    res = temporal_facts.extract_temporal_facts(
        "Submit report by Friday at 5pm PST",
        captured_at=datetime(2026, 12, 20, 12, 0, tzinfo=dt_timezone.utc),
        timezone="America/Los_Angeles",
        evidence=None,
    )
    assert res.facts
    assert temporal_facts._EXPR_COMPILED is not None

    temporal_facts._clear_compiled_patterns()
    assert temporal_facts._EXPR_COMPILED is None
    assert temporal_facts._TIME_COMPILED is None


def test_embedder_stores_compact_arrays_and_enforces_limits():
    saved_cache = embedder._cache
    saved_max_docs = embedder._CACHE_MAX_DOCS
    saved_max_bytes = embedder._CACHE_MAX_BYTES
    orig_embed = embedder._embed
    try:
        embedder._cache = OrderedDict()
        embedder._CACHE_MAX_DOCS = 10
        embedder._CACHE_MAX_BYTES = 2048  # fits only a few tiny vectors

        target = Target(
            role="embedding",
            endpoint=Endpoint(name="local", base_url="http://127.0.0.1:8000",
                              credential_ref="local_omlx", managed=True),
            model="embed-unit",
            dimensions=64,
        )

        async def fake_embed(texts, *, timeout, target=None):
            return [[3.0, 4.0] + [0.0] * 62 for _ in texts]

        embedder._embed = fake_embed
        chunks = chunk("Paragraph one about budgets and schedules.")
        got = asyncio.run(embedder.index_document("doc-1", chunks, target=target))
        assert isinstance(got, list) and isinstance(got[0], list)
        assert got[0][:2] == [0.6, 0.8]

        # Stored compactly as C double arrays inside _cache
        stored = next(iter(embedder._cache.values()))
        assert isinstance(stored[0], array)
        assert stored[0].typecode == "d"

        # Fill multiple docs so byte cap evicts older entries
        for i in range(6):
            asyncio.run(embedder.index_document(f"doc-many-{i}", chunks * 2, target=target))
        stats = embedder.cache_stats()
        assert stats["bytes"] <= embedder._CACHE_MAX_BYTES
        assert stats["docs"] < 6

        evicted = embedder.trim_cache(keep=1)
        assert len(embedder._cache) == 1
        assert evicted >= 0
    finally:
        embedder._cache = saved_cache
        embedder._CACHE_MAX_DOCS = saved_max_docs
        embedder._CACHE_MAX_BYTES = saved_max_bytes
        embedder._embed = orig_embed


def test_memory_trim_skips_when_foreground_busy(monkeypatch):
    monkeypatch.setattr(idle, "foreground_busy", lambda: True)
    assert memory_trim.maybe_trim_idle(min_interval_s=0.0) is None


def test_memory_trim_reclaims_caches_and_shrinks_sqlite(tmp_path):
    from service.tools import notes_tools
    from service.router import reranker

    # Populate caches
    for i in range(600):
        notes_tools.stem_keys(f"trimword{i}ing")
    assert notes_tools.stem_keys.cache_info().currsize >= 600

    reranker._lexical_index()
    assert reranker._LEXICAL is not None

    # Register a temporary SQLite connection
    db_path = tmp_path / "trim_test.db"
    conn = sqlite3.connect(str(db_path))
    try:
        memory_trim.configure_sqlite_connection(conn)
        cache_sz = conn.execute("PRAGMA cache_size").fetchone()[0]
        assert cache_sz == memory_trim.SQLITE_CACHE_SIZE_KB
        conn.execute("CREATE TABLE t (x TEXT)")
        conn.executemany("INSERT INTO t VALUES (?)", [("a" * 500,) for _ in range(50)])
        conn.commit()

        report = memory_trim.trim(aggressive=True)
        assert report["sqlite_shrunk"] >= 1
        assert report["caches_trimmed"].get("notes_stem_entries", 0) >= 600
        assert report["caches_trimmed"].get("reranker_lexical") == 1
        assert notes_tools.stem_keys.cache_info().currsize == 0
        assert reranker._LEXICAL is None
    finally:
        conn.close()


def test_laya_classifier_unload_if_idle(monkeypatch):
    from service.inference import super_model

    orig_agent = super_model._agent
    orig_used = super_model._last_used_at
    orig_loading = super_model._loading
    orig_failed = super_model._load_failed
    monkeypatch.setattr(super_model, "_laya_package_available", lambda: True)
    try:
        super_model._agent = object()
        super_model._loading = False
        super_model._load_failed = False
        super_model._last_used_at = 1.0  # long ago

        assert super_model.laya_router_status() == "ready"
        # Not idle long enough when threshold is huge
        assert super_model.unload_if_idle(idle_seconds=10**9) is False
        assert super_model._agent is not None

        # Unloads when idle past threshold
        assert super_model.unload_if_idle(idle_seconds=1.0) is True
        assert super_model._agent is None
        assert super_model.laya_router_status() == "not_loaded"
    finally:
        super_model._agent = orig_agent
        super_model._last_used_at = orig_used
        super_model._loading = orig_loading
        super_model._load_failed = orig_failed


def test_mcp_server_idle_sleep_and_wake_on_demand():
    from service.mcp import MCPServer

    script = r'''
read line
printf '%s\n' '{"jsonrpc":"2.0","id":1,"result":{"protocolVersion":"2024-11-05","capabilities":{}}}'
read line
read line
printf '%s\n' '{"jsonrpc":"2.0","id":2,"result":{"tools":[{"name":"ping","description":"ping","inputSchema":{"type":"object"}}]}}'
while read line; do
  printf '%s\n' '{"jsonrpc":"2.0","id":3,"result":{"content":[{"type":"text","text":"pong"}]}}'
done
'''

    async def go():
        server = MCPServer("test_sleep", {"command": "sh", "args": ["-c", script]})
        try:
            assert await server.start(), server.error
            assert server.running and not server.sleeping
            assert [t["name"] for t in server.tools] == ["ping"]

            # Put server to sleep when idle
            assert await server.sleep_if_idle(idle_seconds=0.0) is True
            assert not server.running
            assert server.sleeping is True
            # Tools remain known while sleeping
            assert [t["name"] for t in server.tools] == ["ping"]

            # Calling a tool transparently wakes the server
            out = await server.call_tool("ping", {})
            assert out == "pong"
            assert server.running
            assert server.sleeping is False
        finally:
            await server.stop()

    asyncio.run(go())


def test_diagnostics_memory_endpoint_and_models_memory_unchanged():
    from service import main

    snap = asyncio.run(main.diagnostics_memory())
    assert snap["pid"] > 0
    assert snap["loaded_modules"] == len(sys.modules)
    assert isinstance(snap["caches"], dict)
    if sys.platform == "darwin":
        assert isinstance(snap["phys_footprint_bytes"], int) and snap["phys_footprint_bytes"] > 0
        assert isinstance(snap["rss_bytes"], int) and snap["rss_bytes"] > 0
