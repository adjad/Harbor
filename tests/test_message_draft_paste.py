"""Source contracts for the Messages draft script the app runs.

A draft must never send and never type into another app. The script is a Swift
string template, so these read the source text; they run nothing. The chat id
matching itself runs in tests/MessagesReaderRegression.swift.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SENDER = (ROOT / "app/Sources/HarborApp/OutboundSender.swift").read_text(encoding="utf-8")
READER = (ROOT / "app/Sources/HarborApp/MessagesReader.swift").read_text(encoding="utf-8")


def _draft() -> str:
    start = SENDER.index("static func draftMessage(")
    return SENDER[start:SENDER.index("static func markEmailRead(", start)]


def test_the_draft_is_pasted_never_typed():
    # A typed line feed is a Return, and Return sends in Messages.
    body = _draft()
    assert "escape(text)" not in body
    assert 'keystroke "v" using command down' in body
    assert [line.strip() for line in body.splitlines() if "keystroke" in line and not line.strip().startswith("//")] == ['keystroke "v" using command down']
    assert "borrowPasteboard(for: text)" in body
    restore = body[body.index("let restore = borrowPasteboard"):]
    assert restore.index("execute(paste)") < restore.index("restore()") < restore.index("ok: true")


def test_messages_must_be_in_front_right_before_the_paste():
    body = _draft()
    paste = body[body.index("let paste = "):body.index("func execute(")]
    assert paste.index('if frontmost of process "Messages" is false then return "NOTFRONT"') \
        < paste.index('keystroke "v" using command down')
    assert 'if pasted == "NOTFRONT" {' in body


def test_only_an_exact_one_to_one_chat_is_selected():
    body = _draft()
    assert "whose id contains" not in SENDER
    assert "MessageDeliveryCheck.oneToOneChatIDs(to)" in body
    assert "set hits to (every chat whose id is wantedID)" in body
    assert "if (count of hits) is 1 then" in body
    assert body.index('if didTarget is false then return "NOTFOUND"') < body.index("borrowPasteboard(for: text)")
    ids = READER[READER.index("static func oneToOneChatIDs("):]
    assert '["any", "iMessage", "SMS", "RCS"]' in ids and '"\\(service);-;\\(handle)"' in ids


def test_the_clipboard_is_restored_only_when_nothing_else_wrote_to_it():
    start = SENDER.index("private static func borrowPasteboard(")
    helper = SENDER[start:SENDER.index("static func markEmailRead(", start)]
    assert "let ours = pb.changeCount" in helper
    assert "guard pb.changeCount == ours else { return }" in helper
    assert "pb.writeObjects(saved)" in helper


def test_attributed_bodies_are_never_unarchived_insecurely():
    assert "requiresSecureCoding = false" not in READER
    assert 'decodeObject(forKey: "NSString")' not in READER
    assert 'decodeObject(of: NSString.self, forKey: "NSString")' in READER


def test_every_messages_store_open_waits_out_a_checkpoint():
    assert READER.count("sqlite3_open_v2(") == READER.count("sqlite3_busy_timeout(db,") == 3
