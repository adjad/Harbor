"""The agent loop beats while the model reads its prompt, before its first token.

A tester's Ask turns took 15-21 s to a first token (2026-12-17); the loop sent no
heartbeat until reasoning tokens arrived, so the app's "Thinking… (Ns)" count stood
still for most of the wait. No model, no network: a fake stream holds its first event."""
from __future__ import annotations

import asyncio
import contextvars

from service.agent import loop

DRIFT = contextvars.ContextVar("drift", default="original")


class _SlowFirstToken:
    """Yields nothing until the loop has sent one heartbeat, then the reply."""

    def __init__(self, first_beat: asyncio.Event):
        self.first_beat = first_beat

    async def stream_events(self, model, msgs, **kwargs):
        await self.first_beat.wait()
        DRIFT.set("changed inside the stream")
        yield {"kind": "content", "text": "Hello."}
        yield {"kind": "final", "message": {"role": "assistant", "content": "Hello.", "tool_calls": None}}


def test_heartbeats_while_the_prompt_is_read_and_none_after():
    async def scenario():
        beats: list[float] = []
        first_beat = asyncio.Event()

        async def emit(event):
            if event.get("type") == "heartbeat":
                beats.append(asyncio.get_running_loop().time())
                first_beat.set()

        final, _, streamed = await loop._run_step(
            _SlowFirstToken(first_beat), "m", [{"role": "user", "content": "hi"}], [], None, 64, emit,
            stream_content=True, debug=False)
        assert final["content"] == "Hello." and streamed
        assert len(beats) == 1, beats
        # The stream ran in the turn's own task: what it set there is still seen.
        assert DRIFT.get() == "changed inside the stream"
        await asyncio.sleep(1.7)
        assert len(beats) == 1, "the timer stops at the first event"

    asyncio.run(scenario())


def test_beats_stop_after_the_cap_so_a_hung_engine_is_still_caught(monkeypatch):
    monkeypatch.setattr(loop, "PROMPT_READ_BEAT_CAP_S", 2.0)

    async def scenario():
        beats: list[int] = []

        class Hangs:
            async def stream_events(self, model, msgs, **kwargs):
                await asyncio.sleep(3600)
                yield {}

        async def emit(event):
            beats.append(1)

        step = asyncio.create_task(loop._run_step(Hangs(), "m", [], [], None, 8, emit,
                                                  stream_content=True, debug=False))
        await asyncio.sleep(4.8)
        count = len(beats)
        step.cancel()
        await asyncio.gather(step, return_exceptions=True)
        assert 1 <= count <= 2, count

    asyncio.run(scenario())


def test_a_cancelled_step_leaves_no_timer_behind():
    async def scenario():
        beats: list[int] = []

        class Hangs:
            async def stream_events(self, model, msgs, **kwargs):
                await asyncio.sleep(3600)
                yield {}

        async def emit(event):
            beats.append(1)

        step = asyncio.create_task(loop._run_step(Hangs(), "m", [], [], None, 8, emit,
                                                  stream_content=True, debug=False))
        await asyncio.sleep(1.6)
        assert beats == [1]
        step.cancel()
        await asyncio.gather(step, return_exceptions=True)
        await asyncio.sleep(1.6)
        assert beats == [1], "no heartbeat after the step was cancelled"

    asyncio.run(scenario())
