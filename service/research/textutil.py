"""Small deterministic text helpers shared by extraction, coverage, and
citation verification. Kept dependency-free and model-free on purpose: these
functions are the host-side ground truth that model output gets checked
against, so they must not themselves depend on a model call.
"""
from __future__ import annotations

import re

# Words of any script. Chinese, Japanese and Korean write no spaces, so each pair of
# neighbouring characters counts as a word there; without that a line in those scripts had
# no words at all and passed every check that counts them.
WORD = re.compile(r"[^\W_]{3,}")
_UNSPACED = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]+")
NUMBER = re.compile(r"(?<![\w:])\d+(?:\.\d+)?(?:[bkmt%])?", re.I)
CITE = re.compile(r"\[E\s*:?\s*(\d+)\]", re.I)

_STOP = {"what", "when", "where", "which", "with", "from", "that", "this",
         "have", "does", "about", "into", "most", "important", "research"}
REPORT_STOP = {"about", "according", "also", "because", "being", "between",
               "cited", "claim", "claims", "does", "each", "from", "have",
               "include", "includes", "into", "model", "models", "more",
               "only", "report", "source", "sources", "than", "that", "their",
               "these", "they", "this", "those", "using", "while", "with"}


def terms(text: str) -> set[str]:
    found = {w.lower() for w in WORD.findall(_UNSPACED.sub(" ", text)) if w.lower() not in _STOP}
    for run in _UNSPACED.findall(text):
        found.update(run[i:i + 2] for i in range(max(1, len(run) - 1)))
    return found


def numbers(text: str) -> set[str]:
    return {n.lower() for n in NUMBER.findall(text)}
