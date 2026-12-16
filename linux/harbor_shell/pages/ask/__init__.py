"""The Ask tab: the conversation."""
from .. import PageSpec


def build(ctx):
    from .view import AskView

    return AskView(ctx)


PAGE = PageSpec(id="ask", title="Ask", order=10, build=build, scrolls=False)
