"""direct: requests that name their target outright, the hits and the refusals."""
import pytest

from service.screen.contract import Action
from service.screen.direct import match, norm, settle
from service.screen.testing import (button, checkbox, field, make_node, make_snapshot, search, secure,
                                    textarea)


def pages():
    return make_snapshot("Pages", [
        button(1, "Export…"),
        button(2, "Export All…"),
        button(3, "Share"),
        make_node(4, "tab", "Layout"),
        make_node(5, "link", "Learn more"),
        checkbox(6, "Show Sidebar", checked="off"),
        checkbox(7, "Word Count", checked="on"),
        field(8, "Title:"),
        search(9),
        button(10, "Print", enabled=False),
        button(11, "Archive"),
        button(12, "Archive"),
        button(13, "OK"),
        make_node(14, "switch", "Dark Mode", checked="off"),
        button(15, "Delete"),
        checkbox(16, "Mixed bag", checked="mixed"),
        button(17, "Add Item"),
    ], title="Report")


def press(i):
    return [Action("press", id=i)]


# ---------------------------------------------------------------------------
# press shapes
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("request_, want", [
    ("click Export", 1),
    ("Click export.", 1),
    ("click the Export button", 1),
    ("press Export…", 1),
    ("tap on Share", 3),
    ("hit the share button", 3),
    ("choose the Layout tab", 4),
    ("select Layout", 4),
    ("open Learn more", 5),
    ("click the Learn more link", 5),
    ("push OK", 13),
    ("please click OK", 13),
    ("can you click OK please", 13),
    ('click "Export All…"', 2),
    ("click export all", 2),
    ("click Add Item", 17),        # role word inside a label: the full name matches first
])
def test_press_hits(request_, want):
    assert match(request_, pages()) == press(want)


@pytest.mark.parametrize("request_", [
    "click Archive",               # two with the same name
    "click Print",                 # disabled
    "click Exp",                   # a prefix never hits
    "click Export All Now",
    "click the Export link",       # the role word does not fit a button
    "click the Share tab",
    "click",
    "click the button",
    "open Safari",                 # not an element here: the model decides
    "export the document",         # not an imperative shape we know
    "click Export and Share",
    "save",                        # ambiguous, never a key shape
])
def test_press_refusals(request_):
    assert match(request_, pages()) is None


def test_exact_match_wins_over_longer_labels_and_prefix_alone_never_hits():
    only_longer = make_snapshot("Pages", [button(2, "Export All…")])
    assert match("click Export", only_longer) is None
    assert match("click Export", pages()) == press(1)


def test_one_enabled_and_one_disabled_with_the_same_name_presses_the_enabled():
    snap = make_snapshot("App", [button(1, "Save", enabled=False), button(2, "Save")])
    assert match("click Save", snap) == press(2)


def test_secure_fields_are_never_pressed():
    snap = make_snapshot("App", [make_node(1, "textfield", "Password", secure=True, can_press=True)])
    assert match("click Password", snap) is None


def test_norm():
    assert norm("Export…") == "export"
    assert norm("Don’t Save") == "don't save"
    assert norm("To:") == "to"
    assert norm("  Save   As... ") == "save as"


# ---------------------------------------------------------------------------
# toggles
# ---------------------------------------------------------------------------

def test_toggle_presses_only_when_state_differs():
    snap = pages()
    assert match("turn on Show Sidebar", snap) == press(6)
    assert match("check Show Sidebar", snap) == press(6)
    assert match("tick the Show Sidebar checkbox", snap) == press(6)
    assert match("turn Show Sidebar on", snap) == press(6)
    assert match("enable Dark Mode", snap) == press(14)
    assert match("switch on Dark Mode", snap) == press(14)
    assert match("turn off Word Count", snap) == press(7)
    assert match("uncheck Word Count", snap) == press(7)
    assert match("disable word count", snap) == press(7)


def test_toggle_already_as_asked_is_done():
    snap = pages()
    assert match("turn off Show Sidebar", snap) == [Action("done", text="Show Sidebar is already off")]
    assert match("check Word Count", snap) == [Action("done", text="Word Count is already on")]


def test_toggle_refusals():
    snap = pages()
    assert match("check Mixed bag", snap) is None
    assert match("turn on Export", snap) is None          # a button has no known state
    assert match("enable Teleport", snap) is None
    two = make_snapshot("App", [checkbox(1, "Bold"), checkbox(2, "Bold")])
    assert match("check Bold", two) is None
    off = make_snapshot("App", [checkbox(1, "Bold", enabled=False)])
    assert match("check Bold", off) is None


# ---------------------------------------------------------------------------
# text
# ---------------------------------------------------------------------------

def test_type_in_named_field():
    snap = pages()
    assert match("type Q4 numbers in the title field", snap) == [Action("set", id=8, text="Q4 numbers")]
    assert match("enter Q4 numbers into Title", snap) == [Action("set", id=8, text="Q4 numbers")]
    assert match('write "in the end" in the title', snap) == [Action("set", id=8, text="in the end")]
    assert match("type the meeting is in room four in the title field", snap) == \
        [Action("set", id=8, text="the meeting is in room four")]
    assert match("fill the title with Spring plan", snap) == [Action("set", id=8, text="Spring plan")]
    assert match("type lemon cake in the search field", snap) == [Action("set", id=9, text="lemon cake")]
    assert match("put hello in the search box", snap) == [Action("set", id=9, text="hello")]


def test_search_for():
    assert match("search for lemon cake", pages()) == [Action("set", id=9, text="lemon cake")]
    placeholder_only = make_snapshot("Music", [field(3, placeholder="Search")])
    assert match("search for jazz", placeholder_only) == [Action("set", id=3, text="jazz")]


def test_search_refusals():
    two = make_snapshot("App", [search(1), search(2, "Search mail")])
    assert match("search for lemon cake", two) is None
    none = make_snapshot("App", [field(1, "Title")])
    assert match("search for lemon cake", none) is None
    assert match("search for lemon cake in Safari", pages()) is None


def test_type_alone_goes_to_the_focused_empty_field():
    snap = make_snapshot("Notes", [field(1, "Title", focused=True), button(2, "Done")])
    assert match("type hello world", snap) == [Action("set", id=1, text="hello world")]
    filled = make_snapshot("Notes", [field(1, "Title", value="Old", focused=True)])
    assert match("type hello", filled) is None
    unfocused = make_snapshot("Notes", [field(1, "Title")])
    assert match("type hello", unfocused) is None
    on_button = make_snapshot("Notes", [button(1, "Go", focused=True)])
    assert match("type hello", on_button) is None


def test_text_refusals():
    snap = pages()
    assert match("type my address in the title field", snap) is None     # a referent, not text
    assert match("type hello in the body field", snap) is None           # no such field
    assert match("type hello in the password field",
                 make_snapshot("App", [secure(1, "Password")])) is None
    two = make_snapshot("App", [field(1, "Name"), field(2, "Name")])
    assert match("type Robin in the name field", two) is None
    body = make_snapshot("Mail", [textarea(1, "Message", value="Earlier words")])
    assert match("type hi in the message", body) is None                 # would wipe a text area
    empty_body = make_snapshot("Mail", [textarea(1, "Message")])
    assert match("type hi in the message", empty_body) == [Action("set", id=1, text="hi")]


# ---------------------------------------------------------------------------
# menus
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("request_, path", [
    ("File > Export…", ("File", "Export…")),
    ("open File > Export as PDF", ("File", "Export as PDF")),
    ("choose Format ▸ Font ▸ Bold", ("Format", "Font", "Bold")),
    ("go to the View menu > Show Sidebar", ("View", "Show Sidebar")),
    ("pick Edit -> Find", ("Edit", "Find")),
    ("File menu, Export", ("File", "Export")),
    ("open the File menu, Export as PDF", ("File", "Export as PDF")),
    ("in the File menu choose Export", ("File", "Export")),
    ("from the Edit menu, pick Select All", ("Edit", "Select All")),
    ("choose Export from the File menu", ("File", "Export")),
    ("open File, Export as PDF", ("File", "Export as PDF")),
    ("open Pages, Settings…", ("Pages", "Settings…")),
])
def test_menu_shapes(request_, path):
    assert match(request_, pages()) == [Action("menu", path=path)]


def test_menu_refusals():
    assert match("open Dana, the report", pages()) is None        # not a menu title or the app
    assert match("File > ", pages()) is None
    assert match("a > b > c > d > e", pages()) is None


# ---------------------------------------------------------------------------
# keys
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("request_, combo", [
    ("press return", "return"),
    ("press Enter", "enter"),
    ("hit escape", "escape"),
    ("press the tab key", "tab"),
    ("press cmd s", "cmd+s"),
    ("press Command+Shift+S", "cmd+shift+s"),
    ("press ⌘S", "cmd+s"),
])
def test_key_shapes(request_, combo):
    assert match(request_, pages()) == [Action("key", combo=combo)]


def test_key_refusals():
    assert match("press Delete", pages()) is None                  # a Delete button too
    assert match("press s", pages()) is None                       # one letter is not a key shape
    assert match("save", pages()) is None
    assert match("press delete", make_snapshot("App", [field(1, "Name")])) == [Action("key", combo="delete")]


# ---------------------------------------------------------------------------
# two steps
# ---------------------------------------------------------------------------

def test_two_steps_type_then_press():
    snap = make_snapshot("Recipes", [search(1), button(2, "Search"), button(3, "Clear")])
    assert match("type lemon cake in the search field and press Search", snap) == [
        Action("set", id=1, text="lemon cake"), Action("press", id=2)]
    assert match("type lemon cake in the search field, then press return", snap) == [
        Action("set", id=1, text="lemon cake"), Action("key", combo="return")]
    assert match("type salt and pepper in the search field and click Search", snap) == [
        Action("set", id=1, text="salt and pepper"), Action("press", id=2)]


def test_two_steps_type_alone_then_key():
    snap = make_snapshot("Notes", [field(1, "Title", focused=True)])
    assert match("type hello and press return", snap) == [
        Action("set", id=1, text="hello"), Action("key", combo="return")]


def test_two_steps_refusals():
    snap = make_snapshot("Recipes", [search(1), button(2, "Search"), button(3, "Go"), button(4, "Go")])
    assert match("type lemon cake in the search field and press Go", snap) is None     # two Go
    assert match("type lemon cake in the search field and press Nothing", snap) is None
    assert match("press Search and type lemon cake in the search field", snap) is None  # set must come first
    assert match("click Search and then click Search", snap) is None
    assert match("type cake in the search field and type pie in the search field", snap) is None


def test_empty_and_unrelated_requests():
    for request_ in ("", "   ", "what's on my screen?", "summarise this window", "hello"):
        assert match(request_, pages()) is None


# ---------------------------------------------------------------------------
# go to, scroll, a button in a named row
# ---------------------------------------------------------------------------

def site():
    return make_snapshot("Safari", [
        make_node(1, "link", "Pricing"),
        make_node(2, "link", "Pricing FAQ"),
        make_node(3, "tab", "Settings"),
        button(4, "Support"),
        make_node(5, "link", "Blog", enabled=False),
        make_node(6, "row", "Archive"),
    ], title="Home")


@pytest.mark.parametrize("request_, want", [
    ("go to the pricing page", press(1)),
    ("take me to the Pricing page", press(1)),
    ("switch to the settings tab", press(3)),
    ("go to the support page", press(4)),                 # a button counts for a page
    ("jump to the archive section", press(6)),            # a row counts for a section
    ("go to the pricing faq section", press(2)),          # the whole name, not 'Pricing'
])
def test_go_to_hits(request_, want):
    assert match(request_, site()) == want


@pytest.mark.parametrize("request_", [
    "go to the blog page",                                # disabled
    "go to the settings page tab",                        # not the shape
    "go to the archive page",                             # a row is not a page
    "go to the price page",                               # no control called that
])
def test_go_to_misses(request_):
    assert match(request_, site()) is None


def test_go_to_refuses_when_two_fit():
    snap = make_snapshot("Safari", [make_node(1, "link", "Pricing"), make_node(2, "link", "Pricing")])
    assert match("go to the pricing page", snap) is None


def scrolling(*areas):
    nodes = []
    for area_id, children in areas:
        nodes.append(make_node(area_id, "scrollarea", f"Area {area_id}"))
        nodes.extend(make_node(area_id * 100 + i, "text", value=f"line {i}", parent=area_id)
                     for i in range(children))
    return make_snapshot("Messages", nodes)


def test_scroll_shapes():
    one = scrolling((5, 2))
    assert match("scroll down", one) == [Action("scroll", id=5, direction="down")]
    assert match("scroll up to see older messages", one) == [Action("scroll", id=5, direction="up")]
    assert match("scroll back up", one) == [Action("scroll", id=5, direction="up")]
    assert match("scroll down", make_snapshot("Preview", [button(1, "Next")])) == \
        [Action("scroll", direction="down")]                                    # no area: the window
    two = scrolling((5, 2), (6, 7))
    assert match("scroll down", two) == [Action("scroll", id=6, direction="down")]   # the one holding most
    tie = scrolling((5, 3), (6, 3))
    assert match("scroll down", tie) == [Action("scroll", direction="down")]   # a tie: the window
    assert match("scroll down and click Next", one) is None                    # more than a scroll
    assert match("scroll through the list", one) is None                       # no direction


def contacts():
    return make_snapshot("Contacts", [
        make_node(1, "list", "Contacts"),
        make_node(2, "row", "Dana Example", parent=1),
        button(3, "Edit", parent=2),
        make_node(4, "row", "Priya Raman", parent=1),
        button(5, "Edit", parent=4),
        make_node(6, "row", "Jordan Lee", parent=1),
        button(7, "Edit", parent=6, enabled=False),
    ])


def test_in_row_presses_the_named_rows_control():
    snap = contacts()
    assert match("edit Priya Raman's contact", snap) == press(5)
    assert match("click Edit for Dana Example", snap) == press(3)
    assert match("edit Jordan Lee's contact", snap) is None                    # that one is turned off
    assert match("edit Sam Ortiz's contact", snap) is None                     # no such row
    assert match("edit Priya's contact", snap) is None                         # part of the name is not the row


@pytest.mark.parametrize("words", [
    "don't edit Priya Raman's contact", "do not edit Priya Raman's contact", "never edit Priya Raman's contact",
    "should I edit Priya Raman's contact", "edit Priya Raman's contact?", "can I edit Priya Raman's contact",
    "is it safe to edit Priya Raman's contact", "why edit Priya Raman's contact",
    "I would never edit Priya Raman's contact", "the edit on Priya Raman's contact was wrong",
])
def test_words_about_an_action_are_not_an_order(words):
    """A question, a "don't", or a sentence that only mentions the control never acts
    without the model: the named-row shape needs the control's name as the first word."""
    assert match(words, contacts()) is None


@pytest.mark.parametrize("words", ["don't click Export", "should I click Export?", "never press Export",
                                   "do not type hello in Search", "is there a Search field"])
def test_a_question_or_a_negation_matches_no_shape(words):
    snap = make_snapshot("Notes", [button(1, "Export"), make_node(2, "searchfield", "Search", can_set=True)])
    assert match(words, snap) is None


def test_in_row_refuses_when_two_controls_fit():
    snap = make_snapshot("Contacts", [
        make_node(2, "row", "Dana Example"), button(3, "Edit", parent=2),
        make_node(4, "row", "Priya Raman"), button(5, "Edit", parent=4),
    ])
    assert match("edit Dana Example and Priya Raman", snap) is None
    same = make_snapshot("Contacts", [
        make_node(2, "row", "Priya Raman"), button(3, "Edit", parent=2),
        make_node(4, "row", "Priya Raman"), button(5, "Edit", parent=4),
    ])
    assert match("edit Priya Raman's contact", same) is None


# ---------------------------------------------------------------------------
# settle: an ask or a fail without the model
# ---------------------------------------------------------------------------

def test_settle_two_controls_with_the_name_asks():
    snap = make_snapshot("Mail", [button(1, "Archive"), button(2, "Archive"), button(3, "Reply")])
    got = settle("click Archive", snap)
    assert got.kind == "ask" and got.text == "There are 2 things called Archive here. Which one do you mean?"
    assert settle("click Reply", snap) is None


def test_settle_two_names_holding_the_words_asks():
    snap = make_snapshot("Finder", [make_node(1, "row", "Report Q3.pdf"), make_node(2, "row", "Report Q4.pdf"),
                                    make_node(3, "row", "Budget.xlsx")])
    assert settle("open the report", snap).kind == "ask"
    assert settle("open the budget", snap) is None                              # only one holds it


def test_settle_a_named_control_turned_off_fails():
    snap = make_snapshot("Safari", [button(1, "Submit", enabled=False), button(2, "Save")])
    got = settle("click Submit", snap)
    assert got.kind == "fail" and got.text == "Submit is turned off right now"
    on = make_snapshot("Safari", [button(1, "Submit", enabled=False), button(2, "Submit")])
    assert settle("click Submit", on) is None                                   # one is on: not settled here


def test_settle_typing_what_is_not_given():
    snap = make_snapshot("Safari", [field(1, "Address line 1"), field(2, "Code")])
    got = settle("type my address in the address line", snap)
    assert got.kind == "ask" and got.text == "What should I type for my address?"
    for secret in ("type my password in the code field", "enter my PIN", "type my card number"):
        got = settle(secret, snap)
        assert got.kind == "fail" and "never types passwords" in got.text, secret
    assert settle("type 42 Elm Row in the address line", snap) is None         # the text is given
    assert settle('type "my address" in the address line', snap) is None      # quoted: typed as it is


@pytest.mark.parametrize("request_", ["click the blue button", "press the big red one",
                                      "tap the green icon"])
def test_settle_colour_or_place_words_ask(request_):
    got = settle(request_, pages())
    assert got.kind == "ask" and "colours" in got.text


@pytest.mark.parametrize("request_", ["delete the other one", "open that one", "click this one",
                                      "press the one on the left"])
def test_settle_pointing_words_ask(request_):
    got = settle(request_, pages())
    assert got.kind == "ask" and got.text == "Which one do you mean? Tell me its name."


def test_settle_leaves_the_rest_to_the_model():
    for request_ in ("make it bold", "click Share", "sort by size", 'rename it to "that one"'):
        assert settle(request_, pages()) is None, request_


def test_round5_note4_a_text_area_whose_text_could_not_be_read_is_not_replaced():
    unread = make_snapshot("Notes", [textarea(1, "Note", value_unread=True)])
    assert match("type buy milk into the note", unread) is None
    focused = make_snapshot("Notes", [textarea(1, "Note", value_unread=True, focused=True)])
    assert match("type buy milk", focused) is None
    assert match("type buy milk into the note", make_snapshot("Notes", [textarea(1, "Note")])) == \
        [Action("set", id=1, text="buy milk")]


# ---------------------------------------------------------------------------
# the menu bar by its title alone (real-app run 2026-12-19: "open the Format menu"
# went to the model, which pressed an unnamed button)
# ---------------------------------------------------------------------------

def textedit():
    return make_snapshot("TextEdit", [button(1, "Bold"), button(2, ""), field(3, "Title:")], title="Letter")


@pytest.mark.parametrize("request_, title", [
    ("open the Format menu", "Format"), ("go to the View menu", "View"), ("show the file menu", "File"),
    ("pull down the Edit menu", "Edit"), ("click the Window menu", "Window"),
    ("open the TextEdit menu", "TextEdit"), ("show the textedit menu", "TextEdit"),
    ("open Format menu", "Format"),
])
def test_a_menu_bar_title_alone_opens_that_menu(request_, title):
    assert match(request_, textedit()) == [Action("menu", path=(title,))]


@pytest.mark.parametrize("request_", [
    "open the Recent menu",          # not a bar title Harbor knows, nor the app's name
    "open the context menu", "open the Format menu and choose Bold", "what's in the Format menu",
    "don't open the Format menu",
])
def test_other_menu_words_are_left_to_the_model(request_):
    assert match(request_, textedit()) is None


@pytest.mark.parametrize("request_, path", [
    ("click File > New", ("File", "New")), ("go to File > New", ("File", "New")),
    ("File -> Export…", ("File", "Export…")), ("choose New from the File menu", ("File", "New")),
    ("in the File menu choose New", ("File", "New")),
])
def test_menu_paths_the_instant_route_sends_resolve_here(request_, path):
    assert match(request_, textedit()) == [Action("menu", path=path)]
