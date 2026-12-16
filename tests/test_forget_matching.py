"""What `forget` removes, and when the call is allowed (service/tools/memory_tools.forget,
service/router/menu.forget_query_problem, service/safety/intent_guard). A real memory store in a
temporary folder, the real guard, and the real loop with a scripted model. Invented values only."""
from __future__ import annotations

import asyncio

import pytest

import service.tools  # noqa: F401  (registers the real tools)
from service.memory.facts import FactStore
from service.safety.intent_guard import problem
from service.tools import memory_tools
from service.tools.registry import REGISTRY

from tests.test_model_led_integration import Approval, call, names, real_names, run  # noqa: F401
from tests.test_model_led_integration import synthetic  # noqa: F401  (fixture)

OWNER = {"claim_effect": lambda tool, args: {"admitted": True}, "finish_effect": lambda claim, ok: True}


@pytest.fixture
def memories(tmp_path, monkeypatch):
    facts = FactStore(tmp_path / "facts.db")
    monkeypatch.setattr(memory_tools, "store", facts)
    monkeypatch.setattr(memory_tools, "_withdraw_held", lambda query: 0)
    return facts


def _forget(query):
    return asyncio.run(memory_tools.forget(query))


def _active(facts):
    return sorted(row["text"] for row in facts.all())


def _guard(query, prompt):
    return problem(REGISTRY["forget"], {"query": query}, prompt)


# -- the tool ------------------------------------------------------------------------------------

def test_a_phrase_forgets_the_one_memory_with_all_its_words(memories):
    memories.add("My birthday is June 9")
    memories.add("Is allergic to penicillin")
    assert _forget("birthday June").startswith("Forgot 1 matching memory")
    assert _active(memories) == ["Is allergic to penicillin"]


def test_my_birthday_forgets_the_stored_birthday(memories):
    memories.add("My birthday is June 9")
    assert _forget("my birthday").startswith("Forgot 1 matching memory")
    assert _active(memories) == []


def test_no_match_forgets_nothing(memories):
    memories.add("My birthday is June 9")
    assert _forget("gate code").startswith("Nothing was forgotten")
    assert _active(memories) == ["My birthday is June 9"]


def test_two_matches_are_listed_and_nothing_is_forgotten(memories):
    memories.add("My birthday is June 9")
    memories.add("Mom's birthday is March 14")
    said = _forget("birthday")
    assert said.startswith("Nothing was forgotten: 2 memories")
    assert "June 9" in said and "March 14" in said and "ask which one" in said
    assert len(_active(memories)) == 2


@pytest.mark.parametrize("query", ["", "   ", "my the a"])
def test_an_empty_query_forgets_nothing(memories, query):
    memories.add("My birthday is June 9")
    assert not _forget(query).startswith("Forgot")
    assert _active(memories) == ["My birthday is June 9"]


# -- the guard: courtesies -----------------------------------------------------------------------

@pytest.mark.parametrize("prompt", ["forget my birthday pls", "forget my birthday please",
                                    "forget my birthday thanks", "forget my birthday, thx"])
def test_a_courtesy_is_not_part_of_the_fact(memories, prompt):
    assert _guard("my birthday", prompt) is None
    assert _guard("birthday", prompt) is None


def test_a_courtesy_never_names_a_fact_alone(memories):
    assert "its query names no fact" in _guard("pls", "forget my birthday pls")


# -- the guard: words of the fact itself ---------------------------------------------------------

ASKED = "Please forget my birthday, I'd rather you didn't keep it."


def test_words_of_the_one_matching_fact_may_be_added(memories):
    memories.add("My birthday is June 9")
    assert _guard("My birthday is June 9", ASKED) is None
    assert _forget("My birthday is June 9").startswith("Forgot 1 matching memory")


def test_an_extra_word_in_no_memory_still_refuses(memories):
    memories.add("My birthday is June 9")
    assert _guard("birthday gym", ASKED) is not None
    assert _guard("birthday March", ASKED) is not None


def test_extra_words_never_choose_between_several_facts(memories):
    memories.add("My birthday is June 9")
    memories.add("Mom's birthday is March 14")
    # Each query has exactly one match, but the person's own words have two: Harbor asks which.
    assert _guard("birthday June", ASKED) is not None
    assert _guard("Mom birthday March", ASKED) is not None
    assert _guard("birthday", ASKED) is None        # forget itself then lists both


def test_a_query_without_every_asked_word_still_refuses(memories):
    memories.add("My birthday is June 9")
    assert _guard("June", ASKED) is not None
    assert _guard("June 9", ASKED) is not None


def test_extra_words_need_a_memory_that_has_them_all(memories):
    memories.add("My birthday is June 9")
    memories.add("Birthday party at the lake")
    # Two memories have "birthday": no query wider than that is allowed.
    assert _guard("birthday party lake", ASKED) is not None


def test_with_no_memories_a_wider_query_refuses(memories):
    assert _guard("birthday June", ASKED) is not None


# -- the offer -----------------------------------------------------------------------------------

@pytest.fixture
def tools(synthetic):
    effects, register = synthetic
    register("forget", "memory_tools", "fs_delete", parameters={
        "type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]})
    register("recall", "memory_tools")
    register("view_emails", "email_tools")
    register("add_reminder", "reminder_tools")
    return effects


@pytest.mark.parametrize("asked, plain", [
    ("forget my birthday pls", "my birthday pls"),
    ("forget that my dentist is on Friday", "that my dentist is on Friday"),
])
def test_asked_to_forget_offers_forget_itself_and_everything_else_as_before(tools, asked, plain):
    # The same words without the request to forget: whatever else they bring in is the same.
    with_forget = run(["Synthetic answer."], prompt=asked)[0].requests[0]
    without = run(["Synthetic answer."], prompt=plain)[0].requests[0]
    assert "forget" in real_names(with_forget)
    assert "forget" not in names(without)
    assert real_names(with_forget) - {"forget"} == real_names(without)
    assert names(with_forget) - {"forget"} == names(without)
    # The other tools are still name-only stubs, as on a turn that asks nothing.
    assert {"recall", "view_emails", "add_reminder"} <= names(with_forget) - real_names(with_forget)


def test_the_first_forget_call_can_carry_its_query(tools):
    run([[call("forget", query="my birthday")], "Done."], prompt="forget my birthday pls",
        approval=Approval(allowed=True), **OWNER)
    assert [args for name, args in tools if name == "forget"] == [{"query": "my birthday"}]


def test_a_question_still_gets_no_forget(tools):
    client, _, _ = run(["Synthetic answer."], prompt="can you forget my birthday?")
    assert "forget" not in names(client.requests[0])


# -- audit notes ---------------------------------------------------------------------------------

def test_an_extra_word_from_a_different_memory_still_refuses(memories):
    memories.add("My birthday is June 9")
    memories.add("Is allergic to penicillin")
    assert _guard("birthday penicillin", ASKED) is not None
    assert _guard("birthday allergic", ASKED) is not None


@pytest.mark.parametrize("prompt", ['reply to Dana with "forget it"', 'my note just says "forget my birthday"'])
def test_quoted_words_never_preload_forget(tools, prompt):
    client, _, _ = run(["Synthetic answer."], prompt=prompt)
    assert "forget" not in real_names(client.requests[0])


def test_forget_it_thanks_names_no_fact(tools, memories):
    client, _, _ = run(["Synthetic answer."], prompt="forget it thanks")
    assert "forget" not in real_names(client.requests[0])
    memories.add("My birthday is June 9")
    assert _guard("birthday", "forget it thanks") is not None
    assert _guard("it thanks", "forget it thanks") is not None


@pytest.mark.parametrize("limit", ["max_schemas", "max_schema_bytes"])
def test_past_the_schema_budget_forget_stays_a_stub(tools, monkeypatch, limit):
    from service.router import model_led
    monkeypatch.setattr(model_led, limit, lambda: 0)
    request = run(["Synthetic answer."], prompt="forget my birthday pls")[0].requests[0]
    assert "forget" not in real_names(request)
    assert "forget" in names(request)      # still within reach, as today: a name-only stub


def test_within_the_budget_forget_counts_against_it(tools, monkeypatch):
    from service.router import model_led
    real = model_led.max_schemas()
    monkeypatch.setattr(model_led, "max_schemas", lambda: 1)
    assert "forget" in real_names(run(["Synthetic answer."], prompt="forget my birthday pls")[0].requests[0])
    assert real >= 1
