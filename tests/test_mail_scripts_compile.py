"""Every AppleScript Harbor builds for Mail and Messages compiles against the app's dictionary.

A script with a syntax or terminology mistake only fails when it runs, inside Mail, on the
person's Mac: the scan then reads nothing and says so quietly. This renders each script from
the exact Swift builder text (invented values, including an account name with a quote and a
backslash) and compiles it with `osacompile`. Compiling loads the dictionary only: nothing is
sent to Mail or Messages, neither app is started, and no permission is needed.

Running them is a separate, opt-in step, because it reads the real mailbox and macOS asks
whether this terminal may control Mail:

    HARBOR_RUN_MAIL_SCRIPTS=1 python -m pytest -q -s tests/test_mail_scripts_compile.py -k run_in_mail

That runs only the scripts that read (never send, reply, move or flag), only while Mail is
already open, and prints how many lines each returned, never what they say.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app/Sources/HarborApp"
OSACOMPILE = "/usr/bin/osacompile"

EXPECTED = {
    *(f"reader-{kind}-{scope}" for kind in ("header", "history-full", "history-incremental", "bodyscan")
      for scope in ("unified", "account")),
    "reader-accounts", "reader-identity", "reply", "reply-all", "find-inbox-message",
    "find-inbox-message-any", "send-email", "forward-email", "forward-email-no-note",
    *(f"outbound-inline-{i}" for i in range(4)),
    "messages-shortcode", "messages-text", "messages-imessage", "messages-fallback",
}


def _dump_source() -> str:
    reader = (APP / "MailReader.swift").read_text()
    builders = reader[reader.index("    private func esc(_ s: String) -> String {"):
                      reader.index("    private var rawTimer: Timer?")]
    builders = builders.replace("    private func ", "    func ").replace("    private let ", "    let ")
    reply = (APP / "MailReplyScript.swift").read_text()
    outbound = (APP / "OutboundSender.swift").read_text()
    messages = outbound[outbound.index("    static func messageScript("):
                        outbound.index("    /// One run of a Messages script")]
    inline = re.findall(r'let script = """\n(.*?)\n\s*"""', outbound, flags=re.S)
    # Draft, mark read, archive, flag: a fifth inline script must be added to EXPECTED too.
    assert len(inline) == 4, len(inline)
    merge = (APP / "MailHistoryMerge.swift").read_text()
    cutoff = merge[merge.index("    static func appleScriptCutoff("):merge.index("    // MARK: - Row helpers")]
    cutoff = cutoff[:cutoff.rindex("    }") + 5]
    max_age = re.search(r"static let maxAgeDays = (\d+)", merge).group(1)
    floor = re.search(r"static let floor = (\d+)", (APP / "MailRecache.swift").read_text()).group(1)
    inline_funcs = "\n".join(
        f"    static func inline{i}(messageId: String, account: String, read: Bool, flagged: Bool, "
        f"subject: String, body: String, recipientLines: [String]) -> String {{\n"
        f'        let script = """\n{text}\n            """\n        return script\n    }}'
        for i, text in enumerate(inline))
    return f'''
{reply}
enum HistoryMerge {{
    static let maxAgeDays = {max_age}
{cutoff}
}}
enum MailRawWindow {{ static let floor = {floor} }}
final class Reader {{
    struct AccountTarget {{ let id: String; let label: String }}
{builders}
}}
enum Outbound {{
    static let noSMSAccount = "NO_SMS_ACCOUNT"
    static func escape(_ s: String) -> String {{ MailActionScript.escape(s) }}
{messages}
{inline_funcs}
}}
@main struct Dump {{
    static func main() {{
        var scripts: [String: String] = [:]
        let r = Reader()
        let odd = Reader.AccountTarget(id: "ACC-1F2E", label: "Work \\"Main\\" \\\\ Box")
        for (tag, acct) in [("unified", nil as Reader.AccountTarget?), ("account", odd)] {{
            scripts["reader-header-\\(tag)"] = r.headerScript(account: acct, limit: 60)
            scripts["reader-history-full-\\(tag)"] = r.historyBatchScript(account: acct, start: 1, count: 25)
            scripts["reader-history-incremental-\\(tag)"] = r.historyBatchScript(
                account: acct, start: 26, count: 25, cutoff: 1_790_000_000)
            scripts["reader-bodyscan-\\(tag)"] = r.rawScript(account: acct, start: 1, count: 25, cutoff: 1_790_000_000)
        }}
        scripts["reader-accounts"] = r.accountsScript
        scripts["reader-identity"] = r.identityScript
        let id = "<m1@example.test>"
        scripts["reply"] = MailReplyScript.build(messageID: id, account: "Work \\"Main\\"",
                                                 body: "Thanks, see you \\"then\\".\\nDana", replyAll: false)
        scripts["reply-all"] = MailReplyScript.build(messageID: id, account: "", body: "Thanks", replyAll: true)
        func inMail(_ body: String) -> String {{ "tell application \\"Mail\\"\\n" + body + "\\nend tell" }}
        scripts["find-inbox-message"] = inMail(MailActionScript.findInboxMessage(messageID: id, account: "Work"))
        scripts["find-inbox-message-any"] = inMail(MailActionScript.findInboxMessage(messageID: id))
        scripts["send-email"] = MailActionScript.sendEmail(to: ["dana@example.test"], cc: ["lee@example.test"],
                                                           subject: "Lunch \\"Friday\\"", body: "Noon?\\nA")
        scripts["forward-email"] = MailActionScript.forwardEmail(messageID: id, account: "Work",
                                                                 to: ["dana@example.test"], note: "FYI")
        scripts["forward-email-no-note"] = MailActionScript.forwardEmail(messageID: id, to: ["dana@example.test"], note: "")
        let lines = ["make new to recipient at end of to recipients with properties {{address:\\"dana@example.test\\"}}"]
        let inline = [Outbound.inline0, Outbound.inline1, Outbound.inline2, Outbound.inline3]
        for (i, make) in inline.enumerated() {{
            scripts["outbound-inline-\\(i)"] = make(id, "Work", true, true, "Lunch", "Noon?", lines)
        }}
        scripts["messages-shortcode"] = Outbound.messageScript(to: "55512", text: "STOP", shortCode: true, viaText: true)
        scripts["messages-text"] = Outbound.messageScript(to: "+15550100", text: "On my \\"way\\"", shortCode: false, viaText: true)
        scripts["messages-imessage"] = Outbound.messageScript(to: "+15550100", text: "On my way", shortCode: false, viaText: false)
        scripts["messages-fallback"] = Outbound.messageScript(to: "+15550100", text: "On my way", shortCode: false,
                                                              viaText: true, fallback: true)
        print(String(data: try! JSONSerialization.data(withJSONObject: scripts), encoding: .utf8)!)
    }}
}}
'''


def _compiles(source: str, scratch: Path) -> tuple[bool, str]:
    path = scratch / "candidate.applescript"
    path.write_text(source)
    done = subprocess.run([OSACOMPILE, "-o", str(scratch / "candidate.scpt"), str(path)],
                          capture_output=True, text=True, timeout=60)
    return done.returncode == 0, done.stderr.strip()


@pytest.fixture(scope="module")
def scripts(tmp_path_factory) -> tuple[dict[str, str], Path]:
    scratch = tmp_path_factory.mktemp("mail-scripts")
    if shutil.which("swiftc") is None or not Path(OSACOMPILE).is_file():
        pytest.skip("needs swiftc and osacompile")
    for app in ("Mail", "Messages"):
        usable, _ = _compiles(f'tell application "{app}"\n    get name\nend tell\n', scratch)
        if not usable:
            pytest.skip(f"osacompile cannot load {app}'s dictionary here")
    generated = scratch / "Dump.swift"
    generated.write_text(_dump_source())
    executable = scratch / "dump"
    built = subprocess.run(["swiftc", "-parse-as-library", "-swift-version", "5", "-module-cache-path",
                            str(scratch / "module-cache"), str(generated), "-o", str(executable)],
                           capture_output=True, text=True, timeout=300)
    assert built.returncode == 0, built.stderr[-4000:]
    ran = subprocess.run([str(executable)], capture_output=True, text=True, timeout=30)
    assert ran.returncode == 0, ran.stderr[-2000:]
    return json.loads(ran.stdout), scratch


def test_every_script_is_rendered(scripts):
    rendered, _ = scripts
    assert set(rendered) == EXPECTED
    assert all(text.strip() for text in rendered.values())


def test_every_mail_and_messages_script_compiles(scripts):
    rendered, scratch = scripts
    failed = {}
    for name, text in sorted(rendered.items()):
        ok, error = _compiles(text, scratch)
        if not ok:
            failed[name] = error[:300]
    assert not failed, failed


def test_account_names_are_escaped_into_the_scripts(scripts):
    rendered, _ = scripts
    for name in ("reader-header-account", "reader-bodyscan-account", "reader-history-full-account"):
        assert 'Work \\"Main\\" \\\\ Box' in rendered[name], name


def test_the_compile_check_catches_a_broken_script(scripts):
    rendered, scratch = scripts
    broken = rendered["reader-bodyscan-account"].replace("end tell", "end tel", 1)
    assert broken != rendered["reader-bodyscan-account"]
    assert not _compiles(broken, scratch)[0]
    misspelled = 'tell application "Mail"\n    set n to count of (messages of inbox whose red status is false)\nend tell\n'
    assert not _compiles(misspelled, scratch)[0]


READ_ONLY = ["reader-accounts", "reader-identity", "reader-header-unified",
             "reader-history-full-unified", "reader-bodyscan-unified"]


def _mail_is_open() -> bool:
    return subprocess.run(["/usr/bin/pgrep", "-x", "Mail"], capture_output=True).returncode == 0


@pytest.mark.skipif(os.environ.get("HARBOR_RUN_MAIL_SCRIPTS") != "1",
                    reason="opt-in (HARBOR_RUN_MAIL_SCRIPTS=1): runs the read-only scripts in Mail")
@pytest.mark.parametrize("name", READ_ONLY)
def test_read_only_scripts_run_in_mail(scripts, name):
    if not _mail_is_open():
        pytest.skip("Mail isn't open; this never starts it")
    rendered, _ = scripts
    assert not re.search(r"(?m)^\s*(send|delete|move|reply|forward|make new|set (read|flagged) status)\b",
                         rendered[name]), "only scripts that read are run here"
    done = subprocess.run(["/usr/bin/osascript", "-"], input=rendered[name],
                          capture_output=True, text=True, timeout=600)
    # An AppleScript failure names the command and the error number, never a message's text.
    assert done.returncode == 0, done.stderr.strip()[-300:]
    print(f"{name}: ran in Mail, {len(done.stdout.splitlines())} lines returned")
