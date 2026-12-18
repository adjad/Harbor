"""Offline weather location checks; fake HTTP never reads a live provider."""
import asyncio
from copy import deepcopy
from datetime import datetime
from types import SimpleNamespace
from urllib.parse import unquote, urlparse

import pytest

from service.tools import web_tools
from service.tools import weather_places


def row(name, code, admin1, country, people, lat, lon):
    return {"name": name, "country_code": code, "admin1": admin1, "country": country, "population": people,
            "latitude": lat, "longitude": lon, "feature_code": "PPL"}


# Shapes and sizes as Open-Meteo's gazetteer gave them on 2026-12-17.
GAZETTEER = [
    row("San Francisco", "US", "California", "United States", 864816, 37.7749, -122.4194),
    row("San Francisco", "AR", "Cordoba", "Argentina", 59062, -31.428, -62.0827),
    row("Los Angeles", "US", "California", "United States", 3820914, 34.0522, -118.2437),
    row("Los Ángeles", "CL", "Biobio", "Chile", 125430, -37.4697, -72.3537),
    row("San Jose", "US", "California", "United States", 997368, 37.3394, -121.895),
    row("San José", "CR", "San José", "Costa Rica", 335007, 9.9333, -84.0833),
    row("Santa Cruz", "US", "California", "United States", 64220, 36.9741, -122.0308),
    row("Santa Cruz", "PH", "Laguna", "Philippines", 60620, 14.2814, 121.4161),
    row("Oakland", "US", "California", "United States", 419267, 37.8044, -122.2708),
    row("Oakland", "US", "New Jersey", "United States", 13165, 41.0132, -74.2643),
    row("Richmond", "US", "Virginia", "United States", 226610, 37.5538, -77.4603),
    row("Richmond", "CA", "British Columbia", "Canada", 209937, 49.17, -123.1368),
    row("Dublin", "IE", "Leinster", "Ireland", 1024027, 53.3331, -6.2489),
    row("Dublin", "US", "California", "United States", 57721, 37.7022, -121.9358),
    row("Dublin", "US", "Ohio", "United States", 45098, 40.0992, -83.1141),
    row("Paris", "FR", "Ile-de-France", "France", 2138551, 48.8534, 2.3488),
    row("Paris", "US", "Texas", "United States", 24782, 33.6609, -95.5555),
    row("Pune", "IN", "Maharashtra", "India", 3124458, 18.5196, 73.8554),
    row("Washington D.C.", "US", "District of Columbia", "United States", 689545, 38.8951, -77.0364),
    row("Washington", "GB", "England", "United Kingdom", 67085, 54.9, -1.5167),
    row("St Louis", "US", "Missouri", "United States", 279695, 38.6273, -90.1979),
    row("Port Washington", "US", "New York", "United States", 15846, 40.8257, -73.6982),
    row("California", "US", "Maryland", "United States", 11857, 38.3004, -76.5074),
    {**row("Chicago", "US", "Illinois", "United States", 0, 1.0, 1.0), "feature_code": "AIRP"},
]


def gazetteer(name):
    """The rows the live service would send: every entry sharing the name, accents aside."""
    want = weather_places.fold(name)
    return [r for r in GAZETTEER if weather_places.fold(r["name"]).removesuffix(" dc") == want]


def resolve(place, rows=gazetteer):
    async def search(name):
        return rows(name)
    return asyncio.run(weather_places.resolve(place, search))


SF_PATH, LA_PATH = "/37.7749,-122.4194", "/34.0522,-118.2437"


def area(city="San Francisco", region="California", country="United States"):
    return {key: [{"value": value}] for key, value in (
        ("areaName", city), ("region", region), ("country", country),
    )}


def payload(city="San Francisco", region="California", country="United States"):
    return {
        "nearest_area": [area(city, region, country)],
        "current_condition": [{"temp_F": "99", "temp_C": "37",
            "weatherDesc": [{"value": "Sunny"}], "FeelsLikeF": "98",
            "humidity": "20", "windspeedMiles": "5"}],
        "weather": [
            {"date": "2026-10-12", "maxtempF": "80", "mintempF": "60",
             "hourly": [{"weatherDesc": [{"value": "Sunny"}], "chanceofrain": "0"}]},
            {"date": "2026-10-13", "maxtempF": "70", "mintempF": "50",
             "hourly": [{"weatherDesc": [{"value": "Cloudy"}], "chanceofrain": "20"}]},
        ],
    }


@pytest.fixture(autouse=True)
def deny_live_weather(monkeypatch):
    async def denied(*args, **kwargs):
        pytest.fail("weather test attempted an unmocked HTTP request")
    monkeypatch.setattr(web_tools, "_yahoo_get", denied)


def fake_weather(monkeypatch, data, *, status=200):
    calls = []
    async def get(url):
        if "geocoding-api.open-meteo.com" in url:
            found = gazetteer(unquote(urlparse(url).query.rpartition("name=")[2]))
            return SimpleNamespace(status_code=200, json=lambda: {"results": found} if found else {})
        calls.append(url)
        return SimpleNamespace(status_code=status, json=lambda: deepcopy(data))
    monkeypatch.setattr(web_tools, "_yahoo_get", get)
    return calls


@pytest.mark.parametrize("query,label", [
    ("SF", "San Francisco, California"), ("S.F.", "San Francisco, California"),
    ("SF, CA.", "San Francisco, California"), ("LA", "Los Angeles, California"),
    ("LA, CA", "Los Angeles, California"), ("DC", "Washington D.C., District of Columbia"),
    ("Washington, DC", "Washington D.C., District of Columbia"),
    ("San Jose, Calif.", "San Jose, California"), ("San José, California", "San Jose, California"),
    ("  San   Jose , CA  ", "San Jose, California"), ("San Jose, CA, USA", "San Jose, California"),
    ("San Jose California", "San Jose, California"), ("dublin ca", "Dublin, California"),
    ("Dublin, OH", "Dublin, Ohio"), ("Los Angeles, CA 90001", "Los Angeles, California"),
    ("San Jose, Costa Rica", "San José, San José, Costa Rica"), ("Dublin, Ireland", "Dublin, Leinster"),
    ("Dublin", "Dublin, Leinster, Ireland"), ("Paris", "Paris, Ile-de-France"), ("Paris, TX", "Paris, Texas"),
    ("Paris TX", "Paris, Texas"), ("Pune", "Pune, Maharashtra, India"), ("Pune, IN", "Pune, Maharashtra, India"),
    ("Richmond, BC, Canada", "Richmond, British Columbia"), ("Richmond, CA", "Richmond, British Columbia"),
    ("St. Louis", "St Louis, Missouri"), ("Saint Louis, MO", "St Louis, Missouri"),
    ("Port Washington", "Port Washington, New York"), ("California, MD", "California, Maryland"),
    ("Washington, UK", "Washington, England"),
])
def test_a_place_anywhere_resolves_to_its_coordinates(query, label):
    if query == "Richmond, BC, Canada":          # an abbreviation the gazetteer doesn't list is not a conflict
        assert resolve(query).label.startswith(label)
        return
    found = resolve(query)
    assert found.label.startswith(label), found
    assert found.query == f"{found.point[0]},{found.point[1]}"


@pytest.mark.parametrize("query", ["Richmond", "San Jose", "Santa Cruz", "Springfield, Canada, US"])
def test_shared_names_ask_whoever_the_person_is(query):
    if query.startswith("Springfield"):
        twins = [row("Springfield", "US", s, "United States", n, la, lo) for s, n, la, lo in (
            ("Missouri", 170188, 37.2, -93.3), ("Massachusetts", 154341, 42.1, -72.6))]
        with pytest.raises(weather_places.PlaceQuestion):
            resolve("Springfield, US", lambda name: twins)
        return
    with pytest.raises(weather_places.PlaceQuestion):
        resolve(query)


@pytest.mark.parametrize("query", [
    "CA", "SC", "California", "CA,CA", "California,CA", "California, US", "Texas",
    "San Jose, CA, Canada", "San Francisco, California, Japan", "SF, CA!", "SF, Calif, Argentina",
])
def test_ambiguous_or_conflicting_locations_refuse_before_weather(query, monkeypatch):
    calls = fake_weather(monkeypatch, payload())
    result = asyncio.run(web_tools.get_weather(query))
    assert "ask" in result and "guess" in result and not calls


def test_no_state_or_city_is_special():
    """The lookup knows no home region: only what the gazetteer says, and the US state list."""
    import inspect
    source = inspect.getsource(weather_places.resolve) + inspect.getsource(weather_places.matches)
    assert "alifornia" not in source


@pytest.mark.parametrize("query,assumed", [
    ("Oakland", "Oakland, California"), ("Los Angeles", "Los Angeles, California"), ("Dublin", "Dublin, Ireland"),
    ("Pune", ""), ("Paris", ""), ("Oakland, CA", ""), ("Dublin, Ireland", ""),
])
def test_a_chosen_namesake_is_said_out_loud(query, assumed):
    assert resolve(query).assumed == assumed


def test_an_unreadable_gazetteer_falls_back_to_the_name_and_still_checks_the_state(monkeypatch):
    found = resolve("Dublin, CA", lambda name: None)
    assert (found.query, found.point, found.state) == ("Dublin,CA", None, "California")
    assert weather_places.matches(found, [area("Dublin", "California", "United States of America")])
    assert not weather_places.matches(found, [area("Dublin", "Leinster", "Ireland")])
    assert not weather_places.matches(found, [area("Pleasanton", "California", "United States of America")])
    assert resolve("Pune", lambda name: None) == weather_places.Place("Pune")


@pytest.mark.parametrize("query", ["", " ", "tomorrow", "next month"])
def test_missing_or_temporal_location_refuses_before_http(query):
    assert "ask the user" in asyncio.run(web_tools.get_weather(query))


def located(city, lat, lon, region="California", country="United States of America"):
    data = payload(city, region, country)
    data["nearest_area"][0].update(latitude=str(lat), longitude=str(lon))
    return data


@pytest.mark.parametrize("place", GAZETTEER[:-1], ids=lambda r: f"{r['name']}-{r['admin1']}")
def test_weather_is_asked_for_by_coordinates_and_names_the_place(place, monkeypatch):
    calls = fake_weather(monkeypatch, located(place["name"], place["latitude"], place["longitude"]))
    result = asyncio.run(web_tools.get_weather(f"{place['name'].replace('.', '')}, {place['admin1']}"))
    assert result.startswith(f"Weather for {place['name']}, {place['admin1']}, {place['country']}"), result
    assert "99°F" in result
    assert [unquote(urlparse(u).path) for u in calls] == [f"/{place['latitude']},{place['longitude']}"]


@pytest.mark.parametrize("lat,lon", [(-31.4, -62.08), ("nan", -122.4), (None, None), (37.7, "garbage")])
def test_a_provider_point_elsewhere_never_returns_numbers(lat, lon, monkeypatch):
    data = located("Other City", lat, lon)
    if lat is None:
        del data["nearest_area"][0]["latitude"], data["nearest_area"][0]["longitude"]
    fake_weather(monkeypatch, data)
    result = asyncio.run(web_tools.get_weather("San Francisco,CA"))
    assert "could not verify" in result
    assert "99" not in result and "80" not in result and "°" not in result


@pytest.mark.parametrize("bad_area", [
    {}, area(city=""), {"areaName": [{"value": 10}], **{k: v for k, v in area().items() if k != "areaName"}},
])
def test_missing_or_malformed_provider_identity_is_not_weather_evidence(bad_area, monkeypatch):
    data = payload()
    data["nearest_area"] = [bad_area]
    fake_weather(monkeypatch, data)
    result = asyncio.run(web_tools.get_weather("San Francisco,CA"))
    assert "could not verify" in result and "99" not in result


def test_multiple_provider_areas_are_ambiguous(monkeypatch):
    data = payload()
    data["nearest_area"].append(area())
    fake_weather(monkeypatch, data)
    assert "could not verify" in asyncio.run(web_tools.get_weather("SF"))


@pytest.mark.parametrize("query,city,country", [
    ("London", "London", "United Kingdom"),
    ("SFO", "San Francisco International Airport", "United States"),
    ("94568", "Dublin", "United States"),
])
def test_other_places_postcodes_and_airports_keep_the_existing_lookup(query, city, country, monkeypatch):
    calls = fake_weather(monkeypatch, payload(city, "Other Region", country))
    result = asyncio.run(web_tools.get_weather(query))
    assert f"Weather for {city}, Other Region, {country}" in result
    assert unquote(urlparse(calls[0]).path) == f"/{query}"


def test_tomorrow_uses_only_requested_forecast_and_requires_coverage(monkeypatch):
    from service.tools import timeranges
    real_resolve = timeranges.resolve_span
    monkeypatch.setattr(timeranges, "resolve_span", lambda p, **kw: real_resolve(p, now=datetime(2026, 10, 12, 9), **kw))
    fake_weather(monkeypatch, payload())
    result = asyncio.run(web_tools.get_weather("SF", period="tomorrow"))
    assert "2026-10-13" in result and "2026-10-12" not in result and "now:" not in result
    assert "70°F" in result and "99°F" not in result
    assert "does not cover" in asyncio.run(web_tools.get_weather("SF", period="this week"))
    assert "unsupported weather range" in asyncio.run(web_tools.get_weather("SF", period="nonsense range"))


@pytest.mark.parametrize("data", [{}, {"current_condition": [], "nearest_area": []},
                                       {"current_condition": ["wrong"], "nearest_area": [area()]},
                                       {**payload(), "weather": "wrong"},
                                       {**payload(), "weather": ["wrong"]}])
def test_malformed_http_payload_fails_without_numbers(data, monkeypatch):
    fake_weather(monkeypatch, data)
    result = asyncio.run(web_tools.get_weather("SF"))
    assert "unexpected shape" in result and "99" not in result


def test_http_error_and_fetch_failure_remain_honest(monkeypatch):
    calls = fake_weather(monkeypatch, payload(), status=503)
    result = asyncio.run(web_tools.get_weather("SF"))
    assert "HTTP 503" in result and "99" not in result and len(calls) == 1
    async def failed(url):
        return "(timed out reaching Yahoo Finance)"
    monkeypatch.setattr(web_tools, "_yahoo_get", failed)
    assert "weather service" in asyncio.run(web_tools.get_weather("SF"))


def dispatch_weather(**args):
    from service.tools.registry import get_tool, run_tool
    return asyncio.run(run_tool(get_tool("get_weather"), args))


@pytest.mark.parametrize("period", ["tonight", "tomorrow morning", "this evening",
    "today afternoon", "next weekend", "nonsense range"])
def test_unsupported_time_constraints_fail_before_http(period, monkeypatch):
    calls = fake_weather(monkeypatch, payload())
    result = dispatch_weather(location="SF", period=period)
    assert "unsupported weather range" in result and not calls


@pytest.mark.parametrize("location", ["Tokyo tomorrow morning", "Tokyo tonight",
    "London this evening", "Paris next weekend", "Tokyo morning",
    "Tokyo on 2026-10-12", "Tokyo at 6pm", "Tokyo 6p.m.", "Tokyo 18:00",
    "Tokyo next Friday", "Tokyo Friday", "Tokyo morning please", "Tokyo night",
    "Tokyo midday", "Tokyo overnight", "Tokyo weekend"])
def test_temporal_suffix_is_not_a_location(location, monkeypatch):
    calls = fake_weather(monkeypatch, payload("Tokyo", "Tokyo", "Japan"))
    result = dispatch_weather(location=location)
    assert "time" in result and not calls and "99°F" not in result


@pytest.mark.parametrize("target", ["temp_F", "temp_C", "FeelsLikeF", "humidity", "windspeedMiles",
                                     "maxtempF", "mintempF", "chanceofrain"])
@pytest.mark.parametrize("bad", ["NaN", "Infinity", "garbage", "2_0", True, {}, None])
def test_provider_numbers_are_validated_before_any_weather_output(target, bad, monkeypatch):
    data = payload()
    node = (data["current_condition"][0] if target in data["current_condition"][0]
            else data["weather"][0]["hourly"][0] if target == "chanceofrain"
            else data["weather"][0])
    node[target] = bad
    fake_weather(monkeypatch, data)
    result = dispatch_weather(location="SF")
    from service.tools.registry import classify_tool_outcome
    assert classify_tool_outcome("get_weather", result).status == "failed", result
    assert "°F" not in result and "chance of rain" not in result


@pytest.mark.parametrize("target,bad", [("humidity", -1), ("humidity", 101),
    ("chanceofrain", -1), ("chanceofrain", 101), ("windspeedMiles", -1)])
def test_provider_percentages_and_wind_have_valid_ranges(target, bad, monkeypatch):
    data = payload()
    node = data["weather"][0]["hourly"][0] if target == "chanceofrain" else data["current_condition"][0]
    node[target] = bad
    fake_weather(monkeypatch, data)
    assert dispatch_weather(location="SF").startswith("(error:")


@pytest.mark.parametrize("date", [None, 20261012, {}, "2026-02-30", "2026-1-2", "20261012", "NaN"])
def test_provider_dates_are_canonical_calendar_dates(date, monkeypatch):
    data = payload()
    data["weather"][0]["date"] = date
    fake_weather(monkeypatch, data)
    assert dispatch_weather(location="SF").startswith("(error:")


@pytest.mark.parametrize("kind", ["duplicate", "reversed", "gap"])
def test_provider_forecast_date_sequence_is_unambiguous(kind, monkeypatch):
    data = payload()
    if kind == "duplicate": data["weather"][1]["date"] = data["weather"][0]["date"]
    elif kind == "reversed": data["weather"].reverse()
    else: data["weather"][1]["date"] = "2026-10-14"
    fake_weather(monkeypatch, data)
    assert dispatch_weather(location="SF").startswith("(error:")


def test_missing_rain_is_unknown_and_forecast_uses_absolute_dates(monkeypatch):
    data = payload()
    del data["weather"][0]["hourly"][0]["chanceofrain"]
    fake_weather(monkeypatch, data)
    result = dispatch_weather(location="SF")
    assert "chance of rain unknown" in result and ", 0% chance of rain" not in result
    assert "forecast (2026-10-12)" in result and "forecast (2026-10-13)" in result
    assert "today (" not in result and "tomorrow (" not in result


@pytest.mark.parametrize("kind", ["empty", "too_many", "bad_hours", "bad_hour", "bad_high_low"])
def test_invalid_forecast_carriers_never_leak_current_numbers(kind, monkeypatch):
    data = payload()
    if kind == "empty": data["weather"] = []
    elif kind == "too_many": data["weather"] *= 2
    elif kind == "bad_hours": data["weather"][0]["hourly"] = "wrong"
    elif kind == "bad_hour": data["weather"][0]["hourly"] = ["wrong"]
    else: data["weather"][0]["mintempF"] = "81"
    fake_weather(monkeypatch, data)
    result = dispatch_weather(location="SF")
    assert result.startswith("(error:") and "99°F" not in result


def test_valid_signed_decimal_and_explicit_zero_measurements_are_preserved(monkeypatch):
    data = payload()
    data["current_condition"][0].update(temp_F=-4, temp_C="-20.0", humidity=0, windspeedMiles=0.5)
    fake_weather(monkeypatch, data)
    result = dispatch_weather(location="SF")
    from service.tools.registry import classify_tool_outcome
    assert classify_tool_outcome("get_weather", result).status == "succeeded", result
    assert "-4°F (-20.0°C)" in result and "humidity 0%" in result and "wind 0.5 mph" in result
    assert ", 0% chance of rain" in result


@pytest.mark.parametrize("kind", ["http", "shape", "identity", "fetch"])
def test_legacy_failure_controls_are_registry_failures(kind, monkeypatch):
    data = payload(city="Wrong" if kind == "identity" else "San Francisco")
    if kind == "shape": data = {}
    fake_weather(monkeypatch, data, status=503 if kind == "http" else 200)
    if kind == "fetch":
        async def failed(url): return "(timed out reaching Yahoo Finance)"
        monkeypatch.setattr(web_tools, "_yahoo_get", failed)
    from service.tools.registry import classify_tool_outcome
    assert classify_tool_outcome("get_weather", dispatch_weather(location="SF")).status == "failed"


def test_shifted_provider_start_date_is_never_labeled_today(monkeypatch):
    data = payload()
    data["weather"] = [data["weather"][1]]
    fake_weather(monkeypatch, data)
    result = dispatch_weather(location="SF")
    assert "forecast (2026-10-13)" in result and "today (" not in result


@pytest.mark.parametrize("period,day", [("today", "2026-10-12"), ("tomorrow", "2026-10-13"),
                                        ("2026-10-13", "2026-10-13")])
def test_requested_dates_are_preserved_through_registry_dispatch(period, day, monkeypatch):
    from service.tools import timeranges
    real_resolve = timeranges.resolve_span
    monkeypatch.setattr(timeranges, "resolve_span", lambda p, **kw: real_resolve(p, now=datetime(2026, 10, 12, 9), **kw))
    calls = fake_weather(monkeypatch, payload())
    result = dispatch_weather(location="SF", period=period)
    assert f"forecast ({day})" in result and "now:" not in result and len(calls) == 1


def test_missing_requested_date_never_returns_unrequested_numbers(monkeypatch):
    calls = fake_weather(monkeypatch, payload())
    result = dispatch_weather(location="SF", period="2026-10-14")
    assert result.startswith("(error:") and "does not cover" in result
    assert "99°F" not in result and "80°F" not in result and len(calls) == 1


@pytest.mark.parametrize("period", [
    "2026-10-12T18:00:00", "2026-10-12 18:00", "20261012T180000",
    "2026-10-12T18:00:00-07:00", "2026-10-12T18:00:00Z",
    "2026-10-12T00:00:00", "2026-10-12X18:00:00",
    "2026-W42-1T18:00:00", "2026-10-12+05:00",
    "2026-10-12T18:00:00.123456",
])
def test_iso_datetime_scope_is_rejected_before_http(period, monkeypatch):
    calls = fake_weather(monkeypatch, payload())
    result = dispatch_weather(location="SF", period=period)
    from service.tools.registry import classify_tool_outcome
    assert classify_tool_outcome("get_weather", result).status == "failed", result
    assert "unsupported weather range" in result and calls == []
    assert "°F" not in result and "chance of rain" not in result


@pytest.mark.parametrize("separator", [" and ", " to ", " through ", " thru ",
                                        " until ", " -- ", " : ", ".."])
@pytest.mark.parametrize("clock_first", [False, True])
def test_compound_datetime_scope_is_rejected_before_http(separator, clock_first, monkeypatch):
    date, clock = "2026-10-13", "2026-10-12T18:00:00-07:00"
    period = separator.join((clock, date) if clock_first else (date, clock))
    calls = fake_weather(monkeypatch, payload())
    result = dispatch_weather(location="SF", period=period)
    from service.tools.registry import classify_tool_outcome
    assert classify_tool_outcome("get_weather", result).status == "failed", result
    assert "unsupported weather range" in result and calls == []
    assert "°F" not in result and "chance of rain" not in result


@pytest.mark.parametrize("period,dates", [
    ("today", {"2026-10-12"}), ("tomorrow", {"2026-10-13"}),
    ("2026-10-12", {"2026-10-12"}), ("20261012", {"2026-10-12"}),
    ("today and tomorrow", {"2026-10-12", "2026-10-13"}),
])
def test_datetime_guard_preserves_existing_date_only_periods(period, dates, monkeypatch):
    from service.tools import timeranges
    real_resolve = timeranges.resolve_span
    monkeypatch.setattr(timeranges, "resolve_span", lambda p, **kw: real_resolve(p, now=datetime(2026, 10, 12, 9), **kw))
    calls = fake_weather(monkeypatch, payload())
    result = dispatch_weather(location="SF", period=period)
    from service.tools.registry import classify_tool_outcome
    assert classify_tool_outcome("get_weather", result).status == "succeeded", result
    assert calls and len(calls) == 1 and "now:" not in result
    assert {day for day in ("2026-10-12", "2026-10-13")
            if f"forecast ({day})" in result} == dates


@pytest.mark.parametrize("separator", [" and ", " to ", " through ", " thru ",
                                        " until ", " -- ", " : ", ".."])
def test_datetime_guard_preserves_existing_date_only_ranges(separator, monkeypatch):
    period = separator.join(("2026-10-12", "2026-10-13"))
    calls = fake_weather(monkeypatch, payload())
    result = dispatch_weather(location="SF", period=period)
    from service.tools.registry import classify_tool_outcome
    assert classify_tool_outcome("get_weather", result).status == "succeeded", result
    assert len(calls) == 1 and "now:" not in result
    assert "forecast (2026-10-12)" in result and "forecast (2026-10-13)" in result


@pytest.mark.parametrize("location", [
    "Tokyo 20261012T180000", "Tokyo 2026-W42-1T180000", "Tokyo at 1800",
    "Tokyo 20261012t180000", "Tokyo 2026W421T180000",
    "Tokyo 20261012X180000", "Tokyo 2026-W42-1X180000",
    "Tokyo 20261012T180000+0900", "Tokyo 2026-W42-1T180000+09:00",
    "Tokyo 20261012", "Tokyo 2026-W42-1", "Tokyo 2026W421",
    "Tokyo 20269999T180000", "Tokyo 2026-W99-9T180000",
    "Tokyo at 0000", "Tokyo at 2400", "Tokyo at 180000", "Tokyo at 999999",
])
def test_compact_temporal_location_constraint_is_rejected_before_fetch(location, monkeypatch):
    calls = fake_weather(monkeypatch, payload("Tokyo", "Tokyo", "Japan"))
    result = dispatch_weather(location=location)
    from service.tools.registry import classify_tool_outcome
    assert classify_tool_outcome("get_weather", result).status == "failed", result
    assert "time constraint" in result and calls == []
    assert "°F" not in result and "chance of rain" not in result


@pytest.mark.parametrize("location,city,region,country", [
    ("Tokyo", "Tokyo", "Tokyo", "Japan"),
    ("Tokyo, Japan", "Tokyo", "Tokyo", "Japan"),
    ("94568", "Dublin", "California", "United States"),
    ("01310930", "São Paulo", "São Paulo", "Brazil"),
    ("DUB", "Dublin", "Leinster", "Ireland"),
    ("Dublin, Ireland", "Dublin", "Leinster", "Ireland"),
    ("San José, Costa Rica", "San José", "San José", "Costa Rica"),
    ("SF", "San Francisco", "California", "United States"),
])
@pytest.mark.parametrize("period", ["", "2026-10-12", "20261012",
                                     "2026-10-12 through 2026-10-13"])
def test_compact_location_guard_preserves_city_and_date_arguments(location, city, region, country, period, monkeypatch):
    calls = fake_weather(monkeypatch, payload(city, region, country))
    result = dispatch_weather(location=location, period=period)
    from service.tools.registry import classify_tool_outcome
    assert classify_tool_outcome("get_weather", result).status == "succeeded", result
    assert len(calls) == 1 and f"Weather for {city}" in result
    assert "forecast (2026-10-12)" in result


# --- 1.4.0 smoke-test regressions ---------------------------------------------
# "what's the weather in Los Angeles right now?" sent location="Los Angeles
# right now" and showed "(error: weather time constraint ...)" as the reply;
# "what's the weather in Los Angeles?" showed "(error: no unambiguous location
# ...)". Both came from the direct read path, which has no model pass.

def la_payload():
    return payload("Los Angeles", "California", "United States of America")


async def _no_emit(event):
    pass


def run_read(prompt):
    from service.workflows.reads import compile_read, execute_read
    plan = compile_read(prompt)
    assert plan is not None, prompt
    return plan, asyncio.run(execute_read(plan, _no_emit))


@pytest.mark.parametrize("prompt", [
    "what's the weather in Los Angeles right now?",
    "what's the weather in Los Angeles?",
    "what's the weather in Los Angeles now",
    "weather in Los Angeles currently",
])
def test_smoke_prompts_read_los_angeles_current_conditions(prompt, monkeypatch):
    calls = fake_weather(monkeypatch, la_payload())
    plan, result = run_read(prompt)
    assert plan[0] == [("get_weather", {"location": "Los Angeles", "period": ""})]
    assert result.status == "completed"
    # The person reads a sentence; the tool result keeps the full report.
    assert result.response.startswith("It's 99°F (37°C) and sunny in Los Angeles right now")
    assert "I assumed Los Angeles, California" in result.response
    assert "(error" not in result.response and "Weather for" not in result.response
    raw = result.tool_results[0]["result"]
    assert "Weather for Los Angeles, California, United States" in raw
    assert "assumed Los Angeles, California" in raw and "now: 99°F" in raw
    assert unquote(urlparse(calls[0]).path) == LA_PATH


@pytest.mark.parametrize("prompt", [
    "what's the weather in Los Angeles right now?", "weather in Paris tomorrow"])
def test_extract_location_drops_time_words(prompt):
    from service.workflows.compiler import extract_location
    assert extract_location(prompt) in {"Los Angeles", "Paris"}


# "in <place> for <time>": the greedy gap bound to the LAST "for", so the place
# came out as the time ("tomorrow"), was rejected as temporal, and a request
# that named its city asked "Which city should I use?".
@pytest.mark.parametrize("prompt,place", [
    ("the weather in Boston for tomorrow", "Boston"),
    ("the weather in Boston for today", "Boston"),
    ("text mom the weather in Boston for tomorrow", "Boston"),
    ("weather in Boston for this weekend", "Boston"),
    ("weather in Boston for next week", "Boston"),
    ("weather in Boston for tonight", "Boston"),
    ("weather in Boston for tomorrow?", "Boston"),
    ("forecast for Boston for tomorrow", "Boston"),
    ("the forecast in San Jose, CA for tomorrow", "San Jose, CA"),
    ("the weather in Austin, TX for tomorrow", "Austin, TX"),
    ("weather in Boston, for tomorrow", "Boston"),
    ("what's the forecast in Seattle for next week", "Seattle"),
    ("text dad the weather in Paris for today and tomorrow", "Paris"),
    ("weather in Fort Worth for tomorrow", "Fort Worth"),
    ("weather in St. Louis for tomorrow", "St. Louis"),
    ("send the weather in Boston for tomorrow to dad", "Boston"),
    ("weather in Boston for tomorrow morning", "Boston"),
    ("weather in Boston for Friday", "Boston"),
    ("weather in Palo Alto for the weekend", "Palo Alto"),
    ("weather in New York for the next 3 days", "New York"),
    ("weather in boston for tomorrow", "boston"),
    ("weather in Boston via Messages for tomorrow", "Boston"),
    ("what's the weather like in Boston for tomorrow", "Boston"),
    ("weather in Boston for tomorrow, please", "Boston"),
    ("weather in Boston for tomorrow and text it to mom", "Boston"),
    ("the weather in Rio de Janeiro for tomorrow", "Rio de Janeiro"),
    ("weather in Boston for tomorrow night", "Boston"),
    # A second place or a time word inside the place is cut off, as it is
    # without the trailing "for <time>".
    ("text mom the weather in Boston and Chicago for tomorrow", "Boston"),
    ("weather in Boston now for tomorrow", "Boston"),
    ("weather in Boston currently for tomorrow", "Boston"),
    ("weather in Boston at the moment for tomorrow", "Boston"),
    ("weather in Boston right now for tomorrow", "Boston"),
    ("weather in Boston tomorrow for tomorrow", "Boston"),
    ("weather in Boston today and tomorrow for tomorrow", "Boston"),
    ("weather in Boston using Messages for tomorrow", "Boston"),
])
def test_a_place_followed_by_for_a_time_keeps_the_place(prompt, place):
    from service.workflows.compiler import extract_location
    assert extract_location(prompt) == place


# Phrasings the old rule already read correctly keep their result.
@pytest.mark.parametrize("prompt,place", [
    ("forecast for Boston tomorrow", "Boston"),
    ("text mom the weather in Boston", "Boston"),
    ("the weather in Boston today", "Boston"),
    ("the weather in Boston tomorrow", "Boston"),
    ("weather for Boston", "Boston"),
    ("weather for tomorrow", ""),
    ("weather for this weekend", ""),
    ("weather for tomorrow in Boston", "Boston"),
    ("the weather tomorrow in Boston", "Boston"),
    ("weather in Boston and Chicago", "Boston"),
    ("text mom the weather in Boston via Messages", "Boston"),
    ("weather for this weekend in Denver", "Denver"),
    ("forecast for tomorrow for Boston", "Boston"),
    ("forecast for today for tomorrow", ""),
    ("weather at home for tomorrow", ""),
    ("weather for the next 3 days in Boston", "Boston"),
    # Not a place: still asks for the city rather than guessing one.
    ("weather for my trip to Boston for tomorrow", ""),
    ("weather in Boston for mom for tomorrow", ""),
    ("weather for mom in Boston for tomorrow", ""),
])
def test_place_extraction_that_already_worked_is_unchanged(prompt, place):
    from service.workflows.compiler import extract_location
    assert extract_location(prompt) == place


def test_a_weather_delivery_naming_its_city_before_for_tomorrow_is_ready():
    from service.workflows.compiler import compile_new
    plan = compile_new("text mom the weather in Boston for tomorrow")
    assert plan is not None and plan.status == "ready", plan and plan.status
    assert plan.source_args["weather"] == {"location": "Boston", "period": "tomorrow"}


def test_a_two_city_weather_delivery_keeps_only_the_first_city():
    from service.workflows.compiler import compile_new
    plan = compile_new("text mom the weather in Boston and Chicago for tomorrow")
    assert plan is not None
    assert plan.source_args.get("weather", {}).get("location") == "Boston"


@pytest.mark.parametrize("location", [
    "Tokyo right now", "Tokyo now", "Tokyo currently", "Tokyo at the moment",
    "Tokyo, right now", "Tokyo right now please", "right now in Tokyo", "now, Tokyo",
    "now in Tokyo", "now for Tokyo",
])
def test_current_time_words_mean_current_conditions(location, monkeypatch):
    calls = fake_weather(monkeypatch, payload("Tokyo", "Tokyo", "Japan"))
    result = dispatch_weather(location=location)
    assert result.startswith("Weather for Tokyo, Tokyo, Japan (asked for: Tokyo)")
    assert "now: 99°F" in result
    assert unquote(urlparse(calls[0]).path) == "/Tokyo"


@pytest.mark.parametrize("word", ["today", "tomorrow"])
def test_whole_date_word_in_location_becomes_the_period(word, monkeypatch):
    fake_weather(monkeypatch, payload("Tokyo", "Tokyo", "Japan"))
    moved = dispatch_weather(location=f"Tokyo {word}")
    assert moved == dispatch_weather(location="Tokyo", period=word)
    assert moved == dispatch_weather(location=f"Tokyo {word}", period=word)


def test_conflicting_location_day_and_period_asks_before_http(monkeypatch):
    calls = fake_weather(monkeypatch, payload("Tokyo", "Tokyo", "Japan"))
    result = dispatch_weather(location="Tokyo tomorrow", period="today")
    assert result.startswith("(error:") and "which day" in result and not calls


@pytest.mark.parametrize("location", ["right now", "now", "today"])
def test_time_words_alone_are_still_no_location(location, monkeypatch):
    calls = fake_weather(monkeypatch, payload())
    assert "ask the user" in dispatch_weather(location=location) and not calls


def test_dominant_city_still_verifies_the_provider_area(monkeypatch):
    fake_weather(monkeypatch, payload("Los Angeles", "Biobio", "Chile"))
    result = asyncio.run(web_tools.get_weather("Los Angeles"))
    assert result.startswith("(error:") and "99°F" not in result


def test_explicit_state_does_not_claim_an_assumption(monkeypatch):
    fake_weather(monkeypatch, payload("Los Angeles"))
    assert "assumed" not in asyncio.run(web_tools.get_weather("Los Angeles, CA"))


def test_ambiguous_city_reply_is_a_plain_question(monkeypatch):
    fake_weather(monkeypatch, payload())
    _, result = run_read("what's the weather in Richmond?")
    assert result.status == "needs_input"
    assert result.response.startswith("There's more than one Richmond")
    assert "(error" not in result.response and "guess" not in result.response
    assert result.tool_results[0]["result"].startswith("(error:")  # model-facing text kept


@pytest.mark.parametrize("prompt,expected", [
    ("weather in Tokyo tonight", "not a specific hour or part of the day"),
    ("what's the weather in Los Angeles?", "couldn't get the weather for Los Angeles"),
])
def test_failed_weather_read_never_shows_the_raw_error(prompt, expected, monkeypatch):
    fake_weather(monkeypatch, la_payload(), status=503)
    _, result = run_read(prompt)
    assert result.status == "failed"
    assert expected in result.response and "(error" not in result.response


@pytest.mark.parametrize("raw", [
    "(error: no location given — ask the user which city they want the weather for; do not guess one)",
    "(error: no unambiguous location — ambiguous city; ask the user for the city and state/country; do not guess one)",
    "(error: weather time constraint was included in the location; ask for a city.)",
    "(error: weather forecast does not cover 'next week': the provider supports at most three forecast days.)",
    "(error: weather lookup could not verify 'Los Angeles,CA': no weather numbers are available)",
    "(error: weather data for 'X' came back in an unexpected shape)",
])
def test_every_weather_error_has_a_plain_reply(raw):
    from service.workflows.reads import read_failure_reply
    status, reply = read_failure_reply("get_weather", {"location": "Los Angeles"}, raw)
    assert status in {"failed", "needs_input"}
    assert not reply.startswith("(") and "error" not in reply.lower()
    assert "ask the user" not in reply and "guess" not in reply


def test_generic_read_error_drops_model_directives():
    from service.workflows.reads import read_failure_reply
    assert read_failure_reply("get_stock_price", {}, "plain result") is None
    status, reply = read_failure_reply(
        "get_stock_price", {}, "(error: unknown symbol 'XYZ'; ask the user for a ticker)")
    assert (status, reply) == ("failed", "I couldn't finish that: unknown symbol 'XYZ'.")


def test_neighbourhood_label_near_the_center_is_the_requested_city(monkeypatch):
    # Live wttr.in shape for "Los Angeles,CA" on 2026-10-16.
    calls = fake_weather(monkeypatch, located("Wingfoot", 33.989, -118.252))
    result = asyncio.run(web_tools.get_weather("Los Angeles, CA"))
    assert result.startswith("Weather for Los Angeles, California, United States "
                             "(reporting area: Wingfoot; asked for: Los Angeles, CA)")
    assert "now: 99°F" in result
    assert unquote(urlparse(calls[0]).path) == "/34.0522,-118.2437"


# Release Auditor notes on #248 (PASS_WITH_NOTES), one regression each.

def run_plan(planned):
    from service.workflows.reads import execute_read
    return asyncio.run(execute_read((planned, ""), _no_emit))


def test_denied_read_is_failed_not_needs_input(monkeypatch):
    from service.safety.policy import Tier
    from service.workflows import reads
    monkeypatch.setattr(reads, "decide", lambda *a, **k: SimpleNamespace(
        tier=Tier.DENY, reason="blocked in this test"))
    result = run_plan([("get_weather", {"location": "Tokyo"})])
    assert result.status == "failed" and result.tool_results[0]["status"] == "denied"


def test_tool_needs_input_without_a_plain_reply_is_failed(monkeypatch):
    from service.workflows import reads
    async def asks(tool, args):
        return "Which calendar do you mean?"
    monkeypatch.setattr(reads, "run_tool", asks)
    monkeypatch.setattr(reads, "classify_tool_outcome",
                        lambda name, raw: SimpleNamespace(status="needs_input"))
    result = run_plan([("get_upcoming", {})])
    assert result.status == "failed" and result.response == "Which calendar do you mean?"


def test_needs_input_requires_every_unsuccessful_read_to_ask(monkeypatch):
    from service.workflows import reads
    real = reads.decide
    def deny_stock(category, args, tool=None):
        from service.safety.policy import Tier
        if tool == "get_stock_price":
            return SimpleNamespace(tier=Tier.DENY, reason="blocked in this test")
        return real(category, args, tool=tool)
    monkeypatch.setattr(reads, "decide", deny_stock)
    fake_weather(monkeypatch, payload())
    result = run_plan([("get_weather", {"location": "Richmond"}),
                       ("get_stock_price", {"symbol": "AAPL"})])
    assert result.status == "failed"


@pytest.mark.parametrize("location", ["Richmond", "Springfield, US"])
def test_ambiguous_city_reply_never_invents_a_city_state_example(location):
    from service.workflows.reads import read_failure_reply
    raw = "(error: no unambiguous location — ambiguous city; ask the user for the city and state/country; do not guess one)"
    _, reply = read_failure_reply("get_weather", {"location": location}, raw)
    assert reply == (f"There's more than one {location.split(',')[0]}. Which one do you mean? "
                     "Add the state or country after a comma.")


def test_a_whole_state_gets_its_own_plain_question(monkeypatch):
    from service.workflows.reads import read_failure_reply
    calls = fake_weather(monkeypatch, payload())
    raw = dispatch_weather(location="Texas")
    assert read_failure_reply("get_weather", {"location": "Texas"}, raw) == (
        "needs_input", "Which city in Texas do you want the weather for?")
    assert not calls


@pytest.mark.parametrize("status,expected", [
    (404, "Check the spelling, or add the state or country."),
    (400, "Check the spelling, or add the state or country."),
    (403, "try again in a moment"),
    (408, "try again in a moment"),
    (429, "try again in a moment"),
    (451, "try again in a moment"),
    (503, "try again in a moment"),
])
def test_weather_http_errors_say_what_the_user_can_do(status, expected, monkeypatch):
    fake_weather(monkeypatch, payload(), status=status)
    result = run_plan([("get_weather", {"location": "Nowheresville"})])
    assert result.status == "failed"
    assert expected in result.response and "(error" not in result.response


@pytest.mark.parametrize("raw,expected", [
    ("(error: e-mail use limit hit at api.check.io)",
     "I couldn't finish that: e-mail use limit hit at api.check.io."),
    ("(error: rate-limited. use the cache)", "I couldn't finish that: rate-limited. use the cache."),
    ("(error: feed offline — do not guess its contents)", "I couldn't finish that: feed offline."),
    ("(error: feed offline; check back later; never retry)", "I couldn't finish that: feed offline."),
])
def test_generic_directive_strip_cuts_only_at_clause_separators(raw, expected):
    from service.workflows.reads import read_failure_reply
    assert read_failure_reply("get_stock_price", {}, raw) == ("failed", expected)


@pytest.mark.parametrize("location", ["Now Zad", "now zad"])
def test_leading_now_without_a_separator_is_part_of_the_place(location, monkeypatch):
    calls = fake_weather(monkeypatch, payload("Now Zad", "Helmand", "Afghanistan"))
    result = dispatch_weather(location=location)
    assert result.startswith("Weather for Now Zad, Helmand, Afghanistan")
    assert unquote(urlparse(calls[0]).path) == f"/{location}"
    assert web_tools._split_weather_time("Now Zad now") == ("Now Zad", "")


def test_mixed_needs_input_read_keeps_the_display_only_wrapper(monkeypatch):
    from service.tools.registry import DisplayOnlyToolResult
    from service.workflows import reads
    real = reads.run_tool
    async def run(tool, args):
        if tool.name == "get_stock_price":
            return DisplayOnlyToolResult("AAPL card", model_text="AAPL 200")
        return await real(tool, args)
    monkeypatch.setattr(reads, "run_tool", run)
    monkeypatch.setattr(reads, "classify_tool_outcome", lambda name, raw: SimpleNamespace(
        status="failed" if str(raw).startswith("(error") else "succeeded"))
    fake_weather(monkeypatch, payload())
    result = run_plan([("get_weather", {"location": "Richmond"}),
                       ("get_stock_price", {"symbol": "AAPL"})])
    assert result.status == "needs_input"
    assert isinstance(result.response, DisplayOnlyToolResult)
    assert result.response.artifact_kind == "mixed"
    assert result.response.model_text.startswith("There's more than one Richmond")
    assert result.response.model_text.endswith("AAPL 200")


@pytest.mark.parametrize("region,now,days,wind", [
    ("US", "It's 99°F (37°C)", "high 80°F, low 60°F", "mph"), ("", "It's 99°F (37°C)", "high 80°F, low 60°F", "mph"),
    ("IN", "It's 37°C (99°F)", "high 27°C, low 16°C", "km/h"), ("GB", "It's 37°C (99°F)", "high 27°C, low 16°C", "mph"),
])
def test_weather_is_given_in_the_persons_own_units(region, now, days, wind, monkeypatch):
    """And a city outside California gets the sentence too, with the place lookup's credit."""
    for name in ("LC_ALL", "LC_CTYPE", "LANG"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HARBOR_REGION", region)
    fake_weather(monkeypatch, located("Pune", 18.5196, 73.8554, "Maharashtra", "India"))
    _, result = run_read("what's the weather in Pune?")
    assert result.response.startswith(f"{now} and sunny in Pune, India right now"), result.response
    assert days in result.response
    assert result.response.endswith("Place lookup by Open-Meteo.com (CC BY 4.0).")
    assert wind in result.tool_results[0]["result"]
