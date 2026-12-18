"""observe: a window as numbered lines, trimming to a budget, and diffs."""
from dataclasses import replace

from service.screen import observe
from service.screen.testing import (button, checkbox, field, make_node, make_snapshot, secure,
                                    text, textarea)


def mail():
    return make_snapshot("Mail", [
        button(1, "Send"),
        field(2, "To:", value="dana@example.com"),
        field(3, "Subject:"),
        textarea(4, "Message body", focused=True),
        checkbox(5, "Sign with key"),
    ], title="New Message", modal=True, default_id=1)


def test_render_format_matches_the_design():
    r = observe.render(mail(), budget_tokens=500)
    assert r.text.splitlines() == [
        "Mail · New Message (dialog)",
        '1 button "Send" default',
        '2 field "To:" ="dana@example.com"',
        '3 field "Subject:" empty',
        '4 textarea "Message body" focused empty',
        '5 checkbox "Sign with key" off',
    ]
    assert r.shown == frozenset({1, 2, 3, 4, 5})
    assert r.fresh and r.changed and r.left_out == 0
    assert r.tokens == observe.estimate_tokens(r.text)
    assert r.snapshot is not None


def test_flags_only_when_true_and_roles_shortened():
    snap = make_snapshot("Finder", [
        button(1, "Cancel"),
        button(2, "Go", enabled=False),
        make_node(3, "tab", "Recents", selected=True),
        make_node(4, "searchfield", "Search", value="cake"),
        make_node(5, "list", "Files", more=40),
        make_node(6, "group"),                      # unlabelled container: skipped
        make_node(7, "menubutton", "Action"),
        checkbox(8, "Hidden", checked="mixed"),
        make_node(9, "scrollarea"),                 # unlabelled but scrolls: kept
    ], cancel_id=1)
    lines = observe.render(snap, budget_tokens=500).text.splitlines()
    assert lines[0] == "Finder"
    assert '1 button "Cancel" cancel' in lines
    assert '2 button "Go" disabled' in lines
    assert '3 tab "Recents" selected' in lines
    assert '4 search "Search" ="cake"' in lines
    assert '5 list "Files" (+40 more)' in lines
    assert not any(line.startswith("6 ") for line in lines)
    assert '7 menu "Action"' in lines
    assert '8 checkbox "Hidden" mixed' in lines
    assert "9 scroll" in lines
    assert all("enabled" not in line and "False" not in line for line in lines)


def test_secure_value_never_printed():
    node = replace(secure(1, "Password"), value="hunter2-invented")
    r = observe.render(make_snapshot("Bank", [node]), budget_tokens=200)
    assert "hunter2" not in r.text
    assert '1 field "Password" secure' in r.text
    assert "empty" not in r.text


def test_text_nodes_show_their_words_and_long_text_is_clipped():
    long = "word " * 60
    snap = make_snapshot("Notes", [text(1, "Hello there"), button(2, "x" * 200), text(3, long)])
    lines = observe.render(snap, budget_tokens=1000).text.splitlines()
    assert lines[1] == '1 text "Hello there"'
    assert len(lines[2]) < 70 and lines[2].endswith('…"')
    assert len(lines[3]) < 85


def test_quotes_and_newlines_in_labels_do_not_break_lines():
    snap = make_snapshot("Notes", [button(1, 'Say "hi"\nnow')])
    line = observe.render(snap, budget_tokens=100).text.splitlines()[1]
    assert line == "1 button \"Say 'hi' now\""


def test_placeholder_used_when_no_label():
    snap = make_snapshot("Safari", [field(1, placeholder="Search or enter website name")])
    assert '1 field "Search or enter website name" empty' in observe.render(snap, budget_tokens=100).text


def test_header_variants():
    assert observe.header_line(make_snapshot("Notes", title="Notes")) == "Notes"
    assert observe.header_line(make_snapshot("Notes", title="")) == "Notes"
    assert observe.header_line(make_snapshot("Notes", title="Groceries")) == "Notes · Groceries"
    r = observe.render(make_snapshot("Notes", [button(1, "A")], truncated=True), budget_tokens=100)
    assert "(window cut short)" in r.text


def test_estimate_tokens():
    assert observe.estimate_tokens("") == 0
    assert observe.estimate_tokens("a b c d") >= 4            # never below the word count
    assert observe.estimate_tokens("x" * 64) == 20             # by characters
    assert observe.estimate_tokens('1 button "Send" default') >= 6


def big_window(n=80, focus=None):
    nodes = [text(i, f"Paragraph number {i} with some words") for i in range(1, n + 1)]
    nodes += [button(100, "Export"), button(101, "Cancel"), button(102, "Archive"),
              field(103, "Title", focused=(focus == 103))]
    return make_snapshot("Pages", nodes, default_id=100, cancel_id=101, focus_id=focus)


def test_trimming_respects_budget_and_reports_left_out():
    snap = big_window()
    r = observe.render(snap, budget_tokens=120)
    assert r.tokens <= 120
    assert r.left_out > 0
    assert r.text.splitlines()[-1] == f"({r.left_out} more not shown)"
    # controls survive before plain text
    assert {100, 101, 102, 103} <= r.shown
    shown_text = [i for i in r.shown if i < 100]
    assert len(shown_text) < 80
    # lines stay in reading order
    ids = [int(line.split()[0]) for line in r.text.splitlines()[1:-1]]
    assert ids == sorted(ids, key=lambda i: [n.id for n in snap.nodes].index(i))


def test_trimming_keeps_focused_and_named_even_over_budget():
    nodes = [button(i, f"Tool {i}") for i in range(1, 60)]
    nodes += [text(200, "Quarterly lemon figures"), field(201, "Notes field", focused=True)]
    snap = make_snapshot("Numbers", nodes, focus_id=201)
    r = observe.render(snap, budget_tokens=40, keep_words={"lemon"})
    assert 201 in r.shown and 200 in r.shown
    without = observe.render(snap, budget_tokens=40)
    assert 200 not in without.shown and 201 in without.shown


def test_default_cancel_outrank_other_controls():
    nodes = [button(i, f"Button number {i}") for i in range(1, 40)]
    snap = make_snapshot("App", nodes, default_id=39, cancel_id=38)
    r = observe.render(snap, budget_tokens=45)
    assert {38, 39} <= r.shown


def test_disabled_controls_drop_before_enabled_ones():
    nodes = [button(i, f"Off {i}", enabled=False) for i in range(1, 20)]
    nodes += [button(i, f"On {i}") for i in range(20, 30)]
    r = observe.render(make_snapshot("App", nodes), budget_tokens=90)
    on = {i for i in r.shown if i >= 20}
    off = {i for i in r.shown if i < 20}
    assert len(on) == 10 and len(off) < 19


def test_request_words():
    words = observe.request_words("Please click the Export button in Pages")
    assert words == frozenset({"export", "pages"})


# ---------------------------------------------------------------------------
# diff
# ---------------------------------------------------------------------------

def test_diff_no_change():
    s = mail()
    d = observe.diff(s, s, shown={1, 2, 3, 4, 5}, budget_tokens=300)
    assert d.text == "no change" and not d.changed and not d.fresh
    assert d.shown == frozenset({1, 2, 3, 4, 5})


def test_diff_added_changed_gone_and_focus():
    before = mail()
    after = make_snapshot("Mail", [
        button(1, "Send"),
        field(2, "To:", value="dana@example.com"),
        field(3, "Subject:", value="Q4 report", focused=True),
        textarea(4, "Message body"),
        button(9, "Save"),
    ], title="New Message", modal=True, default_id=1)
    d = observe.diff(before, after, shown={1, 2, 3, 4, 5}, budget_tokens=300)
    lines = d.text.splitlines()
    assert '~ 3 field "Subject:" ="Q4 report" focused' in lines
    assert '+ 9 button "Save"' in lines
    assert "- 5" in lines
    # focus moved onto a node already reported changed: no separate focus line,
    # and the old focused node is not reported changed just for losing focus
    assert not any(line.startswith("focus") for line in lines)
    assert not any(line.startswith("~ 4") for line in lines)
    assert d.shown == frozenset({1, 2, 3, 4, 9})
    assert d.changed and not d.fresh


def test_diff_focus_only_move_is_one_line():
    before = mail()
    after = replace(before, focus_id=3, nodes=tuple(
        replace(n, focused=(n.id == 3)) for n in before.nodes))
    d = observe.diff(before, after, shown={1, 2, 3, 4, 5}, budget_tokens=300)
    assert d.text == "focus 3"


def test_diff_focus_to_unshown_node_adds_it():
    before = big_window(30)
    shown = observe.render(before, budget_tokens=60).shown
    hidden = next(n.id for n in before.nodes if n.id not in shown)
    after = replace(before, focus_id=hidden)
    d = observe.diff(before, after, shown=shown, budget_tokens=300)
    assert d.text.startswith(f"+ {hidden} ") and "focused" in d.text
    assert hidden in d.shown


def test_diff_unshown_unchanged_stays_unshown_and_unshown_changed_is_added():
    before = big_window(30)
    shown = observe.render(before, budget_tokens=60).shown
    hidden = sorted(n.id for n in before.nodes if n.id not in shown)
    changed = hidden[0]
    after = replace(before, nodes=tuple(
        replace(n, value="Edited words") if n.id == changed else n for n in before.nodes))
    d = observe.diff(before, after, shown=shown, budget_tokens=300)
    assert d.text == f'+ {changed} text "Edited words"'
    assert hidden[1] not in d.shown


def test_diff_new_window_or_app_is_fresh():
    before = mail()
    other = make_snapshot("Mail", [button(30, "Reply")], title="Inbox")
    d = observe.diff(before, other, shown={1, 2, 3, 4, 5}, budget_tokens=300)
    assert d.fresh and d.text.startswith("Mail · Inbox") and d.shown == frozenset({30})
    app = make_snapshot("Safari", [button(1, "Send")], title="New Message", modal=True)
    assert observe.diff(before, app, shown={1}, budget_tokens=300).fresh
    sheet = replace(before, modal=False)
    assert observe.diff(before, sheet, shown={1}, budget_tokens=300).fresh


def test_diff_falls_back_to_fresh_when_it_would_cost_most_of_one():
    before = make_snapshot("App", [button(i, f"Old {i}") for i in range(1, 6)])
    after = make_snapshot("App", [button(i, f"New {i}") for i in range(1, 6)])
    d = observe.diff(before, after, shown={1, 2, 3, 4, 5}, budget_tokens=300)
    assert d.fresh and d.text.startswith("App\n")


def test_diff_falls_back_when_over_budget():
    before = make_snapshot("App", [button(1, "One")] + [text(i, "x") for i in range(2, 60)])
    after = make_snapshot("App", [button(1, "One")] + [text(i, "x") for i in range(2, 60)]
                          + [button(i, f"Added control {i}") for i in range(100, 140)])
    d = observe.diff(before, after, shown={n.id for n in before.nodes}, budget_tokens=60)
    assert d.fresh and d.tokens <= 60 + 10


def test_diff_default_button_change_is_reported():
    before = mail()
    after = replace(before, default_id=None)
    d = observe.diff(before, after, shown={1, 2, 3, 4, 5}, budget_tokens=300)
    assert d.text == '~ 1 button "Send"'


def test_diff_window_title_change_is_one_line_not_a_fresh_reading():
    before = make_snapshot("Preview", [button(1, "Next"), button(2, "Previous"), button(3, "Zoom In"),
                                       button(4, "Zoom Out"), text(5, "Page 3 of 12")], title="Report.pdf")
    after = replace(before, window_title="Report.pdf (page 4)",
                    nodes=before.nodes[:4] + (text(5, "Page 4 of 12"),))
    d = observe.diff(before, after, shown={1, 2, 3, 4, 5}, budget_tokens=300)
    assert not d.fresh and d.changed
    assert d.text.splitlines()[0] == 'window is now "Report.pdf (page 4)"'
    assert '~ 5 text "Page 4 of 12"' in d.text and "Zoom In" not in d.text
    # the title alone is still a change
    only = observe.diff(before, replace(before, window_title="Other"), shown={1, 2, 3, 4, 5}, budget_tokens=300)
    assert only.changed and only.text == 'window is now "Other"'


def contacts():
    return make_snapshot("Contacts", [
        make_node(1, "list", "Contacts"),
        make_node(2, "row", "Dana Example", parent=1),
        button(3, "Edit", parent=2),
        make_node(4, "row", "Priya Raman", parent=1),
        make_node(5, "group", "", parent=4),
        button(6, "Edit", parent=5),
        button(7, "Add Contact"),
        button(8, "Share", parent=2),
        button(9, "Edit"),
    ])


def test_holders_name_the_row_of_a_repeated_control():
    snap = contacts()
    holders = observe._holders(snap)
    assert holders == {3: "Dana Example", 6: "Priya Raman"}      # through an unnamed group too
    assert 7 not in holders and 8 not in holders                  # names of their own: nothing added
    assert 9 not in holders                                       # repeated, but in no named row


def test_node_line_adds_the_row_for_a_repeated_control():
    snap = contacts()
    assert observe.node_line(snap.node(3), snap) == '3 button "Edit" for "Dana Example"'
    assert observe.node_line(snap.node(6), snap) == '6 button "Edit" for "Priya Raman"'
    assert observe.node_line(snap.node(8), snap) == '8 button "Share"'
    assert observe.node_line(snap.node(9), snap) == '9 button "Edit"'
    lone = make_snapshot("Contacts", [make_node(2, "row", "Dana Example"), button(3, "Edit", parent=2)])
    assert observe.node_line(lone.node(3), lone) == '3 button "Edit"'          # one Edit: no row needed


def test_holders_skip_list_and_table_names():
    snap = make_snapshot("Files", [make_node(1, "table", "Invoices"), button(2, "Open", parent=1),
                                   button(3, "Open", parent=1)])
    assert observe._holders(snap) == {}
