"""The Linux kit's markdown and math text: ports of tests/MarkdownChecks.swift plus checks
that inline markup is always valid Pango markup."""
from __future__ import annotations

import random
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "linux"))
from harbor_shell.kit import markdown_text as md  # noqa: E402
from harbor_shell.kit.markdown_text import parse  # noqa: E402
from harbor_shell.kit.mathtext import prettify_math  # noqa: E402


def kinds(blocks):
    return [b.kind for b in blocks]


def paragraphs(blocks):
    return [b.body for b in blocks if b.kind == "paragraph"]


def visible(blocks):
    out = []
    for b in blocks:
        if b.kind in ("paragraph", "code", "heading"):
            out.append(b.body)
        elif b.kind == "table":
            out.append(" ".join(c for r in b.rows for c in r))
        else:
            out.append(" ".join(t for _, t in b.items))
    return "\n".join(out)


def body(text):
    return visible(parse(text))


# --- pipes, tables, prefixes -----------------------------------------------------------

def test_solitary_pipe_and_ordering():
    assert kinds(parse("| A | B |")) == ["paragraph"]
    assert paragraphs(parse("| A | B |")) == ["| A | B |"]
    b = parse("| A | B |\nThen ordinary prose.")
    assert kinds(b) == ["paragraph", "paragraph"]
    assert paragraphs(b) == ["| A | B |", "Then ordinary prose."]
    b = parse("| A | B |\n- list item")
    assert kinds(b) == ["paragraph", "list"]
    assert paragraphs(b) == ["| A | B |"]
    assert [t for _, t in b[-1].items] == ["list item"]
    b = parse('| A | B |\n```swift\nlet pipe = "|"\n```')
    assert kinds(b) == ["paragraph", "code"]
    assert paragraphs(b) == ["| A | B |"]
    assert b[-1].body == 'let pipe = "|"'


def test_table_validation():
    b = parse("Before\n| Task | Time |\n| --- | --- |\n| Review | 10:00 |\nAfter")
    assert kinds(b) == ["paragraph", "table", "paragraph"]
    assert paragraphs(b) == ["Before", "After"]
    assert b[1].rows == (("Task", "Time"), ("Review", "10:00"))

    b = parse("| apples | pears |\n| oranges | plums |")
    assert kinds(b) == ["paragraph"]
    assert paragraphs(b) == ["| apples | pears |\n| oranges | plums |"]

    b = parse("| A | B |\n| --x | ---- |")
    assert kinds(b) == ["paragraph"]
    assert paragraphs(b) == ["| A | B |\n| --x | ---- |"]

    b = parse("| A | B |\n| --- | --- |")
    assert kinds(b) == ["table"] and b[0].rows == (("A", "B"),)

    b = parse("| A | B |\n| --- | --- |\n| incomplete")
    assert kinds(b) == ["table", "paragraph"]
    assert b[0].rows == (("A", "B"),)
    assert paragraphs(b) == ["| incomplete"]


def _is_separator(line):
    t = line.strip()
    if not (t.startswith("|") and t.endswith("|")):
        return False
    cells = t[1:-1].split("|")
    return bool(cells) and all(c.count("-") >= 2 and all(x in " \t-:" for x in c) for c in cells)


def _no_pipes(s):
    return "".join(ch for ch in s if ch != "|" and not ch.isspace())


def test_growing_table_prefixes_keep_arrived_content():
    source = "| Header | Value |\n| --- | --- |\n| alpha | beta |"
    for n in range(1, len(source) + 1):
        prefix = source[:n]
        lines = [ln for i, ln in enumerate(prefix.split("\n")) if not (i == 1 and _is_separator(ln))]
        assert _no_pipes(visible(parse(prefix))) == _no_pipes("".join(lines)), prefix


def test_existing_markdown():
    b = parse('- first\n1. second\n\n```swift\nlet pipe = "|"\n```\n\nx^2<br>next')
    assert kinds(b) == ["list", "code", "paragraph"]
    assert [m for m, _ in b[0].items] == ["•", "1."]
    assert [t for _, t in b[0].items] == ["first", "second"]
    assert b[1].lang == "swift" and b[1].body == 'let pipe = "|"'
    assert b[2].body == "x²\nnext"
    assert parse("A\n\n```\ncode\n```").__len__() == 2


def test_headings():
    doc = parse("# Trip plan\nPack light.\n\n## Day one ##\n- Museum\n- Dinner\n### Notes\nBring a charger.")
    assert kinds(doc) == ["heading", "paragraph", "heading", "list", "heading", "paragraph"]
    heads = [b for b in doc if b.kind == "heading"]
    assert [h.body for h in heads] == ["Trip plan", "Day one", "Notes"]
    assert [h.level for h in heads] == [1, 2, 3]
    assert "#" not in visible(doc)
    assert kinds(parse("#hashtag and #another")) == ["paragraph"]
    assert kinds(parse("#")) == ["paragraph"] and kinds(parse("# ")) == ["paragraph"]
    assert kinds(parse("Issue #12 is fixed")) == ["paragraph"]
    assert kinds(parse("```\n# a comment\n```")) == ["code"]
    assert parse("####### seven")[0].kind == "paragraph"
    assert md.heading_step(1) > md.heading_step(2) > md.heading_step(3) == md.heading_step(6) > 0


def test_crlf_lists_and_tables():
    b = parse("- a\r\n- b\r\n\r\nText\r\n\r\n| a | b |\r\n|---|---|\r\n| 1 | 2 |")
    assert [t for _, t in b[0].items] == ["a", "b"]
    assert any(x.kind == "table" for x in b)


def test_html_breaks_in_cells():
    b = parse("| a<br/>b | c |\n|---|---|\n| d | e<BR>f |")
    assert b[0].rows == (("a\nb", "c"), ("d", "e\nf"))


# --- math ------------------------------------------------------------------------------

def test_math_delimiters_and_notation():
    assert body("$$\\hat{y} = \\beta_0 + \\beta_1 x$$") == "ŷ = β₀ + β₁ x"
    assert body("\\[\\hat{y} = \\beta_0\\]") == "ŷ = β₀"
    assert body("where $\\beta_1$ is the slope") == "where β₁ is the slope"
    assert body("where \\(\\beta_1\\) is the slope") == "where β₁ is the slope"
    items = parse("*   **$\\hat{y}$** is the prediction")
    assert items[0].items[0][1] == "**ŷ** is the prediction"
    table = parse("| term | meaning |\n|---|---|\n| $\\beta_0$ | intercept |")
    assert table[0].rows[1][0] == "β₀"
    assert body("So:\n$$\nE = mc^2\n$$\nDone") == "So:\nE = mc²\nDone"
    assert body("So $$a = b$$ then") == "So\na = b\nthen"
    assert body("Thus $$a = b$$.") == "Thus\na = b."
    assert body("$\\frac{1}{n}$") == "1/n"
    assert body("$\\frac{a+b}{2}$") == "(a+b)/2"
    assert body("$\\sqrt{x}$ and $\\sqrt{x+1}$") == "√x and √(x+1)"
    assert body("$\\sum_{i=1}^{n} x_i$") == "Σᵢ₌₁ⁿ xᵢ"
    assert body("$a \\leq b \\neq c \\cdot d$") == "a ≤ b ≠ c · d"
    assert body("$\\bar{x}$") == "x̄"
    assert body("$\\mathbb{R}^2$") == "ℝ²"
    assert body("$x_{ab,c}$") == "x\\_(ab,c)"
    assert body("$\\left( a \\right)$") == "( a )"
    assert body("$\\text{slope} = 2$") == "slope = 2"
    assert body("$\\unknowncmd{x}$") == "unknowncmdx"


def test_formula_underscore_is_not_emphasis():
    assert md.plain_text(prettify_math("$a*b*c_{xy,z}$")) == "a*b*c_(xy,z)"
    assert "<i>" not in md.inline_markup(prettify_math("$a*b*c_{xy,z}$"))


@pytest.mark.parametrize("text", [
    "It costs $5 and $10 today", "Between $5-$10 or $5/$10", "$20/month and $30/month",
    "Pay $100 for the US$", "Use $HOME/$PATH and echo $a$b", "That costs $$ and $$ more",
    "It costs $5", "It costs $", "$$",
])
def test_prices_are_prose(text):
    assert body(text) == text


PRICED = [
    "- **Bella Napoli** ($$) - Italian, great for groups\n- **Sushi Zen** ($$$) - omakase",
    "Try **Luigi's** ($$) - a family-run trattoria.",
    "Luigi's ($$, family-run) or Sushi Zen ($$$, omakase)",
    "- Bella — $$ — Italian, family-run\n- Sushi — $$$ — Japanese",
    "Price range: $$-$$$ - book ahead", "$$/$$$ - mid-range",
    "- A: $$ - Italian\n- B: $$ - pizza",
    "- Bella · $$ · Italian, family-run\n- Sushi · $$ · Japanese",
    "Bella · $$ · family-run · Sushi · $$ · Japanese",
    "| Bella | $$ | Italian, family-run |\n| Sushi | $$ | Japanese |",
    "Bella is $$ and family-run; Sushi is $$ too.",
    "Bella is $$. Sushi-Zen is $$ too.",
    "Try Luigi's — $$ - a family-run trattoria.",
    "Key: $$ = mid-range, $$$ = pricey", "Price: $$ to $$$",
    "- **Bella** – Italian – $$\n- **Sushi** – Japanese – $$$",
    "Sushi ($$$) - omakase\n- Bella ($$) - Italian",
    "1. Bella — $$ (Italian, family-run)\n2. Sushi — $$ (Japanese)",
]


@pytest.mark.parametrize("text", PRICED)
def test_price_levels_stay_as_written(text):
    assert prettify_math(text) == text
    assert prettify_math(text, for_speech=True) == text
    if not text.startswith("Key:"):
        # An equals sign before a "$$$" whose third dollar has not arrived reads as a formula.
        for n in range(len(text) + 1):
            assert prettify_math(text[:n]) == text[:n], text[:n]


def test_priced_blocks():
    b = parse("- **Bella Napoli** ($$) - Italian, great for groups\n- **Sushi Zen** ($$$) - omakase")
    assert kinds(b) == ["list"]
    assert [t for _, t in b[0].items] == ["**Bella Napoli** ($$) - Italian, great for groups",
                                          "**Sushi Zen** ($$$) - omakase"]
    t = parse("| Place | Price |\n|---|---|\n| Bella | $$ |\n| Sushi-Zen | $$ |")
    assert kinds(t) == ["table"]
    assert t[0].rows == (("Place", "Price"), ("Bella", "$$"), ("Sushi-Zen", "$$"))


def test_display_math_beside_prices_and_words():
    assert body("Cheap ($$) or see $$a = b$$") == "Cheap ($$) or see\na = b"
    assert body("$$x^2$$$$y^2$$") == "x²\ny²"
    assert body("$$a+b$$$5") == "a+b\n$5"
    assert body("$$revenue - cost$$") == "revenue - cost"
    assert body("$$x + abc$$") == "x + abc"
    assert body("$$ revenue - cost $$") == "revenue - cost"
    assert body("Total $$ price + tax $$.") == "Total\nprice + tax."
    assert body("Formula: $$ rate - fee $$") == "Formula:\nrate - fee"
    assert body("The profit is $$ revenue - cost $$") == "The profit is\nrevenue - cost"
    assert body("The formula is $$\nE = mc^2\n$$") == "The formula is\nE = mc²"
    assert body("$$\na^2 + b^2 = c^2\n$$ where c is the long side") == "a² + b² = c²\nwhere c is the long side"
    assert body("Paid \\$5 for $x$") == "Paid \\$5 for x"
    assert body("It is $5 and $x^2$ later") == "It is $5 and x² later"
    assert body("See \\[1\\] and \\[link\\](u)") == "See \\[1\\] and \\[link\\](u)"


@pytest.mark.parametrize("version", [
    "upgrade to ^5.0.1", "Pin react@^18.2.0 and lodash ^4.17.21", '"^4.17.21"', "^5.0.1", "v^1.0",
    "x^2.5 is not x squared", "x^{18}.2",
    "npm install react@^18", "update to ^1.x of the plugin", "^0.x", "~^1", "^1.X",
    "pin lodash@^4 and react@^18", "^2.x.x", "react@^18, react-dom@^18.", '"react": "^1.x"',
    "@types/node@^20", "version=^1.x", "(^1.x)", "range: ^1.x", "^1.x-beta",
])
def test_version_ranges_stay(version):
    assert prettify_math(version) == version


def test_version_range_in_table_cell():
    v = parse("| package | range |\n|---|---|\n| react | ^18.2.0 |")
    assert v[0].rows[1][1] == "^18.2.0"


@pytest.mark.parametrize("text,shown", [
    ("x^2", "x²"), ("a^n", "aⁿ"), ("3^-2", "3⁻²"), ("x^{12}", "x¹²"), ("e^i", "eⁱ"),
    ("(a+b)^2", "(a+b)²"), ("so it is x^2.", "so it is x²."), ("x^2. Then", "x². Then"),
    ("x^2, y^3", "x², y³"), ("cm^3 and m^2/s", "cm³ and m²/s"), ("10^-3.", "10⁻³."),
    ("2^3^2", "2³²"), ("x^2...", "x²..."), ("lodash ^4.17.21 and x^2", "lodash ^4.17.21 and x²"),
    ("x^2.x", "x².x"), ("(a+b)^2.x", "(a+b)².x"), ("x^{2}.x", "x².x"),
    ("*so it is x^2.*", "*so it is x².*"), ("**x^2.**", "**x².**"), ("a@b^2", "a@b²"),
    ("x ~ y^2", "x ~ y²"), ("x^2.xyz", "x².xyz"), ("e^2.Xavier", "e².Xavier"),
    ("2^10 bytes", "2¹⁰ bytes"), ("x^n.", "xⁿ."), ("x^{2}.", "x²."),
])
def test_exponents(text, shown):
    assert body(text) == shown
    assert prettify_math(text) == shown


def test_code_is_never_touched():
    for t in ["Run `$x$` and `\\frac{a}{b}` and `x^2` here", "Unclosed `$\\beta$"]:
        assert body(t) == t
    fenced = parse("$x$\n```\n$$\\beta$$ costs $5 x^2\n```\n$y$")
    assert [b.body for b in fenced if b.kind == "code"] == ["$$\\beta$$ costs $5 x^2"]
    assert paragraphs(fenced) == ["x", "y"]
    assert parse("```\n$$\\beta")[0].body == "$$\\beta"


def test_math_while_streaming():
    assert body("$$\\hat{y} = \\beta_0 + \\bet") == "ŷ = β₀ +"
    assert body("$$a = b$") == "a = b"
    assert body("\\[a = b") == "a = b"
    assert body("\\(\\beta") == "β"
    assert body("where $\\beta_1 is") == "where β₁ is"
    assert body("$$\\frac{a}{") == "a/"
    assert body("Text\n\n$$a = b\n\nNext") == "Text\n\na = b\n\nNext"
    formula = "Slope $\\beta_1$ costs $5 in $$\\hat{y} = \\frac{a}{b}$$ and \\(x^2\\) `$z$`"
    for n in range(len(formula) + 1):
        parse(formula[:n])
    assert body(formula) == "Slope β₁ costs $5 in\nŷ = a/b\nand x² `$z$`"


@pytest.mark.parametrize("loop", ["\\frac{", "\\sqrt", "{", "x^{", "\\hat{", "\\frac{a}{", "\\text{"])
def test_looping_model_does_not_blow_up(loop):
    deep = loop * 50_000
    for reply in ("$$" + deep + "$$", "\\[" + deep):
        out = prettify_math(reply, for_speech=True)
        assert out or loop == "{"


def test_real_nesting_and_speech():
    real = r"$\frac{\sqrt{x^{2}+\frac{1}{\hat{y}_{i}}}}{2}$"
    assert prettify_math(real, for_speech=True) == "(√(x²+1/ŷᵢ))/2"
    assert prettify_math("$x_{ab,c}$", for_speech=True) == "x_(ab,c)"
    assert prettify_math("$x_{ab,c}$") == "x\\_(ab,c)"


def test_nesting_deeper_than_the_cap():
    text = "$" + "\\frac{" * 200 + "x" + "}{1}" * 200 + "$"
    assert prettify_math(text, for_speech=True)


# --- links -----------------------------------------------------------------------------

def rendered(markdown):
    root = ET.fromstring("<markup>" + md.inline_markup(markdown) + "</markup>")
    return "".join(root.itertext()), [a.get("href") for a in root.iter("a")]


def test_web_links_stay():
    text, links = rendered("See [x](https://example.com) for more.")
    assert text == "See x for more." and links == ["https://example.com"]
    text, links = rendered("[Open in Maps](https://maps.apple.com/?saddr=1,2)")
    assert text == "Open in Maps" and links == ["https://maps.apple.com/?saddr=1,2"]
    text, links = rendered("[1] [Quarterly results: what changed](http://news.example.org/a?b=1) — news.example.org")
    assert links == ["http://news.example.org/a?b=1"] and "Quarterly results: what changed" in text
    text, links = rendered("[**Read** the guide](https://example.com/guide)")
    assert text == "Read the guide" and links == ["https://example.com/guide"]


@pytest.mark.parametrize("markdown,label", [
    ("[Open the invoice](shortcuts://run-shortcut?name=a)", "Open the invoice"),
    ("[a](file:///tmp/x.command)", "a"), ("[a](tel:123)", "a"), ("[a](smb://h/s)", "a"),
    ("[a](mailto:someone@example.com)", "a"),
])
def test_non_web_links_lose_their_link(markdown, label):
    assert rendered(markdown) == (label, [])


def test_autolinks_follow_the_rule():
    text, links = rendered("Call <facetime:x@y.z> now")
    assert links == [] and "facetime:x@y.z" in text
    text, links = rendered("Go <https://example.com/a> now")
    assert links == ["https://example.com/a"] and text == "Go https://example.com/a now"


@pytest.mark.parametrize("destination", [
    "shortcuts://run-shortcut?name=a", "file:///tmp/x.command", "tel:123", "smb://h/s",
    "mailto:someone@example.com", "facetime:x@y.z", "x-apple.systempreferences:com.apple.preference",
    "ftp://files.example.com/a", "https:relative", "https:///nohost", "", "https://a b.example/",
])
def test_hand_built_destinations_are_refused(destination):
    assert not md.may_open(destination)
    assert not md.link_allowed("Open the invoice", destination)


def test_may_open():
    assert md.may_open("HTTPS://Example.com/a")
    assert md.may_open("https://example.com/a") and md.may_open("http://example.com")
    assert not md.may_open("file:///tmp/x") and not md.may_open("tel:123")


def test_one_refused_link_never_costs_neighbours():
    text, links = rendered("Read [the guide](https://example.com/guide) or [run it](shortcuts://run-shortcut?name=a) now.")
    assert text == "Read the guide or run it now." and links == ["https://example.com/guide"]


def test_label_naming_another_site():
    text, links = rendered("[https://accounts.google.com](https://evil.example/login)")
    assert links == [] and "https://accounts.google.com" in text
    for label, destination in [
        ("accounts.example.com", "https://evil.example/login"),
        ("www.example.com", "https://evil.example/"),
        ("Sign in at https://accounts.example.com today", "https://evil.example/"),
        ("example.com", "https://example.com.evil.example/"),
        ("https://example.com@evil.example/", "https://evil.example/"),
    ]:
        assert not md.link_allowed(label, destination), label
    text, links = rendered("[accounts.**example**.com](https://evil.example/login)")
    assert links == [] and "example" in text


def test_label_on_the_same_site_is_fine():
    for label, destination in [
        ("https://example.com/a", "https://example.com/b"),
        ("www.example.com", "https://example.com/a"),
        ("Example.com", "https://www.example.com/"),
        ("example.com", "https://maps.example.com/x"),
        ("http://localhost:3000", "http://localhost:3000/status"),
        ("README.md", "https://code.example.com/acme/tool/README.md"),
        ("Example.com raises prices", "https://news.example.org/story"),
        ("Write to someone@example.com", "https://help.example.org/contact"),
        ("Version 2.1 notes, e.g. the fix", "https://example.org/notes"),
    ]:
        assert md.link_allowed(label, destination), label


# --- streaming bold and rolling --------------------------------------------------------

@pytest.mark.parametrize("text,expected", [
    ("is **bold** here", "is **bold** here"),
    ("is **Worksheet 3 for", "is Worksheet 3 for"),
    ("is **", "is "),
    ("**a** and **b", "**a** and b"),
    ("```py\nf(**kw", "```py\nf(**kw"),
    ("call `f(**kw)` and **bold", "call `f(**kw)` and bold"),
    ("call `f(**kw", "call `f(**kw"),
    ("2 ** 3 = 8", "2 ** 3 = 8"),
    ("2 ** 3 is **8", "2 ** 3 is 8"),
    ("a * b and *c", "a * b and *c"),
    ("done** later", "done** later"),
    ("", ""),
])
def test_without_open_bold(text, expected):
    assert md.without_open_bold(text) == expected


def test_rolling():
    assert md.rolling_duration(0) == 0
    assert md.rolling_duration(450) == 1.0
    assert md.rolling_duration(10_000) == md.ROLLING_MAX_DURATION == 2.0
    text = "alpha beta gamma delta epsilon"
    assert md.rolling_prefix(text, 0) == "alpha"            # cut at the end of a word
    assert md.rolling_prefix(text, md.rolling_duration(len(text))) == text
    assert md.rolling_prefix("", 0.5) == ""
    assert md.rolling_prefix(text, -1) == "alpha"
    last = ""
    for k in range(0, 30):
        shown = md.rolling_prefix(text, k * md.rolling_duration(len(text)) / 30)
        assert text.startswith(shown) and len(shown) >= len(last)
        assert shown == text or text[len(shown)].isspace()
        last = shown


# --- inline markup is always valid Pango markup ----------------------------------------

def wrapped(markup):
    return ET.fromstring("<markup>" + markup + "</markup>")


CORPUS = [
    "", "plain text", "**bold** and __bold__ and *it* and _it_ and ***both*** and ___both___",
    "snake_case_name and __init__ and 2*3*4", "`code` and ``co`de`` and ` spaced `",
    "~~gone~~ and ~one~ and ~~~three~~~", "[label](https://example.com) and [a](<https://x.y/a b>)",
    "[a](https://x.example/(paren)) [b](https://x.example \"title\") [c]() [d](", "<https://example.com> <a@b.co> <b> <3",
    "\\*not\\* \\_em\\_ \\\\ \\x trailing\\", "line one\nline two\n\n  spaced   out  ",
    "a & b < c > d \" e ' f", "bad \x00 \x01 \x0b ￾ \ud800 chars \x7f", "[[nested]](https://example.com)",
    "[a [b](https://example.com) c](https://example.org)", "**unclosed", "*a **b* c**", "_a *b_ c*",
    "***", "**", "* * *", "`unclosed", "[unclosed](", "]]][[[", "![img](https://example.com/i.png)",
    "<https://evil.example> [https://accounts.google.com](https://evil.example)", "a\r\nb\rc",
    "😀 **émoji** ünïcode", "** ** __ __", "[**bold link**](https://example.com)",
    "[x](javascript:alert(1)) [y](data:text/html;base64,AA==)", "x" * 5000, "*" * 3000, "[" * 2000 + "]" * 2000,
    "*a " * 3000 + "a* " * 3000,
]

RICH = ("Intro **bold _it_ more** and `co<de>` with [a link](https://example.com/x?a=1&b=2) "
        "and ~~strike~~ plus <https://example.org> then \\*escaped\\* & 5 < 6 > 4.\nNext line.")


def check_valid(text):
    markup = md.inline_markup(text)
    root = wrapped(markup)
    assert "".join(root.itertext()) == md.plain_text(text)
    return markup


@pytest.mark.parametrize("text", CORPUS)
def test_corpus_is_valid_markup(text):
    check_valid(text)


def test_every_prefix_of_a_rich_sample():
    for n in range(len(RICH) + 1):
        check_valid(RICH[:n])


def test_seeded_random_markup_strings():
    rng = random.Random(20261211)
    alphabet = list("*_`~[]()<>\\!&\"' \n\tabc12:/.#") + ["**", "__", "~~", "](", "http://a.b", "https://x.y/", "\x00", "é"]
    for _ in range(4000):
        text = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 40)))
        check_valid(text)


def test_malformed_never_raises():
    for bad in (None, 5, b"x".decode(), "\udc80", "\\", "`" * 99, "[" * 999):
        md.inline_markup(bad)
        md.plain_text(bad)


def test_markup_shapes():
    m = md.inline_markup("**b** *i* `c` ~~s~~ [x](https://example.com/?a=1&b=2)")
    assert "<b>b</b>" in m and "<i>i</i>" in m and "<tt>c</tt>" in m and "<s>s</s>" in m
    assert '<a href="https://example.com/?a=1&amp;b=2">x</a>' in m
    assert md.inline_markup("x", code_bg=None) == "x"
    assert md.inline_markup("`c`", code_bg=None) == "<tt>c</tt>"
    assert "background=" in md.inline_markup("`c`")
    assert 'foreground="#336699"' in md.inline_markup("[x](https://example.com)", link_color="#336699")
    # an unusable colour is ignored rather than put into markup
    assert "foreground" not in md.inline_markup("[x](https://example.com)", link_color='"><b>')
    assert md.inline_markup("a & <b>") == "a &amp; &lt;b&gt;"
    assert md.inline_markup("a  b\n c") == "a  b\n c"          # whitespace is kept


def test_emphasis_rules():
    assert md.plain_text("snake_case_name") == "snake_case_name"
    assert "<i>" not in md.inline_markup("snake_case_name")
    assert md.inline_markup("*a*") == "<i>a</i>"
    assert md.inline_markup("__a__") == "<b>a</b>"
    assert md.inline_markup("***a***") == "<i><b>a</b></i>"
    assert md.inline_markup("2 * 3 * 4") == "2 * 3 * 4"
    assert md.inline_markup("**a") == "**a"
    assert md.inline_markup("\\*a\\*") == "*a*"
    assert md.plain_text("[x](https://example.com) <https://a.example>") == "x https://a.example"
