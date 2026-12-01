"""An HTML code block opens in Safari from one click, so the page it writes can't act."""
from pathlib import Path

RUNNER = (Path(__file__).resolve().parent.parent / "app" / "Sources" / "HarborApp" / "ScriptRunner.swift").read_text()



def test_html_block_opens_locked_down():
    # One click opens an HTML block in Safari with no card, so the written page can't act:
    # no script, no network, no form posts, no <base>, and no meta refresh.
    perform = RUNNER[RUNNER.index("static func perform"):RUNNER.index("static func runInTerminalConfirmed")]
    assert 'writeTemp(lockedDownHTML(code), ext: "html")' in perform
    policy = RUNNER[RUNNER.index("static let htmlPolicy"):RUNNER.index("static func lockedDownHTML")]
    for part in ("default-src 'none'", "form-action 'none'", "base-uri 'none'", "img-src data:"):
        assert part in policy, part
    assert "script-src" not in policy and "unsafe-eval" not in policy
    locked = RUNNER[RUNNER.index("static func lockedDownHTML"):RUNNER.index("static func writeTemp")]
    assert 'replacingOccurrences(of: "http-equiv", with: "data-harbor-blocked"' in locked
    assert locked.index("replacingOccurrences") < locked.index("let policy")
    temp = RUNNER[RUNNER.index("static func writeTemp"):RUNNER.index("static func shellQuote")]
    assert "0o700" in temp and "0o600" in temp and 'harbor-open-' in temp
