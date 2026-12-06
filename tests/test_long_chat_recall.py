"""Long-run recall: exact excerpts of this chat's older turns, matched to the request.

No model, no server, no user data: a temporary session store and the synthetic
120-exchange chat in tests/long_chat_session.py. The fold runs with a
summarizer that always fails, so nothing here depends on a model's summary.
"""
import asyncio

import pytest

from service.agent import loop
from service.memory import context
from service.memory.store import SessionStore
from tests import long_chat_session as session

ASK_BUDGET = 16384 - 11500   # main._history_budget for a 16k Ask window


@pytest.fixture
def chat(tmp_path, monkeypatch):
    store = SessionStore(tmp_path / "sessions.db")
    monkeypatch.setattr(context, "store", store)
    monkeypatch.setattr(context, "_fold_failures", {})
    monkeypatch.setattr(context, "_fallback_logged", set())
    sid = store.create_session()
    yield store, sid
    store._db.close()


class Failing:
    async def chat(self, *args, **kwargs):
        raise RuntimeError("no summarizer")


def play(store, sid, exchanges):
    async def go():
        for user, assistant, *_ in exchanges:
            store.add_turn(sid, "user", user)
            store.add_turn(sid, "assistant", assistant)
            await context.maybe_summarize(Failing(), sid, "synthetic")
    asyncio.run(go())


def text(messages):
    return "\n".join(str(m.get("content") or "") for m in messages)


def excerpts(messages):
    return next((m["content"] for m in messages if context.is_excerpts(m)), "")


@pytest.fixture
def long_chat(chat):
    store, sid = chat
    play(store, sid, session.exchanges())
    return store, sid


def test_every_planted_fact_is_reachable_after_120_exchanges(long_chat):
    store, sid = long_chat
    found = []
    for _, _, fact, _, question in session.FACTS:
        messages = context.build_messages(sid, max_tokens=ASK_BUDGET, query=question)
        assert sum(context.estimate_tokens(m["content"]) for m in messages) <= ASK_BUDGET
        found.append(fact in text(messages))
    assert all(found), [f[2] for f, ok in zip(session.FACTS, found) if not ok]


def test_without_the_request_the_oldest_facts_are_out_of_reach(long_chat):
    # The baseline the excerpts fix: summary + digest + window alone.
    store, sid = long_chat
    messages = context.build_messages(sid, max_tokens=ASK_BUDGET)
    assert not any(context.is_excerpts(m) for m in messages)
    assert sum(fact in text(messages) for _, _, fact, _, _ in session.FACTS[:10]) <= 2


def test_an_excerpt_quotes_the_matching_sentence_from_the_middle_of_a_long_reply(long_chat):
    store, sid = long_chat
    block = excerpts(context.build_messages(
        sid, max_tokens=ASK_BUDGET, query="Which book did the book club pick?"))
    assert block.startswith(context.EXCERPT_HEADER + "\n")
    assert "The Salt Orchard" in block
    assert "If you want, I can also set a reminder" not in block   # the boilerplate is cut
    assert len(block) <= context._EXCERPT_MAX_CHARS


@pytest.mark.parametrize("request_text", session.UNRELATED[2:6] + ["ok", "", "  ", "15 or 84?"])
def test_unrelated_requests_carry_no_excerpts(long_chat, request_text):
    store, sid = long_chat
    messages = context.build_messages(sid, max_tokens=ASK_BUDGET, query=request_text)
    assert not any(context.is_excerpts(m) for m in messages)


def test_a_word_in_every_reply_is_not_evidence(long_chat):
    # "reminder" and "calendar" are in the boilerplate of most replies.
    store, sid = long_chat
    assert context.recall_excerpts(sid, "reminder calendar", 230) == []


def test_the_newest_turns_are_never_excerpted(chat):
    store, sid = chat
    play(store, sid, [("My locker code is 4817.", "Noted, 4817."),
                      ("Thanks.", "Any time."), ("And the gym?", "Open till 10.")])
    messages = context.build_messages(sid, max_tokens=ASK_BUDGET, query="What's my locker code?")
    assert not any(context.is_excerpts(m) for m in messages)


def test_a_correction_reads_as_newer(chat):
    store, sid = chat
    filler = [("Tell me something about tea.", "Green tea likes cooler water. " * 20)] * 6
    play(store, sid, [("My locker code is 4817.", "Noted, your locker code is 4817.")] + filler
         + [("Actually my locker code changed to 5120.", "Updated: your locker code is now 5120.")]
         + filler)
    lines = context.recall_excerpts(sid, "What's my locker code?", store.turn_count(sid) - 6)
    assert len(lines) == 2
    assert "4817" in lines[0] and "5120" in lines[1]
    assert lines[0].startswith("- (14 exchanges ago)") and lines[1].startswith("- (7 exchanges ago)")


def test_a_correction_is_kept_when_long_excerpts_do_not_all_fit(chat):
    # Long run-on turns (dictated): three matching lines do not all fit, so the
    # oldest one gives way, never the newest.
    store, sid = chat
    ramble = " and then we talked about the drive over and the weather and the playlist for a long while" * 3
    filler = [("Tell me something about tea.", "Green tea likes cooler water.")] * 8
    play(store, sid, [("So my gym locker code is 4817" + ramble, "Got it, your gym locker code is 4817" + ramble)]
         + filler
         + [("Is my gym locker code still 4817" + ramble, "Yes, your gym locker code is still 4817" + ramble)]
         + filler
         + [("Update, they reset my gym locker code to 5528" + ramble,
             "Noted, your gym locker code is now 5528" + ramble)]
         + filler)
    lines = context.recall_excerpts(sid, "What's my gym locker code?", store.turn_count(sid) - 6)
    assert 1 <= len(lines) < 3
    assert "5528" in lines[-1] and lines[-1].startswith("- (9 exchanges ago)")
    assert len(context.excerpts_content(lines)) <= context._EXCERPT_MAX_CHARS
    block = excerpts(context.build_messages(sid, max_tokens=ASK_BUDGET, query="What's my gym locker code?"))
    assert "5528" in block


def test_forgotten_turns_are_not_excerpted_and_a_failed_check_shows_none(long_chat, monkeypatch):
    store, sid = long_chat
    from service.memory import queue
    monkeypatch.setattr(queue.MemoryQueue, "visible", lambda self, item, facts, view: "4817" not in item["text"])
    assert "4817" not in text(context.build_messages(
        sid, max_tokens=ASK_BUDGET, query="What was my gym locker code again?"))

    def broken(*args, **kwargs):
        raise RuntimeError("suppression store unreadable")
    monkeypatch.setattr(queue, "suppression_view", broken)
    assert context.recall_excerpts(sid, "What was my gym locker code again?", 200) == []


def test_excerpts_work_without_the_full_text_index(long_chat):
    store, sid = long_chat
    store._db.execute("DROP TRIGGER IF EXISTS memory_turn_insert")
    store._db.execute("DROP TABLE memory_turn_fts")
    lines = context.recall_excerpts(sid, "What's the pool gate code?", 200)
    assert len(lines) == 1 and "5521#" in lines[0]


def test_the_excerpt_survives_the_ask_step_fit_after_a_tool_result(long_chat):
    store, sid = long_chat
    history = context.build_messages(sid, max_tokens=ASK_BUDGET, query="What's my shoe size?")
    msgs = [{"role": "system", "content": "S" * 4000}, *history,
            {"role": "user", "content": "What's my shoe size?"},
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "c1", "function": {"name": "get_upcoming", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "c1", "content": "R" * 6000}]
    fitted, _, _ = loop._fit_window(msgs, [], 1000, "test-model", None,
                                    protected_prefix_count=1, context_window=6000)
    assert len(fitted) < len(msgs) or sum(len(str(m.get("content") or "")) for m in fitted) \
        < sum(len(str(m.get("content") or "")) for m in msgs)   # the fit did cut
    assert "10.5" in excerpts(fitted)


def test_a_title_does_not_end_the_sentence():
    line = context.digest_line("assistant", "Your appointment is with Dr. Okafor at Bayview Dental. "
                                            "Bring your card. " + "More text here. " * 20)
    assert "Dr. Okafor at Bayview Dental." in line


def test_an_age_counts_user_turns_so_a_missing_reply_does_not_shift_it(chat):
    store, sid = chat
    store.add_turn(sid, "user", "The pool gate code is 5521#.")
    store.add_turn(sid, "user", "Hello?")              # its reply was never stored
    for _ in range(5):
        store.add_turn(sid, "user", "Tell me about tea.")
        store.add_turn(sid, "assistant", "Green tea likes cooler water.")
    lines = context.recall_excerpts(sid, "What's the pool gate code?", store.turn_count(sid) - 6)
    assert len(lines) == 1 and lines[0].startswith("- (7 exchanges ago)")


def test_a_recall_error_never_breaks_building_the_history(long_chat, monkeypatch):
    store, sid = long_chat

    def broken(*args, **kwargs):
        raise RuntimeError("stemmer exploded")
    monkeypatch.setattr(context, "_stem_keys_of", broken)
    messages = context.build_messages(sid, max_tokens=ASK_BUDGET, query="What's the pool gate code?")
    assert messages and not any(context.is_excerpts(m) for m in messages)


def test_no_excerpts_on_top_of_a_newest_turn_that_fills_the_budget(chat):
    store, sid = chat
    play(store, sid, [("The pool gate code is 5521#.", "Noted.")]
         + [("Tell me about tea.", "Green tea likes cooler water.")] * 4
         + [("Summarize this.", "word " * 4000)])
    messages = context.build_messages(sid, max_tokens=500, query="What's the pool gate code?")
    assert not any(context.is_excerpts(m) for m in messages)
