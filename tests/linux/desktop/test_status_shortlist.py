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
