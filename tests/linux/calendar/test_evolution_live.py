"""The calendars of a real Evolution Data Server, in the live job: its own processes on a private
bus and in a throwaway home, invented events put in with its own library, read by Harbor's helper."""
from __future__ import annotations

import json
import subprocess
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from service.providers.calendar import evolution
from service.providers.calendar.base import ProviderError
from tests.linux import harness

NY = ZoneInfo("America/New_York")

# Run by the system's Python, like the helper. Reads {"calendars": [...], "events": [...]}.
_FILL = r"""
import json, sys, time
import gi
gi.require_version("EDataServer", "1.2")
gi.require_version("ECal", "2.0")
from gi.repository import ECal, EDataServer, GLib, ICalGLib

asked = json.load(sys.stdin)
registry = EDataServer.SourceRegistry.new_sync(None)


def source(uid):
    for _ in range(200):                    # a new calendar is announced over the bus
        GLib.MainContext.default().iteration(False)
        if found := registry.ref_source(uid):
            return found
        time.sleep(0.05)
    raise SystemExit("the calendar never appeared: " + uid)


for made in asked.get("calendars", []):
    new = EDataServer.Source.new_with_uid(made["id"], None)
    new.set_display_name(made["name"])
    new.set_parent("local-stub")
    new.set_enabled(made.get("enabled", True))
    about = new.get_extension(EDataServer.SOURCE_EXTENSION_CALENDAR)
    about.set_backend_name("local")
    about.set_selected(made.get("ticked", True))
    registry.commit_source_sync(new, None)
    source(made["id"])

clients = {}
for event in asked.get("events", []):
    uid = event["calendar"]
    if uid not in clients:
        clients[uid] = ECal.Client.connect_sync(source(uid), ECal.ClientSourceType.EVENTS, 15, None)
        zone = ICalGLib.Timezone.get_builtin_timezone("America/New_York")
        clients[uid].add_timezone_sync(zone, None)
    part = ICalGLib.Component.new_from_string(event["text"].replace("NEW-YORK", zone.get_tzid()))
    if event.get("one_of_them"):
        clients[uid].modify_object_sync(part, ECal.ObjModType.THIS, ECal.OperationFlags.NONE, None)
    else:
        clients[uid].create_object_sync(part, ECal.OperationFlags.NONE, None)
"""


def day(number: int) -> datetime:
    """That many days after the first Monday of the test's two weeks, at midnight in New York."""
    return datetime(2026, 3, 2, tzinfo=NY) + timedelta(days=number)      # the clocks change on the 8th


WINDOW = (day(0).timestamp(), day(14).timestamp())


def event(uid: str, title: str, *rows: str) -> str:
    return "\r\n".join(("BEGIN:VEVENT", f"UID:{uid}", "DTSTAMP:20260101T000000Z", f"SUMMARY:{title}", *rows,
                        "END:VEVENT", ""))


@pytest.fixture
def desktop(tmp_path, monkeypatch, request):
    """fill(calendars, events) for an empty Evolution Data Server that only this test can see."""
    harness.need("dbus-daemon", "gdbus")         # first, so nothing is run where there is no such desktop
    wants = subprocess.run([harness.SYSTEM_PYTHON, "-c", "import gi; gi.require_version('EDataServer', '1.2'); "
                            "gi.require_version('ECal', '2.0')"], capture_output=True).returncode
    if wants:
        (pytest.fail if harness.LIVE else pytest.skip)("not installed here: gir1.2-ecal-2.0")
    # Before the bus, which starts the calendar service and hands it this environment.
    for name, folder in {"HOME": "home", "XDG_CONFIG_HOME": "config", "XDG_DATA_HOME": "data",
                         "XDG_CACHE_HOME": "cache", "XDG_RUNTIME_DIR": "run"}.items():
        (tmp_path / folder).mkdir(mode=0o700)
        monkeypatch.setenv(name, str(tmp_path / folder))
    monkeypatch.setenv("GSETTINGS_BACKEND", "memory")
    request.getfixturevalue("session_bus")

    def fill(calendars=(), events=()):
        done = subprocess.run([harness.SYSTEM_PYTHON, "-c", _FILL], text=True, capture_output=True, timeout=90,
                              input=json.dumps({"calendars": list(calendars), "events": list(events)}))
        assert done.returncode == 0, done.stderr[-3000:]
    return fill


def provider() -> evolution.EvolutionProvider:
    return evolution.EvolutionProvider({"key": "k", "label": "This computer"})


def mine(snapshot) -> list[tuple[str, str]]:
    return sorted((datetime.fromtimestamp(row["when_ts"], NY).strftime("%m-%d %H:%M"), row["title"])
                  for row in snapshot.items)


async def test_what_evolution_keeps_is_what_harbor_reads(desktop):
    desktop([{"id": "cal-work", "name": "Work"}, {"id": "cal-unticked", "name": "Unticked", "ticked": False},
             {"id": "cal-off", "name": "Off", "enabled": False}],
            [{"calendar": "cal-work", "text": event("one", "Dentist", "DTSTART:20260303T150000Z", "DTEND:20260303T160000Z")},
             {"calendar": "cal-work", "text": event("late", "After the window", "DTSTART:20260501T150000Z",
                                                    "DTEND:20260501T160000Z")},
             # In the zone name Evolution itself writes, across the clock change.
             {"calendar": "cal-work", "text": event("week", "Choir", "DTSTART;TZID=NEW-YORK:20260304T180000",
                                                    "DTEND;TZID=NEW-YORK:20260304T190000", "RRULE:FREQ=DAILY;INTERVAL=5")},
             {"calendar": "cal-work", "one_of_them": True,
              "text": event("week", "Choir, early", "RECURRENCE-ID;TZID=NEW-YORK:20260309T180000",
                            "DTSTART;TZID=NEW-YORK:20260309T170000", "DTEND;TZID=NEW-YORK:20260309T180000")},
             {"calendar": "cal-unticked", "text": event("no", "Not shown", "DTSTART:20260303T150000Z",
                                                        "DTEND:20260303T160000Z")}])
    snapshot = await provider().read(*WINDOW)
    assert mine(snapshot) == [("03-03 10:00", "Dentist"), ("03-04 18:00", "Choir"),
                              ("03-09 17:00", "Choir, early"), ("03-14 18:00", "Choir")]
    names = {info.name for info in snapshot.calendars}
    assert any(name.startswith("Work") for name in names)
    assert not any(name.startswith(("Unticked", "Off")) for name in names)
    assert not any(name.startswith("Work") for name in snapshot.missing)
    assert {row["calendar_writable"] for row in snapshot.items} == {False}


async def test_a_whole_day_and_a_later_change(desktop):
    desktop([{"id": "cal-home", "name": "Home"}],
            [{"calendar": "cal-home", "text": event("trip", "Trip", "DTSTART;VALUE=DATE:20260305", "DTEND;VALUE=DATE:20260307")}])
    reader = provider()
    (trip,) = (await reader.read(*WINDOW)).items
    assert (trip["title"], trip["all_day"]) == ("Trip", True)
    found = await reader.find(trip["source_id"], trip["when_ts"])
    assert found.facts.title == "Trip" and found.writable is False
    desktop(events=[{"calendar": "cal-home", "text": event("new", "Lunch", "DTSTART:20260306T170000Z", "DTEND:20260306T180000Z")}])
    assert sorted(row["title"] for row in (await reader.read(*WINDOW)).items) == ["Lunch", "Trip"]


async def test_no_calendar_service_is_an_error_never_an_empty_calendar(desktop, monkeypatch):
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", "unix:path=/nonexistent/bus")
    started = time.monotonic()
    with pytest.raises(ProviderError):
        await provider().read(*WINDOW)
    assert time.monotonic() - started < 30
