"""actions: parsing the model's lines, the canonical form, the per-window grammar,
slots and key combos."""
import re

import pytest

from service.screen import actions, observe
from service.screen.actions import Action, ParseError, format_action, normalise_combo, parse, slots_from
from service.screen.testing import button, checkbox, field, make_node, make_snapshot, search, secure


# ---------------------------------------------------------------------------
# parse: every verb
# ---------------------------------------------------------------------------

def test_parse_every_verb():
    slots = {"$1": "lemon cake"}
    assert parse("press 12") == [Action("press", id=12)]
    assert parse('set 7 "hello there"') == [Action("set", id=7, text="hello there")]
    assert parse("set 7 $1", slots=slots) == [Action("set", id=7, text="lemon cake")]
    assert parse("key cmd+s") == [Action("key", combo="cmd+s")]
    assert parse('menu "File > Export…"') == [Action("menu", path=("File", "Export…"))]
    assert parse("scroll 9 down") == [Action("scroll", id=9, direction="down")]
    assert parse("scroll up") == [Action("scroll", direction="up")]
    assert parse('open "Safari"') == [Action("open", app="Safari")]
    assert parse('ask "Which account?"') == [Action("ask", text="Which account?")]
    assert parse("done") == [Action("done")]
    assert parse('fail "There is no Export button here"') == [Action("fail", text="There is no Export button here")]
    assert parse("fail") == [Action("fail")]


def test_parse_actions_then_done():
    got = parse("set 2 $1\npress 7\ndone", slots={"$1": "x"}, actions_per_turn=3)
    assert [a.kind for a in got] == ["set", "press", "done"]


def test_parse_is_tolerant_of_small_model_habits():
    reply = "\n```text\n- press 12  \n2. set 3 “hi there”\n* key Command+S\n```\n\n"
    got = parse(reply)
    assert got == [Action("press", id=12), Action("set", id=3, text="hi there"), Action("key", combo="cmd+s")]
    assert parse("Press 4") == [Action("press", id=4)]
    assert parse("1) press 4") == [Action("press", id=4)]
    assert parse("press #4") == [Action("press", id=4)]
    assert parse("`press 4`") == [Action("press", id=4)]
    assert parse("set 3 'single'") == [Action("set", id=3, text="single")]
    assert parse("open Safari") == [Action("open", app="Safari")]
    assert parse("menu File > Export…") == [Action("menu", path=("File", "Export…"))]
    assert parse('menu "Format ▸ Font ▸ Bold"') == [Action("menu", path=("Format", "Font", "Bold"))]
    assert parse("SCROLL DOWN") == [Action("scroll", direction="down")]


@pytest.mark.parametrize("reply, fragment", [
    ("", "write one action line"),
    ("   \n```\n```", "write one action line"),
    ("click 12", 'unknown verb "click"'),
    ("I will press the Export button", 'unknown verb "I"'),
    ("press", "press needs one element number"),
    ("press Export", "element number"),
    ("press 12 13", "one element number"),
    ("set 7", "set needs a number and text"),
    ("set 7 hello", "text in quotes"),
    ('set 7 "hello', "close the quotes"),
    ("set seven \"x\"", "element number"),
    ("set 7 $2", "no slot $2"),
    ("key cmd+banana", 'unknown key "banana"'),
    ("key cmd+shift", "needs a key"),
    ("key cmd+cmd+s", "cmd twice"),
    ("key s+cmd", "modifiers go before the key"),
    ('menu "File"', "menu needs a path"),
    ('menu "File > "', "menu needs a path"),
    ("scroll sideways", "scroll needs a direction"),
    ("scroll 9", "scroll needs a direction"),
    ("ask", "ask needs"),
    ('ask ""', "ask needs a question"),
    ("done\npress 3", "done must be the last line"),
    ("press 3\nask \"which?\"", "ask goes alone"),
    ("press 3\nfail \"x\"", "fail goes alone"),
    ("done\ndone", "only one of done"),
])
def test_parse_errors_are_short_and_specific(reply, fragment):
    with pytest.raises(ParseError) as err:
        parse(reply)
    assert fragment in str(err.value)
    assert len(str(err.value)) < 110


def test_parse_error_names_the_line_in_a_multi_line_reply():
    with pytest.raises(ParseError, match=r"^line 2: unknown verb"):
        parse("press 3\nclick 4\ndone", actions_per_turn=3)


def test_parse_slot_error_lists_slots():
    with pytest.raises(ParseError, match=r"no slot \$3; slots: \$1, \$2"):
        parse("set 1 $3", slots={"$1": "a", "$2": "b"})


def test_parse_enforces_actions_per_turn():
    assert len(parse("press 1\npress 2\ndone", actions_per_turn=2)) == 3
    with pytest.raises(ParseError, match="at most 1 action line per reply"):
        parse("press 1\npress 2", actions_per_turn=1)
    with pytest.raises(ParseError, match="at most 2 action lines"):
        parse("press 1\npress 2\npress 3", actions_per_turn=2)


# ---------------------------------------------------------------------------
# format
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("line", [
    "press 12", 'set 7 "hello"', "key cmd+shift+s", 'menu "File > Export…"', "scroll 9 down",
    "scroll left", 'open "Safari"', 'ask "Which one?"', 'fail "No such button"', "done", "fail",
])
def test_format_round_trips(line):
    action = parse(line)[0]
    assert format_action(action) == line
    assert parse(format_action(action)) == [action]


def test_format_escapes_what_would_break_a_line():
    assert format_action(Action("set", id=1, text='say "hi"\nbye')) == "set 1 \"say 'hi'\\nbye\""
    assert actions.format is format_action
    assert format_action(Action("done", text="ignored summary")) == "done"


def test_format_is_canonical_for_repeats():
    assert format_action(parse("key Command+Shift+S")[0]) == format_action(parse("key shift+cmd+s")[0])
    assert format_action(parse("menu File>Export…")[0]) == format_action(parse('menu "File > Export…"')[0])


# ---------------------------------------------------------------------------
# Key combos
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("raw, want", [
    ("Command+Shift+S", "cmd+shift+s"),
    ("shift+cmd+s", "cmd+shift+s"),
    ("⌘S", "cmd+s"),
    ("⇧⌘S", "cmd+shift+s"),
    ("cmd s", "cmd+s"),
    ("command-shift-s", "cmd+shift+s"),
    ("ctrl+cmd+q", "cmd+ctrl+q"),
    ("Option+Command+Escape", "cmd+alt+escape"),
    ("cmd+alt+esc", "cmd+alt+escape"),
    ("Return", "return"),
    ("enter", "enter"),
    ("esc", "escape"),
    ("backspace", "delete"),
    ("cmd+backspace", "cmd+delete"),
    ("cmd+,", "cmd+comma"),
    ("cmd+-", "cmd+minus"),
    ("page down", "pagedown"),
    ("down arrow", "down"),
    ("F5", "f5"),
    ("control+option+t", "alt+ctrl+t"),
    ("7", "7"),
])
def test_normalise_combo(raw, want):
    assert normalise_combo(raw) == want


@pytest.mark.parametrize("raw", ["", "cmd", "cmd+shift", "cmd+banana", "s+cmd", "a+b", "cmd+cmd+s",
                                 "hello world", "cmd+é"])
def test_normalise_combo_rejects_nonsense(raw):
    with pytest.raises(ValueError):
        normalise_combo(raw)


def test_combo_parts():
    assert actions.combo_parts("cmd+shift+s") == (frozenset({"cmd", "shift"}), "s")
    assert actions.combo_parts("return") == (frozenset(), "return")


# ---------------------------------------------------------------------------
# Grammar
# ---------------------------------------------------------------------------

def rule(grammar: str, name: str) -> str:
    m = re.search(rf"^{name} ::= (.*)$", grammar, re.M)
    return m.group(1) if m else ""


def ids_in(grammar: str, name: str) -> set[int]:
    return {int(x) for x in re.findall(r'"(\d+)"', rule(grammar, name))}


def window():
    return make_snapshot("Mail", [
        button(1, "Send"),
        button(2, "Archive", enabled=False),
        field(3, "To:"),
        field(4, "Subject:", enabled=False),
        secure(5, "Password"),
        checkbox(6, "Sign"),
        make_node(7, "scrollarea", "Messages"),
        make_node(8, "text", value="Words only"),
        search(9),
        button(10, "Hidden one"),
        make_node(11, "list", "Folders"),
    ])


def test_grammar_ids_follow_kind_enabled_secure_and_shown():
    snap = window()
    shown = {1, 2, 3, 4, 5, 6, 7, 8, 9, 11}       # 10 was trimmed away
    g = actions.grammar(snap, actions_per_turn=1, shown_ids=shown)
    assert ids_in(g, "pid") == {1, 6}             # not disabled 2, not unshown 10
    assert ids_in(g, "sid") == {3, 9}             # not disabled 4, not secure 5
    assert ids_in(g, "scid") == {7, 11}
    all_numbers = {int(x) for x in re.findall(r'"(\d+)"', g)}
    assert 10 not in all_numbers and 5 not in all_numbers and 2 not in all_numbers
    assert 4 not in all_numbers and 8 not in all_numbers


def test_grammar_from_reading_uses_its_shown_ids():
    snap = make_snapshot("App", [button(i, f"Button {i}") for i in range(1, 60)], focus_id=None)
    reading = observe.render(snap, budget_tokens=40)
    g = actions.grammar(reading, actions_per_turn=1)
    assert ids_in(g, "pid") == set(reading.shown)
    assert len(reading.shown) < 59


def test_grammar_leaves_out_verbs_with_no_target():
    g = actions.grammar(make_snapshot("Preview", [make_node(1, "text", value="Just words")]), actions_per_turn=1)
    assert "press" not in g and "pid" not in g
    assert '"set ' not in g and "sid" not in g
    assert "scid" not in g and '"scroll " dir' in g
    for verb in ('"key "', '"menu ', '"open ', '"ask "', '"fail"', '"done"'):
        assert verb in g


def test_grammar_slots_only_when_present():
    snap = make_snapshot("Notes", [field(1, "Title")])
    assert "slot" not in actions.grammar(snap, slots={})
    g = actions.grammar(snap, slots={"$1": "a", "$2": "b"})
    assert rule(g, "slot") == '"$1" | "$2"'
    assert rule(g, "text") == "str | slot"


def test_grammar_root_matches_actions_per_turn():
    snap = make_snapshot("Notes", [button(1, "A")])
    assert rule(actions.grammar(snap, actions_per_turn=1), "root") == 'act ("\\n" "done")? | end'
    g3 = rule(actions.grammar(snap, actions_per_turn=3), "root")
    assert g3 == 'act ("\\n" act ("\\n" act)?)? ("\\n" "done")? | end'
    assert rule(actions.grammar(snap), "end") == '"done" | "ask " say | "fail"'


def test_grammar_bounds_strings_and_lists_keys():
    g = actions.grammar(make_snapshot("Notes", [field(1, "Title")]))
    assert f"{{1,{actions.MAX_SET_CHARS}}}" in rule(g, "str")
    assert f"{{1,{actions.MAX_ASK_CHARS}}}" in rule(g, "say")
    assert rule(g, "mod") == '"cmd" | "shift" | "alt" | "ctrl"'
    assert '"return"' in rule(g, "keyname")
    assert rule(g, "combo") == '(mod "+")* keyname | (mod "+")+ [a-z0-9]'
    # every rule referenced is defined
    defined = set(re.findall(r"^(\w+) ::=", g, re.M))
    bodies = re.sub(r'"(?:[^"\\]|\\.)*"|\[[^\]]*\]', "", g)
    used = set(re.findall(r"\b([a-z]+)\b", " ".join(line.split("::=", 1)[1] for line in bodies.splitlines() if "::=" in line)))
    assert used <= defined, used - defined
    assert len(g) < 1500


def test_grammar_needs_a_snapshot():
    with pytest.raises(ValueError):
        actions.grammar("not a window")


# ---------------------------------------------------------------------------
# Slots
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("request_, want", [
    ("type the meeting moved to three in the subject field", {"$1": "the meeting moved to three"}),
    ("search for lemon cake", {"$1": "lemon cake"}),
    ('type "Hello, Dana!" in the message', {"$1": "Hello, Dana!"}),
    ("type “quoted smart” into the box", {"$1": "quoted smart"}),
    ('set the title to "Trip notes" and the tag to "travel"', {"$1": "Trip notes", "$2": "travel"}),
    ("write see you at noon into the body", {"$1": "see you at noon"}),
    ("put 42 Example Lane in the address field", {"$1": "42 Example Lane"}),
    ("fill the name field with Robin Sample", {"$1": "Robin Sample"}),
    ("please type hello world", {"$1": "hello world"}),
    ("type lemon cake in the search field and press Search", {"$1": "lemon cake"}),
    ("enter 1234 in the code box", {"$1": "1234"}),
])
def test_slots_found(request_, want):
    text, slots = slots_from(request_)
    assert text == request_                 # the model still sees the whole request
    assert slots == want


@pytest.mark.parametrize("request_", [
    "type my address in the search field",
    "type it in the box",
    "write a reply to Dana",
    "click Export",
    "type something nice in the subject",
    "type in the search field",
    "open the File menu",
    "type hello and press return",
])
def test_slots_conservative(request_):
    assert slots_from(request_)[1] == {}


def test_slots_dedupe_and_apostrophes_are_not_quotes():
    assert slots_from('type "a" then type "a" again')[1] == {"$1": "a"}
    assert slots_from("click Don't Save")[1] == {}
    assert slots_from("type 'x' in the name field")[1] == {"$1": "x"}


def test_slot_lines():
    assert actions.slot_lines({"$1": "lemon cake", "$2": "x"}) == '$1 = "lemon cake"\n$2 = "x"'


# ---------------------------------------------------------------------------
# Grammar built from the request
# ---------------------------------------------------------------------------

def form_window():
    return make_snapshot("Mail", [button(1, "Send"), field(3, "To:"), search(9), button(4, "Archive")])


def test_request_spans_are_word_runs_never_starting_at_the_first_word():
    spans = actions.request_spans("add milk, eggs to the list")
    assert "milk, eggs to the list" in spans and "milk" in spans and "milk," in spans
    assert not any(s.startswith("add") for s in spans)
    assert spans.index("milk, eggs to the list") < spans.index("milk")       # longest first
    assert actions.request_spans('type "hi" now') == ["now"]                 # a run holding a quote is left out
    assert actions.request_spans("hello") == ["hello"]                       # one word is its own run
    assert actions.request_spans("") == []


def test_wants_typing():
    for asks in ("type hello", "search for lemon cake", 'call it "Trip"', "go to page 5",
                 "email dana@example.com", "visit example.com", "add a contact named Ana",
                 "make a note titled Trip"):
        assert actions.wants_typing(asks), asks
    for not_ in ("make it bold", "throw away this note", "click Send", "sort by size"):
        assert not actions.wants_typing(not_), not_


def test_app_names():
    assert actions.app_names("open Safari") == ["Safari"]
    assert actions.app_names("open Safari and look up lemon cake")[0] == "Safari"
    assert "Safari and look" not in actions.app_names("open Safari and look up lemon cake")
    assert actions.app_names("switch to Mail") == ["Mail"]
    assert actions.app_names("launch Final Cut Pro") == ["Final Cut Pro", "Final Cut", "Final"]
    assert actions.app_names("open the first article") == []
    assert actions.app_names("open a new tab") == []
    assert actions.app_names("tidy up") == []


def test_grammar_with_a_request_types_only_its_words():
    g = actions.grammar(form_window(), request="type lemon cake in the To field")
    assert rule(g, "str") == '"\\"" span "\\""'
    spans = set(re.findall(r'"([^"]*)"', rule(g, "span")))
    assert "lemon cake" in spans and "type lemon cake" not in spans
    assert "[^" not in rule(g, "str")                         # no free text anywhere


def test_grammar_offers_set_only_when_the_request_asks_for_typing():
    g = actions.grammar(form_window(), request="archive this message")
    assert '"set ' not in g and "sid" not in g
    g = actions.grammar(form_window(), request="archive this message", slots={"$1": "x"})
    assert ids_in(g, "sid") == {3} and rule(g, "text") == "slot"


def test_grammar_search_field_is_a_target_only_for_searching():
    assert ids_in(actions.grammar(form_window(), request="type hello in the To field"), "sid") == {3}
    assert ids_in(actions.grammar(form_window(), request="search for hello"), "sid") == {3, 9}
    assert ids_in(actions.grammar(form_window(), request="find hello"), "sid") == {3, 9}
    assert ids_in(actions.grammar(form_window()), "sid") == {3, 9}          # without a request: all


def test_grammar_open_only_for_apps_the_request_names():
    g = actions.grammar(form_window(), request="open Safari")
    assert '"open \\"" app "\\""' in rule(g, "act") and rule(g, "app") == '"Safari"'
    assert '"open ' not in actions.grammar(form_window(), request="archive this message")
    assert '"open ' not in actions.grammar(form_window(), request="open the first message")
    assert '"open \\"" [^' in actions.grammar(form_window())                # without a request: any name


def test_grammar_slots_only_types_only_a_slot():
    g = actions.grammar(form_window(), request='type "hi there" in To', slots={"$1": "hi there"}, slots_only=True)
    assert rule(g, "text") == "slot" and rule(g, "str") == ""
    g = actions.grammar(form_window(), request='type hi there in To', slots={}, slots_only=True)
    assert rule(g, "text") == "str"                                         # no slot: the words still fit


def test_grammar_key_needs_a_modifier_for_a_letter_or_digit():
    combo = rule(actions.grammar(form_window()), "combo")
    keynames = rule(actions.grammar(form_window()), "keyname")
    assert "(mod \"+\")+ [a-z0-9]" in combo and "(mod \"+\")* [a-z0-9]" not in combo
    assert not re.search(r'"[a-z0-9]"', keynames)                          # no single letter is a named key
    assert '"return"' in keynames and '"escape"' in keynames


def test_grammar_ask_is_plain_words_and_fail_is_bare():
    g = actions.grammar(form_window())
    assert rule(g, "end") == '"done" | "ask " say | "fail"'
    assert rule(g, "say") == '"\\"" [A-Za-z0-9 ,\'?-]{1,%d} "\\""' % actions.MAX_ASK_CHARS
    assert actions.MAX_ASK_CHARS == 90


def test_grammar_done_with_action_false_keeps_done_alone():
    snap = form_window()
    assert rule(actions.grammar(snap, done_with_action=False), "root") == "act | end"
    assert rule(actions.grammar(snap, actions_per_turn=3, done_with_action=False), "root") == \
        'act ("\\n" act ("\\n" act)?)? | end'
    assert '"done"' in rule(actions.grammar(snap, done_with_action=False), "end")


def test_grammar_skip_press_leaves_ids_out():
    g = actions.grammar(form_window(), skip_press={1})
    assert ids_in(g, "pid") == {4}
    g = actions.grammar(form_window(), skip_press={1, 4})
    assert "pid" not in g and '"press ' not in g


def test_slots_from_a_tail_with_several_things_gives_no_slot():
    for several in ("type Jordan Lee as the name and jordan@example.com as the email",
                    "type Robin, Sample", "type note: buy milk", "type milk then eggs",
                    "fill the name field with Robin; Sample", "type a card saying hi",
                    "type a file called notes", "type a tag named work", "type tea with milk"):
        assert slots_from(several)[1] == {}, several
    assert slots_from("type hello world")[1] == {"$1": "hello world"}
    assert slots_from('type "Robin, Sample" in the name')[1] == {"$1": "Robin, Sample"}   # quotes still a slot
