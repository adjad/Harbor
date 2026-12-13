"""The Brief: the date, what needs you and what is on your plate, always for today.

The service's engine sends cards, so the page is READY FOR YOU beside YOUR LISTS; from a service
without one it is the sentence, the four tiles and the Top 3 (`tiles.py`).
"""
from __future__ import annotations

from typing import Any, Callable

from gi.repository import GLib, Gtk

from ...kit import theme, tokens, widgets as w
from ...logic.brief_content import BriefContent
from ...logic.brief_summary import BriefPlate
from ..day.live import live
from . import present
from .layout import Columns
from .lists import ListsZone, attention_foot
from .ready import FoundSection, ReadyPanel
from .tiles import Tiles

ZONE_GAP = 28


def css(t: tokens.Tokens) -> str:
    white = lambda alpha: f"rgba(255,255,255,{alpha})"  # noqa: E731
    return f"""
.brief-row {{ padding: 4px 6px; }}
.brief-struck {{ text-decoration: line-through; }}
.h-button.brief-quiet {{ color: {t.muted}; }}
.h-button.brief-quiet:hover {{ color: {t.primary}; }}
.h-button.brief-tile {{ border-radius: 8px; padding: 7px 10px; background-color: {t.chip_fill};
  box-shadow: inset 0 0 0 1px {t.chip_stroke}; }}
.h-button.brief-tile:hover {{ background-color: {t.hover_fill}; }}
.h-button.brief-tile.open {{ background-color: {white(0.14)}; box-shadow: inset 0 0 0 1px {white(0.32)}; }}
"""


class BriefPage(Gtk.Box):
    def __init__(self, ctx: Any):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        theme.add_css("brief", css)
        self.ctx, self.live = ctx, live(ctx)
        self.store = self.live.store
        self._drawing = 0
        self._polling: Callable[[], None] | None = None
        self._arranged: Any = None
        self._statuses: list[present.Status] | None = None

        self.date = w.heading("", "title")
        self.updated = w.label("", "body", tone="muted", wrap=False)
        self.refresh = w.icon_button("refresh", present.REFRESH_TIP, self._refresh)
        self.status = w.vbox(spacing=8)
        self.body = w.vbox(spacing=12)
        self.ready = ReadyPanel(ctx, self.live)
        self.lists = ListsZone(ctx, self.live)
        self.tiles = Tiles(ctx, self.live)
        self.found = FoundSection(self.ready.presenter)
        self.foot = w.label("", "chip", tone="muted", wrap=False, align="right")
        self.cloud = w.label("", "caption", tone="muted")          # present.cloud_note
        self.cloud.set_visible(False)
        w.pack(self, w.hbox(self.date, w.spacer(), self.updated, self.refresh), self.status, self.body, self.cloud)

        self.store.listen(self._changed)
        theme.on_change(self._changed)
        ctx.on_show(self._show)
        ctx.on_hide(lambda: self.store.closed("brief"))
        ctx.on_wide(lambda _wide: self.draw())

    # ---- when to draw

    def _changed(self) -> None:
        """One redraw for a burst of changes, and none while the page is hidden: showing it draws."""
        if self.ctx.visible and not self._drawing:
            self._drawing = GLib.idle_add(self._draw_soon)

    def _draw_soon(self) -> bool:
        self._drawing = 0
        if self.ctx.visible:
            self.draw()
        return False

    def _show(self) -> None:
        self.live.ctx = self.ctx
        self.store.pin_to_today()
        self.store.opened("brief")
        self._polling = None
        self.draw()
        self._tick()
        self._read_schedule()
        self._read_cloud()

    def _read_cloud(self) -> None:
        """Whether a cloud model does everything, asked each time the page is shown: the footnote says so."""
        def answer(status: int, data: Any) -> None:
            note = present.cloud_note(data) if 200 <= status < 300 else None
            self.cloud.set_text(note or "")
            self.cloud.set_visible(note is not None)
        self.ctx.api.get(present.CLOUD_PATH, None, answer)

    def _tick(self) -> None:
        """Times, "Later" and what is left of the day are read again on each minute."""
        self.ctx.after(60 - self.store.now() % 60, lambda: (self._changed(), self._tick()))

    def _read_schedule(self) -> None:
        """While today has no summary: when it comes, and whether the first one is being built."""
        today = self.store.today
        if today.is_showing_current_day and self.store.shown_brief is None:
            today.refresh_brief_schedule(lambda _job: self._changed())
        schedule = today.brief_schedule
        self.ctx.after(20 if schedule is not None and schedule.building_first else 120, self._read_schedule)

    def _follow(self) -> None:
        """While the engine reads, its progress is followed every two seconds."""
        state = present.proactive_of(self.store)
        if state is None:
            return
        self.store.actions.settle_analyze(state)
        if self._polling is not None or not self.store.actions.should_poll(state):
            return

        def again() -> None:
            self._polling = None
            self.store.today.refresh(done=lambda _job: self._changed())
        self._polling = self.ctx.after(2, again)

    def _refresh(self) -> None:
        self.store.feed.compose()
        self.store.today.refresh()

    # ---- drawing

    def draw(self) -> None:
        store, head = self.store, present.header(self.store)
        self.date.set_text(head.title)
        self.updated.set_text(head.updated)
        self.refresh.set_icon("more" if head.refreshing else "refresh")
        self.refresh.set_sensitive(head.ready)
        self._draw_status(present.statuses(store))
        self.ctx.badge(0)

        plan, state = store.brief_plan, present.proactive_of(store)
        if plan is None:
            self._arrange("none", lambda: [w.button("Try again", store.today.refresh, "chip", icon_name="refresh",
                                                    tip="Reload your day")] if store.today.error else [],
                          bool(store.today.error))
            return
        setup = self._setup(plan, state)
        if state is None:
            content = BriefContent.make(plan, store.today, store.composed)
            self.tiles.update(content)
            self.found.update(plan.generated_at)
            self._arrange("tiles", lambda: [self._setup_row(setup), self.tiles, self.found, *self._tiles_foot()], setup)
            return
        wide = self.ctx.wide and BriefPlate.side_by_side(tokens.CARD_WIDTH_WIDE - 2 * tokens.CARD_PADDING,
                                                         theme.current().scale)
        self.ready.update(plan, wide)
        foot = present.foot(state)
        self.foot.set_text(foot[0] if foot else "")
        self.foot.set_tooltip_text(foot[1] if foot else None)
        if self.ready.emails_tab_shown:
            # The board takes the whole width: YOUR LISTS is Day's, so only the mail's own foot stays.
            below = present.attention_foot(store, state)
            self._arrange("emails", lambda: [self._setup_row(setup), self.ready, attention_foot(store, below)], (setup, below))
        else:
            self.lists.update(present.lists(store, plan, state, wide, theme.current().scale), state.owner_id)
            self._arrange("wide" if wide else "tall", lambda: [self._setup_row(setup), *(
                [Columns(self.ready, self.lists, ZONE_GAP)] if wide else [self.ready, w.divider(), self.lists]),
                self.foot if foot else None], (setup, bool(foot)))
        self._follow()

    def _draw_status(self, statuses: list[present.Status]) -> None:
        if statuses == self._statuses:
            return
        self._statuses = statuses
        w.clear(self.status)
        for status in statuses:
            line = (w.working(status.text) if status.kind == "working"
                    else w.label(status.text, "body", tone="bad" if status.kind == "bad" else "muted"))
            line.set_tooltip_text(status.help or None)
            self.status.append(line)
        self.status.set_visible(bool(statuses))

    def _arrange(self, name: str, parts: Callable[[], list[Any]], key: Any = None) -> None:
        """Puts the page's parts in place, only when which ones show, or where, has changed."""
        if self._arranged == (name, key):
            return
        self._arranged = (name, key)
        for part in (self.ready, self.lists, self.tiles, self.found, self.foot):
            if (parent := part.get_parent()) is not None:
                parent.remove(part)
        w.clear(self.body)
        w.pack(self.body, *parts())

    def _setup(self, plan: Any, state: Any) -> str | None:
        sources = present.coverage(plan)
        unread = state.unread_sources(sources) if state is not None else [s for s in sources if s.source in plan.unread_sources]
        return present.finish_setup(unread, self.ctx.setting("setupFinished", False) is True)

    def _setup_row(self, title: str | None) -> Gtk.Widget | None:
        return None if title is None else w.button(title, lambda: self.ctx.open("setup"), "chip", icon_name="shield",
                                                   trailing_icon="chevron-right", tip=present.FINISH_HELP)

    def _tiles_foot(self) -> list[Gtk.Widget]:
        def ask() -> None:
            # The summary's saved chat goes on only when that summary is the one on screen.
            session = self.store.brief_session
            if session:
                self.ctx.open("ask", session=session, title="Daily summary")
            elif (plan := self.store.brief_plan) is not None:
                self.ctx.open("ask", prompt=BriefContent.make(plan, self.store.today, self.store.composed).lede)

        return [w.hbox(w.button("Ask about this", ask, "chip", icon_name="message", tip="Continue from this in Ask"),
                       w.spacer(), w.button("See my day →", lambda: self.ctx.open("day"), "chip",
                                            tip="The rest of today, hour by hour"))]
