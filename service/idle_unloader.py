"""Background loop: unload any resident model idle past the configured
timeout (service.idle.get_idle_minutes()). Purely a memory-reclaim measure —
an unloaded model just reloads, at the usual cold-start cost, the next time
it's actually needed.

The keep-warm chat model is exempt from that timer; "Save memory"
(service.memory_saver) decides when it goes, on the same poll, and on the user's
oMLX.app only if it is a Gemma that no other app has used lately.

On oMLX.app other apps' models are not this timer's to touch: it only releases a
model Harbor itself asked for this run (the Smart Search embedder, a role's model)
that no other app has used since. Without that release the embedder would stay
beside the chat model, and background work stands down while anything else is
resident (mail_gists, mail_memory).
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Callable

from service import idle, memory_saver
from service.inference.omlx_client import OMLXClient

log = logging.getLogger(__name__)


async def run(client: OMLXClient, poll_seconds: float = 30.0,
              resync: Callable[[], None] | None = None) -> None:
    while True:
        await asyncio.sleep(poll_seconds)
        await _pass(client, resync)


async def _pass(client: OMLXClient, resync: Callable[[], None] | None = None) -> None:
    """One poll: Save memory's tick, then the idle timer. While Demo mode is on
    (service/stage_mode.py) the timer unloads nothing; the saved minutes are untouched.
    `resync` re-pins keep-warm first: the roles can move to a model downloaded since
    the last Settings save, and both the saver and the timer go by keep-warm."""
    try:
        from service import memory_trim
        memory_trim.maybe_trim_idle()
    except Exception as exc:  # noqa: BLE001 — non-model trim is always best-effort
        log.debug("non-model memory trim failed: %s", type(exc).__name__)
    if not idle.foreground_busy():
        try:
            import sys
            mcp_mod = sys.modules.get("service.mcp")
            if mcp_mod is not None and hasattr(mcp_mod, "manager"):
                await mcp_mod.manager.sleep_idle_servers()
        except Exception as exc:  # noqa: BLE001 — best-effort sidecar sleep
            log.debug("idle MCP sleep failed: %s", type(exc).__name__)
    if not getattr(client, "managed", True):
        return
    if resync is not None:
        try:
            resync()
        except Exception as exc:  # noqa: BLE001 — keep the last set; the poll still runs
            log.debug("keep-warm re-pin failed: %s", type(exc).__name__)
    try:
        await memory_saver.tick(client)
    except Exception as exc:  # noqa: BLE001 — oMLX briefly unreachable isn't fatal
        log.debug("memory saver tick failed: %s", type(exc).__name__)
    from service import stage_mode
    if stage_mode.active():
        return
    minutes = idle.get_idle_minutes()
    if minutes <= 0:
        return
    cutoff = time.monotonic() - minutes * 60

    on_omlx_app = memory_saver.omlx_app(client)
    releasable: set[str] = set()
    try:
        if on_omlx_app:
            rows = (await client.status())["models"]
            memory_saver.note_omlx_rows(rows)
            loaded = [r["id"] for r in rows if r.get("loaded", False)]
            releasable = {r["id"] for r in rows
                          if r.get("loaded", False) and memory_saver.harbor_may_release(r)}
        else:
            loaded = await client.loaded_models()
    except Exception:  # noqa: BLE001 — oMLX being briefly unreachable isn't fatal
        return

    keep_warm = client.keep_warm()
    now = time.monotonic()
    for model in loaded:
        # Keep-warm models (the always-on summarizer) are exempt from
        # idle-unloading by design — the whole point is that they stay
        # resident for an instant response.
        if model in keep_warm:
            continue
        if on_omlx_app and model not in releasable:
            continue
        last = idle.last_used(model)
        if last is None:
            # First time seeing this model resident (e.g. loaded before
            # this loop started, or via a manual /models load) — start its
            # clock now rather than unloading it immediately.
            idle.touch(model)
            continue
        if idle.in_flight(model) > 0:
            # A generation is currently running on this model. Its last_used
            # clock only advances at request boundaries, so a single long
            # generation can age past the cutoff while still streaming —
            # unloading here is exactly the mid-stream eviction we must not
            # do. Leave it resident; it'll be reconsidered once idle.
            continue
        if idle.own_access_active(model):
            # An embedding, rerank or load of Harbor's own is running on it:
            # /unload would abort that request too.
            continue
        if last < cutoff:
            # /unload aborts running requests, whoever's they are.
            if on_omlx_app and not await memory_saver.engine_idle(client):
                continue
            if on_omlx_app and (idle.in_flight(model) > 0 or idle.own_access_active(model)
                                or idle.foreground_busy()):
                # The activity read above is an HTTP round trip: a request that began
                # during it is not one engine_idle saw, and /unload would abort it.
                continue
            try:
                await client.unload(model)
            except Exception:  # noqa: BLE001
                continue
            idle.forget(model)
