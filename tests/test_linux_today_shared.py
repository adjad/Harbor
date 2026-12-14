"""The models the Brief and the Day share on Linux (logic/day_shared.py), joined together as the pages use
them, and 'Let Harbor act for me' (logic/proactive_acting.py)."""
from __future__ import annotations

import sys
from types import SimpleNamespace
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "linux"))

from harbor_shell.kit.fake import FakeApi, FakeContext  # noqa: E402
from harbor_shell.logic import proactive_actions as pa  # noqa: E402
from harbor_shell.logic.day_shared import ACTING_LAST_ON, NO_SUMMARY, TodayStore  # noqa: E402
from harbor_shell.logic.proactive_acting import NO_REPLY, PATH, ActForMe, ActForMeModel  # noqa: E402
from harbor_shell.pages.brief import preview  # noqa: E402
from harbor_shell.pages.day import live as live_module  # noqa: E402

NOW = preview.NOW


class Timers(list):
    def __call__(self, seconds, fn):
        entry = (seconds, fn)
        self.append(entry)
        return type("Timer", (), {"cancel": lambda _t: self.remove(entry) if entry in self else None})()


def make(day=None, **options):
    api = preview.FixtureApi(day or preview.plan(preview.proactive_state(), study=True))
    clock = [NOW]
    options.setdefault("keep", lambda: True)
    store = TodayStore(api, lambda: clock[0], lambda: preview.ZONE, Timers(), **options)
    store.clock = clock
    return store, api


def card(store, name):
    return next(c for c in store.brief_plan.workspace.proactive.cards if c.id == name)


# ---- reading

def test_opening_a_page_reads_the_day_and_says_the_person_is_back_once_a_minute():
    store, api = make()
    store.opened("brief")
    assert store.brief_plan is not None and store.badge > 0 and store.acting.state.enabled
    store.opened("day")
    assert len(api.sent("POST", "/assistant/proactive/return")) == 1
    store.clock[0] += 61
    store.opened("brief")
    assert len(api.sent("POST", "/assistant/proactive/return")) == 2


def test_a_change_is_read_only_while_a_page_is_open():
    store, api = make()
    store.opened("brief")
    reads = len(api.sent("GET", "/assistant/today"))
    store.closed("brief")
    store.clock[0] += 600
    store.event({"type": "changed"})
    assert len(api.sent("GET", "/assistant/today")) == reads
    store.opened("day")
    store.clock[0] += 600
    store.event({"type": "changed"})
    assert len(api.sent("GET", "/assistant/today")) > reads


def test_every_listener_hears_a_change_until_it_stops():
    store, _ = make()
    heard = []
    stop = store.listen(lambda: heard.append(1))
    store.changed()
    stop()
    stop()
    store.changed()
    assert heard == [1]


# ---- a card, from the click to the new plan

def test_firing_a_card_reads_the_day_again():
    store, api = make()
    store.opened("brief")
    reads, finished = len(api.sent("GET", "/assistant/today")), []
    store.actions.fire(card(store, "card-exam"), store.today, lambda: finished.append(1))
    # It says it is done for a moment, then goes.
    assert finished == [] and "card-exam" in store.actions.kept and isinstance(store.actions.fires["card-exam"], pa.FireDone)
    hide = store.later.pop()[1]
    hide()
    assert finished == [1] and len(api.sent("GET", "/assistant/today")) > reads
    assert "card-exam" in store.actions.hidden and not store.actions.kept


def test_a_to_do_put_on_the_day_is_marked():
    store, _ = make()
    store.opened("brief")
    todo = next(t for t in store.brief_plan.workspace.proactive.todos if t.can_add_to_day)
    store.actions.add_to_day(todo, store.today)
    assert store.actions.is_added_to_day(todo) and not store.actions.todo_busy


# ---- the summary

def test_composing_asks_once_and_keeps_the_saved_chat():
    store, api = make()
    store.opened("brief")
    api.reply("POST", "/assistant/daily_summary", {"text": preview.SUMMARY, "session_id": "chat-9"})
    store.feed.compose()
    assert store.shown_brief.text == preview.SUMMARY and store.brief_session == "chat-9"
    # A newer scheduled one takes its place, and is not that chat.
    store.event({"type": "daily_brief", "text": "Good evening.", "event_id": "e1", "created_at": NOW + 5})
    assert store.shown_brief.text == "Good evening." and store.brief_session == ""
    # The stream sends it again after a drop; an older one arrives late.
    assert not store.feed.event({"text": "Good evening.", "event_id": "e1", "created_at": NOW + 5})
    assert not store.feed.event({"text": "Old.", "event_id": "e0", "created_at": NOW - 5})
    assert store.shown_brief.text == "Good evening."


def test_a_summary_that_fails_says_so():
    said = []
    store, api = make(notice=said.append)
    for reply in ((None, 0), ({"text": ""}, 200), ({"detail": "x"}, 500)):
        api.reply("POST", "/assistant/daily_summary", *reply)
    for _ in range(3):
        store.feed.compose()
    assert said == [NO_SUMMARY] * 3 and not store.feed.composing and store.shown_brief is None


def test_the_brief_is_today_and_the_day_gets_its_day_back():
    store, _ = make()
    store.opened("day")
    assert store.brief_plan is not None
    tomorrow = NOW + 86400
    store.today.select_date(tomorrow)
    assert store.shown_brief is None
    # The plan held for today still shows while the Brief's own read is on its way.
    assert store.brief_plan is not None
    store.pin_to_today()
    assert store.today.is_showing_current_day
    store.restore_day()
    assert not store.today.is_showing_current_day


# ---- acting for you

def test_the_fixture_s_state_and_its_words():
    state = ActForMe.parse(preview.ACTING)
    assert state.brief_on == "Harbor is acting for you · 1 today" and state.line.startswith("On")
    assert "Harbor never sends anything by itself." in state.consent
    off = ActForMe.parse({"enabled": False, "does": ["adds dates"], "kinds": {"events": {"on": False, "ask": True}, "x": 3}})
    assert off.line.startswith("Off.") and "• adds dates" in off.consent and list(off.kinds) == ["events"]
    for broken in (None, [], {}, {"enabled": "yes"}):
        assert ActForMe.parse(broken) is None


def test_something_new_waits_for_its_own_yes():
    state = ActForMe.parse({"enabled": True, "does": ["a", "b"], "agreed": ["a"], "new": ["b"]})
    assert "one more action asks you first" in state.line and "Waiting for your yes:\n• b" in state.consent


def test_the_switch_shows_what_is_true_not_what_was_asked_for():
    api, saved = FakeApi(), []
    model = ActForMeModel(api, save_last_on=saved.append)
    api.reply("GET", PATH, {"enabled": False})
    model.refresh()
    api.reply("PUT", PATH, None, 0)
    told = []
    model.set(True, done=told.append)
    assert told == [NO_REPLY] and model.state.enabled is False and not model.pending and saved == []
    api.reply("PUT", PATH, {"enabled": True})
    model.set(True)
    model.set(True)
    assert model.state.enabled and saved == [True]


def test_a_second_press_while_one_is_on_its_way_does_nothing():
    api = FakeApi()
    api.reply("PUT", PATH, {"enabled": True})
    api.hold = True
    model = ActForMeModel(api)
    model.set(True)
    model.set(False)
    assert len(api.sent("PUT", PATH)) == 1
    api.flush()
    assert model.state.enabled and not model.pending


def test_a_kind_is_asked_about_only_while_it_is_off_and_not_put_aside():
    api = FakeApi()
    kind = pa.ActForConsent.kind("calendar_add", "Add Dinner to your calendar") or next(iter(pa.ConsentKind))
    for on, ask, want in ((False, True, kind), (True, True, None), (False, False, None)):
        model = ActForMeModel(api)
        api = model._api = FakeApi()
        api.reply("GET", PATH, {"enabled": True, "kinds": {kind.raw_value: {"on": on, "ask": ask}}})
        asked = []
        model.kind_to_ask("calendar_add", "Add Dinner to your calendar", asked.append)
        assert asked == [want if pa.ActForConsent.kind("calendar_add", "Add Dinner to your calendar") else None]


def test_the_last_yes_is_kept_between_launches():
    kept = {}
    store, _ = make(setting=lambda key, default: kept.get(key, default), save_setting=kept.__setitem__)
    assert not store.acting.last_known_on
    store.opened("brief")
    assert kept == {ACTING_LAST_ON: True}


# ---- links out

def test_harbor_s_own_links_open_settings_and_unknown_ones_go_nowhere():
    ctx = FakeContext()
    preview.use(ctx, preview.plan())
    ctx.fixture_options = {"later": Timers()}
    live = live_module.live(ctx)
    assert live_module.live(ctx) is live
    live.open_url("harbor-settings:mail")
    for url in ("https://mail.example/x", "file:///etc/passwd", "javascript:alert(1)", "mailto:a@b.example"):
        live.open_url(url)
    assert ctx.opened == [("settings", {"section": "mail"})]
    assert ctx.uris == ["https://mail.example/x", "mailto:a@b.example"]


# ---- the number beside Day

def test_the_days_number_is_kept_with_no_page_open():
    from harbor_shell.pages.day import PAGE
    ctx, timers, told = FakeContext(PAGE), Timers(), []
    preview.use(ctx, preview.plan(preview.proactive_state(), study=True))
    ctx.fixture_options = {"later": timers}
    ctx.badge = told.append
    ctx.start()
    store = live_module.live(ctx).store
    assert not ctx.visible and told == [store.badge] and store.badge > 0
    assert timers                                       # the next read is waiting
    store.changed()
    assert len(told) == 1                               # told again only when it changes


def test_a_start_before_the_service_has_a_day_shows_no_number():
    from harbor_shell.pages.day import PAGE
    ctx = FakeContext(PAGE)
    preview.use(ctx, preview.plan())
    ctx.fixture_options = {"later": Timers()}
    ctx.api.get = lambda path, body=None, done=None: done(0, None) if done else None
    ctx.start()
    assert ctx.count == 0 and ctx.notices == []


def test_a_reset_gives_the_new_pages_new_models(monkeypatch, tmp_path):
    """After a reset the card throws every page away (its context sends and hears nothing more) and makes them
    again: they must not get the old models, with the person's drafts and replies and a dead context."""
    from types import SimpleNamespace

    from harbor_shell import paths

    monkeypatch.setattr(paths, "data_root", lambda *_: tmp_path)
    monkeypatch.setattr(live_module, "_live", None)
    monkeypatch.setattr(live_module.Live, "__init__", lambda self, ctx, **_: setattr(self, "ctx", ctx) or setattr(
        self, "store", SimpleNamespace(stopped=False, stop=lambda: setattr(self.store, "stopped", True))))
    first, second = (SimpleNamespace(api=SimpleNamespace(over=False)) for _ in range(2))
    old = live_module.live(first)
    assert live_module.live(second) is old, "the Brief and the Day share one"
    first.api.over = True
    new = live_module.live(second)
    assert new is not old and new.ctx is second and old.store.stopped and not new.store.stopped
    assert live_module.live(first) is new


def test_after_a_reset_the_old_models_write_nothing_back(tmp_path):
    """A reset deletes Harbor's home while the old models still hold a snooze, an ignored plan and today's
    plan. Once the card has thrown their page away, nothing of that comes back: no file, no timer."""
    ctx, timers = FakeContext(), Timers()
    ctx.api.over = False
    old = live_module.Live(ctx, home=tmp_path, later=timers).store
    old.needs._store.save({"later:mail:t-1": NOW + 3600})
    old.ignored.add("plan-1")
    old.today._plan_cache.save('{"day": "2026-03-04"}')
    assert sorted(p.name for p in tmp_path.iterdir()) == ["brief-snoozed.json", "day-plan-cache.json",
                                                         "ignored-plans.json"]
    ran = []
    old.later(60, lambda: ran.append("timer"))
    for path in tmp_path.iterdir():                 # the reset
        path.unlink()
    ctx.api.over = True                             # card/context.py `end`

    old.needs._store.save({"later:mail:t-1": NOW + 3600, "later:mail:t-2": NOW + 7200})
    old.needs._store.save({})
    old.ignored.add("plan-2")
    old.today._plan_cache.save('{"day": "2026-03-04"}')
    for _seconds, fn in list(timers):
        fn()
    assert list(tmp_path.iterdir()) == [] and ran == []

    again = FakeContext()
    again.api.over = False
    new = live_module.Live(again, home=tmp_path, later=Timers()).store
    assert new.needs._store.load() == {} and new.ignored.load() == set()


def test_a_store_has_to_be_told_what_ends_it(tmp_path):
    """No default that writes: building the store without `keep` is refused."""
    api = preview.FixtureApi(preview.plan(preview.proactive_state(), study=True))
    with pytest.raises(TypeError):
        TodayStore(api, lambda: NOW, lambda: preview.ZONE, Timers(), home=tmp_path)


def test_a_context_whose_end_cant_be_read_writes_nothing(tmp_path):
    """`ended(ctx)` reads ctx.api.over; one that raises counts as ended (logic/reset_guard)."""
    ctx = FakeContext()
    ctx.api.over = False
    timers = Timers()
    store = live_module.Live(ctx, home=tmp_path, later=timers).store

    class Unreadable(type(ctx.api)):                # only this one api; shell's FakeApi is left alone
        @property
        def over(self):
            raise RuntimeError("can't tell")

    ctx.api.__class__ = Unreadable
    store.needs._store.save({"later:mail:t-1": NOW + 3600})
    store.ignored.add("plan-1")
    store.today._plan_cache.save('{"day": "2026-03-04"}')
    ran = []
    store.later(60, lambda: ran.append("timer"))
    for _seconds, fn in list(timers):
        fn()
    assert list(tmp_path.iterdir()) == [] and ran == [] and live_module.ended(ctx)


def test_a_context_with_no_over_at_all_counts_as_ended(tmp_path):
    """Only an `over` that is exactly False means the page is in use: shell's FakeApi has none."""
    assert live_module.ended(SimpleNamespace(api=SimpleNamespace()))
    assert live_module.ended(SimpleNamespace(api=SimpleNamespace(over=None)))
    assert not live_module.ended(SimpleNamespace(api=SimpleNamespace(over=False)))
    ctx = FakeContext()
    assert not hasattr(ctx.api, "over")
    timers = Timers()
    store = live_module.Live(ctx, home=tmp_path, later=timers).store
    store.needs._store.save({"later:mail:t-1": NOW + 3600})
    store.ignored.add("plan-1")
    store.today._plan_cache.save('{"day": "2026-03-04"}')
    ran = []
    store.later(60, lambda: ran.append("timer"))
    for _seconds, fn in list(timers):
        fn()
    assert list(tmp_path.iterdir()) == [] and ran == []


def test_nothing_waits_on_a_read_the_reset_cut_off(monkeypatch, tmp_path):
    """A read is out when Harbor is reset, and its answer never comes (the card drops it). Only the thrown-away
    page was waiting on it: the next page gets its own models, and their reads finish."""
    monkeypatch.setattr(live_module.paths, "data_root", lambda: tmp_path)
    monkeypatch.setattr(live_module, "Timer", Timers())     # no display here: timers wait, unrun
    first = FakeContext()
    preview.use(first, preview.plan(preview.proactive_state(), study=True))
    del first.fixture_now                           # the app's shared models, not a preview's
    first.api.hold = True                           # nothing answers
    monkeypatch.setattr(live_module, "_live", None)
    old = live_module.live(first)
    finished = []
    old.store.cards.refresh(force=True, done=lambda: finished.append("old"))
    first.api.over = True                           # the reset; the held answer is dropped
    second = FakeContext()
    preview.use(second, preview.plan(preview.proactive_state(), study=True))
    del second.fixture_now
    new = live_module.live(second)
    assert new is not old
    new.store.cards.refresh(force=True, done=lambda: finished.append("new"))
    assert finished == ["new"]
