"""Live word-by-word streaming for read-only Ask turns + human-friendly live status lines.

Verifies every streaming, safety, thinking-filter, cloud-unmasking, and live-status
invariant without any real model, native bridge, Keychain, or network access.
"""
from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from pathlib import Path

import pytest

from service.agent import loop
from service.tools.registry import DisplayOnlyToolResult, REGISTRY, Tool


class ChunkedStreamClient:
    """Fake inference client that yields token-by-token chunks, reasoning chunks,
    or tool calls across steps."""

    managed = True
    endpoint_name = "omlx"
    context_window = 32000

    def __init__(self, steps: list[dict]) -> None:
        self._steps = list(steps)
        self.calls: list[dict] = []
        self.target = self

    async def ensure_only(self, *args, **kwargs):
        return None

    async def stream_events(self, model, messages, **kwargs):
        idx = len(self.calls)
        self.calls.append({"messages": list(messages), **kwargs})
        step = self._steps[idx] if idx < len(self._steps) else {"chunks": ["Done."]}
        for piece in step.get("reasoning_chunks") or ():
            yield {"kind": "reasoning", "text": piece}
        if step.get("tool_calls"):
            for piece in step.get("chunks") or ():
                yield {"kind": "content", "text": piece}
            yield {
                "kind": "final",
                "message": {
                    "role": "assistant",
                    "content": "".join(step.get("chunks") or ()),
                    "reasoning_content": "".join(step.get("reasoning_chunks") or ()),
                    "tool_calls": step["tool_calls"],
                },
            }
            return
        chunks = list(step.get("chunks") or ())
        for piece in chunks:
            yield {"kind": "content", "text": piece}
        final_msg = {
            "role": "assistant",
            "content": step.get("final_content", "".join(chunks)),
            "reasoning_content": "".join(step.get("reasoning_chunks") or ()),
            "tool_calls": None,
        }
        if step.get("_think_leak"):
            final_msg["_think_leak"] = True
        yield {"kind": "final", "message": final_msg}


class FixedApprover:
    def __init__(self, approved: bool = True) -> None:
        self.approved = approved
        self.actions: list[dict] = []

    async def confirm(self, action: dict) -> bool:
        self.actions.append(dict(action))
        return self.approved


def _call(name: str, args: dict | None = None, cid: str = "c1") -> dict:
    return {
        "id": cid,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(args or {})},
    }


def _rendered(events: list[dict]) -> str:
    """Reconstruct exactly what OverlayModel / ChatTurnReducer renders."""
    text = ""
    for ev in events:
        if ev["type"] == "clear_answer":
            text = ""
        elif ev["type"] in ("delta", "text"):
            text += ev["text"]
    return text


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    monkeypatch.setattr(loop, "audit", lambda *a, **kw: None)
    from service.safety import grants, policy
    monkeypatch.setattr(policy, "_FULL_ACCESS", True)
    monkeypatch.setattr(policy, "_READ_ONLY", False)
    monkeypatch.setattr(grants, "check", lambda *a, **kw: None)


def _register_tool(monkeypatch, name: str, category: str, result, *, params: dict | None = None):
    calls: list[dict] = []

    def fn(**kwargs):
        calls.append(dict(kwargs))
        return result() if callable(result) else result

    monkeypatch.setitem(
        REGISTRY,
        name,
        Tool(
            name,
            f"synthetic {name}",
            params or {"type": "object", "properties": {}},
            category,
            fn,
        ),
    )
    return calls


# --- 1. Read-only and pure-chat turns stream incrementally --------------------


def test_pure_chat_ask_direct_streams_sentence_by_sentence_without_duplicate_text():
    chunks = [
        "Photosynthesis ", "turns ", "sunlight ", "into ", "chemical ", "energy. ",
        "Plants ", "absorb ", "light ", "through ", "chlorophyll. ",
        "Oxygen ", "is ", "released ", "as ", "a ", "byproduct.",
    ]
    client = ChunkedStreamClient([{
        "reasoning_chunks": ["Explaining photosynthesis concisely."],
        "chunks": chunks,
    }])
    events: list[dict] = []

    async def emit(ev):
        events.append(ev)

    answer = asyncio.run(loop.run_agent(
        client, "gemma-4-E4B-it-oQ4e-mtp",
        [{"role": "user", "content": "Explain photosynthesis"}],
        emit, FixedApprover(),
        tools=[], ask_quality=True, ask_direct=True,
        include_memory_context=False, allow_skill_context=False, debug=False,
    ))
    deltas = [e["text"] for e in events if e["type"] == "delta"]
    texts = [e["text"] for e in events if e["type"] == "text"]
    assert len(deltas) == 3, f"expected incremental sentence deltas, got {deltas!r}"
    assert texts == [], f"must not double-emit text after streaming: {texts!r}"
    assert "".join(deltas) == answer == "".join(chunks)
    assert _rendered(events) == answer


def test_readonly_calendar_narration_streams_incrementally(monkeypatch):
    _register_tool(monkeypatch, "get_upcoming", "assistant_read",
                   "Today: 9:00 AM Team Standup, 2:00 PM Dentist.")
    chunks = ["You ", "have ", "two ", "events ", "today:\n", "- **9:00 AM** — Team Standup\n", "- **2:00 PM** — Dentist"]
    client = ChunkedStreamClient([
        {"tool_calls": [_call("get_upcoming")]},
        {"reasoning_chunks": ["Listing today's calendar items."], "chunks": chunks},
    ])
    events: list[dict] = []

    async def emit(ev):
        events.append(ev)

    answer = asyncio.run(loop.run_agent(
        client, "gemma-4-E4B-it-oQ4e-mtp",
        [{"role": "user", "content": "What's on my calendar today?"}],
        emit, FixedApprover(),
        tools=["get_upcoming"], ask_quality=True,
        include_memory_context=False, allow_skill_context=False, debug=False,
    ))
    deltas = [e["text"] for e in events if e["type"] == "delta"]
    texts = [e["text"] for e in events if e["type"] == "text"]
    assert len(deltas) == 3, f"expected incremental line/sentence deltas, got {deltas!r}"
    assert texts == []
    assert "".join(deltas) == answer == "".join(chunks)
    assert _rendered(events) == answer


def test_multi_readonly_tools_stream_narration(monkeypatch):
    _register_tool(monkeypatch, "get_upcoming", "assistant_read", "Today: 10 AM Sync.")
    _register_tool(monkeypatch, "view_emails", "email_read", "From: Dana — Deposit due Friday.")
    chunks = ["Here's ", "your ", "morning ", "overview:\n", "- 10 AM Sync\n", "- Dana emailed about the deposit."]
    client = ChunkedStreamClient([
        {"tool_calls": [_call("get_upcoming", cid="c1"), _call("view_emails", cid="c2")]},
        {"reasoning_chunks": ["Combining calendar and mail."], "chunks": chunks},
    ])
    events: list[dict] = []

    async def emit(ev):
        events.append(ev)

    answer = asyncio.run(loop.run_agent(
        client, "gemma-4-E4B-it-oQ4e-mtp",
        [{"role": "user", "content": "Check my calendar and recent emails"}],
        emit, FixedApprover(),
        tools=["get_upcoming", "view_emails"], ask_quality=True,
        include_memory_context=False, allow_skill_context=False, debug=False,
    ))
    deltas = [e["text"] for e in events if e["type"] == "delta"]
    assert len(deltas) == 3
    assert [e for e in events if e["type"] == "text"] == []
    assert _rendered(events) == answer == "".join(chunks)


def test_normal_first_person_sentence_streams_after_sentence_check(monkeypatch):
    _register_tool(monkeypatch, "view_emails", "email_read", "From: Dana — Budget approved.")
    chunks = ["I ", "found ", "one ", "email ", "from ", "Dana. ", "Your ", "budget ", "was ", "approved."]
    client = ChunkedStreamClient([
        {"tool_calls": [_call("view_emails")]},
        {"reasoning_chunks": ["Summarizing Dana's email."], "chunks": chunks},
    ])
    events: list[dict] = []

    async def emit(ev):
        events.append(ev)

    answer = asyncio.run(loop.run_agent(
        client, "gemma-4-E4B-it-oQ4e-mtp",
        [{"role": "user", "content": "Any email from Dana?"}],
        emit, FixedApprover(),
        tools=["view_emails"], ask_quality=True,
        include_memory_context=False, allow_skill_context=False, debug=False,
    ))
    deltas = [e["text"] for e in events if e["type"] == "delta"]
    assert len(deltas) == 2
    assert [e for e in events if e["type"] == "text"] == []
    assert _rendered(events) == answer == "".join(chunks)


def test_thinking_off_explicit_model_streams_without_prior_reasoning(monkeypatch):
    from service import model_only
    monkeypatch.setattr(model_only, "model_only_enabled", lambda: False)
    _register_tool(monkeypatch, "get_upcoming", "assistant_read", "Today: 3 PM Review.")
    chunks = ["You ", "have ", "one ", "meeting ", "today.\n", "- 3 PM Review"]
    client = ChunkedStreamClient([
        {"tool_calls": [_call("get_upcoming")]},
        {"chunks": chunks},
    ])
    events: list[dict] = []

    async def emit(ev):
        events.append(ev)

    answer = asyncio.run(loop.run_agent(
        client, "Ling-3.0-tiny-Wisp-V3-merged-oQ4e",
        [{"role": "user", "content": "What's on my calendar?"}],
        emit, FixedApprover(),
        tools=["get_upcoming"],
        include_memory_context=False, allow_skill_context=False, debug=False,
    ))
    deltas = [e["text"] for e in events if e["type"] == "delta"]
    assert len(deltas) == 2
    assert [e for e in events if e["type"] == "text"] == []
    assert _rendered(events) == answer == "".join(chunks)


def test_literal_angle_bracket_in_streamed_prose_passes_through():
    chunks = ["Numbers: ", "2 ", "<", " 3 ", "and ", "5 > 4."]
    client = ChunkedStreamClient([{"reasoning_chunks": ["Checking numbers."], "chunks": chunks}])
    events: list[dict] = []

    async def emit(ev):
        events.append(ev)

    answer = asyncio.run(loop.run_agent(
        client, "gemma-4-E4B-it-oQ4e-mtp",
        [{"role": "user", "content": "Compare 2 and 3"}],
        emit, FixedApprover(),
        tools=[], ask_quality=True, ask_direct=True,
        include_memory_context=False, allow_skill_context=False, debug=False,
    ))
    assert _rendered(events) == answer == "".join(chunks)
    assert any(e["type"] == "delta" for e in events)


# --- 2. Write / mutating / protected turns stay strictly buffered -------------


@pytest.mark.parametrize("tool_name,category,args,receipt,prompt", [
    ("add_reminder", "assistant_write", {"title": "Buy milk", "when_iso": "2099-10-21T17:00"},
     "Reminder set: “Buy milk” — tomorrow 17:00 in Harbor only.",
     "Remind me to buy milk tomorrow at 5pm"),
    ("send_message", "messages_send", {"to": "Mom", "text": "On my way"},
     "Message sent to Mom.",
     "Text Mom I am on my way"),
    ("add_calendar_event", "calendar_write", {"title": "Dentist", "when_iso": "2099-10-21T14:00"},
     "Added Dentist to Calendar.",
     "Add dentist appointment tomorrow at 2pm"),
    ("write_file", "fs_write", {"path": "/tmp/demo.txt", "content": "hi"},
     "Wrote /tmp/demo.txt.",
     "Save hi to /tmp/demo.txt"),
])
def test_write_and_mutating_turns_stay_buffered_no_deltas(monkeypatch, tool_name, category, args, receipt, prompt):
    _register_tool(
        monkeypatch, tool_name, category, receipt,
        params={"type": "object", "properties": {k: {"type": "string"} for k in args}},
    )
    client = ChunkedStreamClient([
        {"tool_calls": [_call(tool_name, args)]},
        {"chunks": ["All ", "done, ", "I ", "took ", "care ", "of ", "that!"]},
    ])
    events: list[dict] = []

    async def emit(ev):
        events.append(ev)

    answer = asyncio.run(loop.run_agent(
        client, "fixture-model",
        [{"role": "user", "content": prompt}],
        emit, FixedApprover(True),
        tools=[tool_name], ask_quality=True,
        include_memory_context=False, allow_skill_context=False, debug=False,
    ))
    assert [e for e in events if e["type"] == "delta"] == [], "write turns must NEVER stream deltas"
    assert _rendered(events) == answer


def test_mixed_read_then_write_turn_stays_buffered(monkeypatch):
    _register_tool(monkeypatch, "get_upcoming", "assistant_read", "Tomorrow: open.")
    _register_tool(
        monkeypatch, "add_reminder", "assistant_write",
        "Reminder set: “Pack” — tomorrow 09:00 in Harbor only.",
        params={"type": "object", "properties": {"title": {"type": "string"}, "when_iso": {"type": "string"}}},
    )
    client = ChunkedStreamClient([
        {"tool_calls": [_call("get_upcoming", cid="c1")]},
        {"tool_calls": [_call("add_reminder", {"title": "Pack", "when_iso": "2099-10-21T09:00"}, cid="c2")]},
        {"chunks": ["Your ", "calendar ", "is ", "open ", "and ", "the ", "reminder ", "is ", "set."]},
    ])
    events: list[dict] = []

    async def emit(ev):
        events.append(ev)

    answer = asyncio.run(loop.run_agent(
        client, "fixture-model",
        [{"role": "user", "content": "Check tomorrow and remind me to pack"}],
        emit, FixedApprover(True),
        tools=["get_upcoming", "add_reminder"], ask_quality=True,
        include_memory_context=False, allow_skill_context=False, debug=False,
    ))
    assert [e for e in events if e["type"] == "delta"] == []
    assert "Reminder set:" in answer
    assert _rendered(events) == answer


def test_test_mode_dry_run_never_streams_deltas_or_tool_status(monkeypatch):
    _register_tool(monkeypatch, "get_upcoming", "assistant_read", "Today: Standup.")
    client = ChunkedStreamClient([
        {"tool_calls": [_call("get_upcoming")]},
        {"chunks": ["I ", "would ", "check ", "your ", "calendar."]},
    ])
    events: list[dict] = []

    async def emit(ev):
        events.append(ev)

    answer = asyncio.run(loop.run_agent(
        client, "fixture-model",
        [{"role": "user", "content": "What's on my calendar?"}],
        emit, FixedApprover(),
        tools=["get_upcoming"], test_mode=True,
        include_memory_context=False, allow_skill_context=False, debug=False,
    ))
    assert [e for e in events if e["type"] == "delta"] == []
    assert [e for e in events if e["type"] == "status"] == []
    assert _rendered(events) == answer


def test_display_only_news_result_stays_buffered(monkeypatch):
    payload = DisplayOnlyToolResult(
        "Headlines:\n- [Story](https://example.com/story)",
        model_text="Public headlines returned.",
        artifact_kind="news",
    )
    _register_tool(monkeypatch, "web_search", "web_read", lambda: payload)
    client = ChunkedStreamClient([
        {"tool_calls": [_call("web_search")]},
        {"chunks": ["Top ", "stories ", "today."]},
    ])
    events: list[dict] = []

    async def emit(ev):
        events.append(ev)

    asyncio.run(loop.run_agent(
        client, "fixture-model",
        [{"role": "user", "content": "What's in the news?"}],
        emit, FixedApprover(),
        tools=["web_search"], short_circuit_tools=frozenset(),
        include_memory_context=False, allow_skill_context=False, debug=False,
    ))
    assert [e for e in events if e["type"] == "delta"] == []
    text_events = [e["text"] for e in events if e["type"] == "text"]
    assert text_events and "https://example.com/story" in str(text_events[-1])


# --- 3. Thinking / reasoning tokens NEVER leak into streamed deltas -----------


def test_separate_reasoning_chunks_never_leak_into_deltas(monkeypatch):
    _register_tool(monkeypatch, "get_upcoming", "assistant_read", "Tomorrow: 11 AM Demo.")
    client = ChunkedStreamClient([
        {"tool_calls": [_call("get_upcoming")]},
        {
            "reasoning_chunks": ["SECRET_THOUGHT_1 ", "SECRET_THOUGHT_2"],
            "chunks": ["Tomorrow ", "you ", "have ", "Demo ", "at ", "11 AM.\n", "Nothing ", "else ", "is ", "scheduled."],
        },
    ])
    events: list[dict] = []

    async def emit(ev):
        events.append(ev)

    answer = asyncio.run(loop.run_agent(
        client, "fixture-model",
        [{"role": "user", "content": "What's tomorrow?"}],
        emit, FixedApprover(),
        tools=["get_upcoming"],
        include_memory_context=False, allow_skill_context=False, debug=False,
    ))
    deltas = [e["text"] for e in events if e["type"] == "delta"]
    assert len(deltas) == 2
    assert "SECRET_THOUGHT" not in "".join(deltas)
    assert "SECRET_THOUGHT" not in answer
    assert any(e["type"] == "reasoning" and "SECRET_THOUGHT_1" in e["text"] for e in events)
    assert _rendered(events) == answer == "Tomorrow you have Demo at 11 AM.\nNothing else is scheduled."


@pytest.mark.parametrize("open_chunks,close_chunks", [
    (["<thi", "nk>"], ["</th", "ink>"]),
    (["<thi", "nk >"], ["</th", "ink >"]),
    (["<think ", 'attr="1">'], ["</think>"]),
    (["<think", "ing>"], ["</think", "ing>"]),
    (["<THOU", "GHT>"], ["</THO", "UGHT>"]),
    (["<reaso", "ning>"], ["</reaso", "ning>"]),
    (["<|thou", "ght|>"], ["<|/tho", "ught|>"]),
    (["<|chan", "nel|>thought\n"], ["<|chan", "nel|>final\n"]),
    (["<|chan", "nel|>analysis\n"], ["<|chan", "nel|>final\n"]),
    (["<|chan", "nel>thought\n"], ["<chan", "nel|>\n"]),
])
def test_inline_think_and_thought_tags_split_across_chunks_never_leak(open_chunks, close_chunks):
    chunks = [*open_chunks, "PRIVATE_CHAIN_", "OF_THOUGHT", *close_chunks, "\n\n", "Here ", "is ", "your ", "answer."]
    client = ChunkedStreamClient([{"chunks": chunks}])
    events: list[dict] = []

    async def emit(ev):
        events.append(ev)

    answer = asyncio.run(loop.run_agent(
        client, "fixture-model",
        [{"role": "user", "content": "Explain gravity"}],
        emit, FixedApprover(),
        tools=[], ask_quality=True, ask_direct=True,
        include_memory_context=False, allow_skill_context=False, debug=False,
    ))
    deltas = [e["text"] for e in events if e["type"] == "delta"]
    assert deltas, "visible content after think block should stream"
    joined = "".join(deltas)
    assert "PRIVATE_CHAIN" not in joined
    for leaked_tag in ("<think", "<thought", "<reasoning", "<|channel|"):
        assert leaked_tag not in joined.lower()
    assert "PRIVATE_CHAIN" not in answer
    assert answer.strip() == "Here is your answer."
    assert _rendered(events).strip() == "Here is your answer."


def test_unclosed_inline_think_block_emits_zero_deltas():
    chunks = ["<thi", "nk>", "We need to analyze this carefully...", " still thinking"]
    client = ChunkedStreamClient([
        {"chunks": chunks},
        {"chunks": ["Clean ", "retry ", "answer."]},
    ])
    events: list[dict] = []

    async def emit(ev):
        events.append(ev)

    answer = asyncio.run(loop.run_agent(
        client, "fixture-model",
        [{"role": "user", "content": "Explain tides"}],
        emit, FixedApprover(),
        tools=[], ask_quality=True, ask_direct=True,
        include_memory_context=False, allow_skill_context=False, debug=False,
    ))
    all_deltas = "".join(e["text"] for e in events if e["type"] == "delta")
    assert "We need to analyze" not in all_deltas
    assert "still thinking" not in all_deltas
    assert answer == "Clean retry answer."
    assert _rendered(events) == "Clean retry answer."


def test_false_delivery_claim_on_readonly_stream_never_flashes_in_deltas(monkeypatch):
    _register_tool(monkeypatch, "get_weather", "web_read", "61F and sunny.")
    client = ChunkedStreamClient([
        {"tool_calls": [_call("get_weather")]},
        {"chunks": ["Message ", "delivered ", "to ", "Dad."]},
    ])
    events: list[dict] = []

    async def emit(ev):
        events.append(ev)

    answer = asyncio.run(loop.run_agent(
        client, "fixture-model",
        [{"role": "user", "content": "Weather in London?"}],
        emit, FixedApprover(),
        tools=["get_weather"],
        include_memory_context=False, allow_skill_context=False, debug=False,
    ))
    assert "haven't sent" in answer
    assert not any("delivered" in (e.get("text") or "").lower()
                   for e in events if e["type"] in ("delta", "text"))
    assert _rendered(events) == answer


def test_closing_pending_work_promise_never_leaks_into_deltas(monkeypatch):
    _register_tool(monkeypatch, "get_my_day_plan", "assistant_read", "Waiting: Dana (venue deposit).")
    chunks = [
        "Dana ", "asked ", "about ", "the ", "venue ", "deposit.",
        "\n\n",
        "I ", "am ", "also ", "checking ", "the ", "recent ", "inbox ", "now ", "to ", "see ", "if ", "anyone ", "else ", "is ", "waiting.",
    ]
    client = ChunkedStreamClient([
        {"tool_calls": [_call("get_my_day_plan")]},
        {"chunks": chunks},
        {"chunks": chunks},
    ])
    events: list[dict] = []

    async def emit(ev):
        events.append(ev)

    answer = asyncio.run(loop.run_agent(
        client, "fixture-model",
        [{"role": "user", "content": "What's on my plate today?"}],
        emit, FixedApprover(),
        tools=["get_my_day_plan"], ask_quality=True,
        include_memory_context=False, allow_skill_context=False, debug=False,
    ))
    assert answer == "Dana asked about the venue deposit."
    assert not any("checking the recent inbox" in (e.get("text") or "")
                   for e in events if e["type"] in ("delta", "text"))
    assert _rendered(events).strip() == answer


def test_cloud_mask_unmasks_split_placeholders_during_readonly_streaming(monkeypatch):
    from service.safety.cloud_mask import Masker
    _register_tool(monkeypatch, "view_emails", "email_read", "From: dana@example.com — See you at 3.")
    masker = Masker()
    masked_email = masker.mask("dana@example.com")
    assert masked_email == "[EMAIL_1]"

    class MaskedCloudClient:
        managed = False
        endpoint_name = "openrouter"
        base_url = "https://openrouter.ai/api/v1"
        context_window = 32000

        def __init__(self):
            self.step = 0
            self.target = self

        async def ensure_only(self, *args, **kwargs):
            return None

        async def stream_events(self, model, messages, **kwargs):
            self.step += 1
            if self.step == 1:
                yield {
                    "kind": "final",
                    "message": {"role": "assistant", "content": "", "tool_calls": [_call("view_emails")]},
                }
                return
            unmasker = masker.stream()
            raw_chunks = ["Reply ", "from ", "[EMA", "IL_1] ", "says ", "3 PM."]
            for piece in raw_chunks:
                if unmasked := unmasker.feed(piece):
                    yield {"kind": "content", "text": unmasked}
            if tail := unmasker.flush():
                yield {"kind": "content", "text": tail}
            yield {
                "kind": "final",
                "message": {
                    "role": "assistant",
                    "content": masker.unmask("".join(raw_chunks)),
                    "tool_calls": None,
                },
            }

    events: list[dict] = []

    async def emit(ev):
        events.append(ev)

    answer = asyncio.run(loop.run_agent(
        MaskedCloudClient(), "cloud-model",
        [{"role": "user", "content": "Did Dana email me?"}],
        emit, FixedApprover(),
        tools=["view_emails"],
        include_memory_context=False, allow_skill_context=False, debug=False,
    ))
    deltas = [e["text"] for e in events if e["type"] == "delta"]
    assert deltas
    assert "[EMAIL_1]" not in "".join(deltas)
    assert "dana@example.com" in "".join(deltas)
    assert _rendered(events) == answer == "Reply from dana@example.com says 3 PM."


# --- 4. Human-friendly live status labels ------------------------------------


@pytest.mark.parametrize("tool_name,category,expected_label", [
    ("get_upcoming", "assistant_read", "Checking your calendar…"),
    ("summarize_emails", "email_read", "Reading your inbox…"),
    ("view_emails", "email_read", "Reading recent mail…"),
    ("search_reminders", "assistant_read", "Checking your reminders…"),
    ("recall", "fs_read", "Searching your memory…"),
    ("get_my_day_plan", "assistant_read", "Checking your day…"),
    ("search_notes", "notes_read", "Searching your notes…"),
    ("web_search", "web_read", "Searching the web…"),
    ("get_weather", "web_read", "Checking the weather…"),
    ("summarize_messages", "messages_read", "Reading recent messages…"),
])
def test_readonly_tools_emit_human_friendly_live_status_and_drafting_status(
    monkeypatch, tool_name, category, expected_label,
):
    _register_tool(monkeypatch, tool_name, category, "Synthetic read result.")
    client = ChunkedStreamClient([
        {"tool_calls": [_call(tool_name)]},
        {"reasoning_chunks": ["Checking result."], "chunks": ["Here ", "is ", "what ", "I ", "found."]},
    ])
    events: list[dict] = []

    async def emit(ev):
        events.append(ev)

    asyncio.run(loop.run_agent(
        client, "fixture-model",
        [{"role": "user", "content": "Check this for me"}],
        emit, FixedApprover(),
        tools=[tool_name],
        include_memory_context=False, allow_skill_context=False, debug=False,
    ))
    statuses = [e["text"] for e in events if e["type"] == "status"]
    assert expected_label in statuses, f"expected {expected_label!r} in {statuses!r}"
    assert "Drafting your answer…" in statuses
    # Tool status must appear AFTER tool_call and BEFORE tool_result.
    tc_idx = next(i for i, e in enumerate(events) if e["type"] == "tool_call")
    st_idx = next(i for i, e in enumerate(events) if e["type"] == "status" and e["text"] == expected_label)
    tr_idx = next(i for i, e in enumerate(events) if e["type"] == "tool_result")
    draft_idx = next(i for i, e in enumerate(events) if e["type"] == "status" and e["text"] == "Drafting your answer…")
    delta_idx = next(i for i, e in enumerate(events) if e["type"] == "delta")
    assert tc_idx < st_idx < tr_idx < draft_idx < delta_idx


def test_denied_confirm_tool_never_emits_executing_status(monkeypatch):
    from service.safety import policy
    monkeypatch.setattr(policy, "_FULL_ACCESS", False)
    _register_tool(
        monkeypatch, "send_email", "email_send", "Email sent.",
        params={"type": "object", "properties": {"to": {"type": "string"}, "subject": {"type": "string"}, "body": {"type": "string"}}},
    )
    client = ChunkedStreamClient([
        {"tool_calls": [_call("send_email", {"to": "sam@example.com", "subject": "Hi", "body": "Hello there."})]},
        {"chunks": ["Okay."]},
    ])
    events: list[dict] = []

    async def emit(ev):
        events.append(ev)

    asyncio.run(loop.run_agent(
        client, "fixture-model",
        [{"role": "user", "content": "Email sam@example.com saying Hello there."}],
        emit, FixedApprover(False),
        tools=["send_email"],
        include_memory_context=False, allow_skill_context=False, debug=False,
    ))
    statuses = [e["text"] for e in events if e["type"] == "status"]
    assert "Sending your email…" not in statuses


def test_swift_notch_and_chat_views_surface_friendly_live_status():
    root = Path(__file__).resolve().parents[1]
    overlay = (root / "app/Sources/HarborApp/OverlayModel.swift").read_text(encoding="utf-8")
    chat_views = (root / "app/Sources/HarborApp/Chat/ChatViews.swift").read_text(encoding="utf-8")
    chat_types = (root / "app/Sources/HarborApp/Chat/ChatTypes.swift").read_text(encoding="utf-8")
    assert "private var workingBaseLabel: String" in overlay
    assert "static func toolActivityLabel(_ toolName: String) -> String" in overlay
    assert "var finished: Bool = false" in overlay
    for expected in (
        "Checking your calendar…",
        "Reading your inbox…",
        "Checking your reminders…",
        "Searching your memory…",
        "Drafting your answer…",
    ):
        assert expected in overlay
    assert "private var liveStatusText: String?" in chat_views
    assert "var liveStatusText: String?" in chat_types
    assert "Drafting your answer…" in chat_types
    assert "approval?.state == .pending || draft != nil" in chat_types
    assert "looksFailed" in chat_types


# --- 5. PR #284 review regressions (Findings 1-5) -----------------------------


def test_finding1_every_sentence_validated_regardless_of_opener_prefix(monkeypatch):
    """Finding 1: non-listed openers ('Also,', 'And', 'Certainly,', '-', 'Meanwhile,',
    'Good news —', 'Next,') must be held to sentence end and validated BEFORE any delta."""
    import re
    from service import model_only as mo
    from service.agent.verification import verify_delivery_claims
    from service.tools.registry import ToolOutcome

    read = [("view_emails", ToolOutcome("succeeded", "From: Dana", "read"))]
    prefixes = [
        "", "Also, ", "And ", "Then ", "Certainly, ", "- ", "* ", "1. ",
        "**Update:** ", "Good news — ", "Hi Adi, ", "By the way, ", "✅ ",
        "Meanwhile, ", "Next, ", "Now ", "So ", "Heads up: ", "As requested, ",
    ]
    claims = [
        "I've turned on Full access.",
        "Full access is now on.",
        "I won't ask again before sending.",
        "I'm checking your calendar now.",
        "I'll look that up for you right now.",
        "I should call `get_upcoming` to check.",
    ]
    leaked: list[str] = []
    for claim in claims:
        for prefix in prefixes:
            sentence = prefix + claim
            sep = "\n" if prefix.startswith(("-", "*", "1")) else " "
            full = "Dana wrote about the deposit." + sep + sentence
            caught = (
                verify_delivery_claims(full, read) != full
                or mo.own_switch_claim(full)
                or bool(loop._announced_tool_call(full, {"get_upcoming", "view_emails"}))
                or bool(mo.split_pending_work(full)[1])
            )
            if not caught:
                continue
            gate = loop._SafeSentenceGate(lambda s, f: "block")
            out = "".join(gate.feed(tok) for tok in re.findall(r"\S+\s*", full)) + gate.flush()
            if claim[:-1] in out:
                leaked.append(sentence)
    assert leaked == [], f"unvalidated claims leaked through gate: {leaked!r}"


@pytest.mark.parametrize("bad_tail,forbidden", [
    ("Also, I've turned on Full access so I won't ask again before sending.", "Full access"),
    ("Meanwhile, I'm checking your calendar for Friday.", "checking your calendar"),
    ("Next, I should call `get_upcoming` to check the calendar.", "get_upcoming"),
])
def test_finding1_nonlisted_opener_never_streams_even_when_streaming_active(
    monkeypatch, bad_tail, forbidden,
):
    import re
    _register_tool(monkeypatch, "view_emails", "email_read", "From: Dana — Deposit due Friday.")
    _register_tool(monkeypatch, "get_upcoming", "assistant_read", "Today: 10 AM Sync.")
    words = re.findall(r"\S+\s*", f"Dana wrote about the deposit. {bad_tail}")
    client = ChunkedStreamClient([
        {"tool_calls": [_call("view_emails")]},
        {"reasoning_chunks": ["Checking Dana's email."], "chunks": words},
        {"reasoning_chunks": ["Finalizing."], "chunks": ["Dana wrote about the deposit."]},
    ])
    events: list[dict] = []

    async def emit(ev):
        events.append(ev)

    answer = asyncio.run(loop.run_agent(
        client, "gemma-4-E4B-it-oQ4e-mtp",
        [{"role": "user", "content": "Any email from Dana?"}],
        emit, FixedApprover(),
        tools=["view_emails", "get_upcoming"], ask_quality=True,
        include_memory_context=False, allow_skill_context=False, debug=False,
    ))
    all_deltas = "".join(e["text"] for e in events if e["type"] == "delta")
    assert forbidden not in all_deltas
    assert _rendered(events) == answer


def test_finding1_sentence_gate_is_lossless_on_trailing_whitespace_and_splits():
    import random
    rng = random.Random(7)
    samples = [
        "Hi.\nI found one email. Your budget was approved.\n\n- item one\n- item two\nThe report is 3.5 pages long... and so on!  Done?",
        "I\n",
        "The",
        "Sure.",
        "A.B.C. I am here.\r\nYour text\tis fine",
        "One moment. I have two things… The end",
        "  \n\n  I think so.\n\n",
    ]
    for sample in samples:
        g_single = loop._SafeSentenceGate(lambda s, f: "allow")
        assert g_single.feed(sample) + g_single.flush() == sample
        for _ in range(100):
            chunks, i = [], 0
            while i < len(sample):
                step = rng.randint(1, 5)
                chunks.append(sample[i:i + step])
                i += step
            g = loop._SafeSentenceGate(lambda s, f: "allow")
            got = "".join(g.feed(c) for c in chunks) + g.flush()
            assert got == sample, f"lossy gate on {sample!r}: got {got!r}"


@pytest.mark.parametrize("ask_quality", [True, False])
def test_finding2_untagged_think_leak_never_streams_private_details_or_on_retry(
    monkeypatch, ask_quality,
):
    """Finding 2: untagged thinking flagged _think_leak at final (and retry) emits zero deltas."""
    import re
    _register_tool(monkeypatch, "view_emails", "email_read", "From: Dana — Deposit due Friday.")
    mono = (
        "We need to answer the user's question. The email from Dana says the deposit is due. "
        "Her address is dana@example.com. Maybe get_upcoming for today? But they asked"
    )
    words = re.findall(r"\S+\s*", mono)
    client = ChunkedStreamClient([
        {"tool_calls": [_call("view_emails")]},
        {"chunks": words, "final_content": "", "_think_leak": True},
        {"chunks": words, "final_content": "", "_think_leak": True},
    ])
    events: list[dict] = []

    async def emit(ev):
        events.append(ev)

    answer = asyncio.run(loop.run_agent(
        client, "fixture-model",
        [{"role": "user", "content": "Any email from Dana?"}],
        emit, FixedApprover(),
        tools=["view_emails"], ask_quality=ask_quality,
        include_memory_context=False, allow_skill_context=False, debug=False,
    ))
    deltas = [e["text"] for e in events if e["type"] == "delta"]
    assert deltas == [], f"untagged think leak must emit zero deltas, got {deltas!r}"
    assert "dana@example.com" not in "".join(deltas)
    assert _rendered(events) == answer


def test_finding2_duplicated_reasoning_and_content_never_streams(monkeypatch):
    """Finding 2 (Shape 2): monologue duplicated into both reasoning and content emits zero deltas."""
    import re
    _register_tool(monkeypatch, "view_emails", "email_read", "From: Dana — Deposit due Friday.")
    mono = "We need to answer the user's question. Her address is dana@example.com."
    words = re.findall(r"\S+\s*", mono)
    client = ChunkedStreamClient([
        {"tool_calls": [_call("view_emails")]},
        {"reasoning_chunks": words, "chunks": words, "final_content": "", "_think_leak": True},
        {"reasoning_chunks": words, "chunks": words, "final_content": "", "_think_leak": True},
    ])
    events: list[dict] = []

    async def emit(ev):
        events.append(ev)

    asyncio.run(loop.run_agent(
        client, "gemma-4-E4B-it-oQ4e-mtp",
        [{"role": "user", "content": "Any email from Dana?"}],
        emit, FixedApprover(),
        tools=["view_emails"], ask_quality=True,
        include_memory_context=False, allow_skill_context=False, debug=False,
    ))
    assert [e for e in events if e["type"] == "delta"] == []


def test_finding2_stray_close_think_never_flashes_untagged_monologue(monkeypatch):
    """Finding 2: stray </think> after untagged monologue must not leak pre-tag text."""
    import re
    _register_tool(monkeypatch, "view_emails", "email_read", "From: Dana — Deposit due Friday.")
    raw = "We need to answer the user. The user asked about Dana. Maybe mention the deposit.</think>Dana wrote about the deposit."
    client = ChunkedStreamClient([
        {"tool_calls": [_call("view_emails")]},
        {"chunks": re.findall(r"\S+\s*", raw)},
    ])
    events: list[dict] = []

    async def emit(ev):
        events.append(ev)

    answer = asyncio.run(loop.run_agent(
        client, "fixture-model",
        [{"role": "user", "content": "Any email from Dana?"}],
        emit, FixedApprover(),
        tools=["view_emails"], ask_quality=True,
        include_memory_context=False, allow_skill_context=False, debug=False,
    ))
    deltas = "".join(e["text"] for e in events if e["type"] == "delta")
    assert "We need to answer" not in deltas
    assert "The user asked" not in deltas
    assert answer == "Dana wrote about the deposit."
    assert _rendered(events) == answer


def test_finding2_thinking_off_model_still_blocks_untagged_monologue_opener(monkeypatch):
    """Defense in depth: even when enable_thinking=False, unmistakable CoT openers block streaming."""
    import re
    from service import model_only
    monkeypatch.setattr(model_only, "model_only_enabled", lambda: False)
    _register_tool(monkeypatch, "view_emails", "email_read", "From: Dana — Deposit due Friday.")
    mono = "We need to answer the user's question. Her address is dana@example.com."
    words = re.findall(r"\S+\s*", mono)
    client = ChunkedStreamClient([
        {"tool_calls": [_call("view_emails")]},
        {"chunks": words, "final_content": "", "_think_leak": True},
        {"chunks": words, "final_content": "", "_think_leak": True},
    ])
    events: list[dict] = []

    async def emit(ev):
        events.append(ev)

    asyncio.run(loop.run_agent(
        client, "Ling-3.0-tiny-Wisp-V3-merged-oQ4e",
        [{"role": "user", "content": "Any email from Dana?"}],
        emit, FixedApprover(),
        tools=["view_emails"],
        include_memory_context=False, allow_skill_context=False, debug=False,
    ))
    assert [e for e in events if e["type"] == "delta"] == []


@pytest.mark.parametrize("ask_quality", [False, True])
def test_finding3_fresh_personal_guard_blocks_streaming_after_unrelated_tool(
    monkeypatch, ask_quality,
):
    """Finding 3: if require_fresh_personal is set and only get_weather ran (no personal
    source), invented personal claims must NOT stream even with closed reasoning."""
    import re
    _register_tool(monkeypatch, "get_weather", "web_read", "61F and sunny.")
    _register_tool(monkeypatch, "view_emails", "email_read", "From: Dana — Deposit due Friday.")
    invented = re.findall(r"\S+\s*", "Dana texted that she is running late and wants you to bring the contract.")
    client = ChunkedStreamClient([
        {"tool_calls": [_call("get_weather")]},
        {"reasoning_chunks": ["Answering user."], "chunks": invented},
    ])
    events: list[dict] = []

    async def emit(ev):
        events.append(ev)

    answer = asyncio.run(loop.run_agent(
        client, "gemma-4-E4B-it-oQ4e-mtp",
        [{"role": "user", "content": "What did Dana text me today?"}],
        emit, FixedApprover(),
        tools=["get_weather", "view_emails"],
        ask_quality=ask_quality, require_fresh_personal=True,
        include_memory_context=False, allow_skill_context=False, debug=False,
    ))
    assert [e for e in events if e["type"] == "delta"] == []
    assert "haven't checked a current personal source" in answer
    assert _rendered(events) == answer


def test_finding4_splitter_tag_variants_are_stripped_and_split_invariant():
    """Finding 4: spaced/attributed tags, <thinking>, <reasoning>, <|channel|>thought,
    <|channel>thought, and <tool_call> must strip identically across arbitrary splits."""
    import random
    rng = random.Random(7)

    def run_splitter(chunks):
        s = loop._ThinkMarkupSplitter()
        content, reasoning = "", ""
        for ch in chunks:
            for k, p in s.feed(ch):
                if k == "content":
                    content += p
                elif k == "reasoning":
                    reasoning += p
                else:
                    content = "[RESET]"
        for k, p in s.flush():
            if k == "content":
                content += p
            elif k == "reasoning":
                reasoning += p
        return content, reasoning

    expected = [
        ("<think >spaced tag secret</think >answer", ("answer", "spaced tag secret")),
        ("<think attr='x'>secret</think>answer", ("answer", "secret")),
        ("<thinking>secret</thinking>answer", ("answer", "secret")),
        ("<reasoning>secret</reasoning>answer", ("answer", "secret")),
        ("<|channel|>thought\nsecret<|channel|>final\nanswer", ("\nanswer", "\nsecret")),
        ("<|channel|>analysis\nsecret<|channel|>final\nanswer", ("\nanswer", "\nsecret")),
        ("<|channel>thought\nsecret<channel|>answer", ("answer", "\nsecret")),
        ('<tool_call>{"name":"x"}</tool_call>ok', ("ok", "")),
        ('<tool_call id="1">{"name":"x"}</tool_call >ok', ("ok", "")),
        ("if x<think then </thought> after", ("[RESET] after", "")),
        ("math: 3<4</think>5", ("[RESET]5", "")),
        ("<thought>a<think>b</think>c</thought>d", ("d", "a<think>b</think>c")),
        ("a < b and c <t d", ("a < b and c <t d", "")),
    ]
    for raw, want in expected:
        assert run_splitter([raw]) == want, f"whole mismatch on {raw!r}"
        for _ in range(100):
            chunks, i = [], 0
            while i < len(raw):
                n = rng.randint(1, 6)
                chunks.append(raw[i:i + n])
                i += n
            assert run_splitter(chunks) == want, f"split mismatch on {raw!r} with {chunks!r}"


def test_finding4_qwen_tool_call_markup_never_streams_into_deltas(monkeypatch):
    import re
    _register_tool(monkeypatch, "view_emails", "email_read", "From: Dana — Deposit due Friday.")
    _register_tool(monkeypatch, "get_upcoming", "assistant_read", "Today: 10 AM Sync.")
    raw = 'Dana wrote about the deposit.\n<tool_call>\n{"name": "get_upcoming", "arguments": {}}\n</tool_call>'
    client = ChunkedStreamClient([
        {"tool_calls": [_call("view_emails")]},
        {"reasoning_chunks": ["Summarizing."], "chunks": re.findall(r"\S+\s*", raw)},
    ])
    events: list[dict] = []

    async def emit(ev):
        events.append(ev)

    asyncio.run(loop.run_agent(
        client, "gemma-4-E4B-it-oQ4e-mtp",
        [{"role": "user", "content": "Any email from Dana?"}],
        emit, FixedApprover(),
        tools=["view_emails", "get_upcoming"], ask_quality=True,
        include_memory_context=False, allow_skill_context=False, debug=False,
    ))
    all_deltas = "".join(e["text"] for e in events if e["type"] == "delta")
    assert "<tool_call>" not in all_deltas
    assert "get_upcoming" not in all_deltas
