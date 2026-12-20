"""Deterministic unit tests for startup 404 / connection-refused backoff and circuit breaking.

Uses mocked httpx transports and injectable clock/sleep — zero real sleeps,
zero network I/O, and zero access to ~/.moe or Keychain.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
import unittest

import httpx

from service.inference import omlx_client
from service.inference.inference_errors import (
    ModelLoadError,
    ModelUnavailableCooldownError,
    is_engine_unavailable,
)
from service.inference.omlx_client import (
    LOCAL_404_BASE_COOLDOWN_S,
    LOCAL_404_MAX_COOLDOWN_S,
    OMLXClient,
    local_circuit_state,
    reset_local_circuits,
)


TARGET_MODEL = "gemma4_e4b_harbor_v6_oQ4e-mtp"
OTHER_MODEL = "gemma-4-E4B-it-oQ4e-mtp"
TEST_URL = "http://127.0.0.1:18999"


class FakeClock:
    def __init__(self, start: float = 100.0) -> None:
        self.now = start
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def _ok_completion(text: str = "ok") -> dict:
    return {
        "id": "chatcmpl-test",
        "object": "chat.completion",
        "choices": [{
            "index": 0,
            "message": {"role": "assistant", "content": text},
            "finish_reason": "stop",
        }],
    }


def _stream_ok_bytes(text: str = "ok") -> bytes:
    return (
        f'data: {{"choices":[{{"index":0,"delta":{{"content":"{text}"}},"finish_reason":"stop"}}]}}\n\n'
        "data: [DONE]\n\n"
    ).encode("utf-8")


def _make_local_client(handler, *, base_url: str = TEST_URL) -> OMLXClient:
    client = OMLXClient.__new__(OMLXClient)
    client.target = None
    client.base_url = base_url
    client.managed = True
    client.endpoint_name = "local"
    client.provider = SimpleNamespace(
        name="omlx",
        omlx_health=True,
        plain_engine=False,
        api_prefix="/v1",
        inventory_bytes=1024 * 1024,
        inventory_rows=1000,
    )
    client.api_prefix = "/v1"
    client.wire = None
    client.api_key = "test-key"
    client._owned_engine = False
    client._keep_warm = set()
    client._credential_transport = SimpleNamespace(invalidate=lambda: None)
    client._client = httpx.AsyncClient(
        base_url=base_url,
        transport=httpx.MockTransport(handler),
        trust_env=False,
    )
    return client


class Startup404BackoffTests(unittest.TestCase):
    def setUp(self) -> None:
        reset_local_circuits()
        self.clock = FakeClock()
        self._orig_clock = omlx_client._circuit_clock
        self._orig_sleep = omlx_client._circuit_sleep
        omlx_client._circuit_clock = self.clock
        omlx_client._circuit_sleep = self.clock.sleep

    def tearDown(self) -> None:
        omlx_client._circuit_clock = self._orig_clock
        omlx_client._circuit_sleep = self._orig_sleep
        reset_local_circuits()

    def test_tight_loop_404_chat_does_not_storm_engine(self) -> None:
        """500 rapid chat() calls during startup 404 fire only ONE HTTP POST."""
        calls: list[tuple[str, str]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append((request.method, request.url.path))
            return httpx.Response(404, json={"detail": f"Model '{TARGET_MODEL}' not found"})

        async def scenario() -> list[type[BaseException]]:
            client = _make_local_client(handler)
            errors: list[type[BaseException]] = []
            try:
                for _ in range(500):
                    try:
                        await client.chat(TARGET_MODEL, [{"role": "user", "content": "hi"}])
                    except Exception as exc:
                        errors.append(type(exc))
                    self.clock.advance(0.001)  # 0.5s total — still inside 1.0s cooldown
            finally:
                await client.aclose()
            return errors

        errors = asyncio.run(scenario())
        self.assertEqual(len(errors), 500)
        self.assertEqual(errors[0], httpx.HTTPStatusError)
        self.assertTrue(all(e is ModelUnavailableCooldownError for e in errors[1:]))
        # Exactly one POST /v1/chat/completions hit oMLX — NOT 500.
        self.assertEqual(calls, [("POST", "/v1/chat/completions")])

    def test_tight_loop_404_stream_events_does_not_storm_engine(self) -> None:
        """Repeated stream_events() calls on a 404 model respect the same cooldown."""
        calls: list[tuple[str, str]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append((request.method, request.url.path))
            return httpx.Response(404, json={"detail": f"Model '{TARGET_MODEL}' not found"})

        async def scenario() -> list[type[BaseException]]:
            client = _make_local_client(handler)
            errors: list[type[BaseException]] = []
            try:
                for _ in range(50):
                    try:
                        async for _ in client.stream_events(TARGET_MODEL, [{"role": "user", "content": "hi"}]):
                            pass
                    except Exception as exc:
                        errors.append(type(exc))
                    self.clock.advance(0.01)  # 0.5s total — inside 1.0s cooldown
            finally:
                await client.aclose()
            return errors

        errors = asyncio.run(scenario())
        self.assertEqual(len(errors), 50)
        self.assertEqual(errors[0], httpx.HTTPStatusError)
        self.assertTrue(all(e is ModelUnavailableCooldownError for e in errors[1:]))
        self.assertEqual(calls, [("POST", "/v1/chat/completions")])

    def test_exponential_backoff_rechecks_v1_models_and_caps_at_max(self) -> None:
        """Half-open checks GET /v1/models instead of POST /v1/chat/completions and doubles cooldown up to 30s."""
        calls: list[tuple[str, str]] = []
        available = [OTHER_MODEL]

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append((request.method, request.url.path))
            if request.url.path == "/v1/models":
                return httpx.Response(200, json={"data": [{"id": m} for m in available]})
            return httpx.Response(404, json={"detail": f"Model '{TARGET_MODEL}' not found"})

        async def scenario() -> list[float]:
            client = _make_local_client(handler)
            observed_cooldowns: list[float] = []
            try:
                # Attempt 1: initial 404 opens 1.0s cooldown.
                with self.assertRaises(httpx.HTTPStatusError):
                    await client.chat(TARGET_MODEL, [{"role": "user", "content": "hi"}])
                state = local_circuit_state(TEST_URL, "model_404", TARGET_MODEL)
                self.assertIsNotNone(state)
                observed_cooldowns.append(state[1])

                # Attempts 2..7: advance right past each cooldown; each re-checks /v1/models only.
                for expected_wait in (1.0, 2.0, 4.0, 8.0, 16.0, 30.0):
                    self.clock.advance(expected_wait + 0.01)
                    with self.assertRaises(ModelUnavailableCooldownError) as caught:
                        await client.chat(TARGET_MODEL, [{"role": "user", "content": "hi"}])
                    observed_cooldowns.append(caught.exception.retry_after)
            finally:
                await client.aclose()
            return observed_cooldowns

        observed = asyncio.run(scenario())
        self.assertEqual(observed, [1.0, 2.0, 4.0, 8.0, 16.0, 30.0, 30.0])
        self.assertEqual(
            [c for c in calls if c == ("POST", "/v1/chat/completions")],
            [("POST", "/v1/chat/completions")],
        )
        self.assertEqual(
            [c for c in calls if c == ("GET", "/v1/models")],
            [("GET", "/v1/models")] * 6,
        )

    def test_recovery_once_model_appears_in_v1_models(self) -> None:
        """Once oMLX finishes registering the model, half-open /v1/models check succeeds and chat resumes."""
        calls: list[tuple[str, str]] = []
        available = [OTHER_MODEL]

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append((request.method, request.url.path))
            if request.url.path == "/v1/models":
                return httpx.Response(200, json={"data": [{"id": m} for m in available]})
            if TARGET_MODEL in available:
                return httpx.Response(200, json=_ok_completion("ready!"))
            return httpx.Response(404, json={"detail": "not found"})

        async def scenario() -> str:
            client = _make_local_client(handler)
            try:
                with self.assertRaises(httpx.HTTPStatusError):
                    await client.chat(TARGET_MODEL, [{"role": "user", "content": "hi"}])

                # Still in cooldown -> fast-fail, no HTTP traffic.
                with self.assertRaises(ModelUnavailableCooldownError):
                    await client.chat(TARGET_MODEL, [{"role": "user", "content": "hi"}])

                # Advance past 1s cooldown while model is still missing -> /v1/models probe, 2s backoff.
                self.clock.advance(1.05)
                with self.assertRaises(ModelUnavailableCooldownError) as caught:
                    await client.chat(TARGET_MODEL, [{"role": "user", "content": "hi"}])
                self.assertAlmostEqual(caught.exception.retry_after, 2.0, places=3)

                # Now oMLX registers the model; advance past 2s cooldown -> /v1/models sees it -> chat succeeds!
                available.append(TARGET_MODEL)
                self.clock.advance(2.05)
                resp = await client.chat(TARGET_MODEL, [{"role": "user", "content": "hi"}])
                self.assertIsNone(local_circuit_state(TEST_URL, "model_404", TARGET_MODEL))
                return resp["choices"][0]["message"]["content"]
            finally:
                await client.aclose()

        self.assertEqual(asyncio.run(scenario()), "ready!")
        self.assertEqual(calls, [
            ("POST", "/v1/chat/completions"),
            ("GET", "/v1/models"),
            ("GET", "/v1/models"),
            ("POST", "/v1/chat/completions"),
        ])

    def test_flapping_404_after_v1_models_keeps_exponential_backoff(self) -> None:
        """If /v1/models lists the model but /v1/chat/completions still returns 404, backoff keeps doubling."""
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/v1/models":
                return httpx.Response(200, json={"data": [{"id": TARGET_MODEL}]})
            return httpx.Response(404, json={"detail": "still loading"})

        async def scenario() -> tuple[int, float]:
            client = _make_local_client(handler)
            try:
                with self.assertRaises(httpx.HTTPStatusError):
                    await client.chat(TARGET_MODEL, [{"role": "user", "content": "hi"}])
                self.clock.advance(1.05)
                with self.assertRaises(httpx.HTTPStatusError):
                    await client.chat(TARGET_MODEL, [{"role": "user", "content": "hi"}])
                state = local_circuit_state(TEST_URL, "model_404", TARGET_MODEL)
                self.assertIsNotNone(state)
                return state
            finally:
                await client.aclose()

        failures, remaining = asyncio.run(scenario())
        self.assertEqual(failures, 2)
        self.assertAlmostEqual(remaining, 2.0, places=3)

    def test_circuit_is_shared_across_instances_but_isolated_per_model(self) -> None:
        """Two OMLXClient instances share a missing model's cooldown, while another model still succeeds."""
        chat_models: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            import json
            body = json.loads(request.content.decode("utf-8")) if request.content else {}
            model = body.get("model", "")
            chat_models.append(model)
            if model == TARGET_MODEL:
                return httpx.Response(404, json={"detail": "not found"})
            return httpx.Response(200, json=_ok_completion("other ok"))

        async def scenario() -> str:
            c1 = _make_local_client(handler)
            c2 = _make_local_client(handler)
            try:
                with self.assertRaises(httpx.HTTPStatusError):
                    await c1.chat(TARGET_MODEL, [{"role": "user", "content": "hi"}])
                # Second client instance targeting the same endpoint + missing model is blocked.
                with self.assertRaises(ModelUnavailableCooldownError):
                    await c2.chat(TARGET_MODEL, [{"role": "user", "content": "hi"}])
                # Another model on the same endpoint is NOT poisoned.
                resp = await c2.chat(OTHER_MODEL, [{"role": "user", "content": "hi"}])
                return resp["choices"][0]["message"]["content"]
            finally:
                await c1.aclose()
                await c2.aclose()

        self.assertEqual(asyncio.run(scenario()), "other ok")
        self.assertEqual(chat_models, [TARGET_MODEL, OTHER_MODEL])

    def test_connect_refused_opens_cooldown_and_recovers_after_probe(self) -> None:
        """ConnectError during startup opens exponential backoff and recovers once /v1/models answers."""
        calls: list[tuple[str, str]] = []
        engine_up = False

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append((request.method, request.url.path))
            if not engine_up:
                raise httpx.ConnectError("Connection refused", request=request)
            if request.url.path == "/v1/models":
                return httpx.Response(200, json={"data": [{"id": TARGET_MODEL}]})
            return httpx.Response(200, json=_ok_completion("connected!"))

        async def scenario() -> str:
            nonlocal engine_up
            client = _make_local_client(handler)
            try:
                with self.assertRaises(httpx.ConnectError):
                    await client.chat(TARGET_MODEL, [{"role": "user", "content": "hi"}])

                # 25 immediate retries during cooldown make ZERO HTTP calls.
                for _ in range(25):
                    with self.assertRaises(ModelUnavailableCooldownError) as caught:
                        await client.chat(TARGET_MODEL, [{"role": "user", "content": "hi"}])
                    self.assertEqual(caught.exception.cause, "connect")

                # Cooldown expires while still down -> /v1/models fails -> 2s backoff.
                self.clock.advance(1.05)
                with self.assertRaises(ModelUnavailableCooldownError) as caught:
                    await client.chat(TARGET_MODEL, [{"role": "user", "content": "hi"}])
                self.assertEqual(caught.exception.cause, "connect")
                self.assertAlmostEqual(caught.exception.retry_after, 2.0, places=3)

                # Engine starts up; advance past 2s cooldown -> recovers via /v1/models -> chat succeeds.
                engine_up = True
                self.clock.advance(2.05)
                resp = await client.chat(TARGET_MODEL, [{"role": "user", "content": "hi"}])
                return resp["choices"][0]["message"]["content"]
            finally:
                await client.aclose()

        self.assertEqual(asyncio.run(scenario()), "connected!")
        self.assertEqual(calls, [
            ("POST", "/v1/chat/completions"),
            ("GET", "/v1/models"),
            ("GET", "/v1/models"),
            ("POST", "/v1/chat/completions"),
        ])

    def test_concurrent_half_open_callers_do_not_stampede_engine(self) -> None:
        """Only one coroutine probes /v1/models when cooldown expires; concurrent callers fast-fail."""
        calls: list[tuple[str, str]] = []
        probe_entered = asyncio.Event()
        release_probe = asyncio.Event()

        class SlowModelsTransport(httpx.AsyncBaseTransport):
            async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
                calls.append((request.method, request.url.path))
                if request.url.path == "/v1/models":
                    probe_entered.set()
                    await release_probe.wait()
                    return httpx.Response(200, json={"data": [{"id": OTHER_MODEL}]})
                return httpx.Response(404, json={"detail": "not found"})

        async def scenario() -> None:
            client = _make_local_client(lambda r: httpx.Response(404))
            await client.aclose()
            client._client = httpx.AsyncClient(
                base_url=TEST_URL,
                transport=SlowModelsTransport(),
                trust_env=False,
            )
            try:
                with self.assertRaises(httpx.HTTPStatusError):
                    await client.chat(TARGET_MODEL, [{"role": "user", "content": "hi"}])

                # Expire cooldown, then fire 20 concurrent calls.
                self.clock.advance(1.05)

                async def one() -> type[BaseException]:
                    try:
                        await client.chat(TARGET_MODEL, [{"role": "user", "content": "hi"}])
                        return Exception
                    except Exception as exc:
                        return type(exc)

                first = asyncio.create_task(one())
                await probe_entered.wait()
                others = [asyncio.create_task(one()) for _ in range(19)]
                other_results = await asyncio.gather(*others)
                release_probe.set()
                first_result = await first
                self.assertEqual(first_result, ModelUnavailableCooldownError)
                self.assertTrue(all(r is ModelUnavailableCooldownError for r in other_results))
            finally:
                await client.aclose()

        asyncio.run(scenario())
        self.assertEqual(calls, [
            ("POST", "/v1/chat/completions"),
            ("GET", "/v1/models"),
        ])

    def test_wait_for_model_uses_bounded_exponential_backoff_without_chat_posts(self) -> None:
        """wait_for_model polls GET /v1/models with exponential backoff and zero real sleeping."""
        calls: list[str] = []
        checks = {"n": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request.url.path)
            checks["n"] += 1
            if checks["n"] >= 4:
                return httpx.Response(200, json={"data": [{"id": TARGET_MODEL}]})
            return httpx.Response(200, json={"data": [{"id": OTHER_MODEL}]})

        async def scenario() -> bool:
            client = _make_local_client(handler)
            try:
                return await client.wait_for_model(TARGET_MODEL, max_attempts=6)
            finally:
                await client.aclose()

        self.assertTrue(asyncio.run(scenario()))
        self.assertEqual(calls, ["/v1/models"] * 4)
        self.assertEqual(self.clock.sleeps, [1.0, 2.0, 4.0])

        # Also verify bounded cap when the model never appears.
        self.clock.sleeps.clear()

        def always_missing(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"data": []})

        async def never_ready() -> bool:
            client = _make_local_client(always_missing)
            try:
                return await client.wait_for_model(TARGET_MODEL, max_attempts=8)
            finally:
                await client.aclose()

        self.assertFalse(asyncio.run(never_ready()))
        self.assertEqual(self.clock.sleeps, [1.0, 2.0, 4.0, 8.0, 16.0, 30.0, 30.0])
        self.assertEqual(LOCAL_404_BASE_COOLDOWN_S, 1.0)
        self.assertEqual(LOCAL_404_MAX_COOLDOWN_S, 30.0)

    def test_proactive_triage_and_mail_gists_stand_down_on_404_instead_of_looping(self) -> None:
        """A 404 or cooldown error makes triage_item/judge/prepare stand down immediately."""
        from service.proactive import judge as judge_mod, prepare as prepare_mod, triage

        req = httpx.Request("POST", f"{TEST_URL}/v1/chat/completions")
        err_404 = httpx.HTTPStatusError("404", request=req, response=httpx.Response(404, request=req))
        err_cooldown = ModelUnavailableCooldownError(model=TARGET_MODEL, retry_after=2.0)

        self.assertTrue(is_engine_unavailable(err_404))
        self.assertTrue(is_engine_unavailable(err_cooldown))
        self.assertTrue(is_engine_unavailable(httpx.ConnectError("refused", request=req)))
        self.assertFalse(is_engine_unavailable(ValueError("bad json")))
        self.assertFalse(is_engine_unavailable(
            httpx.HTTPStatusError("400", request=req, response=httpx.Response(400, request=req))
        ))

        sample_item = {
            "id": "mail:1",
            "source": "mail",
            "account": "me@example.com",
            "who": "Alex",
            "title": "Quick question",
            "text": "Can we meet tomorrow at 3pm?",
            "lines": ["Can we meet tomorrow at 3pm?"],
            "received_ts": 1_700_000_000.0,
            "hash": "abc",
            "person": True,
        }

        async def run_proactive_checks() -> None:
            async def raises_404(*_args, **_kwargs):
                raise err_404

            async def raises_cooldown(*_args, **_kwargs):
                raise err_cooldown

            state, result = await triage.triage_item(sample_item, raises_404, lambda: False)
            self.assertEqual((state, result), ("standdown", None))

            state2, result2 = await triage.triage_item(sample_item, raises_cooldown, lambda: False)
            self.assertEqual((state2, result2), ("standdown", None))

            j_state, j_items, j_summary = await judge_mod.judge(
                [{"item": sample_item, "result": {"title": "Quick question", "summary": "Meet?", "asks_of_me": "Confirm"}}],
                {"calendar": [], "reminders": [], "past_calendar": []},
                raises_404,
                lambda: False,
                now=1_700_000_100.0,
                tz="UTC",
            )
            self.assertEqual((j_state, j_items, j_summary), ("standdown", [], ""))

            draft_calls = 0

            async def counting_404(*_args, **_kwargs):
                nonlocal draft_calls
                draft_calls += 1
                raise err_404

            words, source = await prepare_mod.write_draft(
                {"item": sample_item, "who": "Alex", "title": "Quick question", "kind": "reply",
                 "primary": "mail:1", "result": {"summary": "Meet?"}},
                "email_reply",
                counting_404,
                lambda: False,
                allowed=set(),
                now=1_700_000_100.0,
                tz="UTC",
            )
            self.assertEqual((words, source), (None, ""))
            # Must NOT run RETRY_RULE after a 404 stand-down.
            self.assertEqual(draft_calls, 1)

        asyncio.run(run_proactive_checks())

    def test_streaming_recovers_after_cooldown_and_v1_models_check(self) -> None:
        """stream_events() recovers cleanly once /v1/models lists the model."""
        available: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/v1/models":
                return httpx.Response(200, json={"data": [{"id": m} for m in available]})
            if TARGET_MODEL in available:
                return httpx.Response(200, content=_stream_ok_bytes("stream ok"))
            return httpx.Response(404, json={"detail": "not found"})

        async def scenario() -> str:
            client = _make_local_client(handler)
            try:
                with self.assertRaises(httpx.HTTPStatusError):
                    async for _ in client.stream_events(TARGET_MODEL, [{"role": "user", "content": "hi"}]):
                        pass
                available.append(TARGET_MODEL)
                self.clock.advance(1.05)
                chunks = []
                async for ev in client.stream_events(TARGET_MODEL, [{"role": "user", "content": "hi"}]):
                    if ev["kind"] == "content":
                        chunks.append(ev["text"])
                self.assertIsNone(local_circuit_state(TEST_URL, "model_404", TARGET_MODEL))
                return "".join(chunks)
            finally:
                await client.aclose()

        self.assertEqual(asyncio.run(scenario()), "stream ok")

    def test_mail_gists_resident_reply_stands_down_on_404_and_cooldown(self) -> None:
        """mail_gists._resident_reply treats 404 and ModelUnavailableCooldownError as stand-downs."""
        from unittest.mock import patch
        from service.assistant import brief, mail_gists

        calls: list[tuple[str, str]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append((request.method, request.url.path))
            if request.url.path == "/v1/models/status":
                return httpx.Response(200, json={"models": [{"id": TARGET_MODEL, "loaded": True}]})
            return httpx.Response(404, json={"detail": f"Model '{TARGET_MODEL}' not found"})

        async def scenario() -> list[str | None]:
            client = _make_local_client(handler)
            out: list[str | None] = []
            try:
                with (
                    patch.object(brief, "_c", return_value=client),
                    patch("service.config.role_to_model", return_value=TARGET_MODEL),
                    patch("service.config.thinking_kwargs", return_value={}),
                    patch("service.inference.remote_policy.remote_only_profile", return_value=None),
                    patch("service.memory_saver.other_apps_models", return_value=set()),
                ):
                    for _ in range(10):
                        out.append(await mail_gists._resident_reply("sys", "body", lambda: False))
            finally:
                await client.aclose()
            return out

        replies = asyncio.run(scenario())
        self.assertEqual(replies, [None] * 10)
        # Only the very first call ever hit POST /v1/chat/completions; the other 9 fast-failed in cooldown.
        self.assertEqual(
            [c for c in calls if c == ("POST", "/v1/chat/completions")],
            [("POST", "/v1/chat/completions")],
        )


if __name__ == "__main__":
    unittest.main()
