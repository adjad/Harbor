"""Harbor Air — periodic assistant node.

FastAPI on :8767, on loopback and this Mac's Tailscale address (config.bind_hosts).
Three clients talk to it:

  * **HarborAirReader.app** (localhost) pushes Mail/Messages content and polls for
    reminders to create. It exists as a separate signed .app because macOS TCC
    grants attach to a process bundle — a Python process cannot hold Mail
    Automation or Full Disk Access in any usable way.
  * **The scheduler** (in-process) fires the seven daily runs.
  * **The Pro** pulls summaries whenever it wakes up.

This is a SEPARATE service from ~/HarborAir/air_service.py (port 8766, a disabled
routing experiment with known-stale rules). Do not merge them.

Run:  python3 air_periodic.py
"""

from __future__ import annotations

import asyncio
import hmac
import logging
import socket
import time
from contextlib import asynccontextmanager
from typing import Any

import uvicorn
from fastapi import Body, Depends, FastAPI, Header, HTTPException, Query
from fastapi.responses import JSONResponse

from harborair import config, jobs, model, readers, scheduler, store

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("harborair")

@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Startup/shutdown. Uses the lifespan API rather than @app.on_event —
    the latter is deprecated and the Air pip-installs whatever FastAPI is
    current, so relying on it would be a time bomb."""
    store.init()
    config.api_key()                      # creates the key on first start
    cfg = config.load()
    task = asyncio.create_task(scheduler.loop())
    log.info("Harbor Air periodic node up on port %s", cfg["bind_port"])
    log.info("API key is in %s (configure it on the Pro); it is not logged", config.API_KEY_PATH)
    try:
        yield
    finally:
        task.cancel()


app = FastAPI(title="Harbor Air — Periodic Node", lifespan=lifespan)


# --------------------------------------------------------------------------
# Auth
# --------------------------------------------------------------------------

async def require_key(x_harbor_key: str = Header(default="")) -> None:
    """Shared-secret gate on everything except /health.

    /health stays open deliberately: it is what the user (and the Pro's
    settings pane) reach for when something is wrong, and needing the key to
    ask "are you alive?" makes debugging worse without protecting anything —
    it reports no personal content.
    """
    expected = config.api_key()
    if not x_harbor_key or not _const_eq(x_harbor_key, expected):
        raise HTTPException(status_code=401, detail="bad or missing X-Harbor-Key")


def _const_eq(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


# --------------------------------------------------------------------------
# Reader ingest
# --------------------------------------------------------------------------

@app.post("/sync/emails", dependencies=[Depends(require_key)])
async def sync_emails(body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """Reader pushes `{headers: str, diagnostics: {...}}`."""
    return _ingest("email", readers.parse_email_headers, body.get("headers", ""), body)


@app.post("/sync/messages", dependencies=[Depends(require_key)])
async def sync_messages(body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """Reader pushes `{lines: str, diagnostics: {...}}`."""
    return _ingest("messages", readers.parse_message_lines, body.get("lines", ""), body)


def _ingest(source: str, parse, text: str, body: dict[str, Any]) -> dict[str, Any]:
    diag = body.get("diagnostics")
    if isinstance(diag, dict):
        store.set_diagnostic(source, diag)

    items = parse(text or "")
    added = store.add_items(source, items)

    # The cursor may advance as soon as items are on disk — see store.py's
    # module docstring for why that's safe here and why it is NOT the same as
    # advancing before the summary exists.
    before = store.get_cursor(source)
    newest = readers.newest_ts(items)
    if newest:
        store.set_cursor(source, newest)
    if isinstance(diag, dict):
        _track_backfill(source, diag, before)

    log.info("ingest %s: %d parsed, %d new", source, len(items), added)
    return {"ok": True, "parsed": len(items), "new": added,
            "cursor": store.get_cursor(source)}


def _number(value: Any) -> float | None:
    """A time a reader reported, or None. The same 2001-2100 window as
    readers._epoch: the cut comes back to the reader as `scan_to`, so a wild
    number (a mail subject can forge the script's cut line) must not."""
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n if 978307200 <= n <= 4102444800 else None


def _track_backfill(source: str, diag: dict[str, Any], before: float) -> None:
    """Keep a capped read from hiding the rows it cut off.

    The readers read newest first and stop at a row cap, so after a long
    outage (or on the first run) one push can hold only the newest rows while
    the cursor moves past all of them. A push that says where the cap cut it
    short (`cut_at`) leaves the span below the cut owed, and /cursors sends the
    reader back into it (`scan_to`) until a pass reads it to the bottom. A cut
    at or below the old cursor only dropped overlap an earlier pass had read.
    """
    if not diag.get("available"):
        return
    page = _number(diag.get("scanned_to")) is not None
    cut = _number(diag.get("cut_at")) if diag.get("truncated") else None
    if cut is not None and (page or cut > before):
        store.set_backfill(source, _number(diag.get("scanned_from")) or 0.0, cut)
    elif page:
        store.clear_backfill(source)


@app.get("/cursors", dependencies=[Depends(require_key)])
async def get_cursors() -> dict[str, Any]:
    """How far back each reader needs to scan.

    `scan_from` already has the overlap subtracted, so the reader does not need
    to know the rule — it just scans from the number it's given. The overlap
    exists because some IMAP servers deliver mail with a backdated
    `date received`, which pure early-termination would skip forever.

    While a capped read has left rows unread (_track_backfill), the reader is
    sent into that span instead: `scan_to` is its top, and it reads nothing
    newer until the span is done.
    """
    cfg = config.load()
    overlap = cfg["reader_overlap_hours"] * 3600
    out = {}
    for source in jobs.SOURCES:
        cur = store.get_cursor(source)
        out[source] = {
            "cursor": cur,
            "scan_from": max(0.0, cur - overlap) if cur else 0.0,
        }
        owed = store.get_backfill(source)
        if owed:
            out[source]["scan_from"], out[source]["scan_to"] = owed
    return out


# --------------------------------------------------------------------------
# Reminders — the reader app polls these
# --------------------------------------------------------------------------

@app.get("/reminders/pending", dependencies=[Depends(require_key)])
async def reminders_pending() -> dict[str, Any]:
    """To-dos waiting to be written into Reminders.app.

    Polled rather than pushed. The alternative (an SSE hub, as the Pro uses) has
    to handle reconnects and missed events; for a batch node where a to-do can
    perfectly well wait 30 seconds, a poll against a durable queue is simply
    harder to get wrong — if the app is down, nothing is lost.
    """
    return {"reminders": store.pending_reminders()}


@app.post("/reminders/ack", dependencies=[Depends(require_key)])
async def reminders_ack(body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """The app confirms it actually created these EKReminders."""
    ids = [int(i) for i in body.get("ids", []) if str(i).isdigit()]
    return {"ok": True, "acked": store.ack_reminders(ids)}


# --------------------------------------------------------------------------
# Summaries — the Pro pulls these
# --------------------------------------------------------------------------

@app.get("/summaries", dependencies=[Depends(require_key)])
async def get_summaries(since: float = Query(0.0),
                        include_acked: bool = Query(False)) -> dict[str, Any]:
    rows = store.summaries_since(since, include_acked=include_acked)
    return {"summaries": rows, "count": len(rows), "now": time.time()}


@app.post("/summaries/ack", dependencies=[Depends(require_key)])
async def ack_summaries(body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """Pro confirms receipt: `{through: <epoch>}`.

    Summaries are marked, never deleted on read — the Pro may be asleep for
    hours, and a delete-on-read would lose a summary to a single dropped
    response.
    """
    through = float(body.get("through", 0) or 0)
    return {"ok": True, "acked": store.ack_summaries(through)}


# --------------------------------------------------------------------------
# Ops
# --------------------------------------------------------------------------

@app.get("/health")
async def health(deep: bool = Query(False)) -> dict[str, Any]:
    """Open (no key). `?deep=1` also round-trips the model server.

    The deep check is opt-in because it costs a real prefill, and something
    polling /health every few seconds would evict the prompt cache — the exact
    failure mode §4.5 of the design doc warns about.
    """
    cfg = config.load()
    out: dict[str, Any] = {
        "ok": True,
        "service": "harborair-periodic",
        "now": time.time(),
        "cursors": store.all_cursors(),
        "counts": store.counts(),
        "last_run": store.last_run(),
        "next_run_ts": jobs.next_run_ts(cfg),
        "run_hours": cfg["run_hours"],
        "diagnostics": store.all_diagnostics(),
        "model": {"base_url": cfg["model_base_url"], "name": cfg["model_name"]},
    }
    if deep:
        out["model_check"] = await model.health(cfg)
    return out


@app.post("/run", dependencies=[Depends(require_key)])
async def manual_run(force: bool = Query(False)) -> dict[str, Any]:
    """Trigger a run now. `?force=1` ignores the min-items threshold."""
    return await jobs.run_all(config.load(), force=force)


@app.get("/config", dependencies=[Depends(require_key)])
async def get_config() -> dict[str, Any]:
    return config.load()


@app.post("/config", dependencies=[Depends(require_key)])
async def post_config(body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    allowed = set(config.DEFAULTS)
    patch = {k: v for k, v in body.items() if k in allowed}
    if not patch:
        raise HTTPException(status_code=400, detail=f"no known keys; allowed: {sorted(allowed)}")
    return config.save(patch)


@app.exception_handler(Exception)
async def _unhandled(request, exc):        # noqa: ANN001
    # The details go to the log only: an exception's text can quote mail content or paths.
    log.exception("unhandled error on %s", request.url.path)
    return JSONResponse(status_code=500, content={"ok": False, "error": "internal error"})


def _listen(host: str, port: int) -> socket.socket:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((host, port))
    return sock


if __name__ == "__main__":
    cfg = config.load()
    store.init()
    config.api_key()                      # creates the key on first start
    print(f"API key is in {config.API_KEY_PATH}")
    hosts = config.bind_hosts(cfg)
    print(f"listening on {', '.join(hosts)} port {cfg['bind_port']}")
    server = uvicorn.Server(uvicorn.Config(app, log_level="info"))
    server.run(sockets=[_listen(host, cfg["bind_port"]) for host in hosts])
