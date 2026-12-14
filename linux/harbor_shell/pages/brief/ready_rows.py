"""READY FOR YOU's header, rows, Found in your mail notes and acting box, worked out without a display.

Ported from ProactiveCards.swift (readyHeader, readyEmpty, studyRow, dueRow, foundRow, addedRow, actingBox,
actingLog) and MailMemoryView.swift (MailMemoryNotes).
"""
from __future__ import annotations

from typing import Any

from ...logic import proactive_actions as pa
from ...logic import proactive_models as pm
from ...logic.brief_summary import BriefDetail, BriefReady
from ...logic.day_study import (SchoolSlidesText, StudyBriefCard, StudyBriefCardOpen, StudyDaySummary,
                                slide_pages)
from ...logic.proactive_found import FoundText
from ..day.live import MAKE_CARDS
from .ready_build import Env, compact_item, glyph, say
from .ready_shapes import (Acting, Added, Btn, Busy, Empty, Header, Line, Log, More, Notes, Progress, Row)

STUDY_OPEN_TIP = "Open it in Study"
STUDY_REVIEW_TIP = "Make flash cards from these slides, in Study"
LOG_TIP = "What Harbor did lately. Each one also has its own Undo while it shows here."
NO_LOG = "Nothing yet. When Harbor does something, it shows here with an Undo."


# ---- Rows ------------------------------------------------------------------------------------------

def study_row(card: StudyBriefCard) -> Row:
    opens = isinstance(card.action, StudyBriefCardOpen)
    slides = SchoolSlidesText.line(card.slides, slide_pages) or ""
    items: tuple[Any, ...] = ()
    if card.action is not None and card.action_title is not None:
        title = card.action_title if opens else MAKE_CARDS
        items = (Btn("study_open" if opens else "study_review", card.action.material_id if opens else card.id,
                     label=title, style="small", tip=STUDY_OPEN_TIP if opens else STUDY_REVIEW_TIP,
                     spoken=f"{title}: {card.text}"),)
    return Row(card.id, BriefReady.study_tag(card.id, opens), card.text, slides,
               card.text + ("\n" + slides if slides else ""),
               card.text + (". Slides: " + slides if slides else ""), items)


def due_row(env: Env, item: StudyDaySummary.Due) -> Row:
    """School work due today or tomorrow: the tag says the day, the muted line the time and course."""
    when = "" if item.all_day or item.due_ts is None else env.today.clock(item.due_ts)
    detail = " · ".join(p for p in (when, item.course) if p)
    made = item.material
    choice = BriefReady.due_material(made.id if made else None, made.kind if made else "",
                                     made.scope if made else "", True)
    items: list[Any] = []
    if choice.CASE == "open":
        items.append(Btn("study_open", choice.id, label=choice.label, style="small", tip=STUDY_OPEN_TIP,
                         spoken=f"{choice.label} for {item.shown_title}"))
    elif choice.CASE == "courseGuide":
        items.append(Btn("study_open", choice.id, label="Course guide", style="small", tip=BriefReady.COURSE_GUIDE_HELP,
                         spoken="Course guide. " + BriefReady.COURSE_GUIDE_HELP))
    elif choice.CASE == "makeGuide":
        items.append(Btn("study_guide", item.id, label="Make a guide", style="small",
                         tip="Opens Study and makes a guide for this assignment",
                         spoken=f"Make a guide for {item.shown_title}"))
    link = BriefReady.due_link(item.url_kind) if item.url else None
    if link is not None:
        items.append(Btn("open_url", item.url, label=link.label, style="small", tip=link.help,
                         spoken=link.label.replace(" ↗", "") + f": {item.shown_title}. {link.help}"))
    spoken = ", ".join(p for p in (("Due today: " if item.day == "today" else "Due tomorrow: ") + item.shown_title,
                                   item.course, when) if p)
    return Row(item.id, BriefReady.due_tag(item.day) or "", item.shown_title, detail, f"{item.shown_title}\n{detail}",
               spoken, tuple(items))


def found_row(env: Env, item: Any, held: bool = False) -> Row:
    """A deadline found in an email. One held back has only Add? and carries no tag."""
    found = env.found
    tag = "" if held else BriefReady.FOUND_TAG
    line = found.due_line(item) + " · " + item.detail
    if found.answering == item.id:
        items: tuple[Any, ...] = (Busy("", "Adding"),)
    else:
        busy = found.answering is not None
        items = (Btn("found_add", str(item.id), label="Add?", style="small", enabled=not busy,
                     tip=f"Add this to your reminders, due {found.due_label(item)}",
                     spoken=f"Add {item.what} to your reminders"),)
        if found.can_open(item) and not held:
            items += (glyph("found_open", str(item.id), "open", "Open the email", f"Open the email about {item.what}"),)
        if not held:
            items += (glyph("found_dismiss", str(item.id), "close", "Don't suggest this again", f"Dismiss {item.what}",
                            not busy),)
    failure = found.failures.get(item.id)
    return Row(f"found:{item.id}", tag, item.what, line, f"{item.what}\n{line}",
               f"Found in your mail: {item.what}, {found.due_line(item)}. {item.detail}", items,
               (Line(failure),) if failure else ())


def ready_rows(env: Env, held: Any) -> list[Row]:
    """What is due, Study's, then Found in your mail, as rows."""
    out: list[Row] = []
    for item in pa.ready_items(held):
        if isinstance(item, pa.ItemDue):
            out.append(due_row(env, item.value))
        elif isinstance(item, pa.ItemStudy):
            out.append(study_row(item.value))
        elif isinstance(item, pa.ItemFound):
            out.append(found_row(env, item.value))
    return out


def more_line(env: Env, total: int, study_more: str | None) -> More | None:
    limit = BriefReady.rows_shown(env.side)
    expanded = env.actions.show_all_ready
    show = None
    if total > limit:
        hidden = total - (total if expanded else limit)
        show = Btn("show_all", label=BriefDetail.show_fewer if expanded else BriefDetail.more_label(total - limit),
                   style="link", spoken=BriefDetail.show_fewer if expanded else f"Show {hidden or total - limit} more")
    study = Btn("study_more", label=study_more, style="link", tip="Your school work") if study_more else None
    return None if show is None and study is None else More(show, study)


# ---- What Found in your mail held ------------------------------------------------------------------

def notes(env: Env, held_open: bool, retrying: bool) -> Notes | None:
    found = env.found
    if not found.shows_notes:
        return None
    failed = retry = None
    reason = ""
    if found.check_failed and not found.suggestions:
        failed = FoundText.CHECK_FAILED
        reason = FoundText.SERVICE_SILENT if found.fetch_failed else (found.read_error or FoundText.CHECK_FAILED)
        retry = Btn("found_retry", label=FoundText.TRY_AGAIN, style="link", tip="Check again", enabled=not retrying,
                    spoken="Try checking your mail for deadlines again")
    held = toggle = None
    rows: tuple[Row, ...] = ()
    line, line_retry = "", None
    if found.held_recent > 0:
        held = FoundText.held(found.held_recent)
        toggle = Btn("held_toggle", label=FoundText.HIDE if held_open else FoundText.SHOW, style="link",
                     tip="Hide what Harbor held back" if held_open else
                     "List the possible deadlines Harbor held back as probably promotional or unsure",
                     spoken="Hide the possible deadlines not shown" if held_open
                     else "Show the possible deadlines not shown")
        if held_open:
            if found.held_load == "failed":
                line = FoundText.HELD_FAILED
                line_retry = Btn("held_retry", label=FoundText.TRY_AGAIN, style="link", tip="Load them again",
                                 spoken="Try loading them again")
            elif found.held_load == "loaded" or found.held:
                rows = tuple(found_row(env, h, True) for h in found.held)
                line = "" if found.held else FoundText.HELD_NONE_SOON
            else:
                line = FoundText.HELD_LOADING
    return Notes(failed or "", reason, retry, held or "", toggle, held_open, rows, line, line_retry,
                 FoundText.unchecked(found.unchecked) if found.unchecked > 0 else "")


# ---- The header ------------------------------------------------------------------------------------

def account_buttons(env: Env) -> tuple[Btn, ...]:
    if len(env.proactive.accounts) <= 1:
        return ()
    return (Btn("account", label="All accounts"),
            *(Btn("account", arg=a, label=env.proactive.chip_name(a)) for a in env.proactive.accounts))


def account_name(env: Env) -> str:
    return env.proactive.chip_name(env.chosen) if env.chosen else "All"


def analyze_button(env: Env, busy: bool, icon_only: bool) -> Btn | None:
    if not pm.shows_analyze(env.proactive.building, busy):
        return None
    words = pm.analyze_control(busy)
    return Btn("analyze", label="" if icon_only else words.label, icon="sparkles" if icon_only else "",
               tip=words.help, spoken=words.spoken, style="icon" if icon_only else "primary", enabled=words.enabled)


def header(env: Env, count: int, busy: bool) -> Header:
    stats = env.proactive.stats
    forms: list[str] = []
    if stats is not None:
        stamp = stats.as_of or env.proactive.as_of
        forms = BriefReady.source_forms(stats.read, env.today.clock(stamp) if stamp else "", env.side)
    return Header(count, tuple(forms), forms[0] if forms else "", account_buttons(env), account_name(env),
                  analyze_button(env, busy, True))


def progress(env: Env) -> Progress:
    state = env.proactive
    return Progress(state.progress_label if state.is_working else "Starting…", state.progress_fraction)


def coverage(plan: Any) -> list[Any]:
    found = (plan.access(s) for s in ("calendar", "reminders", "email", "messages"))
    return [a for a in found if a is not None]


def empty_line(env: Env, busy: bool) -> str:
    """The one line when nothing is ready, without the sentence that points at a button when there is one."""
    state, unread = env.proactive, env.proactive.unread_sources(coverage(env.plan))
    stats = state.stats
    acting = env.store.acting.state
    at = ""
    if stats is not None and (stats.as_of or state.as_of):
        at = env.today.clock(stats.as_of or state.as_of)
    line = pa.ready_empty_line(state, bool(unread), at, acting.today if acting is not None and acting.enabled else None,
                               pa.needs_you_empty_line(state, unread))
    return say(pm.empty_line(line, pm.shows_analyze_button(state.building)))


def empty(env: Env, busy: bool, notes_view: Notes | None, log_open: bool) -> Empty:
    acting = env.store.acting.state
    on = acting is not None and acting.enabled
    return Empty(empty_line(env, busy), analyze_button(env, busy, False) if pm.shows_analyze_button(
        env.proactive.building) else None, account_buttons(env), account_name(env), log_button(env) if on else None,
        bool(on and log_open), log_rows(env, acting) if on else (), NO_LOG, notes_view)


# ---- The acting box --------------------------------------------------------------------------------

def log_button(env: Env) -> Btn:
    return Btn("log", label="Log", style="link", tip=LOG_TIP, spoken="What Harbor did lately",
               trail="chevron-up" if env.actions.show_acting_log else "chevron-down")


def ago(then: float, now: float) -> str:
    """How long ago, as a few short words."""
    seconds = max(0, now - then)
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        return f"{int(seconds // 60)} min ago"
    if seconds < 86400:
        return f"{int(seconds // 3600)} h ago"
    return f"{int(seconds // 86400)} d ago"


def log_rows(env: Env, state: Any) -> tuple[Log, ...]:
    out = []
    for item in state.recent[:5]:
        icon = "info" if item.check else "undo" if item.undone else "check"
        text = (f"May have added “{item.title}”: check {item.check}" if item.check
                else item.title + (" (undone)" if item.undone else ""))
        out.append(Log(icon, text, ago(item.at, env.now)))
    return tuple(out)


def added_row(env: Env, card: Any) -> Added:
    """One thing Harbor added, with its Undo."""
    fire = env.actions.fires.get(card.id)
    line = card.title + (" · " + card.when if card.when else "")
    method = card.action.method if card.action is not None else ""
    undo = card.action is not None and not pa.is_unconfirmed(fire)
    items = (compact_item(env, card, card.action, fire),) if undo else ()
    lines = [Line(fire.value, "bad")] if pa.is_failed(fire) else []
    if pa.is_unconfirmed(fire):
        lines.append(Line(say(fire.value), "warn"))
    return Added(Row(card.id, BriefReady.card_tag(method, False), line, "", card.why or card.title,
                     "Harbor added " + line, items, tuple(lines)))


def acting_box(env: Env, did: list[Any]) -> Acting | None:
    """The box while Let Harbor act for me is on; else only what Harbor did, each with its own Undo. (The Mac
    holds the box's room empty between launches; there is nothing to keep still here.)"""
    state = env.store.acting.state
    on = state is not None and state.enabled
    if not on and not did:
        return None
    from .ready_build import group_member
    added = []
    for card in did:
        if card.is_group:
            rows = pa.group_rows(card, env.actions.hidden)
            added.append(Added(None, tuple(group_member(env, m) for m in rows.members), tuple(rows.notes),
                               f"and {rows.more} more in the log" if rows.more > 0 else ""))
        else:
            added.append(added_row(env, card))
    if not on:
        return Acting(False, "", "", "", None, tuple(added), False, (), "", False)
    one = not env.side and len(did) == 1 and not did[0].is_group
    return Acting(True, f"· {state.today} today", state.brief_on, "\n".join(state.does), log_button(env), tuple(added),
                  env.actions.show_acting_log, log_rows(env, state), NO_LOG, one)
