"""Settings › Brief: when it comes, the hours it plans around, what Harbor does without
asking, how it talks, and the texts it sends to the person's own phone.

Nothing shows as a value until the service has confirmed it. A row that couldn't be read
says so and offers to try again.
"""
from __future__ import annotations

import os
import re
import time
from typing import Any
from zoneinfo import ZoneInfo

from . import spec
from .model import CHECKING, Part

DAYS = (("0", "Mon"), ("1", "Tue"), ("2", "Wed"), ("3", "Thu"), ("4", "Fri"), ("5", "Sat"), ("6", "Sun"))
DEFAULT_QUIET = (22 * 60, 8 * 60)
BUILDS_A_DAY = 4                    # service/brief_pace.py BUILDS_PER_DAY

TONES = (("gentle", "Gentle"), ("warm", "Upbeat"), ("direct", "Straight to the point"))
TONE_LINES = {"gentle": "Calm and kind. Good news first.", "warm": "Warm and lively.",
              "direct": "The answer first. No small talk."}
LENGTHS = (("thorough", "Full answers"), ("short", "Short"))
LENGTH_LINES = {"thorough": "The details that matter, with examples.",
                "short": "A line or two, unless you ask for more."}

# The service's short lines (service/proactive/acting.py SHORT) in this computer's words; "" for
# one that can't happen here. A line this list doesn't know is shown as the service says it, so
# a yes never covers something the person wasn't told.
ACT_WORDS = {
    "Adds events and deadlines from your contacts' iMessages": "",
    "Also adds them from texts, group chats and verified emails":
        "Add events and deadlines from your contacts' texts, group chats and verified emails.",
    "Also adds them from the Slack chats you picked": "Add them from the Slack chats you picked.",
    "Also adds them from the WhatsApp chats you picked": "Add them from the WhatsApp chats you picked.",
    "Holds time on your Day for work due soon": "Hold time on your Day for work due soon.",
    "Reminds you to reply to emails still waiting on you":
        "Remind you to reply to emails that still wait on you.",
}
ACT_LIMITS = ("It only reads messages that come after you say yes. Each thing it does has an Undo. "
              "It never sends, replies, deletes or pays by itself.")

KINDS = (("reminders", "Reminders", "When they're due."),
         ("deadlines", "Exams and assignments", "Three hours before they're due."),
         ("events", "Meetings and events", "Shortly before they start."),
         ("urgent", "Urgent mail and texts", "A fraud check, a new sign-in, a travel change."))
PHONE = "brief_phone"
BAD_PHONE = "That phone number doesn't look right. Type it like +1 555 010 0199."
ASK_PHONE = "Type your phone number, then press Save and turn on."
TEST_QUEUED = "The test text is on its way. Check your phone in a minute."
TEST_WAITING = "The test text hasn't gone yet. Check your phone in a few minutes."
TEST_SENT = "Test text sent. Check your phone."
TEST_UNSURE = "Harbor couldn't tell if the test text went. Check your phone."
TEST_REASONS = {"Daily text limit reached": "Today's limit is reached. Try again tomorrow.",
                "Not allowed now": "Harbor isn't allowed to send texts now. Check Privacy."}
TEST_FAILED = "The test text wasn't sent. Check that your phone is on and nearby, then try again."
TEST_EVERY, TEST_TRIES = 5.0, 18


def uses_24_hours() -> bool:
    return not time.strftime("%p", time.struct_time((2026, 1, 1, 13, 0, 0, 3, 1, 0)))


def clock(minute: int, h24: bool) -> str:
    minute %= 1440
    hour, rest = divmod(minute, 60)
    if h24:
        return f"{hour:02d}:{rest:02d}"
    if rest == 0 and hour in (0, 12):
        return "Midnight" if hour == 0 else "Noon"
    return f"{hour % 12 or 12}{f':{rest:02d}' if rest else ''} {'AM' if hour < 12 else 'PM'}"


def local_zone() -> str:
    """This computer's time zone name, "" when it can't be told."""
    name = os.environ.get("TZ", "").lstrip(":")
    if not name:
        name = os.path.realpath("/etc/localtime").partition("zoneinfo/")[2]
    try:
        ZoneInfo(name)
    except (ValueError, OSError, LookupError):
        return ""
    return name


def step(minute: int, way: int, low: int, high: int, other: int) -> int | None:
    """The next half hour, skipping the window's other end; None past the range."""
    new = (minute // 30 + 1) * 30 if way > 0 else ((minute + 29) // 30 - 1) * 30
    if new % 1440 == other % 1440:
        new += way * 30
    return new if low <= new <= high else None


def suggested_times(start: int, end: int) -> list[int]:
    """The usual day's updates, to the nearest hour: where choosing times begins."""
    span = (end - start) % 1440
    return sorted({round((start + span * i / (BUILDS_A_DAY - 1)) / 60) * 60 % 1440 for i in range(BUILDS_A_DAY)})


def phone_number(text: str) -> str:
    return re.sub(r"[\s().\-]", "", text)


class BriefPart(Part):
    def __init__(self, ctx: Any, h24: bool | None = None, zone: str | None = None):
        super().__init__(ctx)
        self.h24 = uses_24_hours() if h24 is None else h24
        self.zone = local_zone() if zone is None else zone
        self.summary: dict | None = None            # {"morning": hour, "evening": hour}
        self.hours: dict | None = None
        self.acting: dict | None = None
        self.manner: dict | None = None             # {"tone", "detail"}
        self.text: dict | None = None
        self.can_text = False
        self.missed: dict[str, str] = {}            # what couldn't be read, and why
        self.text_line = ""
        self.text_bad = False
        self.phone_wanted = False                   # switched on before a number was saved
        self.phone_reset = 0
        self._quiet_before = DEFAULT_QUIET
        self._test = ""                             # the test text being followed
        self._stop_timer = None

    def load(self) -> None:
        self.problems.clear()
        for name in ("summary", "hours", "act", "manner"):
            self._read(name)
        self.read("tools", "/linux/capabilities", self._got_tools)

    def leave(self) -> None:
        self._stop_following()

    def _read(self, name: str) -> None:
        path, take = {"summary": ("/assistant/summary_schedule", self._got_summary),
                      "hours": ("/assistant/hours", self._got_hours),
                      "act": ("/assistant/proactive/act", self._got_act),
                      "manner": ("/profile", self._got_manner),
                      "text": ("/assistant/text-me", self._got_text)}[name]

        def got(data: dict) -> None:
            self.missed.pop(name, None)
            take(data)

        def failed(_status: int, says: str) -> None:
            self.missed[name] = says
        self.read(name, path, got, failed)

    def do_brief_again(self, name: str) -> None:
        self.missed.pop(name, None)
        self._read(name)
        self.changed()

    def _unread(self, name: str, title: str) -> spec.Row:
        if name in self.missed:
            return spec.Row(title, self.missed[name], tone="warn",
                            controls=(spec.Button("Try again", ("brief_again", name)),))
        return spec.Row(title, CHECKING)

    def blocks(self) -> tuple:
        text = (spec.Group("Text me", (spec.Card(self._text_rows(), key="text"),)),) if self.can_text else ()
        return (spec.Card((*self._summary_rows(), *self._update_rows()), key="brief"),
                spec.Group("Your hours", (spec.Card(self._hour_rows(), key="hours"),)),
                spec.Group("On its own", (spec.Card(self._act_rows(), key="act"),)),
                spec.Group("How Harbor talks to you", (spec.Card(self._manner_rows(), key="manner"),)),
                *text)

    # --- the two summaries a day ------------------------------------------------------------

    def _got_summary(self, data: dict) -> None:
        times = data.get("times") or {}
        self.summary = {"morning": times.get("morning", 8), "evening": times.get("evening", 20)}

    def _summary_rows(self) -> tuple:
        if self.summary is None:
            return (self._unread("summary", "Daily summary"),)
        times = self.wanted("summary", self.summary)

        def pick(name: str, slot: str, hours: range) -> spec.Dropdown:
            return spec.Dropdown(name, tuple((str(h), clock(h * 60, self.h24)) for h in hours), str(times[slot]),
                                 ("brief_summary", slot))
        return (spec.Row("Daily summary", "Every morning and evening, in the Brief and as a notification.",
                         controls=(pick("Morning summary", "morning", range(12)),
                                   pick("Evening summary", "evening", range(12, 24)))), *self.note("summary"))

    def do_brief_summary(self, slot: str, hour: str) -> None:
        times = {**self.wanted("summary", self.summary), slot: int(hour)}
        self.change("summary", times, "post", "/assistant/summary_schedule", {"times": times}, self._got_summary)

    # --- when the Brief updates -------------------------------------------------------------

    def _got_hours(self, data: dict) -> None:
        self.hours = data

    def _times(self) -> list[int]:
        return list(self.wanted("times", self.hours.get("brief_times") or []))

    def _update_rows(self) -> tuple:
        if self.hours is None:
            return (self._unread("hours", "Brief updates"),)
        times, work = self._times(), self._window("working")
        if times:
            clocks = [clock(t, self.h24) for t in times]
            early = ", ".join(clocks[:-1])
            detail = f"At {early} and {clocks[-1]}." if early else f"At {clocks[0]}."
        else:
            detail = (f"About {BUILDS_A_DAY} times a day, {clock(work[0], self.h24)} to "
                      f"{clock(work[1], self.h24)}.")
        rows = [spec.Row("Brief updates", detail, controls=(
            spec.Chips("Brief updates", (("auto", "Automatic"), ("choose", "Choose times")),
                       "choose" if times else "auto", ("brief_updates",)),), under=True)]
        if times:
            # A time between hours can be set by asking Harbor; keep it on the list.
            offered = sorted({*range(0, 1440, 60), *times})
            rows.append(spec.Row("Update times", f"Up to {self._most_times()} a day.", under=True, controls=(
                spec.Toggles("Update times", tuple((str(t), clock(t, self.h24)) for t in offered),
                             tuple(str(t) for t in times), ("brief_time",)),)))
        return (*rows, *self.note("times"))

    def _most_times(self) -> int:
        return self.hours.get("max_brief_times") or 8

    def do_brief_updates(self, how: str) -> None:
        if how == "auto":
            self._save_times([])
        elif not self._times():
            self._save_times(suggested_times(*self._window("working")))

    def do_brief_time(self, minute: str) -> None:
        times, pressed = self._times(), int(minute)
        if times == [pressed]:
            self.problems["times"] = "Keep at least one time, or choose Automatic."
        elif pressed not in times and len(times) >= self._most_times():
            self.problems["times"] = "That's the most for a day. Turn one off to add another."
        else:
            self._save_times(sorted(set(times) ^ {pressed}))
        self.changed()

    def _save_times(self, times: list[int]) -> None:
        self.change("times", times, "patch", "/assistant/hours", {"brief_times": times},
                    self._got_part("brief_times"))

    def _got_part(self, name: str):
        """Keep only what this change was about: the answer is the whole setting, and another
        change to a different part of it may be on its way."""
        def got(data: dict) -> None:
            self.hours = {**self.hours, name: data.get(name)}
        return got

    # --- working and quiet hours ------------------------------------------------------------

    def _window(self, name: str) -> tuple[int, int]:
        saved = self.hours[name]
        return tuple(self.wanted(name, (saved["start_minute"], saved["end_minute"], None))[:2])

    def _days(self) -> list[int]:
        saved = self.hours["working"]
        return self.wanted("working", (0, 0, saved.get("days") or []))[2]

    def _span(self, name: str, label: str, last_end: int) -> tuple:
        start, end = self._window(name)

        def stepper(side: str, minute: int, high: int, low: int, other: int) -> spec.Stepper:
            less, more = (step(minute, way, low, high, other) for way in (-1, 1))
            return spec.Stepper(f"{label} {side}", clock(minute, self.h24),
                                None if less is None else ("brief_window", name, side, less),
                                None if more is None else ("brief_window", name, side, more))
        return (stepper("start", start, 1410, 0, end), spec.Text("to", tone="muted"),
                stepper("end", end, last_end, 30 if name == "working" else 0, start))

    def _hour_rows(self) -> tuple:
        if self.hours is None:
            return (self._unread("hours", "Working hours"),)
        quiet = self._window("quiet")
        on = quiet[0] != quiet[1]
        rows = [spec.Row("Working hours", "When to plan your day and suggest times.",
                         controls=self._span("working", "Working hours", 1440)),
                spec.Row("Working days", under=True, controls=(
                    spec.Toggles("Working days", DAYS, tuple(str(d) for d in self._days()), ("brief_day",)),)),
                *self.note("working"),
                spec.Row("Quiet hours", "Notifications wait until morning. Reminders you set still go off." if on
                         else "Harbor may notify you at any time.",
                         controls=(spec.Switch("Quiet hours", on, ("brief_quiet",)),))]
        if on:
            rows.append(spec.Row("Quiet from", controls=self._span("quiet", "Quiet hours", 1410)))
        rows += self.note("quiet")
        rows.append(spec.Row("Offer to move events", "When one of yours is outside your working hours. "
                             "Nothing moves until you say yes.", controls=(
                                 spec.Switch("Offer to move events", self.wanted("offer_moves", self.hours.get(
                                     "offer_moves") is not False), ("brief_moves",)),)))
        return (*rows, *self.note("offer_moves"))

    def do_brief_window(self, name: str, side: str, minute: int) -> None:
        start, end = self._window(name)
        start, end = (minute, end) if side == "start" else (start, minute)
        self._save_working(start, end, self._days()) if name == "working" else self._save_quiet(start, end)

    def do_brief_day(self, day: str) -> None:
        days = sorted(set(self._days()) ^ {int(day)})
        if days:
            self._save_working(*self._window("working"), days)
        else:
            self.problems["working"] = "Keep at least one working day."
            self.changed()

    def _save_working(self, start: int, end: int, days: list[int]) -> None:
        body = {"working": {"start_minute": start, "end_minute": end, "days": days}}
        if self.zone:
            body["timezone"] = self.zone            # so today's plan uses the new hours at once
        self.change("working", (start, end, days), "patch", "/assistant/hours", body, self._got_part("working"))

    def do_brief_quiet(self, on: bool) -> None:
        if not on:
            self._quiet_before = self._window("quiet")
        self._save_quiet(*(self._quiet_before if on else (0, 0)))

    def _save_quiet(self, start: int, end: int) -> None:
        self.change("quiet", (start, end), "patch", "/assistant/hours",
                    {"quiet": {"start_minute": start, "end_minute": end}}, self._got_part("quiet"))

    def do_brief_moves(self, on: bool) -> None:
        self.change("offer_moves", on, "patch", "/assistant/hours", {"offer_moves": on},
                    self._got_part("offer_moves"))

    # --- acting without asking --------------------------------------------------------------

    def _got_act(self, data: dict) -> None:
        self.acting = data

    def _act_lines(self, name: str) -> list[str]:
        """What the service says it does, in this computer's words."""
        return [words for line in self.acting.get(name) or [] if (words := ACT_WORDS.get(line, line))]

    def _act_rows(self) -> tuple:
        title = "Let Harbor act for me"
        if self.acting is None:
            return (self._unread("act", title),)
        on, waiting = self.wanted("act", self.acting.get("enabled") is True), self._act_lines("new_short")
        if self.asking in ("brief_act", "brief_act_new"):
            only_new = self.asking == "brief_act_new"
            lines = waiting if only_new else self._act_lines("does_short")
            return (spec.Confirm("Let Harbor do this too?" if only_new else f"{title}?",
                                 "Harbor will do this without asking first:\n"
                                 + "\n".join(f"• {line}" for line in lines) + f"\n{ACT_LIMITS}",
                                 spec.Button("Turn on", ("brief_act_yes", only_new), style="primary"),
                                 spec.Button("Cancel", ("never_mind",))),)
        rows = [spec.Row(title, "On. Each thing it does shows in the Brief, with an Undo." if on
                         else "Off. Harbor does nothing without your tap.",
                         controls=(spec.Switch(title, on, ("brief_act",), amber=True),)), *self.note("act")]
        if on and "act" not in self._wanted:
            if waiting:
                rows.append(spec.Row("Harbor can do more now", f"{len(waiting)} new "
                                     f"{'thing waits' if len(waiting) == 1 else 'things wait'} for your yes.",
                                     controls=(spec.Button("See what", ("ask", "brief_act_new")),)))
            if self.acting.get("note"):
                rows.append(spec.Note("Harbor can't check who is in your contacts now. A text with a date gets "
                                      "a card to tap instead.", "warn"))
        return tuple(rows)

    def do_brief_act(self, on: bool) -> None:
        if on:
            self.do_ask("brief_act")
        else:
            self._set_act({"enabled": False})

    def do_brief_act_yes(self, only_new: bool) -> None:
        self.asking = ""
        self._set_act({"enabled": True, "only_new": True} if only_new else {"enabled": True})

    def _set_act(self, body: dict) -> None:
        # A refusal may still have changed something, so the switch is read again.
        self.change("act", body["enabled"], "put", "/assistant/proactive/act", body, self._got_act,
                    lambda _says: self._read("act"))

    # --- how it talks -----------------------------------------------------------------------

    def _got_manner(self, data: dict) -> None:
        profile = data.get("profile") or {}
        self.manner = {"tone": profile.get("tone", "gentle"), "detail": profile.get("detail", "thorough")}

    def _manner_rows(self) -> tuple:
        if self.manner is None:
            return (self._unread("manner", "Tone"),)
        now = self.wanted("manner", self.manner)
        return (spec.Row("Tone", TONE_LINES.get(now["tone"], ""), under=True,
                         controls=(spec.Chips("Tone", TONES, now["tone"], ("brief_manner", "tone")),)),
                spec.Row("Length", LENGTH_LINES.get(now["detail"], ""), under=True,
                         controls=(spec.Chips("Length", LENGTHS, now["detail"], ("brief_manner", "detail")),)),
                *self.note("manner"))

    def do_brief_manner(self, what: str, value: str) -> None:
        now = {**self.wanted("manner", self.manner), what: value}
        self.change("manner", now, "patch", "/profile", now, self._got_manner)

    # --- text me ----------------------------------------------------------------------------

    def _got_tools(self, data: dict) -> None:
        """Text me goes out through the paired phone, as any text does."""
        tool = (data.get("tools") or {}).get("send_message") or {}
        self.can_text = tool.get("available") is True
        if self.can_text:
            self._read("text")

    def _got_text(self, data: dict) -> None:
        before = self.text["handle"] if self.text else ""
        self.text = {"enabled": data.get("enabled") is True, "handle": str(data.get("handle") or ""),
                     "kinds": {k: (data.get("kinds") or {}).get(k) is True for k, _, _ in KINDS},
                     "sent": data.get("sent_today") or 0, "most": data.get("daily_cap") or 0}
        if self.text["enabled"]:
            self.phone_wanted = False
        # Never over a number that is being typed.
        if self.draft(PHONE) in ("", before):
            self._show_phone()
        self._judge_test(data.get("last_test"))

    def _show_phone(self) -> None:
        self.drafts[PHONE] = self.text["handle"]
        self.phone_reset += 1

    def _say(self, line: str, bad: bool = False) -> None:
        self.text_line, self.text_bad = line, bad

    def _text_rows(self) -> tuple:
        if self.text is None:
            return (self._unread("text", "Text me"),)
        now = self.wanted("text", self.text)
        if self.asking == "brief_test":
            return (spec.Confirm("Send a test text?", f"One text goes to {now['handle']}.",
                                 spec.Button("Send", ("brief_test_send",), style="primary"),
                                 spec.Button("Cancel", ("never_mind",))),)
        on = now["enabled"] or self.phone_wanted
        rows = [spec.Row("Text me", f"Texts go to {now['handle']}." if now["enabled"]
                         else "Get a text on your own phone for what you choose.",
                         controls=(spec.Switch("Text me", on, ("brief_text",)),))]
        if on or now["handle"]:
            rows.append(spec.Row("Your phone number", "Texts only ever go to this number.", controls=(
                spec.Field(PHONE, "Your phone number", "+1 555 010 0199", submit=("brief_phone_save",),
                           reset=self.phone_reset),
                spec.Button("Save and turn on" if self.phone_wanted else "Save", ("brief_phone_save",)))))
        line = self.problems.get("text") or self.text_line
        if line:
            rows.append(spec.Note(line, "bad" if self.text_bad or "text" in self.problems else "muted"))
        if now["enabled"]:
            for kind, title, detail in KINDS:
                switch = spec.Switch(title, now["kinds"][kind], ("brief_text_kind", kind))
                rows.append(spec.Row(title, detail, controls=(switch,)))
            full = now["most"] and now["sent"] >= now["most"]
            rows.append(spec.Row("Send a test text", f"Today's limit of {now['most']} texts is reached." if full
                                 else f"{now['sent']} of {now['most']} texts in the last day.",
                                 controls=(spec.Button("Send test", ("ask", "brief_test"), enabled=not full),)))
        return tuple(rows)

    def do_brief_text(self, on: bool) -> None:
        self._say("")
        self.problems.pop("text", None)
        now = self.wanted("text", self.text)
        if not on:
            self.phone_wanted = False
            if now["enabled"]:
                self._save_text({**now, "enabled": False})
        elif self.draft(PHONE).strip() or now["handle"]:
            self._save_phone(self.draft(PHONE).strip() or now["handle"], True)
        else:
            self.phone_wanted = True
            self._say(ASK_PHONE)
        self.changed()

    def do_brief_phone_save(self) -> None:
        now, typed = self.wanted("text", self.text), self.draft(PHONE).strip()
        if typed and (self.phone_wanted or phone_number(typed) != now["handle"]):
            self._save_phone(typed, now["enabled"] or self.phone_wanted)
        elif not typed and (self.phone_wanted or now["handle"]):
            self._say(ASK_PHONE if self.phone_wanted else "Type a phone number, or turn Text me off.")
        self.changed()

    def _save_phone(self, typed: str, on: bool) -> None:
        number = phone_number(typed)
        if not re.fullmatch(r"\+?[0-9]{7,15}", number):
            self.phone_wanted = self.phone_wanted or (on and not self.text["enabled"])
            self._say(BAD_PHONE, bad=True)
            return
        self._save_text({**self.wanted("text", self.text), "enabled": on, "handle": number}, said=True)

    def do_brief_text_kind(self, kind: str, on: bool) -> None:
        now = self.wanted("text", self.text)
        self._say("")
        self._save_text({**now, "kinds": {**now["kinds"], kind: on}})

    def _save_text(self, now: dict, said: bool = False) -> None:
        was_waiting, self.phone_wanted = self.phone_wanted, False

        def saved(data: dict) -> None:
            self._got_text(data)
            if said:
                self._show_phone()
                number = self.text["handle"]
                short = " It looks short, so check it." if len(number.lstrip("+")) < 10 else ""
                self._say(f"Saved. Texts go to {number}.{short}" if self.text["enabled"] else "Saved.")

        def failed(_says: str) -> None:
            self.phone_wanted = was_waiting
            self._read("text")
        self.change("text", now, "put", "/assistant/text-me",
                    {"enabled": now["enabled"], "handle": now["handle"], "kinds": now["kinds"]}, saved, failed)

    def do_brief_test_send(self) -> None:
        self.asking = ""
        self._say("Sending…")
        self._stop_following()
        self.changed()

        def queued(data: dict) -> None:
            self._say(TEST_QUEUED)
            self._test = str(data.get("key") or "")
            if self._test:
                self._follow(TEST_TRIES)

        def refused(says: str) -> None:
            self._say(says, bad=True)
        self.post("/assistant/text-me/test", {}, queued, refused)

    def _follow(self, tries: int) -> None:
        """The text goes within a minute; keep reading until the service says what became of it."""
        def again() -> None:
            if not tries:
                self._test = ""
                self._say(TEST_WAITING)
                self.changed()
                return
            self._read("text")
            if self._test:
                self._follow(tries - 1)
        self._stop_timer = self.ctx.after(TEST_EVERY, again)

    def _stop_following(self) -> None:
        self._test = ""
        if self._stop_timer:
            self._stop_timer()
            self._stop_timer = None
        if self.text_line == TEST_QUEUED:
            self._say("")

    def _judge_test(self, test: Any) -> None:
        if not self._test or not isinstance(test, dict) or test.get("key") != self._test:
            return
        state = test.get("state")
        if state in ("pending", "sending"):
            return
        self._stop_following()
        if state == "sent":
            self._say(TEST_SENT)
        elif state == "unknown":
            self._say(TEST_UNSURE, bad=True)
        else:
            # The service's other reasons are about the messaging app, not this phone link.
            self._say(TEST_REASONS.get(test.get("reason"), TEST_FAILED), bad=True)
