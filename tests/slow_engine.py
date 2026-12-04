"""A stand-in engine that takes as long as a given Mac would, on a scaled clock.

Shared by the M1-M4 time-budget tests (meetings, documents, vision). Nothing here
loads or calls a model. Each call sleeps for the time a real call would take at
`prefill_tps` / `decode_tps` (writing all of max_tokens, the worst case), multiplied
by SCALE, and `scaled_budgets` multiplies this Mac's estimates by the same SCALE,
so a five-minute M1 write-up runs in a few seconds with the same proportions.
"""
from __future__ import annotations

import asyncio

from service.inference import throughput

SCALE = 0.01
# Measured M5 Pro speed, and the M1 class's estimate (service/inference/throughput.py).
M5_PRO = (3000.0, 95.0)
M1 = (280.0, 22.0)


def scaled_budgets(monkeypatch, perf_class: str) -> None:
    """Force `perf_class` and scale every throughput estimate by SCALE."""
    monkeypatch.setenv("HARBOR_PERF_CLASS", perf_class)
    throughput._reset_for_tests()
    real = throughput.estimate_seconds
    monkeypatch.setattr(throughput, "estimate_seconds", lambda *a, **k: real(*a, **k) * SCALE)


def _prompt(messages) -> tuple[int, int]:
    chars = images = 0
    for message in messages:
        content = message.get("content")
        if isinstance(content, str):
            chars += len(content)
        elif isinstance(content, list):
            for part in content:
                if part.get("type") == "image_url":
                    images += 1
                elif part.get("type") == "text":
                    chars += len(part.get("text") or "")
    return chars, images


class SlowEngine:
    """`reply(messages) -> str` answers; `slow_after` makes calls past that many `stall` times slower."""

    def __init__(self, speed=M1, reply=None, slow_after: int | None = None, stall: float = 10.0):
        self.prefill_tps, self.decode_tps = speed
        self.reply = reply or (lambda messages: "Notes.")
        self.slow_after, self.stall = slow_after, stall
        self.calls: list[dict] = []
        self.simulated: list[float] = []

    def activity_key(self, model):
        return f"slow:{model}"

    async def status(self):
        return {"models": []}

    def seconds(self, messages, max_tokens: int) -> float:
        chars, images = _prompt(messages)
        tokens = chars / throughput.CHARS_PER_TOKEN + throughput.IMAGE_TOKENS * images
        return (tokens / self.prefill_tps + max_tokens / self.decode_tps
                + throughput.IMAGE_SECONDS * images + throughput.CALL_OVERHEAD_S)

    async def chat(self, model, messages, **kwargs):
        self.calls.append({"messages": messages, **kwargs})
        seconds = self.seconds(messages, int(kwargs.get("max_tokens") or 0))
        if self.slow_after is not None and len(self.calls) > self.slow_after:
            seconds *= self.stall
        self.simulated.append(seconds)
        await asyncio.sleep(seconds * SCALE)
        return {"choices": [{"message": {"content": self.reply(messages)}, "finish_reason": "stop"}]}
