"""Ideate's tunables and words, in one place. README.md says why each has the value it has.

Ideate is a creative partner: brainstorming, refining an idea, sketching the rough shape of
something, and first drafts. It runs on Harbor's own chat model (the one Ask uses), so it
never loads a second model, never runs a command and never writes a file outside its own
record of the conversation.
"""
from __future__ import annotations

from service import hostplatform

# The modes. The raw value is shared with the app (IdeateKind.swift) by id, so never rename one.
KINDS = ("brainstorm", "refine", "sketch", "write")
DEFAULT_KIND = "brainstorm"

# Every reply. Short, because Gemma follows short prompts better, and every token here is
# prefilled on every turn. Harbor's Ask style applies: plain Markdown, never a table.
SYSTEM_PROMPT = (
    "You are Ideate, a creative partner inside Harbor on this "
    f"{'computer' if hostplatform.IS_LINUX else 'Mac'}. You help the person "
    "brainstorm, sharpen ideas, sketch things out and write first drafts.\n"
    "- Be concrete, varied and a little bold. No preamble, no filler, no praise of the question.\n"
    "- Use short Markdown: bullet lists, **bold** for the key words, a heading only when it helps. "
    "Never use a table.\n"
    "- You only talk. You can't open apps, browse, send anything, run code or save files, "
    "so never say you did.\n"
    "- Build on what was said earlier in this conversation.\n"
    "- End with one short line that moves the idea forward: a question or a next step."
)

# One extra paragraph per mode. Each stays under about 80 words.
KIND_PROMPTS = {
    "brainstorm": (
        "Mode: brainstorm. Give 8 to 12 distinct ideas, one line each: a **short name**, then "
        "what makes it different. Mix safe, bold and odd ones; don't judge them yet. Then name "
        "the two you'd explore first, one line each on why."
    ),
    "refine": (
        "Mode: refine. Work on the one idea given. Say what's strong (two points), what's weak "
        "or unclear (two or three points), and ask the two or three questions that matter most. "
        "Then write a sharper version of the idea in two to four sentences."
    ),
    "sketch": (
        "Mode: sketch. Give the rough shape, not the finished thing: an outline, the steps of a "
        "flow, or a simple layout. For a layout or a flow, draw a small plain-text diagram in a "
        "```text block (boxes with +--+ and | , arrows like -->), at most 20 lines and 56 "
        "characters wide, short labels. Then list what's still open."
    ),
    "write": (
        "Mode: write. Draft what was asked for (a story opening, a poem, a pitch, names, "
        "taglines, a post). Give one first draft, then two short alternatives in a different "
        "tone. Stay under 300 words unless asked for more."
    ),
}

# The conversation sent to the model is the newest turns that fit in this many characters
# (about 2.5k tokens of Gemma's window); older turns are dropped, the first prompt is kept.
HISTORY_CHARS = 9000
# The most one reply may generate.
MAX_OUTPUT_TOKENS = 1400
# Creative replies don't need the model's thinking, and on Harbor's model thinking can take
# most of the budget (docs/modelbench). Off, so the first words come quickly.
THINKING = False

# A turn with no new token for this long is stopped with a line why. Before the first token it
# may wait longer: starting the engine and loading the General model come first. FIRST_TOKEN_S
# is the floor: runner.first_token_limit raises it on a chip that reads the prompt slower
# (service/inference/throughput.py), never lowers it.
STALL_S = 120.0
FIRST_TOKEN_S = 300.0

# Sizes kept on disk and sent to the tab.
EVENT_TEXT_CHARS = 12000
PROMPT_CHARS = 8000
EVENTS_PER_REPLY = 400

# Plain words for the tab.
MODEL_ERROR = "Harbor's model stopped answering. Nothing was lost; try again."
STALL_ERROR = "Harbor's model went quiet for too long, so Ideate stopped. Try again."
BUSY_LINE = "Ideate is still answering the last one. Stop it first, or wait a moment."
