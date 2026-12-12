"""Setup's "About you": four optional questions, kept in the profile and the hours settings
(service/memory/profile.py, service/user_hours.py).

IMPORTANT:
- A read that failed shows no questions: default answers must never be saved over real ones.
- Continue always moves on. What it saves waits in the outbox and is sent again if the
  service wasn't answering. Skip puts back what was saved.
- A suggested name is only offered. It is saved when the person continues with it.
"""
from __future__ import annotations

import os
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from harbor_shell.pages.settings import spec

from .steps import Outbox

QUESTIONS = ("name", "goals", "tone", "hours")
SUMMARY = len(QUESTIONS)
NAME, GOAL = "about.name", "about.goal"
NAME_KEY = "userName"                       # Ask greets by it
NAME_LIMIT, GOAL_LIMIT = 60, 200            # service/memory/profile.py LIMITS
MOST_GOALS = 5
DAY = 24 * 60

TITLES = {"name": "What should I call you?", "goals": "What are you working toward?",
          "tone": "How should I talk to you?", "hours": "When do you work, and when should I stay quiet?"}
WHY = {"name": "Four quick questions so I can help you better. Skip any you like.",
       "goals": "Pick up to five. Your morning brief keeps one in view each day.",
       "tone": "Pick what feels right. You can change it any time.",
       "hours": "I plan your day around your working hours, and leave you be in quiet hours."}

AREAS = (("school", "School", "Doing well in school"),
         ("career", "Work and career", "Moving forward in my career"),
         ("building", "Building something", "Building something of my own"),
         ("health", "Health and fitness", "Taking care of my health"),
         ("people", "Relationships", "Showing up for the people I love"),
         ("money", "Money", "Getting my finances in order"),
         ("learning", "Learning a skill", "Learning a new skill"),
         ("organized", "Staying organized", "Staying on top of my life"),
         ("rest", "Rest and balance", "Protecting time for rest"),
         ("creative", "Creative work", "Making creative work"))
TONES = (("gentle", "Gentle"), ("warm", "Upbeat"), ("direct", "Straight to the point"))
LENGTHS = (("thorough", "Full answers"), ("short", "Short"))
MEANS = {"gentle": "Calm and kind. Good news first.", "warm": "Warm and lively, with a bit of personality.",
         "direct": "The answer first. No small talk.", "thorough": "The details that matter, with examples.",
         "short": "A line or two, unless you ask for more."}
DAYS = tuple((str(i), name) for i, name in enumerate(("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")))
NOT_NAMES = {"dr", "mr", "mrs", "ms", "mx", "miss", "prof", "sir", "rev", "admin", "administrator", "user",
             "owner", "guest", "test", "root", "linux", "ubuntu", "debian", "fedora", "arch"}


def suggested_name(full: str) -> str:
    """A first name from the account's full name, or "" when it isn't clearly one."""
    words = full.split()
    comma = next((i for i, word in enumerate(words) if word.endswith(",")), None)
    if comma is not None and comma + 1 < len(words):
        words = words[comma + 1:]               # "Rivera, Sam" is Sam
    initial = False
    for index, word in enumerate(words):
        bare = word.strip(".,")
        if bare.lower() in NOT_NAMES:
            continue
        if len(bare) < 2 or not any(c.isalpha() for c in bare):
            initial = True
            continue
        # "J. Rivera": all that is left is a surname.
        return "" if initial and index == len(words) - 1 else bare
    return ""


def account_name() -> str:
    try:
        import pwd
        return pwd.getpwuid(os.getuid()).pw_gecos.split(",")[0]
    except (ImportError, KeyError, OSError):
        return ""


def zone_name() -> str:
    """This computer's time zone, "" when it can't be told."""
    found = os.environ.get("TZ", "").lstrip(":")
    if "/" not in found or found.startswith("/"):
        found = os.path.realpath("/etc/localtime").partition("zoneinfo/")[2]
    try:
        return ZoneInfo(found).key if found else ""
    except (ValueError, OSError, KeyError):
        return ""


def uses_24_hours() -> bool:
    import locale
    try:
        shape = locale.nl_langinfo(locale.T_FMT)
    except (AttributeError, ValueError):
        return False
    return not any(mark in shape for mark in ("%r", "%I", "%l", "%p", "%P"))


def clock(minute: int, h24: bool) -> str:
    minute %= DAY
    if h24:
        return f"{minute // 60:02d}:{minute % 60:02d}"
    if minute in (0, DAY // 2):
        return "Noon" if minute else "Midnight"
    return datetime(2000, 1, 1, minute // 60, minute % 60).strftime("%I:%M ").lstrip("0").replace(":00", "") + (
        "AM" if minute < DAY // 2 else "PM")


def _same(a: str, b: str) -> bool:
    return a.casefold() == b.casefold()


class AboutYou(spec.Model):
    def __init__(self, ctx: Any):
        super().__init__(ctx)
        self.h24 = uses_24_hours()
        self.outbox: Outbox | None = None
        self.resets = 0
        self._read = 0
        self.forget()

    def forget(self) -> None:
        """As if nothing was ever read or answered: at first, and after Harbor was reset. An
        answer on its way, or a save still waiting, belongs to before and is dropped."""
        if self.outbox:
            self.outbox.drop()
        self.outbox = Outbox(self.ctx, self.changed)
        self.state = "loading"                  # loading | failed | ready
        self.at = 0                             # a question, or SUMMARY
        self.saved: dict[str, Any] = {}
        self.now: dict[str, Any] = {}           # the answers on screen; the name is a draft
        self.own_goals: list[str] = []          # typed by the person; one stays here once unpicked
        self.hours: dict[str, Any] | None = None
        self.saved_hours: dict[str, Any] | None = None
        self.hours_set = True
        self.status: dict[str, Any] = {}
        self.preview: list[str] = []
        self.resets += 1
        self._read += 1

    # --- reading ----------------------------------------------------------------------------

    def load(self) -> None:
        self.outbox.flush()
        if self.state == "ready" and self.at != SUMMARY or self.outbox.busy:
            return                              # never read over answers being given or sent
        if self.state != "ready":
            self.state = "loading"
        self._read += 1
        turn = self._read

        def got(data: dict) -> None:
            if turn == self._read and not self.outbox.busy:
                self._got_profile(data, turn)

        def failed(_says: str) -> None:
            if turn == self._read and self.state != "ready":
                self.state = "failed"
        self.get("/profile", got, failed)

    def _got_profile(self, data: dict, turn: int) -> None:
        profile = data.get("profile") if isinstance(data.get("profile"), dict) else {}
        self._take_status(data)

        def hours(found: dict | None) -> None:
            if turn == self._read:
                self._begin(profile, found)
        # Hours that can't be read aren't asked about, so saved ones are never replaced.
        self.get("/assistant/hours", hours, lambda _says: hours(None))

    def _take_status(self, data: dict) -> None:
        self.status = data.get("status") if isinstance(data.get("status"), dict) else {}
        self.preview = [line for line in data.get("preview") or [] if isinstance(line, str)]

    def _begin(self, profile: dict, hours: dict | None) -> None:
        first = self.state != "ready"
        goals = [g for g in profile.get("goals") or [] if isinstance(g, str)]
        self.saved = {"name": str(profile.get("name") or ""), "goals": goals,
                      "tone": profile.get("tone") if profile.get("tone") in dict(TONES) else "gentle",
                      "detail": profile.get("detail") if profile.get("detail") in dict(LENGTHS) else "thorough"}
        self.now = {**self.saved, "goals": list(goals)}
        if self.saved["name"]:
            self.ctx.save_setting(NAME_KEY, self.saved["name"])
        self.own_goals = [g for g in goals if not any(_same(g, goal) for _, _, goal in AREAS)]
        self.hours = self._read_hours(hours)
        self.saved_hours = self.hours and dict(self.hours)
        self.hours_set = not self.hours or hours.get("is_set") is True
        self.drafts[NAME] = self.saved["name"] or suggested_name(account_name())[:NAME_LIMIT]
        self.resets += 1
        self.state = "ready"
        if first:
            self.at = self._resume()

    @staticmethod
    def _read_hours(data: dict | None) -> dict[str, Any] | None:
        try:
            work, quiet = data["working"], data["quiet"]
            times = [int(part[key]) for part in (work, quiet) for key in ("start_minute", "end_minute")]
            days = sorted({int(day) for day in work["days"] if 0 <= int(day) <= 6})
        except (KeyError, TypeError, ValueError):
            return None
        return {"start": times[0], "end": times[1], "days": days or [0, 1, 2, 3, 4],
                "quiet_start": times[2], "quiet_end": times[3]}

    def _resume(self) -> int:
        """The first question not answered yet, or the summary."""
        if not self.saved["name"]:
            return 0
        if not self.saved["goals"]:
            return 1
        return SUMMARY if self.hours_set else 3

    # --- moving: each returns whether the step keeps the press ---------------------------------

    def go_on(self) -> bool:
        if self.state != "ready" or self.at == SUMMARY:
            self.outbox.flush()
            return False
        getattr(self, f"_save_{QUESTIONS[self.at]}")()
        return self._advance()

    def skip(self) -> bool:
        if self.state != "ready" or self.at == SUMMARY:
            return False
        self._put_back()
        return self._advance()

    def back(self) -> bool:
        if self.state != "ready" or self.at == 0:
            return False
        self.at -= 1
        if QUESTIONS[self.at] == "hours" and self.hours is None:
            self.at -= 1
        return True

    def _advance(self) -> bool:
        self.notice = ""
        self.at += 1
        if self.at < SUMMARY and QUESTIONS[self.at] == "hours" and self.hours is None:
            self.at += 1
        if self.at < SUMMARY:
            return True
        # The questions were gone through, so Harbor doesn't ask them again by itself.
        self.outbox.add("post", "/profile/complete", {}, key="complete", done=self._take_status)
        return False

    def _put_back(self) -> None:
        name = QUESTIONS[self.at]
        if name == "name":
            self.drafts[NAME] = self.saved["name"]
            self.resets += 1
        elif name == "goals":
            self.now["goals"] = list(self.saved["goals"])
            self.take(GOAL)
            self.resets += 1
        elif name == "tone":
            self.now.update(tone=self.saved["tone"], detail=self.saved["detail"])
        else:
            self.hours = dict(self.saved_hours)

    # --- saving -----------------------------------------------------------------------------

    def _save(self, **answers: Any) -> None:
        if any(self.saved[key] != value for key, value in answers.items()):
            self.saved.update(answers)
            self.outbox.add("patch", "/profile", answers, key=next(iter(answers)), done=self._take_status)

    def _save_name(self) -> None:
        name = " ".join(self.draft(NAME).split())[:NAME_LIMIT].strip()
        self.drafts[NAME] = name
        self._save(name=name)
        self.ctx.save_setting(NAME_KEY, name)

    def _save_goals(self) -> None:
        self._add_typed()
        self._save(goals=list(self.now["goals"]))

    def _save_tone(self) -> None:
        self._save(tone=self.now["tone"], detail=self.now["detail"])

    def _save_hours(self) -> None:
        if self.hours_set and self.hours == self.saved_hours:
            return
        h = self.hours
        body = {"working": {"start_minute": h["start"], "end_minute": h["end"], "days": h["days"]},
                "quiet": {"start_minute": h["quiet_start"], "end_minute": h["quiet_end"]}}
        if zone := zone_name():
            body["timezone"] = zone             # today's plan then follows the new hours at once
        self.saved_hours, self.hours_set = dict(h), True
        self.outbox.add("patch", "/assistant/hours", body, key="hours")

    @property
    def asking_one(self) -> bool:
        return self.state == "ready" and self.at < SUMMARY

    # --- what it shows ----------------------------------------------------------------------

    def heading(self) -> tuple[str, str]:
        if self.state != "ready":
            return "About you", "A few questions, all optional."
        if self.at < SUMMARY:
            return TITLES[QUESTIONS[self.at]], WHY[QUESTIONS[self.at]]
        name = self.saved["name"]
        return (f"Thank you, {name}" if name else "Thank you"), "This is what your answers change."

    def blocks(self) -> tuple:
        if self.state == "loading":
            return (spec.Spinner("One moment…"),)
        if self.state == "failed":
            return (spec.Card((spec.Row("Harbor isn't answering", "Try again, or carry on and answer these later.",
                                        controls=(spec.Button("Try again", ("about_again",)),)),)),)
        shown = self._summary() if self.at == SUMMARY else getattr(self, f"_show_{QUESTIONS[self.at]}")()
        return (*shown, *self._trouble(), spec.Text(self._where(), "footnote", "muted"))

    def _trouble(self) -> tuple:
        if self.outbox.refused:
            return (spec.Note(f"An answer wasn't saved. {self.outbox.refused}", "warn"),)
        if self.outbox.stuck:
            return (spec.Card((spec.Row("Your answers aren't saved yet", "Harbor isn't answering.", "warn", (
                spec.Button("Try again", ("about_again",)),)),)),)
        return ()

    def _where(self) -> str:
        place = "Stays on this computer."
        if self.status.get("local_only") is False:
            host = str(self.status.get("sent_to") or "").strip() or "your cloud provider"
            place = f"Sent with your questions to {host}."
        else:
            nodes = [str(n) for n in self.status.get("tailnet_nodes") or [] if n]
            if nodes:
                place = f"Stays on this computer and your own {' and '.join(nodes)}."
        return place if self.at == SUMMARY else f"Question {self.at + 1} of {SUMMARY}. {place}"

    def _show_name(self) -> tuple:
        return (spec.Field(NAME, "Your name", "Your first name or a nickname", wide=True, reset=self.resets,
                           submit=("step_next",)),)

    def _show_goals(self) -> tuple:
        goals = self.now["goals"]
        options = tuple((key, title) for key, title, _ in AREAS) + tuple((f"own:{g}", g) for g in self.own_goals)
        chosen = tuple(key for key, _ in options if any(_same(self._goal(key), g) for g in goals))
        count = len(goals)
        says = ("Pick everything that fits." if not count else f"{count} picked. Up to {MOST_GOALS}."
                if count < MOST_GOALS else "Five picked. Unpick one to choose another.")
        field = (spec.Field(GOAL, "Your own goal", "Or say it in your own words", wide=True, reset=self.resets,
                            submit=("about_add_goal",)),) if count < MOST_GOALS else ()
        return (spec.Toggles("Goals", options, chosen, ("about_goal",)), *field,
                spec.Text(says, "footnote", "muted"))

    @staticmethod
    def _goal(key: str) -> str:
        return key[4:] if key.startswith("own:") else next(goal for area, _, goal in AREAS if area == key)

    def _show_tone(self) -> tuple:
        tone, length = self.now["tone"], self.now["detail"]
        return (spec.Card((
            spec.Row("Tone", MEANS[tone], under=True,
                     controls=(spec.Chips("Tone", TONES, tone, ("about_tone",)),)),
            spec.Row("Length", MEANS[length], under=True,
                     controls=(spec.Chips("Length", LENGTHS, length, ("about_length",)),)))),)

    def _show_hours(self) -> tuple:
        h = self.hours
        quiet = h["quiet_start"] != h["quiet_end"]
        rows = [spec.Row("Working hours", under=True, controls=self._span("start", "end", "work")),
                spec.Row("Working days", under=True, controls=(
                    spec.Toggles("Working days", DAYS, tuple(str(d) for d in h["days"]), ("about_day",)),)),
                spec.Row("Quiet hours", "No alerts, so you can sleep.", controls=(
                    spec.Switch("Quiet hours", quiet, ("about_quiet",)),))]
        if quiet:
            rows.append(spec.Row("Quiet", under=True,
                                 controls=self._span("quiet_start", "quiet_end", "quiet hours")))
        return (spec.Card(tuple(rows), key="hours"),)

    def _span(self, start: str, end: str, what: str) -> tuple:
        def stepper(key: str, label: str) -> spec.Stepper:
            return spec.Stepper(label, clock(self.hours[key], self.h24), ("about_time", key, -1),
                                ("about_time", key, 1))
        return stepper(start, f"Start of {what}"), spec.Text("to", tone="muted"), stepper(end, f"End of {what}")

    def _summary(self) -> tuple:
        lines = list(self.preview)
        if self.hours and self.hours_set:
            h = self.hours
            line = f"I'll plan around {clock(h['start'], self.h24)} to {clock(h['end'], self.h24)}"
            if h["quiet_start"] != h["quiet_end"]:
                line += (f", and stay quiet from {clock(h['quiet_start'], self.h24)} to "
                         f"{clock(h['quiet_end'], self.h24)}")
            lines.append(line + ".")
        return (spec.Card(tuple(spec.Row(line, icon="check") for line in lines)),
                spec.Controls((spec.Button("Change answers", ("about_change",)),)))

    # --- presses ----------------------------------------------------------------------------

    def do_about_again(self) -> None:
        self.outbox.flush()
        if self.state != "ready":
            self.load()
        self.changed()

    def do_about_change(self) -> None:
        self.at = 0
        self.changed()

    def do_about_goal(self, key: str) -> None:
        self._add_typed()                       # a half-typed goal is kept, not dropped
        goal, goals = self._goal(key), self.now["goals"]
        left = [g for g in goals if not _same(g, goal)]
        if len(left) < len(goals):
            self.now["goals"] = left
        elif len(goals) < MOST_GOALS:
            goals.append(goal)
        self.changed()

    def do_about_add_goal(self) -> None:
        self._add_typed()
        self.changed()

    def _add_typed(self) -> None:
        goals = self.now["goals"]
        goal = " ".join(self.draft(GOAL).split())[:GOAL_LIMIT].strip()
        if not goal or len(goals) >= MOST_GOALS:
            return
        self.take(GOAL)
        self.resets += 1
        if any(_same(goal, g) for g in goals):
            return
        goals.append(goal)
        if not any(_same(goal, g) for g in (*self.own_goals, *(area[2] for area in AREAS))):
            self.own_goals.append(goal)

    def do_about_tone(self, tone: str) -> None:
        self.now["tone"] = tone
        self.changed()

    def do_about_length(self, length: str) -> None:
        self.now["detail"] = length
        self.changed()

    def do_about_day(self, day: str) -> None:
        days = set(self.hours["days"]) ^ {int(day)}
        if days:                                # at least one working day
            self.hours["days"] = sorted(days)
        self.changed()

    def do_about_time(self, key: str, way: int) -> None:
        """Half an hour at a time, past the other end: the two can't be the same."""
        other = {"start": "end", "end": "start", "quiet_start": "quiet_end", "quiet_end": "quiet_start"}[key]
        now = self.hours[key]
        step = (now // 30 + 1) * 30 if way > 0 else -(-now // 30) * 30 - 30
        if (step - self.hours[other]) % DAY == 0:
            step += 30 * way
        self.hours[key] = step % DAY
        self.changed()

    def do_about_quiet(self, on: bool) -> None:
        self.hours.update(quiet_start=22 * 60, quiet_end=8 * 60 if on else 22 * 60)
        self.changed()
