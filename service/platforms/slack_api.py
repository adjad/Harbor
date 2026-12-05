"""Slack Web API calls for the Slack adapter (service/platforms/slack.py).

Plain HTTPS to https://slack.com/api/<method> with httpx; no Slack SDK. The
token goes in the Authorization header only (Slack refuses it in a query
string), and it is never put in an exception, a log line or a return value:
every error here carries Slack's short error code and nothing else.

What a failure means for a send:
- NotDispatched   the request never left this Mac (no connection could be
                  made), so nothing can have been posted.
- DispatchUnknown the request may have reached Slack (a timeout or a broken
                  connection after it was sent): the outcome is unknown.
- RateLimited     Slack answered 429 (or "ratelimited"); retry_after seconds
                  come from its Retry-After header.
- SlackError      Slack answered, readably, ok:false with `code` (and, for
                  missing_scope, the scope it `needed`): an authenticated
                  refusal of this request. A 5xx or an answer that can't be
                  read is DispatchUnknown instead, never a SlackError.
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass

import httpx

API_BASE = "https://slack.com/api/"
# One read waits at most this long for a Retry-After before giving up on the call.
MAX_RATE_WAIT_S = 60.0
DEFAULT_RETRY_AFTER_S = 30.0
_TIMEOUT = httpx.Timeout(20.0, connect=10.0)


class SlackError(Exception):
    """Slack's own error code (never a token, never a response body)."""

    def __init__(self, code: str, *, needed: str = "", method: str = ""):
        super().__init__(code)
        self.code = str(code or "unknown_error")[:80]
        self.needed = str(needed or "")[:200]
        self.method = method


class NotDispatched(SlackError):
    pass


class DispatchUnknown(SlackError):
    pass


class RateLimited(SlackError):
    def __init__(self, method: str, retry_after: float):
        super().__init__("ratelimited", method=method)
        self.retry_after = retry_after


# Token problems Slack reports; each means "paste a fresh token".
AUTH_ERRORS = frozenset({"invalid_auth", "not_authed", "account_inactive", "token_revoked",
                         "token_expired", "no_permission", "two_factor_setup_required"})


@dataclass(frozen=True)
class SlackResponse:
    data: dict
    # The token's scopes from Slack's x-oauth-scopes header; None when absent.
    scopes: frozenset | None = None


def _retry_after(value) -> float:
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return DEFAULT_RETRY_AFTER_S
    return min(max(seconds, 1.0), 3600.0)


class SlackHTTP:
    """One httpx client per event loop, plus per-method Retry-After windows."""

    def __init__(self, transport=None, sleep=None, clock=None):
        self.transport = transport
        self.sleep = sleep or asyncio.sleep
        self.clock = clock or time.monotonic
        self.blocked_until: dict[str, float] = {}
        self._client: httpx.AsyncClient | None = None
        self._loop = None

    def _get_client(self) -> httpx.AsyncClient:
        loop = asyncio.get_running_loop()
        if self._client is None or self._loop is not loop:
            # A client from a loop that has ended cannot be closed from this
            # one; it is dropped and garbage-collected.
            self._client = httpx.AsyncClient(base_url=API_BASE, timeout=_TIMEOUT,
                                             transport=self.transport, follow_redirects=False)
            self._loop = loop
        return self._client

    async def aclose(self) -> None:
        client, self._client = self._client, None
        if client is not None and self._loop is asyncio.get_running_loop():
            try:
                await client.aclose()
            except Exception:  # noqa: BLE001 - closing is best effort
                pass
        self._loop = None

    def wait_left(self, method: str) -> float:
        return max(0.0, self.blocked_until.get(method, 0.0) - self.clock())

    async def call(self, method: str, token: str, params: dict | None = None, *,
                   json_body: dict | None = None, retries: int = 2,
                   timeout: float | None = None) -> SlackResponse:
        """Call one Web API method. A 429 is waited out (up to MAX_RATE_WAIT_S,
        `retries` times); anything else raises one of the errors above."""
        if not token:
            raise NotDispatched("not_authed", method=method)
        attempt = 0
        while True:
            wait = self.wait_left(method)
            if wait > 0:
                if attempt > retries or wait > MAX_RATE_WAIT_S:
                    raise RateLimited(method, wait)
                await self.sleep(wait)
            headers = {"Authorization": f"Bearer {token}"}
            extra = {"timeout": httpx.Timeout(timeout, connect=min(timeout, 10.0))} if timeout else {}
            # An httpx error holds the request, Authorization header included:
            # the error we raise is built OUTSIDE the except block, so not even
            # its __context__ refers to it.
            failure: SlackError | None = None
            try:
                client = self._get_client()
                if json_body is not None:
                    response = await client.post(method, headers=headers, json=json_body, **extra)
                else:
                    response = await client.post(method, headers=headers,
                                                 data={k: str(v) for k, v in (params or {}).items()
                                                       if v is not None}, **extra)
            except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout,
                    httpx.UnsupportedProtocol):
                failure = NotDispatched("network", method=method)
            except (httpx.TimeoutException, httpx.TransportError):
                failure = DispatchUnknown("network", method=method)
            if failure is not None:
                raise failure
            error = ""
            data: dict = {}
            if response.status_code != 429:
                if response.status_code >= 500:
                    raise DispatchUnknown("server_error", method=method)
                try:
                    parsed = response.json()
                except ValueError:
                    parsed = None
                if not isinstance(parsed, dict) or not isinstance(parsed.get("ok"), bool):
                    # Not Slack's own answer: nothing proves either way.
                    raise DispatchUnknown("bad_response", method=method)
                data = parsed
                error = "" if data["ok"] else str(data.get("error") or "unknown_error")
            if response.status_code == 429 or error == "ratelimited":
                seconds = _retry_after(response.headers.get("retry-after"))
                self.blocked_until[method] = self.clock() + seconds
                attempt += 1
                if attempt > retries or seconds > MAX_RATE_WAIT_S:
                    raise RateLimited(method, seconds)
                continue
            if error:
                raise SlackError(error, needed=str(data.get("needed") or ""), method=method)
            raw_scopes = response.headers.get("x-oauth-scopes")
            scopes = (frozenset(s.strip() for s in raw_scopes.split(",") if s.strip())
                      if raw_scopes is not None else None)
            return SlackResponse(data, scopes)
