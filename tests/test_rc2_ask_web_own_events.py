"""0.5.0-rc2 known issue: "when is the next meeting" and "the party on Saturday"
got no tools at all on a model-led Ask turn.

A bare definite event of the kind people keep on their own calendar is the
user's own event: the turn may read the calendar and reminders, and nothing
else (never the web, mail, messages or an effect). A plain "When is the W-9
due?" also reads mail and keeps its one web search. Everything else keeps its
existing envelope.
"""
from __future__ import annotations

import pytest

from service import model_only as mo
from tests.test_calendar_time_contract import inert_entrypoint, run_capture  # noqa: F401
from tests.test_workflow20_knowledge import knowledge_entrypoint, storage  # noqa: F401

# Named-time envelopes the typed parser cannot finish: before this fix they
# forbade every tool on a model-led turn.
OWN_EVENTS = ["When is the next meeting?", "when is the next meeting", "When is the party on Saturday?",
              "When is the dinner on Friday?", "When is the next class?", "When is the next team meeting?",
              # With the person it is with, and an appointment of the user's own.
              "When is the meeting with Dana tomorrow?", "What time is the meeting with Priya?",
              "When is the dentist appointment on Friday?", "When is the next meeting with Dana?",
              "When is the call with the recruiter?", "When is the dinner with Sam on Friday?",
              "When is the meeting tomorrow with Dana?", "When is the class with Professor Lee?"]
# Same shape, other owner: "When's ..." is no named-time envelope (ordinary
# routing).
OWN_EVENTS_ELSEWHERE = ["When's the next team meeting?"]
# Fully parsed own events. The public-title envelope offered them only a web
# search of the user's words, so the calendar and reminders were out of reach.
PARSED_OWN_EVENTS = ["What time is the meeting tomorrow?", "When is the interview this week?",
                     "What time is the standup tomorrow?", "When is the interview?",
                     "When is the meeting tomorrow?", "When is the party?", "When is the team meeting?"]
# Something due that usually sits in the user's own mail. The same envelope
# offered only the web; it keeps that one search and gains mail, calendar and
# reminders.
DUE_QUESTIONS = ["When is the W-9 due?", "When is the rent due?", "When is the essay due?",
                 "When is the assignment due?", "when is the homework due", "When is the invoice due?",
                 "When is the essay due tomorrow?", "please when is the rent due", "When is the tax deadline?",
                 "When is the 1040 due?"]
# Public titles, and own-event or due questions that carry a source rule:
# their envelope is exactly what it was.
UNCHANGED_NAMED_TIMES = {
    "When is the solar eclipse?": "web", "When is Thanksgiving?": "web", "When is the Apple event?": "web",
    "When is the Fed meeting?": "web", "When is the World Cup final?": "web", "When is the Super Bowl?": "web",
    "What time is the Super Bowl?": "web", "When is Easter?": "web", "When is the NBA draft?": "web",
    "When is the Oscars?": "web", "When is the Met Gala?": "web", "When is the WWDC keynote?": "web",
    "When is the election?": "web", "When is the bar exam?": "web", "When is the NBA finals?": "web",
    "When does the Apple event start?": "web", "When is the G20 summit?": "web",
    "What time is the presidential debate?": "web", "What time is the game?": "web",
    "When is the W-9 due? Don't read my email.": "web", "When is the essay due? Do not use Calendar.": "web",
    "When is the interview? Don't read my mail.": "web", "When is the party? Don't read my reminders.": "web",
    "When is the meeting tomorrow? Do not browse.": "none", "When is the W-9 due and email Sam?": "none",
    "When is the rent due? Also text Sam.": "none", "When is the essay due on Friday?": "none",
    "When is the meeting tomorrow? Don't use calendar.": "web",
}
NOT_OWN_EVENTS = [
    # Already owned elsewhere, or not a bare definite event of the user's kind.
    "When is the next lunar eclipse?", "When is the next train to Boston?", "When is the solar eclipse?",
    "When is the next review of my notes?", "When is the next Jordan's thing?",
    "When is the next game?", "When is a meeting?", "When is the meeting with the Lakers?",
    "When is the meeting with the lakers?", "When is the meeting with the board?", "When is the game with the Lakers?",
    "When is the meeting with Dana and Sam?", "When is the party with a DJ?", "When is the dentist?",
    # Compound or a second request.
    "When is the next meeting and email Mom?", "When is the party on Saturday? Also text Sam.",
    "When is the next meeting with Dana and email Mom?",
    # Non-ASCII lookalikes ("Сlass" with a Cyrillic С).
    "When is the next Сlass?",
]


@pytest.mark.parametrize("prompt", OWN_EVENTS + OWN_EVENTS_ELSEWHERE + PARSED_OWN_EVENTS
                         + ["the party on Saturday", "The next meeting?"])
def test_bare_own_events_are_recognised(prompt):
    assert mo.personal_event_question(prompt)


@pytest.mark.parametrize("prompt", OWN_EVENTS_ELSEWHERE)
def test_other_owned_shapes_keep_their_envelope(prompt):
    from service.router.router import routing_guard_contract
    assert routing_guard_contract(prompt, model_led=True) == routing_guard_contract(prompt)


@pytest.mark.parametrize("prompt", PARSED_OWN_EVENTS)
def test_model_led_parsed_own_event_reads_calendar_and_reminders_not_the_web(prompt):
    from service.router.router import routing_guard_contract
    from service.tools.registry import REGISTRY
    forbidden, bindings = routing_guard_contract(prompt, model_led=True)
    assert set(REGISTRY) - forbidden == {"get_upcoming", "search_reminders"}
    assert bindings == {"get_upcoming": {"include_holidays": False}}


@pytest.mark.parametrize("prompt", DUE_QUESTIONS)
def test_model_led_due_question_reads_mail_calendar_and_reminders(prompt):
    from service.router.router import routing_guard_contract
    from service.tools.registry import REGISTRY
    forbidden, bindings = routing_guard_contract(prompt, model_led=True)
    assert set(REGISTRY) - forbidden == {"view_emails", "get_upcoming", "search_reminders", "web_search"}
    # The one public search it already had is unchanged: the user's own words.
    assert bindings["web_search"] == routing_guard_contract(prompt)[1]["web_search"]
    assert bindings["get_upcoming"] == {"include_holidays": False}
    assert "view_emails" not in bindings and "search_reminders" not in bindings


@pytest.mark.parametrize("prompt,old", sorted(UNCHANGED_NAMED_TIMES.items()))
def test_public_titles_and_source_rules_keep_their_envelope(prompt, old):
    from service.router.router import routing_guard_contract
    from service.tools.registry import REGISTRY
    forbidden, bindings = routing_guard_contract(prompt, model_led=True)
    assert set(REGISTRY) - forbidden == ({"web_search"} if old == "web" else set())
    if old == "web":
        assert bindings == {"web_search": {"query": prompt[:prompt.index("?") + 1]}}
    else:
        assert not bindings


def test_actual_model_led_due_question_reads_mail(inert_entrypoint, monkeypatch):
    record = run_capture(inert_entrypoint, monkeypatch, "model-led", "When is the W-9 due?", "view_emails", {})
    assert record["executed"] == [{"name": "view_emails", "args": {}}]


def test_actual_model_led_parsed_own_event_never_searches_the_web(inert_entrypoint, monkeypatch):
    record = run_capture(inert_entrypoint, monkeypatch, "model-led", "What time is the meeting tomorrow?",
                         "web_search", {"query": "meeting tomorrow"})
    assert record["executed"] == []


@pytest.mark.parametrize("prompt", NOT_OWN_EVENTS)
def test_other_shapes_are_not_own_events(prompt):
    assert not mo.personal_event_question(prompt)


@pytest.mark.parametrize("prompt", OWN_EVENTS)
def test_model_led_own_event_reads_only_calendar_and_reminders(prompt):
    from service.router.router import routing_guard_contract
    from service.tools.registry import REGISTRY
    forbidden, bindings = routing_guard_contract(prompt, model_led=True)
    assert set(REGISTRY) - forbidden == {"get_upcoming", "search_reminders"}
    assert bindings == {"get_upcoming": {"include_holidays": False}}
    assert {"web_search", "web_fetch"} <= forbidden


@pytest.mark.parametrize("prompt", OWN_EVENTS)
def test_rules_route_envelope_is_unchanged(prompt):
    """The legacy route still clarifies, so its envelope still grants nothing."""
    from service.router.router import routing_guard_contract
    from service.tools.registry import REGISTRY
    forbidden, bindings = routing_guard_contract(prompt)
    assert set(REGISTRY) <= forbidden and not bindings


@pytest.mark.parametrize("prompt", [
    "When is the next meeting? Do not use Calendar.", "When is the party on Saturday? Don't read my calendar.",
    "When is the meeting with Dana tomorrow? Don't read my calendar.",
])
def test_a_calendar_denial_still_closes_every_source(prompt):
    from service.router.router import routing_guard_contract
    from service.tools.registry import REGISTRY
    forbidden, bindings = routing_guard_contract(prompt, model_led=True)
    assert set(REGISTRY) <= forbidden and not bindings


def test_calendar_leads_the_ask_head_start():
    assert mo.calendar_first("When is the party on Saturday?")
    assert mo.calendar_first("the party on Saturday")
    assert mo.calendar_first("When is the next meeting?")


@pytest.mark.parametrize("name,args", [
    ("web_search", {"query": "next meeting"}), ("view_emails", {}), ("view_messages", {}),
    ("run_shell", {"command": "fictional"}), ("send_message", {"to": "Fictional", "text": "fictional"}),
    ("add_calendar_event", {"title": "Fictional", "start": "2026-11-14 18:00"}),
])
def test_actual_model_led_own_event_runs_nothing_else(inert_entrypoint, monkeypatch, name, args):
    record = run_capture(inert_entrypoint, monkeypatch, "model-led", "When is the party on Saturday?", name, args)
    assert record["executed"] == []


def test_actual_model_led_own_event_reads_the_calendar_and_reminders(inert_entrypoint, monkeypatch):
    record = run_capture(inert_entrypoint, monkeypatch, "model-led", "When is the next meeting?",
                         "get_upcoming", {"query": "meeting", "include_holidays": True})
    assert record["executed"] == [{"name": "get_upcoming", "args": {
        "query": "meeting", "include_holidays": False}}]


def test_actual_model_led_own_event_may_search_reminders(inert_entrypoint, monkeypatch):
    record = run_capture(inert_entrypoint, monkeypatch, "model-led", "When is the party on Saturday?",
                         "search_reminders", {"query": "party"})
    assert [c["name"] for c in record["executed"]] == ["search_reminders"]
