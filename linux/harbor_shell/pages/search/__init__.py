"""Search: finds and answers inside the window the person was looking at."""
from importlib.util import find_spec

from .. import PageSpec


def build(ctx):
    from .view import SearchView

    return SearchView(ctx)


def _missing() -> str:
    package = __package__.rpartition(".pages.")[0]
    try:
        there = find_spec(f"{package}.desktop.document") is not None
    except ModuleNotFoundError:
        there = False
    return "" if there else "This copy of Harbor can't read other windows."


PAGE = PageSpec(id="search", title="Search", order=90, tab=False, scrolls=False, build=build, unavailable=_missing)
