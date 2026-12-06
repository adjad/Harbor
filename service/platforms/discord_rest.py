"""Discord's HTTP API for the Discord adapter: one small client, rate-limit aware.

Only what the adapter needs: bot authorization, per-bucket rate limits read
from the X-RateLimit-* headers, 429 handling (wait retry_after, then retry: a
429 means Discord did not act on the request), and errors that say whether a
request could have reached Discord. Nothing here logs a token, a request body
or a response body.

Checked against Discord's developer documentation (Rate Limits, API Reference):
  - base https://discord.com/api/v10, "Authorization: Bot <token>",
    "User-Agent: DiscordBot ($url, $versionNumber)";
  - buckets: X-RateLimit-Bucket (+ the route's top-level resource: channel,
    guild or webhook id), X-RateLimit-Remaining, X-RateLimit-Reset-After;
  - 429 body {message, retry_after (float seconds), global}, header Retry-After,
    X-RateLimit-Global / X-RateLimit-Scope.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import time
from typing import Any, Awaitable, Callable

import httpx

API_BASE = "https://discord.com/api/v10"
USER_AGENT = "DiscordBot (https://discord.com/developers, 1.0) Harbor"
# Longest wait for a rate limit before giving up (the caller is a person waiting
# on a confirm card, or a background backfill that can try later).
MAX_RATE_WAIT_S = 15.0
MAX_429_RETRIES = 3
TIMEOUT = httpx.Timeout(10.0, connect=5.0)

_SNOWFLAKE = re.compile(r"^\d{5,25}$")
_MAJOR = ("channels", "guilds", "webhooks")

# An interaction token sits in the URL PATH of the interaction callback and its
# follow-ups (/interactions/{id}/{token}/callback, /webhooks/{app}/{token}/...).
# The one place a path is shown anywhere (a log line, a bucket key) goes through
# redact_path; DiscordError texts are fixed and never carry the path.
_TOKEN_PATH = re.compile(r"(/(?:webhooks|interactions)/[^/?#\s\"']+/)[^/?#\s\"']+")


def redact_path(text: Any) -> str:
    """`text` with the token of any interaction or webhook path replaced."""
    return _TOKEN_PATH.sub(r"\1[token]", str(text))


def _token_tag(token: str) -> str:
    """A stand-in for a token in in-memory keys: equal tokens, equal tags."""
    return hashlib.sha256(token.encode("utf-8", "replace")).hexdigest()[:16]


def _redact_record(record: logging.LogRecord) -> None:
    if isinstance(record.msg, str):
        record.msg = redact_path(record.msg)
    if isinstance(record.args, tuple):
        record.args = tuple(redact_path(a) if isinstance(a, (str, httpx.URL)) else a
                            for a in record.args)
    elif isinstance(record.args, dict):
        record.args = {k: redact_path(a) if isinstance(a, (str, httpx.URL)) else a
                       for k, a in record.args.items()}


def _http_logger(name: str) -> bool:
    return name in ("httpx", "httpcore") or name.startswith(("httpx.", "httpcore."))


def install_log_redaction() -> None:
    """Rewrite token paths in every record httpx or httpcore logs.

    httpx's "HTTP Request: POST <url>" line would otherwise carry an
    interaction token whenever its logger is turned up (a debug session, a
    future logging setup). httpcore logs from child loggers
    (httpcore.connection, httpcore.http11, ...), and a filter on a parent
    logger never sees a child's records, so this wraps the record factory:
    it covers both libraries and any logger they add later. Safe to call
    again; a factory set afterwards by other code must chain to this one."""
    current = logging.getLogRecordFactory()
    if getattr(current, "_harbor_redacts_token_paths", False):
        return

    def factory(*args: Any, **kwargs: Any) -> logging.LogRecord:
        record = current(*args, **kwargs)
        try:
            if _http_logger(record.name):
                _redact_record(record)
        except Exception:  # noqa: BLE001 - never lose a record over redaction
            pass
        return record

    factory._harbor_redacts_token_paths = True  # type: ignore[attr-defined]
    logging.setLogRecordFactory(factory)


install_log_redaction()


class DiscordError(Exception):
    """A request that did not succeed. `dispatched` False: it never left this
    Mac (or Discord certainly refused it before acting: never on a timeout).
    `status` is the HTTP status (0 for a network failure), `code` Discord's
    JSON error code, if any. The message never carries a token or a body."""

    def __init__(self, message: str, *, status: int = 0, code: int = 0, dispatched: bool = True,
                 outcome_known: bool = True, refused: bool = False):
        super().__init__(message)
        self.status = status
        self.code = code
        self.dispatched = dispatched
        # True only when Discord itself answered this request with a readable
        # 4xx error (JSON body), which proves it acted on nothing: never for a
        # timeout, a dropped connection, a 5xx or an unreadable answer.
        self.refused = refused
        # False: the request left and no answer came back (timeout, dropped
        # connection): Discord may or may not have acted on it.
        self.outcome_known = outcome_known


class AuthError(DiscordError):
    """401: the token is wrong or was reset."""


class RateLimited(DiscordError):
    """Still rate limited after the longest wait we allow."""


def route_key(method: str, path: str) -> tuple[str, str]:
    """(route, major): the route with minor ids generalised, and the top-level
    resource id that Discord keeps separate limits for."""
    parts = path.strip("/").split("/")
    major = ""
    out = []
    for i, part in enumerate(parts):
        if _SNOWFLAKE.match(part):
            if i > 0 and parts[i - 1] in _MAJOR and not major:
                major = part
                out.append(part)
                continue
            out.append("{id}")
        else:
            out.append(part)
    # A webhook token (interaction follow-ups) is part of the major resource.
    if len(parts) >= 3 and parts[0] == "webhooks":
        major = f"{parts[1]}/{_token_tag(parts[2])}"
        out[2] = "{token}"
    if len(parts) >= 3 and parts[0] == "interactions":
        out[1], out[2] = "{id}", "{token}"
    return f"{method.upper()} /{'/'.join(out)}", major


class _Bucket:
    __slots__ = ("remaining", "reset_at")

    def __init__(self) -> None:
        self.remaining = 1
        self.reset_at = 0.0


class DiscordREST:
    """One bot's HTTP client. `transport` lets tests answer without a network;
    `sleep` lets them skip waits. Thread-unsafe by design: one event loop."""

    def __init__(self, token: str, *, transport: httpx.AsyncBaseTransport | None = None,
                 sleep: Callable[[float], Awaitable[Any]] | None = None,
                 clock: Callable[[], float] | None = None):
        self._client = httpx.AsyncClient(
            base_url=API_BASE, transport=transport, timeout=TIMEOUT,
            headers={"Authorization": f"Bot {token}", "User-Agent": USER_AGENT})
        self._sleep = sleep or asyncio.sleep
        self._clock = clock or time.monotonic
        self._route_bucket: dict[str, str] = {}
        self._buckets: dict[tuple[str, str], _Bucket] = {}
        self._global_until = 0.0
        self.invalid_token = False

    async def aclose(self) -> None:
        try:
            await self._client.aclose()
        except Exception:  # noqa: BLE001
            pass

    def _bucket(self, route: str, major: str) -> _Bucket | None:
        name = self._route_bucket.get(route)
        return self._buckets.get((name, major)) if name else None

    async def _wait_for(self, until: float) -> None:
        wait = until - self._clock()
        if wait <= 0:
            return
        if wait > MAX_RATE_WAIT_S:
            raise RateLimited("Discord asked Harbor to slow down. Try again in a minute.",
                              status=429, dispatched=False)
        await self._sleep(wait)

    def _learn(self, route: str, major: str, headers: httpx.Headers) -> None:
        name = headers.get("x-ratelimit-bucket")
        if not name:
            return
        self._route_bucket[route] = name
        bucket = self._buckets.setdefault((name, major), _Bucket())
        try:
            bucket.remaining = int(headers.get("x-ratelimit-remaining", "1"))
            bucket.reset_at = self._clock() + float(headers.get("x-ratelimit-reset-after", "0"))
        except ValueError:
            bucket.remaining, bucket.reset_at = 1, 0.0

    async def request(self, method: str, path: str, *, json: Any = None,
                      params: dict | None = None) -> Any:
        """The decoded JSON body (None for 204). Raises DiscordError."""
        if self.invalid_token:
            raise AuthError("Discord didn't accept the bot token.", status=401, dispatched=False)
        route, major = route_key(method, path)
        for attempt in range(MAX_429_RETRIES + 1):
            await self._wait_for(self._global_until)
            bucket = self._bucket(route, major)
            if bucket is not None and bucket.remaining <= 0:
                await self._wait_for(bucket.reset_at)
                bucket.remaining = 1
            # An httpx error carries the request: its URL (with an interaction
            # token in the path) and its Authorization header. It is never
            # chained, logged or kept: the DiscordError is raised OUTSIDE the
            # except block, so not even __context__ refers to it.
            failure: DiscordError | None = None
            try:
                response = await self._client.request(method, path, json=json, params=params)
            except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
                failure = DiscordError("Couldn't reach Discord.", dispatched=False)
            except (httpx.TimeoutException, httpx.RemoteProtocolError, httpx.ReadError,
                    httpx.WriteError):
                failure = DiscordError("Discord didn't answer in time.", outcome_known=False)
            except httpx.HTTPError:
                failure = DiscordError("Couldn't reach Discord.", outcome_known=False)
            if failure is not None:
                raise failure
            self._learn(route, major, response.headers)
            if response.status_code == 429:
                body = _json(response)
                try:
                    retry = float(body.get("retry_after") if isinstance(body, dict) else
                                  response.headers.get("retry-after", "1"))
                except (TypeError, ValueError):
                    retry = 1.0
                retry = max(0.0, retry)
                is_global = (isinstance(body, dict) and body.get("global") is True) or \
                    response.headers.get("x-ratelimit-global", "").lower() == "true"
                until = self._clock() + retry
                if is_global:
                    self._global_until = until
                elif (b := self._bucket(route, major)) is not None:
                    b.remaining, b.reset_at = 0, until
                if attempt >= MAX_429_RETRIES or retry > MAX_RATE_WAIT_S:
                    raise RateLimited("Discord asked Harbor to slow down. Try again in a minute.",
                                      status=429, code=_code(body),
                                      refused=isinstance(body, dict))
                await self._sleep(retry)
                # Waited out: the next attempt goes straight away.
                if is_global:
                    self._global_until = 0.0
                elif (b := self._bucket(route, major)) is not None:
                    b.remaining, b.reset_at = 1, 0.0
                continue
            if response.status_code == 401:
                self.invalid_token = True
                body = _json(response)
                raise AuthError("Discord didn't accept the bot token.", status=401,
                                code=_code(body), refused=isinstance(body, dict))
            if response.status_code >= 400:
                body = _json(response)
                raise DiscordError(_explain(response.status_code, _code(body)),
                                   status=response.status_code, code=_code(body),
                                   outcome_known=response.status_code < 500,
                                   refused=response.status_code < 500 and isinstance(body, dict))
            if response.status_code == 204 or not response.content:
                return None
            return _json(response)
        raise RateLimited("Discord asked Harbor to slow down.", status=429)  # pragma: no cover


def _json(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError:
        return None


def _code(body: Any) -> int:
    if isinstance(body, dict) and isinstance(body.get("code"), int):
        return body["code"]
    return 0


def _explain(status: int, code: int) -> str:
    if code == 50013 or (status == 403 and code != 50001):
        return "The bot doesn't have permission to do that in this channel."
    if code == 50001:
        return "The bot can't see that channel."
    if code == 10003 or status == 404:
        return "Discord says that channel no longer exists."
    if code == 50035:
        return "Discord refused the message's format."
    if status >= 500:
        return "Discord had a problem on its side."
    return "Discord refused the request."
