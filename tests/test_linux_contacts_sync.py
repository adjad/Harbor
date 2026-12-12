"""Joining every source into the contacts snapshot, and keeping it current
(service/providers/contacts/sync.py), plus the mail correspondents list (correspondents.py)."""
from __future__ import annotations

import asyncio
import json
import stat
import time

import httpx
import pytest

from service import gmail_source, paths
from service.providers.contacts import carddav, correspondents, google, store, sync
from service.providers.contacts.base import ContactSource, ContactsError, Person
from service.providers.contacts.sync import Sync, build_snapshot, resolve_handles
from service.tools import imessage_tools
from tests.fakes import carddav_server as fake


def run(coro):
    return asyncio.run(coro)


def P(name, phones=(), emails=(), source="x", **kw) -> Person:
    return Person(uid=name, source=source, name=name, phones=list(phones), emails=list(emails), **kw)


# --- the ContactsReader rules -----------------------------------------------------------------

def test_two_people_with_one_name_are_told_apart_and_one_person_saved_twice_is_not():
    mapping, shared, _ = resolve_handles([("Chris", ["+1 (555) 010-0142"], []),
                                          ("chris", ["555-010-0199"], ["chris@example.com"]),
                                          ("Dana Reyes", ["+15550100177"], [])])
    assert mapping["+1 (555) 010-0142"] == "Chris (…0142)"
    assert mapping["555-010-0199"] == "chris (…0199)" and mapping["chris@example.com"] == "chris (…0199)"
    assert mapping["+15550100177"] == "Dana Reyes" and shared == {}
    twice, _, labels = resolve_handles([("Chris", ["+1 (555) 010-0142"], []), ("Chris", ["555-010-0142"],
                                                                                ["chris@example.com"]),
                                        ("Chris", [], [])])
    assert len(twice) == 3 and set(twice.values()) == {"Chris"} and labels == {}


def test_same_last_digits_get_a_counter():
    mapping, _, _ = resolve_handles([("Sam", ["555-010-0142"], []), ("Sam", ["555-020-0142"], [])])
    assert set(mapping.values()) == {"Sam (…0142)", "Sam (…0142 2)"}


def test_a_handle_two_people_hold_shows_both_and_other_country_codes_are_other_handles():
    mapping, shared, _ = resolve_handles([("Ann Lee", ["+1 (555) 010-0150"], []),
                                          ("Bob Lee", ["555-010-0150"], ["bob@example.com"]),
                                          ("Cy Ng", ["+44 20 7946 0958"], []), ("Di Ng", ["+1 207 946 0958"], [])])
    assert mapping["+1 (555) 010-0150"] == mapping["555-010-0150"] == "Ann Lee / Bob Lee"
    assert shared["555-010-0150"] == ["Ann Lee", "Bob Lee"] and mapping["bob@example.com"] == "Bob Lee"
    assert len(shared) == 2 and mapping["+44 20 7946 0958"] == "Cy Ng" and mapping["+1 207 946 0958"] == "Di Ng"


def test_a_card_with_an_email_only_is_labelled_by_it():
    mapping, _, _ = resolve_handles([("Pat", [], ["pat@one.example"]), ("Pat", [], ["pat@two.example"])])
    assert mapping == {"pat@one.example": "Pat (pat@one.example)", "pat@two.example": "Pat (pat@two.example)"}


def test_the_union_of_two_sources_merges_one_person_and_the_snapshot_reads_back():
    google_card = P("Sam Lee", ["+1 555 010 0100"], ["sam@example.org"], source="google:a", birthday="05-17",
                    relations=["Spouse: Anna Lee"], nicknames=["Sammy"], organization="Acme", middle="J", given="Sam",
                    family="Lee")
    harbor_card = P("sam lee", ["(555) 010-0100"], [], source="harbor", birthday="05-17")
    other = P("Sam Lee", ["+1 555 010 0999"], [], source="carddav", birthday="09-01")
    body = build_snapshot([google_card, harbor_card, other])
    assert set(body["contacts"].values()) == {"Sam Lee (…0100)", "Sam Lee (…0999)"}
    # the first two share a number and a name: one person, so only the other card needed a label
    assert body["birthdays"] == {"05-17": ["Sam Lee"], "09-01": ["Sam Lee"]}
    label = body["contacts"]["+1 555 010 0100"]
    assert label == body["contacts"]["(555) 010-0100"] == "Sam Lee (…0100)"
    assert body["aliases"][label] == ["Sammy", "Acme", "Sam J Lee"]
    assert body["relations"][label] == ["Spouse: Anna Lee"]


def test_people_with_no_name_are_left_out_and_nameless_handles_are_not_kept():
    body = build_snapshot([P(""), P("Sam", ["ext"], ["a@example.org"]), P("Only Birthday", birthday="01-02")])
    assert body["contacts"] == {"a@example.org": "Sam"} and body["birthdays"] == {"01-02": ["Only Birthday"]}


def test_the_snapshot_is_accepted_by_the_real_apply_function(monkeypatch):
    monkeypatch.setattr(imessage_tools, "_contacts_revision", 40)
    monkeypatch.setattr(imessage_tools, "_contacts_applied_revision", 40)
    try:
        people = [P("Ann Lee", ["+1 555 010 0101"], birthday="05-17", nicknames=["Annie"]),
                  P("Ann Lee", ["+1 555 010 0202"]), P("Bob", ["555 010 0303"], relations=["Friend: Cy"])]
        holder = Sync(source_list=lambda: [FakeSource("one", people)])
        assert run(holder.refresh())["pushed"]
        assert imessage_tools.contacts_privacy_status() == {"revision": 41, "current": True}
        assert {m["name"] for m in imessage_tools.find_contacts("Ann")} == {"Ann Lee (…0101)", "Ann Lee (…0202)"}
        [bob] = imessage_tools.find_contacts("bob")
        assert bob["handles"] == ["555 010 0303"] and bob["relations"] == ["Friend: Cy"]
        assert imessage_tools.birthdays_raw() == {"05-17": ["Ann Lee"]}
        assert [m["name"] for m in imessage_tools.find_contacts("Annie")] == ["Ann Lee (…0101)"]
    finally:
        imessage_tools.clear_contacts()


# --- the rules for what is pushed -------------------------------------------------------------

class FakeSource(ContactSource):
    writable = False

    def __init__(self, source_id, people=None, title=""):
        self.id, self.title = source_id, title or source_id
        self.people, self.error, self.reads = people or [], None, 0

    async def read(self):
        self.reads += 1
        if self.error:
            raise self.error
        return list(self.people)


def pushing(sources, *, revision=0, clock=time.time):
    bodies: list[dict] = []
    state = {"rev": revision}

    def apply(body):
        bodies.append(json.loads(json.dumps(body)))
        if body["revision"] <= state["rev"]:
            return False
        state["rev"] = body["revision"]
        return True
    holder = Sync(apply=apply, source_list=lambda: sources, clock=clock)
    holder._current_revision = lambda: state["rev"]
    return holder, bodies


def test_the_revision_is_the_stored_one_plus_one_and_always_rises():
    source = FakeSource("a", [P("Ann", ["555 010 0101"])])
    holder, bodies = pushing([source], revision=41)
    for _ in range(3):
        assert run(holder.refresh())["pushed"]
    assert [b["revision"] for b in bodies] == [42, 43, 44]
    assert all(b["contacts_enabled"] is True and b["contacts_available"] is True for b in bodies)
    fresh, more = pushing([source], revision=44)                     # after a restart the stored one is read
    run(fresh.refresh())
    assert more[0]["revision"] == 45


def test_a_snapshot_the_service_ignores_is_reported_not_pushed():
    holder, bodies = pushing([FakeSource("a", [P("Ann", ["555 010 0101"])])], revision=10)
    holder._current_revision = lambda: 3                  # behind what the service applied: both tries are ignored
    assert not run(holder.refresh())["pushed"] and len(bodies) == 2 and bodies[1]["revision"] > bodies[0]["revision"]
    holder._current_revision = lambda: 10
    assert run(holder.refresh())["pushed"]


def test_an_empty_snapshot_is_pushed_only_when_every_source_answered_empty():
    a, b = FakeSource("a"), FakeSource("b")
    holder, bodies = pushing([a, b])
    assert run(holder.refresh())["pushed"] and bodies[0]["contacts"] == {} and bodies[0]["contacts_enabled"]
    bodies.clear()
    b.error = ContactsError("down", "unreachable")
    assert not run(holder.refresh())["pushed"] and bodies == []       # one failed, nothing known: not "empty"


def test_a_failed_source_never_clears_saved_contacts():
    a = FakeSource("a", [P("Ann", ["555 010 0101"])])
    b = FakeSource("b", [P("Bob", ["555 010 0202"])])
    holder, bodies = pushing([a, b])
    run(holder.refresh())
    assert set(bodies[-1]["contacts"].values()) == {"Ann", "Bob"}
    b.error = ContactsError("The server is down.", "unreachable")
    summary = run(holder.refresh())
    assert summary["pushed"] and set(bodies[-1]["contacts"].values()) == {"Ann", "Bob"}
    assert [s for s in summary["sources"] if s["id"] == "b"][0]["error"] == "The server is down."
    a.people = []                                                      # a answered, truly empty now: Bob stays
    run(holder.refresh())
    assert set(bodies[-1]["contacts"].values()) == {"Bob"}
    a.error = b.error
    run(holder.refresh())
    assert set(bodies[-1]["contacts"].values()) == {"Bob"}             # both failing: still the last good rows
    b.error = None
    b.people = []
    a.error = None
    run(holder.refresh())
    assert bodies[-1]["contacts"] == {}                                # both answered, both empty: now it clears


def test_a_failed_source_with_no_last_good_rows_contributes_nothing_after_a_restart():
    a = FakeSource("a", [P("Ann", ["555 010 0101"])])
    b = FakeSource("b", [P("Bob", ["555 010 0202"])])
    b.error = ContactsError("down", "unreachable")
    holder, bodies = pushing([a, b])
    assert run(holder.refresh())["pushed"]
    assert set(bodies[0]["contacts"].values()) == {"Ann"}
    a.error = b.error                                                  # nothing answered, nothing held
    restarted, again = pushing([a, b])
    assert not run(restarted.refresh())["pushed"] and again == []


def test_an_unexpected_exception_is_a_generic_sentence_and_keeps_the_last_good_rows():
    a = FakeSource("a", [P("Ann", ["555 010 0101"])])
    holder, bodies = pushing([a])
    run(holder.refresh())
    a.error = RuntimeError("password=hunter2 at 10.0.0.9")
    summary = run(holder.refresh())
    assert summary["pushed"] and set(bodies[-1]["contacts"].values()) == {"Ann"}
    assert "hunter2" not in json.dumps(summary) and summary["sources"][0]["error"] == "Harbor couldn't read this source."


def test_a_source_that_asked_to_slow_down_is_left_alone_until_then():
    now = [1000.0]
    a = FakeSource("a", [P("Ann", ["555 010 0101"])])
    holder, bodies = pushing([a], clock=lambda: now[0])
    run(holder.refresh())
    a.error = ContactsError("slow down", "rate_limited", 120)
    run(holder.refresh())
    a.reads = 0
    now[0] += 60
    run(holder.refresh())
    assert a.reads == 0 and set(bodies[-1]["contacts"].values()) == {"Ann"}
    now[0] += 61
    a.error = None
    run(holder.refresh())
    assert a.reads == 1


def test_with_no_source_enabled_the_snapshot_says_contacts_are_off():
    holder, bodies = pushing([])
    assert run(holder.refresh())["pushed"]
    assert bodies[0]["contacts_enabled"] is False and bodies[0]["contacts_available"] is False
    assert bodies[0]["contacts"] == {} and bodies[0]["revision"] == 1


def test_a_source_that_is_turned_off_or_removed_stops_contributing():
    a, b = FakeSource("a", [P("Ann", ["555 010 0101"])]), FakeSource("b", [P("Bob", ["555 010 0202"])])
    live = [a, b]
    holder, bodies = pushing(live)
    holder._source_list = lambda: list(live)
    run(holder.refresh())
    live.remove(b)
    run(holder.refresh())
    assert set(bodies[-1]["contacts"].values()) == {"Ann"}


def test_the_schedule_pushes_at_start_on_change_and_every_interval(monkeypatch):
    source = FakeSource("a", [P("Ann", ["555 010 0101"])])
    holder, bodies = pushing([source])

    async def scenario():
        monkeypatch.setattr(sync, "INTERVAL", 0.05)
        holder.start()
        for _ in range(100):
            if len(bodies) >= 2:
                break
            await asyncio.sleep(0.01)
        assert len(bodies) >= 2                                        # the first push, then the timer
        monkeypatch.setattr(sync, "INTERVAL", 60)
        await asyncio.sleep(0.12)
        before = len(bodies)
        await asyncio.to_thread(holder.notify_changed)                 # from another thread, as a tool does
        for _ in range(100):
            if len(bodies) > before:
                break
            await asyncio.sleep(0.01)
        assert len(bodies) > before
        holder.stop()
    asyncio.run(scenario())


def test_status_lists_each_source():
    a = FakeSource("a", [P("Ann", ["555 010 0101"])], "Phone")
    holder, _ = pushing([a])
    run(holder.refresh())
    [row] = holder.status()
    assert row["id"] == "a" and row["title"] == "Phone" and row["ok"] and row["count"] == 1 and row["last_ok"] > 0


# --- which sources there are ------------------------------------------------------------------

@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "MOE_DIR", tmp_path / "moe")
    monkeypatch.setattr(sync, "_instances", {})
    monkeypatch.setattr(gmail_source, "connected_accounts", lambda cfg=None: {})
    return tmp_path


def test_config_lists_sources_and_holds_no_password(home, monkeypatch):
    vault = fake.install_fake_secrets(monkeypatch)
    fake.connect(vault)
    folder = home / "phone"
    folder.mkdir()
    carddav_id = sync.add_carddav("https://dav.example.org/dav/", "sam", "Work")
    folder_id = sync.add_folder(str(folder), "Phone")
    assert carddav_id == "carddav:sam@dav.example.org"
    text = (home / "moe" / "contacts_sources.json").read_text()
    assert fake.PASSWORD not in text and "dav.example.org" in text
    assert stat.S_IMODE((home / "moe" / "contacts_sources.json").stat().st_mode) == 0o600
    assert [s.id for s in sync.sources()] == ["harbor", carddav_id, folder_id]
    sync.set_enabled(folder_id, False)
    sync.set_enabled("harbor", False)
    assert [s.id for s in sync.sources()] == [carddav_id]
    assert len(sync.sources(only_enabled=False)) == 3
    assert sync.remove(carddav_id) and not sync.remove(carddav_id)
    assert sync.sources() == []


def test_a_source_keeps_what_it_learned_between_calls(home):
    sync.add_carddav("https://dav.example.org/dav/", "sam")
    assert sync.sources()[1] is sync.sources()[1]


def test_unsafe_or_odd_accounts_are_refused_and_broken_entries_are_skipped(home):
    for url, user in [("http://dav.example.org/", "sam"), ("https://dav.example.org/", "a:b"),
                      ("https://dav.example.org/", ""), ("https://dav.example.org/", "sam\r\nx")]:
        with pytest.raises(ContactsError):
            sync.add_carddav(url, user)
    with pytest.raises(ContactsError):
        sync.add_folder(str(home / "nope"))
    (home / "moe").mkdir()
    (home / "moe" / "contacts_sources.json").write_text(json.dumps({"sources": {
        "x": {"kind": "carddav", "url": "http://evil.example.org/", "username": "sam"}, "y": "junk", "z": {"kind": "?"}}}))
    assert [s.id for s in sync.sources()] == ["harbor"]
    (home / "moe" / "contacts_sources.json").write_text("{not json")
    assert [s.id for s in sync.sources()] == ["harbor"]


def test_google_accounts_with_a_contacts_scope_are_sources(home, monkeypatch):
    monkeypatch.setattr(gmail_source, "connected_accounts", lambda cfg=None: {"a@example.org": {}, "b@example.org": {}})
    monkeypatch.setattr(gmail_source, "granted_scopes", lambda account, item=None: (
        {google.READ_SCOPES[0]} if account == "a@example.org" else {"https://www.googleapis.com/auth/gmail.readonly"}))
    assert [s.id for s in sync.sources()] == ["harbor", "google:a@example.org"]
    sync.set_enabled("google:a@example.org", False)
    assert [s.id for s in sync.sources()] == ["harbor"]


def test_connect_saves_the_password_proves_it_and_only_then_lists_the_account(home, monkeypatch):
    vault = fake.install_fake_secrets(monkeypatch)
    srv = fake.FakeCardDav()
    srv.put("a", fake.card("a", "Ann Lee", tel="555 0100"))
    real = carddav.CardDavSource
    monkeypatch.setattr(carddav, "CardDavSource", lambda url, user, title="": real(url, user, title=title,
                                                                                    transport=srv.transport()))
    with pytest.raises(ContactsError) as exc:
        run(sync.connect_carddav("https://dav.example.org/dav/", "sam", "wrong-password", "Work"))
    assert exc.value.kind == "signin_expired" and vault == {}
    assert not (home / "moe" / "contacts_sources.json").exists()
    source_id = run(sync.connect_carddav("https://dav.example.org/dav/", "sam", fake.PASSWORD, "Work"))
    assert vault == {("com.harbor.caldav", "carddav:sam@dav.example.org"): fake.PASSWORD}
    assert source_id in (home / "moe" / "contacts_sources.json").read_text()


def test_the_real_sources_and_the_harbor_store_feed_one_snapshot(home, monkeypatch):
    vault = fake.install_fake_secrets(monkeypatch)
    fake.connect(vault)
    srv = fake.FakeCardDav()
    srv.put("a", fake.card("a", "Ann Lee", tel="+1 555 010 0101"))
    real = carddav.CardDavSource
    monkeypatch.setattr(carddav, "CardDavSource", lambda url, user, title="": real(url, user, title=title,
                                                                                    transport=srv.transport()))
    sync.add_carddav("https://dav.example.org/dav/", "sam")
    run(store.StoreSource().create("Zed Local"))
    bodies = []
    holder = Sync(apply=lambda body: bodies.append(body) or True)
    holder._current_revision = lambda: 0
    assert run(holder.refresh())["pushed"]
    assert set(bodies[0]["contacts"].values()) == {"Ann Lee"}          # Zed has no number: no handle to map
    srv.fail_always["PROPFIND"] = (500, {})                            # the server goes down: Ann stays
    assert run(holder.refresh())["pushed"] and set(bodies[1]["contacts"].values()) == {"Ann Lee"}


# --- correspondents ----------------------------------------------------------------------------

MINE = {"me@example.org"}


def feed(monkeypatch, received=(), sent=()):
    monkeypatch.setattr(correspondents, "_received_rows", lambda: list(received))
    monkeypatch.setattr(correspondents, "_sent_rows", lambda: list(sent))


def test_correspondents_count_both_directions_and_skip_the_person_themselves(monkeypatch):
    feed(monkeypatch,
         received=[(100, "Sam Lee", "sam@example.org"), (300, "Sam L.", "SAM@example.org"), (50, "Me", "me@example.org")],
         sent=[(200, "Sam Lee <sam@example.org>, \"Dana, R.\" <dana@example.org>"), (10, "me@example.org")])
    found = {c.address: c for c in correspondents.correspondents(mine=MINE)}
    assert set(found) == {"sam@example.org", "dana@example.org"}
    sam = found["sam@example.org"]
    assert (sam.count, sam.last_seen, sam.sent_count, sam.name, sam.sent_name) == (3, 300, 1, "Sam L.", "Sam Lee")
    assert found["dana@example.org"].name == "Dana, R."


def test_a_name_dressed_as_an_address_is_dropped_and_never_makes_a_match(monkeypatch):
    feed(monkeypatch,
         received=[(100, "Dean <dean@school.edu>", "x@evil.example"), (101, "dean@school.edu", "y@evil.example")],
         sent=[(200, '"Dean <dean@school.edu>" <x@evil.example>'), (201, "Dean ＜dean@school.edu＞ <z@evil.example>")])
    found = {c.address: c for c in correspondents.correspondents(mine=MINE)}
    assert set(found) == {"x@evil.example", "y@evil.example"}      # the unparseable To entry names no one
    assert all(c.name == "" for c in found.values()) and "dean@school.edu" not in found
    assert correspondents.find("Dean", mine=MINE) == []


def test_find_only_answers_with_addresses_already_written_to_and_by_the_sent_name(monkeypatch):
    feed(monkeypatch,
         received=[(100, "Dana Reyes", "stranger@example.net"), (101, "Dana Reyes", "dana@example.org")],
         sent=[(200, "Dana R <dana@example.org>")])
    assert [c.address for c in correspondents.find("dana", mine=MINE)] == ["dana@example.org"]
    assert correspondents.find("Reyes", mine=MINE) == []              # a stranger's name for them is not theirs


def test_find_returns_every_match_so_the_caller_can_refuse_an_ambiguous_one(monkeypatch):
    feed(monkeypatch, sent=[(1, "Sam Lee <sam@one.example>"), (2, "Sam Lee <sam@two.example>"),
                            (3, "Sam <sam@three.example>"), (4, "Sammy Fox <fox@example.org>")])
    assert [c.address for c in correspondents.find("sam lee", mine=MINE)] == ["sam@one.example", "sam@two.example"]
    assert [c.address for c in correspondents.find("Sam", mine=MINE)] == ["sam@three.example"]     # exact tier wins
    assert {c.address for c in correspondents.find("sa", mine=MINE)} == {
        "sam@one.example", "sam@two.example", "sam@three.example", "fox@example.org"}
    assert correspondents.find("", mine=MINE) == [] and correspondents.find("nobody", mine=MINE) == []


def test_correspondents_are_not_part_of_the_snapshot(monkeypatch):
    feed(monkeypatch, sent=[(1, "Pat Stranger <pat@example.net>")])
    holder, bodies = pushing([FakeSource("a", [P("Ann", ["555 010 0101"])])])
    run(holder.refresh())
    assert "pat@example.net" not in json.dumps(bodies) and "Pat" not in json.dumps(bodies)


def test_it_reads_the_real_caches(monkeypatch):
    from service.providers.mail import publish
    from service.tools import email_tools
    line = "\x01".join(["H2", "1700000000", "R", "me@example.org", "me@example.org", "Ann Lee", "ann@example.org",
                        "<m1@example.org>", "Hello"])
    monkeypatch.setattr(email_tools, "_headers", line)
    monkeypatch.setattr(email_tools, "_history", "")
    monkeypatch.setattr(email_tools, "_raw_emails", "")
    monkeypatch.setattr(email_tools, "_HISTORY_PARSE", (None, []))
    row = {"ts": 1700000500, "to": "Ann Lee <ann@example.org>", "subject": "Re", "message_id": "", "in_reply_to": ""}
    monkeypatch.setattr(publish, "_sent", {"me@example.org": [row]})         # gmail_source hands this on: counted once
    monkeypatch.setattr(gmail_source, "sent_rows", lambda: [{**row, "account": "me@example.org"}])
    [ann] = correspondents.correspondents(mine=MINE)
    assert (ann.address, ann.name, ann.count, ann.sent_count) == ("ann@example.org", "Ann Lee", 2, 1)
    assert [c.address for c in correspondents.find("ann", mine=MINE)] == ["ann@example.org"]
