"""route_to_arrive on Linux: the deadline less the drive without traffic. The mapping service
is canned; nothing is asked over the network."""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

import service.tools  # noqa: F401 - registers every built-in tool
from service import hostplatform
from service.linux.features import calendar as feature
from service.providers.calendar import tools as calendar_tools
from service.tools import maps_travel as M
from service.tools.registry import REGISTRY
from service.tools.short_descriptions import SHORT

ZONE = "Europe/Berlin"
NOW = datetime(2026, 12, 14, 8, 0, tzinfo=ZoneInfo(ZONE))


@pytest.fixture(autouse=True)
def linux(monkeypatch):
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setattr(M, "_arrival_now", lambda: NOW)
    undo = calendar_tools.install()
    yield
    undo()


@pytest.fixture
def maps(monkeypatch):
    held = {"asked": [], "route": {"distance": 41000, "duration": 2730.4}}

    async def get(url, *, params=None):
        held["asked"].append(url if "osrm" in url else params["q"])
        if "osrm" in url:
            return {"routes": [held["route"]] if held["route"] else []}
        return [{"lat": "52.5", "lon": "13.4", "display_name": params["q"] + ", Berlin"}]
    monkeypatch.setattr(M, "_get", get)
    monkeypatch.setattr(M, "_last_geocode", -10.0)

    async def no_wait(_seconds):
        return None
    monkeypatch.setattr(M.asyncio, "sleep", no_wait)
    return held


async def ask(**more):
    args = {"destination": "Harbour Street 1", "arrive_by": "2026-12-14T11:00:00", "timezone": ZONE,
            "origin": "Mill Lane 2", **more}
    return await REGISTRY["route_to_arrive"].func(**args)


async def test_the_time_to_leave_is_rounded_to_the_safe_side_and_names_what_it_leaves_out(maps):
    said = await ask(buffer_minutes=10)
    assert "leave by 2026-12-14 10:04 CET at the latest" in said       # 10:50 less 45 min 30 s
    assert "traffic is not included" in said and "OpenStreetMap" in said
    assert "Apple" not in said and len(maps["asked"]) == 3


@pytest.mark.parametrize("origin", ["", "home"])
async def test_no_starting_address_is_asked_for_and_never_guessed(maps, origin):
    assert (await ask(origin=origin)).startswith("(ask the user for the") and maps["asked"] == []


async def test_too_late_is_said(maps):
    assert "too late to arrive by 2026-12-14 08:30" in await ask(arrive_by="2026-12-14T08:30:00")


@pytest.mark.parametrize("route", [None, {"distance": 1}, {"duration": "soon"}, {"duration": float("nan")}])
async def test_no_usable_drive_gives_no_time(maps, route):
    maps["route"] = route
    assert "leave by" not in await ask()


async def test_travel_time_gives_the_same_drive(maps):
    assert "by car: 46 min, 25.5 mi (41.0 km)" in await REGISTRY["travel_time"].func("Mill Lane 2", "Harbour Street 1")


def test_it_needs_no_account_and_promises_no_traffic():
    assert feature.tools()["route_to_arrive"] == ""
    for text in (REGISTRY["route_to_arrive"].description, SHORT["route_to_arrive"], REGISTRY["travel_time"].description):
        assert "Apple" not in text and "ETA" not in text


async def test_the_mac_answers_as_before(monkeypatch, maps):
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    assert "no ETA provider is connected" in await ask() and maps["asked"] == []
