"""How the Brief cycle serves a thread to the Emails board (service/proactive/cycle.py).

Synthetic threads only: no store, no model, no Mail.
"""
import os
import tempfile
from datetime import datetime
from zoneinfo import ZoneInfo

_scratch = tempfile.TemporaryDirectory(prefix="harbor-proactive-cycle-")
os.environ.setdefault("HARBOR_HOME", _scratch.name)
os.environ.setdefault("MOE_DIR", _scratch.name)

from service.proactive import cycle

TZ = "America/Los_Angeles"
ZONE = ZoneInfo(TZ)


def at(hour, minute=0, day=24):
    return datetime(2026, 10, day, hour, minute, tzinfo=ZONE).timestamp()


NOON = at(13)


def _item(source, text, **extra):
    base = {"id": "i", "source": source, "account": "me", "who": "Sam", "title": "t", "text": text,
            "received_ts": NOON - 2 * 86400 - 60, "replied": False, "person": True}
    return base | extra


def test_a_served_thread_with_a_deadline_carries_its_time():
    """The Emails board sorted a deadline email by when it arrived: the served
    thread said "deadline" but not when, so an email read days ago that is due
    tomorrow sat in WHENEVER. The time now goes with it as deadline_ts."""
    ed = _item("mail", "Reminder: STAT 7 Exam 1 is next Wednesday, closed-book.", received_ts=at(9, 0, 22))
    deadline = cycle.mentioned_deadline(ed, NOON, TZ)
    assert deadline is not None
    thread = {"who": "Ed", "source": "mail", "deadline": deadline, "needs_reply": False, "received_ts": at(9)}
    served = cycle._attended(thread, NOON, TZ)
    assert served["attention"] == "deadline" and served["deadline_ts"] == deadline["due_ts"]
    assert "deadline" not in served and "asked" not in served
    # A reply goes by the reply; a deadline already past is none.
    reply = cycle._attended({**thread, "needs_reply": True}, NOON, TZ)
    assert reply["attention"] == "reply" and "deadline_ts" not in reply
    passed = cycle._attended({**thread, "deadline": {**deadline, "due_ts": NOON - 60}}, NOON, TZ)
    assert passed["attention"] == "fyi" and "deadline_ts" not in passed
    assert "deadline_ts" not in cycle._attended({**thread, "deadline": None}, NOON, TZ)
