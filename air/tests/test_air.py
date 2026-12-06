"""End-to-end exercise of the Air node without any of the Air's hardware.

Runs against a stub model server, so it verifies the parts that are actually
easy to get wrong — wire-format parsing, dedupe, cursor monotonicity, rollover,
reminder dedupe, ack semantics, and the sleep-aware scheduler — on any machine.

    HARBORAIR_HOME=/tmp/harborair-test python3 tests/test_air.py
"""

from __future__ import annotations

import asyncio
import os
import shutil
import sys
import tempfile
import time
from datetime import datetime, timedelta

# Scratch state dir before importing the package (config reads it at import).
SCRATCH = tempfile.mkdtemp(prefix="harborair-test-")
os.environ["HARBORAIR_HOME"] = SCRATCH
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from harborair import config, jobs, model, readers, scheduler, store  # noqa: E402

PASS, FAIL = 0, 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ok   {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name} {detail}")


# --------------------------------------------------------------------------

def test_email_parsing() -> None:
    print("\nemail header parsing")
    # Scientific notation is what AppleScript actually emits.
    text = (
        "1.783977044E+9 | Gmail | Sarah Chen | Invoice #4021 is due Friday\n"
        "1783970000.0 | Gmail | Canvas | Assignment posted: PS4 | part two\n"
        "garbage line without pipes\n"
        # An empty account: AppleScript concatenates " | " + "" + " | ", which
        # really does emit two spaces between the pipes.
        "1783960000 |  | No Account Person | Hello\n"
        "\n"
    )
    items = readers.parse_email_headers(text)
    check("parses 3 valid lines, drops garbage", len(items) == 3, f"got {len(items)}")
    check("scientific notation → epoch", abs(items[0]["ts"] - 1783977044) < 1)
    check("pipe inside subject preserved",
          items[1]["payload"].endswith("PS4 | part two"), items[1]["payload"])
    check("blank account renders cleanly",
          items[2]["payload"] == "From No Account Person: Hello", items[2]["payload"])

    bad = readers.parse_email_headers("999 | a | b | c\n99999999999 | a | b | c")
    check("rejects out-of-range timestamps", bad == [], str(bad))

    # Both spacings must land in the same fields.
    tight = readers.parse_email_headers("1783960000|Gmail|Sender|Subject here")
    check("tolerates no spaces around separators",
          len(tight) == 1 and tight[0]["payload"] == "From Sender [Gmail]: Subject here",
          str(tight))


def test_message_parsing() -> None:
    print("\nmessage line parsing")
    text = (
        "1783977044 | Group \"Climbing\" | Me: on my way\n"
        "1783977000 | +15551234567 | +15551234567: can you send the | thing\n"
    )
    items = readers.parse_message_lines(text)
    check("parses both lines", len(items) == 2, f"got {len(items)}")
    check("pipe inside body preserved",
          items[1]["payload"].endswith("send the | thing"), items[1]["payload"])
    check("context bracketed", items[0]["payload"].startswith("[Group \"Climbing\"]"))

    # Only "\n" separates records. A carriage return or a Unicode line break
    # inside a body must not cut the rest of it off.
    for sep in ("\r", "\u2028", "\u2029", "\x85", "\x0b", "\x0c", "\x1c"):
        got = readers.parse_message_lines(f"1783977044 | Ann | Ann: Pick up at 5{sep}gate B\n")
        check(f"message with {sep!r} stays whole",
              [i["payload"] for i in got] == ["[Ann] Ann: Pick up at 5 gate B"], str(got))
    crlf = readers.parse_message_lines(
        "1783977044 | Ann | Ann: first\r\n1783977000 | Bo | Bo: second\r\n")
    check("CRLF records still split",
          [i["payload"] for i in crlf] == ["[Ann] Ann: first", "[Bo] Bo: second"], str(crlf))
    subj = readers.parse_email_headers(
        "1783960000 | Work | Sam Lee | Rent for\u2028flat 2\n1783950000 | Work | Bo | Hi\n")
    check("subject with a Unicode line break stays whole",
          [i["payload"] for i in subj]
          == ["From Sam Lee [Work]: Rent for flat 2", "From Bo [Work]: Hi"], str(subj))


def test_dedupe_and_cursor() -> None:
    print("\nitem dedupe + cursor monotonicity")
    store.init()
    now = time.time()
    batch = [
        {"ts": now - 100, "dedupe_key": "a", "payload": "one"},
        {"ts": now - 50, "dedupe_key": "b", "payload": "two"},
    ]
    check("first push inserts 2", store.add_items("email", batch) == 2)
    check("re-push inserts 0 (the 24h overlap case)",
          store.add_items("email", batch) == 0)

    store.set_cursor("email", now)
    store.set_cursor("email", now - 5000)
    check("cursor never rewinds", store.get_cursor("email") == now,
          str(store.get_cursor("email")))


def _capped_reader_pass(air_periodic, world: list[float], cap: int, tag: str) -> dict:
    """One pass of a reader shaped like the Swift ones: newest first, at most
    `cap` rows, from max(scan_from, 7-day floor) up to scan_to when one is
    given, reporting where the cap cut it short."""
    cur = asyncio.run(air_periodic.get_cursors())["messages"]
    cutoff = max(cur["scan_from"], time.time() - 7 * 86400)
    scan_to = cur.get("scan_to")
    window = sorted((t for t in world if t >= cutoff and (scan_to is None or t <= scan_to)),
                    reverse=True)
    taken = window[:cap]
    diag: dict = {"available": True, "count": len(taken), "scanned_from": cutoff}
    if scan_to is not None:
        diag["scanned_to"] = scan_to
    if len(window) > cap:
        diag["truncated"] = True
        diag["cut_at"] = taken[-1]
    text = "".join(f"{t} | {tag} | Ann: note {int(t)}\n" for t in taken)
    air_periodic._ingest("messages", readers.parse_message_lines, text,
                         {"lines": text, "diagnostics": diag})
    return cur


def _stored(tag: str) -> int:
    return sum(1 for r in store.pending_items("messages", 100000) if f"[{tag}]" in r["payload"])


def test_capped_push_is_read_to_the_end() -> None:
    print("\nreader cursor: a push the reader's cap cut short is read to the end")
    import air_periodic

    now = time.time()
    start = max(store.get_cursor("messages"), now - 4 * 86400)
    store.set_cursor("messages", start)
    # A long weekend: 520 rows since the cursor, more than one capped pass holds.
    step = (now - 60 - start) / 520
    world = [start + step * (i + 1) for i in range(520)]
    seen = [_capped_reader_pass(air_periodic, world, 400, "Cap") for _ in range(4)]
    check("every row past the cursor is stored", _stored("Cap") == 520, str(_stored("Cap")))
    check("the second pass reads below the cut, not the newest rows again",
          seen[1].get("scan_to") is not None and seen[1]["scan_to"] < max(world), str(seen[1]))
    check("the cursor ends on the newest row", store.get_cursor("messages") == max(world))
    check("once read to the end, passes scan from the overlap again",
          "scan_to" not in seen[-1] and seen[-1]["scan_from"] == max(world) - 24 * 3600,
          str(seen[-1]))

    # A busy day where the cap only drops rows below the cursor, which an
    # earlier pass already read: no extra paging.
    more = [max(world) + 1 + i for i in range(5)]
    _capped_reader_pass(air_periodic, world + more, 50, "Cap")
    after = asyncio.run(air_periodic.get_cursors())["messages"]
    check("a cut inside already-read overlap starts no paging", "scan_to" not in after, str(after))
    check("the new rows are stored", _stored("Cap") == 525, str(_stored("Cap")))

    # The cut goes back to the reader as scan_to, so a wild one is dropped.
    air_periodic._ingest("messages", readers.parse_message_lines, "", {"diagnostics": {
        "available": True, "truncated": True, "cut_at": 1e300, "scanned_from": 0}})
    after = asyncio.run(air_periodic.get_cursors())["messages"]
    check("a cut time outside 2001-2100 starts no paging", "scan_to" not in after, str(after))

    for name in ("MailReader.swift", "MessagesReader.swift"):
        src = _swift_source(name)
        check(f"{name} reads below scan_to and reports where its cap cut it",
              '?["scan_to"] as? Double' in src and 'diagnostics["scanned_to"]' in src
              and 'diagnostics["cut_at"]' in src, name)
    mail = _swift_source("MailReader.swift")
    check("the mail walk passes over messages above scan_to without counting them",
          "if not (scanToSecs > 0 and epochSecs > scanToSecs) then" in mail
          and "set lim to" not in mail)
    check("the messages read stops at scan_to",
          'upperBound = "AND m.date <= ' in _swift_source("MessagesReader.swift"))
    # The run tests below expect an empty messages queue.
    store.mark_summarized([int(r["id"]) for r in store.pending_items("messages", 100000)
                           if "[Cap]" in r["payload"]])


def test_todo_parsing() -> None:
    print("\nmodel response parsing")
    tomorrow = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d")
    resp = f"""SUMMARY:
Sarah sent an invoice due Friday. Canvas posted a new assignment.
Nothing else needed attention.

TODO: Pay invoice #4021 | {tomorrow}T14:00:00
TODO: Submit PS4 | none
TODO: Call the dentist
TODO:    | 2026-01-01T00:00:00
"""
    summary, todos = jobs.parse_response(resp)
    check("summary text extracted", summary.startswith("Sarah sent an invoice"), summary[:60])
    check("TODO lines stripped from summary", "TODO:" not in summary)
    check("3 valid todos (blank title dropped)", len(todos) == 3, str(todos))
    check("ISO datetime parsed", todos[0][1] is not None and todos[0][1] > time.time())
    check("'none' → no due date", todos[1][1] is None)
    check("missing separator keeps the todo", todos[2][0] == "Call the dentist")

    # A past date must not become a live alarm.
    _, past = jobs.parse_response("TODO: Old thing | 2024-01-01T09:00:00")
    check("past due date rejected", past[0][1] is None, str(past))

    # Date-only gets a 9am default rather than a midnight alarm.
    _, dateonly = jobs.parse_response(f"TODO: Thing | {tomorrow}")
    ts = dateonly[0][1]
    check("date-only defaults to 09:00",
          ts is not None and datetime.fromtimestamp(ts).hour == 9,
          str(datetime.fromtimestamp(ts)) if ts else "None")

    # No format at all — must still yield a usable summary, not nothing.
    s2, t2 = jobs.parse_response("Just some prose with no headers at all.")
    check("unformatted response still yields summary", s2.startswith("Just some prose"))
    check("unformatted response yields no todos", t2 == [])

    # A model that writes a placeholder instead of leaving TODO lines out must
    # not get a Reminder titled "none".
    placeholders = [
        "none", "None | none", "N/A", "No action items.", "none.", "(none)",
        "<none>", "**None**", "n/a | none", "NA", "null", "Nothing", "-",
        "No TODOs", "No to-dos", "No action needed", "None needed",
        "No action required", "nothing to do", "Not applicable",
    ]
    for body in placeholders:
        _, got = jobs.parse_response(f"SUMMARY:\nQuiet day.\nTODO: {body}")
        check(f"placeholder {body!r} makes no todo", got == [], str(got))
    # Real titles that merely start like a placeholder still parse as before.
    kept = {
        "Nonetheless call Sam | none": "Nonetheless call Sam",
        "None of the invoices are paid, chase Ann | none":
            "None of the invoices are paid, chase Ann",
        "No-show fee: call the clinic": "No-show fee: call the clinic",
        "Note the new address": "Note the new address",
        "Call Nona | none": "Call Nona",
        "N/A form: submit to registrar": "N/A form: submit to registrar",
        "Nothing Bundt cakes pickup": "Nothing Bundt cakes pickup",
        "Reply to Sam: no action needed?": "Reply to Sam: no action needed?",
        "Null pointer bug: file a ticket": "Null pointer bug: file a ticket",
        "Call the dentist": "Call the dentist",
        "Submit PS4 | none": "Submit PS4",
        "No action on lease until Sam replies": "No action on lease until Sam replies",
        "Nobody signed: get signatures": "Nobody signed: get signatures",
        "Nana's birthday: buy card": "Nana's birthday: buy card",
        "No parking Friday: move the car | none": "No parking Friday: move the car",
        "Nothing to declare form | none": "Nothing to declare form",
        "Pay rent | 2030-01-01": "Pay rent",
        "Book flights to NA conference": "Book flights to NA conference",
        "Say no to the offer": "Say no to the offer",
        "**Pay invoice #4021**": "Pay invoice #4021",
    }
    for body, title in kept.items():
        _, got = jobs.parse_response(f"SUMMARY:\nQuiet day.\nTODO: {body}")
        check(f"real title {body!r} kept",
              [t for t, _ in got] == [title], str(got))

    # Markdown around a TODO header (a list marker, bold, italic or code
    # marks) still makes the to-do, and leaves no raw TODO text in the summary.
    marked = [
        "**TODO:** Pay invoice 4021 | none", "- TODO: Pay invoice 4021 | none",
        "1. TODO: Pay invoice 4021 | none", "**TODO**: Pay invoice 4021 | none",
        "**TODO: Pay invoice 4021 | none**", "* TODO: Pay invoice 4021 | none",
        "2) TODO: Pay invoice 4021 | none", "- **TODO:** Pay invoice 4021 | none",
        "*TODO:* Pay invoice 4021 | none", "`TODO:` Pay invoice 4021 | none",
        "+ todo: Pay invoice 4021 | none", "__TODO:__ Pay invoice 4021 | none",
    ]
    for line in marked:
        got = jobs.parse_response(f"SUMMARY:\nQuiet day.\n{line}")
        check(f"marked-up TODO {line!r} parsed",
              got == ("Quiet day.", [("Pay invoice 4021", None)]), str(got))
    for line in ("**TODO:** none", "**TODO:**"):
        got = jobs.parse_response(f"SUMMARY:\nQuiet day.\n{line}")
        check(f"empty marked-up TODO {line!r} makes nothing", got == ("Quiet day.", []), str(got))
    # Lines the plain rules already handled keep their result.
    for line, title in {"TODO: Pay invoice 4021 | none": "Pay invoice 4021",
                        "  TODO : Pay invoice 4021 | none": "Pay invoice 4021",
                        "todo: Pay invoice 4021": "Pay invoice 4021",
                        "Todo: **Pay rent** | none": "Pay rent"}.items():
        got = jobs.parse_response(f"SUMMARY:\nQuiet day.\n{line}")
        check(f"plain TODO {line!r} unchanged",
              got[0] == "Quiet day." and [t for t, _ in got[1]] == [title], str(got))
    prose = [
        "Sarah's TODO: send slides", "TODO list is long", "TODOS: Pay rent",
        "- Pay invoice 4021 | none", "1. Pay rent", "**Note:** Pay rent", "- To do: Pay rent",
        "## TODO: Pay rent", "12345. TODO: Pay rent", "-TODO: Pay rent", "> TODO: Pay rent",
        "- [ ] TODO: Pay rent", "- TODO:",
    ]
    for line in prose:
        got = jobs.parse_response(f"SUMMARY:\nQuiet day.\n{line}")
        check(f"prose {line!r} stays prose", got == (f"Quiet day.\n{line}", []), str(got))
    # A marked-up SUMMARY header gives clean prose; marks inside the prose stay.
    headers = {
        "**SUMMARY:** Busy day.": "Busy day.", "**SUMMARY: Busy day.**": "Busy day.",
        "*Summary:* Busy day.": "Busy day.", "__Summary__: Busy day.": "Busy day.",
        "SUMMARY: Busy day.": "Busy day.", "- Summary: Busy day.": "- Summary: Busy day.",
        "Summary of the week: busy": "Summary of the week: busy",
        "1. SUMMARY: Busy day.": "1. SUMMARY: Busy day.",
        "SUMMARY: Paid `rent`": "Paid `rent`", "SUMMARY: **Rent** paid": "**Rent** paid",
    }
    for line, want in headers.items():
        got = jobs.parse_response(f"{line}\nTODO: Call Sam | none")
        check(f"summary header {line!r}", got == (want, [("Call Sam", None)]), str(got))
    got = jobs.parse_response("**SUMMARY:** Busy day.\n\n**TODO:** Pay invoice 4021 | none\n")
    check("bold headers give a clean summary and the to-do",
          got == ("Busy day.", [("Pay invoice 4021", None)]), str(got))


def test_reminder_dedupe() -> None:
    print("\nreminder dedupe ledger")
    # Anchor at local noon so the one-hour variant remains on the same calendar
    # day even when CI happens to run near midnight in its configured timezone.
    due = (datetime.now() + timedelta(days=1)).replace(
        hour=12, minute=0, second=0, microsecond=0,
    ).timestamp()
    check("first enqueue succeeds", store.enqueue_reminder("Pay invoice #4021", due))
    check("exact repeat suppressed", not store.enqueue_reminder("Pay invoice #4021", due))
    check("case/space variant suppressed",
          not store.enqueue_reminder("  pay   INVOICE #4021 ", due))
    check("same day, different time suppressed",
          not store.enqueue_reminder("Pay invoice #4021", due + 3600))
    check("different day allowed",
          store.enqueue_reminder("Pay invoice #4021", due + 86400 * 2))

    pending = store.pending_reminders()
    check("2 pending", len(pending) == 2, str(len(pending)))
    store.ack_reminders([pending[0]["id"]])
    check("ack removes from pending", len(store.pending_reminders()) == 1)
    check("acked reminder still blocks a duplicate",
          not store.enqueue_reminder("Pay invoice #4021", due))

    # An undated to-do has no due day to bucket by. The same ask within a couple
    # of days is one reminder; a weekly ask is a new reminder every week.
    check("undated to-do queued", store.enqueue_reminder("Call the dentist", None))
    check("undated repeat the same day suppressed",
          not store.enqueue_reminder("  call the DENTIST ", None))
    store.ack_reminders([r["id"] for r in store.pending_reminders()
                         if r["title"] == "Call the dentist"])
    real_time = time.time
    try:
        time.time = lambda: real_time() + 2 * 86400
        check("undated repeat two days on still suppressed",
              not store.enqueue_reminder("Call the dentist", None))
        time.time = lambda: real_time() + 100 * 86400
        check("undated repeat months later queued again",
              store.enqueue_reminder("Call the dentist", None))
        check("and suppressed again the same day",
              not store.enqueue_reminder("Call the Dentist", None))
    finally:
        time.time = real_time
    store.ack_reminders([r["id"] for r in store.pending_reminders()
                         if r["title"] == "Call the dentist"])

    # A weekly ask arrives a little early or late from week to week; the next
    # week's must still be queued, not taken for a repeat of this week's.
    check("weekly undated to-do queued",
          store.enqueue_reminder("Submit timesheet", None))
    try:
        time.time = lambda: real_time() + 7 * 86400 - 3 * 3600
        check("next week's ask, three hours early, queued",
              store.enqueue_reminder("Submit timesheet", None))
    finally:
        time.time = real_time
    store.ack_reminders([r["id"] for r in store.pending_reminders()
                         if r["title"] == "Submit timesheet"])
    check("a dated to-do with the same words keeps its own ledger",
          store.enqueue_reminder("Call the dentist", due))


def test_scheduler_slots() -> None:
    print("\nscheduler slot logic (sleep-aware)")
    cfg = dict(config.DEFAULTS)          # run_hours 5,8,11,14,17,20,23
    day = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)

    at = lambda h, m=0: (day + timedelta(hours=h, minutes=m)).timestamp()  # noqa: E731
    slot_of = lambda ts: datetime.fromtimestamp(                            # noqa: E731
        scheduler.most_recent_slot(cfg, ts)).hour

    check("12:30 → 11:00 slot", slot_of(at(12, 30)) == 11)
    check("05:00 exactly → 05:00 slot", slot_of(at(5)) == 5)
    check("04:59 (dark window) → yesterday 23:00", slot_of(at(4, 59)) == 23)
    check("06:40 after dark night → 05:00 slot (catch-up)", slot_of(at(6, 40)) == 5)

    # Yesterday's last slot comes from the calendar, not "today minus 24h":
    # on the 25-hour fall-back day that landed on 00:00 and fired an extra run.
    old_tz = os.environ.get("TZ")
    os.environ["TZ"] = "America/Los_Angeles"
    time.tzset()
    try:
        for now, want in ((datetime(2025, 11, 2, 0, 30), datetime(2025, 11, 1, 23)),
                          (datetime(2025, 3, 9, 0, 30), datetime(2025, 3, 8, 23))):
            got = datetime.fromtimestamp(scheduler.most_recent_slot(cfg, now.timestamp()))
            check(f"{now:%Y-%m-%d %H:%M} across a DST change → {want:%Y-%m-%d %H:%M}",
                  got == want, str(got))
    finally:
        if old_tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = old_tz
        time.tzset()

    nxt = datetime.fromtimestamp(jobs.next_run_ts(cfg, at(12, 30))).hour
    check("next run after 12:30 is 14:00", nxt == 14)
    nxt2 = datetime.fromtimestamp(jobs.next_run_ts(cfg, at(23, 30)))
    check("next run after 23:30 is tomorrow 05:00",
          nxt2.hour == 5 and nxt2.day != day.day, str(nxt2))


def test_run_rollover_and_summarize() -> None:
    print("\nrun: rollover, then summarize (stubbed model)")
    cfg = dict(config.DEFAULTS)
    cfg["min_items_to_summarize"] = 3

    tomorrow = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d")
    calls: list[tuple[str, str]] = []

    async def fake_complete(_cfg, system, user):
        calls.append((system, user))
        return (f"SUMMARY:\nTwo things happened.\n\n"
                f"TODO: Reply to Sarah | {tomorrow}T09:00:00\n")

    real = model.complete
    model.complete = fake_complete
    jobs.model.complete = fake_complete
    try:
        now = time.time()
        store.add_items("messages", [
            {"ts": now - 600, "dedupe_key": "m1", "payload": "[Alice] hi"},
        ])
        res = asyncio.run(jobs.run_source(cfg, "messages"))
        check("1 item under threshold → rolled over", res["status"] == "rolled_over", str(res))
        check("no model call made for a rolled-over window", len(calls) == 0)

        store.add_items("messages", [
            {"ts": now - 500, "dedupe_key": "m2", "payload": "[Alice] you around?"},
            {"ts": now - 400, "dedupe_key": "m3", "payload": "[Bob] sending the file"},
        ])
        res = asyncio.run(jobs.run_source(cfg, "messages"))
        check("3 items → summarized", res["status"] == "summarized", str(res))
        check("all 3 items in one call", res["items"] == 3, str(res))
        check("exactly one model call", len(calls) == 1, str(len(calls)))
        check("reminder queued", res["reminders_queued"] == 1, str(res))

        system, user = calls[0]
        check("current date injected into system prompt",
              datetime.now().strftime("%Y-%m-%d") in system)
        check("all item payloads in one user message",
              all(p in user for p in ("hi", "you around?", "sending the file")))

        res2 = asyncio.run(jobs.run_source(cfg, "messages"))
        check("nothing pending after summarize", res2["status"] == "empty", str(res2))

        sums = store.summaries_since(0)
        check("summary stored", len(sums) == 1 and "Two things" in sums[0]["text"])
        check("summary starts unacked", sums[0]["acked"] == 0)
        store.ack_summaries(time.time())
        check("ack marks it", store.summaries_since(0) == [])
        check("acked summary still retrievable with include_acked",
              len(store.summaries_since(0, include_acked=True)) == 1)
    finally:
        model.complete = real
        jobs.model.complete = real


def test_model_error_keeps_items() -> None:
    print("\nrun: model failure must not lose items")
    cfg = dict(config.DEFAULTS)
    cfg["min_items_to_summarize"] = 1

    async def boom(_cfg, _s, _u):
        raise model.ModelError("connection refused")

    real = model.complete
    jobs.model.complete = boom
    try:
        now = time.time()
        store.add_items("email", [
            {"ts": now, "dedupe_key": "e-fail", "payload": "From X: important"},
        ])
        before = store.counts()["items_pending"]
        res = asyncio.run(jobs.run_source(cfg, "email"))
        check("reports model_error", res["status"] == "model_error", str(res))
        check("items still pending after failure",
              store.counts()["items_pending"] == before,
              f"{store.counts()['items_pending']} vs {before}")
        check("no summary written", not any(
            s["source"] == "email" for s in store.summaries_since(0, include_acked=True)))
    finally:
        jobs.model.complete = real


def test_stale_rollover_forced() -> None:
    print("\nrun: stale content summarizes even below threshold")
    cfg = dict(config.DEFAULTS)
    cfg["min_items_to_summarize"] = 10
    cfg["max_rollover_hours"] = 24

    async def fake(_cfg, _s, _u):
        return "SUMMARY:\nQuiet day.\n"

    real = jobs.model.complete
    jobs.model.complete = fake
    try:
        old = time.time() - 30 * 3600      # older than max_rollover_hours
        store.add_items("email", [
            {"ts": old, "dedupe_key": "e-old", "payload": "From Y: something"},
        ])
        res = asyncio.run(jobs.run_source(cfg, "email"))
        check("stale single item summarized anyway",
              res["status"] == "summarized", str(res))
    finally:
        jobs.model.complete = real


def test_backlog_drains_in_batches() -> None:
    print("\nrun: a backlog past one call's cap drains in several calls")
    cfg = dict(config.DEFAULTS)          # 60 items a call
    calls: list[str] = []

    async def fake(_cfg, _s, user):
        calls.append(user)
        return "SUMMARY:\nA busy group chat.\n"

    real = jobs.model.complete
    jobs.model.complete = fake
    try:
        now = time.time()
        store.add_items("messages", [
            {"ts": now - 7200 + i, "dedupe_key": f"backlog-{i}", "payload": f"[Group] Bo: line {i}"}
            for i in range(150)
        ])
        res = asyncio.run(jobs.run_source(cfg, "messages"))
        left = store.pending_items("messages", 1000)
        check("150 pending items all summarized in one run",
              res["status"] == "summarized" and res["items"] == 150 and not left,
              f"{res} left={len(left)}")
        check("in calls of at most 60 items, oldest first",
              [u.count("Bo: line ") for u in calls] == [60, 60, 30]
              and "Bo: line 0\n" in calls[0] and "Bo: line 149" in calls[2], str(len(calls)))

        calls.clear()
        store.add_items("messages", [
            {"ts": now - 3600 + i, "dedupe_key": f"backlog2-{i}", "payload": f"[Group] Bo: line {i}"}
            for i in range(250)
        ])
        res = asyncio.run(jobs.run_source(cfg, "messages"))
        left = store.pending_items("messages", 1000)
        check("a run makes at most three calls a source; the rest waits for the next",
              len(calls) == 3 and res["items"] == 180 and len(left) == 70,
              f"{len(calls)} {res} left={len(left)}")
        store.mark_summarized([int(r["id"]) for r in left])

        async def flaky(_cfg, _s, user):
            calls.append(user)
            if len(calls) > 1:
                raise model.ModelError("connection refused")
            return "SUMMARY:\nA busy group chat.\n"

        calls.clear()
        jobs.model.complete = flaky
        store.add_items("messages", [
            {"ts": now - 1800 + i, "dedupe_key": f"backlog3-{i}", "payload": f"[Group] Bo: line {i}"}
            for i in range(90)
        ])
        res = asyncio.run(jobs.run_source(cfg, "messages"))
        left = store.pending_items("messages", 1000)
        check("a later call's failure is reported and its items wait",
              res["status"] == "model_error" and res["items"] == 60 and len(left) == 30,
              f"{res} left={len(left)}")
        store.mark_summarized([int(r["id"]) for r in left])
    finally:
        jobs.model.complete = real


def test_bind_hosts() -> None:
    real = config.tailscale_ipv4
    try:
        config.tailscale_ipv4 = lambda: None
        check("default binds loopback only without Tailscale",
              config.bind_hosts(dict(config.DEFAULTS)) == ["127.0.0.1"])
        config.tailscale_ipv4 = lambda: "100.101.102.103"
        check("default adds the Tailscale address, never 0.0.0.0",
              config.bind_hosts(dict(config.DEFAULTS)) == ["127.0.0.1", "100.101.102.103"])
        check("an explicit bind_host is used as given",
              config.bind_hosts({**config.DEFAULTS, "bind_host": "0.0.0.0"}) == ["0.0.0.0"])
    finally:
        config.tailscale_ipv4 = real


def test_key_and_errors_stay_private() -> None:
    import inspect

    from fastapi.testclient import TestClient

    import air_periodic
    key = config.api_key()
    check("key compare accepts the key", air_periodic._const_eq(key, key))
    check("key compare refuses another key", not air_periodic._const_eq(key, key[:-1] + "x"))
    check("key compare refuses a non-ASCII key", not air_periodic._const_eq("ключ", key))
    check("the key is never printed", "api_key()}" not in inspect.getsource(air_periodic))

    @air_periodic.app.get("/__boom")
    async def boom():
        raise RuntimeError("Subject: rent for flat 4B")
    client = TestClient(air_periodic.app, raise_server_exceptions=False)
    res = client.get("/__boom")
    check("unhandled errors return no exception text",
          res.status_code == 500 and "flat 4B" not in res.text, res.text)
    check("a wrong key is refused",
          client.get("/cursors", headers={"X-Harbor-Key": "nope"}).status_code == 401)
    check("the right key is accepted",
          client.get("/cursors", headers={"X-Harbor-Key": key}).status_code == 200)


AIR_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _swift_source(name: str) -> str:
    path = os.path.join(AIR_ROOT, "Sources", "HarborAirReader", name)
    with open(path, encoding="utf-8") as f:
        return f.read()


def test_mail_reader_scans_each_account() -> None:
    print("\nmail reader scans every account's own inbox")
    src = _swift_source("MailReader.swift")
    # Mail's app-level `inbox` is each account's inbox laid end to end, so an
    # early-exit walk of it never reaches a second account.
    check("scans each account's INBOX",
          'mailbox "INBOX" of acct' in src and "every account" in src)
    fallback = src.find("if not scanned then")
    unified = src.find("messages of inbox")
    check("the unified inbox is only a fallback when no account was read",
          0 <= fallback < unified and src.count("messages of inbox") == 1
          and src.find("every account") < fallback, f"{fallback} {unified}")


def test_mail_reader_posts_unix_time() -> None:
    print("\nmail reader posts Unix time, not the script's wall clock")
    src = _swift_source("MailReader.swift")
    # AppleScript dates carry no zone: the script's numbers are local wall-clock
    # seconds. Posted as they are, every time is off by the zone's offset, and
    # a trip to another zone gives each re-read message a new dedupe key.
    check("the script's cutoff and scan_to are written on its wall clock",
          "MailReader.wallClockSeconds(unix: cutoff)" in src
          and "MailReader.wallClockSeconds(unix: $0)" in src)
    check("every row is moved to Unix time before it is posted",
          ".map { MailReader.unixRow($0) }" in src and '"headers": headers' in src)
    check("the cut is moved to Unix time too",
          "wallCut.map { MailReader.unixSeconds(wallClock: $0) }" in src)
    check("each time uses its own date's offset, not today's",
          src.count("secondsFromGMT(for: Date(timeIntervalSince1970:") == 3)


def test_messages_reader_decodes_safely() -> None:
    print("\nmessages reader reads typedstream bodies without an insecure unarchiver")
    src = _swift_source("MessagesReader.swift")
    # Most NULL-text rows carry an NSArchiver typedstream, which no keyed
    # unarchiver can read; those rows used to be dropped.
    check("falls back to the typedstream scan", "TypedStreamText.decode(data)" in src)
    check("never turns secure coding off", "requiresSecureCoding = false" not in src)
    check("never hands the blob to NSUnarchiver", "NSUnarchiver(" not in src)
    check("the keyed NSString read names its class",
          'decodeObject(of: NSString.self, forKey: "NSString")' in src)


def test_reminder_delivery_is_idempotent() -> None:
    print("\nreminder delivery survives a lost ack without a duplicate")
    # The queue re-serves every unacked row with no lease, so the reader is
    # the one that must not save the same row twice.
    store.enqueue_reminder("Return the library books", None)
    first = [r["id"] for r in store.pending_reminders()]
    check("an unacked row is served again on the next poll",
          first and first == [r["id"] for r in store.pending_reminders()], str(first))
    src = _swift_source("RemindersWriter.swift")
    check("the claim that a retry can't duplicate is gone",
          "can never produce a duplicate" not in src)
    check("a drain never overlaps another drain",
          "guard isAuthorized, !draining else" in src)
    check("rows saved but not yet acked are remembered across launches",
          "UserDefaults.standard" in src and "createdKey" in src)
    check("an id is forgotten only after its ack succeeds",
          'Config.post("reminders/ack", body: ["ids": ack]) {' in src)
    store.ack_reminders(first)


def main() -> int:
    print(f"state dir: {SCRATCH}")
    test_email_parsing()
    test_message_parsing()
    test_dedupe_and_cursor()
    test_capped_push_is_read_to_the_end()
    test_todo_parsing()
    test_reminder_dedupe()
    test_scheduler_slots()
    test_run_rollover_and_summarize()
    test_model_error_keeps_items()
    test_stale_rollover_forced()
    test_backlog_drains_in_batches()
    test_bind_hosts()
    test_key_and_errors_stay_private()
    test_mail_reader_scans_each_account()
    test_mail_reader_posts_unix_time()
    test_messages_reader_decodes_safely()
    test_reminder_delivery_is_idempotent()
    print(f"\n{PASS} passed, {FAIL} failed")
    shutil.rmtree(SCRATCH, ignore_errors=True)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
