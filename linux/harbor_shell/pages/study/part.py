"""What every part of the Study page shares: a call that keeps the service's error code, and the way
back to the page's own model (`home`)."""
from __future__ import annotations

from typing import Any, Callable

from harbor_shell.logic import study

from ..settings import spec


class Part(spec.Model):
    def __init__(self, ctx: Any, home: Any = None):
        super().__init__(ctx)
        self.home = home or self

    def call(self, method: str, path: str, body: dict | None, done: Callable[[dict], None],
             failed: Callable[[int, Any], None] | None = None) -> None:
        """`failed` gets the status and the body, so it can tell a missing key from a busy model."""
        def answer(status: int, data: Any) -> None:
            if 200 <= status < 300 and isinstance(data, dict):
                done(data)
            else:
                (failed or self.home.failed)(status, data)
            self.changed()
        getattr(self.ctx.api, method)(path, body, answer)


def choice_rows(verb: str, question: dict, chosen: int | None) -> tuple[spec.Row, ...]:
    """A question's answers. Once one is picked, the right one and the person's own are marked."""
    if chosen is None:
        return tuple(spec.Row(words or f"Answer {i + 1}", action=(verb, i), key=f"choice-{i}")
                     for i, words in enumerate(question["choices"]))
    found = []
    for i, words in enumerate(question["choices"]):
        right, mine = i == question["answer"], i == chosen
        detail = "Your answer, and it's right" if right and mine else "Right answer" if right else \
            "Your answer" if mine else ""
        found.append(spec.Row(words or f"Answer {i + 1}", detail, "good" if right else "bad" if mine else "plain",
                              icon="check" if right else "close" if mine else "", key=f"choice-{i}"))
    return tuple(found)


def after_answer(question: dict, right: bool, sources: list[dict]) -> tuple[Any, ...]:
    found = [spec.Note("That's right." if right else "Not quite.", "good" if right else "warn")]
    if question["why"]:
        found.append(spec.Text(question["why"], selectable=True))
    if question["slide"]:
        found.append(spec.Note(study.slide_line(question["slide"], sources)))
    return tuple(found)
