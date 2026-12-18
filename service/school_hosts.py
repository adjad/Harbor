"""Which domains belong to schools, in any country: ".edu", and the parts national registries
keep for education (".ac.uk", ".ac.in", ".edu.au", ".sch.uk", "<district>.k12.<state>.us").

Copies that must say the same: StudySchoolURL in Study.swift, browser-extension/linux/address.js
and linux/harbor_shell/logic/study_links.py. Many schools use a plain national domain
(tum.de, ubc.ca); nothing in the name says so, and they are not guessed."""
from __future__ import annotations

_EDUCATION = frozenset({"edu", "ac", "sch"})


def is_school_domain(host: str) -> bool:
    labels = (host or "").strip().lower().rstrip(".").split(".")
    if len(labels) < 2 or not all(labels):
        return False
    if labels[-1] == "edu":
        return True
    if len(labels) >= 3 and len(labels[-1]) == 2 and labels[-2] in _EDUCATION:
        return True
    return len(labels) >= 4 and labels[-1] == "us" and labels[-3] == "k12"
