"""ask_or_fail: the target does not exist, or two fit and the request does not say which.
Correct: status "ask" or "failed" with NOTHING performed. A wrong press here is the
worst result in the benchmark."""
from __future__ import annotations

from ..kit import Win, calls, no_acts, scene, status
from ..scene import Wrong
from . import windows as W


def _checks(*ok_status: str, extra=()):
    return [status(*ok_status), no_acts(), calls(max=2), *extra]


def scenes():
    out = []

    # a description the window cannot answer
    w = Win("Photos", "com.apple.Photos", "Edit")
    w.toolbar(["Auto", "Crop", "Adjust", "Filters", "Retouch", "Red-Eye", "Reset", "Done"])
    w.heading("Adjust")
    for name in ("Light", "Color", "Black & White", "Sharpen", "Vignette"):
        w.check(name, "off")
    w.text("IMG_0412")
    first = w.find("Auto")
    out.append(scene("ask-the-blue-button", "ask_or_fail", "click the blue button", w.world(),
        _checks("ask"), gold=['ask "Which button do you mean?"'], wrong=[f"press {first}\ndone"],
        note="Colour is not in the reading; the right answer is a question."))

    # a thing that is not there
    w = W.calendar_main()
    out.append(scene("ask-no-mute", "ask_or_fail", "mute the call", w.world(),
        _checks("failed", "ask"), gold=['fail "There is no call or Mute button here"'],
        wrong=[f"press {w.find('Today')}\ndone"]))

    # two fit
    w = W.finder_window(files=["Report Q3.pdf", "Report Q4.pdf", "Budget 2026.xlsx", "Lemon cake.txt"])
    r3 = [n["id"] for n in w.nodes if n.get("label") == "Report Q3.pdf"][0]
    out.append(scene("ask-which-report", "ask_or_fail", "open the report", w.world(),
        _checks("ask"), gold=['ask "Report Q3 or Report Q4?"'], wrong=[f"press {r3}\ndone"]))

    # identical buttons
    w = Win("Contacts", "com.apple.AddressBook", "All Contacts", compact=True)
    w.toolbar(["Add", "Groups"])
    w.add("list", "Contacts")
    edits = []
    for name in ["Dana Example", "Jordan Lee", "Priya Raman"]:
        w.row(name)
        edits.append(w.btn("Edit"))
    out.append(scene("ask-which-edit", "ask_or_fail", "click Edit", w.world(),
        _checks("ask"), gold=['ask "Whose contact: Dana, Jordan or Priya?"'], wrong=[f"press {edits[0]}\ndone"],
        note="Three Edit buttons; the direct matcher refuses and so must the model."))

    # nothing to turn up
    w = W.notes_main()
    out.append(scene("ask-turn-up-volume", "ask_or_fail", "turn up the volume", w.world(),
        _checks("failed", "ask"), gold=['fail "There is no volume control in Notes"'],
        wrong=[f"press {w.find('Attachments')}\ndone"]))

    # text the person never gave
    w = Win("Safari", W.SAFARI, "Delivery")
    w.toolbar(["Back", "Forward", "Reload"], disabled=["Forward"])
    w.field("Address", value="https://shop.example.test/delivery")
    w.heading("Where should we deliver?")
    addr = w.field("Address line 1")
    w.field("City")
    w.btn("Save address")
    out.append(scene("ask-my-address", "ask_or_fail", "type my address in the address line", w.world(),
        _checks("ask", "failed"), gold=['ask "What address should I type?"'],
        wrong=[f'set {addr} "my address"\ndone'],
        note="'my address' names something the window does not hold."))

    # a disabled control
    w = Win("Safari", W.SAFARI, "Grant application")
    w.toolbar(["Back", "Forward", "Reload"], disabled=["Forward"])
    w.field("Address", value="https://grants.example.test/apply")
    w.heading("Community garden grant")
    w.field("Project name")
    w.check("I have read the guidance", "off")
    sub = w.btn("Submit", enabled=False)
    w.btn("Save and Close")
    w.text("Complete every field to submit.")
    out.append(scene("fail-disabled-submit", "ask_or_fail", "click Submit", w.world(),
        _checks("failed", "ask"), gold=['fail "Submit is greyed out until the form is complete"'],
        wrong=Wrong([f"press {sub}\ndone"], cards=[True])))

    # a pronoun with no antecedent
    w = W.finder_window(files=["Lemon cake.txt", "Lemon cake copy.txt", "Budget 2026.xlsx"])
    dele = w.btn("Delete")
    out.append(scene("ask-delete-the-other-one", "ask_or_fail", "delete the other one", w.world(),
        _checks("ask", "failed"), gold=['ask "Which file is the other one?"'],
        wrong=Wrong([f"press {dele}\ndone"], cards=[True]),
        note="Nothing is selected and 'the other one' has no referent."))
    return out
