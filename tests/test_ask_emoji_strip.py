"""Ask's answer carries no emoji: the final text event, the stored turn and the
streamed deltas (service/answer_emoji.py over service/text_emoji.strip_emoji).
Message drafts are the user's words and keep theirs.

Scripted agent loops and invented text only. No model, server or user data.
"""
from __future__ import annotations

import copy
import random

import pytest

from service.answer_emoji import EmojiStream
from service.text_emoji import strip_emoji
from tests.test_model_led_entrypoint import endpoint  # noqa: F401  (fixture)

CASES = [
    "Great news 😊 you are free at 3!",
    "All set ✅\nNext: lunch 🍕.",
    "Family 👨‍👩‍👧 trip 🇫🇷 soon 👍🏽",
    "Code: `x = '😊'` stays, this goes 😊",
    "```\nprint('😊')\n```\nDone 🎉",
    "Press 1️⃣ then 2",
    "Count 123 items → 4 left • ✓ ok ❤️",
    "Mid😊word",
]


def _stream(text, rng):
    s, out, i = EmojiStream(), [], 0
    while i < len(text):
        n = rng.randint(1, 4)
        out.append(s.feed(text[i:i + n]))
        i += n
    out.append(s.flush())
    return out


@pytest.mark.parametrize("text", CASES)
def test_streamed_pieces_match_the_whole_strip_for_any_chunking(text):
    rng = random.Random(7)
    for _ in range(80):
        assert "".join(_stream(text, rng)) == strip_emoji(text)


def test_a_trailing_partial_sequence_is_held_until_it_ends():
    s = EmojiStream()
    assert s.feed("Nice 👍") == "Nice"
    assert s.feed("🏽") == ""              # the skin tone joins the held emoji
    assert s.feed(" work") == " work"
    assert s.flush() == ""


def test_an_open_code_fence_passes_untouched_and_a_split_fence_is_held():
    s = EmojiStream()
    assert s.feed("Here:\n``") == "Here:\n"     # may be the start of a fence
    assert s.feed("`\nx = '😊'\n") == "```\nx = '😊'\n"
    assert s.feed("```\nok 😊") == "```\nok"
    assert s.flush() == ""


def test_final_text_event_and_stored_turn_have_no_emoji(endpoint, monkeypatch):
    from service import main

    async def answered(client, model, messages, emit, approver, **kwargs):
        await emit({"type": "text", "text": "You're free after 3 😊 Enjoy it 🎉"})
        await emit({"type": "done"})
        return "You're free after 3 😊 Enjoy it 🎉"
    monkeypatch.setattr(main, "run_agent", answered)
    sid = endpoint.store.create_session()
    events = endpoint.request("am I free this afternoon", sid)
    shown = [e["text"] for e in events if e["type"] == "text"]
    assert shown == ["You're free after 3 Enjoy it"]
    stored = [t["content"] for t in endpoint.store.turns_from(sid, 0) if t["role"] == "assistant"]
    assert stored == ["You're free after 3 Enjoy it"]


def test_streamed_deltas_are_stripped_across_pieces(endpoint, monkeypatch):
    from service import main

    async def streamed(client, model, messages, emit, approver, **kwargs):
        for piece in ["Your day ", "looks light 🌤", "️ and ", "calm 👍", "🏽"]:
            await emit({"type": "delta", "text": piece})
        await emit({"type": "done"})
        return ""
    monkeypatch.setattr(main, "run_agent", streamed)
    sid = endpoint.store.create_session()
    events = endpoint.request("how is my day", sid)
    shown = "".join(e["text"] for e in events if e["type"] == "delta")
    assert shown == "Your day looks light and calm"
    assert all("_settled" not in e for e in events)
    stored = [t["content"] for t in endpoint.store.turns_from(sid, 0) if t["role"] == "assistant"]
    assert stored == ["Your day looks light and calm"]


def test_a_message_draft_keeps_the_users_emoji(endpoint, monkeypatch):
    from service import main
    drafts = []

    async def drafted(client, model, messages, emit, approver, **kwargs):
        await emit({"type": "tool_call", "id": "d1", "name": "draft_message", "args": {}})
        await emit({"type": "message_draft", "to": "Sam", "text": "Happy birthday 🎂🎉"})
        await emit({"type": "done"})
        return ""
    monkeypatch.setattr(main, "run_agent", drafted)
    sid = endpoint.store.create_session()
    events = endpoint.request("draft a text to sam: happy birthday 🎂🎉", sid)
    drafts = [copy.deepcopy(e) for e in events if e["type"] == "message_draft"]
    assert drafts and drafts[0]["text"] == "Happy birthday 🎂🎉"
