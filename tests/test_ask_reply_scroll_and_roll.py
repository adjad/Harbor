"""Ask shows a finished reply from its first line, and a reply that arrives whole
rolls in on screen.

Before: every streamed update and every finished reply scrolled Ask to the bottom,
so a long answer opened on its last line. The agent path checks its answer before
publishing it (service/agent/loop.py sets `stream = False`), so that answer came in
one `text` event and appeared all at once.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SWIFT = ROOT / "app" / "Sources" / "HarborApp"


def swift(name: str) -> str:
    return (SWIFT / name).read_text(encoding="utf-8")


def region(source: str, start: str, end: str) -> str:
    i = source.index(start)
    return source[i:source.index(end, i + len(start))]


def test_a_reply_scrolls_to_its_start_not_its_end():
    view = swift("OverlayView.swift")
    content = region(view, "@ViewBuilder private var content: some View {", "private static let askScrollKey")
    # The live answer no longer drags the view to the bottom on every update.
    assert ".onChange(of: model.answer) {" not in content
    assert ".onChange(of: model.answer.isEmpty)" in content
    # A finished reply goes to the start of its exchange, anchored at the top.
    assert 'model.turns.last?.role == "assistant"' in content
    jump = region(view, "private func scrollToReplyStart(", "\n    }\n")
    assert "anchor: .top" in jump and "anchor: .bottom" not in jump
    # Every turn carries its id so the question or reply can be scrolled to.
    assert "turnView(turn).id(turn.id)" in content
    assert '.id("liveAnswer")' in view


def test_a_paired_macs_result_shows_itself_and_leaves_a_streaming_reply_alone():
    # A node result is an assistant turn with no question of its own. It used to
    # scroll the earlier question to the top (the result below the fold) and, mid
    # reply, reset the latch so the finished reply jumped back to its question.
    view = swift("OverlayView.swift")
    content = region(view, "@ViewBuilder private var content: some View {", "private static let askScrollKey")
    added = region(content, ".onChange(of: model.turns.count) {", ".onChange(of: model.answer.isEmpty)")
    node = region(added, "if model.turns.last?.nodeResultID != nil {", "return\n")
    assert "liveAnswerShown" not in node and "model.answer.isEmpty" in node
    assert added.index("nodeResultID != nil") < added.index("let replyAlreadyShown = liveAnswerShown")
    jump = region(view, "private func scrollToReplyStart(", "\n    }\n")
    lead = region(jump, "if !hasLive, let node = model.turns.last, node.nodeResultID != nil {", "} else if")
    assert "target = node.id" in lead
    assert jump.index("target = node.id") < jump.index("target = question.id")


def test_the_checked_answer_is_never_streamed_unchecked():
    # The roll is on screen only: the service still publishes the agent's answer
    # after its checks, never token by token.
    loop = (ROOT / "service" / "agent" / "loop.py").read_text(encoding="utf-8")
    assert "# Verify before publication." in loop and "stream = False" in loop


def test_a_whole_answer_rolls_in_and_a_streamed_one_does_not():
    model = swift("OverlayModel.swift")
    text = region(model, 'case "text":', 'case "error":')
    assert "if answer.isEmpty { answerRollStart = Date() }" in text
    delta = region(model, 'case "delta":', 'case "text":')
    assert "answerRollStart" not in delta
    done = region(model, 'case "done":', "default: break")
    assert "t.rollsInFrom = answerRollStart" in done
    assert done.rstrip().count("answerRollStart = nil") == 1
    cleared = region(model, 'case "clear_answer":', 'case "confirm":')
    assert "answerRollStart = nil" in cleared

    view = swift("OverlayView.swift")
    assert "RollingMarkdown(text: model.answer, start: start, reduceMotion: reduceMotion)" in view
    assert "RollingMarkdown(text: turn.text, start: turn.rollsInFrom, reduceMotion: reduceMotion)" in view


def test_the_roll_is_short_and_lays_out_once():
    md = swift("MarkdownView.swift")
    roll = region(md, "struct RollingMarkdown: View {", "\n}\n")
    # Full height from the first frame: the panel resizes once.
    assert "MarkdownView(text: text).hidden()" in roll
    # Reduce Motion, no start, or a finished roll show the plain text.
    assert "finished || reduceMotion || start == nil" in roll
    assert "static let maxDuration: Double = 2.0" in roll
    # Cut at a word's end, open bold kept plain like a streamed answer.
    assert "isWhitespace" in roll and "StreamingMarkdown.withoutOpenBold(shown)" in roll
