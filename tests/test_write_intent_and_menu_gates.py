"""P0.4 — Write-intent interrogative guards, menu write-gate isolation, calendar
read-first ordering, and zero-arg stub guards for harbor_admin / assistant_read.
"""
from __future__ import annotations

import pytest

from service.router import menu
from service.router.router import SEND_MESSAGE_RE, has_write_intent
from service.tools import registry


@pytest.mark.parametrize("prompt", [
    "did mom text me today?",
    "did Sarah message me?",
    "has Dana dm me yet?",
    "have they texted me about dinner?",
    "what did mom text me today?",
    "when did Alex message me?",
])
def test_interrogative_text_me_queries_do_not_trigger_write_intent(prompt):
    assert not SEND_MESSAGE_RE.search(prompt), prompt
    assert has_write_intent(prompt) is False, prompt


@pytest.mark.parametrize("prompt", [
    "text me a summary of today's meetings",
    "check my calendar and text me",
    "can you text me the gate code?",
    "please dm me the address",
    "message mom that I'll be late",
    "hey harbor, text me my agenda",
])
def test_imperative_and_request_text_me_prompts_keep_write_intent(prompt):
    assert SEND_MESSAGE_RE.search(prompt), prompt
    assert has_write_intent(prompt) is True, prompt


def test_menu_hinted_gate_only_opens_remember_not_other_write_tools():
    import service.tools  # noqa: F401

    cal_menu = menu.build_menu("what's on my calendar tomorrow?")
    assert cal_menu[:4] == ["get_upcoming", "find_free_time", "search_reminders", "get_my_day_plan"]
    for write_tool in ("clear_reminders", "send_email", "send_message",
                       "write_file", "remember"):
        assert write_tool not in cal_menu, (write_tool, cal_menu)

    # `save_knowledge` / `edit_knowledge` / `delete_knowledge` are fs_write/fs_delete
    # in the non-files `knowledge` family: a family hint must NEVER open the
    # fs_write gate for them on a read query (only `remember` may open via hint).
    knowledge_menu = menu.build_menu("what is in my knowledge base?")
    assert "read_knowledge" in knowledge_menu
    for write_tool in ("save_knowledge", "edit_knowledge", "delete_knowledge"):
        assert write_tool not in knowledge_menu, (write_tool, knowledge_menu)

    # Memory hint still opens `remember`, and explicit forget requests still open `forget`.
    assert "remember" in menu.build_menu("remember that my wife's birthday is March 3")
    assert "forget" in menu.build_menu("forget my gate code")
    assert "forget" not in menu.build_menu("what is my gate code?")


def test_core_calendar_puts_read_tools_first():
    assert menu.CORE["calendar"][:4] == (
        "get_upcoming", "find_free_time", "search_reminders", "get_my_day_plan",
    )


def test_runnable_stub_call_blocks_empty_args_for_harbor_admin_and_assistant_read():
    async def noop(**_):
        return "ok"

    params = {"type": "object", "properties": {"query": {"type": "string"}}, "required": []}
    admin_tool = registry.Tool("harbor_status", "status", params, "harbor_admin", noop)
    asst_tool = registry.Tool("get_upcoming", "cal", params, "assistant_read", noop)
    email_tool = registry.Tool("view_emails", "mail", params, "email_read", noop)

    # Empty-arg slips on harbor_admin / assistant_read must load schema first.
    assert registry.runnable_stub_call(admin_tool, {}) is False
    assert registry.runnable_stub_call(asst_tool, {}) is False

    # Valid non-empty args still run immediately.
    assert registry.runnable_stub_call(admin_tool, {"query": "models"}) is True
    assert registry.runnable_stub_call(asst_tool, {"query": "dentist"}) is True

    # Other read categories with no required args still run cleanly.
    assert registry.runnable_stub_call(email_tool, {}) is True
