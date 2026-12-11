"""One pass through a practice quiz, a deck of cards or a lesson, and how it is scored. No GTK."""
from __future__ import annotations


class QuizRun:
    """The first answer to a question is locked in."""

    def __init__(self, questions: list[dict]):
        self.questions = questions
        self.restart()

    def restart(self) -> None:
        self.index = 0
        self.answers: list[int | None] = [None] * len(self.questions)
        self.finished = not self.questions

    @property
    def total(self) -> int:
        return len(self.questions)

    @property
    def current(self) -> dict | None:
        return None if self.finished else self.questions[self.index]

    @property
    def chosen(self) -> int | None:
        return None if self.finished else self.answers[self.index]

    @property
    def is_correct(self) -> bool | None:
        return None if self.chosen is None else self.chosen == self.questions[self.index]["answer"]

    @property
    def is_last(self) -> bool:
        return self.index >= self.total - 1

    @property
    def correct(self) -> int:
        return sum(a is not None and a == q["answer"] for a, q in zip(self.answers, self.questions))

    @property
    def missed(self) -> list[int]:
        """Answered wrong. A question with no answer is not a miss."""
        return [i for i, (a, q) in enumerate(zip(self.answers, self.questions))
                if a is not None and a != q["answer"]]

    @property
    def fraction(self) -> float:
        return self.correct / self.total if self.total else 0.0

    @property
    def score_text(self) -> str:
        return f"{self.correct} of {self.total}"

    @property
    def progress_text(self) -> str:
        return f"Question {min(self.index + 1, max(self.total, 1))} of {self.total}"

    def choose(self, choice: int) -> None:
        question = self.current
        if question and self.answers[self.index] is None and 0 <= choice < len(question["choices"]):
            self.answers[self.index] = choice

    def next(self) -> None:
        if self.chosen is None:
            return
        if self.is_last:
            self.finished = True
        else:
            self.index += 1


class FlashRun:
    """A card marked not known goes to the back of the queue and comes round until it is known."""

    def __init__(self, cards: list[dict]):
        self.cards = cards
        self.restart()

    def restart(self) -> None:
        self.queue = list(range(len(self.cards)))
        self.again: list[int] = []              # missed at least once, in the order first missed
        self.known: set[int] = set()
        self.flipped = False

    @property
    def total(self) -> int:
        return len(self.cards)

    @property
    def current(self) -> dict | None:
        return self.cards[self.queue[0]] if self.queue else None

    @property
    def finished(self) -> bool:
        return not self.queue

    @property
    def remaining(self) -> int:
        return len(self.queue)

    @property
    def first_pass_known(self) -> int:
        """What a finished deck records as its score."""
        return max(0, self.total - len(self.again))

    def flip(self) -> None:
        if not self.finished:
            self.flipped = not self.flipped

    def mark(self, known: bool) -> None:
        if self.finished:
            return
        card = self.queue.pop(0)
        if known:
            self.known.add(card)
        else:
            if card not in self.again:
                self.again.append(card)
            self.queue.append(card)
        self.flipped = False


class LessonRun:
    """Steps in order. A step with a check is passed once it is answered, right or wrong."""

    def __init__(self, steps: list[dict]):
        self.steps = steps
        self.restart()

    def restart(self) -> None:
        self.index = 0
        self.answers: dict[int, int] = {}
        self.finished = not self.steps

    @property
    def current(self) -> dict | None:
        return None if self.finished else self.steps[self.index]

    @property
    def chosen(self) -> int | None:
        return self.answers.get(self.index)

    @property
    def is_last(self) -> bool:
        return self.index >= len(self.steps) - 1

    @property
    def can_go_on(self) -> bool:
        step = self.current
        return bool(step) and (not step["check"] or self.index in self.answers)

    @property
    def checks(self) -> list[int]:
        """The steps that have a check."""
        return [i for i, step in enumerate(self.steps) if step["check"]]

    @property
    def right(self) -> int:
        return sum(self.answers.get(i) == self.steps[i]["check"]["answer"] for i in self.checks)

    @property
    def missed(self) -> list[int]:
        return [i for i in self.checks
                if i in self.answers and self.answers[i] != self.steps[i]["check"]["answer"]]

    def choose(self, choice: int) -> None:
        check = (self.current or {}).get("check")
        if check and self.index not in self.answers and 0 <= choice < len(check["choices"]):
            self.answers[self.index] = choice

    def next(self) -> None:
        if not self.can_go_on:
            return
        if self.is_last:
            self.finished = True
        else:
            self.index += 1

    def back(self) -> None:
        if not self.finished and self.index > 0:
            self.index -= 1


def missed_to_send(indices: list[int], total: int) -> list[int]:
    return sorted({i for i in indices if 0 <= i < total})
