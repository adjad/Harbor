"""A reminder request with its time and title is created as given (2026-11-15).

"Set a reminder at 9:00 a.m. tomorrow for Mom's birthday." was read as "on the
birthday's date": the model looked the birthday up in Contacts, found none and
refused. The typed compiler resolves it (the stated time is the alert, what
follows for/about/to is the title); the Ask turn binds that, leads with
add_reminder and offers no contact-date lookup. A request with no time ("remind
me on Mom's birthday") is left to look the date up or ask.

Synthetic only: no Contacts, no Reminders, no model.
"""
import asyncio
import copy
from datetime import datetime, timedelta

import pytest

from service import model_only as mo
from service.agent import loop
from service.tasks.compiler import compile_reminder_create
from service.tools import registry
from tests.test_final_ask_card_and_referents import OWNER
from tests.test_model_led_entrypoint import endpoint  # noqa: F401  (fixture)
from tests.test_model_led_integration import Approval, call, run  # noqa: F401
from tests.test_model_led_integration import synthetic  # noqa: F401  (fixture)

NOW = datetime(2026, 11, 15, 11, 30)          # a Sunday


@pytest.mark.parametrize("prompt, title, when", [
    ("Set a reminder at 9:00 a.m. tomorrow for Mom's birthday.", "Mom's birthday", "2026-11-16T09:00"),
    ("remind me tomorrow at 9 about Mom's birthday", "Mom's birthday", "2026-11-16T09:00"),
    ("set a reminder for Dad's anniversary at 5pm Friday", "Dad's anniversary", "2026-11-20T17:00"),
    ("set a reminder for 9am tomorrow about the dentist", "the dentist", "2026-11-16T09:00"),
    ("remind me at 6 p.m. to call the bank", "call the bank", "2026-11-15T18:00"),
    ("set a reminder at 9am tomorrow to buy milk", "buy milk", "2026-11-16T09:00"),
])
def test_the_stated_time_is_the_alert_and_the_rest_the_title(prompt, title, when):
    plan = compile_reminder_create(prompt, now=NOW)
    assert plan is not None and plan.status == "ready"
    assert (plan.subject.value, plan.temporal.absolute_iso) == (title, when)
    assert mo.typed_reminder(prompt, now=NOW) == {"title": title, "when_iso": when, "kind": "reminder"}


@pytest.mark.parametrize("prompt", [
    "remind me on Mom's birthday",        # no time: look the date up or ask
    "set a reminder for Mom's birthday",
    "remind me tomorrow",                 # no title
    "set a reminder at 9 tomorrow to call Mom and text Dad at 5",
])
def test_a_request_without_both_is_left_to_the_model(prompt):
    assert mo.typed_reminder(prompt, now=NOW) is None


SAT = datetime(2026, 12, 5, 10, 30)          # a Saturday


@pytest.mark.parametrize("prompt", [
    # A day the compiler cannot compute, said with the clock: it was filed
    # for the next 9am or noon, today or tomorrow.
    "remind me to call Mom on 12/24 at 9am",
    "remind me to call Mom on 12/24 at 9am please",
    "remind me to call Mom next week at 10am",
    "remind me at 10am next week to call Mom",
    "remind me to pay the bill at 9am next week",
    "remind me to call Dad on New Year's Day at noon",
    "remind me to call Mom in two weeks at 9am",
    "remind me to call Mom in 3 days at 9am",
    "remind me to call Mom next month at 9am",
    "remind me to pay rent at the end of the month at 9am",
    "remind me to call grandma on Thanksgiving at noon",
    "remind me to pay rent on the first at 9am",
    "remind me to call mom next week in the morning",
])
def test_a_day_it_cannot_compute_is_not_filed_under_today_or_tomorrow(prompt):
    assert mo.typed_reminder(prompt, now=SAT) is None


@pytest.mark.parametrize("prompt, title, when", [
    ("remind me to call Mom on Friday at 9am", "call Mom", "2026-12-11T09:00"),
    ("remind me to call Mom Dec 24 at 9am", "call Mom", "2026-12-24T09:00"),
    ("remind me to call mom next week tuesday at 10am", "call mom next week", "2026-12-08T10:00"),
    # The same words as the title's, not the alert day.
    ("remind me tomorrow at 9am to plan next week", "plan next week", "2026-12-06T09:00"),
    ("remind me at 9am to plan next week", "plan next week", "2026-12-06T09:00"),
    ("remind me at 5pm to review next week's schedule", "review next week's schedule",
     "2026-12-05T17:00"),
    ("remind me to plan for next week at 9am", "plan for next week", "2026-12-06T09:00"),
    ("remind me to plan for christmas at 9am", "plan for christmas", "2026-12-06T09:00"),
    ("remind me to buy halloween candy at 7pm", "buy halloween candy", "2026-12-05T19:00"),
    ("remind me to take 1/2 at 9am", "take 1/2", "2026-12-06T09:00"),
    ("remind me to watch the 9/11 documentary at 8pm", "watch the 9/11 documentary",
     "2026-12-05T20:00"),
])
def test_a_day_said_in_the_title_keeps_the_stated_alert(prompt, title, when):
    assert mo.typed_reminder(prompt, now=SAT) == {"title": title, "when_iso": when, "kind": "reminder"}


SAT_NIGHT = datetime(2026, 12, 5, 21, 30)    # the same Saturday, after 8pm


@pytest.mark.parametrize("prompt", [
    # Only a day or part of day was said, and its default hour (today 9am,
    # tonight 8pm, this afternoon 3pm) is already behind now: binding it filed
    # a reminder the tool refuses as past. The model asks or picks instead.
    "remind me to buy milk today",
    "remind me today to pay rent",
    "remind me to call Mom later today",
    "remind me tonight to lock the door",
    "remind me to take out the trash tonight",
    "remind me to call Mom by tonight",
    "remind me this afternoon to call Mom",
    "remind me to water plants this afternoon",
    "remind me this evening to call Mom",
    "remind me to call Mom this morning",
    "remind me to pay rent today evening",
])
def test_a_default_hour_that_has_passed_is_not_bound(prompt):
    assert mo.typed_reminder(prompt, now=SAT_NIGHT) is None


@pytest.mark.parametrize("prompt, now, title, when", [
    # A default hour still ahead is bound as before.
    ("remind me to buy milk today", datetime(2026, 12, 5, 6, 30), "buy milk", "2026-12-05T09:00"),
    ("remind me tonight to lock the door", SAT, "lock the door", "2026-12-05T20:00"),
    ("remind me to take out the trash tonight", SAT, "take out the trash", "2026-12-05T20:00"),
    ("remind me this evening to call Mom", datetime(2026, 12, 5, 14, 30), "call Mom", "2026-12-05T18:00"),
    ("remind me this afternoon to call Mom", SAT, "call Mom", "2026-12-05T15:00"),
    ("remind me to call Mom this morning", datetime(2026, 12, 5, 6, 30), "call Mom", "2026-12-05T09:00"),
    # Another day's default, and a stated clock, are unchanged after 8pm.
    ("remind me to call Mom tomorrow", SAT_NIGHT, "call Mom", "2026-12-06T09:00"),
    ("remind me to stretch tomorrow night", SAT_NIGHT, "stretch", "2026-12-06T20:00"),
    ("remind me to call Mom friday", SAT_NIGHT, "call Mom", "2026-12-11T09:00"),
    ("remind me to call Mom today at 11pm", SAT_NIGHT, "call Mom", "2026-12-05T23:00"),
    ("remind me to call Mom tonight at 11pm", SAT_NIGHT, "call Mom", "2026-12-05T23:00"),
    ("remind me to call Mom at 10pm", SAT_NIGHT, "call Mom", "2026-12-05T22:00"),
    # A stated clock that has passed is still the user's own time: the tool
    # says it has passed.
    ("remind me to call Mom today at 9am", SAT, "call Mom", "2026-12-05T09:00"),
])
def test_a_default_hour_still_ahead_or_a_stated_clock_is_bound(prompt, now, title, when):
    assert mo.typed_reminder(prompt, now=now) == {"title": title, "when_iso": when, "kind": "reminder"}


@pytest.mark.parametrize("prompt, title, when", [
    # "in the" goes with its part of day, not into the title ("take my pills in the").
    ("remind me to take my pills in the morning", "take my pills", "2026-12-06T09:00"),
    ("set a reminder to take my pills in the morning", "take my pills", "2026-12-06T09:00"),
    ("remind me to stretch in the afternoon", "stretch", "2026-12-05T15:00"),
    ("remind me to call the bank in the evening", "call the bank", "2026-12-05T18:00"),
    ("remind me to put the bins out in the evening", "put the bins out", "2026-12-05T18:00"),
    ("remind me to plan the week in the morning", "plan the week", "2026-12-06T09:00"),
    ("remind me to sit in the sun in the afternoon", "sit in the sun", "2026-12-05T15:00"),
    ("remind me to call Mom on dec 8 in the morning", "call Mom", "2026-12-08T09:00"),
    # Unchanged: a day with its part of day, a title that says "every", "each"
    # or "daily" inside it, and a part of day said with "this".
    ("remind me to call Mom tomorrow morning", "call Mom", "2026-12-06T09:00"),
    ("remind me to water plants this evening", "water plants", "2026-12-05T18:00"),
    ("remind me to go to bed early tonight", "go to bed early", "2026-12-05T20:00"),
    ("remind me to check every window tonight", "check every window", "2026-12-05T20:00"),
    ("remind me to text each of the team at 5pm", "text each of the team", "2026-12-05T17:00"),
    ("remind me to submit the daily report at 5pm", "submit the daily report", "2026-12-05T17:00"),
    ("remind me to submit weekly timesheet at 5pm", "submit weekly timesheet", "2026-12-05T17:00"),
    ("remind me to read the Daily at 9am", "read the Daily", "2026-12-06T09:00"),
    # A title that ends in "each" with no part of day or weekday after it.
    ("remind me to give the kids a dollar each at 5pm", "give the kids a dollar each", "2026-12-05T17:00"),
    ("remind me to give the kids a dollar each tomorrow", "give the kids a dollar each", "2026-12-06T09:00"),
    ("remind me to pay everyone back each at noon", "pay everyone back each", "2026-12-05T12:00"),
])
def test_a_part_of_day_said_with_in_the_leaves_a_clean_title(prompt, title, when):
    assert mo.typed_reminder(prompt, now=SAT) == {"title": title, "when_iso": when, "kind": "reminder"}


@pytest.mark.parametrize("prompt", [
    # A repeat the reminder tool cannot set: binding it filed a one-off with
    # the repeat words stuck in the title ("take my pills every").
    "remind me to take my pills every night at 10pm",
    "remind me to take my pills each morning at 8am",
    "remind me to take my pills every morning",
    "remind me to take my pills every day at 8am",
    "remind me to water plants daily at 9am",
    "remind me to take vitamins nightly at 9pm",
    "remind me to take my pills every monday at 8am",
    "remind me to read one chapter each night at 9pm",
])
def test_a_repeating_reminder_is_left_to_the_model(prompt):
    assert mo.typed_reminder(prompt, now=SAT) is None


def test_the_ask_turn_binds_the_reminder_and_offers_no_birthday_lookup(endpoint, monkeypatch):
    monkeypatch.delenv("HARBOR_MODEL_ONLY", raising=False)
    for name, module, category in (("add_reminder", "assistant_tools", "assistant_write"),
                                   ("contact_dates", "contacts_tools", "assistant_read"),
                                   ("lookup_contact", "imessage_tools", "contacts_read")):
        async def fake(**args):
            return "unused"
        fake.__module__ = "service.tools." + module
        registry.REGISTRY[name] = registry.Tool(name, "Synthetic", {"type": "object", "properties": {}},
                                                category, fake)
    sid = endpoint.store.create_session()
    endpoint.request("Set a reminder at 9:00 a.m. tomorrow for Mom's birthday.", sid)
    sent = endpoint.agent_calls[-1]
    tomorrow = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d")
    assert sent["tool_argument_bindings"]["add_reminder"] == {
        "title": "Mom's birthday", "when_iso": f"{tomorrow}T09:00", "kind": "reminder"}
    assert "contact_dates" in sent["forbidden_tools"]
    assert "THIS REMINDER" in (sent.get("style_hint") or "")

    # No time given: nothing bound, and the birthday lookup stays offered.
    endpoint.request("remind me on Mom's birthday", endpoint.store.create_session())
    sent = endpoint.agent_calls[-1]
    assert "add_reminder" not in (sent.get("tool_argument_bindings") or {})
    assert "contact_dates" not in sent["forbidden_tools"]


def test_the_model_cannot_change_the_bound_title_or_time(synthetic):
    effects, register = synthetic
    register("add_reminder", "assistant_tools", "assistant_write", parameters={
        "type": "object", "properties": {"title": {"type": "string"}, "when_iso": {"type": "string"},
                                         "kind": {"type": "string"}}, "required": ["title", "when_iso"]})
    register("contact_dates", "contacts_tools", "assistant_read",
             parameters={"type": "object", "properties": {"days": {"type": "integer"}}})
    bound = mo.typed_reminder("Set a reminder at 9:00 a.m. tomorrow for Mom's birthday.", now=NOW)
    run([[call("contact_dates", days=30)],
         [call("add_reminder", title="Mom birthday day", when_iso="2027-03-02T00:00")], "Set."],
        prompt="Set a reminder at 9:00 a.m. tomorrow for Mom's birthday.", approval=Approval(True),
        tool_argument_bindings={"add_reminder": bound}, forbidden_tools=frozenset({"contact_dates"}), **OWNER)
    assert effects == [("add_reminder", bound)]          # no lookup ran; the user's words won
