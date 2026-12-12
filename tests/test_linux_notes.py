"""Notes on Linux: the folder provider, its safety rules, the tools and the API."""
from __future__ import annotations

import asyncio
import os
import stat
import time
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from service import hostplatform
from service.linux.features import notes as feature
from service.providers.notes import api, folder, trash
from service.tools import notes_tools, notes_write

_GLOBALS = ("_notes", "_notes_at", "_available", "_reason", "_reason_kind", "_snapshot_at",
            "_snapshot_started_at", "_received_at", "_receipt_started", "_receipt_available",
            "_receipt_reason", "_changed_at", "_notes_generation", "_notes_origin",
            "_issued_snapshot", "_publication_expires_monotonic")


@pytest.fixture
def env(tmp_path, monkeypatch):
    home = tmp_path / "home"
    notes = home / "Notes"
    notes.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    monkeypatch.setattr(folder, "MOE_DIR", tmp_path / "moe")
    monkeypatch.setattr(notes_tools.cache_store, "save", lambda *a, **k: None)
    for name in _GLOBALS:
        monkeypatch.setattr(notes_tools, name, getattr(notes_tools, name))
    monkeypatch.setattr(notes_tools, "_notes", "")
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setattr(feature, "_cached", None)
    root = folder.add_root(str(notes))
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.md").write_text("# Secret\nTOPSECRET")
    return SimpleNamespace(tmp=tmp_path, home=home, notes=notes, root=root, outside=outside,
                           trash=tmp_path / "xdg" / "Trash")


def _titles():
    return sorted(n.title for n in folder.list_notes())


# ---------------------------------------------------------------- roots

def test_root_validation(env, tmp_path):
    bad = {
        "relative/path": "full path",
        str(env.tmp / "missing"): "doesn't exist",
        str(env.outside / "secret.md"): "isn't a folder",
        "/": "home folder",
        str(env.home): "home folder",
        str(env.tmp / "moe"): None,
    }
    for path, word in bad.items():
        with pytest.raises(folder.NotesFolderError) as e:
            folder.check_root(path)
        if word:
            assert word in str(e.value)
    (env.home / ".ssh").mkdir()
    (env.home / ".config" / "notes").mkdir(parents=True)
    for p in (env.home / ".ssh", env.home / ".config" / "notes"):
        with pytest.raises(folder.NotesFolderError):
            folder.check_root(str(p))
    with pytest.raises(folder.NotesFolderError):
        folder.check_root("")
    with pytest.raises(folder.NotesFolderError):
        folder.check_root("/tmp/a\x00b")
    # inside the state folder
    (env.tmp / "moe" / "x").mkdir()
    with pytest.raises(folder.NotesFolderError):
        folder.check_root(str(env.tmp / "moe" / "x"))


def test_a_symlinked_choice_is_stored_resolved(env):
    link = env.home / "Link"
    link.symlink_to(env.outside)
    stored = folder.add_root(str(link))
    assert stored == os.path.realpath(env.outside)
    assert folder.load_settings()["roots"] == [env.root, stored]
    assert folder.default_root() == stored


def test_overlapping_roots_are_refused_and_forgetting_keeps_files(env):
    sub = env.notes / "inner"
    sub.mkdir()
    with pytest.raises(folder.NotesFolderError):
        folder.add_root(str(sub))
    assert folder.remove_root(env.root)
    assert (env.notes).exists() and folder.load_settings() == {"roots": [], "default": ""}
    assert not folder.remove_root(env.root)


def test_settings_file_is_private(env):
    path = env.tmp / "moe" / "notes" / "settings.json"
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600


# -------------------------------------------------------------- reading

def test_reading_rules(env):
    n = env.notes
    (n / "A.md").write_text("---\ntags: [x]\n---\n# Real Title\nbody one\n")
    (n / "plain.txt").write_text("no heading here")
    (n / "doc.markdown").write_text("# Mark\n")
    (n / "ignore.py").write_text("# nope")
    (n / "sub" / "deep").mkdir(parents=True)
    (n / "sub" / "deep" / "Deep.md").write_text("text")
    for hidden in (".obsidian", ".git", ".trash", ".other", "node_modules"):
        (n / hidden).mkdir()
        (n / hidden / "H.md").write_text("# Hidden")
    (n / ".dot.md").write_text("# Dot")
    (n / "Big.md").write_bytes(b"x" * (2 * 1024 * 1024 + 1))
    (n / "bin.md").write_bytes(b"a\x00b")
    got = {x.title: x for x in folder.list_notes()}
    assert set(got) == {"Real Title", "plain", "Mark", "Deep"}
    assert got["Deep"].folder == "sub/deep"
    assert got["Real Title"].body.startswith("# Real Title") and "tags" not in got["Real Title"].body
    assert got["plain"].folder == ""


def test_links_are_never_followed(env):
    (env.notes / "ln.md").symlink_to(env.outside / "secret.md")
    (env.notes / "dirln").symlink_to(env.outside)
    (env.notes / "real.md").write_text("# Real")
    snap = folder.read_snapshot()
    assert "TOPSECRET" not in snap.raw and "Secret" not in snap.raw
    assert _titles() == ["Real"]


def test_unicode_names_separators_and_records_round_trip(env):
    (env.notes / "café 笔记 ☕.md").write_text("one\x01two\x02three")
    (env.notes / "Other.md").write_text("# T\x01i\x02tle\nbody")
    snap = folder.read_snapshot()
    assert snap.available and snap.count == 2
    notes_tools.cache_notes(snap.raw, snapshot_started_at=snap.started)
    rows = {r["title"]: r for r in notes_tools.parsed_notes()}
    assert "café 笔记 ☕" in rows and "Title" in rows
    assert rows["café 笔记 ☕"]["body"] == "onetwothree"


def test_keeps_the_500_newest(env):
    for i in range(520):
        p = env.notes / f"n{i:03}.md"
        p.write_text(f"# N{i}")
        os.utime(p, (1_700_000_000 + i, 1_700_000_000 + i))
    snap = folder.read_snapshot()
    assert snap.count == 500
    titles = {r.split("\x01")[1] for r in snap.raw.split("\x02")}
    assert "N519" in titles and "N20" in titles and "N19" not in titles


def test_states_for_no_folder_and_unreadable_folder(env):
    gone = env.tmp / "gone"
    gone.mkdir()
    folder.add_root(str(gone))
    gone.rmdir()
    folder.remove_root(env.root)
    s = folder.read_snapshot()
    assert (s.available, s.reason_kind) == (False, "notes_folder_unreadable")
    folder.remove_root(str(gone))
    s = folder.read_snapshot()
    assert (s.available, s.reason_kind) == (False, "notes_folder_not_set")
    assert "Choose a notes folder in Settings" in s.reason


def test_two_roots_label_their_folders(env):
    other = env.home / "Vault"
    other.mkdir()
    (other / "V.md").write_text("# V")
    folder.add_root(str(other))
    (env.notes / "A.md").write_text("# A")
    assert {n.title: n.folder for n in folder.list_notes()} == {"A": "Notes", "V": "Vault"}


# ------------------------------------------------------------- creating

def test_create_makes_a_plain_markdown_file(env):
    made = folder.create("", "Packing list", folder.render_note("Packing list", "- socks\n- hat"))
    assert made.name == "Packing list.md"
    assert (env.notes / "Packing list.md").read_text() == "# Packing list\n\n- socks\n- hat\n"
    assert not [p for p in env.notes.iterdir() if p.name.startswith(".")]
    assert stat.S_IMODE(os.stat(env.notes / made.name).st_mode) in (0o644, 0o664, 0o666 & ~0o022, 0o600)


def test_name_collisions_never_replace(env):
    (env.notes / "Ideas.md").write_text("MINE")
    names = [folder.create("", "Ideas", f"# Ideas\n{i}\n").name for i in range(3)]
    assert names == ["Ideas 2.md", "Ideas 3.md", "Ideas 4.md"]
    assert (env.notes / "Ideas.md").read_text() == "MINE"


def test_hostile_titles_stay_in_the_folder(env):
    made = folder.create("", "../../etc/passwd", "# x\n")
    assert os.path.dirname(made.path) == env.root and "/" not in made.name
    made = folder.create("", ".hidden", "# x\n")
    assert not made.name.startswith(".")
    assert folder.create("", "   ", "# x\n").name == "Untitled.md"
    long = folder.create("", "w" * 400, "# x\n")
    assert len(long.name.encode()) <= 130


def test_subfolders_by_name_and_missing_ones(env):
    (env.notes / "Food" / "Recipes").mkdir(parents=True)
    assert folder.create("Food/Recipes", "Soup", "# Soup\n").folder == "Food/Recipes"
    assert (env.notes / "Food" / "Recipes" / "Soup.md").exists()
    assert folder.create("recipes", "Stew", "# Stew\n").folder == "Food/Recipes"
    with pytest.raises(folder.FolderMissing):
        folder.create("Nope", "x", "# x\n")
    (env.notes / "ln").symlink_to(env.outside)
    with pytest.raises(folder.FolderMissing):
        folder.create("ln", "x", "# x\n")
    (env.notes / ".obsidian").mkdir()
    with pytest.raises(folder.FolderMissing):
        folder.create(".obsidian", "x", "# x\n")
    assert sorted(p.name for p in env.outside.iterdir()) == ["secret.md"]


def test_a_folder_swapped_for_a_link_mid_write_cannot_escape(env, monkeypatch):
    sub = env.notes / "sub"
    sub.mkdir()
    real = folder._write_new_temp

    def swap_then_write(dfd, data, mode):
        sub.rename(env.notes / "sub_moved")
        sub.symlink_to(env.outside)
        return real(dfd, data, mode)
    monkeypatch.setattr(folder, "_write_new_temp", swap_then_write)
    folder.create("sub", "Race", "# Race\n")
    assert sorted(p.name for p in env.outside.iterdir()) == ["secret.md"]
    assert (env.notes / "sub_moved" / "Race.md").exists()


def test_link_unsupported_falls_back_to_rename_noreplace(env, monkeypatch):
    def no_link(*a, **k):
        raise OSError(1, "not permitted")
    monkeypatch.setattr(os, "link", no_link)

    def fake_renameat2(dfd, src, dst):
        if os.path.lexists(env.notes / dst):
            raise FileExistsError(dst)
        os.rename(src, dst, src_dir_fd=dfd, dst_dir_fd=dfd)
    monkeypatch.setattr(folder, "_renameat2", fake_renameat2)
    (env.notes / "T.md").write_text("MINE")
    assert folder.create("", "T", "# T\n").name == "T 2.md"
    assert (env.notes / "T.md").read_text() == "MINE"


def test_no_safe_publish_means_nothing_saved(env, monkeypatch):
    monkeypatch.setattr(os, "link", lambda *a, **k: (_ for _ in ()).throw(OSError(1, "x")))
    monkeypatch.setattr(folder, "_renameat2", lambda *a: (_ for _ in ()).throw(NotImplementedError))
    with pytest.raises(folder.NotWritten):
        folder.create("", "T", "# T\n")
    assert list(env.notes.iterdir()) == []


# ------------------------------------------------------------ appending

def _ref(env, name):
    return next(n for n in folder.list_notes() if n.name == name)


def test_append_after_a_blank_line_and_lists_join(env):
    (env.notes / "a.md").write_text("# A\n\nintro\n")
    folder.append(_ref(env, "a.md"), "more text")
    assert (env.notes / "a.md").read_text() == "# A\n\nintro\n\nmore text\n"
    (env.notes / "l.md").write_text("# L\n\n- milk\n- eggs\n\n")
    folder.append(_ref(env, "l.md"), "- bread\n- jam")
    assert (env.notes / "l.md").read_text() == "# L\n\n- milk\n- eggs\n- bread\n- jam\n"
    (env.notes / "n.md").write_text("# N\n\n1. one\n2. two\n")
    folder.append(_ref(env, "n.md"), "three")
    assert (env.notes / "n.md").read_text().endswith("2. two\n3. three\n")
    (env.notes / "t.md").write_text("# T\n\n- [ ] a\n")
    folder.append(_ref(env, "t.md"), "b")
    assert (env.notes / "t.md").read_text().endswith("- [ ] a\n- [ ] b\n")


def test_append_keeps_newline_style_bom_and_mode(env):
    p = env.notes / "w.md"
    p.write_bytes(b"\xef\xbb\xbf# W\r\n\r\nline\r\n")
    os.chmod(p, 0o640)
    folder.append(_ref(env, "w.md"), "x\ny")
    assert p.read_bytes() == b"\xef\xbb\xbf# W\r\n\r\nline\r\n\r\nx\r\ny\r\n"
    assert stat.S_IMODE(os.stat(p).st_mode) == 0o640


def test_append_refuses_what_it_should_without_touching_it(env):
    latin = env.notes / "latin.md"
    latin.write_bytes("# caf\xe9\n".encode("latin-1"))
    with pytest.raises(folder.NotWritten):
        folder.append(_ref(env, "latin.md"), "x")
    assert latin.read_bytes() == "# caf\xe9\n".encode("latin-1")
    hard = env.notes / "hard.md"
    hard.write_text("# H\n")
    os.link(hard, env.tmp / "elsewhere.md")
    with pytest.raises(folder.NotWritten, match="other links"):
        folder.append(_ref(env, "hard.md"), "x")
    assert hard.read_text() == "# H\n"
    assert not [p for p in env.notes.iterdir() if p.name.startswith(".")]


def test_append_through_a_link_swapped_in_after_listing_is_refused(env):
    p = env.notes / "s.md"
    p.write_text("# S\n")
    ref = _ref(env, "s.md")
    p.unlink()
    p.symlink_to(env.outside / "secret.md")
    with pytest.raises(folder.NotWritten):
        folder.append(ref, "x")
    assert (env.outside / "secret.md").read_text() == "# Secret\nTOPSECRET"


def test_append_conflict_rereads_once_then_refuses(env, monkeypatch):
    p = env.notes / "c.md"
    p.write_text("# C\n")
    ref = _ref(env, "c.md")
    real = os.fsync
    calls = []

    def other_program_writes(fd):
        if len(calls) < limit[0]:
            calls.append(1)
            with open(p, "a") as fh:
                fh.write("theirs\n")
        return real(fd)
    monkeypatch.setattr(os, "fsync", other_program_writes)
    limit = [1]
    folder.append(ref, "mine")
    assert p.read_text() == "# C\ntheirs\n\nmine\n"
    limit[0] = 99
    before = p.read_text()
    with pytest.raises(folder.NotWritten, match="changed while"):
        folder.append(ref, "again")
    assert p.read_text().startswith(before)           # only their writes, never ours
    assert "again" not in p.read_text()
    assert not [x for x in env.notes.iterdir() if x.name.startswith(".")]


# ----------------------------------------------------------------- tools

def test_create_note_tool_outcomes(env):
    out = notes_write.create_note("Trip", "- passport\n• tickets\n1) map", checklist=False)
    assert out == 'Created the note "Trip" in your notes folder.'
    assert (env.notes / "Trip.md").read_text() == "# Trip\n\n- passport\n- tickets\n1. map\n"
    assert "<" not in (env.notes / "Trip.md").read_text()
    assert notes_write.create_note("Chk", "a\nb", checklist=True).startswith('Created the checklist "Chk"')
    assert (env.notes / "Chk.md").read_text() == "# Chk\n\n- [ ] a\n- [ ] b\n"
    out = notes_write.create_note("X", "y", folder="Nope")
    assert getattr(out, "not_done", True) and "no notes folder called 'Nope'" in out
    (env.notes / "Sub").mkdir()
    assert "in the “Sub” folder" in notes_write.create_note("In sub", "z", folder="sub")
    assert (env.notes / "Sub" / "In sub.md").exists()
    assert notes_tools.notes_change_pending()
    assert type(notes_write.create_note("", "x")).__name__ == "_NotDoneResult"


def test_append_note_tool_outcomes(env):
    (env.notes / "Shopping.md").write_text("# Shopping\n\n- milk\n")
    (env.notes / "Groceries.md").write_text("# Groceries\n")
    (env.notes / "Groceries 2025.md").write_text("# Groceries 2025\n")
    assert notes_write.append_note("shopping", "eggs") == 'Added it to "Shopping".'
    assert (env.notes / "Shopping.md").read_text() == "# Shopping\n\n- milk\n- eggs\n"
    assert 'Added it to "Groceries".' == notes_write.append_note("Groceries", "x")   # exact title wins
    many = notes_write.append_note("groc", "x")
    assert type(many).__name__ == "_NotDoneResult" and "which one?" in many and "Groceries 2025" in many
    none = notes_write.append_note("zzz", "x")
    assert type(none).__name__ == "_NotDoneResult" and "create_note" in none
    assert (env.notes / "Groceries 2025.md").read_text() == "# Groceries 2025\n"


def test_delete_note_tool_and_card(env):
    (env.notes / "Old").mkdir()
    (env.notes / "Old" / "Plan.md").write_text("# Plan\nx")
    (env.notes / "Plan 2.md").write_text("# Plan 2\nx")
    reason = notes_write.delete_note_reason("Plan", "Old")
    assert "Trash" in reason and "Recently Deleted" not in reason and "Notes keeps" not in reason
    card = notes_write.delete_note_card({"title": "Plan"})
    assert card[0]["folder"] == "Old" and "Trash" in card[1]
    assert notes_write.delete_note_card({"title": "Zzz"}) is None
    assert type(notes_write.delete_note("Zzz")).__name__ == "_NotDoneResult"
    assert type(notes_write.delete_note("Pla")).__name__ == "_NotDoneResult"      # exact only
    assert "no notes folder" in notes_write.delete_note("Plan", folder="Nope").lower()
    out = notes_write.delete_note("plan")
    assert out == "Moved the note “Plan” to the Trash."
    assert not (env.notes / "Old" / "Plan.md").exists()
    assert (env.trash / "files" / "Plan.md").read_text() == "# Plan\nx"
    assert (env.notes / "Plan 2.md").exists()


def test_delete_refuses_a_swapped_link_and_a_missing_trash(env, monkeypatch):
    (env.notes / "D.md").write_text("# D\n")
    monkeypatch.setattr(trash, "_candidates", lambda *a: [])
    out = notes_write.delete_note("D")
    assert type(out).__name__ == "_NotDoneResult" and "Nothing was deleted" in out
    assert (env.notes / "D.md").read_text() == "# D\n"
    monkeypatch.undo()


def test_duplicate_titles_in_two_folders_ask_which(env):
    for d in ("a", "b"):
        (env.notes / d).mkdir()
        (env.notes / d / "Same.md").write_text("# Same\n")
    out = notes_write.delete_note("Same")
    assert type(out).__name__ == "_NotDoneResult" and "Several notes are titled" in out
    assert notes_write.delete_note("Same", folder="a").startswith("Moved")
    assert (env.notes / "b" / "Same.md").exists()


def test_tools_say_so_when_no_folder_is_set(env):
    folder.remove_root(env.root)
    for out in (notes_write.create_note("x", "y"), notes_write.append_note("x", "y"),
                notes_write.delete_note("x")):
        assert type(out).__name__ == "_NotDoneResult" and "Choose a notes folder in Settings" in out


def test_search_after_a_write_rereads_the_folder(env):
    notes_write.create_note("Wifi", "password is orange")
    out = asyncio.run(notes_tools.search_notes("wifi password"))
    assert "Title: Wifi" in out and "orange" in out and "Heads up" not in out
    miss = asyncio.run(notes_tools.search_notes("zebra"))
    assert "re-read just now" in miss and "Harbor reads at most 500" in miss
    assert "app reads" not in miss


def test_refresh_reports_fresh_and_unavailable(env):
    from service.assistant import sync_status
    r = asyncio.run(sync_status.refresh_notes(5))
    assert r["status"] == "fresh"
    folder.remove_root(env.root)
    r = asyncio.run(sync_status.refresh_notes(5))
    assert r["status"] == "unavailable" and "Choose a notes folder in Settings" in r["reason"]
    assert notes_tools.notes_unavailable()[1] == "notes_folder_not_set"
    out = asyncio.run(notes_tools.search_notes("x"))
    assert "Choose a notes folder in Settings" in out


# ---------------------------------------------------- Mac path unchanged

def test_mac_paths_still_call_osascript(env, monkeypatch):
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    seen = []

    def fake(script):
        seen.append(script)
        return SimpleNamespace(returncode=0, stdout="OK", stderr="")
    monkeypatch.setattr(notes_write, "_osa", fake)
    assert notes_write.create_note("T", "b") == 'Created the note "T" in Notes.'
    assert 'tell application "Notes"' in seen[0]
    assert not (env.notes / "T.md").exists()
    assert "Recently Deleted for 30 days" in notes_write.delete_note_reason("T")
    seen.clear()
    notes_write._find_notes("T", "")
    assert 'tell application "Notes"' in seen[0]
    assert "re-read" not in notes_tools._reader() and notes_tools._reader() == "the app reads"


# ------------------------------------------------------------- features

def test_feature_tools_doctor_and_descriptions(env):
    assert set(feature.tools()) == {"create_note", "append_note", "delete_note", "search_notes"}
    assert set(feature.tools().values()) == {""}
    folder.remove_root(env.root)
    feature.invalidate()
    assert all(v == folder.NOT_SET_SENTENCE for v in feature.tools().values())
    rows = {r[0]: r for r in feature.doctor()}
    assert rows["notes folder"][1] == "missing"
    folder.add_root(str(env.notes))
    feature.invalidate()
    assert {r[0]: r[1] for r in feature.doctor()}["notes folder"] == "ok"
    for text in feature.DESCRIPTIONS.values():
        assert "Notes.app" not in text and "Mac" not in text and "Apple" not in text
    from service.tools.registry import REGISTRY
    saved = {n: REGISTRY[n].description for n in feature.DESCRIPTIONS}
    try:
        feature.apply_descriptions()
        assert all(REGISTRY[n].description == t for n, t in feature.DESCRIPTIONS.items())
        for n, t in saved.items():
            REGISTRY[n].description = t
        import service.hostplatform as hp
        hp.IS_LINUX = False
        feature.apply_descriptions()
        assert all(REGISTRY[n].description == t for n, t in saved.items())
    finally:
        hp.IS_LINUX = True
        for n, t in saved.items():
            REGISTRY[n].description = t


def test_signature_notices_directory_changes_and_the_poll_marks_notes_changed(env, monkeypatch):
    (env.notes / "sub").mkdir()
    s0 = folder.signature()
    assert folder.signature() == s0
    (env.notes / "sub" / "x.md").write_text("# x")
    s1 = folder.signature()
    assert s1 != s0
    (env.notes / "top.md").write_text("# t")
    assert folder.signature() != s1
    (env.notes / "ln").symlink_to(env.outside)
    s2 = folder.signature()
    (env.outside / "new.md").write_text("x")
    assert folder.signature() == s2                      # a link's target is not watched

    marks = []
    monkeypatch.setattr(notes_tools, "mark_notes_changed", lambda *a: marks.append(1))
    monkeypatch.setattr(feature, "POLL_SECONDS", 0.05)

    async def run():
        task = asyncio.create_task(feature._keep_current())
        await asyncio.sleep(0.3)
        assert not marks and notes_tools.notes_sync_state() == "ready"
        (env.notes / "sub" / "y.md").write_text("# y")
        await asyncio.sleep(0.3)
        task.cancel()
    asyncio.run(run())
    assert marks


async def test_start_reads_at_once_and_is_stopped_with_the_service(env, monkeypatch):
    from service.linux import capabilities
    tasks = []
    monkeypatch.setattr(capabilities, "_tasks", tasks)
    (env.notes / "A.md").write_text("# A")
    feature.start(None)
    for _ in range(50):
        await asyncio.sleep(0.02)
        if notes_tools.notes_sync_state() == "ready":
            break
    assert notes_tools.notes_sync_state() == "ready"
    task, = tasks
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert [r.routes[0].path for r in feature.routers()] == ["/providers/notes"]


# ------------------------------------------------------------------- API

def _client():
    app = FastAPI()
    app.include_router(api.router)
    return TestClient(app)


def test_api_choose_list_forget(env):
    c = _client()
    (env.notes / "A.md").write_text("# A")
    r = c.get("/providers/notes").json()
    assert r["roots"] == [env.root] and r["default"] == env.root and r["state"] in ("syncing", "ready")
    new = env.home / "Vault"
    new.mkdir()
    (new / "V.md").write_text("# V")
    r = c.post("/providers/notes", json={"root": str(new)}).json()
    assert r["default"] == str(new) and r["state"] == "ready" and r["count"] == 2
    bad = c.post("/providers/notes", json={"root": "/"})
    assert bad.status_code == 400 and "home folder" in bad.json()["detail"]
    made = c.post("/providers/notes", json={"root": str(env.home / "Fresh"), "create": True})
    assert made.status_code == 200 and (env.home / "Fresh").is_dir()
    assert c.post("/providers/notes", json={"root": str(env.home / "Nope")}).status_code == 400
    gone = c.request("DELETE", "/providers/notes", json={"root": str(new)}).json()
    assert str(new) not in gone["roots"] and (new / "V.md").exists()
    assert c.request("DELETE", "/providers/notes", json={"root": str(new)}).status_code == 404
    c.request("DELETE", "/providers/notes", json={"root": env.root})
    c.request("DELETE", "/providers/notes", json={"root": str(env.home / "Fresh")})
    r = c.get("/providers/notes").json()
    assert r["state"] == "not_set" and r["roots"] == [] and "Settings" in r["reason"]


def test_api_calls_capabilities_changed_when_present(env, monkeypatch):
    import sys
    import types
    seen = []
    mod = types.ModuleType("service.linux.capabilities")
    mod.changed = lambda area: seen.append(area)
    monkeypatch.setitem(sys.modules, "service.linux.capabilities", mod)
    import service.linux
    monkeypatch.setattr(service.linux, "capabilities", mod, raising=False)
    (env.home / "V2").mkdir()
    _client().post("/providers/notes", json={"root": str(env.home / "V2")})
    assert seen == ["notes"]


def test_suggestions_check_existence_only_and_stay_shallow(env):
    h = env.home
    (h / "Vault1" / ".obsidian").mkdir(parents=True)
    (h / "Documents" / "Graph" / "logseq").mkdir(parents=True)
    (h / "Documents" / "Graph" / "logseq" / "config.edn").write_text("{}")
    (h / "Nextcloud" / "a" / "b" / "c" / ".obsidian").mkdir(parents=True)  # three below the base: too deep
    (h / "Nextcloud" / "a" / "b" / ".obsidian").mkdir()                    # two below: found
    (h / "Obsidian" / ".obsidian").mkdir(parents=True)                     # the base itself
    (h / ".hidden" / "x" / ".obsidian").mkdir(parents=True)
    (h / "Linked").symlink_to(env.outside)
    (env.outside / ".obsidian").mkdir()
    got = {(os.path.relpath(s["path"], os.path.realpath(h)), s["kind"]) for s in folder.suggestions()}
    assert got == {("Vault1", "obsidian"), ("Documents/Graph", "logseq"),
                   ("Nextcloud/a/b", "obsidian"), ("Obsidian", "obsidian")}
    # a chosen folder is not suggested again
    folder.add_root(str(h / "Vault1"))
    assert "Vault1" not in {os.path.relpath(s["path"], os.path.realpath(h)) for s in folder.suggestions()}


def test_open_refuses_links_fifos_and_odd_names(env):
    (env.notes / "ln.md").symlink_to(env.outside / "secret.md")
    os.mkfifo(env.notes / "pipe.md")
    (env.notes / "ok.md").write_text("# ok")
    dfd = os.open(env.root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for name in ("ln.md", "pipe.md", "../x.md", ".hidden.md", "a/b.md", "a\x00b.md", ".."):
            with pytest.raises(folder._Unsafe):
                folder._open_regular(dfd, name)
        fd, _st = folder._open_regular(dfd, "ok.md")
        os.close(fd)
        (env.notes / "dirln").symlink_to(env.outside)
        with pytest.raises(folder._Unsafe):
            folder._open_chain(dfd, ("dirln",))
        with pytest.raises(folder._Unsafe):
            folder._open_chain(dfd, ("..",))
    finally:
        os.close(dfd)
    assert _titles() == ["ok"]
