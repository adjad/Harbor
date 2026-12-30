"""What the Research page shows and does.

Past jobs, a new question, the plan to review, progress while it runs, and the report. A job
runs on the service; `GET /research/jobs/<id>/events` is server-sent events and is read only
while the page is shown. When it ends early the job is read once and, if it is still going,
the stream is picked up again from the last event seen.
"""
from __future__ import annotations

import time
from datetime import datetime
from typing import Any

from harbor_shell.logic import saving
from harbor_shell.pages.settings import spec

DEPTHS = (("quick", "Quick"), ("standard", "Standard"), ("deep", "Deep"))
FILTERS = (("recent", "Recent"), ("pinned", "Pinned"), ("unfinished", "Unfinished"))
STATE_WORDS = {
    "planning": "Preparing plan", "awaiting_approval": "Ready to review", "running": "In progress",
    "paused": "Paused", "complete": "Done", "partial": "Partial report", "cancelled": "Cancelled",
    "failed": "Failed",
}
UNFINISHED = ("planning", "awaiting_approval", "running", "paused")
MAX_QUESTIONS, MAX_QUESTION_CHARS = 6, 400
ACTIVITY_KEPT = 80
GIVE_UP_AFTER = 30                  # reconnects in a row that read nothing
FIRST_RETRY, LAST_RETRY = 0.5, 8.0
GONE_LINE = "This research isn't on this computer any more."
LOST_LINE = "Harbor lost touch with this research. Your saved work is kept; open it again in a moment."
PRIVACY = ("Search queries and page requests leave this computer, and the research notes stay on it. "
           "With a cloud model for Research, the questions and page text go to that provider too.")
DOMAINS_FAILED = "Couldn't update the source domains. Try again."
LIBRARY_FAILED = "Couldn't load saved research. Check that Harbor is running, then try again."


def plan_problem(objective: str, questions: list[str]) -> str:
    """Why the plan can't be sent as it is, or "". The service refuses what this lets through."""
    kept = [" ".join(q.split()) for q in questions if q.strip()]
    if not objective.strip() or len(kept) < 2:
        return "The plan needs an objective and at least two questions."
    if len(kept) > MAX_QUESTIONS:
        return f"The plan can have at most {MAX_QUESTIONS} questions."
    for number, question in enumerate(kept, 1):
        if len(question) > MAX_QUESTION_CHARS:
            return f"Question {number} is too long. Keep it to {MAX_QUESTION_CHARS} characters or fewer."
    return ""


def elapsed_text(seconds: int) -> str:
    return f"{seconds}s" if seconds < 60 else f"{seconds // 60}m {seconds % 60}s"


def when(stamp: float, now: float) -> str:
    """"just now", "3 hours ago", "yesterday", else the date."""
    gap = now - stamp
    if 0 <= gap < 7 * 86400:
        if gap < 60:
            return "just now"
        if gap < 3600:
            minutes = int(gap // 60)
            return f"{minutes} minute{'s' * (minutes != 1)} ago"
        if gap < 86400:
            hours = int(gap // 3600)
            return f"{hours} hour{'s' * (hours != 1)} ago"
        days = int(gap // 86400)
        return "yesterday" if days == 1 else f"{days} days ago"
    then, today = datetime.fromtimestamp(stamp), datetime.fromtimestamp(now)
    return then.strftime("%b %-d") if then.year == today.year else then.strftime("%b %-d, %Y")


def domains(text: str) -> list[str]:
    return [part.strip() for part in text.split(",") if part.strip()]


def job_row(raw: Any) -> dict | None:
    if not isinstance(raw, dict) or not raw.get("id") or not isinstance(raw.get("state"), str):
        return None
    plan = raw.get("plan") if isinstance(raw.get("plan"), dict) else {}
    prompt = str(raw.get("prompt") or "")
    title = str(plan.get("title") or "").strip() or prompt or "Untitled research"
    return {"id": str(raw["id"]), "title": title, "objective": str(plan.get("objective") or prompt),
            "state": raw["state"], "updated": float(raw.get("updated_at") or 0),
            "pinned": bool(raw.get("pinned"))}


def source_row(raw: Any) -> dict | None:
    if not isinstance(raw, dict) or not raw.get("source_id"):
        return None
    return {"id": str(raw["source_id"]), "title": str(raw.get("title") or raw.get("url") or "Source"),
            "url": str(raw.get("url") or ""), "domain": str(raw.get("domain") or ""),
            "status": str(raw.get("status") or "found"), "error": str(raw.get("error") or ""),
            "quality": str(raw.get("quality_class") or "")}


class ResearchModel(spec.Model):
    def __init__(self, ctx, now=time.monotonic, wall=time.time):
        super().__init__(ctx)
        self.now, self.wall = now, wall
        self.mode = "library"                   # library | new | job
        self.jobs: list[dict] = []
        self.loaded, self.loading, self.library_error = False, False, ""
        self.query, self.filter = "", "recent"
        self.depth = "standard"
        self.creating = False
        self.epoch = 0                          # raised whenever the open job changes
        self.library_epoch = 0
        self.resets: dict[str, int] = {}
        self.shown = False
        self.nq = 0
        self._clear_job()
        self._args: Any = None          # the `open` already followed
        ctx.on_show(self._on_show)
        ctx.on_hide(self._on_hide)

    def _clear_job(self) -> None:
        self.job_id = ""
        self.phase = "idle"       # planning | review | running | paused | complete | partial | cancelled | error
        self.title = self.objective = self.status = self.error = self.stop_reason = ""
        self.job_depth = "standard"
        self.questions: list[str] = []
        self.allowed = self.blocked = ""
        self.activity: list[str] = []
        self.sources: list[dict] = []
        self.citations: list[dict] = []
        self.contradictions: list[str] = []
        self.evidence = 0
        self.report = ""
        self.pinned = self.busy = False
        self.last_seq = 0
        self.clock = 0.0                        # seconds counted before this stretch
        self.since: float | None = None         # when this stretch began
        self._stream = None
        self._retry = None
        self._tick_timer = None
        self._stream_id = 0
        self.failures = 0
        self.delay = FIRST_RETRY

    # --- showing and hiding ---------------------------------------------------------------

    def _on_show(self) -> None:
        self.shown = True
        if self._follow_args():
            pass
        elif self.mode == "library":
            self.refresh()
        elif self.mode == "job" and self.job_id and self.phase in ("running", "paused", "planning"):
            self._read_job(listen=True)
        self._start_ticking()

    def _follow_args(self) -> bool:
        """Ask opens this page with a question to look into, or with research to show. Followed
        once, so closing and opening the card keeps the person's place."""
        args, before = self.ctx.args, self._args
        self._args = args
        if args is before:
            return False
        if isinstance(job := args.get("job"), str) and job:
            self.do_open(job)
            return True
        if isinstance(prompt := args.get("prompt"), str) and prompt.strip():
            self.drafts["question"] = prompt.strip()
            self.resets["question"] = self.resets.get("question", 0) + 1
            self.do_new()
            return True
        return False

    def _on_hide(self) -> None:
        self.shown = False
        self._stop_stream()
        self._stop_ticking()

    def _stop_stream(self) -> None:
        self._stream_id += 1
        if self._stream is not None:
            self._stream.cancel()
            self._stream = None
        if self._retry:
            self._retry()
            self._retry = None

    def _stop_ticking(self) -> None:
        if self._tick_timer:
            self._tick_timer()
            self._tick_timer = None

    def _start_ticking(self) -> None:
        self._stop_ticking()
        if self.shown and self.mode == "job" and self.since is not None:
            self._tick_timer = self.ctx.after(1.0, self._tick)

    def _tick(self) -> None:
        self._tick_timer = None
        if self.since is not None:
            self.changed()
            self._start_ticking()

    # --- time spent -----------------------------------------------------------------------

    def _run_clock(self, running: bool) -> None:
        if running and self.since is None:
            self.since = self.now()
            self._start_ticking()
        elif not running and self.since is not None:
            self.clock += max(0.0, self.now() - self.since)
            self.since = None
            self._stop_ticking()

    def seconds(self) -> int:
        live = max(0.0, self.now() - self.since) if self.since is not None else 0.0
        return int(self.clock + live)

    # --- the library ----------------------------------------------------------------------

    def refresh(self) -> None:
        self.library_epoch += 1
        mine = self.library_epoch
        self.loading, self.library_error = True, ""
        self.changed()

        def done(data: dict) -> None:
            if mine != self.library_epoch:
                return
            rows = [job_row(raw) for raw in data.get("jobs") or []]
            if any(row is None for row in rows):
                return failed("")
            self.jobs, self.loaded, self.loading = [row for row in rows if row], True, False

        def failed(says: str) -> None:
            if mine != self.library_epoch:
                return
            self.loading = False
            self.library_error = says if says == spec.OFFLINE else LIBRARY_FAILED

        self.get("/research/jobs", done, failed)

    def visible_jobs(self) -> list[dict]:
        terms = self.query.lower().split()
        rows = [j for j in self.jobs
                if (self.filter != "pinned" or j["pinned"])
                and (self.filter != "unfinished" or j["state"] in UNFINISHED)
                and all(t in f"{j['title']} {j['objective']}".lower() for t in terms)]
        return sorted(rows, key=lambda j: (-j["updated"], j["id"]))

    def do_search(self) -> None:
        self.query = self.draft("query").strip()
        self.changed()

    def do_filter(self, value: str) -> None:
        self.filter = value
        self.changed()

    def do_back(self) -> None:
        self._leave_job()
        self.mode = "library"
        self.asking = ""
        self.refresh()

    def _leave_job(self) -> None:
        self.epoch += 1
        self._stop_stream()
        self._stop_ticking()
        self._clear_job()
        self.creating = False
        self.notice = ""

    # --- a new question -------------------------------------------------------------------

    def do_new(self) -> None:
        self._leave_job()
        self.mode = "new"
        self.asking = ""
        self.changed()

    def do_depth(self, value: str) -> None:
        self.depth = value
        self.changed()

    def do_make_plan(self) -> None:
        prompt = self.draft("question").strip()
        if not prompt or self.creating:
            return
        self.epoch += 1
        mine = self.epoch
        self.creating, self.notice = True, ""
        self.changed()

        def done(data: dict) -> None:
            if mine != self.epoch:
                return
            self.creating = False
            self.mode = "job"
            self.drafts.pop("question", None)
            self._open_with(data)

        def failed(says: str) -> None:
            if mine != self.epoch:
                return
            self.creating = False
            self.notice = says if says == spec.OFFLINE else "Harbor couldn't make a plan. Try again."

        self.post("/research/jobs", {"prompt": prompt, "depth": self.depth}, done, failed)

    # --- opening a job --------------------------------------------------------------------

    def do_open(self, job_id: str) -> None:
        self._leave_job()
        self.mode, self.job_id, self.phase = "job", job_id, "planning"
        self.status = "Opening saved research…"
        mine = self.epoch
        self.changed()

        def done(data: dict) -> None:
            if mine == self.epoch:
                self._open_with(data)

        def failed(says: str) -> None:
            if mine != self.epoch:
                return
            self.phase = "error"
            self.error = says if says == spec.OFFLINE else \
                "Couldn't open this saved research. It may have been removed, or Harbor may be off."
            self.status = "Saved research unavailable"

        self.get(f"/research/jobs/{job_id}", done, failed)

    def _open_with(self, data: dict) -> None:
        if not data.get("id"):
            self.phase, self.error = "error", "Couldn't open this saved research."
            return
        self.job_id = str(data["id"])
        self.last_seq = 0
        self._restore(data)
        if self.phase == "review":
            self._load_plan_drafts()
        if self.phase in ("running", "paused", "planning") and self.shown:
            self._listen()

    def _read_job(self, listen: bool = False) -> None:
        mine, jid = self.epoch, self.job_id

        def done(data: dict) -> None:
            if mine == self.epoch:
                self._restore(data)
                if listen and self.phase in ("running", "paused", "planning"):
                    self._listen()

        self.get(f"/research/jobs/{jid}", done, lambda says: None)

    # --- reading a job --------------------------------------------------------------------

    def _apply(self, data: dict) -> None:
        plan = data.get("plan") if isinstance(data.get("plan"), dict) else {}
        report = data.get("report") if isinstance(data.get("report"), dict) else {}
        self.title = str(plan.get("title") or "Research")
        self.objective = str(plan.get("objective") or "")
        self.job_depth = str(plan.get("depth") or "standard")
        self.questions = [str(q.get("question") or "") for q in plan.get("subquestions") or []
                          if isinstance(q, dict)]
        self.allowed = ", ".join(plan.get("allowed_domains") or [])
        self.blocked = ", ".join(plan.get("blocked_domains") or [])
        self.sources = [row for row in map(source_row, data.get("sources") or []) if row]
        self.citations = [{"n": int(c.get("n") or 0), "title": str(c.get("title") or ""),
                           "url": str(c.get("url") or ""), "claim": str(c.get("claim") or ""),
                           "quote": str(c.get("quote") or "")}
                          for c in report.get("sources") or [] if isinstance(c, dict)]
        self.contradictions = [str(c.get("description") or "") for c in report.get("contradictions") or []
                               if isinstance(c, dict)]
        self.evidence = int(data.get("evidence_count") or 0)
        self.report = str(data.get("report_md") or "")
        self.pinned = bool(data.get("pinned"))
        self.stop_reason = str(data.get("stop_reason") or "")
        self.error = str(data.get("error") or "")
        self.last_seq = max(self.last_seq, int(data.get("last_seq") or 0))

    def _restore(self, data: dict) -> None:
        if str(data.get("id") or "") != self.job_id or int(data.get("last_seq") or 0) < self.last_seq:
            return
        self._apply(data)
        state = str(data.get("state") or "")
        words = {"planning": ("planning", "Preparing the plan…"),
                 "awaiting_approval": ("review", "Review the plan before research begins"),
                 "running": ("running", "Research in progress"),
                 "paused": ("paused", "Paused"),
                 "complete": ("complete", "Research is done"),
                 "partial": ("partial", "Finished with gaps in the evidence"),
                 "cancelled": ("cancelled", "Cancelled"),
                 "failed": ("error", "Research failed")}
        self.phase, self.status = words.get(state, ("error", "Saved research"))
        if state == "failed" and not self.error:
            self.error = "This research couldn't finish."
        if state not in words:
            self.error = "This saved research is in a state this version doesn't know."
        self._run_clock(self.phase == "running")

    def _load_plan_drafts(self) -> None:
        self.drafts["title"], self.drafts["objective"] = self.title, self.objective
        self.drafts["allowed"], self.drafts["blocked"] = self.allowed, self.blocked
        self.nq = len(self.questions)
        for number, question in enumerate(self.questions):
            self.drafts[f"q{number}"] = question
        self.depth = self.job_depth
        self._bump("title", "objective", "allowed", "blocked", *[f"q{n}" for n in range(self.nq + 1)])

    def _bump(self, *names: str) -> None:
        for name in names:
            self.resets[name] = self.resets.get(name, 0) + 1

    # --- the stream -----------------------------------------------------------------------

    def _listen(self) -> None:
        self._stop_stream()
        self._stream_id += 1
        mine, stream, before = self.epoch, self._stream_id, self.last_seq
        path = f"/research/jobs/{self.job_id}/events?after={self.last_seq}"

        def event(data: dict) -> None:
            if mine == self.epoch and stream == self._stream_id and isinstance(data, dict):
                self._handle(data)
                self.changed()

        def done(status: int, body: Any) -> None:
            if mine != self.epoch or stream != self._stream_id:
                return
            self._stream = None
            if status in (404, 410):
                return self._lose(GONE_LINE)
            self._after_stream(mine, stream, before)

        self._stream = self.ctx.api.stream(path, None, event, done, method="GET")

    def _after_stream(self, mine: int, stream: int, before: int) -> None:
        """The stream ended: read the job once, then listen again if it is still going."""
        def answered(status: int, data: Any) -> None:
            if mine != self.epoch or stream != self._stream_id:
                return
            ok = 200 <= status < 300 and isinstance(data, dict)
            if ok:
                self._restore(data)
            if self.phase not in ("running", "paused", "planning"):
                return self.changed()
            self.failures = 0 if ok or self.last_seq > before else self.failures + 1
            if self.failures >= GIVE_UP_AFTER:
                return self._lose(LOST_LINE)
            if self.phase != "paused":
                self.status = "Reconnecting to the research…"
            wait = self.delay
            self.delay = FIRST_RETRY if ok or self.last_seq > before else min(self.delay * 2, LAST_RETRY)
            self._retry = self.ctx.after(wait, lambda: self._reconnect(mine, stream))
            self.changed()

        self.ctx.api.get(f"/research/jobs/{self.job_id}", None, answered)

    def _reconnect(self, mine: int, stream: int) -> None:
        self._retry = None
        if mine == self.epoch and stream == self._stream_id and self.shown:
            self._listen()

    def _lose(self, line: str) -> None:
        self._stop_stream()
        self.phase, self.error, self.status = "error", line, "Research stopped updating"
        self._run_clock(False)
        self.changed()

    def _add_activity(self, line: str) -> None:
        self.activity = (self.activity + [line])[-ACTIVITY_KEPT:]

    def _upsert(self, row: dict) -> None:
        for number, old in enumerate(self.sources):
            if old["id"] == row["id"]:
                self.sources[number] = {**old, **{k: v for k, v in row.items() if v}, "status": row["status"],
                                        "error": row["error"]}
                return
        self.sources.append(row)

    def _handle(self, ev: dict) -> None:
        seq = int(ev.get("seq") or 0)
        if 0 < seq <= self.last_seq:
            return
        self.last_seq = max(self.last_seq, seq)
        kind, text = ev.get("type"), str(ev.get("text") or "")
        if kind == "status":
            self.status, stage = text, ev.get("stage")
            if stage == "paused":
                self.phase = "paused"
                self._run_clock(False)
            elif stage in ("resumed", "starting"):
                self.phase = "running"
                self._run_clock(True)
            elif self.phase != "paused":
                self.phase = "running"
        elif kind == "query":
            self._add_activity(f"Searched: {ev.get('query') or ''}")
        elif kind in ("source_found", "source_read", "source_failed"):
            self._handle_source(kind, ev)
        elif kind == "evidence":
            self.evidence += 1
        elif kind == "warning":
            self._add_activity(f"Note: {text}")
        elif kind == "steering":
            self._add_activity("Direction updated")
        elif kind == "report":
            self.report = str(ev.get("report") or "")
            partial = ev.get("state") == "partial"
            self.phase = "partial" if partial else "complete"
            self.status = "Finished with gaps in the evidence" if partial else "Research is done"
            self._run_clock(False)
            self._read_job()
        elif kind == "error":
            if seq == 0:
                return self._transport_error(str(ev.get("message") or ""))
            self.phase, self.error, self.status = "error", str(ev.get("message") or ""), "Research failed"
            self._run_clock(False)
        elif kind in ("plan", "done"):
            if kind == "done":
                self._run_clock(False)
            if ev.get("state") == "cancelled":
                self.phase, self.status = "cancelled", "Cancelled"
            self._read_job()

    def _handle_source(self, kind: str, ev: dict) -> None:
        status = {"source_found": "found", "source_read": "read", "source_failed": "failed"}[kind]
        row = {"id": str(ev.get("source_id") or ""), "title": str(ev.get("title") or ""),
               "url": str(ev.get("url") or ""), "domain": str(ev.get("domain") or ""), "status": status,
               "error": str(ev.get("error") or ""), "quality": str(ev.get("quality_class") or "")}
        if row["id"]:
            self._upsert(row)

    def _transport_error(self, message: str) -> None:
        if message in ("Research returned 404.", "Research returned 410."):
            self._lose(GONE_LINE)
        else:
            self.status = "Connection interrupted. Reconnecting…"

    # --- the plan -------------------------------------------------------------------------

    def _questions(self) -> list[str]:
        return [self.draft(f"q{n}") for n in range(self.nq)]

    def do_add_question(self) -> None:
        if self.nq < MAX_QUESTIONS:
            self.drafts[f"q{self.nq}"] = ""
            self.nq += 1
            self._bump(f"q{self.nq - 1}")
            self.changed()

    def do_remove_question(self, number: int) -> None:
        rest = self._questions()
        if 0 <= number < len(rest):
            del rest[number]
            self.drafts.pop(f"q{self.nq - 1}", None)
            self.nq = len(rest)
            for n, text in enumerate(rest):
                self.drafts[f"q{n}"] = text
            self._bump(*[f"q{n}" for n in range(self.nq + 1)])
            self.changed()

    def do_start(self) -> None:
        if self.phase != "review" or self.busy:
            return
        says = plan_problem(self.draft("objective"), self._questions())
        if says:
            self.notice = says
            return self.changed()
        plan = {"title": self.draft("title").strip() or self.title, "objective": self.draft("objective").strip(),
                "depth": self.depth,
                "subquestions": [{"id": f"Q{n}", "question": " ".join(q.split())}
                                 for n, q in enumerate([q for q in self._questions() if q.strip()], 1)],
                "allowed_domains": domains(self.draft("allowed")),
                "blocked_domains": domains(self.draft("blocked"))}
        mine, jid = self.epoch, self.job_id
        self.busy, self.notice, self.status = True, "", "Saving the plan…"
        self.changed()

        def failed(text: str, sentence: str) -> None:
            if mine == self.epoch:
                self.busy = False
                self.notice = text if text == spec.OFFLINE else sentence
                self.status = "Review the plan before research begins"

        def saved(data: dict) -> None:
            if mine != self.epoch:
                return
            self._apply(data)
            self.post(f"/research/jobs/{jid}/start", {}, started, lambda t: failed(t, "Harbor couldn't start this "
                                                                                       "research. Try again."))

        def started(data: dict) -> None:
            if mine != self.epoch:
                return
            self.busy, self.phase, self.status = False, "running", "Research started"
            self._run_clock(True)
            if self.shown:
                self._listen()

        self.patch(f"/research/jobs/{jid}/plan", {"plan": plan}, saved,
                   lambda t: failed(t, t if t != spec.OFFLINE and t != "That didn't work. Try again."
                                    else "Harbor couldn't save the plan. Try again."))

    # --- controls while it runs -----------------------------------------------------------

    def do_pause(self) -> None:
        if self.phase not in ("running", "paused") or self.busy:
            return
        pausing = self.phase == "running"
        mine, jid = self.epoch, self.job_id
        self.busy, self.notice = True, ""
        self.changed()

        def done(data: dict) -> None:
            if mine != self.epoch:
                return
            self.busy = False
            if self.phase not in ("running", "paused"):
                return                      # it finished while the request was out
            self.phase = "paused" if pausing else "running"
            self.status = "Paused" if pausing else "Resuming…"
            self._run_clock(not pausing)
            if not pausing and self.shown:
                self._listen()

        def failed(says: str) -> None:
            if mine == self.epoch:
                self.busy = False
                self.notice = says if says == spec.OFFLINE else \
                    f"Couldn't {'pause' if pausing else 'resume'} this research. Try again."

        if pausing:
            self.post(f"/research/jobs/{jid}/pause", {"paused": True}, done, failed)
        else:
            self.post(f"/research/jobs/{jid}/start", {}, done, failed)

    def do_cancel(self) -> None:
        if not self.job_id or self.busy or self.phase not in ("running", "paused", "planning"):
            return
        mine = self.epoch
        self.busy, self.notice = True, ""
        self.changed()

        def done(data: dict) -> None:
            if mine == self.epoch:
                self.busy = False
                if self.phase in ("running", "paused"):
                    self.status = "Cancelling after the current step…"

        def failed(says: str) -> None:
            if mine == self.epoch:
                self.busy = False
                self.notice = says if says == spec.OFFLINE else "Couldn't cancel this research. Try again."

        self.post(f"/research/jobs/{self.job_id}/cancel", {}, done, failed)

    def do_steer(self) -> None:
        text = self.take("steering").strip()
        if not text or not self.job_id:
            return
        self._bump("steering")
        mine = self.epoch

        def done(data: dict) -> None:
            if mine == self.epoch:
                self._add_activity(f"Steered: {text}")

        def failed(says: str) -> None:
            if mine == self.epoch:
                self.drafts.setdefault("steering", text)
                self._bump("steering")
                self.notice = says if says == spec.OFFLINE else "Couldn't send that direction. Try again."

        self.post(f"/research/jobs/{self.job_id}/steer", {"text": text}, done, failed)

    def do_domains(self) -> None:
        if not self.job_id:
            return
        mine = self.epoch

        def done(data: dict) -> None:
            if mine == self.epoch:
                self._add_activity("Updated source domains")
                plan = data.get("plan") if isinstance(data.get("plan"), dict) else {}
                self.drafts["allowed"] = ", ".join(plan.get("allowed_domains") or [])
                self.drafts["blocked"] = ", ".join(plan.get("blocked_domains") or [])
                self._bump("allowed", "blocked")

        def failed(says: str) -> None:
            if mine == self.epoch:                  # what was typed stays, so Apply tries again
                self.notice = says if says == spec.OFFLINE else DOMAINS_FAILED

        self.patch(f"/research/jobs/{self.job_id}/domains",
                   {"allowed_domains": domains(self.draft("allowed")),
                    "blocked_domains": domains(self.draft("blocked"))}, done, failed)

    def do_reload(self) -> None:
        if self.job_id:
            self.do_open(self.job_id)

    # --- pin and delete -------------------------------------------------------------------

    def do_pin(self, job_id: str, pinned: bool) -> None:
        mine, library = self.epoch, self.library_epoch

        def done(data: dict) -> None:
            for row in self.jobs:
                if row["id"] == job_id:
                    row["pinned"] = pinned
            if mine == self.epoch and self.job_id == job_id:
                self.pinned = pinned

        def failed(says: str) -> None:
            self.notice = says if says == spec.OFFLINE else "Couldn't change the pin. Try again."

        self.post(f"/research/jobs/{job_id}/pin", {"pinned": pinned}, done, failed)

    def do_delete(self, job_id: str) -> None:
        self.asking = ""
        mine = self.epoch

        def done(data: dict) -> None:
            self.jobs = [row for row in self.jobs if row["id"] != job_id]
            if mine == self.epoch and self.job_id == job_id:
                self.do_back()

        def failed(says: str) -> None:
            self.notice = says if says == spec.OFFLINE else "Couldn't delete this research. Try again."

        self.delete(f"/research/jobs/{job_id}", done, failed)

    # --- export ---------------------------------------------------------------------------

    def do_export(self) -> None:
        if self.phase not in ("complete", "partial"):
            return
        if not self.report.strip():
            self.notice = "There is no report to save yet."
            return self.changed()
        text = self.report

        def chosen(path: str | None) -> None:
            if not path:
                return
            try:
                saving.save_text(path, text)
                self.notice = ""
                self.ctx.notice("Report saved.")
            except OSError:
                self.notice = "Couldn't save the report there. Pick another folder."
            self.changed()

        self.ctx.save_file("Save report", saving.file_name(self.title, "Research"), chosen)

    def do_open_link(self, url: str) -> None:
        if url.startswith(("https://", "http://")):
            self.ctx.open_uri(url)

    # --- what is on screen ----------------------------------------------------------------

    def view(self) -> spec.View:
        if self.mode == "new":
            return self._new_view()
        if self.mode == "job":
            return self._job_view()
        return self._library_view()

    def _warning(self) -> tuple:
        return (spec.Note(self.notice, "bad"),) if self.notice else ()

    def _library_view(self) -> spec.View:
        top = (
            spec.Controls((spec.Text("Research", "title"),
                           spec.Button("New research", ("new",), "primary"),
                           spec.Button("Refresh", ("refresh",), "icon", "refresh", enabled=not self.loading)),
                          "spread"),
            spec.Field("query", "Search titles and questions", "Search titles and questions",
                       submit=("search",), wide=True),
            spec.Chips("Show", FILTERS, self.filter, ("filter",)),
        )
        return spec.View(top=top, body=self._library_body())

    def do_refresh(self) -> None:
        self.refresh()

    def _library_body(self) -> tuple:
        out: list = list(self._warning())
        if self.library_error:
            out.append(spec.Empty("Saved research isn't showing", self.library_error,
                                  (spec.Button("Try again", ("refresh",), "primary", enabled=not self.loading),)))
            return tuple(out)
        if not self.loaded:
            return (*out, spec.Spinner("Loading saved research"))
        rows = self.visible_jobs()
        if not rows:
            return (*out, self._empty_library())
        now = self.wall()
        out.append(spec.Card(tuple(self._confirm_row(job) if self.asking == f"delete:{job['id']}"
                                   else self._job_line(job, now) for job in rows), key="jobs"))
        out.append(spec.Note("Opening saved research doesn't start a new search."))
        return tuple(out)

    def _empty_library(self) -> spec.Empty:
        if self.query:
            return spec.Empty("No matching research", "Try other words.")
        if self.filter == "pinned":
            return spec.Empty("No pinned research", "Pin a job to keep it here.")
        if self.filter == "unfinished":
            return spec.Empty("No unfinished research", "Jobs that are still going or waiting show here.")
        return spec.Empty("No research yet", "Ask a question and Harbor looks it up and writes a report.",
                          (spec.Button("New research", ("new",), "primary"),))

    def _job_line(self, job: dict, now: float) -> spec.Row:
        detail = f"{STATE_WORDS.get(job['state'], 'Saved')} · {when(job['updated'], now)}"
        pin = "Unpin" if job["pinned"] else "Pin"
        return spec.Row(job["title"], detail, icon="pin" if job["pinned"] else "search",
                        controls=(spec.Button(pin, ("pin", job["id"], not job["pinned"]), "icon", "pin"),
                                  spec.Button("Delete", ("ask", f"delete:{job['id']}"), "icon", "trash")),
                        action=("open", job["id"]), key=job["id"])

    def _confirm_row(self, job: dict) -> spec.Confirm:
        return spec.Confirm(
            "Delete this research?", f"“{job['title']}” and everything gathered for it will be deleted "
            "from this computer. This can't be undone.",
            spec.Button("Delete", ("delete", job["id"]), "danger"), spec.Button("Keep", ("never_mind",)))

    def _new_view(self) -> spec.View:
        top = (spec.Controls((spec.Button("Back", ("back",), "link", "chevron-left"),)),)
        if self.creating:
            return spec.View(top=top, body=(spec.Spinner("Drafting a plan. This can take a minute."),))
        body = (
            spec.Text("What do you want to find out?", "heading"),
            spec.Field("question", "Your question", "Ask anything. Harbor looks it up and writes a report.",
                       multiline=True, wide=True, reset=self.resets.get("question", 0)),
            spec.Chips("How deep", DEPTHS, self.depth, ("depth",)),
            *self._warning(),
            spec.Controls((spec.Button("Make a plan", ("make_plan",), "primary"),)),
            spec.Note("You review the plan before anything is searched."),
        )
        return spec.View(top=top, body=body)

    def _job_view(self) -> spec.View:
        return spec.View(top=self._job_top(), body=self._job_body())

    def _job_top(self) -> tuple:
        chips = []
        if self.seconds() >= 1:
            chips.append(elapsed_text(self.seconds()))
        if self.phase not in ("planning", "review"):
            chips.append(f"{self.evidence} piece{'s' * (self.evidence != 1)} of evidence")
            read = sum(1 for s in self.sources if s["status"] in ("read", "extracted"))
            chips.append(f"{read} source{'s' * (read != 1)} read")
        buttons: list = [spec.Button("Back", ("back",), "link", "chevron-left")]
        if self.phase in ("complete", "partial"):
            buttons.append(spec.Button("Save as Markdown", ("export",), "pill", "download"))
        if self.job_id and self.phase != "planning":
            buttons.append(spec.Button("Unpin" if self.pinned else "Pin",
                                       ("pin", self.job_id, not self.pinned), "icon", "pin"))
            buttons.append(spec.Button("Delete", ("ask", f"delete:{self.job_id}"), "icon", "trash"))
        out: list = [spec.Controls(tuple(buttons), "spread"),
                     spec.Text(self.title or "Research", "title"), spec.Text(self.status, "footnote", "muted")]
        if chips:
            out.append(spec.Text(" · ".join(chips), "footnote", "muted"))
        if self.asking == f"delete:{self.job_id}" and self.job_id:
            out.append(spec.Confirm(
                "Delete this research?", f"“{self.title}” and everything gathered for it will be deleted "
                "from this computer. This can't be undone.",
                spec.Button("Delete", ("delete", self.job_id), "danger"), spec.Button("Keep", ("never_mind",))))
        return tuple(out)

    def _job_body(self) -> tuple:
        phase = self.phase
        if phase == "planning":
            return (spec.Spinner(self.status or "Getting ready"), *self._warning())
        if phase == "review":
            return self._plan_body()
        if phase in ("running", "paused"):
            return self._running_body()
        if phase in ("complete", "partial"):
            return self._report_body()
        if phase == "cancelled":
            return (spec.Note("Research cancelled. What was gathered so far is still saved on this computer."),
                    *self._sources_block(True))
        return (spec.Note(self.error or "This research couldn't finish.", "bad"),
                spec.Controls((spec.Button("Load it again", ("reload",), "primary"),)),
                *self._sources_block(True))

    def _plan_body(self) -> tuple:
        count = self.nq
        questions = []
        for n in range(count):
            questions.append(spec.Controls((
                spec.Field(f"q{n}", f"Question {n + 1}", "A question to look into", multiline=True, wide=True,
                           show_label=True, reset=self.resets.get(f"q{n}", 0)),
                spec.Button(f"Remove question {n + 1}", ("remove_question", n), "icon", "close"))))
        field = lambda name, label, hint, **kw: spec.Field(  # noqa: E731
            name, label, hint, wide=True, show_label=True, reset=self.resets.get(name, 0), **kw)
        return (
            spec.Text("Review the plan", "heading"),
            spec.Chips("How deep", DEPTHS, self.depth, ("depth",)),
            field("title", "Report title", "Research title"),
            field("objective", "Objective", "What this should find out", multiline=True),
            spec.Group("Questions Harbor will look into", (
                *questions,
                spec.Button("Add a question", ("add_question",), "link", "plus",
                            enabled=count < MAX_QUESTIONS))),
            spec.Group("Sites (optional)", (
                field("allowed", "Only search these sites", "Leave empty to search anywhere"),
                field("blocked", "Never search these sites", "example.test, another.test"))),
            *self._warning(),
            spec.Note(PRIVACY),
            spec.Controls((spec.Button("Start research", ("start",), "primary", enabled=not self.busy),)),
        )

    def _running_body(self) -> tuple:
        paused = self.phase == "paused"
        activity = tuple(spec.Text(line, "footnote", "muted") for line in self.activity)
        return (
            spec.Controls((spec.Button("Resume" if paused else "Pause", ("pause",), "pill",
                                       "play" if paused else "pause", enabled=not self.busy),
                           spec.Button("Cancel research", ("cancel",), "pill", enabled=not self.busy))),
            *self._warning(),
            spec.Group("What it's doing", activity or (spec.Note("Nothing yet."),)),
            *self._sources_block(False),
            spec.More("Sites to use", "domains" in self.open, ("more", "domains"), (
                spec.Field("allowed", "Only search these sites", "Leave empty to search anywhere",
                           wide=True, show_label=True, reset=self.resets.get("allowed", 0)),
                spec.Field("blocked", "Never search these sites", "example.test", wide=True,
                           show_label=True, reset=self.resets.get("blocked", 0)),
                spec.Button("Apply from the next round", ("domains",), "pill"))),
            spec.Controls((spec.Field("steering", "Steer the research", "Steer the research…", submit=("steer",),
                                      wide=True, reset=self.resets.get("steering", 0)),
                           spec.Button("Send", ("steer",), "pill"))),
        )

    def _report_body(self) -> tuple:
        out: list = list(self._warning())
        if self.phase == "partial":
            out.append(spec.Note("Some questions have thin evidence. Read this with care.", "warn"))
        out.append(spec.Markdown(self.report))
        if self.contradictions:
            out.append(spec.More(f"Disagreements ({len(self.contradictions)})", "disagree" in self.open,
                                 ("more", "disagree"), tuple(spec.Text(c) for c in self.contradictions)))
        if self.citations:
            out.append(spec.Group("Evidence", (spec.Card(tuple(
                spec.Row(f"[{c['n']}] {c['title']}", c["claim"] + (f"\n“{c['quote']}”" if c["quote"] else ""),
                         action=("open_link", c["url"]) if c["url"] else None, key=f"c{c['n']}")
                for c in self.citations)),)))
        out.extend(self._sources_block(True))
        return tuple(out)

    def _sources_block(self, always: bool) -> tuple:
        if not self.sources:
            return ()
        rows = tuple(spec.Row(s["title"], self._source_detail(s), "bad" if s["status"] == "failed" else "muted",
                              action=("open_link", s["url"]) if s["url"] else None, key=s["id"])
                     for s in self.sources)
        rows = (spec.Card(rows, key="sources"),)
        if always:
            return (spec.Group("Sources", rows),)
        return (spec.More(f"Sources ({len(self.sources)})", "sources" in self.open, ("more", "sources"), rows),)

    @staticmethod
    def _source_detail(source: dict) -> str:
        state = {"found": "Found", "read": "Read", "extracted": "Read"}.get(source["status"])
        parts = [source["domain"], state or "Couldn't read it"]
        if source["status"] == "failed" and source["error"]:
            parts.append(source["error"])
        if source["quality"]:
            parts.append(source["quality"].replace("_", " "))
        return " · ".join(p for p in parts if p)
