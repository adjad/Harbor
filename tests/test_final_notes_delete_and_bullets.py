"""delete_note (exact title, confirmed every time, verified by read-back) and
real list items for "- " / "1. " lines in create_note and append_note.

Notes.app is never touched: notes_write._osa is replaced by a fake that
answers each fixed script from a small in-memory list of notes."""
from __future__ import annotations

import subprocess

import pytest

import service.main  # noqa: F401 — registers every tool
from service.safety import grants, policy
from service.tools import notes_write
from service.tools.registry import REGISTRY, classify_tool_outcome


class FakeNotes:
    """In-memory notes: dicts with id, folder id, folder name and title."""

    def __init__(self, notes, *, delete_works=True, verify_fails=False):
        self.notes = [dict(n) for n in notes]
        self.delete_works = delete_works
        self.verify_fails = verify_fails
        self.scripts = []

    @staticmethod
    def _quoted(script, after):
        start = script.index(after) + len(after)
        return script[start:script.index('"', start)]

    def __call__(self, script):
        self.scripts.append(script)
        ok = lambda out: subprocess.CompletedProcess(["osascript"], 0, out, "")  # noqa: E731
        if "delete note id" in script:
            nid = self._quoted(script, 'delete note id "')
            if self.delete_works:
                for n in self.notes:
                    if n["id"] == nid:
                        n["fid"], n["folder"] = "f-trash", "Recently Deleted"
            return ok("OK\n")
        if '"LEFT:"' in script:
            if self.verify_fails:
                return subprocess.CompletedProcess(["osascript"], 1, "", "synthetic Notes failure")
            nid = self._quoted(script, 'exists note id "')
            fid = self._quoted(script, 'folder id "')
            title = self._quoted(script, 'whose name is "')
            if any(n["id"] == nid and n["fid"] == fid for n in self.notes):
                return ok("STILL\n")
            left = [n["title"] for n in self.notes
                    if n["fid"] == fid and n["title"].lower() == title.lower()]
            return ok("LEFT:" + "".join(t + "\n" for t in left))
        if '"HITS:"' in script:
            title = self._quoted(script, 'note whose name is "' if 'every note whose' in script
                                 else 'note of f whose name is "')
            if 'every folder whose name is "' in script:
                # Every folder of that name, in every account.
                folder = self._quoted(script, 'every folder whose name is "')
                if not any(n["folder"] == folder for n in self.notes):
                    return ok("NOFOLDER\n")
                pool = [n for n in self.notes if n["folder"] == folder]
                if '"Recently Deleted"} does not contain (name of f)' in script or '"Recently Deleted", ' in script:
                    pool = [n for n in pool if n["folder"] != "Recently Deleted"]
            elif 'exists folder "' in script:
                # `folder "<name>"` asked of the app is the first account's.
                folder = self._quoted(script, 'exists folder "')
                first = next((n["fid"] for n in self.notes if n["folder"] == folder), None)
                if first is None:
                    return ok("NOFOLDER\n")
                pool = [n for n in self.notes if n["fid"] == first]
            else:
                pool = [n for n in self.notes if n["folder"] != "Recently Deleted"]
            # Notes' `is` compares without case, like AppleScript.
            rows = [n for n in pool if n["title"].lower() == title.lower()]
            return ok("HITS:" + "".join(f"{n['id']}\t{n['fid']}\t{n['folder']}\t{n['title']}\n"
                                        for n in rows))
        if "make new note" in script or "set body of target" in script:
            return ok("OK\n")
        raise AssertionError(f"unexpected script: {script}")


NOTES = [
    {"id": "n1", "fid": "f1", "folder": "Notes", "title": "Packing list"},
    {"id": "n2", "fid": "f1", "folder": "Notes", "title": "Packing list for Rome"},
    {"id": "n3", "fid": "f2", "folder": "Work", "title": "Ideas"},
    {"id": "n4", "fid": "f1", "folder": "Notes", "title": "Ideas"},
]


@pytest.fixture
def fake(monkeypatch):
    from service.tools import notes_tools
    monkeypatch.setattr(notes_tools, "_changed_at", 0.0)

    def install(notes=NOTES, **kw):
        f = FakeNotes(notes, **kw)
        monkeypatch.setattr(notes_write, "_osa", f)
        monkeypatch.setattr(notes_write, "_VERIFY_WAIT_S", 0)
        return f
    return install


# --------------------------------------------------------------- delete_note

def test_exact_title_is_deleted_and_verified(fake):
    f = fake()
    out = notes_write.delete_note("packing list")
    assert out == ("Deleted the note “Packing list” from Notes. "
                   "Notes keeps it in Recently Deleted for 30 days.")
    # Only the exact title went; the longer "Packing list for Rome" stayed.
    gone = {n["id"] for n in f.notes if n["folder"] == "Recently Deleted"}
    assert gone == {"n1"}
    assert classify_tool_outcome("delete_note", out).status == "succeeded"
    assert any("delete note id \"n1\"" in s for s in f.scripts)


def test_a_partial_title_deletes_nothing(fake):
    f = fake()
    out = notes_write.delete_note("Packing")
    assert "No note is titled exactly 'Packing'" in out and "Nothing was deleted" in out
    assert type(out).__name__ == "_NotDoneResult"
    assert not any("delete note id" in s for s in f.scripts)


def test_zero_matches_is_refused(fake):
    f = fake()
    out = notes_write.delete_note("Groceries")
    assert type(out).__name__ == "_NotDoneResult" and "Nothing was deleted" in out
    assert classify_tool_outcome("delete_note", out).status == "failed"
    assert not any("delete note id" in s for s in f.scripts)


def test_two_matches_are_refused_and_listed(fake):
    f = fake()
    out = notes_write.delete_note("Ideas")
    assert type(out).__name__ == "_NotDoneResult"
    assert "nothing was deleted" in out
    assert "  - Ideas (folder: Work)" in out and "  - Ideas (folder: Notes)" in out
    assert not any("delete note id" in s for s in f.scripts)
    assert all(n["folder"] != "Recently Deleted" for n in f.notes)


def test_a_folder_narrows_two_matches_to_one(fake):
    f = fake()
    out = notes_write.delete_note("Ideas", folder="Work")
    assert out.startswith("Deleted the note “Ideas” from Work.")
    assert [n["id"] for n in f.notes if n["folder"] == "Recently Deleted"] == ["n3"]


def test_a_missing_folder_is_refused(fake):
    f = fake()
    out = notes_write.delete_note("Ideas", folder="Nope")
    assert type(out).__name__ == "_NotDoneResult" and "no Notes folder called 'Nope'" in out
    assert not any("delete note id" in s for s in f.scripts)


def test_read_back_still_finding_the_note_is_not_success(fake):
    fake(delete_works=False)
    out = notes_write.delete_note("Packing list")
    assert out.startswith("(couldn't confirm the delete")
    # Not a marked refusal: the delete script ran, so the outcome is unknown.
    assert type(out) is str
    assert classify_tool_outcome("delete_note", out).status != "succeeded"


def test_read_back_that_does_not_answer_is_not_success(fake):
    fake(verify_fails=True)
    out = notes_write.delete_note("Packing list")
    assert out.startswith("(couldn't confirm the delete") and type(out) is str
    assert classify_tool_outcome("delete_note", out).status != "succeeded"


def test_a_note_titled_like_the_old_one_still_in_the_folder_is_not_success(fake):
    # The deleted note left, but another note with the same title is still there.
    f = fake([NOTES[0]])

    def add_twin(script, _orig=f.__call__):
        result = _orig(script)
        if "delete note id" in script:
            f.notes.append({"id": "n9", "fid": "f1", "folder": "Notes", "title": "Packing list"})
        return result
    notes_write._osa = add_twin
    out = notes_write.delete_note("Packing list")
    assert out.startswith("(couldn't confirm the delete")


def test_the_card_names_the_note_and_its_folder(fake):
    fake()
    bound, reason = notes_write.delete_note_card({"title": "packing list"})
    assert bound == {"title": "packing list", "folder": "Notes"}
    assert reason == ("deletes the note “Packing list” from the “Notes” folder. Notes keeps it "
                      "in Recently Deleted for 30 days — always confirmed")
    assert notes_write.delete_note_card({"title": "Ideas"}) is None
    assert notes_write.delete_note_card({"title": "Groceries"}) is None


def test_the_card_bound_to_a_folder_name_reaches_a_second_accounts_folder(fake):
    # Two accounts each have a folder called "Notes"; the note is only in the second.
    f = fake([
        {"id": "n1", "fid": "icloud-notes", "folder": "Notes", "title": "Packing list"},
        {"id": "n2", "fid": "mail-notes", "folder": "Notes", "title": "Trip ideas"},
    ])
    bound, reason = notes_write.delete_note_card({"title": "Trip ideas"})
    assert bound == {"title": "Trip ideas", "folder": "Notes"}
    out = notes_write.delete_note(**bound)
    assert out.startswith("Deleted the note “Trip ideas” from Notes.")
    assert [n["id"] for n in f.notes if n["folder"] == "Recently Deleted"] == ["n2"]


def test_one_title_in_two_same_named_folders_is_refused(fake):
    f = fake([
        {"id": "n1", "fid": "icloud-notes", "folder": "Notes", "title": "Trip ideas"},
        {"id": "n2", "fid": "mail-notes", "folder": "Notes", "title": "Trip ideas"},
    ])
    assert notes_write.delete_note_card({"title": "Trip ideas", "folder": "Notes"}) is None
    out = notes_write.delete_note("Trip ideas", folder="Notes")
    assert type(out).__name__ == "_NotDoneResult" and "nothing was deleted" in out
    assert not any("delete note id" in s for s in f.scripts)


def test_a_note_already_in_recently_deleted_is_never_a_target_by_folder(fake):
    # Deleting from Recently Deleted would remove the note for good, with no 30 days back.
    f = fake([{"id": "n1", "fid": "f-trash", "folder": "Recently Deleted", "title": "Old draft"},
              {"id": "n2", "fid": "f1", "folder": "Notes", "title": "Old draft"}])
    out = notes_write.delete_note("Old draft", folder="Recently Deleted")
    assert type(out).__name__ == "_NotDoneResult" and "Nothing was deleted" in out
    assert not any("delete note id" in s for s in f.scripts)


# ------------------------------------------------------- confirm and grants

@pytest.fixture
def isolated_grants(monkeypatch, tmp_path):
    monkeypatch.setattr(grants, "GRANTS_PATH", tmp_path / "grants.json")
    monkeypatch.setattr(grants, "_CACHE", {})


ARGS = {"title": "Packing list", "folder": "Notes"}


def _mode(monkeypatch, mode):
    monkeypatch.setattr(policy, "_FULL_ACCESS", mode == "full")
    monkeypatch.setattr(policy, "_READ_ONLY", mode == "view")


@pytest.mark.parametrize("mode", ["default", "full"])
def test_delete_note_is_always_confirmed(monkeypatch, isolated_grants, mode):
    _mode(monkeypatch, mode)
    decision = policy.decide(REGISTRY["delete_note"].category, ARGS, tool="delete_note")
    assert decision.tier is policy.Tier.CONFIRM
    assert decision.reason == ("deletes the note “Packing list” from the “Notes” folder. Notes "
                               "keeps it in Recently Deleted for 30 days — always confirmed")


def test_delete_note_is_refused_in_view_only(monkeypatch, isolated_grants):
    _mode(monkeypatch, "view")
    decision = policy.decide(REGISTRY["delete_note"].category, ARGS, tool="delete_note")
    assert decision.tier is policy.Tier.DENY


def test_delete_note_is_never_grantable(monkeypatch, isolated_grants):
    _mode(monkeypatch, "full")
    assert not grants.is_grantable("delete_note", ARGS)
    assert grants.grant("delete_note", ARGS, decision="allow").get("ok") is False
    assert "delete_note" in grants.never_grantable()
    # A stale allow written by hand is not honoured either.
    grants._CACHE["delete_note"] = {"allow": [{"scope": ""}], "deny": []}
    decision = policy.decide(REGISTRY["delete_note"].category, ARGS, tool="delete_note")
    assert decision.tier is policy.Tier.CONFIRM


def test_a_deny_grant_still_blocks_delete_note(monkeypatch, isolated_grants):
    _mode(monkeypatch, "full")
    assert grants.grant("delete_note", ARGS, decision="deny", scoped=False).get("ok") is not False
    assert policy.decide(REGISTRY["delete_note"].category, ARGS, tool="delete_note").tier is policy.Tier.DENY


# ------------------------------------------------------------- bullet HTML

def test_body_bullets_become_list_items():
    html = notes_write._body_html("Intro\n- Demo point 1\n* Demo point 2\n• Demo <3>\n1. First\n2) Second\nBye")
    assert html == ("Intro<ul><li>Demo point 1</li><li>Demo point 2</li><li>Demo &lt;3&gt;</li></ul>"
                    "<ol><li>First</li><li>Second</li></ol>Bye")


def test_ordinary_lines_are_unchanged():
    assert notes_write._body_html("a\n\nb & c\n-5 degrees") == "a<br><br>b &amp; c<br>-5 degrees"


def test_create_note_sends_list_items(fake):
    f = fake()
    out = notes_write.create_note("Demo", "- Demo point 1\n- Demo point 2")
    assert out.startswith("Created the note")
    script = f.scripts[-1]
    assert "<ul><li>Demo point 1</li><li>Demo point 2</li></ul>" in script
    assert "- Demo" not in script


def test_checklist_lines_lose_their_marker(fake):
    f = fake()
    notes_write.create_note("Shop", "- milk\n* eggs", checklist=True)
    assert "<ul><li>milk</li><li>eggs</li></ul>" in f.scripts[-1]


def test_append_note_sends_list_items(fake):
    f = fake()

    def answer(script):
        f.scripts.append(script)
        return subprocess.CompletedProcess(["osascript"], 0, "OK:Packing list\n", "")
    notes_write._osa = answer
    assert notes_write.append_note("Packing", "- socks\n- hat") == "Added it to \"Packing list\"."
    assert 'b & "<ul><li>socks</li><li>hat</li></ul>"' in f.scripts[-1]
    assert "<div><ul>" not in f.scripts[-1]
    assert "- socks" not in f.scripts[-1]


# ------------------------------------------------- a bullet is a real list item
# 2026-11-13 real-model run: "Add one more bullet to that note" sent
# "<div>Demo point 4</div>", a plain line, and Harbor called it a bullet.

def _appended(fake, title, text, **kwargs):
    f = fake()

    def answer(script):
        f.scripts.append(script)
        return subprocess.CompletedProcess(["osascript"], 0, "OK:Demo ideas\n", "")
    notes_write._osa = answer
    assert notes_write.append_note(title, text, **kwargs) == "Added it to \"Demo ideas\"."
    return f.scripts[-1]


def test_a_note_that_ends_in_a_list_gets_a_new_item_inside_it(fake):
    script = _appended(fake, "Demo ideas", "Demo point 4")
    # Inside the list's own closing tag, whichever form Notes stored it in.
    assert '{"</ul></div>", "</ol></div>", "</ul>", "</ol>"}' in script
    assert 'of e) & "<li>Demo point 4</li>" & closer' in script
    # A note with no list at its end keeps the plain line.
    assert 'set body of target to b & "<div>Demo point 4</div>"' in script


def test_a_bullet_asked_for_starts_a_list(fake):
    script = _appended(fake, "Demo ideas", "Demo point 4", bullet=True)
    assert 'set body of target to b & "<ul><li>Demo point 4</li></ul>"' in script
    assert 'of e) & "<li>Demo point 4</li>" & closer' in script


def test_the_persons_own_word_bullet_starts_a_list_too(fake):
    from service.tools import self_send
    self_send.mark_turn("Add one more bullet to that note: Demo point 4")
    try:
        script = _appended(fake, "Demo ideas", "Demo point 4\nDemo point 5")
    finally:
        self_send.mark_turn("")
    assert 'b & "<ul><li>Demo point 4</li><li>Demo point 5</li></ul>"' in script
    assert '"<li>Demo point 4</li><li>Demo point 5</li>" & closer' in script


def test_marked_lines_join_an_existing_list_without_their_marker(fake):
    script = _appended(fake, "Demo ideas", "- socks\n2. hat")
    assert '"<li>socks</li><li>hat</li>" & closer' in script


# ------------------------------------- "three bullet points: Alpha, Beta, Gamma"
# 2026-11-13 real-model run: create_note wrote ONE bullet, "Alpha, Beta, Gamma".

@pytest.fixture
def said():
    from service.tools import self_send
    yield self_send.mark_turn
    self_send.mark_turn("")


ASKED_BULLETS = "Make a note called Demo ideas with three bullet points: Alpha, Beta, Gamma"


@pytest.mark.parametrize("body,checklist", [
    ("Alpha, Beta, Gamma", True), ("- Alpha, Beta, Gamma", False), ("Alpha, Beta and Gamma.", False),
    ("Alpha, Beta, and Gamma", True),
])
def test_one_comma_run_becomes_one_item_each_when_bullets_were_asked_for(fake, said, body, checklist):
    f = fake()
    said(ASKED_BULLETS)
    notes_write.create_note("Demo ideas", body, checklist=checklist)
    assert "<ul><li>Alpha</li><li>Beta</li><li>Gamma</li></ul>" in f.scripts[-1]


def test_a_sentence_several_lines_or_no_list_asked_for_are_left_alone(fake, said):
    f = fake()
    said(ASKED_BULLETS)
    notes_write.create_note("Demo", "- We met Dana, who runs the lab, and agreed to send the full draft by Friday")
    assert "<ul><li>We met Dana, who runs the lab, and agreed to send the full draft by Friday</li></ul>" in f.scripts[-1]
    notes_write.create_note("Demo", "- Alpha, Beta\n- Gamma")
    assert "<ul><li>Alpha, Beta</li><li>Gamma</li></ul>" in f.scripts[-1]
    said("Make a note called Demo saying Alpha, Beta, Gamma")
    notes_write.create_note("Demo", "Alpha, Beta, Gamma")
    assert "Alpha, Beta, Gamma" in f.scripts[-1] and "<li>" not in f.scripts[-1]


def test_an_item_with_and_in_it_stays_one_item(fake, said):
    # "mac and cheese" became two bullets, "mac" and "cheese", in a real note.
    f = fake()
    said("Make a grocery list note: mac and cheese, bread, and salt and pepper")
    notes_write.create_note("Groceries", "mac and cheese, bread, and salt and pepper")
    assert "<ul><li>mac and cheese</li><li>bread</li><li>salt and pepper</li></ul>" in f.scripts[-1]


@pytest.mark.parametrize("body, items", [
    # In a run with commas only the last item's "and" joins two items; an
    # "and" before that is part of its item, and after ", and" the last is whole.
    ("mac and cheese, bread, salt and pepper", ["mac and cheese", "bread", "salt", "pepper"]),
    ("mac and cheese, bread, and salt and pepper", ["mac and cheese", "bread", "salt and pepper"]),
    ("fish and chips, milk", ["fish and chips", "milk"]),
    ("salt and pepper; olive oil; rice", ["salt and pepper", "olive oil", "rice"]),
    ("pros and cons, next steps", ["pros and cons", "next steps"]),
    ("Q and A, demo, wrap-up", ["Q and A", "demo", "wrap-up"]),
    ("milk, eggs, and bread and butter", ["milk", "eggs", "bread and butter"]),
    # Read either way; before, four items.
    ("eggs and milk, bread, butter", ["eggs and milk", "bread", "butter"]),
    # Unchanged.
    ("Alpha, Beta, Gamma", ["Alpha", "Beta", "Gamma"]), ("Alpha, Beta and Gamma.", ["Alpha", "Beta", "Gamma"]),
    ("Alpha, Beta, and Gamma", ["Alpha", "Beta", "Gamma"]), ("- Alpha, Beta, Gamma", ["Alpha", "Beta", "Gamma"]),
    ("eggs and milk", ["eggs", "milk"]), ("socks and a hat", ["socks", "a hat"]),
    ("mac and cheese", ["mac", "cheese"]), ("bread and butter", ["bread", "butter"]),
    ("milk; eggs; bread", ["milk", "eggs", "bread"]), ("milk, eggs", ["milk", "eggs"]),
    ("bread, peanut butter and jelly", ["bread", "peanut butter", "jelly"]),
    ("milk, eggs, bread and butter", ["milk", "eggs", "bread", "butter"]),
    ("Alpha, Beta, Gamma and Delta", ["Alpha", "Beta", "Gamma", "Delta"]),
    ("tea; coffee and milk", ["tea", "coffee", "milk"]), ("apples, oranges and", ["apples", "oranges and"]),
    ("A and B and C", ["A", "B", "C"]), ("Milk, Eggs And Bread", ["Milk", "Eggs", "Bread"]),
    ("milk,eggs,bread", ["milk", "eggs", "bread"]), ("milk , eggs , bread", ["milk", "eggs", "bread"]),
])
def test_which_and_joins_two_items(said, body, items):
    said("Make a grocery list note with these")
    assert notes_write._split_one_list_line(body) == "\n".join(f"- {i}" for i in items)


@pytest.mark.parametrize("body", [
    "Alpha", "milk, eggs\nbread", "We met Dana, who runs the lab, and agreed to send the full draft by Friday"])
def test_one_item_several_lines_or_a_sentence_stay_as_written(said, body):
    said("Make a grocery list note with these")
    assert notes_write._split_one_list_line(body) == body


# ------------------------------------------ findings from a real Mac, 2026-11-13

def test_the_title_the_person_typed_wins_over_a_shortened_one(fake, said):
    # "Packing list" and "Packing list for Rome" both exist; the model dropped the end.
    fake()
    said("Delete the Packing list for Rome note")
    bound, reason = notes_write.delete_note_card({"title": "Packing list"})
    assert bound == {"title": "Packing list for Rome", "folder": "Notes"} and "“Packing list for Rome”" in reason
    out = notes_write.delete_note("Packing list")
    assert out.startswith("Deleted the note “Packing list for Rome”")
    # What they typed names no note: the model's exact title stands.
    said("Delete the Packing list for Paris note")
    assert notes_write.delete_note_card({"title": "Packing list"})[0]["title"] == "Packing list"
    said("Delete the Packing list note")
    assert notes_write.delete_note_card({"title": "Packing list"})[0]["title"] == "Packing list"


def test_a_check_that_runs_before_notes_settles_is_repeated(fake):
    f = fake()
    checks = []

    def slow(script, _orig=f.__call__):
        if '"LEFT:"' in script:
            checks.append(script)
            if len(checks) < 3:
                return subprocess.CompletedProcess(["osascript"], 0, "STILL\n", "")
        return _orig(script)
    notes_write._osa = slow
    assert notes_write.delete_note("Packing list").startswith("Deleted the note “Packing list”")
    assert len(checks) == 3
    # The moved note's container cannot stop the check.
    assert "set still to false\n  try\n" in checks[0]


def test_the_two_unconfirmed_results_say_which_it_was(fake):
    fake(delete_works=False)
    assert "Notes still lists “Packing list” in Notes." in notes_write.delete_note("Packing list")
    fake(verify_fails=True)
    out = notes_write.delete_note("Packing list")
    assert "did not answer the check" in out and "Recently Deleted" in out



# ------------------------------------------------ app audit, section 3.4

def _pending():
    from service.tools import notes_tools
    return notes_tools.notes_change_pending()


def test_create_note_marks_the_notes_cache_stale(fake):
    fake()
    assert not _pending()
    out = notes_write.create_note("Groceries", "milk")
    assert out == "Created the note \"Groceries\" in Notes." and "daily sync" not in out
    assert _pending()


def test_a_create_that_made_nothing_leaves_the_cache_alone(fake):
    f = fake()
    notes_write._osa = lambda script: subprocess.CompletedProcess(["osascript"], 0, "NOFOLDER\n", "")
    notes_write.create_note("Groceries", "milk", folder="Nope")
    assert not _pending()


def test_append_note_marks_the_notes_cache_stale(fake):
    fake()
    notes_write._osa = lambda script: subprocess.CompletedProcess(["osascript"], 0, "NONE\n", "")
    notes_write.append_note("Packing", "socks")
    assert not _pending()
    notes_write._osa = lambda script: subprocess.CompletedProcess(["osascript"], 0, "OK:Packing list\n", "")
    notes_write.append_note("Packing", "socks")
    assert _pending()


def test_delete_note_marks_the_notes_cache_stale(fake):
    fake()
    notes_write.delete_note("Groceries")   # no such note: nothing deleted
    assert not _pending()
    assert notes_write.delete_note("Packing list").startswith("Deleted the note")
    assert _pending()


def test_append_note_never_targets_a_note_in_recently_deleted(fake):
    f = fake()

    def answer(script):
        f.scripts.append(script)
        return subprocess.CompletedProcess(["osascript"], 0, "OK:Packing list\n", "")
    notes_write._osa = answer
    notes_write.append_note("Packing", "socks")
    script = f.scripts[-1]
    # Matches are filtered by folder before they are counted or written to.
    keep = script.index('does not contain (name of container of n) then set end of hits')
    assert '"Recently Deleted"' in script[:keep]
    assert keep < script.index("(count of hits) is 0") < script.index("set target to item 1 of hits")
    assert "set hits to (every note" not in script


# ------------------------------------- tools/skills audit 2.7: no double wrap

def test_appended_lines_outside_a_list_are_not_wrapped_twice(fake):
    script = _appended(fake, "Demo ideas", "Packed:\n- socks\n- hat\nDone & dusted")
    assert ('set body of target to b & "<div>Packed:</div><ul><li>socks</li><li>hat</li></ul>'
            '<div>Done &amp; dusted</div>"') in script
    assert "<div><div>" not in script and "<div><ul>" not in script
    # create_note's body is unchanged: plain lines are not put in a <div>.
    assert notes_write._body_html("a\n- b") == "a<ul><li>b</li></ul>"


# ------------------------- append_note: an exact title wins over longer ones

def _contains_notes(titles, scripts):
    """A fake that runs append_note's lookup the way Notes does: `contains`
    is a case-insensitive substring test, and `is` compares without case. The
    exact-title preference is applied only when the script carries it."""
    def answer(script):
        scripts.append(script)
        start = script.index('whose name contains "') + len('whose name contains "')
        wanted = script[start:script.index('"', start)]
        hits = [t for t in titles if wanted.lower() in t.lower()]
        exact_branch = (f'if (name of n) is "{wanted}" then set end of exact to contents of n' in script
                        and "if (count of exact) is 1 then set hits to exact" in script)
        if len(hits) > 1 and exact_branch:
            exact = [t for t in hits if t.lower() == wanted.lower()]
            if len(exact) == 1:
                hits = exact
        if not hits:
            out = "NONE\n"
        elif len(hits) > 1:
            out = "MANY:" + "".join(t + "\n" for t in hits)
        else:
            out = f"OK:{hits[0]}\n"
        return subprocess.CompletedProcess(["osascript"], 0, out, "")
    return answer


def test_append_note_reaches_a_note_whose_title_is_inside_another(fake):
    fake()
    scripts = []
    notes_write._osa = _contains_notes(["Groceries", "Groceries 2025"], scripts)
    # The exact title (any case) picks the shorter note instead of asking again.
    assert notes_write.append_note("Groceries", "milk") == "Added it to \"Groceries\"."
    assert notes_write.append_note("groceries", "milk") == "Added it to \"Groceries\"."
    assert notes_write.append_note("Groceries 2025", "milk") == "Added it to \"Groceries 2025\"."
    # The exact-title pick happens before the MANY check and the write.
    script = scripts[-1]
    assert (script.index("if (count of exact) is 1 then set hits to exact")
            < script.index('return "MANY:"') < script.index("set target to item 1 of hits"))
    # Part of a title still asks which one, and nothing is written.
    out = notes_write.append_note("Groc", "milk")
    assert type(out).__name__ == "_NotDoneResult" and "which one?" in out
    # Two notes with the same exact title still ask rather than guess.
    notes_write._osa = _contains_notes(["Groceries", "groceries", "Groceries 2025"], scripts)
    out = notes_write.append_note("Groceries", "milk")
    assert type(out).__name__ == "_NotDoneResult" and "which one?" in out
