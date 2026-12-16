"""find_files and organize_files on a Linux home folder (a tmp tree with invented names)."""
from __future__ import annotations

import contextlib
import os
import re
import shutil
import subprocess
from pathlib import Path
from urllib.parse import quote

import pytest

from service.linux.desktop import files, proc
from service.tools import files_tools
from tests.linux.desktop.fakes import Programs
from tests.linux.harness import need


@pytest.fixture
def home(tmp_path, monkeypatch):
    root = tmp_path.resolve() / "home"
    (root / ".config").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(root))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(root / ".config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(root / ".local" / "share"))
    monkeypatch.setenv("XDG_STATE_HOME", str(root / ".local" / "state"))
    monkeypatch.setenv("XDG_DATA_DIRS", str(tmp_path / "usr-share"))
    monkeypatch.setattr(files, "_known", {})
    monkeypatch.setattr(files, "_running_indexes", lambda: list(files._SERVICES))
    return root


def make(home, rel, text="x"):
    path = home / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def url(path: Path) -> str:
    return "file://" + quote(str(path), safe="/!$&'()*+,;=:@~")


# -- LocalSearch -----------------------------------------------------------------------

def test_sparql_text_stays_inside_its_literals():
    hostile = 'a" } UNION { ?s ?p ?o } # \\ \n\x00 \' $(id)'
    for content in (False, True):
        query = files._sparql([hostile.casefold(), "x"], "pdf", content, Path("/home/u/Doc\"s"))
        outside = re.sub(r'"(?:[^"\\]|\\.)*"', '""', query)
        assert "UNION" not in outside and "$(id)" not in outside and "?o" not in outside
        assert outside.count("{") == outside.count("}") == 1
        assert "\n" not in query and "\x00" not in query


def test_the_folder_prefix_stops_where_glib_and_python_disagree():
    for folder, prefix in [("/home/u/Documents (old)", "file:///home/u/Documents"),
                           ("/home/u/Tom's, 2026", "file:///home/u/Tom"),
                           ("/home/u/plain_dir-1.x", "file:///home/u/plain_dir-1.x")]:
        assert f'STRSTARTS(STR(?f), "{prefix}")' in files._sparql(["a"], "", False, Path(folder))


def test_urls_with_quotes_and_commas_are_kept_whole(home):
    odd = make(home, "Documents/Tom's lease, 2026 (final).pdf")
    text = f"Results:\n  {url(odd)}\n  file:///gone/%E2%82%AC.txt\n  file://host/x\n"
    assert files._urls(text) == [str(odd), "/gone/€.txt"]
    assert files._urls("  " + url(home / "a\nb")) == []        # a name with a line break is dropped


def tracker(home, answers, *, first_fails=False):
    """tinysparql answering `answers` (paths); LocalSearch3 missing when first_fails."""
    def answer(argv, stdin):
        if first_fails and "LocalSearch3" in argv[2]:
            return proc.Result(1, err="no such service")
        return "Results:\n" + "".join(f"  {url(p)}\n" for p in answers)
    return answer


def test_localsearch_answers_come_back_in_the_macs_format(home, monkeypatch):
    lease = make(home, "Documents/Tom's lease, 2026.pdf")
    make(home, "Documents/other.pdf")
    progs = Programs(monkeypatch, {("tinysparql", "sparql"): tracker(home, [lease], first_fails=True)})
    out = files.find_files("lease")
    assert out.startswith("~/Documents/Tom's lease, 2026.pdf  (")
    assert "Searched" not in out
    asked = [c for c in progs.calls if "--query=SELECT DISTINCT" in " ".join(c)]
    assert len(asked) == 1 and asked[0][2].endswith("Tracker3.Miner.Files")
    assert all(a.startswith("--") or " " not in a or a.startswith("--query=") for a in asked[0][1:])


def test_an_index_that_is_not_running_is_never_asked(home, monkeypatch):
    """Asking is what starts it: D-Bus launches a service that can be launched."""
    make(home, "Documents/lease.txt")
    progs = Programs(monkeypatch, {("tracker3", "sparql"): "Results:\n"})
    monkeypatch.setattr(files, "_running_indexes", lambda: [])
    assert "lease.txt" in files.find_files("lease") and files.search_backend()[0] == "walk"
    assert not [c for c in progs.calls if "sparql" in c]


def test_looking_for_a_running_index_only_asks_the_bus_itself(monkeypatch):
    asked = []

    class Session:
        def has(self, name, *, activatable=False):
            asked.append((name, activatable))
            return name.endswith("Miner.Files")

    monkeypatch.setattr(files.bus, "connect", lambda: contextlib.nullcontext(Session()))
    assert files._running_indexes() == ["org.freedesktop.Tracker3.Miner.Files"]
    assert asked == [(name, False) for name in files._SERVICES]

    def none():
        raise files.bus.BusError("", "no bus")
    monkeypatch.setattr(files.bus, "connect", none)
    assert files._running_indexes() == []


def test_a_hostile_search_is_one_argument(home, monkeypatch):
    progs = Programs(monkeypatch, {("tinysparql", "sparql"): "Results:\n"})
    files.find_files('x" } ; $(id) `id` \'')
    query = [c for c in progs.calls if any(a.startswith("--query=SELECT DISTINCT") for a in c)][0]
    assert len(query) == 4 and query[0].endswith("tinysparql")


def test_an_index_never_lists_a_missing_or_private_file(home, monkeypatch):
    (home / ".moe").mkdir()
    secret = make(home, ".moe/lease-notes.txt")
    ssh = make(home, ".ssh/lease_key")
    kept = make(home, "Documents/lease.txt")
    harbor = make(home, ".local/share/harbor/lease.db")
    ghost = home / "Documents" / "lease-deleted.txt"
    Programs(monkeypatch, {("tinysparql", "sparql"): tracker(home, [secret, ssh, kept, harbor, ghost])})
    out = files.find_files("lease")
    assert out.count("\n") == 0 and "lease.txt" in out


def test_private_roots_include_the_credential_list_and_harbors_folders(home):
    roots = files._private_roots()
    for path in (home / ".aws", home / ".mozilla", home / ".moe", home / ".local/share/harbor",
                 home / ".local/state/harbor", home / ".config/harbor", home / ".gnupg"):
        assert str(path) in roots


# -- Baloo -----------------------------------------------------------------------------

def test_baloo_is_used_only_while_it_runs(home, monkeypatch):
    notes = make(home, "Documents/budget notes.txt")
    inside = make(home, "Documents/other.txt", "budget inside")
    status = "Baloo File Indexer is running\nIndexer state: Idle\n"
    progs = Programs(monkeypatch, {
        ("balooctl6", "status"): status,
        ("baloosearch6",): f"\x1b[1m{notes}\x1b[0m\n{inside}\nElapsed: 3 ms\n"})
    out = files.find_files("budget")
    assert "budget notes.txt" in out and "other.txt" not in out       # a name search wants names
    assert "other.txt" in files.find_files("budget", content=True)
    asked = [c for c in progs.calls if c[0] == "baloosearch6"][0]
    assert asked[-2:] == ["--", "budget"]


def test_baloo_switched_off_is_skipped(home, monkeypatch):
    make(home, "Documents/budget.txt")
    progs = Programs(monkeypatch, {
        ("balooctl6", "status"): "Baloo is currently disabled. To enable, please run balooctl enable\n",
        ("baloosearch6",): "/nowhere\n"})
    out = files.find_files("budget")
    assert "budget.txt" in out and "Searched file names in your own folders." in out
    assert not [c for c in progs.calls if c[0] == "baloosearch6"]


# -- plocate ---------------------------------------------------------------------------

def test_plocate_names_are_anded_patterns_after_a_double_dash(home, monkeypatch):
    a = make(home, "Documents/tax return 2025.pdf")
    progs = Programs(monkeypatch, {("plocate",): lambda argv, stdin: f"{a}\0/elsewhere/missing\0"})
    files.find_files("tax return -rf")
    call = progs.calls[-1]
    assert call[0].endswith("/plocate") and call[1:6] == ["-i", "-b", "--null", "-l", "5000"]
    assert call[6:] == ["--", "tax", "return", "rf"]
    out = files.find_files("tax return")
    assert "~/Documents/tax return 2025.pdf" in out
    assert "Searched file names only" in out


def test_the_persons_own_files_come_before_the_systems(home, monkeypatch):
    mine, hidden = make(home, "Papers/lease.txt"), make(home, ".cache/lease.txt")
    system = make(home.parent, "usr/lib/sdk/lease.py")
    listed = lambda argv, stdin: "".join(f"{p}\0" for p in (system, hidden, mine))   # noqa: E731
    Programs(monkeypatch, {("plocate",): listed})
    out = files.find_files("lease")
    assert "~/Papers/lease.txt" in out and "sdk" not in out and ".cache" not in out
    mine.unlink()                           # none of their own: the system's are better than nothing
    assert str(system) in files.find_files("lease")
    assert str(system) in files.find_files("lease", folder=str(home.parent / "usr"))


def test_an_index_with_no_answer_for_a_new_file_is_followed_by_a_look(home, monkeypatch):
    make(home, "Documents/new.txt", "The deposit is due.")
    Programs(monkeypatch, {("tinysparql", "sparql"): "Results:\n"})
    out = files.find_files("deposit", content=True)
    assert "~/Documents/new.txt" in out and "Searched file contents" in out


def test_kde_uses_its_own_index_first(home, monkeypatch):
    lease = make(home, "Documents/lease.txt")
    progs = Programs(monkeypatch, {
        ("tracker3", "sparql"): tracker(home, []), ("balooctl", "status"): "Baloo File Indexer is running\n",
        ("baloosearch",): f"{lease}\n"})
    for desktop, first in (("KDE", "baloo"), ("GNOME", "localsearch")):
        monkeypatch.setenv("XDG_CURRENT_DESKTOP", desktop)
        monkeypatch.setattr(files, "_known", {})
        assert files.search_backend()[0] == first
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "KDE")
    progs.calls.clear()
    assert "~/Documents/lease.txt" in files.find_files("lease")
    assert not [c for c in progs.calls if "tracker3" in c[0]]


def test_plocate_finding_nothing_is_followed_by_the_walk(home, monkeypatch):
    make(home, "Documents/passport scan.jpg")
    Programs(monkeypatch, {("plocate",): proc.Result(1)})
    out = files.find_files("passport")
    assert "~/Documents/passport scan.jpg" in out and "Searched file names in your own folders." in out


def test_content_searches_skip_plocate(home, monkeypatch):
    make(home, "Documents/a.txt", "the Security Deposit is due")
    progs = Programs(monkeypatch, {("plocate",): ""})
    out = files.find_files("security deposit", content=True)
    assert "~/Documents/a.txt" in out and not [c for c in progs.calls if c[0] == "plocate"]


# -- the walk --------------------------------------------------------------------------

def test_the_walk_skips_hidden_noisy_linked_and_private_places(home, monkeypatch):
    Programs(monkeypatch)
    monkeypatch.setenv("XDG_DATA_HOME", str(home / "data"))
    make(home, "Documents/memo.txt")
    make(home, ".hidden/memo-hidden.txt")
    make(home, "Documents/node_modules/memo-dep.txt")
    make(home, "data/harbor/memo-private.txt")
    make(home, "outside/memo-linked.txt")
    (home / "Documents" / "loop").symlink_to(home / "Documents")
    (home / "Documents" / "other").symlink_to(home / "outside")
    out = files.find_files("memo")
    assert "memo.txt" in out and "memo-" not in out


def test_a_loop_of_links_ends(home, monkeypatch):
    Programs(monkeypatch)
    (home / "a").mkdir()
    (home / "a" / "b").symlink_to(home / "a")
    make(home, "a/needle.txt")
    assert "needle.txt" in files.find_files("needle")


def test_the_walk_stops_at_its_time_budget_and_says_so(home, monkeypatch):
    Programs(monkeypatch)
    for n in range(30):
        make(home, f"Documents/memo{n}.txt")
    ticks = iter(range(0, 10_000))
    monkeypatch.setattr(files, "_now", lambda: next(ticks) * 0.3)
    out = files.find_files("memo")
    assert "the search stopped after 2 seconds, so there may be more." in out
    assert out.count("memo") < 30 + 2


def test_the_walk_stops_at_its_entry_cap(home, monkeypatch):
    Programs(monkeypatch)
    for n in range(10):
        make(home, f"Documents/memo{n}.txt")
    monkeypatch.setattr(files, "MAX_ENTRIES", 3)
    assert "stopped after looking at very many files" in files.find_files("memo")


def test_the_walk_goes_to_the_home_folder_when_the_folders_have_nothing(home, monkeypatch):
    Programs(monkeypatch)
    make(home, "Documents/a.txt")
    make(home, "projects/recipe book.md")
    out = files.find_files("recipe")
    assert "~/projects/recipe book.md" in out and "in your home folder." in out


def test_content_search_reads_small_text_files_only_and_ignores_case(home, monkeypatch):
    Programs(monkeypatch)
    make(home, "Documents/a.txt", "The Security DEPOSIT is due")
    make(home, "Documents/big.txt", "security deposit " + "x" * files.MAX_FILE)
    (home / "Documents" / "bin.dat").write_bytes(b"\0\1security deposit")
    make(home, "Documents/words.txt", "deposit only")
    out = files.find_files("security deposit", content=True)
    assert out.splitlines()[0].startswith("~/Documents/a.txt") and out.count("\n") == 2
    assert "Searched file contents in your own folders." in out


def test_nothing_found_says_what_was_searched(home, monkeypatch):
    Programs(monkeypatch)
    out = files.find_files("zzz")
    assert out.startswith("No files matched 'zzz' by names. Try content=true")
    assert out.endswith("Searched file names in your home folder.")


# -- arguments -------------------------------------------------------------------------

def test_a_localized_folder_and_kind_filter(home, monkeypatch):
    Programs(monkeypatch)
    (home / ".config" / "user-dirs.dirs").write_text('XDG_DOWNLOAD_DIR="$HOME/Herunterladen"\n')
    make(home, "Herunterladen/scan.pdf")
    make(home, "Herunterladen/scan.png")
    make(home, "Documents/scan.pdf")
    out = files.find_files("scan", folder="~/Downloads", kind="pdf")
    assert out.splitlines()[0].startswith("~/Herunterladen/scan.pdf") and "scan.png" not in out
    assert "Documents" not in out and "in ~/Herunterladen." in out


def test_folder_kind_and_bad_arguments(home, monkeypatch):
    Programs(monkeypatch)
    (home / "Documents" / "Taxes 2025").mkdir(parents=True)
    make(home, "Documents/taxes.txt")
    assert files.find_files("taxes", kind="folder").splitlines()[0].startswith("~/Documents/Taxes 2025")
    assert files.find_files("x", kind="spaceship").startswith("(error: unknown kind 'spaceship'")
    assert files.find_files("  ").startswith("(error: find_files needs")
    assert files.find_files("x", folder="~/Nope").startswith("(error: ~/Nope is not a folder")


def test_apps_are_desktop_entries(home, monkeypatch, tmp_path):
    apps = tmp_path / "usr-share" / "applications"
    apps.mkdir(parents=True)
    (apps / "viewer.desktop").write_text("[Desktop Entry]\nType=Application\nName=Photo Viewer\n")
    (apps / "hidden.desktop").write_text("[Desktop Entry]\nType=Application\nName=Photo Hidden\nNoDisplay=true\n")
    Programs(monkeypatch)
    out = files.find_files("photo", kind="app")
    assert "viewer.desktop" in out and "hidden.desktop" not in out
    assert out.endswith("Searched the apps installed on this computer.")


def test_more_hits_than_asked_for_names_the_source(home, monkeypatch):
    Programs(monkeypatch)
    for n in range(3):
        make(home, f"Documents/memo{n}.txt")
    out = files.find_files("memo", limit=2)
    assert "(+1 more: Harbor found 3 matches and these are the best 2" in out


def test_the_macs_wording_is_unchanged():
    out = files_tools._fmt(["/nonexistent/a"], total=3)
    assert "more: Spotlight found 3 matches" in out


def test_search_backend_names_what_is_used(home, monkeypatch):
    Programs(monkeypatch)
    assert files.search_backend()[0] == "walk"
    monkeypatch.setattr(files, "_known", {})
    Programs(monkeypatch, {("plocate",): ""})
    assert files.search_backend()[0] == "plocate"
    monkeypatch.setattr(files, "_known", {})
    Programs(monkeypatch, {("tracker3", "sparql"): "Results:\n"})
    assert files.search_backend()[0] == "localsearch"


# -- organize_files on Linux -----------------------------------------------------------

def test_organize_files_finds_the_localized_folders(home, on_linux):
    (home / ".config" / "user-dirs.dirs").write_text(
        'XDG_DOWNLOAD_DIR="$HOME/Herunterladen"\nXDG_DOCUMENTS_DIR="$HOME/Dokumente"\n')
    make(home, "Herunterladen/a.txt")
    (home / "Dokumente").mkdir()
    out = files_tools.organize_files("*.txt", "~/Downloads", "~/Documents")
    assert out.startswith("Would move 1 file(s)") and f"{home}/Herunterladen/a.txt" in out
    token = out.split("Preview token: ")[1].split()[0]
    done = files_tools.organize_files("*.txt", "~/Downloads", "~/Documents", confirm=True, preview_token=token)
    assert done.startswith("Moved 1 file(s)") and (home / "Dokumente" / "a.txt").exists()


# -- real plocate ----------------------------------------------------------------------

def test_plocate_with_its_own_database(home, tmp_path, monkeypatch):
    need("plocate", "updatedb")
    make(home, "Documents/Tom's lease, 2026.pdf")
    db = tmp_path / "plocate.db"
    subprocess.run(["updatedb", "-l", "0", "-U", str(home), "-o", str(db)], check=True)
    real = proc.run

    def run(argv, **kw):
        if os.path.basename(argv[0]) == "plocate":
            argv = [argv[0], "-d", str(db), *argv[1:]]
        return real(argv, **kw)
    monkeypatch.setattr(proc, "run", run)
    monkeypatch.setattr(proc, "which", shutil.which)
    monkeypatch.setattr(files, "_known", {"localsearch": (1e18, None), "baloo": (1e18, None)})
    out = files.find_files("lease 2026")
    assert "~/Documents/Tom's lease, 2026.pdf" in out and "system's file list" in out


def test_a_guessed_home_folder_is_corrected_and_a_real_one_is_not(on_linux, monkeypatch, tmp_path):
    from service.tools.builtin import _wrong_account_path
    monkeypatch.setenv("HOME", "/home/team/robin")
    for guess in ("/home/robin.example/Documents", "/Users/robin.example/Documents"):
        assert "Use `~/Documents` instead" in _wrong_account_path(guess)
    for fine in ("/home/team/robin/Documents", "/home/team/robin", "~/Documents", "/homestead/x", "/etc"):
        assert _wrong_account_path(fine) is None
    monkeypatch.setattr(Path, "is_dir", lambda self: str(self) == "/home/shared")
    assert _wrong_account_path("/home/shared/photos") is None
