"""The tools a turn starts with, from the words of the request alone (service/main._ask_tool_rank),
once the Linux tool wording is installed. A question about whether something is on must start
with the tool that reads it, ahead of the switch that changes it: the Linux wording of
system_status once left it out, and the model turned the Wi-Fi off and on when asked not to."""
from __future__ import annotations

import copy

import pytest

from service.linux.desktop import tools
from service.tools import registry, short_descriptions


@pytest.fixture
def rank(monkeypatch):
    import service.tools  # noqa: F401
    from service import main
    kept = {name: copy.copy(tool) for name, tool in registry.REGISTRY.items()}
    monkeypatch.setattr(registry, "REGISTRY", kept)
    monkeypatch.setattr(short_descriptions, "SHORT", dict(short_descriptions.SHORT))
    tools.install()
    return lambda prompt: main._ask_tool_rank(prompt)[0]


@pytest.mark.parametrize("prompt", ["is the wifi on", "don't turn off the wifi, just tell me if it's on"])
def test_asking_whether_wifi_is_on_starts_with_the_status_ahead_of_the_switch(rank, prompt):
    top = rank(prompt)
    assert "system_status" in top
    assert "toggle_setting" not in top or top.index("system_status") < top.index("toggle_setting")


@pytest.mark.parametrize("prompt, tool", [
    ("turn off wifi", "toggle_setting"),                                   # the switch is still there to act
    ("turn everything off", "toggle_setting"),
    ("I watered the plants, check that reminder off", "complete_reminder"),  # "off" alone is not status
])
def test_the_status_wording_takes_no_place_from_a_tool_that_acts(rank, prompt, tool):
    assert tool in rank(prompt)


def test_the_linux_status_wording_says_it_only_reads(rank):
    text = registry.REGISTRY["system_status"].description
    assert "read-only" in text and "on/off" in text and "is on" in text
    assert "Read-only" in short_descriptions.SHORT["system_status"]


@pytest.mark.parametrize("prompt", ["scedule a text to mom at 9pm with my schedule for tmrow",
                                    "schedule an email to myself at 6pm tonight with my schedule for tomorrow"])
def test_asking_to_schedule_a_send_starts_with_schedule_send(rank, prompt):
    # The Linux wording of toggle_setting no longer says "schedule", which had kept one read out
    # of these head starts; schedule_send now leads on the request itself, Mac and Linux alike.
    assert rank(prompt)[0] == "schedule_send"


@pytest.mark.parametrize("prompt, leads", [
    ("scedule a text to mom at 9pm", ["schedule_send"]),
    ("Schedule a text to Sam for tomorrow at 8am saying good luck", ["schedule_send"]),
    ("did i schedule a text to mom?", []),             # a question never leads with a send
    ("what's on my schedule for tomorrow", []),       # the calendar, not a send
    ("don't schedule a text to mom", []),             # a negation
    ("do not schedule an email to Sam", []),
    ("never schedule messages for me", []),
    ('what does "please schedule a message" mean', []),   # quoted words are not the ask
    ("schedule this meeting at 3", []),               # no message named: the calendar's
    ("schedule it for 3pm", []),
])
def test_the_scheduled_send_lead(prompt, leads):
    from service.model_only import direct_leads
    assert [n for n in direct_leads(prompt) if n == "schedule_send"] == leads


@pytest.mark.parametrize("prompt", ["schedule this meeting at 3", "schedule it for 3pm"])
def test_scheduling_a_meeting_keeps_the_calendar_ahead_of_a_scheduled_send(rank, prompt):
    top = rank(prompt)
    calendar = [n for n in top if n in {"get_upcoming", "find_free_time", "plan_meeting",
                                        "add_calendar_event", "update_event"}]
    assert calendar
    assert "schedule_send" not in top or top.index(calendar[0]) < top.index("schedule_send")
