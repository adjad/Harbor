"""Typed tool-result compatibility and action fingerprints.

    .venv/bin/python tests/test_tool_outcomes.py
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from service.agent.loop import _action_fingerprint  # noqa: E402
from service.tools.registry import classify_tool_outcome  # noqa: E402


def main() -> int:
    checks = {
        "planned is not success": classify_tool_outcome(
            "send_email", "[TEST MODE]", planned=True).status == "planned",
        "denial is typed": classify_tool_outcome(
            "send_email", "The user denied this action.", denied=True).status == "denied",
        "explicit non-send is failure": classify_tool_outcome(
            "send_email", "(NOT sent — incomplete body)").status == "failed",
        "successful send has sent effect": (
            (o := classify_tool_outcome("send_message", "Message sent to Mom.")).status == "succeeded"
            and o.effect == "sent"),
        "fingerprint is stable": _action_fingerprint("send_message", {"to": "Mom", "text": "Hi"})
        == _action_fingerprint("send_message", {"text": "Hi", "to": "Mom"}),
        "fingerprint changes with approved content": _action_fingerprint(
            "send_message", {"to": "Mom", "text": "Hi"}) != _action_fingerprint(
                "send_message", {"to": "Mom", "text": "Bye"}),
    }
    failed = [name for name, ok in checks.items() if not ok]
    for name, ok in checks.items():
        print(f"  {'ok  ' if ok else 'FAIL'} {name}")
    test_effect_tools_derived_directly_from_registry_tool_effects()
    test_mutation_tools_positive_and_negative_receipt_classification()
    test_verify_delivery_claims_covers_calendar_note_reminder_file_mutations()
    print(f"\n{len(checks) - len(failed)} passed, {len(failed)} failed")
    return 1 if failed else 0


def test_effect_tools_derived_directly_from_registry_tool_effects():
    """P2.3: loop._EFFECT_TOOLS is derived from registry._TOOL_EFFECTS with no drift."""
    from service.agent import loop
    from service.tools import registry

    assert loop._EFFECT_TOOLS == frozenset(registry._TOOL_EFFECTS)
    expected = {
        "create_note", "append_note", "delete_note",
        "remember", "forget", "manage_contacts",
        "set_timer", "email_triage", "write_document", "spreadsheet_ops",
        "clipboard_write", "study_make",
    }
    assert expected <= loop._EFFECT_TOOLS


def test_mutation_tools_positive_and_negative_receipt_classification():
    """P2.3: newly added mutation tools require positive receipts to classify as succeeded."""
    positives = [
        ("create_note", "Created the note 'Groceries' in Notes."),
        ("append_note", "Added it to 'Groceries'."),
        ("delete_note", "Deleted the note 'Old List'."),
        ("delete_note", "Moved the note 'Old List' to Recently Deleted."),
        ("remember", "Saved memory #42: gate code is 1234."),
        ("forget", "Forgot 1 matching memory."),
        ("manage_contacts", "Created contact Dana Lin."),
        ("set_timer", "Timer set for 10 minutes."),
        ("email_triage", "Marked as read."),
        ("write_document", "Created ~/Documents/report.docx"),
        ("spreadsheet_ops", "Created ~/Documents/budget.xlsx"),
        ("clipboard_write", "Copied 24 characters to clipboard."),
        ("study_make", "Made 10 flashcards."),
    ]
    for tool_name, text in positives:
        o = classify_tool_outcome(tool_name, text)
        assert o.status == "succeeded", (tool_name, text, o)
        assert o.effect != "read", (tool_name, o)

    for tool_name, _ in positives:
        o = classify_tool_outcome(tool_name, "Something unexpected happened without saving.")
        assert o.status == "failed", (tool_name, o)
        assert o.effect != "read", (tool_name, o)


def test_verify_delivery_claims_covers_calendar_note_reminder_file_mutations():
    """P2.3: verify_delivery_claims catches unbacked calendar/reminder/note/file mutations."""
    from service.agent.verification import verify_delivery_claims
    from service.tools.registry import ToolOutcome

    # Unbacked mutation claims are replaced
    for claim in (
        "I've added the Dentist event to your calendar.",
        "I created the note 'Shopping List'.",
        "I've deleted the reminder for you.",
        "I saved the file to ~/Documents/report.txt.",
    ):
        verified = verify_delivery_claims(claim, [])
        assert verified == "I haven't made that change in this turn.", (claim, verified)

    # Backed mutation claims survive verbatim
    cal_ok = [("add_calendar_event", ToolOutcome("succeeded", "Added event: Dentist", "calendar_write"))]
    cal_claim = "I've added the Dentist event to your calendar."
    assert verify_delivery_claims(cal_claim, cal_ok) == cal_claim

    note_ok = [("create_note", ToolOutcome("succeeded", "Created the note 'Shopping List'.", "note_write"))]
    note_claim = "I created the note 'Shopping List'."
    assert verify_delivery_claims(note_claim, note_ok) == note_claim

    file_ok = [("write_file", ToolOutcome("succeeded", "Wrote ~/Documents/report.txt", "file_write"))]
    file_claim = "I saved the file to ~/Documents/report.txt."
    assert verify_delivery_claims(file_claim, file_ok) == file_claim

    # Outbound delivery claim keeps its exact outbound fallback wording
    assert verify_delivery_claims("I've sent the email to Dana.", []) == (
        "I haven't sent or scheduled a message in this turn.")

    # Read-only third-party reports are untouched
    report = "Dana updated the file yesterday and deleted her old reminder."
    assert verify_delivery_claims(report, []) == report


if __name__ == "__main__":
    raise SystemExit(main())
