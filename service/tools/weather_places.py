"""Which place a weather question means, for any city in the world.

The place a person names is looked up in Open-Meteo's gazetteer, and the weather is then
asked for by coordinates, because wttr.in's own name lookup picks tiny namesakes (live:
"Chicago,IL" became Mccormickville; "Oakland,CA" became a town in Ontario).

IMPORTANT rules:
- No region of the world is special here: no city list, no home state, no default country.
- A name alone is answered only when one place of that name is far bigger than every other
  (_CLEAR_LEAD); the answer says which one was assumed when another is a real city too.
  Otherwise this raises PlaceQuestion and the person is asked.
- A state or country the person gave is never dropped to find a match.
- The provider's answer is checked against the place asked for (matches) before any number
  is shown.
"""
from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass

US_STATES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California",
    "CO": "Colorado", "CT": "Connecticut", "DE": "Delaware", "FL": "Florida", "GA": "Georgia",
    "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois", "IN": "Indiana", "IA": "Iowa",
    "KS": "Kansas", "KY": "Kentucky", "LA": "Louisiana", "ME": "Maine", "MD": "Maryland",
    "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota", "MS": "Mississippi",
    "MO": "Missouri", "MT": "Montana", "NE": "Nebraska", "NV": "Nevada", "NH": "New Hampshire",
    "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York", "NC": "North Carolina",
    "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma", "OR": "Oregon", "PA": "Pennsylvania",
    "RI": "Rhode Island", "SC": "South Carolina", "SD": "South Dakota", "TN": "Tennessee",
    "TX": "Texas", "UT": "Utah", "VT": "Vermont", "VA": "Virginia", "WA": "Washington",
    "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming", "DC": "District of Columbia",
}
_STATE_NAMES = {name.casefold(): name for name in US_STATES.values()}
# The few initials everyone uses for one city.
_INITIALS = {"sf": ("San Francisco", "CA"), "la": ("Los Angeles", "CA"), "nyc": ("New York", "NY"),
             "dc": ("Washington", "DC"), "washington dc": ("Washington", "DC")}
_COUNTRY_NAMES = {"uk": "gb", "great britain": "gb", "britain": "gb", "usa": "us", "america": "us",
                  "united states of america": "us", "uae": "ae"}
_NAME = re.compile(r"[^\W\d_]+(?:[ .’'\-]+[^\W\d_]+)*\.?")
_CLEAR_LEAD = 5           # this many times the people of the next place of that name
_WORTH_SAYING = 50        # a namesake at least 1/50 as big is worth naming the choice for
_SAME_PLACE_KM = 50.0     # closer than this, two entries (or the provider's point) are one place


class PlaceQuestion(ValueError):
    """The person has to say which place they mean."""


@dataclass(frozen=True)
class Place:
    query: str                     # what wttr.in is asked for
    name: str = ""
    label: str = ""                # "Dublin, Leinster, Ireland"; "" when the gazetteer had no match
    point: tuple[float, float] | None = None
    state: str = ""                # a US state the answer must be in, when the provider sends no point
    country: str = ""              # the country it must be in, likewise
    assumed: str = ""              # the place chosen for a name that others share


def fold(value: object) -> str:
    """Case, accents, dots and "Saint"/"St" aside."""
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = "".join(c for c in text if not unicodedata.combining(c)).casefold().replace(".", "")
    return re.sub(r"^saint ", "st ", re.sub(r"[\s_]+", " ", text).strip())


def _state(region: str) -> str:
    """The US state a region names ("CA", "Calif.", "california"), or ""."""
    text = fold(region)
    if text.upper() in US_STATES:
        return US_STATES[text.upper()]
    if text in _STATE_NAMES:
        return _STATE_NAMES[text]
    starts = [name for key, name in _STATE_NAMES.items() if len(text) >= 4 and key.startswith(text)]
    return starts[0] if len(starts) == 1 else ""


def _code(row: dict) -> str:
    return fold(row.get("country_code") or "US")


def _narrow(rows: list[dict], region: str) -> list[dict]:
    """The rows in `region`. Two letters after a city are a US state only when that state has
    a place of the name ("Dover, DE" is Delaware); otherwise a country ("Delhi, IN" is India)."""
    text, state = fold(region), _state(region)
    in_state = [r for r in rows if state and _code(r) == "us" and fold(r.get("admin1")) == fold(state)]
    if in_state:
        return in_state
    code = _COUNTRY_NAMES.get(text, text)
    return [r for r in rows if code == _code(r) or text in {
        fold(r.get("admin1")), fold(r.get("admin2")), fold(r.get("admin3")), fold(r.get("country"))}]


def _point(row: dict) -> tuple[float, float] | None:
    try:
        lat, lon = float(row["latitude"]), float(row["longitude"])
    except (KeyError, TypeError, ValueError):
        return None
    return (lat, lon) if -90 <= lat <= 90 and -180 <= lon <= 180 else None    # False for nan


def _km(a: tuple[float, float], b: tuple[float, float]) -> float:
    lon = (b[1] - a[1] + 180) % 360 - 180
    x = math.radians(lon) * math.cos(math.radians((a[0] + b[0]) / 2))
    return 6371.0 * math.hypot(x, math.radians(b[0] - a[0]))


def _people(row: dict) -> float:
    count = row.get("population")
    return count if isinstance(count, (int, float)) and not isinstance(count, bool) else 0


def _split(place: str) -> tuple[str, list[str]]:
    parts = [" ".join(p.split()) for p in place.split(",") if p.strip()]
    if len(parts) > 1:                        # "Los Angeles, CA 90001"
        parts[-1] = re.sub(r"\s+\d{5}(?:-\d{4})?$", "", parts[-1])
    return (parts[0], parts[1:]) if parts else ("", [])


def _trailing_state(place: str) -> tuple[str, str] | None:
    """"San Jose California" / "Paris TX" -> the city and the state."""
    words = re.sub(r"\s+\d{5}(?:-\d{4})?$", "", place).split()
    for size in (3, 2, 1):
        region = " ".join(words[-size:])
        if len(words) > size and (fold(region).upper() in US_STATES or fold(region) in _STATE_NAMES):
            return " ".join(words[:-size]), region
    return None


async def resolve(place: str, search) -> Place:
    """The place meant. `search(name)` returns the gazetteer's rows, or None when it could not
    be read. Raises PlaceQuestion when the person has to choose."""
    city, regions = _split(place)
    if fold(city) in _INITIALS and (not regions or _state(regions[0]) == _state(_INITIALS[fold(city)][1])):
        city, state = _INITIALS[fold(city)]
        regions = [state, *regions[1:]]
    if re.fullmatch(r"[A-Z]{3}", city) and not regions:
        return Place(place)                   # an airport code: the provider knows those
    if (fold(city).upper() in US_STATES or fold(city) in set(_STATE_NAMES) - {"new york", "washington"}) and all(
            _COUNTRY_NAMES.get(fold(r), fold(r)) in {"us", "united states"} or _state(r) == _state(city)
            for r in regions):
        raise PlaceQuestion("that is a whole state; ask the user which city")
    if not _NAME.fullmatch(city) or any(not _NAME.fullmatch(r) for r in regions):
        if regions:
            raise PlaceQuestion("ambiguous city; ask the user for the city and state/country")
        found = _trailing_state(place)
        if found is None or not _NAME.fullmatch(found[0]):
            return Place(place)               # a postcode, or something only the provider can read
        city, regions = found[0], [found[1]]

    async def named(name: str) -> list[dict]:
        return [r for r in (await search(name)) or [] if isinstance(r, dict) and _point(r)
                and str(r.get("feature_code") or "P").startswith("P")
                and re.sub(r" dc$", "", fold(r.get("name"))) == fold(name)]

    rows = await named(city)
    if not rows and not regions and (found := _trailing_state(place)):
        city, regions = found[0], [found[1]]
        rows = await named(city)
    state = next((s for s in map(_state, regions) if s), "")
    chosen = rows
    for index, region in enumerate(reversed(regions)):
        nearer = _narrow(chosen, region)
        if nearer or index == 0 or _state(region):
            chosen = nearer
    if not chosen:
        if rows and len(regions) > 1:
            raise PlaceQuestion("ambiguous city; ask the user for the city and state/country")
        return Place(place if not state else f"{city},{regions[0]}", name=city if state else "", state=state)
    best = max(chosen, key=_people)
    others = [r for r in chosen if _km(_point(best), _point(r)) > _SAME_PLACE_KM]
    runner = max(map(_people, others), default=0)
    in_us_state = bool(state) and _code(best) == "us" and fold(best.get("admin1")) == fold(state)
    if others and not in_us_state and runner * _CLEAR_LEAD >= _people(best):
        raise PlaceQuestion("ambiguous city; ask the user for the city and state/country")
    wider = best.get("admin1") if _code(best) == "us" else best.get("country")
    assumed = (", ".join(str(x) for x in (best.get("name"), wider) if x)
               if not regions and runner and runner * _WORTH_SAYING >= _people(best) else "")
    label = ", ".join(str(x) for x in (best.get("name"), best.get("admin1"), best.get("country")) if x)
    lat, lon = _point(best)
    return Place(f"{lat},{lon}", name=str(best.get("name")), label=label, point=(lat, lon), assumed=assumed,
                 state=_state(best.get("admin1")) if _code(best) == "us" else "", country=str(best.get("country") or ""))


def matches(place: Place, areas: object) -> bool:
    """The provider answered for the place asked for. Nothing to check when only the name was
    known and no state was given; the answer then names the area it is for."""
    if not place.point and not place.state:
        return True
    if not isinstance(areas, list) or len(areas) != 1 or not isinstance(areas[0], dict):
        return False
    area = areas[0]

    def first(key: str) -> str:
        try:
            value = area[key][0]["value"]
        except (KeyError, IndexError, TypeError):
            return ""
        return fold(value) if isinstance(value, str) else ""

    if place.point and ("latitude" in area or "longitude" in area):
        found = _point(area)
        return found is not None and _km(place.point, found) <= _SAME_PLACE_KM
    if first("areaName") != fold(place.name):
        return False
    country, want = first("country"), fold(place.country)
    if place.state:
        return _state(first("region")) == place.state and (
            country == "united states" or _COUNTRY_NAMES.get(country) == "us")
    return not want or country == want
