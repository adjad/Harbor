"""Agent-loop enforcement for conditional actions and outbound sending.

    .venv/bin/python tests/test_execution_contract_loop.py
"""
from __future__ import annotations

import asyncio
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from service.agent import loop  # noqa: E402
from service.tools.registry import REGISTRY, Tool  # noqa: E402

PASS = FAIL = 0
STATE = {"toggle": 0, "send": 0, "battery": 80}


def check(name: str, condition: bool, detail: str = "") -> None:
    global PASS, FAIL
    if condition:
        PASS += 1
        print(f"  ok   {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name} {detail}")


class Client:
    def __init__(self, script):
        self.script = list(script)
        self.i = 0

    async def ensure_only(self, *args, **kwargs):
        return None

    async def stream_events(self, model, messages, *, tools=None, **kwargs):
        item = self.script[self.i] if self.i < len(self.script) else None
        self.i += 1
        if item:
            name, args = item
            yield {"kind": "final", "message": {
                "role": "assistant", "content": "", "tool_calls": [{
                    "id": f"c{self.i}",
                    "function": {"name": name, "arguments": json.dumps(args)},
                }]}}
        else:
            yield {"kind": "content", "text": "DONE"}
            yield {"kind": "final", "message": {
                "role": "assistant", "content": "DONE", "tool_calls": None}}


class Approver:
    async def confirm(self, action):
        return True


async def emit(_event):
    return None


def install_fakes():
    def battery():
        return f"charge: {STATE['battery']}%, on battery power"

    def toggle(setting: str, on: bool):
        STATE["toggle"] += 1
        return f"{setting} {'enabled' if on else 'disabled'}"

    def read_price():
        return "NVIDIA start $9.00; latest $10.00"

    def send(to: str, text: str):
        STATE["send"] += 1
        return f"Message sent to {to}."

    REGISTRY["get_battery_status"] = Tool(
        "get_battery_status", "fake battery", {"type": "object", "properties": {}},
        "system_read", battery)
    REGISTRY["toggle_setting"] = Tool(
        "toggle_setting", "fake setting", {"type": "object", "properties": {
            "setting": {"type": "string"}, "on": {"type": "boolean"}},
            "required": ["setting", "on"]}, "system_write", toggle)
    REGISTRY["fake_price"] = Tool(
        "fake_price", "fake source", {"type": "object", "properties": {}},
        "web_read", read_price)
    REGISTRY["send_message"] = Tool(
        "send_message", "fake send", {"type": "object", "properties": {
            "to": {"type": "string"}, "text": {"type": "string"}},
            "required": ["to", "text"]}, "messages_send", send)


def run(script, **kwargs):
    return asyncio.run(loop.run_agent(
        Client(script), "Agents-A1-4B-oQe6",
        [{"role": "user", "content": kwargs.pop("prompt", "do it")}],
        emit, Approver(), max_steps=kwargs.pop("max_steps", 5), **kwargs))


def test_conditional_waiver_and_execution() -> None:
    print("\nconditional actions are evaluated from successful source results")
    base = dict(
        tools=["get_battery_status", "toggle_setting"],
        required_tool_groups=(frozenset({"get_battery_status"}),
                              frozenset({"toggle_setting"})),
        conditional_tools=(("get_battery_status", "toggle_setting", "percent_below", 20),),
    )
    STATE.update(toggle=0, battery=80)
    run([("get_battery_status", {}), None], **base)
    check("high battery waives the write", STATE["toggle"] == 0)

    STATE.update(toggle=0, battery=10)
    run([("get_battery_status", {}), None,
         ("toggle_setting", {"setting": "low_power_mode", "on": True}), None], **base)
    check("low battery executes the confirmed write once", STATE["toggle"] == 1)


def test_outbound_content_reaches_confirmation_without_heuristic_blocking() -> None:
    print("\noutbound content is not blocked by heuristic fact matching")
    contract = dict(
        tools=["fake_price", "send_message"], max_steps=2,
        required_tool_groups=(frozenset({"fake_price"}), frozenset({"send_message"})),
        prompt="Send Mom the price after looking it up.")

    STATE["send"] = 0
    run([("fake_price", {}), ("send_message", {"to": "Mom", "text": "Price: $99.00"})],
        **contract)
    check("content absent from raw source text may reach confirmation", STATE["send"] == 1)

    STATE["send"] = 0
    run([("fake_price", {}), ("send_message", {"to": "Mom", "text": "Price: $10.00"})],
        **contract)
    check("content present in raw source text may reach confirmation", STATE["send"] == 1)


def test_pre_exec_write_failure_self_corrects_up_to_two_retries():
    """P0.3: pre-exec arg validation errors let the model self-correct up to 2 times."""
    calls = []
    saved = REGISTRY.get("add_reminder")

    def fake_add_reminder(title: str, when: str = ""):
        calls.append((title, when))
        return f"Reminder set: {title}"

    fake_add_reminder.__module__ = "service.tools.assistant_tools"
    REGISTRY["add_reminder"] = Tool(
        "add_reminder", "fake reminder",
        {"type": "object", "properties": {
            "title": {"type": "string"}, "when": {"type": "string"}},
         "required": ["title"]},
        "calendar_write", fake_add_reminder)
    try:
        # Step 1: missing required arg -> _validate_args pre-exec error.
        # Step 2: valid args -> executes and succeeds.
        ans = run([("add_reminder", {}), ("add_reminder", {"title": "Buy milk"}), None],
                  tools=["add_reminder"], max_steps=5, prompt="remind me to buy milk")
        assert calls == [("Buy milk", "")]
        assert "Reminder set: Buy milk" in ans

        # 3 consecutive pre-exec failures -> hard-stops on the 3rd (max 2 retries).
        calls.clear()
        ans_stop = run([("add_reminder", {}), ("add_reminder", {}), ("add_reminder", {}),
                        ("add_reminder", {"title": "Never reached"})],
                       tools=["add_reminder"], max_steps=6, prompt="remind me to buy milk")
        assert calls == []
        assert "stopped without retrying" in ans_stop.lower() or "error calling" in ans_stop.lower()
    finally:
        if saved is None:
            REGISTRY.pop("add_reminder", None)
        else:
            REGISTRY["add_reminder"] = saved


def test_proven_no_effect_not_done_without_question_retries_once():
    """P0.3: proven-no-effect not_done without a user question allows self-correction."""
    from service.tools.registry import not_done
    attempts = []
    saved = REGISTRY.get("add_reminder")

    def fake_add_reminder(title: str, when: str = ""):
        attempts.append((title, when))
        if when == "bad-date":
            return not_done("(bad date format; use ISO YYYY-MM-DDTHH:MM)")
        return f"Reminder set: {title}"

    fake_add_reminder.__module__ = "service.tools.assistant_tools"
    REGISTRY["add_reminder"] = Tool(
        "add_reminder", "fake reminder",
        {"type": "object", "properties": {
            "title": {"type": "string"}, "when": {"type": "string"}},
         "required": ["title"]},
        "calendar_write", fake_add_reminder)
    try:
        ans = run([("add_reminder", {"title": "Dentist", "when": "bad-date"}),
                   ("add_reminder", {"title": "Dentist", "when": "2026-12-25T10:00"}), None],
                  tools=["add_reminder"], max_steps=5, prompt="remind me about dentist")
        assert attempts == [("Dentist", "bad-date"), ("Dentist", "2026-12-25T10:00")]
        assert "Reminder set: Dentist" in ans
    finally:
        if saved is None:
            REGISTRY.pop("add_reminder", None)
        else:
            REGISTRY["add_reminder"] = saved


def test_post_dispatch_uncertain_write_failure_still_hard_stops():
    """P0.3: post-dispatch / uncertain write failures MUST hard-stop immediately (no retry)."""
    attempts = []
    saved = REGISTRY.get("add_reminder")

    def flaky_write(title: str):
        attempts.append(title)
        return "Calendar app timed out while saving."

    flaky_write.__module__ = "service.tools.assistant_tools"
    REGISTRY["add_reminder"] = Tool(
        "add_reminder", "fake reminder",
        {"type": "object", "properties": {"title": {"type": "string"}}, "required": ["title"]},
        "calendar_write", flaky_write)
    try:
        ans = run([("add_reminder", {"title": "Dentist"}),
                   ("add_reminder", {"title": "Dentist"}), None],
                  tools=["add_reminder"], max_steps=5, prompt="remind me about dentist")
        assert attempts == ["Dentist"]
        assert "stopped without retrying" in ans.lower()
    finally:
        if saved is None:
            REGISTRY.pop("add_reminder", None)
        else:
            REGISTRY["add_reminder"] = saved


def test_post_dispatch_exception_in_write_still_hard_stops():
    """P0.3: an exception raised inside tool.func ('(error running ...)') must NOT retry."""
    attempts = []
    saved = REGISTRY.get("add_reminder")

    def crashing_write(title: str):
        attempts.append(title)
        raise RuntimeError("bridge disconnected mid-write")

    crashing_write.__module__ = "service.tools.assistant_tools"
    REGISTRY["add_reminder"] = Tool(
        "add_reminder", "fake reminder",
        {"type": "object", "properties": {"title": {"type": "string"}}, "required": ["title"]},
        "calendar_write", crashing_write)
    try:
        ans = run([("add_reminder", {"title": "Dentist"}),
                   ("add_reminder", {"title": "Dentist"}), None],
                  tools=["add_reminder"], max_steps=5, prompt="remind me about dentist")
        assert attempts == ["Dentist"]
        assert "stopped without retrying" in ans.lower()
    finally:
        if saved is None:
            REGISTRY.pop("add_reminder", None)
        else:
            REGISTRY["add_reminder"] = saved


if __name__ == "__main__":
    install_fakes()
    test_conditional_waiver_and_execution()
    test_outbound_content_reaches_confirmation_without_heuristic_blocking()
    test_pre_exec_write_failure_self_corrects_up_to_two_retries()
    test_proven_no_effect_not_done_without_question_retries_once()
    test_post_dispatch_uncertain_write_failure_still_hard_stops()
    test_post_dispatch_exception_in_write_still_hard_stops()
    print(f"\n{PASS} passed, {FAIL} failed")
    raise SystemExit(1 if FAIL else 0)
