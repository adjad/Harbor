"""The Meet page's model, driven the way a person drives it."""
from __future__ import annotations

import pytest

from tests.linux.pages.fakes import FakeContext, check_words, nodes, press, said, type_in  # sets the import path
from harbor_shell.pages.meet.model import MeetModel, notes_markdown  # noqa: E402
from harbor_shell.pages.settings import spec  # noqa: E402

IDLE = {"state": "idle", "id": "", "seconds": 0, "level": 0.0, "mic": True, "system": False,
        "heard": "", "missed_s": 0.0, "detail": "", "audio_destination": None, "notes_destination": None}


def recording(mid="aaa", **more):
    return {**IDLE, "state": "recording", "id": mid, "seconds": 12, "level": 0.4, "heard": "Hello Sam.", **more}


NOTES = {"summary": "Sam and Maya planned the launch.", "decisions": ["Ship on Friday."],
         "action_items": [{"task": "Send the plan", "owner": "Maya", "due": "2026-12-14", "reminder": ""},
                          {"task": "Book a room", "owner": "Sam", "due": "", "reminder": ""}],
         "follow_up": "Thanks all. Ship on Friday."}


def meeting(mid="aaa", status="done", notes=NOTES, **more):
    return {"id": mid, "title": "Launch plan", "status": status, "started_at": 1_800_000_000,
            "heard_s": 600.0, "missed_s": 0.0, "notes": notes, "error": "", "transcript": "We talked.", **more}


def page(routes=None, state=IDLE, past=(), shown=True):
    box = {"state": state}
    base = {"GET /meetings/record": lambda _b: box["state"],
            "GET /meetings": {"meetings": list(past), "audio_destination": None}}
    ctx = FakeContext({**base, **(routes or {})})
    model = MeetModel(ctx)
    if shown:
        ctx.show()
    return ctx, model, box


def test_start_view_says_the_four_things():
    ctx, m, _ = page()
    text = said(m)
    assert "Include the other side of a call" in text
    assert "tell the other people" in text
    assert "nothing leaves this computer" in text
    check_words(m)


def test_audio_that_leaves_is_named():
    ctx, m, _ = page(state=TO_CLOUD)
    assert "the audio and the words are sent to OpenRouter" in said(m) and HERE not in said(m)


def test_words_that_leave_are_named_though_the_audio_stays():
    """Everything is on, and a speech model on this computer hears the meeting."""
    ctx, m, box = page(state={**IDLE, "notes_destination": "OpenRouter"})
    for state in (IDLE, recording()):
        box["state"] = {**state, "notes_destination": "OpenRouter"}
        ctx.events.send("recording", {})
        text = said(m)
        assert HERE not in text and "The words are sent to OpenRouter, which writes the notes." in text
        assert "The audio stays on this computer." in text
        check_words(m)
    box["state"] = {**IDLE, "state": "writing", "id": "aaa", "notes_destination": "OpenRouter"}
    ctx.tick()
    assert "Writing the notes" in said(m) and "The words are sent to OpenRouter" in said(m)


def test_writing_the_notes_again_says_where_the_words_go():
    stopped = meeting(status="stopped", notes=None)
    ctx, m, box = page({"GET /meetings/aaa": stopped}, past=[stopped],
                       state={**IDLE, "notes_destination": "OpenRouter"})
    press(m, "open", "aaa")
    assert "The words are sent to OpenRouter" in said(m)
    ctx.events.send("service", {"state": "starting"})
    assert "The words are sent" not in said(m) and not spec.find(m.view(), "rewrite").enabled
    m.act(("rewrite",))
    assert not [s for s in ctx.sent if s[0] == "POST"]
    check_words(m)


HERE, WAITS = "nothing leaves this computer", "Harbor is checking whether the audio or the words leave this computer."
TO_CLOUD = {**IDLE, "audio_destination": "OpenRouter", "notes_destination": "OpenRouter"}


def may_start(m):
    return any(isinstance(n, spec.Button) and n.action == ("start",) and n.enabled for n in nodes(m.view()))


def test_a_failed_read_after_a_restart_never_keeps_the_old_answer():
    """Everything was just turned on: the service restarts, and for a moment nothing answers."""
    ctx, m, box = page()
    assert HERE in said(m) and may_start(m)
    ctx.events.send("service", {"state": "starting"})
    assert HERE not in said(m) and WAITS in said(m) and not may_start(m)
    box["state"] = (503, {})
    ctx.events.send("service", {"state": "ready"})
    assert HERE not in said(m) and not may_start(m)
    m.act(("start",))                       # Enter in the title box asks for it too
    assert not [s for s in ctx.sent if s[0] == "POST"]
    check_words(m)
    box["state"] = TO_CLOUD
    ctx.tick()                              # it asks again by itself
    assert "sent to OpenRouter" in said(m) and may_start(m)


def without(key):
    return {k: v for k, v in IDLE.items() if k != key}


@pytest.mark.parametrize("answer", [(0, None), (503, {}), without("audio_destination"), without("notes_destination"),
                                    {**IDLE, "audio_destination": " "}, {**IDLE, "notes_destination": 0}])
def test_showing_the_page_again_asks_afresh(answer):
    ctx, m, box = page()
    ctx.hide()
    box["state"] = answer
    ctx.show()
    assert HERE not in said(m) and WAITS in said(m) and not may_start(m) and ctx.timers


def test_the_list_of_meetings_never_says_where_the_audio_goes():
    """It knows nothing of the words."""
    ctx, m, _ = page({"GET /meetings": {"meetings": [], "audio_destination": None}}, state=without("notes_destination"))
    m.read_list()
    assert HERE not in said(m) and not may_start(m)


def test_an_answer_from_before_the_restart_does_not_count():
    ctx, m, box = page()
    ctx.slow = True
    m.read_state()
    ctx.slow = False
    box["state"] = (503, {})
    ctx.events.send("service", {"state": "starting"})
    ctx.answer()                            # the old "nothing leaves" arrives only now
    assert HERE not in said(m) and not may_start(m)


def test_start_says_what_the_person_was_shown_and_a_refusal_shows_the_new_place():
    ctx, m, box = page()
    box["state"] = TO_CLOUD
    ctx.routes["POST /meetings/record"] = (409, {"detail": "Where the audio goes has changed. Check it, then start again."})
    press(m, "start")
    press(m, "start")
    assert [b["audio_destination"] for method, _, b in ctx.sent if method == "POST"] == [None, "OpenRouter"]
    assert "has changed" in said(m) and "sent to OpenRouter" in said(m) and HERE not in said(m)


def test_the_line_follows_a_change_during_a_recording():
    ctx, m, box = page(state=recording())
    assert HERE in said(m)
    box["state"] = recording(audio_destination="OpenRouter", notes_destination="OpenRouter")
    ctx.tick()
    assert "sent to OpenRouter" in said(m) and HERE not in said(m)
    box["state"] = recording()
    ctx.tick()
    assert "Some of this meeting was sent to OpenRouter" in said(m) and "kept and nothing" not in said(m)
    check_words(m)
    box["state"] = {**recording(), "audio_destination": ""}
    ctx.tick()
    assert WAITS in said(m) and HERE not in said(m)
    box["state"] = (503, {})
    ctx.tick()
    assert WAITS in said(m) and "isn't answering" in said(m) and ctx.timers


def test_a_lost_answer_to_start_finds_the_recording():
    ctx, m, box = page({"POST /meetings/record": (0, None)})
    box["state"] = (0, None)                # nothing answers at first
    press(m, "start")
    assert "Checking whether the meeting started" in said(m) and "Start meeting" not in said(m)
    check_words(m)
    box["state"] = recording()              # it had started
    ctx.tick()
    assert "Listening" in said(m) and spec.find(m.view(), "stop") and "isn't answering" not in said(m)


def test_a_start_that_never_arrived_can_be_pressed_again():
    ctx, m, box = page({"POST /meetings/record": (0, None)})
    press(m, "start")
    assert "isn't answering" in said(m) and may_start(m)


def test_leaving_while_it_starts_never_leaves_the_page_stuck():
    ctx, m, _ = page({"POST /meetings/record": (409, {"detail": "No microphone."})})
    ctx.slow = True
    press(m, "start")
    ctx.hide()
    ctx.slow = False
    ctx.answer()
    ctx.show()
    assert may_start(m)


def test_audio_sent_before_the_page_was_left_is_still_named():
    """Start while the audio goes to a provider, leave before the answer, and by the time the
    page is back the audio stays here."""
    ctx, m, box = page({"POST /meetings/record": recording(audio_destination="OpenRouter",
                                                           notes_destination="OpenRouter")}, state=TO_CLOUD)
    ctx.slow = True
    press(m, "start")
    ctx.hide()
    ctx.slow = False
    box["state"] = recording()
    ctx.answer()
    ctx.show()
    assert "Some of this meeting was sent to OpenRouter." in said(m)
    assert "No audio is kept and nothing leaves" not in said(m)
    check_words(m)
    ctx.tick()
    assert "Some of this meeting was sent to OpenRouter." in said(m)
    box["state"] = recording("bbb")                 # another meeting, all of it on this computer
    ctx.tick()
    assert "was sent to" not in said(m) and HERE in said(m)


@pytest.mark.parametrize("ends", ["refused", "over"])
def test_a_later_meeting_is_not_told_of_an_earlier_ones_audio(ends):
    answer = (409, {"detail": "No microphone."}) if ends == "refused" else recording(
        audio_destination="OpenRouter", notes_destination="OpenRouter")
    ctx, m, box = page({"POST /meetings/record": answer, "GET /meetings/aaa": meeting()}, state=TO_CLOUD)
    if ends == "over":
        ctx.slow = True
    press(m, "start")
    if ends == "over":
        ctx.slow = False
        box["state"] = recording(audio_destination="OpenRouter", notes_destination="OpenRouter")
        ctx.answer()
        box["state"] = IDLE
        ctx.tick()
    assert m.phase == "idle"
    box["state"] = recording("bbb")
    ctx.events.send("recording", {})
    assert m.phase == "recording" and "was sent to" not in said(m) and HERE in said(m)


def test_loading_then_failure_offers_try_again():
    ctx = FakeContext({"GET /meetings/record": (503, {}), "GET /meetings": (503, {})})
    m = MeetModel(ctx)
    ctx.show()
    assert "isn't answering" in said(m)
    check_words(m)
    ctx.routes.update({"GET /meetings/record": IDLE, "GET /meetings": {"meetings": [], "audio_destination": None}})
    press(m, "reload")
    assert "Start meeting" in said(m)


def test_start_sends_title_and_call_choice_then_polls():
    ctx, m, box = page({"POST /meetings/record": {"id": "aaa"}})
    type_in(m, "title", "  Launch   plan ")
    press(m, "call", value=True)
    box["state"] = recording()
    press(m, "start")
    assert ("POST", "/meetings/record", {"title": "Launch plan", "system_audio": True,
                                                 "audio_destination": None}) in ctx.sent
    text = said(m)
    assert "Listening" in text and "0:12" in text and "Hello Sam." in text and "Stop" in text
    assert "Hearing the microphone only." in text
    check_words(m)
    assert ctx.timers


def test_start_refused_says_why():
    busy = (409, {"detail": "A meeting is already being recorded. Stop it first."})
    ctx, m, _ = page({"POST /meetings/record": busy})
    press(m, "start")
    assert "already being recorded" in said(m)
    assert "Start meeting" in said(m)


def test_missing_microphone_is_said_while_recording():
    ctx, m, box = page(state=recording(mic=False))
    assert "No microphone is connected" in said(m)
    box["state"] = recording(mic=False, detail="The microphone was unplugged.")
    ctx.tick()
    assert "was unplugged" in said(m)


def test_silent_microphone_is_said_after_a_while():
    ctx, m, box = page(state=recording(seconds=5, level=0.3))
    assert "silent" not in said(m)
    box["state"] = recording(seconds=30, level=0.0)
    ctx.tick()
    assert "microphone is silent" in said(m)
    box["state"] = recording(seconds=31, level=0.3)
    ctx.tick()
    assert "silent" not in said(m)


def test_missed_and_call_audio_lines():
    ctx, m, _ = page(state=recording(system=True, missed_s=40.0))
    text = said(m)
    assert "Missed about 40 s" in text and "microphone and the call" in text


def test_leaving_the_page_does_not_stop_it_and_return_picks_up():
    ctx, m, box = page(state=recording())
    ctx.hide()
    assert not ctx.timers
    assert not any(p.endswith("/stop") for _, p, _b in ctx.sent)
    box["state"] = recording(seconds=90, heard="Later words.")
    ctx.show()
    assert "1:30" in said(m) and "Later words." in said(m)


def test_polls_only_while_shown_and_in_progress():
    ctx, m, box = page()
    assert not ctx.timers
    box["state"] = recording()
    ctx.events.send("recording", {})
    assert ctx.timers
    ctx.hide()
    n = len(ctx.sent)
    ctx.tick()
    assert len(ctx.sent) == n


def test_stop_writes_then_opens_the_notes_when_idle():
    ctx, m, box = page({"POST /meetings/record/stop": {}, "GET /meetings/aaa": meeting()}, state=recording())
    press(m, "stop")
    assert ("POST", "/meetings/record/stop", {}) in ctx.sent
    box["state"] = {**IDLE, "state": "writing", "id": "aaa"}
    ctx.tick()
    assert "Writing the notes" in said(m)
    check_words(m)
    box["state"] = IDLE
    ctx.tick()
    text = said(m)
    assert "Sam and Maya planned the launch." in text and "Add reminder" in text
    check_words(m)
    assert not ctx.timers


def test_stop_failure_keeps_recording():
    ctx, m, _ = page({"POST /meetings/record/stop": (503, {})}, state=recording())
    press(m, "stop")
    assert "Stop" in said(m) and "isn't answering" in said(m)


def test_words_never_reach_a_different_meeting():
    ctx, m, box = page({"POST /meetings/record": {"id": "bbb"}}, state=recording("aaa", heard="Old words."))
    ctx.slow = True
    ctx.tick()                              # a poll for meeting aaa is now waiting
    ctx.slow = False
    box["state"] = IDLE
    m.phase, m.live_id = "idle", ""         # that meeting ended elsewhere
    ctx.slow = True
    press(m, "start")
    box["state"] = recording("bbb", heard="")
    ctx.slow = False
    ctx.answer()
    assert "Old words." not in said(m)
    ctx.tick()
    assert "Old words." not in said(m) and "appear here" in said(m)


def test_late_poll_before_start_does_not_count():
    ctx, m, box = page({"POST /meetings/record": {"id": "bbb"}})
    ctx.slow = True
    m.reading = False
    m.read_state()                          # waits, with the old idle answer
    ctx.slow = False
    box["state"] = recording("bbb", heard="")
    press(m, "start")
    ctx.answer()
    assert "Listening" in said(m)


def test_reminder_added_shows_date_and_cannot_repeat():
    done = {**meeting(), "notes": {**NOTES, "action_items": [
        {**NOTES["action_items"][0], "reminder": "2026-12-14"}, NOTES["action_items"][1]]}}
    ctx, m, _ = page({"GET /meetings/aaa": meeting(), "POST /meetings/aaa/actions/0/reminder": done},
                     past=[meeting()])
    press(m, "open", "aaa")
    press(m, "remind", "aaa", 0)
    assert "Reminder added for Mon Dec 14" in said(m)
    posts = [s for s in ctx.sent if s[0] == "POST"]
    m.act(("remind", "aaa", 0))
    assert [s for s in ctx.sent if s[0] == "POST"] == posts
    check_words(m)


def test_reminder_failure_shows_reason_and_can_retry():
    no = (400, {"detail": "Harbor couldn't add that reminder. Try again from Ask."})
    ctx, m, _ = page({"GET /meetings/aaa": meeting(), "POST /meetings/aaa/actions/1/reminder": no},
                     past=[meeting()])
    press(m, "open", "aaa")
    press(m, "remind", "aaa", 1)
    assert "couldn't add that reminder" in said(m)
    assert "Add reminder" in said(m)


def test_double_press_while_adding_sends_once():
    ctx, m, _ = page({"GET /meetings/aaa": meeting(), "POST /meetings/aaa/actions/0/reminder": meeting()},
                     past=[meeting()])
    press(m, "open", "aaa")
    ctx.slow = True
    press(m, "remind", "aaa", 0)
    m.act(("remind", "aaa", 0))
    assert len([s for s in ctx.sent if s[0] == "POST"]) == 1
    assert "Adding" in said(m)


def test_past_meetings_open_and_delete_asks_first():
    ctx, m, _ = page({"GET /meetings/aaa": meeting(), "DELETE /meetings/aaa": {"deleted": True}},
                     past=[meeting(), meeting("rec", status="recording")])
    assert "Launch plan" in said(m)
    assert spec.find(m.view(), "open", "aaa") and not spec.find(m.view(), "open", "rec")    # still recording
    press(m, "ask", "delete:aaa")
    assert "Delete this meeting?" in said(m)
    assert not any(s[0] == "DELETE" for s in ctx.sent)
    press(m, "never_mind")
    assert not any(s[0] == "DELETE" for s in ctx.sent)
    press(m, "ask", "delete:aaa")
    ctx.routes["GET /meetings"] = {"meetings": [], "audio_destination": None}
    press(m, "delete", "aaa")
    assert ("DELETE", "/meetings/aaa", {}) in ctx.sent
    assert "Earlier meetings" not in said(m)


def test_slow_open_of_an_earlier_meeting_does_not_overwrite_a_later_one():
    routes = {"GET /meetings/aaa": meeting("aaa", title="First"),
              "GET /meetings/bbb": meeting("bbb", title="Second")}
    ctx, m, _ = page(routes, past=[meeting("aaa"), meeting("bbb")])
    ctx.slow = True
    press(m, "open", "aaa")
    m.act(("open", "bbb"))
    ctx.slow = False
    ctx.answer()
    assert "Second" in said(m) and "First" not in said(m)


def test_no_notes_offers_to_write_again():
    stopped = meeting(status="stopped", notes=None,
                      error="Harbor heard no speech in that meeting, so there are no notes.")
    ctx, m, _ = page({"GET /meetings/aaa": stopped, "POST /meetings/aaa/finish": meeting()}, past=[stopped])
    press(m, "open", "aaa")
    assert "heard no speech" in said(m)
    press(m, "rewrite")
    assert "Sam and Maya planned the launch." in said(m)


def test_notes_as_markdown_save_and_copy(tmp_path):
    ctx, m, _ = page({"GET /meetings/aaa": meeting()}, past=[meeting()])
    press(m, "open", "aaa")
    press(m, "copy")
    assert ctx.copied and ctx.copied[0].startswith("# Launch plan")
    assert "- Send the plan (Maya · by Mon Dec 14)" in notes_markdown(meeting())
    ctx.save_path = str(tmp_path / "notes.md")
    press(m, "save")
    assert (tmp_path / "notes.md").read_text().startswith("# Launch plan")
    assert ctx.notices == ["Notes copied.", "Notes saved."]
