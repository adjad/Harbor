"""What the Meet page shows and does (the behaviour of MeetingNotes.swift).

Capture runs in the service (`/meetings/record`), so this page only starts it, stops it and
reads it. Leaving the page does not stop a meeting: on show the page reads the state and
carries on from there. It polls only while a meeting is recording or being written and the
page is shown.

IMPORTANT: where the audio goes is said only while it is known. Showing the page, a restart of
the service and a read that fails each make it unknown again, and Start waits until it is known.
Start sends what the person was shown, so the service can refuse if that has changed.
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Any

from harbor_shell.logic import saving
from harbor_shell.pages.settings import spec

POLL_RECORDING = 1.0
POLL_WRITING = 2.0
ASK_AGAIN = 2.0              # seconds before asking again where the audio goes
SILENT_AFTER = 15            # seconds without any sound before the page says so
QUIET = 0.02                 # a level below this is not sound
HEARD_SHOWN = 1500           # characters of the words so far kept on screen

CONSENT = "Please tell the other people in the meeting that you are recording."
NO_MIC = "No microphone is connected, so Harbor hears nothing."
SILENT = "The microphone is silent. Check that it is not muted."
NOT_ANSWERING = "Harbor isn't answering. Trying again."
GOES_UNKNOWN = "No audio is kept. Harbor is checking whether the audio leaves this computer."
START_WAITS = " You can start once it knows."


def span(seconds: float) -> str:
    whole = int(round(seconds))
    return f"{whole} s" if whole < 60 else f"{max(1, (whole + 30) // 60)} min"


def clock(seconds: float) -> str:
    whole = max(0, int(seconds))
    if whole >= 3600:
        return f"{whole // 3600}:{whole % 3600 // 60:02d}:{whole % 60:02d}"
    return f"{whole // 60}:{whole % 60:02d}"


def day(epoch: Any) -> str:
    try:
        return datetime.fromtimestamp(float(epoch)).strftime("%a %b %-d, %-I:%M %p")
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


def short_date(iso: str) -> str:
    try:
        return date.fromisoformat(iso).strftime("%a %b %-d")
    except ValueError:
        return iso


def title_of(meeting: dict) -> str:
    return (meeting.get("title") or "").strip() or "Meeting"


def coverage(meeting: dict) -> str:
    heard, missed = float(meeting.get("heard_s") or 0), float(meeting.get("missed_s") or 0)
    if missed >= 1:
        return f"Heard {span(heard)}; missed about {span(missed)} while Harbor was busy."
    return f"Heard {span(heard)}."


def when_line(meeting: dict) -> str:
    return " · ".join(p for p in (day(meeting.get("started_at")), coverage(meeting)) if p)


def items_of(meeting: dict) -> list[dict]:
    notes = meeting.get("notes") or {}
    return [item for item in notes.get("action_items") or [] if isinstance(item, dict)]


def who_and_when(item: dict) -> str:
    due = f"by {short_date(item['due'])}" if item.get("due") else ""
    return " · ".join(part for part in (str(item.get("owner") or ""), due) if part)


def notes_markdown(meeting: dict) -> str:
    """The whole write-up as Markdown, for saving and copying."""
    notes = meeting.get("notes") or {}
    lines = [f"# {title_of(meeting)}", "", when_line(meeting), ""]
    if notes.get("summary"):
        lines += [notes["summary"], ""]
    if notes.get("decisions"):
        lines += ["## Decisions", ""] + [f"- {d}" for d in notes["decisions"]] + [""]
    if items_of(meeting):
        lines += ["## Follow-ups", ""]
        for item in items_of(meeting):
            extra = who_and_when(item)
            lines.append(f"- {item.get('task', '')}" + (f" ({extra})" if extra else ""))
        lines.append("")
    if notes.get("follow_up"):
        lines += ["## Message to the others", "", notes["follow_up"], ""]
    return "\n".join(lines)


def screen_markdown(meeting: dict) -> str:
    """The summary and decisions. Follow-ups are rows of their own, each with a button."""
    notes = meeting.get("notes") or {}
    parts = [notes.get("summary") or ""]
    if notes.get("decisions"):
        parts.append("**Decisions**\n\n" + "\n".join(f"- {d}" for d in notes["decisions"]))
    return "\n\n".join(p for p in parts if p)


class MeetModel(spec.Model):
    def __init__(self, ctx):
        super().__init__(ctx)
        self.shown = False
        self.loaded = False                 # the recording state has been read once
        self.failed = ""                    # why it could not be read at first
        self.phase = "idle"                 # idle | starting | recording | writing
        self.starting = False               # Start was sent and has no answer yet
        self.gen = 0                        # raised when an earlier answer must not count
        self.reading = False
        self.cancel = None                  # the pending poll timer
        self.live_id = ""
        self.seconds = 0.0
        self.level = 0.0
        self.mic = True
        self.system = False
        self.heard = ""
        self.missed = 0.0
        self.detail = ""
        self.last_sound = 0.0
        self.trouble = ""                   # the last poll got no answer
        self.include_call = False
        self.message = ""
        self.past: list[dict] = []
        self.audio_to: str | None = None
        self.audio_known = False
        self.sent_to = ""                   # who got audio of the meeting being recorded, as seen here
        self.cancel_ask = None              # the pending timer for asking again where audio goes
        self.current: dict | None = None
        self.opening = ""
        self.rewriting = ""
        self.reminding: set[tuple[str, int]] = set()
        self.reminder_failed: dict[tuple[str, int], str] = {}
        self.list_seq = 0
        ctx.on_show(self.show)
        ctx.on_hide(self.hide)
        ctx.events.on("recording", lambda _data: self.read_state())
        ctx.events.on("service", self.service_changed)
        ctx.events.on("connected", lambda _data: self.read_again())

    # --- showing and hiding -------------------------------------------------------

    def show(self) -> None:
        self.shown = True
        self.read_again()

    def read_again(self) -> None:
        """Nothing read before counts for where the audio goes."""
        self.forget_audio()
        if self.shown:
            self.read_state()
            self.read_list()
            self.changed()

    def service_changed(self, data: dict) -> None:
        self.gen += 1                       # an answer from before the restart is an old one
        if data.get("state") == "ready":
            self.read_again()
        else:
            self.forget_audio()
            self.changed()

    def hide(self) -> None:
        self.shown = False
        self.gen += 1
        self.forget_audio()
        self.stop_timer()

    def stop_timer(self) -> None:
        for name in ("cancel", "cancel_ask"):
            if getattr(self, name):
                getattr(self, name)()
                setattr(self, name, None)

    def wanted(self) -> bool:
        return self.shown and self.phase in ("starting", "recording", "writing")

    def schedule(self) -> None:
        if self.cancel or not self.wanted():
            return
        self.cancel = self.ctx.after(POLL_WRITING if self.phase == "writing" else POLL_RECORDING, self.poll)

    def poll(self) -> None:
        self.cancel = None
        if self.wanted():
            self.read_state()

    # --- reading the service ------------------------------------------------------

    def read_state(self) -> None:
        if self.reading or not self.shown:
            return
        self.reading, mine = True, self.gen

        def done(data: dict) -> None:
            self.reading = False
            if mine != self.gen:
                return self.read_state()            # an older answer: ask again
            self.loaded, self.failed, self.trouble = True, "", ""
            self.apply(data)
            self.schedule()

        def failed(says: str) -> None:
            self.reading = False
            if mine != self.gen:
                return self.read_state()
            self.forget_audio()
            if self.loaded:
                self.trouble = NOT_ANSWERING
            else:
                self.failed = says
            self.ask_audio_later()
            self.schedule()

        self.get("/meetings/record", done, failed)

    # --- where the audio goes ---------------------------------------------------------

    def forget_audio(self) -> None:
        self.audio_known, self.audio_to = False, None
        self.list_seq += 1                  # an answer on its way was true before this

    def hear_audio(self, data: dict) -> None:
        """Both reads carry "audio_destination": a name, or null when nothing leaves this computer."""
        destination = data.get("audio_destination", "")
        if destination is None or isinstance(destination, str) and destination.strip():
            self.audio_known, self.audio_to = True, destination and destination.strip()
        else:
            self.audio_known, self.audio_to = False, None
        if self.phase == "recording" and self.audio_to:
            self.sent_to = self.audio_to

    def ask_audio_later(self) -> None:
        if self.shown and not self.audio_known and not self.cancel_ask and self.phase == "idle":
            self.cancel_ask = self.ctx.after(ASK_AGAIN, self.ask_audio)

    def ask_audio(self) -> None:
        self.cancel_ask = None
        if self.shown and not self.audio_known and self.phase == "idle":
            self.read_list()

    def read_list(self) -> None:
        self.list_seq += 1
        mine = self.list_seq

        def done(data: dict) -> None:
            if mine != self.list_seq:
                return
            listed = data.get("meetings") or []
            rows = [m for m in listed if isinstance(m, dict) and m.get("status") != "recording"]
            self.past = sorted(rows, key=lambda m: m.get("started_at") or 0, reverse=True)
            if self.phase == "idle":        # during a meeting the recording itself says it
                self.hear_audio(data)
                self.ask_audio_later()

        def failed(_says: str) -> None:
            if mine == self.list_seq and self.phase == "idle":
                self.forget_audio()
                self.ask_audio_later()

        self.get("/meetings", done, failed)

    def apply(self, data: dict) -> None:
        state, mid = data.get("state"), str(data.get("id") or "")
        if state == "recording":
            if mid != self.live_id:
                self.heard, self.last_sound, self.sent_to = "", 0.0, ""
            if self.phase == "starting":
                self.message = ""           # it did start, whatever the answer to Start was
            self.phase, self.live_id = "recording", mid
            self.seconds = float(data.get("seconds") or 0)
            self.level = max(0.0, min(1.0, float(data.get("level") or 0)))
            self.mic, self.system = bool(data.get("mic", True)), bool(data.get("system"))
            self.heard = str(data.get("heard") or "")
            self.missed = float(data.get("missed_s") or 0)
            self.detail = str(data.get("detail") or "")
            if self.level >= QUIET or self.seconds < self.last_sound:
                self.last_sound = self.seconds
            self.current, self.opening = None, ""
            self.hear_audio(data)
        elif state == "writing":
            self.phase, self.live_id = "writing", mid or self.live_id
            self.level = 0.0
            self.detail = str(data.get("detail") or self.detail)
        elif state == "idle" and self.phase in ("recording", "writing"):
            self.ended(str(data.get("detail") or self.detail))
        elif state == "idle" and self.phase == "starting" and not self.starting:
            self.phase = "idle"             # Start never reached the service, or was refused
            self.read_list()

    def ended(self, detail: str) -> None:
        """The meeting is over: show its notes."""
        mid, self.phase, self.level = self.live_id, "idle", 0.0
        self.message, self.live_id = detail, ""
        self.forget_audio()
        if mid:
            self.open_meeting(mid)
        self.read_list()

    # --- start and stop -----------------------------------------------------------

    def do_start(self) -> None:
        if self.phase != "idle" or self.rewriting or not self.audio_known:
            return
        self.gen += 1
        mine = self.gen
        self.starting = True
        self.phase, self.message, self.current = "starting", "", None
        self.heard, self.seconds, self.level, self.missed, self.detail = "", 0.0, 0.0, 0.0, ""
        self.last_sound, self.live_id, self.sent_to = 0.0, "", ""
        body = {"title": " ".join(self.draft("title").split())[:80], "system_audio": self.include_call,
                "audio_destination": self.audio_to}

        def done(data: dict) -> None:
            self.starting = False
            if mine != self.gen:
                return self.read_state()            # the page was left meanwhile: the state will say
            self.live_id = str(data.get("id") or "")
            self.phase = "recording"
            if data.get("state") in ("recording", "writing"):
                self.apply(data)
            self.read_state()
            self.schedule()

        def failed(says: str) -> None:
            # A lost answer doesn't mean it didn't start, so only the service's word ends this.
            self.starting, self.message = False, says
            self.gen += 1
            self.forget_audio()
            self.read_state()

        self.post("/meetings/record", body, done, failed)

    def do_stop(self) -> None:
        if self.phase != "recording":
            return
        self.gen += 1
        self.phase, self.level = "writing", 0.0
        mine = self.gen

        def done(_data: dict) -> None:
            if mine == self.gen:
                self.read_state()
                self.schedule()

        def failed(says: str) -> None:
            if mine == self.gen:
                self.phase, self.message = "recording", says
                self.read_state()

        self.post("/meetings/record/stop", {}, done, failed)

    def do_reload(self) -> None:
        self.failed = ""
        self.read_again()

    def do_call(self, on: bool) -> None:
        self.include_call = bool(on)
        self.changed()

    # --- notes --------------------------------------------------------------------

    def open_meeting(self, mid: str) -> None:
        self.opening = mid

        def done(data: dict) -> None:
            if self.opening == mid and data.get("id") == mid:
                self.current, self.opening = data, ""

        def failed(says: str) -> None:
            if self.opening == mid:
                self.opening, self.message = "", says

        self.get(f"/meetings/{mid}", done, failed)

    def do_open(self, mid: str) -> None:
        if self.phase != "idle":
            return
        self.message = ""
        self.open_meeting(mid)

    def do_close(self) -> None:
        self.current, self.opening, self.message = None, "", ""
        self.open.discard("transcript")
        self.changed()

    def do_rewrite(self) -> None:
        meeting = self.current
        if not meeting or self.rewriting or self.phase != "idle" or meeting.get("notes"):
            return
        mid = meeting["id"]
        self.rewriting, self.message = mid, ""

        def done(data: dict) -> None:
            if self.rewriting != mid:
                return
            self.rewriting = ""
            if data.get("id") == mid and self.current and self.current.get("id") == mid:
                self.current = data
            self.read_list()

        def failed(says: str) -> None:
            if self.rewriting == mid:
                self.rewriting, self.message = "", says

        self.post(f"/meetings/{mid}/finish", {}, done, failed)

    def do_remind(self, mid: str, index: int) -> None:
        meeting, key = self.current, (mid, index)
        if not meeting or meeting.get("id") != mid or key in self.reminding:
            return
        items = items_of(meeting)
        if not 0 <= index < len(items) or items[index].get("reminder"):
            return
        self.reminding.add(key)
        self.reminder_failed.pop(key, None)

        def done(data: dict) -> None:
            self.reminding.discard(key)
            if data.get("id") == mid and self.current and self.current.get("id") == mid:
                self.current = data

        def failed(says: str) -> None:
            self.reminding.discard(key)
            self.reminder_failed[key] = says

        self.post(f"/meetings/{mid}/actions/{index}/reminder", {}, done, failed)

    def do_copy(self) -> None:
        if self.current and self.current.get("notes"):
            self.ctx.copy(notes_markdown(self.current))
            self.ctx.notice("Notes copied.")

    def do_save(self) -> None:
        meeting = self.current
        if not meeting or not meeting.get("notes"):
            return
        text = notes_markdown(meeting)

        def chosen(path: str | None) -> None:
            if not path:
                return
            try:
                saving.save_text(path, text)
                self.message = ""
                self.ctx.notice("Notes saved.")
            except OSError:
                self.message = "Harbor couldn't save the notes there. Pick another place."
            self.changed()

        self.ctx.save_file("Save notes", saving.file_name(title_of(meeting), "Meeting"), chosen)

    def do_delete(self, mid: str) -> None:
        self.asking = ""

        def done(_data: dict) -> None:
            self.past = [m for m in self.past if m.get("id") != mid]
            if self.current and self.current.get("id") == mid:
                self.current = None
            if self.opening == mid:
                self.opening = ""
            self.read_list()

        self.delete(f"/meetings/{mid}", done, lambda says: setattr(self, "message", says))

    # --- views --------------------------------------------------------------------

    def view(self) -> spec.View:
        if self.phase in ("recording", "starting"):
            return self.recording_view()
        if self.phase == "writing" or self.rewriting:
            return self.writing_view()
        if self.current:
            return self.notes_view(self.current)
        if self.opening:
            return spec.View(body=(spec.Spinner("Opening the notes"),))
        if not self.loaded:
            if self.failed:
                return spec.View(body=(spec.Empty(
                    "Meet isn't ready", self.failed, (spec.Button("Try again", ("reload",)),)),))
            return spec.View(body=(spec.Spinner("Loading"),))
        return self.start_view()

    def lines(self) -> tuple:
        return (spec.Note(self.message, "warn"),) if self.message else ()

    def privacy_line(self) -> str:
        if not self.audio_known:
            return GOES_UNKNOWN + (START_WAITS if self.phase == "idle" else "")
        if self.audio_to is None:
            if self.phase == "recording" and self.sent_to:
                return (f"No audio is kept. Some of this meeting was sent to {self.sent_to}. "
                        "From now on nothing leaves this computer.")
            return "No audio is kept and nothing leaves this computer."
        return (f"No audio is kept. While {self.audio_to} handles everything, "
                f"the audio and the words are sent to {self.audio_to}.")

    def start_view(self) -> spec.View:
        card = spec.Card(rows=(
            spec.Row("Meeting notes", "Harbor listens, then writes a summary, the decisions and follow-ups."),
            spec.Field("title", "Title", "Title (optional)", submit=("start",), wide=True),
            spec.Row("Include the other side of a call", "Records the sound this computer plays too.",
                     controls=(spec.Switch("Include the other side of a call", self.include_call, ("call",)),)),
            spec.Note(CONSENT),
            spec.Note(self.privacy_line()),
            spec.Controls((spec.Button("Start meeting", ("start",), style="primary", icon="record",
                                       enabled=self.audio_known),)),
        ), key="start")
        return spec.View(body=(*self.lines(), card, *self.past_blocks()))

    def past_blocks(self) -> tuple:
        if not self.past:
            return ()
        rows: list[Any] = []
        for meeting in self.past:
            mid = str(meeting.get("id"))
            detail = day(meeting.get("started_at"))
            if meeting.get("status") == "summarizing":
                detail += " · Writing the notes"
            elif meeting.get("status") == "stopped":
                detail += " · No notes yet"
            else:
                detail += " · " + span(float(meeting.get("heard_s") or 0))
            rows.append(spec.Row(title_of(meeting), detail, key=mid, action=("open", mid), controls=(
                spec.Button("Delete", ("ask", f"delete:{mid}"), style="icon", icon="trash"),)))
            if self.asking == f"delete:{mid}":
                rows.append(spec.Confirm(
                    "Delete this meeting?",
                    f"“{title_of(meeting)}”, its words and its notes will be gone for good.",
                    spec.Button("Delete", ("delete", mid), style="danger"),
                    spec.Button("Keep it", ("never_mind",))))
        return (spec.Group("Earlier meetings", (spec.Card(tuple(rows)),)),)

    def mic_line(self) -> tuple[str, str]:
        if not self.mic:
            return (self.detail or NO_MIC), "bad"
        if self.seconds - self.last_sound >= SILENT_AFTER:
            return SILENT, "warn"
        return "", "plain"

    def recording_view(self) -> spec.View:
        if self.phase == "starting":
            return spec.View(body=(*self.lines(), spec.Spinner(
                "Starting the meeting" if self.starting else "Checking whether the meeting started")))
        rows: list[Any] = [spec.Row("Listening", clock(self.seconds), icon="record"), spec.Level(self.level)]
        trouble, tone = self.mic_line()
        if trouble:
            rows.append(spec.Note(trouble, tone))
        elif self.detail:
            rows.append(spec.Note(self.detail))
        if self.heard:
            shown = self.heard if len(self.heard) <= HEARD_SHOWN else "…" + self.heard[-HEARD_SHOWN:]
            rows.append(spec.Text(shown, selectable=True))
        else:
            rows.append(spec.Note("The words appear here as people speak."))
        rows.append(spec.Note("Hearing the microphone and the call." if self.system
                              else "Hearing the microphone only."))
        if self.missed >= 1:
            rows.append(spec.Note(f"Missed about {span(self.missed)} while Harbor was busy.", "warn"))
        if self.trouble:
            rows.append(spec.Note(self.trouble, "warn"))
        rows += [spec.Note(CONSENT), spec.Note(self.privacy_line()),
                 spec.Controls((spec.Button("Stop", ("stop",), style="primary", icon="stop"),))]
        return spec.View(body=(*self.lines(), spec.Card(tuple(rows), key="recording")))

    def writing_view(self) -> spec.View:
        return spec.View(body=(*self.lines(), spec.Card((
            spec.Spinner("Writing the notes"),
            spec.Note("This can take a few minutes. You can leave this page; the notes will be here."),
        ))))

    def notes_view(self, meeting: dict) -> spec.View:
        mid = str(meeting["id"])
        head: tuple = (spec.Button("Meetings", ("close",), style="link", icon="chevron-left"),)
        if meeting.get("notes"):
            head += (spec.Button("Copy notes", ("copy",)), spec.Button("Save notes", ("save",)))
        head += (spec.Button("Delete", ("ask", f"delete:{mid}"), style="icon", icon="trash"),)
        blocks: list[Any] = [*self.lines(), spec.Controls(head, align="spread")]
        if self.asking == f"delete:{mid}":
            blocks.append(spec.Confirm(
                "Delete this meeting?", "Its words and its notes will be gone for good.",
                spec.Button("Delete", ("delete", mid), style="danger"), spec.Button("Keep it", ("never_mind",))))
        blocks += [spec.Text(title_of(meeting), "title"), spec.Text(when_line(meeting), "footnote", "muted")]
        if meeting.get("notes"):
            blocks += self.write_up(meeting)
        elif meeting.get("status") == "summarizing":
            blocks.append(spec.Note("Harbor is writing these notes."))
        else:
            blocks.append(spec.Note(meeting.get("error") or "There are no notes for this meeting."))
            blocks.append(spec.Controls((spec.Button("Write the notes again", ("rewrite",), style="primary"),)))
        if meeting.get("transcript"):
            blocks.append(spec.More("What was said", "transcript" in self.open, ("more", "transcript"),
                                    (spec.Text(meeting["transcript"], selectable=True),)))
        return spec.View(body=tuple(blocks))

    def write_up(self, meeting: dict) -> list[Any]:
        mid = str(meeting["id"])
        notes = meeting["notes"]
        blocks: list[Any] = []
        if text := screen_markdown(meeting):
            blocks.append(spec.Markdown(text))
        items = items_of(meeting)
        if items:
            blocks.append(spec.Group("Follow-ups", (spec.Card(tuple(
                self.follow_up_row(mid, index, item) for index, item in enumerate(items))),)))
        if notes.get("follow_up"):
            blocks.append(spec.Group("Message to the others", (spec.Text(notes["follow_up"], selectable=True),)))
        return blocks

    def follow_up_row(self, mid: str, index: int, item: dict) -> spec.Row:
        key = (mid, index)
        who = who_and_when(item)
        task = str(item.get("task") or "")
        if item.get("reminder"):
            added = f"Reminder added for {short_date(str(item['reminder']))}"
            return spec.Row(task, "\n".join(p for p in (who, added) if p), "good", key=f"{mid}:{index}")
        failed = self.reminder_failed.get(key, "")
        busy = key in self.reminding
        button = spec.Button("Adding…" if busy else "Add reminder", ("remind", mid, index), enabled=not busy)
        return spec.Row(task, "\n".join(p for p in (who, failed) if p), "bad" if failed else "plain",
                        controls=(button,), key=f"{mid}:{index}")
