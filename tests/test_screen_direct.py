"""direct: requests that name their target outright, the hits and the refusals."""
import pytest

from service.screen.contract import Action
from service.screen.direct import match, norm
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
