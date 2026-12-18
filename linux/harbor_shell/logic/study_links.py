"""Which addresses Study reads, opens or adds. No GTK.

Three rules, each ported with the cases that check it (tests/linux/pages/test_study_logic.py):
- `is_school`: the pages a person may add. Mirrors service/study/canvas_parse.is_school_url.
- `check_link`: what may be opened in the browser. A quiz's own page is fine; anything that starts,
  takes, submits or launches something, signs in, or carries a key is not. Mirrors service/study/plan.link.
- `refusal`: what Find materials never adds (tests, quizzes, graded work, forms, meetings, payments).
"""
from __future__ import annotations

import re
from urllib.parse import unquote, urlsplit

# --- school sites --------------------------------------------------------------------

_NAMED_LABELS = {"canvas", "schoology", "powerschool", "blackboard", "brightspace", "d2l"}
_SCHOOL_DOMAINS = ("edstem.org", "gradescope.com")


def is_school(url: str) -> bool:
    try:
        parts = urlsplit(url.strip())
        host = (parts.hostname or "").rstrip(".")
    except ValueError:
        return False
    labels = [label for label in host.split(".") if label]
    if parts.scheme != "https" or len(labels) < 2:
        return False
    if host.endswith(".instructure.com") or host == "classroom.google.com":
        return True
    if any(host == name or host.endswith("." + name) for name in _SCHOOL_DOMAINS):
        return True
    if len(labels) >= 3 and len(labels[-1]) == 2 and labels[-2] in ("edu", "ac", "sch"):
        return True         # .ac.uk, .edu.au, .sch.uk
    if any(label in _NAMED_LABELS or label.startswith("moodle") for label in labels) or labels[-1] == "edu":
        return True
    return len(labels) >= 4 and labels[-1] == "us" and labels[-3] == "k12"


# --- links a person may open ----------------------------------------------------------

_REFUSED = {"take", "attempt", "attempts", "preview", "start", "history", "speedgrader", "externaltools", "lti",
            "launch", "login", "logout", "signin", "signout", "sso", "saml", "oauth"}
_SECRET_PARTS = {"token", "sig", "signature", "auth", "apikey", "key", "session", "sid", "otp", "code", "nonce",
                 "jwt", "ticket", "reset", "verify", "confirm", "login", "magic", "hash", "secret", "password"}
_QUIZ_SEGMENTS = {"quizzes", "quiz", "exams", "exam", "assessments"}


def _word_set(text: str) -> set[str]:
    """Its words, and all of them run together, so "external_tools" is also "externaltools"."""
    words = re.findall(r"[a-z0-9]+", text.lower())
    return {*words, "".join(words)}


def _refused(text: str) -> bool:
    return bool(_word_set(text) & _REFUSED)


def _query_is_safe(raw: str, query: str) -> bool:
    if _refused(query):
        return False
    for item in raw.split("&"):
        name, _, value = item.partition("=")
        name, value = unquote(name).lower(), unquote(value)
        if _refused(name) or _refused(value) or set(re.split(r"[_-]", name)) & _SECRET_PARTS:
            return False
    return True


def check_link(url: object) -> str | None:
    """"assignment" or "quiz_page" when the address may be opened, else None."""
    if not isinstance(url, str) or not url.startswith("https://") or len(url) > 2048:
        return None
    if any(not "!" <= ch <= "~" or ch in "\\#" for ch in url):
        return None
    try:
        parts = urlsplit(url)
        path, query = unquote(parts.path, errors="strict"), unquote(parts.query, errors="strict")
    except ValueError:
        return None
    host = parts.netloc.lower()
    if not host or any(ch in host for ch in "@:%[]") or any(p.startswith("xn--") for p in host.split(".")):
        return None
    if "%" in path or "%" in query:         # encoded twice
        return None
    segments = [s for s in path.lower().split("/") if s]
    if any(_refused(s) for s in segments) or ("submissions", "new") in zip(segments, segments[1:]):
        return None
    if query and not _query_is_safe(parts.query, query):
        return None
    return "quiz_page" if _QUIZ_SEGMENTS & set(segments) else "assignment"


# --- what Find materials never adds ---------------------------------------------------

_QUIZ, _SURVEY = "sounds like a test or quiz", "survey or evaluation"
_GRADED, _SUBMIT = "graded or proctored", "submission or upload"
_STARTS, _TIMED = "starts something", "timed"
_PAYMENT, _MEETING = "payment or enrolment", "meeting or live session"
_ACCOUNT, _UNKNOWN = "account or settings", "unknown address"

_WORD_RULES = tuple((reason, frozenset(words.split())) for reason, words in (
    (_QUIZ, "test tests pretest posttest quiz quizzes quizzing exam exams midterm midterms final finals "
            "assessment assessments assessing examination examinations pretests posttests placement examsoft"),
    (_SURVEY, "survey surveys evaluation evaluations eval evals questionnaire questionnaires poll polls polling "
              "feedback"),
    (_GRADED, "graded grading proctor proctored proctoring proctorio honorlock respondus lockdown examity "
              "turnitin gradescope proctoru"),
    (_SUBMIT, "submit submits submission submissions upload uploads uploading dropbox"),
    (_STARTS, "attempt attempts start starts begin resume launch take retake"),
    (_TIMED, "timed timer countdown"),
    (_PAYMENT, "pay payment payments purchase buy checkout tuition fee fees billing invoice enroll enrol enrolls "
               "enrols enrollment enrolment enrollments enrolments register registration subscribe subscription"),
    (_MEETING, "meeting meetings zoom webex teams meet live webinar conference conferences livestream join "
               "collaborate"),
    (_ACCOUNT, "account accounts settings profile password login logout signin signout sso preferences "
               "notifications permissions passwords"),
))

# Sites that only hold forms, meetings, proctoring, graded homework or payments.
_HOST_RULES = tuple((reason, tuple(hosts.split())) for reason, hosts in (
    (_SURVEY, "forms.gle forms.office.com forms.microsoft.com qualtrics.com surveymonkey.com typeform.com "
              "jotform.com menti.com mentimeter.com polleverywhere.com slido.com evaluationkit.com "
              "explorance.com"),
    (_MEETING, "zoom.us zoom.com meet.google.com teams.microsoft.com teams.live.com webex.com gotomeeting.com "
               "bigbluebutton.org collaborate.blackboard.com"),
    (_GRADED, "proctorio.com honorlock.com examity.com respondus.com proctoru.com gradescope.com turnitin.com "
              "webassign.net zybooks.com aleks.com mheducation.com mylabmastering.com pearson.com tophat.com "
              "iclicker.com kahoot.it kahoot.com wileyplus.com cengage.com achieve.macmillanlearning.com"),
    (_PAYMENT, "paypal.com stripe.com touchnet.com touchnet.net flywire.com cashnet.com"),
))

_PHRASES = (("sign in", _ACCOUNT), ("log in", _ACCOUNT), ("sign out", _ACCOUNT), ("log out", _ACCOUNT),
            ("check in", _ACCOUNT), ("turn in", _SUBMIT), ("hand in", _SUBMIT), ("time limit", _TIMED),
            ("for credit", _GRADED), ("points possible", _GRADED), ("mid term", _QUIZ), ("final exam", _QUIZ))
_STEMS = ("quiz", "midterm", "proctor", "survey", "questionnaire", "pretest", "posttest")

_PREPARES = {"review", "notes", "slides", "outline", "outlines", "syllabus", "lecture", "lectures", "studyguide",
             "studyguides"}
_CAME_BACK = {"answer", "answers", "solution", "solutions", "result", "results", "score", "scores", "grade",
              "grades", "response", "responses"}
_MIDTERM_OR_FINAL = {"midterm", "midterms", "final", "finals"}


def type_key(kind: str) -> str:
    """"External URL", "external_url" and "ExternalUrl" are all "externalurl"."""
    return re.sub(r"[^a-z]", "", kind.lower())


def _tokens(text: str) -> tuple[str, list[str]]:
    """Lower case with camelCase taken apart ("MidtermReview"), and its words."""
    spaced = "".join(" " + ch if before.islower() and ch.isupper() else ch
                     for before, ch in zip(" " + text, text))
    return spaced.lower(), re.findall(r"[a-z]+", spaced.lower())


def _prepares(title: str) -> bool:
    """A title about getting ready for a midterm or final ("Midterm review slides") may be read, unless
    it speaks of what came back (answers, scores). Every other word is still refused."""
    tokens = _tokens(title)[1]
    guide = any(a == "study" and b in ("guide", "guides") for a, b in zip(tokens, tokens[1:]))
    return (guide or bool(_PREPARES & set(tokens))) and not _CAME_BACK & set(tokens)


def _without_midterm(tokens: list[str]) -> list[str]:
    kept: list[str] = []
    for token in tokens:
        if token in ("term", "terms") and kept and kept[-1] == "mid":
            kept.pop()
        elif token not in _MIDTERM_OR_FINAL:
            kept.append(token)
    return kept


def _words_refuse(text: str, prepares: bool) -> str | None:
    lower, tokens = _tokens(text)
    if prepares:
        tokens = _without_midterm(tokens)
    if not tokens:
        return None
    for reason, words in _WORD_RULES:
        if words & set(tokens):
            return reason
    joined = f" {' '.join(tokens)} "
    for phrase, reason in _PHRASES:
        if f" {phrase} " in joined:
            return reason
    if re.search(r"\bdue\s+in\s+\d", re.sub(r"[^a-z0-9]", " ", lower)):
        return _TIMED
    for token in tokens:
        if any(stem in token for stem in _STEMS) or ("exam" in token and not token.startswith("exampl")):
            return _QUIZ
    return None


def fully_decoded(text: str) -> str | None:
    """Percent-decoded until it stops changing; None when it won't decode or an escape is left."""
    for _ in range(4):
        if re.search(r"%(?![0-9A-Fa-f]{2})", text):
            return None
        try:
            decoded = unquote(text, errors="strict")
        except ValueError:
            return None
        if decoded == text:
            break
        text = decoded
    return None if re.search(r"%[0-9A-Fa-f]{2}", text) else text


def refusal(title: str, url: str, kind: str | None = None) -> str | None:
    """Why this item is never added, or None. The page's type decides first, then the title, then the address."""
    key = type_key(kind or "")
    if "quiz" in key or key in ("externaltool", "contextexternaltool", "lti", "assessment"):
        return _QUIZ
    if key == "assignment" or "submission" in key:
        return _SUBMIT
    prepares = _prepares(title)
    if reason := _words_refuse(title, prepares):
        return reason
    try:
        parts = urlsplit(url.strip())
        host = parts.hostname or ""
    except ValueError:
        return _UNKNOWN
    for reason, hosts in _HOST_RULES:
        if any(host == h or host.endswith("." + h) for h in hosts):
            return reason
    if host == "docs.google.com" and parts.path.lower().startswith("/forms"):
        return _SURVEY
    path, query = fully_decoded(parts.path), fully_decoded(parts.query)
    if path is None or query is None:
        return _UNKNOWN
    return _words_refuse(f"{path} {query}", prepares)


_LINK_NOTES = tuple(re.compile(note, re.I) for note in (
    r"\(?\s*links?\s+to\s+an\s+external\s+site\.?\s*\)?$",
    r"\(?\s*opens\s+in\s+(a\s+)?new\s+(tab|window)\.?\s*\)?$",
    r"\(?\s*external\s+link\.?\s*\)?$"))


def clean_title(title: str) -> str:
    """Without the notes school sites add for screen readers: "Links to an external site."."""
    title, before = title.strip(), None
    while title != before:
        before = title
        for note in _LINK_NOTES:
            title = note.sub("", title).strip()
    return title


_PASTED = re.compile(r"https?://[^\s<>\"']+")


def pasted_links(text: str, limit: int = 400) -> list[dict]:
    """The links in a pasted list: one or more a line, the words around a lone link being its title."""
    found, seen = [], set()
    for line in text.splitlines():
        urls = _PASTED.findall(line)
        words = clean_title(_PASTED.sub(" ", line).strip(" \t-*•·|:,;()[]<>\"'")) if len(urls) == 1 else ""
        for url in urls:
            url = url.rstrip(".,;)]")
            if url not in seen and len(url) <= 4000 and len(found) < limit:
                seen.add(url)
                found.append({"title": words[:1000], "url": url})
    return found


class Asking:
    """Outside links are never ticked for the person: ticking one asks, and only its own yes ticks it.
    Unticking forgets the yes."""

    def __init__(self):
        self.confirmed: set[str] = set()
        self.pending = ""

    def tap(self, item_id: str, asks: bool, selected: set[str]) -> None:
        if item_id in selected:
            selected.discard(item_id)
            self.confirmed.discard(item_id)
        elif asks and item_id not in self.confirmed:
            self.pending = "" if self.pending == item_id else item_id
        else:
            selected.add(item_id)

    def answer(self, item_id: str, yes: bool, selected: set[str]) -> None:
        if not item_id or self.pending != item_id:
            return
        self.pending = ""
        if yes:
            self.confirmed.add(item_id)
            selected.add(item_id)

    def may_add(self, item_id: str, asks: bool) -> bool:
        return not asks or item_id in self.confirmed
