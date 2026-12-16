"""Search over an invented page, for pictures."""
from __future__ import annotations

from types import SimpleNamespace

TEXT = "The garden plan. The compost bin goes behind the shed. " * 12


def _hit(kind, prefix, match, suffix, start, line):
    return {"kind": kind, "prefix": prefix, "match": match, "suffix": suffix, "start": start, "end": start + 12, "line": line}


def _typed(*events, reason=""):
    def scene(ctx):
        def draw(view):
            view.model.start_reading("Garden plan")
            view.model.read(SimpleNamespace(ok=not reason, title="Garden plan", app="Document Viewer", path="", partial=False,
                                            text="" if reason else TEXT, reason=reason, reveal=lambda *_a: False))
            view.field.set_text("Where does the compost go?")
            view.model.query = view.field.text
            view.model.ask_anyway()
            if ctx.api.streams:
                ctx.api.streams[-1].send(*events)
                if view.model.citations:
                    view.model.show_source(view.model.citations[0])

        return draw

    return scene


FOUND = [{"event": "literal", "results": [_hit("literal", "The ", "compost bin", " goes behind the shed, out of the sun.", 17, 2),
                                          _hit("literal", "Turn the ", "compost", " every second week in summer.", 220, 14)]},
         {"event": "lexical", "results": [_hit("lexical", "Kitchen scraps go in the ", "green bin", " by the back door.", 400, 31)]},
         {"event": "semantic", "results": [_hit("semantic", "", "Leaves and cuttings are piled by the fence", " until spring.", 610, 48)]}]
ANSWER = {"event": "answer", "text": "Behind the shed, where it stays out of the sun.", "scope": "span",
          "citations": [{"n": 1, "start": 17, "end": 52, "preview": "The compost bin goes behind the shed, out of the sun."}]}

SCENES = {"answer": _typed(*FOUND, ANSWER, {"event": "done"}),
          "reading": _typed(*FOUND, {"event": "answering", "scope": "span"}),
          "not-found": _typed({"event": "answer_not_found", "can_widen": True}, {"event": "done"}),
          "closed-app": _typed(reason="This app doesn't share its text with other apps.")}
