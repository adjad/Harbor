"""Invented scenes for the Ideate page (kit/preview.py)."""
from __future__ import annotations

from ..settings.fixtures.scenes import short, whole

IDEAS = [{"id": "i1", "name": "Names for a plant shop", "kind": "brainstorm", "status": "done", "updated_at": 2},
         {"id": "i2", "name": "A toast for my sister", "kind": "write", "status": "done", "updated_at": 1}]
ANSWER = """Here are a few directions:

1. **Leaf & Letter**: plants with a handwritten care card.
2. **The Slow Garden**: for people who forget to water.
3. **Second Spring**: rescued and repotted plants.
"""


def _ready(ctx) -> None:
    ctx.api.reply("GET", "/ideate/status", {"available": True, "model": "gemma-4-E4B-it-Q4", "on_device": True})
    ctx.api.reply("GET", "/ideate/ideas", {"ideas": IDEAS})


def home(ctx):
    _ready(ctx)


def not_ready(ctx):
    ctx.api.reply("GET", "/ideate/status", {"available": False, "reason": "Download a model in Settings first."})
    ctx.api.reply("GET", "/ideate/ideas", {"ideas": []})


def _open(ctx, more=(), **idea):
    _ready(ctx)
    ctx.api.reply("GET", "/ideate/ideas/i1?after=0", {
        "id": "i1", "name": "Names for a plant shop", **idea,
        "events": [{"seq": 1, "kind": "user", "text": "Names for a plant shop", "mode": "brainstorm"},
                   *more]})
    return lambda page: page.model.act(("open_idea", "i1"))


def answer(ctx):
    return _open(ctx, status="done", more=[{"seq": 2, "kind": "text", "text": ANSWER}])


def writing(ctx):
    return _open(ctx, status="running", draft="Here are a few directions:\n\n1. **Leaf & Letter**: plants with")


SCENES = {**whole({"home": home, "not-ready": not_ready, "answer": answer, "writing": writing}), "answer-short": short(answer)}
