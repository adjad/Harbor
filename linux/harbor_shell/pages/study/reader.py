"""One opened guide, practice quiz, lesson or deck of cards.

Everything here was written by a model from the person's own pages, so it is shown as text. A quiz is
Harbor's own practice: it is scored here and never touches a school site.
"""
from __future__ import annotations

from typing import Any

from harbor_shell.logic import study
from harbor_shell.logic.study_runs import FlashRun, LessonRun, QuizRun, missed_to_send

from ..settings import spec
from .part import Part, after_answer, choice_rows

AI_MADE = "AI-made from your course pages. Check it against your materials."
CANT_SHOW = "Harbor couldn't open that one. Try making it again."


class Reader(Part):
    def __init__(self, ctx: Any, home: Any):
        super().__init__(ctx, home)
        self.close()

    def close(self) -> None:
        self.item: dict | None = None
        self.run: Any = None
        self.opening = getattr(self, "opening", 0) + 1      # an answer for an earlier one is dropped
        self.loading = self.reviewing = self.reported = False
        self.problem = self.wanted = ""
        self.unsaved: dict | None = None

    # opening

    def do_material_show(self, item_id: str) -> None:
        self.close()
        self.loading, self.wanted = True, item_id
        self.home.go_to("material")
        mine = self.opening

        def done(data: dict) -> None:
            if mine == self.opening:
                self.open_item(data)

        def failed(status: int, data: Any) -> None:
            if mine == self.opening:
                self.loading, self.problem = False, study.problem(status, data)
        self.call("get", f"/study/materials/{study.segment(item_id)}", None, done, failed)
        self.changed()

    def open_item(self, raw: dict) -> bool:
        """Show a material the service sent. False when this version can't."""
        item = study.material(raw)
        self.close()
        if item is None or (item["kind"] != "guide" and not item["count"]):
            self.problem = CANT_SHOW
            return False
        self.item, body = item, item["body"]
        self.run = {"quiz": lambda: QuizRun(body["questions"]), "flashcards": lambda: FlashRun(body["cards"]),
                    "lesson": lambda: LessonRun(body["steps"]), "guide": lambda: None}[item["kind"]]()
        return True

    # going through it

    def _step(self) -> None:
        if self.run.finished:
            self._report()
        self.changed()

    def do_material_choose(self, choice: int) -> None:
        self.run.choose(choice)
        self.changed()

    def do_material_next(self) -> None:
        self.run.next()
        self._step()

    def do_material_previous(self) -> None:
        self.run.back()
        self.changed()

    def do_material_flip(self) -> None:
        self.run.flip()
        self.changed()

    def do_material_mark(self, known: bool) -> None:
        if self.run.flipped:
            self.run.mark(known)
            self._step()

    def do_material_restart(self) -> None:
        self.run.restart()
        self.reviewing = self.reported = False
        self.unsaved = None
        self.changed()

    def do_material_review(self) -> None:
        self.reviewing = not self.reviewing
        self.changed()

    # the score

    def _score(self) -> tuple[int, int, list[int]]:
        run, kind = self.run, self.item["kind"]
        if kind == "quiz":
            return run.correct, run.total, run.missed
        if kind == "flashcards":
            return run.first_pass_known, run.total, run.again
        return run.right, len(run.checks), run.missed

    def _report(self) -> None:
        """Once a run. A lesson without checks has no score to keep."""
        correct, total, missed = self._score()
        if self.reported or not total:
            return
        self.reported = True
        body: dict[str, Any] = {"correct": min(max(correct, 0), total), "total": total}
        # A lesson's misses are named by step, so they can be past the number of checks.
        if missed := missed_to_send(missed, self.item["count"]):
            body["missed"] = missed
        self._save(body)

    def _save(self, body: dict) -> None:
        item, run = self.item, self.run
        self.unsaved = None

        def done(data: dict) -> None:
            if (best := study.number(data, "best_score")) is not None:
                self.home.set_best(item["id"], best)
                if self.item is item:
                    item["best"] = best

        def failed(status: int, data: Any) -> None:
            if self.item is item and self.run is run and run.finished:
                self.unsaved = body
        self.call("post", f"/study/materials/{study.segment(item['id'])}/attempt", body, done, failed)

    def do_material_save(self) -> None:
        if self.unsaved:
            self._save(self.unsaved)
        self.changed()

    # what it shows

    def blocks(self) -> tuple[Any, ...]:
        if self.loading:
            return (spec.Spinner("Opening it…"),)
        if self.item is None:
            again = (spec.Button("Try again", ("material_show", self.wanted)),) if self.wanted else ()
            return (spec.Empty("That didn't open", self.problem or CANT_SHOW, again, icon="study"),)
        draw = {"guide": self._guide, "quiz": self._quiz, "lesson": self._lesson, "flashcards": self._cards}
        return (*self._header(), *draw[self.item["kind"]]())

    def _header(self) -> tuple[Any, ...]:
        item = self.item
        course = study.by_id(self.home.state["courses"], item["course_id"]) if self.home.state else None
        meta = (study.count(item["kind"], item["count"]), course["short"] if course else "",
                study.best(item["best"]), "Sample data" if item["sample"] else "")
        note = () if item["sample"] else (spec.Note(AI_MADE),)
        return (spec.Text(item["title"], "title"), spec.Note(" · ".join(m for m in meta if m)), *note)

    def _saving(self) -> tuple[Any, ...]:
        if not self.unsaved:
            return ()
        return (spec.Card((spec.Row("Your score wasn't saved", "Harbor couldn't keep it. Try again.", "warn",
                                    (spec.Button("Try again", ("material_save",)),)),), key="unsaved"),)

    def _guide(self) -> tuple[Any, ...]:
        body, found = self.item["body"], []
        if body["summary"]:
            found.append(spec.Text(body["summary"], selectable=True))
        for i, section in enumerate(body["sections"]):
            found.append(spec.Group(section["heading"], tuple(
                spec.Text("•  " + point, selectable=True) for point in section["points"]), key=f"section-{i}"))
        if body["key_terms"]:
            found.append(spec.Group("Key terms", (spec.Card(tuple(
                spec.Row(t["term"], t["meaning"], key=f"term-{i}") for i, t in enumerate(body["key_terms"]))),)))
        if body["practice"]:
            found.append(spec.Group("Practice", tuple(
                spec.Text(f"{i}.  {p}", selectable=True) for i, p in enumerate(body["practice"], 1))))
        return tuple(found)

    def _quiz(self) -> tuple[Any, ...]:
        run = self.run
        if run.finished:
            return self._quiz_score()
        question = run.current
        found = [spec.Progress(run.index / run.total, f"{run.progress_text} · {run.correct} right"),
                 spec.Text(question["prompt"], "heading"),
                 spec.Card(choice_rows("material_choose", question, run.chosen), key=f"question-{run.index}")]
        if run.chosen is not None:
            found += after_answer(question, run.is_correct, self.home.sources())
            found.append(spec.Controls((spec.Button("See score" if run.is_last else "Next", ("material_next",),
                                                    "primary"),), "end"))
        return tuple(found)

    def _quiz_score(self) -> tuple[Any, ...]:
        run = self.run
        found = [spec.Progress(run.fraction, run.score_text),
                 spec.Text(study.quiz_words(run.fraction), "heading"), *self._saving(),
                 spec.Controls((spec.Button("Try again", ("material_restart",), "primary"),
                                spec.Button("Hide answers" if self.reviewing else "Review answers",
                                            ("material_review",))))]
        if self.reviewing:
            for i, (question, chosen) in enumerate(zip(run.questions, run.answers)):
                found.append(spec.Group(f"{i + 1}. {question['prompt']}", (
                    spec.Card(choice_rows("material_choose", question, chosen)),
                    *after_answer(question, chosen == question["answer"], self.home.sources())),
                    key=f"review-{i}"))
        return tuple(found)

    def _cards(self) -> tuple[Any, ...]:
        run = self.run
        if run.finished:
            return (spec.Progress(1.0, f"{run.first_pass_known} of {run.total} known first time"),
                    spec.Text(study.flash_result(run.total, len(run.again)), "heading"), *self._saving(),
                    spec.Controls((spec.Button("Go again", ("material_restart",), "primary"),)))
        card, shown = run.current, [spec.Text(run.current["front"], "heading")]
        if run.flipped:
            shown.append(spec.Text(card["back"], selectable=True))
            if card["slide"]:
                shown.append(spec.Note(study.slide_line(card["slide"], self.home.sources())))
        controls = ((spec.Button("Again", ("material_mark", False), hint="See this card again later"),
                     spec.Button("Got it", ("material_mark", True), "primary")) if run.flipped
                    else (spec.Button("Show the answer", ("material_flip",), "primary"),))
        return (spec.Progress(len(run.known) / run.total,
                              f"{len(run.known)} of {run.total} known · {run.remaining} to go"),
                spec.Card(tuple(shown), key=f"card-{run.queue[0]}"), spec.Controls(controls, "center"))

    def _lesson(self) -> tuple[Any, ...]:
        run = self.run
        if run.finished:
            return (spec.Progress(1.0, "Lesson complete"),
                    spec.Text(study.lesson_result(run.right, len(run.checks)), "heading"), *self._saving(),
                    spec.Controls((spec.Button("Start over", ("material_restart",), "primary"),)))
        step, total = run.current, len(run.steps)
        found: list[Any] = [spec.Progress(run.index / total, f"Step {run.index + 1} of {total}"),
                            spec.Text(step["title"], "heading"), spec.Text(step["explain"], selectable=True)]
        if step["example"]:
            found.append(spec.Group("Example", (_example(step["example"]),)))
        if step["check"]:
            found.append(spec.Group("Check yourself", (
                spec.Text(step["check"]["prompt"]),
                spec.Card(choice_rows("material_choose", step["check"], run.chosen), key=f"check-{run.index}"),
                *(after_answer(step["check"], run.chosen == step["check"]["answer"], self.home.sources())
                  if run.chosen is not None else ()))))
        found.append(spec.Controls((
            spec.Button("Back", ("material_previous",), enabled=run.index > 0),
            spec.Button("Finish" if run.is_last else "Next", ("material_next",), "primary", enabled=run.can_go_on,
                        hint="" if run.can_go_on else "Answer the check to go on")), "spread"))
        if not run.can_go_on:
            found.append(spec.Note("Answer the check to go on."))
        return tuple(found)


def _example(words: str) -> spec.Text:
    """Code keeps its spacing; its Markdown fence is dropped."""
    if "`" in words or "\n    " in words or "\n\t" in words:
        lines = [line for line in words.splitlines() if not line.strip().startswith("```")]
        return spec.Text("\n".join(lines).replace("`", "").strip("\n"), "mono", selectable=True)
    return spec.Text(words, selectable=True)
