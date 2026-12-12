"""The read-only Evolution calendars: the real helper over a pretend desktop library, and the
provider over a pretend helper. The real library has not been run by any test."""
from __future__ import annotations

import io
import json
import sys
import time
from datetime import datetime
from types import ModuleType, SimpleNamespace

import pytest

from service import hostplatform, paths
from service.linux import capabilities
from service.providers.calendar import accounts, eds_helper, evolution
from service.providers.calendar.base import NotWritten, ProviderError

START = datetime(2026, 12, 14, 9, 0).timestamp()
DAY = 86400


def vevent(uid, title, start=START, extra=""):
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(start))
    return f"BEGIN:VEVENT\r\nUID:{uid}\r\nSUMMARY:{title}\r\nDTSTART:{stamp}\r\nDURATION:PT1H\r\n{extra}END:VEVENT\r\n"


# -- the helper ------------------------------------------------------------------------

class Source:
    def __init__(self, uid, name, *, ticked=True, enabled=True, parent=None, fails=False):
        self.uid, self.name, self.ticked, self.enabled, self.parent, self.fails = uid, name, ticked, enabled, parent, fails

    get_uid = lambda self: self.uid                          # noqa: E731
    get_display_name = lambda self: self.name                # noqa: E731
    get_enabled = lambda self: self.enabled                  # noqa: E731
    get_parent = lambda self: self.parent                    # noqa: E731
    get_extension = lambda self, name: SimpleNamespace(get_selected=lambda: self.ticked)   # noqa: E731


def run_helper(monkeypatch, request, sources=None, asked=None):
    if sources is None:
        monkeypatch.setitem(sys.modules, "gi", None)         # not installed
    else:
        registry = SimpleNamespace(list_sources=lambda kind: [s for s in sources if s.uid != "acct"],
                                   ref_source=lambda uid: next((s for s in sources if s.uid == uid), None))
        eds = SimpleNamespace(SOURCE_EXTENSION_CALENDAR="Calendar",
                              SourceRegistry=SimpleNamespace(new_sync=lambda _: registry))

        def connect(source, kind, seconds, _):
            if source.fails:
                raise RuntimeError("the title of a private event")
            return SimpleNamespace(
                get_backend_property_sync=lambda name, _: (True, "sam@example.org"),
                get_object_list_sync=lambda query, _: (asked.append(query) if asked is not None else None) or (
                    True, [SimpleNamespace(as_ical_string=lambda: vevent("u1", "Dentist"))]))
        ecal = SimpleNamespace(Client=SimpleNamespace(connect_sync=connect),
                               ClientSourceType=SimpleNamespace(EVENTS=0))
        gi, repository = ModuleType("gi"), ModuleType("gi.repository")
        gi.require_version = lambda *_: None
        repository.ECal, repository.EDataServer = ecal, eds
        monkeypatch.setitem(sys.modules, "gi", gi)
        monkeypatch.setitem(sys.modules, "gi.repository", repository)
    out = io.StringIO()
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(request)))
    monkeypatch.setattr(sys, "stdout", out)
    eds_helper.main()
    return json.loads(out.getvalue())


def test_the_helper_reads_only_the_calendars_that_are_on_and_names_no_error(monkeypatch):
    asked = []
    said = run_helper(monkeypatch, {"do": "read", "start": 0, "end": DAY}, [
        Source("acct", "sam@example.org"), Source("a", "Personal", parent="acct"), Source("b", "Work", fails=True),
        Source("c", "Hidden", ticked=False), Source("d", "Off", enabled=False)], asked)
    first, second = said["calendars"]
    assert (first["id"], first["owner"], first["me"], len(first["events"])) == ("a", "sam@example.org", "sam@example.org", 1)
    assert second == {"id": "b", "name": "Work", "owner": "", "me": "", "failed": True}
    assert asked == ['(occur-in-time-range? (make-time "19700101T000000Z") (make-time "19700102T000000Z"))']


def test_a_desktop_without_the_library_says_so(monkeypatch):
    assert run_helper(monkeypatch, {"do": "calendars"}) == {"ok": False, "why": "missing"}


# -- the provider ----------------------------------------------------------------------

@pytest.fixture
def helper(monkeypatch, tmp_path):
    """A pretend helper, run as a real process by this Python."""
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setattr(paths, "MOE_DIR", tmp_path)
    monkeypatch.setattr(accounts, "_made", {})
    monkeypatch.setattr(capabilities, "_tasks", [])
    monkeypatch.setattr(evolution, "SYSTEM_PYTHON", sys.executable)
    script = tmp_path / "helper.py"
    monkeypatch.setattr(evolution, "HELPER", script)

    def says(body, before=""):
        script.write_text("import json, os, sys, time\nrequest = json.load(sys.stdin)\n" + before
                          + f"\nsys.stdout.write({json.dumps(body)!r})\n")
    return says


def answer(*calendars):
    return {"ok": True, "calendars": [{"name": "Personal", "owner": "Nextcloud", "me": "sam@example.org", **c}
                                      for c in calendars]}


def provider():
    return evolution.EvolutionProvider({"key": "k", "label": "This computer"})


async def test_its_events_read_like_any_other_calendar_s(helper):
    declined = ("ATTENDEE;PARTSTAT=DECLINED:mailto:sam@example.org\r\nORGANIZER:mailto:kim@example.org\r\n")
    weekly = vevent("w", "Choir", extra="RRULE:FREQ=WEEKLY\r\n")
    moved = vevent("w", "Choir, late", START + 7 * DAY + 3600,
                   extra="RECURRENCE-ID:" + time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(START + 7 * DAY)) + "\r\n")
    helper(answer({"id": "a", "events": [vevent("u", "Dentist"), weekly, moved, vevent("n", "Not going", extra=declined)]},
                  {"id": "b", "name": "Broken", "owner": "", "failed": True}))
    snapshot = await provider().read(START - DAY, START + 9 * DAY)
    assert sorted((r["title"], round((r["when_ts"] - START) / 3600)) for r in snapshot.items) == [
        ("Choir", 0), ("Choir, late", 7 * 24 + 1), ("Dentist", 0)]
    assert snapshot.missing == ["Broken"] and snapshot.calendars[0].name == "Personal (Nextcloud)"
    row = next(r for r in snapshot.items if r["title"] == "Dentist")
    assert row["source_id"].startswith("eds:k:") and row["calendar_writable"] is False
    found = await provider().find(row["source_id"], row["when_ts"])
    assert found.facts.title == "Dentist" and not found.writable
    with pytest.raises(NotWritten):
        await provider().remove(found)


async def test_harbor_s_own_settings_do_not_reach_the_helper(helper, monkeypatch, tmp_path):
    monkeypatch.setenv("LD_LIBRARY_PATH", "/opt/harbor/lib")
    monkeypatch.setenv("SOME_TOKEN", "invented")
    helper(answer({"id": "a"}), f"open({str(tmp_path / 'env')!r}, 'w').write(' '.join(os.environ))")
    await provider().calendars()
    seen = (tmp_path / "env").read_text().split()
    assert "HOME" in seen and not {"LD_LIBRARY_PATH", "SOME_TOKEN", "PYTHONPATH"} & set(seen)


@pytest.mark.parametrize("body, before, kind", [
    ({"ok": False, "why": "missing"}, "", evolution.UNAVAILABLE), ({"ok": False, "why": "failed"}, "", ""),
    ([1], "", ""), ({"ok": True}, "", ""), ({}, "sys.exit(3)", ""), ({}, "time.sleep(60)", "")])
async def test_a_helper_that_fails_is_an_error_never_an_empty_calendar(helper, monkeypatch, body, before, kind):
    monkeypatch.setattr(evolution, "_SECONDS", 1.5)
    helper(body, before)
    with pytest.raises(ProviderError) as caught:
        await provider().read(START, START + DAY)
    assert (caught.value.kind or "") == kind


async def test_it_is_off_until_turned_on_and_keeps_no_password(helper):
    assert accounts.saved() == []
    helper({"ok": False, "why": "missing"})
    with pytest.raises(accounts.AccountError, match="isn't installed"):
        await accounts.connect_evolution()
    helper(answer({"id": "a"}))
    await accounts.connect_evolution()
    (made,) = [p for p in accounts.providers() if p.kind == "eds"]
    assert made.writes is False
    assert await accounts.disconnect(made.key) and accounts.saved() == []
