"""Credentials kept out of what httpx and httpcore log.

Harbor's Slack and Discord clients talk through httpx. Turned up (a debug
session, a future logging setup), httpx logs each request's URL and httpcore
and its HTTP/2 layer can dump request headers. Those carry:

  - a Discord interaction token, in the URL path
    (/interactions/{id}/{token}/..., /webhooks/{app}/{token}/...);
  - the Slack user or app token and the Discord bot token, in Authorization;
  - one-use secrets in a query string (Slack's Socket Mode `ticket`).

httpcore logs from child loggers (httpcore.connection, httpcore.http11, ...),
and a filter on a parent logger never sees a child's records, so this wraps
the log record factory instead: every record made by `httpx`, `httpcore` or a
child of either is rewritten before any handler sees it. The message, its
arguments (joined into one scrubbed line), a traceback (formatted here, once, into `exc_text`) and
`stack_info` are all scrubbed.

Limits: only those two libraries' loggers; `record.exc_info` still refers to
the exception object itself, for a handler that formats it its own way; and a
factory set later by other code must chain to the one it replaces.
"""
from __future__ import annotations

import logging
import re
from typing import Any

from service.safety import redaction

TOKEN = "[token]"
WITHHELD = "[log line withheld: it could not be checked for credentials]"

_TOKEN_PATH = re.compile(r"(/(?:webhooks|interactions)/[^/?#\s\"']+/)[^/?#\s\"']+")
# The whole value of an Authorization header, however it is written out:
# "Authorization: Bot X", (b'authorization', b'Bearer X'), {"Authorization": "X"}.
_AUTH_HEADER = re.compile(
    r"(?i)((?:proxy-)?authorization[\"']?\s*[,:=]\s*b?[\"']?)([^\"'\r\n]+)")
_BOT = re.compile(r"\b(Bot|Bearer)\s+[A-Za-z0-9._~+/=-]{8,}")
_QUERY_SECRET = re.compile(
    r"(?i)([?&](?:[a-z_-]*token|ticket|[a-z_-]*secret|[a-z_-]*key|code|sig|signature|password)=)"
    r"[^&#\s\"']+")


def redact_path(text: Any) -> str:
    """`text` with the token of any interaction or webhook path replaced."""
    return _TOKEN_PATH.sub(r"\1" + TOKEN, str(text))


def redact_text(text: Any) -> str:
    """`text` with token paths, Authorization values, `Bot`/`Bearer` tokens,
    query-string secrets and every credential shape service.safety.redaction
    knows (Slack xox?- and xapp-, Discord bot tokens, ...) replaced."""
    out = redact_path(text)
    out = _AUTH_HEADER.sub(lambda m: m.group(1) + redaction.PLACEHOLDER, out)
    out = _BOT.sub(lambda m: f"{m.group(1)} {TOKEN}", out)
    out = _QUERY_SECRET.sub(lambda m: m.group(1) + TOKEN, out)
    return redaction.scrub(out)[0]


def redact_record(record: logging.LogRecord) -> None:
    # The message is put together first and scrubbed whole: scrubbing the
    # template and its arguments apart can swallow a placeholder
    # ("Authorization: Bearer %s") or miss a secret split across them.
    try:
        whole = record.getMessage()
    except Exception:  # noqa: BLE001 - a template that does not fit its arguments
        whole = f"{record.msg} {record.args!r}"
    record.msg, record.args = redact_text(whole), None
    if record.exc_info and not isinstance(record.exc_info, bool) and record.exc_info[0] is not None:
        # Formatter.format reuses exc_text when it is set, so the traceback is
        # formatted once, here, and only its scrubbed text is ever written.
        record.exc_text = redact_text(logging.Formatter().formatException(record.exc_info))
    elif record.exc_text:
        record.exc_text = redact_text(record.exc_text)
    if record.stack_info:
        record.stack_info = redact_text(record.stack_info)


def covers(name: str) -> bool:
    return name in ("httpx", "httpcore") or name.startswith(("httpx.", "httpcore."))


def install() -> None:
    """Wrap the current log record factory, chaining to it. Safe to call again."""
    current = logging.getLogRecordFactory()
    if getattr(current, "_harbor_redacts_http_logs", False):
        return

    def factory(*args: Any, **kwargs: Any) -> logging.LogRecord:
        record = current(*args, **kwargs)
        if covers(record.name):
            try:
                redact_record(record)
            except Exception:  # noqa: BLE001 - fail closed: drop the text, keep the record
                record.msg, record.args = WITHHELD, None
                record.exc_info = record.exc_text = record.stack_info = None
        return record

    factory._harbor_redacts_http_logs = True  # type: ignore[attr-defined]
    logging.setLogRecordFactory(factory)
