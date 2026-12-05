"""Source contracts for the Mail scripts the app runs for triage, send and forward.

The scripts are Swift string templates, so these read the source text. They run
nothing and contact nothing. The native checks in tests/MailReplyScriptChecks.swift
build and compile the same scripts.
"""
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
SENDER = (ROOT / "app/Sources/HarborApp/OutboundSender.swift").read_text(encoding="utf-8")
SCRIPTS = (ROOT / "app/Sources/HarborApp/MailReplyScript.swift").read_text(encoding="utf-8")


def _function(source: str, name: str) -> str:
    """The text of one `static func`, up to the next member at the same depth."""
    start = source.index(f"static func {name}(")
    rest = source[start + 1:]
    following = re.search(r"\n    (?:private )?static (?:func|let) |\n    // |\n    /// ", rest)
    return source[start:start + 1 + (following.start() if following else len(rest))]


def test_triage_lookup_names_the_inbox_mailbox_the_way_the_reader_does():
    lookup = _function(SCRIPTS, "findInboxMessage")
    first = lookup.index('set mbx to mailbox "INBOX" of acct')
    retry = lookup.index('set mbx to mailbox "Inbox" of acct')
    assert first < retry
    # Mail's dictionary gives an account mailboxes, not an `inbox` property.
    assert "inbox of acct" not in lookup
    assert lookup.count("whose message id is") == 2
    assert 'if theMsg is missing value then error "\\(messageNotFound)"' in lookup
    # Triage without an account: a Message-ID in two accounts changes neither.
    assert "if theMsg is missing value then\n" not in lookup
    assert lookup.index("set acctHits to acctHits + 1") < lookup.index('if acctHits > 1 then error "\\(messageAmbiguous)"')


def test_mark_read_flag_and_archive_use_the_working_lookup():
    for name in ("markEmailRead", "archiveEmail", "flagEmail"):
        body = _function(SENDER, name)
        # The account the service names pins the search; with none, every account is looked in.
        assert "MailActionScript.findInboxMessage(messageID: messageId, account: account)" in body, name
        assert "unverifiedForwardLookup" not in body, name


def test_not_found_text_matches_the_sandbox_mirror():
    declared = re.search(r'static let messageNotFound = "([^"]+)"', SCRIPTS).group(1)
    mirror = (ROOT / "sandbox/outbound.py").read_text(encoding="utf-8")
    assert declared in re.sub(r'"\s*\n\s*"', "", mirror)


def test_forward_finds_its_message_the_way_triage_does_and_checks_before_send():
    # The old forward lookup asked for `inbox of acct`, which Mail's dictionary
    # does not have, so a forward never found its message. It is gone.
    assert "unverifiedForwardLookup" not in SENDER and "inbox of acct" not in SCRIPTS
    script = _function(SCRIPTS, "forwardEmail")
    assert script.index('set mbx to mailbox "INBOX" of acct') < script.index('set mbx to mailbox "Inbox" of acct')
    assert script.index('error "\\(messageNotFound)"') < script.index("set fwd to forward theMsg")
    guard = "if sendAnswer is not true then"
    for check in ("set visible of fwd to true", "set originalContent to (content of fwd)",
                  "\\(forwardLostOriginal)", "\\(forwardRecipientsChanged)", "\\(forwardIdentityChanged)",
                  "close fwd saving no", "set receipt to {"):
        assert script.index(check) < script.index(guard), check
    assert script.index(guard) < script.index("return receipt")
    # The forward carries no account either: a Message-ID in two accounts' inboxes
    # stops it before `forward`, instead of sending from whichever account came first.
    assert "if theMsg is missing value then\n" not in script
    assert script.index("set acctHits to acctHits + 1") < script.index(
        'if acctHits > 1 then error "\\(messageAmbiguous)" number \\(checkedBeforeSendNumber)')
    assert script.index('if acctHits > 1 then error "\\(messageAmbiguous)"') < script.index("set fwd to forward theMsg")
    assert '(messageAmbiguous, "ambiguous")' in SCRIPTS
    body = _function(SENDER, "forwardEmail")
    assert "MailActionScript.forwardEmail(messageID: messageId, to: to, note: body)" in body
    assert "MailActionScript.decodeForward(out)" in body
    assert 'extra: ["forward": receipt]' in body
    # Only a decoded receipt is a success.
    assert body.index("decodeForward") < body.index("ok: true")


def test_send_and_forward_treat_a_false_answer_from_mail_as_a_failure():
    # Mail's `send` answers a boolean and raises nothing when it refuses.
    guards = {"sendEmail": ("tell newMsg", 'if (send) is not true then error "\\(sendNotAccepted)"'),
              "forwardEmail": ("set sendAnswer to (send)", "if sendAnswer is not true then")}
    for name, (target, guard) in guards.items():
        script = _function(SCRIPTS, name)
        assert target in script and script.index(target) < script.index(guard), name
        assert not any(line.strip() == "send" for line in script.splitlines()), name
    # A forward Mail refused is closed unsent, and the error says so.
    forward = _function(SCRIPTS, "forwardEmail")
    after = forward[forward.index("if sendAnswer is not true then"):]
    assert after.index("close fwd saving no") < after.index('error "\\(forwardSendNotAccepted)"')
    wording = re.search(r'static let sendNotAccepted = "([^"]+)"', SCRIPTS).group(1)
    assert "check Mail before retrying" in wording


def test_the_app_sends_and_forwards_with_the_guarded_scripts():
    assert "MailActionScript.sendEmail(to: to, cc: cc, subject: subject, body: body)" in _function(SENDER, "sendEmail")
    assert "MailActionScript.forwardEmail(" in _function(SENDER, "forwardEmail")
    # No send in OutboundSender bypasses the guard: the only bare `send` lines
    # left are Messages' `send "…" to participant …`, which has no result.
    bare = [line.strip() for line in SENDER.splitlines() if line.strip() == "send"]
    assert bare == []


def test_only_the_automation_refusal_carries_the_fixed_code():
    # macOS error -1743 stops the Apple Event before Mail or Messages sees it.
    # The backend treats this code, and nothing else from the app, as proof
    # that a send never began (service/assistant/outbox.py).
    from service.assistant import outbox
    assert f'code == -1743 ? ["refusal": "{outbox._AUTOMATION_DENIED}"] : [:]' in SENDER
    assert SENDER.count('"refusal"') == 1
    for name in ("sendEmail", "sendMessage", "run", "runReply", "forwardEmail"):
        body = _function(SENDER, name)
        assert "extra: refusal(code)" in body, name
        assert "NSAppleScript.errorNumber] as? Int ?? 0" in body, name
    # A success never carries it.
    assert not re.search(r"ok: true[^\n]*refusal", SENDER)


def script_source():
    return _function(SENDER, "messageScript")


def _message_scripts():
    """messageScript's three scripts: short code, by text first, iMessage first."""
    script = _function(SENDER, "messageScript")
    short = script[script.index("if shortCode {"):script.index("if viaText && !fallback {")]
    text = script[script.index("if viaText && !fallback {"):script.rindex("return \"\"\"")]
    imessage = script[script.rindex("return \"\"\""):]
    return short, text, imessage


def test_a_short_code_is_texted_by_sms_and_never_by_imessage():
    # Messages accepts an iMessage send to a short code and then marks it Not
    # Delivered, so the old "iMessage, then SMS on error" order never reached SMS.
    body = _function(SENDER, "sendMessage")
    short, _text, rest = _message_scripts()
    assert "service type = SMS" in short and "iMessage" not in short and "try" not in short
    # The default route is iMessage; SMS is the fallback, run by sendMessage only.
    assert 'let service = fallback == viaText ? "iMessage" : "SMS"' in script_source()
    assert "try" not in rest and "on error" not in rest
    assert "messageScript(to: to, text: text, shortCode: shortCode, viaText: viaText)" in body
    assert ": shortCode ? noTextRelay" in body
    assert "(3...6).contains(t.count) && t.allSatisfy(\\.isNumber)" in _function(SENDER, "isShortCode")
    assert "Text Message Forwarding" in re.search(r'static let noTextRelay = "([^"]+)"', SENDER).group(1)


def test_a_sent_text_is_not_reported_as_delivered():
    from service.tools import action_tools
    source = (ROOT / "service/tools/action_tools.py").read_text(encoding="utf-8")
    assert 'return f"{MESSAGE_HANDED_OVER_PREFIX}{display}. {MESSAGE_HANDED_OVER}"' in source
    assert action_tools.MESSAGE_HANDED_OVER_PREFIX == "Handed to Messages for "
    assert 'if delivery == "failed":' in source and 'if delivery == "no_sms_account":' in source
    from service.tools.registry import classify_tool_outcome
    receipt = "Handed to Messages for 22821. " + action_tools.MESSAGE_HANDED_OVER
    assert "sent" in action_tools.MESSAGE_HANDED_OVER and not receipt.lower().startswith("message sent")
    assert classify_tool_outcome("send_message", receipt).status == "succeeded"


READER = (ROOT / "app/Sources/HarborApp/MessagesReader.swift").read_text(encoding="utf-8")


def test_the_app_reads_the_text_back_from_messages_before_answering():
    # tests/MessagesReaderRegression.swift runs the same read against a
    # synthetic store; this pins the query and the wiring.
    check = READER[READER.index("enum MessageDeliveryCheck"):READER.index("enum TypedStreamText")]
    query = check[check.index("static let query"):check.index("/// One look at the store.")]
    assert "WHERE m.is_from_me = 1 AND m.date >= ?" in query
    assert "JOIN handle h ON m.handle_id = h.ROWID" in query
    for column in ("m.is_sent", "m.is_delivered", "m.error", "m.service"):
        assert column in query
    assert "SQLITE_OPEN_READONLY" in check
    # An error on the row wins over any sent or delivered flag.
    assert check.index("!= 0 ? .failed") < check.index("? .delivered") < check.index("? .sent : .pending")
    body = _function(SENDER, "sendMessage")
    since = body.index("MessageDeliveryCheck.storeDate(")
    run = body.index("runMessageScript(script)")
    settle = body.index("MessageDeliveryCheck.settle(to: to, text: text, sinceNs: since)")
    assert since < run < settle
    assert '"delivery": seen.state.rawValue, "delivery_service": seen.service' in body
    # With no SMS account the short-code script stops before its send line.
    short = _message_scripts()[0]
    assert short.index('return "\\(noSMSAccount)"') < short.index("send ")
    assert 'static let noSMSAccount = "no_sms_account"' in SENDER


def test_a_person_reached_by_text_is_texted_through_the_sms_account_first():
    # 2026-11-15: an RCS contact's old iMessage handle took the send, then
    # Messages marked it Not Delivered (error 22) and nothing fell back.
    body = _function(SENDER, "sendMessage")
    _short, text, _imessage = _message_scripts()
    assert "is 0 then" in text and "service type = SMS" in text
    assert "try" not in text and "on error" not in text
    # The handle is normalised before the store lookup, the send and the read-back.
    handle = body.index("MessageDeliveryCheck.sendHandle(given)")
    last = body.index("MessageDeliveryCheck.lastWorkingService(to: to)")
    script = body.index("messageScript(to: to")
    assert handle < last < script
    assert 'lastService == "SMS" || lastService == "RCS"' in body
    assert '"delivery_error": seen.error' in body
    check = READER[READER.index("static func lastWorkingService"):READER.index("static let query")]
    assert "SQLITE_OPEN_READONLY" in check and "COALESCE(m.error, 0) = 0" in check
