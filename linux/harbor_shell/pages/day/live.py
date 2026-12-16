"""The one set of models the Brief and the Day share, joined to the running app.

Its timers are the main loop's own, not `ctx.after`: an Undo window must run out, and the day must keep
being read, while the page is hidden. No GTK here, so it can be imported without a display.
"""
from __future__ import annotations

import math
import time
from typing import Any, Callable

from ... import paths
from ...logic import problem_report
from ...logic.day_shared import TodayStore
from ...logic.problem_report import ReportDraft
from ...logic.day_study import StudyBriefCard
from ...logic.day_types import local_zone_name


def _version() -> str:
    """Harbor's version for a problem report, read when one opens (as Ask's report does)."""
    try:
        from ... import cli
        return cli.version(paths.layout())
    except Exception:  # noqa: BLE001 - a report without a version is still a report
        return "unknown"


class Timer:
    """Runs `fn` once after `seconds` on the main loop, unless cancelled."""

    def __init__(self, seconds: float, fn: Callable[[], Any]):
        from gi.repository import GLib

        self._glib, self._fn = GLib, fn
        self._id = GLib.timeout_add(max(0, math.ceil(seconds * 1000)), self._fire)

    def _fire(self) -> bool:
        self._id = 0
        self._fn()
        return False

    def cancel(self) -> None:
        if self._id:
            self._glib.source_remove(self._id)
            self._id = 0


class Live:
    """The store, and the page in front: notices and links go through its context."""

    def __init__(self, ctx: Any, **options: Any):
        self.ctx, self._badge = ctx, 0
        later = options.pop("later", Timer)
        # Report a problem with the Day's plan: a file the person saves and shares themselves, never sent.
        report = options.pop("report", None) or ReportDraft(lambda: self.store.changed(), version=_version)
        journal = options.pop("journal", None) or (
            lambda trace: problem_report.journal(trace, paths.data_root() / "diagnostics"))
        self.store = TodayStore(
            ctx.api, options.pop("now", time.time), options.pop("timezone", local_zone_name),
            # Once the card has thrown the page away (a reset), no timer of these models runs and nothing they
            # hold is written: the reset has deleted it.
            lambda seconds, fn: later(seconds, lambda: None if ended(ctx) else fn()), keep=lambda: not ended(ctx),
            # Nobody's key presses are read here: with neither page open the day is read every five minutes.
            idle=lambda: math.inf, open_url=self.open_url, open_calendar=lambda: self.ctx.open("day"),
            notice=lambda text: self.ctx.notice(text, bad=True), setting=ctx.setting, save_setting=ctx.save_setting,
            report=report, journal=journal, **options)
        ctx.events.on("*", self.store.event)

    def keep_badge(self, ctx: Any) -> None:
        """The Day's number follows every read from now on, with neither page open too."""
        self.store.listen(lambda: self.tell_badge(ctx))
        self.tell_badge(ctx)
        self.store.start()

    def tell_badge(self, ctx: Any) -> None:
        count = self.store.badge
        if count != self._badge:
            self._badge = count
            ctx.badge(count)

    def open_url(self, url: str) -> None:
        """A link from a card. Harbor's own go to its Settings page; only web and mail links leave."""
        scheme, _, rest = url.partition(":")
        if scheme == "harbor-settings":
            self.ctx.open("settings", section=rest)
        elif scheme in ("https", "http", "mailto", "webcal"):
            self.ctx.open_uri(url)

    def open_app(self, kind: str) -> None:
        """The person's own "mail" or "messages" program, or a line saying there is none."""
        from gi.repository import Gio

        scheme, name = {"messages": ("sms", "messages"), "calendar": ("webcal", "calendar")}.get(kind, ("mailto", "mail"))
        app = Gio.AppInfo.get_default_for_uri_scheme(scheme)
        if app is None:
            self.ctx.notice(f"No {name} app is set up on this computer.", bad=True)
            return
        try:
            app.launch([], None)
        except Exception:  # noqa: BLE001 - GLib.Error, whatever the desktop's reason
            self.ctx.notice(f"Couldn't open {app.get_name()}.", bad=True)

    def open_source(self, target: Any) -> None:
        """Where a mail or a text came from (`proactive_actions.open_source`)."""
        if target.kind == "url":
            self.open_url(target.url)
        else:
            self.open_app(target.kind)


# What the Mac calls "Review slides" and "Review (15 min)". A press starts work on the person's own
# Study key, so here the button says what it makes.
MAKE_CARDS = "Make flash cards"


def make_cards(ctx: Any, pages: list[Any], title: str) -> None:
    """Study makes flash cards from these slides, at once."""
    ctx.open("study", make="flashcards", pages=[{"source_id": p.source_id, "page": p.page} for p in pages],
             count=StudyBriefCard.review_count, title=title)


_live: Live | None = None


def live(ctx: Any) -> Live:
    """The app's shared models, made by whichever page opens first, and again by the first after a reset. A
    preview's or a test's context
    with `fixture_now` has its own, with its clock stopped there."""
    global _live
    if hasattr(ctx, "fixture_now"):
        if not hasattr(ctx, "fixture_live"):
            ctx.fixture_live = Live(ctx, now=lambda: ctx.fixture_now, timezone=lambda: ctx.fixture_zone,
                                    **getattr(ctx, "fixture_options", {}))
        return ctx.fixture_live
    if _live is not None and ended(_live.ctx):
        # Harbor was reset and its pages thrown away: what the old models hold goes with them, and they stop.
        _live.store.stop()
        _live = None
    if _live is None:
        _live = Live(ctx, home=paths.data_root())
    return _live


def ended(ctx: Any) -> bool:
    """Whether the card threw away the page `ctx` belongs to (card/context.py `end`): it sends and hears
    nothing more. Only an `over` that is exactly False means the page is still in use: one that is missing,
    any other value, or one that can't be read counts as thrown away (fail closed)."""
    try:
        return getattr(ctx.api, "over", None) is not False
    except Exception:  # noqa: BLE001
        return True
