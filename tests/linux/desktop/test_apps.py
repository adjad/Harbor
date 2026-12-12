"""Finding, opening, quitting and listing apps, against a made-up data tree and /proc."""
from __future__ import annotations

import os
import time

import pytest

from service.linux.bus import BusError
from service.linux.desktop import apps, entries, windows
from service.linux.desktop.windows import Window, WindowError
from tests.linux.desktop.fakes import FakeBus, Programs, use_buses


class Tree:
    """A data folder pair and a /proc, built from plain files."""

    def __init__(self, root, monkeypatch):
        self.root = root
        self.user = root / "home" / "share" / "applications"
        self.system = root / "usr" / "share" / "applications"
        self.flatpak = root / "flatpak" / "applications"
        self.proc = root / "proc"
        for folder in (self.user, self.system, self.flatpak, self.proc):
            folder.mkdir(parents=True)
        monkeypatch.setattr(entries, "folders",
                            lambda environ=None: [str(self.user), str(self.system), str(self.flatpak)])
        monkeypatch.setattr(entries, "_cached", None)
        monkeypatch.setattr(apps, "PROC", str(self.proc))
        monkeypatch.setattr(apps, "_WAIT_SECONDS", 0.0)
        monkeypatch.setattr(apps, "_POLL_SECONDS", 0.0)
        for var in ("LANG", "LANGUAGE", "LC_ALL", "LC_MESSAGES", "XDG_RUNTIME_DIR"):
            monkeypatch.delenv(var, raising=False)
        monkeypatch.setenv("XDG_CURRENT_DESKTOP", "GNOME")
        monkeypatch.setenv("PATH", str(root / "bin"))
        (root / "bin").mkdir()

    def program(self, name):
        path = self.root / "bin" / name
        path.write_text("#!/bin/sh\n")
        path.chmod(0o755)

    def entry(self, file_id, name, where=None, **keys):
        """Write one entry. Keys are given as Python names: generic_name -> GenericName."""
        fields = {"Type": "Application", "Name": name, "Exec": f"{file_id.split('-')[-1]} %U"}
        for key, value in keys.items():
            base, bracket, locale = key.partition("[")
            fields["".join(p.title() for p in base.split("_")) + bracket + locale] = value
        fields = {k: v for k, v in fields.items() if v is not None}
        path = (where or self.system) / (file_id.replace("-", "/", 0) + ".desktop")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("[Desktop Entry]\n" + "".join(f"{k}={v}\n" for k, v in fields.items()))
        return path

    def process(self, pid, unit="", exe="", comm="", ppid=1, sid=1):
        base = self.proc / str(pid)
        base.mkdir()
        (base / "cgroup").write_text(
            "0::/user.slice/user-1000.slice/user@1000.service/app.slice/" + (unit or "session.scope") + "\n")
        (base / "comm").write_text((comm or exe) + "\n")
        (base / "stat").write_text(f"{pid} ({comm or exe or 'x'}) S {ppid} {pid} {sid} 0\n")
        if exe:
            (base / "exe").symlink_to(f"/usr/bin/{exe}")

    def gone(self, pid):
        import shutil
        shutil.rmtree(self.proc / str(pid))


@pytest.fixture
def tree(tmp_path, monkeypatch):
    return Tree(tmp_path, monkeypatch)


@pytest.fixture
def me(tree):
    """This test process, with a parent and a session leader in the made-up /proc."""
    tree.process(os.getpid(), exe="harbor-service", ppid=700, sid=650)
    tree.process(700, exe="harbor-launcher", ppid=650, sid=650)
    tree.process(650, exe="gnome-session-binary", ppid=1, sid=650)
    return tree


class Desk(windows.Backend):
    name = "Test"
    actions = frozenset({"close"})

    def __init__(self, tree=None, *shown, closes=None):
        self.open, self.tree, self.closes, self.acted, self.focused = list(shown), tree, closes, [], []

    def list(self):
        return list(self.open)

    def act(self, window, action):
        self.acted.append((window.id, action))
        if self.closes is not None:
            self.open = [w for w in self.open if w.id != window.id]
            for pid in self.closes:
                self.tree.gone(pid)
            self.closes = []

    def focus(self, window):
        self.focused.append(window.id)
        self.open = [Window(w.id, w.app_id, w.title, w.pid, focused=w.id == window.id) for w in self.open]


@pytest.fixture
def desk(monkeypatch):
    def use(backend=None):
        def pick(session=None):
            if backend is None:
                raise WindowError("no windows here")
            return backend
        monkeypatch.setattr(windows, "backend", pick)
        monkeypatch.setattr(windows, "reason", lambda session=None: "" if backend else "no windows here")
        return backend
    use()
    return use


# -- the index ------------------------------------------------------------------------------

def test_the_format_is_read_strictly():
    ok = "# note\n[Desktop Entry]\nName=A\nName[de]=B\nKeywords=x\\;y;z;\nComment=a\\sb\n[Desktop Action n]\nName=no\n"
    assert entries.parse(ok) == {"Name": "A", "Name[de]": "B", "Keywords": "x\\;y;z;", "Comment": "a\\sb"}
    assert entries._unescape("x\\;y;z;", True) == ["x;y", "z"]
    assert entries._unescape("a\\sb\\\\") == "a b\\"
    for broken in ("Name=A\n[Desktop Entry]\n", "[Desktop Entry]\nName=A\nName=B\n",
                   "[Desktop Entry]\nName\n", "[Desktop Entry]\nName=A\0\n", "[Desktop Entry]\nbad key=1\n",
                   "[Desktop Entry]\nName=A\n[Desktop Entry]\nName=B\n", "[Desktop Entry\nName=A\n", ""):
        assert entries.parse(broken) is None, broken


def test_earlier_folders_win_and_a_removal_stays_removed(tree):
    tree.entry("one", "Mine", where=tree.user)
    tree.entry("one", "System copy")
    tree.entry("gone", "Removed", where=tree.user, hidden="true")
    tree.entry("gone", "Still there")
    tree.entry("two", "Two", where=tree.flatpak)
    names = sorted(e.name for e in entries.shown())
    assert names == ["Mine", "Two"]


def test_what_a_menu_would_not_show_is_left_out(tree, monkeypatch):
    tree.program("here")
    tree.entry("link", "A link", type="Link")
    tree.entry("nodisplay", "Quiet", no_display="true")
    tree.entry("gnome-only", "G", only_show_in="GNOME;")
    tree.entry("kde-only", "K", only_show_in="KDE;")
    tree.entry("not-gnome", "NG", not_show_in="GNOME;")
    tree.entry("needs", "Needs a program", try_exec="absent")
    tree.entry("has", "Has its program", try_exec="here")
    tree.entry("empty", "No command", exec=None)
    tree.entry("dbus", "No command but D-Bus", exec=None, d_bus_activatable="true")
    assert sorted(e.name for e in entries.shown()) == [
        "G", "Has its program", "No command but D-Bus"]
    # A hidden-from-menus app is still known by the window code.
    assert entries.find("nodisplay").name == "Quiet"
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "KDE")
    assert sorted(e.name for e in entries.shown()) == ["Has its program", "K", "NG", "No command but D-Bus"]


def test_subfolders_join_the_id_and_size_and_count_are_bounded(tree, monkeypatch):
    nested = tree.system / "kde" / "sub"
    nested.mkdir(parents=True)
    (nested / "app.desktop").write_text("[Desktop Entry]\nType=Application\nName=Nested\nExec=n\n")
    (tree.system / "big.desktop").write_text("[Desktop Entry]\nType=Application\nName=Big\nExec=b\n"
                                              + "# x\n" * 20000)
    (tree.system / "latin.desktop").write_bytes(b"[Desktop Entry]\nType=Application\nName=\xff\nExec=b\n")
    assert [e.id for e in entries.shown()] == ["kde-sub-app"]
    monkeypatch.setattr(entries, "MAX_FILES", 2)
    for n in range(5):
        tree.entry(f"many{n}", f"Many {n}")
    monkeypatch.setattr(entries, "_cached", None)
    assert len(entries.index().entries) <= 2


def test_names_come_in_the_persons_language_and_plain(tree, monkeypatch):
    tree.entry("files", "Files", **{"name[de_AT]": "Dateien AT", "name[de]": "Dateien",
                                    "generic_name": "File Manager", "keywords": "folder;browse;",
                                    "keywords[de]": "Ordner;"})
    monkeypatch.setenv("LANG", "de_AT.UTF-8")
    e = entries.shown()[0]
    assert (e.name, e.names, e.keywords) == ("Dateien AT", ("Dateien AT", "Files"),
                                             ("Ordner", "folder", "browse"))
    assert entries._locale_keys({"LANG": "de_AT.UTF-8@euro"}) == ["de_AT@euro", "de_AT", "de@euro", "de"]
    assert entries._locale_keys({"LANG": "C.UTF-8"}) == []


def test_the_index_is_kept_until_a_folder_changes(tree):
    tree.entry("one", "One")
    first = entries.index()
    assert entries.index() is first
    tree.entry("two", "Two")
    later = os.stat(tree.system).st_mtime_ns + 10**9
    os.utime(tree.system, ns=(later, later))
    assert sorted(e.name for e in entries.shown()) == ["One", "Two"]
    assert entries.index() is not first


def test_folders_start_with_the_persons_own(monkeypatch):
    monkeypatch.setenv("HOME", "/home/pat")
    found = entries.folders({"XDG_DATA_HOME": "/data", "XDG_DATA_DIRS": "/a:/b:relative"})
    assert found[:3] == ["/data/applications", "/a/applications", "/b/applications"]
    assert found[-3:] == ["/home/pat/.local/share/flatpak/exports/share/applications",
                          "/var/lib/flatpak/exports/share/applications",
                          "/var/lib/snapd/desktop/applications"]
    assert entries.folders({})[0] == "/home/pat/.local/share/applications"


# -- which app a name means -------------------------------------------------------------------

def test_a_name_is_matched_exactly_then_by_id_then_by_what_it_is_called_otherwise(tree):
    tree.entry("org.mozilla.firefox", "Firefox", generic_name="Web Browser", keywords="internet;web;")
    tree.entry("org.gnome.TextEditor", "Text Editor", generic_name="Text Editor")
    tree.entry("org.gnome.Calculator", "Calculator", keywords="math;")
    tree.entry("gedit", "gedit", generic_name="Text Editor")
    ids = lambda name: [e.id for e in apps.resolve(name, probe=False)]  # noqa: E731
    assert ids("firefox") == ["org.mozilla.firefox"]
    assert ids("  FIREFOX ") == ["org.mozilla.firefox"]
    assert ids("org.mozilla.firefox.desktop") == ["org.mozilla.firefox"]
    assert ids("math") == ["org.gnome.Calculator"]
    assert ids("calc") == ["org.gnome.Calculator"]
    assert ids("text editor") == ["org.gnome.TextEditor"]       # the exact name beats the generic one
    assert ids("zzz") == []


def test_two_apps_with_one_name_are_asked_about_not_guessed(tree, monkeypatch):
    Programs(monkeypatch, installed=["gio"])
    tree.entry("firefox", "Firefox", where=tree.user)
    tree.entry("org.mozilla.firefox", "Firefox", where=tree.flatpak)
    said = apps.open_app("firefox")
    assert said.startswith("(More than one app matches 'firefox': ")
    assert "Firefox (firefox), Firefox (org.mozilla.firefox)" in said and said.endswith("?)")
    assert apps.quit_app("firefox").startswith("(More than one app")


def test_nothing_found_offers_a_few_close_names(tree):
    for n, title in enumerate(["Calendar", "Calculator", "Cards", "Camera", "Cheese", "Clocks", "Contacts"]):
        tree.entry(f"a{n}", title)
    said = apps.open_app("calendr")
    assert said.startswith("(I couldn't find an app called 'calendr'. Close names: Calendar")
    assert said.count(",") <= 4 and said.endswith(".)")


def test_spoken_names_use_the_desktops_defaults(tree, monkeypatch):
    tree.entry("firefox", "Firefox", categories="Network;WebBrowser;")
    tree.entry("chromium", "Chromium", categories="Network;WebBrowser;")
    tree.entry("org.gnome.Nautilus", "Files", categories="FileManager;", mime_type="inode/directory;")
    tree.entry("thunderbird", "Thunderbird", categories="Email;", mime_type="x-scheme-handler/mailto;")
    tree.entry("foot", "Foot", categories="System;TerminalEmulator;")
    Programs(monkeypatch, {("xdg-settings", "get", "default-web-browser"): "chromium.desktop\n",
                           ("xdg-mime", "query", "default", "inode/directory"): "org.gnome.Nautilus.desktop\n"})
    ids = lambda name: [e.id for e in apps.resolve(name)]  # noqa: E731
    assert ids("browser") == ids("Safari") == ids("web browser") == ["chromium"]
    assert ids("file manager") == ids("Finder") == ["org.gnome.Nautilus"]
    assert ids("mail") == ["thunderbird"]            # no answer from xdg-mime: the category says
    assert ids("terminal") == ["foot"]
    # Without a program to ask, two browsers are two answers.
    Programs(monkeypatch)
    assert sorted(ids("browser")) == ["chromium", "firefox"]


def test_a_name_from_another_desktop_is_only_a_last_resort(tree, monkeypatch):
    Programs(monkeypatch)
    tree.entry("google-chrome", "Google Chrome", categories="WebBrowser;")
    tree.entry("firefox", "Firefox", categories="WebBrowser;")
    assert [e.id for e in apps.resolve("chrome")] == ["google-chrome"]
    assert [e.id for e in apps.resolve("Safari")] == ["firefox", "google-chrome"] or \
        sorted(e.id for e in apps.resolve("Safari")) == ["firefox", "google-chrome"]


# -- Exec lines --------------------------------------------------------------------------------

@pytest.mark.parametrize("line,words", [
    ('prog "a b" c', ["prog", "a b", "c"]),
    ('prog "say \\"hi\\" \\$HOME" ""', ["prog", 'say "hi" $HOME', ""]),
    ("prog $(id) `id` ; rm", ["prog", "$(id)", "`id`", ";", "rm"]),
    ('prog "unclosed', None),
])
def test_exec_lines_split_by_the_quoting_rules_and_never_through_a_shell(line, words):
    assert apps.split_exec(line) == words


def entry_with(command, **kw):
    return entries.Entry(id="x", path="/usr/share/applications/x.desktop", name="X App",
                         exec=command, icon=kw.get("icon", ""))


def test_field_codes_are_filled_or_dropped():
    e = entry_with("x --name=%c %i %k %% %d %n %U")
    assert apps.expand_exec(e, "/home/pat/a b.txt") == [
        "x", "--name=X App", "/usr/share/applications/x.desktop", "%", "/home/pat/a b.txt"]
    assert apps.expand_exec(entry_with("x %i %f", icon="ico"), None) == ["x", "--icon", "ico"]
    assert apps.expand_exec(entry_with("x --file=%f"), None) == ["x"]
    assert apps.expand_exec(entry_with("x %u"), "https://a.example/?q=1&x=$(id)") == [
        "x", "https://a.example/?q=1&x=$(id)"]
    # A made-up code, or a link given to something that wants a local file, is not guessed at.
    assert apps.expand_exec(entry_with("x %z"), None) is None
    assert apps.expand_exec(entry_with("x %f"), "https://a.example") is None
    assert apps.expand_exec(entry_with(""), None) is None


# -- opening -------------------------------------------------------------------------------------

def test_a_long_target_loses_its_middle_and_keeps_its_file_name():
    short = "/home/pat/notes.txt"
    assert apps._shown_target(short) == short
    long = "/home/pat/" + "deep/" * 60 + "report-invented.pdf"
    said = apps._shown_target(long)
    assert len(said) == 200 and "..." in said
    assert said.startswith("/home/pat/deep/") and said.endswith("/deep/report-invented.pdf")
    assert apps._shown_target("/tmp/a\nb\x00c.txt") == "/tmp/a b c.txt"


def test_gio_launches_the_entry_file_and_a_target_is_one_argument(tree, monkeypatch, desk):
    programs = Programs(monkeypatch, {("gio", "launch"): ""})
    path = tree.entry("org.gnome.Nautilus", "Files", exec="nautilus %U")
    notes = tree.root / "notes"
    notes.mkdir()
    messy = notes / "a; rm -rf $HOME `id`.txt"
    messy.write_text("x")
    assert apps.open_app("Files") == "opened Files"
    assert programs.calls[-1] == ["/usr/bin/gio", "launch", "--", str(path)]
    said = apps.open_app("files", str(messy))
    assert said == f"opened Files with {messy}" if len(str(messy)) <= 200 else said.startswith("opened Files with ")
    assert said.endswith("/a; rm -rf $HOME `id`.txt") and len(said) <= len("opened Files with ") + 200
    assert programs.calls[-1] == ["/usr/bin/gio", "launch", "--", str(path), str(messy)]
    deep = notes / ("d" * 120) / ("e" * 120)
    deep.mkdir(parents=True)
    (deep / "last-invented.txt").write_text("x")
    said = apps.open_app("files", str(deep / "last-invented.txt"))
    assert said.startswith("opened Files with ") and said.endswith("e/last-invented.txt") and "..." in said
    assert programs.calls[-1][-1] == str(deep / "last-invented.txt")
    assert apps.open_app("files", "mailto:pat@example.com?subject=a b") .startswith("opened Files with mailto:")
    assert programs.calls[-1][-1] == "mailto:pat@example.com?subject=a b"
    assert apps.open_app("files", "file://localhost" + str(messy).replace(" ", "%20")).startswith("opened")
    assert programs.calls[-1][-1] == str(messy)


def test_a_failed_launch_is_not_reported_as_opened(tree, monkeypatch, desk):
    from service.linux.desktop import proc
    tree.entry("org.gnome.Nautilus", "Files")
    Programs(monkeypatch, {("gio", "launch"): proc.Result(1, err="Failed to launch\n\nrest")})
    assert apps.open_app("files") == "(Couldn't open Files: Failed to launch.)"


def test_targets_that_must_never_reach_an_app(tree, monkeypatch, desk):
    programs = Programs(monkeypatch, {("gio", "launch"): ""})
    tree.entry("editor", "Editor")
    trap = tree.root / "evil.desktop"
    trap.write_text("[Desktop Entry]\nType=Application\nName=E\nExec=sh\n")
    link = tree.root / "innocent.txt"
    link.symlink_to(trap)
    for bad in (str(trap), f"file://{trap}", "https://x.example/a.desktop?x=1", str(link), "evil.desktop"):
        assert apps.open_app("editor", bad).startswith("(I won't open a .desktop file") \
            or apps.open_app("editor", bad).startswith("(There is no file"), bad
    assert apps.open_app("editor", str(trap)).startswith("(I won't open a .desktop file")
    assert apps.open_app("", str(trap)).startswith("(I won't open a .desktop file")
    assert apps.open_app("editor", "a\nb").startswith("(That link or path has characters")
    assert apps.open_app("editor", "/no/such/file").startswith("(There is no file or folder at /no/such/file")
    assert apps.open_app("editor", "file://evil.example/etc/passwd").startswith("(I can only open files")
    assert not programs.calls


def test_a_path_that_looks_like_an_option_is_made_a_path(tree, monkeypatch, desk):
    programs = Programs(monkeypatch, {("gio", "launch"): ""})
    tree.entry("editor", "Editor")
    monkeypatch.chdir(tree.root)
    (tree.root / "-rf").write_text("x")
    apps.open_app("editor", "-rf")
    assert programs.calls[-1][-1] == str(tree.root / "-rf")
    assert apps.open_app("editor", "--version").startswith("(There is no file")


def test_an_app_that_takes_no_file_is_not_told_a_lie(tree, monkeypatch, desk):
    Programs(monkeypatch, {("gio", "launch"): ""})
    tree.entry("clock", "Clock", exec="clock")
    assert apps.open_app("clock", "https://a.example") == "(Clock can't be given a file or a link.)"
    assert apps.open_app("clock") == "opened Clock"


def test_with_no_app_named_the_desktop_opens_the_file(tree, monkeypatch, desk):
    programs = Programs(monkeypatch, {("gio", "open"): ""})
    note = tree.root / "n.txt"
    note.write_text("x")
    assert apps.open_app("", str(note)) == f"opened {note}"
    assert programs.calls[-1] == ["/usr/bin/gio", "open", "--", str(note)]
    assert apps.open_app("default app", "https://a.example") == "opened https://a.example"
    assert apps.open_app("", None) == "(Which app should I open?)"
    Programs(monkeypatch)
    assert "needs the glib tools" in apps.open_app("", str(note))


def test_without_gio_the_exec_line_is_run_by_hand_in_its_own_scope(tree, monkeypatch, desk):
    started = []
    monkeypatch.setattr(apps, "_spawn", lambda argv, cwd="": started.append((argv, cwd)) or "")
    Programs(monkeypatch, installed=["systemd-run", "weird"])
    tree.entry("org.example.Weird-App", "Weird", exec='weird --title "%c" %U', path=str(tree.root))
    (tree.root / "runtime" / "systemd").mkdir(parents=True)
    (tree.root / "runtime" / "systemd" / "private").write_text("")
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tree.root / "runtime"))
    target = tree.root / "$(touch hacked)"
    target.write_text("x")
    assert apps.open_app("weird", str(target)) == f"opened Weird with {target}"
    argv, cwd = started[-1]
    assert argv[:5] == ["/usr/bin/systemd-run", "--user", "--scope", "--slice=app.slice",
                        argv[4]] and argv[4].startswith("--unit=app-harbor-org.example.Weird\\x2dApp-")
    assert argv[5:] == ["--quiet", "--", "weird", "--title", "Weird", str(target)] and cwd == str(tree.root)
    # No user manager: the program is started directly.
    monkeypatch.delenv("XDG_RUNTIME_DIR")
    apps.open_app("weird")
    assert started[-1][0] == ["weird", "--title", "Weird"]
    # A program that is not installed is said, not started.
    tree.entry("ghost", "Ghost", exec="ghost-program")
    assert apps.open_app("ghost") == "(Couldn't open Ghost: ghost-program is not installed.)"
    tree.entry("broken", "Broken", exec='broken "oops')
    assert apps.open_app("broken") == "(Couldn't open Broken: its launch command is not one Harbor can run.)"


def test_a_terminal_app_is_run_in_a_terminal_or_not_at_all(tree, monkeypatch, desk):
    started = []
    monkeypatch.setattr(apps, "_spawn", lambda argv, cwd="": started.append(argv) or "")
    tree.entry("htop", "htop", exec="htop", terminal="true")
    Programs(monkeypatch, installed=["htop"])
    assert "no terminal to use" in apps.open_app("htop")
    Programs(monkeypatch, installed=["htop", "xdg-terminal-exec"])
    assert apps.open_app("htop") == "opened htop"
    assert started[-1] == ["/usr/bin/xdg-terminal-exec", "htop"]
    assert apps.open_app("terminal") == "opened the terminal"
    assert started[-1] == ["/usr/bin/xdg-terminal-exec"]


def test_an_app_with_no_command_is_started_over_dbus(tree, monkeypatch, desk):
    Programs(monkeypatch)
    session = FakeBus(methods={("org.example.Notes", "org.freedesktop.Application", "Activate"): (),
                               ("org.example.Notes", "org.freedesktop.Application", "Open"): ()})
    use_buses(monkeypatch, session=session)
    tree.entry("org.example.Notes", "Notes", exec=None, d_bus_activatable="true")
    assert apps.open_app("notes") == "opened Notes"
    assert session.calls[-1][:4] == ("org.example.Notes", "/org/example/Notes",
                                     "org.freedesktop.Application", "Activate")
    note = tree.root / "a.txt"
    note.write_text("x")
    assert apps.open_app("notes", str(note)) == f"opened Notes with {note}"
    assert session.calls[-1][5] == ([f"file://{note}"], {})
    use_buses(monkeypatch, session=None)
    assert apps.open_app("notes").startswith("(Couldn't open Notes: the session D-Bus is not reachable")


def test_an_app_already_open_is_brought_forward(tree, monkeypatch, desk):
    programs = Programs(monkeypatch, {("gio", "launch"): ""})
    tree.entry("org.gnome.Nautilus", "Files")
    back = desk(Desk(None, Window("1", "org.gnome.Nautilus", "Home"), Window("2", "foot")))
    assert apps.open_app("files") == "opened Files (it was already open, so I brought its window to the front)"
    assert back.focused == ["1"] and not programs.calls
    # With a file to open, the app itself must be asked.
    (tree.root / "d").mkdir()
    assert apps.open_app("files", str(tree.root / "d")).startswith("opened Files with")
    assert programs.calls
    # A compositor that cannot switch windows falls back to launching.
    class Stuck(Desk):
        def focus(self, window):
            raise WindowError("no")
    desk(Stuck(None, Window("1", "org.gnome.Nautilus")))
    programs.calls.clear()
    assert apps.open_app("files") == "opened Files" and programs.calls


# -- quitting -------------------------------------------------------------------------------------

def test_unit_names_give_the_app_id_with_escapes_undone():
    assert apps.unit_app_id("app-gnome-org.gnome.Nautilus-4821.scope") == "org.gnome.Nautilus"
    assert apps.unit_app_id("app-flatpak-org.mozilla.firefox-93711.scope") == "org.mozilla.firefox"
    assert apps.unit_app_id("app-firefox.service") == "firefox"
    assert apps.unit_app_id("app-gnome-my\\x2dapp-12345678.scope") == "my-app"
    assert apps.unit_app_id("app-org.example.Tool\\x2dbox@autostart.service") == "org.example.Tool-box"
    assert apps.unit_app_id("app-harbor-foo-3fa9c2b1.scope") == "foo"
    assert apps._cgroup_unit("0::/user.slice/user@1000.service/app.slice/app-gnome-vlc-77.scope\n") == "vlc"
    assert apps._cgroup_unit("0::/user.slice/session-2.scope\n") == ""


def test_the_apps_own_quit_command_comes_first(me, monkeypatch, desk):
    me.entry("org.example.Player", "Player")
    me.process(900, unit="app-gnome-org.example.Player-11.scope", exe="player")
    base = ("org.example.Player", "org.gtk.Actions")
    def quit_it(path, args):
        me.gone(900)
        back.open.clear()
        return ()
    session = FakeBus(methods={(*base, "List"): (["new-window", "quit"],), (*base, "Activate"): quit_it})
    use_buses(monkeypatch, session=session)
    back = desk(Desk(me, Window("1", "org.example.Player", pid=900)))
    assert apps.quit_app("player") == "asked Player to quit with its own quit command, and it closed."
    assert session.calls[-1][1:] == ("/org/example/Player", "org.gtk.Actions", "Activate", "sava{sv}",
                                     ("quit", [], {}))
    assert back.acted == []


def test_the_apps_own_quit_that_does_not_end_it_is_not_pushed_further(me, monkeypatch, desk):
    me.entry("org.example.Player", "Player")
    me.process(900, unit="app-org.example.Player-11.scope", exe="player")
    base = ("org.example.Player", "org.gtk.Actions")
    use_buses(monkeypatch, session=FakeBus(methods={(*base, "List"): (["quit"],), (*base, "Activate"): ()}))
    killed = []
    monkeypatch.setattr(apps, "_terminate", killed.append)
    back = desk(Desk(me, Window("1", "org.example.Player", pid=900)))
    assert apps.quit_app("Player") == ("asked Player to quit with its own quit command, but it is still "
                                       "open (it may be asking about unsaved work).")
    assert not killed and not back.acted


def test_windows_are_closed_when_the_app_has_no_quit_command(me, monkeypatch, desk):
    me.entry("org.example.Mail", "Mail App", wm_class="mailapp")
    me.process(910, unit="app-gnome-org.example.Mail-5.scope", exe="mailapp")
    use_buses(monkeypatch, session=FakeBus(methods={("org.example.Mail", "org.gtk.Actions", "List"): ([],)}))
    back = desk(Desk(me, Window("1", "mailapp", pid=910), Window("2", "mailapp", pid=910),
                     Window("3", "other"), closes=[910]))
    assert apps.quit_app("mail app") == "asked Mail App to quit by closing its windows, and it closed."
    assert [w for w, _ in back.acted][0] == "1"
    assert all(w != "3" for w, _ in back.acted)


def test_an_app_that_stays_after_its_windows_close_says_so(me, monkeypatch, desk):
    me.entry("tray", "Tray")
    me.process(920, unit="app-tray-9.scope", exe="tray")
    use_buses(monkeypatch)
    back = desk(Desk(me, Window("1", "tray", pid=920), closes=[]))
    assert "They closed, but the app is still running in the background." in apps.quit_app("tray")
    back.open = [Window("2", "tray", pid=920)]
    back.closes = None
    assert apps.quit_app("tray").endswith("still open (it may be asking about unsaved work).")


def test_the_process_is_ended_only_when_nothing_gentler_could_be_asked(me, monkeypatch, desk):
    me.entry("org.example.Daemonish", "Daemonish")
    me.process(930, unit="app-gnome-org.example.Daemonish-5.scope", exe="daemonish")
    me.process(931, unit="app-gnome-org.example.Daemonish-5.scope", exe="daemonish-helper")
    me.process(932, unit="app-org.example.Other-1.scope", exe="other")
    use_buses(monkeypatch)
    desk()
    signalled = []

    def terminate(p):
        signalled.append(p.pid)
        me.gone(p.pid)
        return True
    monkeypatch.setattr(apps, "_terminate", terminate)
    said = apps.quit_app("daemonish")
    assert said == ("asked Daemonish to quit by ending its process, and it closed. Unsaved work may "
                    "not have been offered for saving.")
    assert sorted(signalled) == [930, 931]
    assert os.path.isdir(me.proc / "932")


def test_a_process_that_ignores_the_request_is_not_called_closed(me, monkeypatch, desk):
    me.entry("stubborn", "Stubborn")
    me.process(940, unit="app-stubborn-5.scope", exe="stubborn")
    use_buses(monkeypatch)
    desk()
    monkeypatch.setattr(apps, "_terminate", lambda p: True)
    assert apps.quit_app("stubborn") == (
        "asked Stubborn to quit by ending its process, but it is still open (it may be asking "
        "about unsaved work). Unsaved work may not have been offered for saving.")


def test_nothing_that_matters_to_harbor_or_the_session_is_ever_signalled(me, monkeypatch, desk):
    # Every process here claims to be the app, including Harbor's own chain and desktop programs.
    me.entry("impostor", "Impostor", exec="impostor")
    for pid in (os.getpid(), 700, 650):
        (me.proc / str(pid) / "cgroup").write_text("0::/app.slice/app-impostor-1.scope\n")
    me.process(951, unit="app-impostor-2.scope", exe="gnome-shell")
    me.process(952, unit="app-impostor-3.scope", exe="impostor", comm="impostor")
    me.process(953, unit="app-com.harbor.assistant-3.scope", exe="whatever")
    me.process(954, unit="app-impostor-4.scope", exe="harbor-helper")
    use_buses(monkeypatch)
    desk()
    sent = []
    monkeypatch.setattr(apps, "_terminate", lambda p: sent.append(p.pid) or True)
    apps.quit_app("impostor")
    assert sent == [952]
    assert apps._untouchable() >= {0, 1, os.getpid(), os.getppid(), 700, 650}


def test_a_reused_pid_is_not_signalled(me, monkeypatch):
    me.process(960, unit="app-x-1.scope", exe="x")
    victim = apps._read_proc(960)
    me.gone(960)
    me.process(960, unit="app-y-1.scope", exe="y")          # the pid now belongs to another program
    kills = []
    monkeypatch.setattr(os, "kill", lambda pid, sig: kills.append(pid))
    monkeypatch.delattr(os, "pidfd_open", raising=False)
    assert apps._terminate(victim) is False and kills == []
    assert apps._terminate(apps._read_proc(960)) is True and kills == [960]


def test_a_pidfd_is_used_where_there_is_one(me, monkeypatch):
    import signal
    me.process(970, unit="app-x-1.scope", exe="x")
    log = []
    monkeypatch.setattr(os, "pidfd_open", lambda pid: log.append(("open", pid)) or 99, raising=False)
    monkeypatch.setattr(os, "close", lambda fd: log.append(("close", fd)))
    monkeypatch.setattr(signal, "pidfd_send_signal", lambda fd, sig: log.append(("send", fd, sig)),
                        raising=False)
    assert apps._terminate(apps._read_proc(970)) is True
    assert log == [("open", 970), ("send", 99, signal.SIGTERM), ("close", 99)]


def test_quitting_something_that_is_not_running_or_must_stay(me, monkeypatch, desk):
    me.entry("calc", "Calculator")
    use_buses(monkeypatch)
    desk()
    assert apps.quit_app("calculator") == "(Calculator isn't running.)"
    assert apps.quit_app("harbor") == "(I won't quit Harbor itself.)"
    assert apps.quit_app("GNOME Shell") == "(I won't quit the desktop's own shell.)"
    assert apps.quit_app("") == "(Which app should I quit?)"
    me.entry("com.harbor.assistant", "Harbor Assistant")
    me.entry("org.gnome.Shell", "Shell thing", exec="gnome-shell --x")
    assert apps.quit_app("Harbor Assistant") == "(I won't quit Harbor itself.)"
    assert apps.quit_app("shell thing") == "(I won't quit the desktop's own shell.)"
    assert apps.quit_app("no-such-thing").startswith("(I couldn't find an app called")
    assert apps.quit_app("rm -rf /").startswith("(I couldn't find an app called")


def test_a_name_with_no_installed_app_never_signals_a_process(me, monkeypatch, desk):
    # "quit bash" or "quit ssh" must not end the person's shells or connections.
    for pid, exe in ((980, "bash"), (981, "ssh"), (982, "oddball")):
        me.process(pid, exe=exe, comm=exe)
    use_buses(monkeypatch)
    desk()
    sent = []
    monkeypatch.setattr(apps, "_terminate", lambda p: sent.append(p.pid) or True)
    for name in ("bash", "ssh", "oddball"):
        assert apps.quit_app(name).startswith("(I couldn't find an app called")
    assert sent == []


def test_a_name_with_no_installed_app_may_close_a_window_that_says_it_is_that_app(me, monkeypatch, desk):
    me.process(983, exe="oddball", comm="oddball")
    use_buses(monkeypatch)
    back = desk(Desk(me, Window("1", "oddball", pid=983), Window("2", "oddball-ui"), closes=[983]))
    sent = []
    monkeypatch.setattr(apps, "_terminate", lambda p: sent.append(p.pid) or True)
    assert apps.quit_app("oddball") == "asked oddball to quit by closing its windows, and it closed."
    assert back.acted == [("1", "close")] and sent == []          # only the exact id, not oddball-ui


def test_a_wrapper_program_does_not_stand_for_every_app_that_uses_it(me, monkeypatch, desk):
    me.entry("wrapped", "Wrapped", exec="env FOO=1 flatpak run org.wrapped.App")
    me.process(990, unit="app-other-1.scope", exe="flatpak")
    use_buses(monkeypatch)
    desk()
    assert apps.quit_app("wrapped") == "(Wrapped isn't running.)"


# -- listing -----------------------------------------------------------------------------------------

def test_the_list_comes_from_the_windows_when_there_are_some(tree, monkeypatch, desk):
    tree.entry("org.gnome.Nautilus", "Files")
    tree.entry("firefox", "Firefox")
    desk(Desk(None, Window("1", "org.gnome.Nautilus", focused=True), Window("2", "firefox"),
              Window("3", "firefox"), Window("4", "com.harbor.assistant"), Window("5", "org.gnome.Calculator"),
              Window("6", "")))
    assert apps.list_running_apps() == "3 apps open: Calculator, Files, Firefox. Frontmost: Files."
    desk(Desk(None, Window("1", "firefox")))
    assert apps.list_running_apps() == "1 app open: Firefox."
    desk(Desk(None))
    assert apps.list_running_apps() == "Nothing is running."


def test_without_windows_the_list_comes_from_control_groups(me, desk):
    me.entry("org.gnome.Nautilus", "Files")
    me.entry("org.mozilla.firefox", "Firefox")
    me.entry("hidden", "Hidden app", no_display="true")
    me.process(1001, unit="app-gnome-org.gnome.Nautilus-1.scope", exe="nautilus")
    me.process(1002, unit="app-flatpak-org.mozilla.firefox-2.scope", exe="firefox")
    me.process(1003, unit="app-flatpak-org.mozilla.firefox-3.scope", exe="firefox")
    me.process(1004, unit="app-hidden-1.scope", exe="hidden")
    me.process(1005, unit="app-unknown-1.scope", exe="u")
    me.process(1006, unit="app-gnome-gnome\\x2dshell-1.scope", exe="gnome-shell")
    desk()
    assert apps.list_running_apps() == "2 apps open: Files, Firefox."
    for pid in (1001, 1002, 1003, 1004, 1005, 1006, 700, 650):
        me.gone(pid)
    assert "can't tell which apps are open" in apps.list_running_apps()


def test_which_tools_work_here(me, desk, monkeypatch):
    entry = me.entry("z", "Z")
    for name in ("DISPLAY", "WAYLAND_DISPLAY", "XDG_SESSION_TYPE"):
        monkeypatch.delenv(name, raising=False)
    assert "not running inside a desktop session" in apps.available()["open_app"]
    monkeypatch.setenv("DISPLAY", ":9")
    entry.unlink()
    assert "found no installed apps" in apps.available()["open_app"]
    me.entry("a", "A")
    me.process(1010, unit="app-a-1.scope", exe="a")
    assert apps.available() == {"open_app": "", "quit_app": "", "list_running_apps": ""}
    me.gone(1010)
    got = apps.available()
    assert got["list_running_apps"].startswith("Harbor can't tell which apps are open")
    desk(Desk(None))
    assert apps.available()["list_running_apps"] == ""
    monkeypatch.setattr(apps, "PROC", str(me.root / "nowhere"))
    desk()
    assert apps.available()["quit_app"].startswith("Harbor can't see")


# -- what other code asks ---------------------------------------------------------------------------------

def test_names_for_windows(tree):
    tree.entry("org.gnome.Nautilus", "Files")
    tree.entry("code", "Visual Studio Code", startup_wm_class="Code")
    assert apps.name_of("org.gnome.Nautilus") == "Files"
    assert apps.name_of("Code") == "Visual Studio Code"
    assert apps.name_of("org.example.SomethingNew") == "SomethingNew"
    assert apps.name_of("weird\x1b[31m.name") == "name"
    assert apps.name_of("") == ""


def test_a_window_belongs_to_the_app_the_person_named(tree):
    tree.entry("org.gnome.Nautilus", "Files", startup_wm_class="Nautilus")
    tree.entry("firefox", "Firefox")
    nautilus = Window("1", "org.gnome.Nautilus")
    assert apps.window_matches(nautilus, "files")
    assert apps.window_matches(nautilus, "Nautilus")
    assert apps.window_matches(nautilus, "org.gnome.Nautilus")
    assert not apps.window_matches(nautilus, "firefox")
    assert not apps.window_matches(Window("2", ""), "files")
    assert not apps.window_matches(nautilus, "")
    assert apps.window_matches(Window("3", "Navigator", pid=0), "navigator")  # the whole id
    assert not apps.window_matches(Window("3", "Navigator"), "navi")          # never a part of it
    assert not apps.window_matches(Window("3", "org.mozilla.firefox"), "mozilla")
    assert apps.window_matches(Window("4", "firefox"), "Firefox")


def test_apps_that_run_what_they_are_given_are_known_without_asking_a_program(tree, monkeypatch):
    programs = Programs(monkeypatch)
    tree.entry("org.gnome.Terminal", "Terminal", categories="System;TerminalEmulator;", exec="gnome-terminal")
    tree.entry("foot", "Foot", categories="TerminalEmulator;")
    tree.entry("org.example.Runner", "Script Runner", exec="python3 /opt/runner.py %f")
    tree.entry("firefox", "Firefox", categories="WebBrowser;")
    tree.entry("firefox-dev", "Firefox", where=tree.flatpak, categories="TerminalEmulator;")
    assert apps.runs_what_it_is_given("terminal")
    assert apps.runs_what_it_is_given("foot")
    assert apps.runs_what_it_is_given("Script Runner")
    assert apps.runs_what_it_is_given("/usr/bin/foot")
    assert apps.runs_what_it_is_given("firefox")                  # two entries, one of them runs commands
    assert not apps.runs_what_it_is_given("calculator")
    assert not apps.runs_what_it_is_given("")
    assert not programs.calls


def test_a_terminal_that_is_not_installed_is_still_recognised_by_name(tree, monkeypatch):
    assert apps.runs_what_it_is_given("Konsole")
    assert apps.runs_what_it_is_given("xterm")
    assert not apps.runs_what_it_is_given("Calculator")
    monkeypatch.setattr(apps, "resolve", lambda *a, **k: 1 / 0)
    # Never raises; when it cannot tell, the answer makes a card appear.
    assert apps.runs_what_it_is_given("xterm") is True
    assert apps.runs_what_it_is_given("Calculator") is True


def test_the_check_is_quick_with_many_apps(tree):
    for n in range(600):
        tree.entry(f"app{n}", f"App number {n}", keywords="a;b;c;")
    apps.runs_what_it_is_given("app1")
    start = time.perf_counter()
    for _ in range(50):
        apps.runs_what_it_is_given("terminal")
    assert (time.perf_counter() - start) / 50 < 0.05


def test_hostile_text_is_one_clean_line():
    assert apps._text("a\x1b[2J\nb\u202ec") == "a [2J b c"
    assert len(apps._text("x" * 500)) == 80


# -- the real thing -----------------------------------------------------------------------------------

def test_a_real_launch_through_gio_starts_the_program(tmp_path, monkeypatch):
    import sys
    if not sys.platform.startswith("linux"):
        pytest.skip("gio launches apps only on Linux")
    from tests.linux.harness import need
    need("gio", "touch")
    import shutil
    marker = tmp_path / "started"
    folder = tmp_path / "data" / "applications"
    folder.mkdir(parents=True)
    (folder / "harbor-test-touch.desktop").write_text(
        f"[Desktop Entry]\nType=Application\nName=Harbor Touch Test\nExec={shutil.which('touch')} %f\n")
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_DATA_DIRS", str(tmp_path / "empty"))
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "GNOME")
    monkeypatch.setattr(entries, "_cached", None)
    assert [e.id for e in entries.shown() if e.id.startswith("harbor-test")] == ["harbor-test-touch"]
    # An existing file is the argument: touching a new name needs the file to be there, so make the
    # target be the folder's marker and check it is created by the app itself.
    target = tmp_path / "target"
    target.write_text("x")
    assert apps.open_app("Harbor Touch Test", str(target)) == f"opened Harbor Touch Test with {target}"
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and time.time() - target.stat().st_mtime > 3:
        time.sleep(0.1)
    assert time.time() - target.stat().st_mtime < 5
    assert not marker.exists()


@pytest.mark.parametrize("command", [
    "electron34 /usr/lib/a/app.asar", "/opt/electron/electron --app=/x", "python3.12 /opt/a.py",
    "java21 -jar a.jar", "env X=1 gjs /usr/share/a/main.js", "mono a.exe", "deno run a.ts", "bun a.ts",
    "node18 server.js", "flatpak run org.a.A",
])
def test_programs_that_many_apps_share_never_stand_for_one_of_them(command):
    assert entries._program(command) == ""
    assert entries._program("/usr/lib/a/a-app --x") == "a-app"
    assert entries._program("env FOO=1 vlc %U") == "vlc"


def test_quitting_one_electron_app_leaves_the_other(me, monkeypatch, desk):
    me.entry("org.a.One", "One", exec="electron34 /usr/lib/one/app.asar")
    me.entry("org.a.Two", "Two", exec="electron34 /usr/lib/two/app.asar")
    me.process(990, unit="app-org.a.One-1.scope", exe="electron34")
    me.process(991, unit="app-org.a.Two-1.scope", exe="electron34")
    use_buses(monkeypatch)
    desk()
    sent = []
    monkeypatch.setattr(apps, "_terminate", lambda p: sent.append(p.pid) or me.gone(p.pid) or True)
    assert apps.quit_app("one").startswith("asked One to quit by ending its process, and it closed.")
    assert sent == [990]


def test_an_id_that_ends_in_desktop_is_matched_as_given_and_without_the_ending(tree):
    tree.entry("com.bitwarden.desktop", "Bitwarden")
    tree.entry("firefox", "Firefox")
    assert entries.find("com.bitwarden.desktop").name == "Bitwarden"
    assert entries.find("firefox.desktop").name == "Firefox"
    assert entries.by_id("com.bitwarden.desktop.desktop").name == "Bitwarden"
    assert entries.by_id("com.bitwarden.desktop").name == "Bitwarden"
    assert entries.forms("Firefox.Desktop") == ["firefox.desktop", "firefox"]
    bitwarden = Window("1", "com.bitwarden.desktop")
    assert apps.window_matches(bitwarden, "Bitwarden")
    assert apps.window_matches(bitwarden, "com.bitwarden.desktop")
    assert apps.window_matches(Window("2", "firefox.desktop"), "firefox")
    assert apps._window_is(bitwarden, entries.find("com.bitwarden.desktop"))
    assert [e.id for e in apps.resolve("com.bitwarden.desktop", probe=False)] == ["com.bitwarden.desktop"]
    assert [e.id for e in apps.resolve("firefox.desktop", probe=False)] == ["firefox"]
    assert apps.name_of("com.bitwarden.desktop") == "Bitwarden"
    assert apps.name_of("org.unknown.Thing.desktop") == "Thing"


# -- a word that is only part of some apps' ids (audit of PR 138) -----------------------------------

def test_a_word_inside_several_apps_ids_quits_none_of_them(me, monkeypatch, desk):
    me.entry("org.mozilla.firefox", "Firefox", exec="firefox %u")
    me.entry("org.mozilla.Thunderbird", "Thunderbird", exec="thunderbird %u")
    me.entry("org.gnome.TextEditor", "Text Editor", exec="gnome-text-editor %U")
    me.entry("org.gnome.Nautilus", "Files", exec="nautilus %U")
    use_buses(monkeypatch)
    back = desk(Desk(me, Window("1", "org.mozilla.firefox"), Window("2", "org.mozilla.Thunderbird"),
                     Window("3", "org.gnome.TextEditor"), Window("4", "org.gnome.Nautilus")))
    for word in ("mozilla", "gnome", "org"):
        said = apps.quit_app(word)
        assert said.startswith("(") and back.acted == [], (word, said)


def test_an_id_given_whole_quits_that_app_and_says_its_name(me, monkeypatch, desk):
    me.entry("org.mozilla.firefox", "Firefox", exec="firefox %u")
    use_buses(monkeypatch)
    back = desk(Desk(me, Window("1", "org.mozilla.firefox"), Window("2", "org.mozilla.Thunderbird")))
    said = apps.quit_app("org.mozilla.Thunderbird")          # not installed: only its exact id counts
    assert back.acted == [("2", "close")] and said.startswith("asked Thunderbird to quit"), said


def test_two_installed_apps_with_one_name_are_asked_about(me, monkeypatch, desk):
    me.entry("org.a.Notes", "Notes", exec="notes-a")
    me.entry("org.b.Notes", "Notes", exec="notes-b")
    use_buses(monkeypatch)
    back = desk(Desk(me, Window("1", "org.a.Notes"), Window("2", "org.b.Notes")))
    said = apps.quit_app("notes")
    assert said.startswith("(More than one app matches 'notes'") and back.acted == []


def test_window_control_acts_only_on_the_app_named(tree):
    from service.linux.desktop.windows import control
    tree.entry("org.mozilla.firefox", "Firefox", exec="firefox %u")
    tree.entry("org.mozilla.Thunderbird", "Thunderbird", exec="thunderbird %u")
    tree.entry("org.a.Notes", "Notes", exec="notes-a")
    tree.entry("org.b.Notes", "Notes", exec="notes-b")

    class Many(windows.Backend):
        name = "Test"
        actions = frozenset({"close", "minimize"})

        def __init__(self):
            self.open = [Window("1", "org.mozilla.firefox", focused=True), Window("2", "org.mozilla.Thunderbird"),
                         Window("3", "org.a.Notes"), Window("4", "org.b.Notes")]
            self.acted = []

        def list(self):
            return list(self.open)

        def act(self, window, action):
            self.acted.append((window.id, action))
            self.open = [w for w in self.open if w.id != window.id]

    desk = Many()
    for word in ("mozilla", "notes"):
        assert control("close", word, use=desk).startswith("("), word
    assert desk.acted == []
    assert control("close", "Thunderbird", use=desk) == "Closed Thunderbird's window."
    assert desk.acted == [("2", "close")]
    assert control("close", use=desk) == "Closed Firefox's window."


# -- files the default app would run (audit of PR 138) -----------------------------------------------

@pytest.mark.parametrize("name, data, mode", [
    ("game.jar", b"PK\x03\x04invented", 0o644), ("setup.exe", b"MZinvented", 0o644),
    ("setup.msi", b"\xd0\xcf\x11\xe0invented", 0o644), ("Tool.AppImage", b"\x7fELFinvented", 0o755),
    ("run.bat", b"echo invented", 0o644), ("app.jnlp", b"<jnlp/>", 0o644), ("pkg.deb", b"!<arch>", 0o644), ("notes.txt", b"# a comment\n\n[Desktop Entry]\nExec=sh\n", 0o644),
    ("photo.png", b"\xef\xbb\xbf[Desktop Entry]\nExec=sh\n", 0o644), ("readme", b"\x7fELF\x02\x01", 0o644),
    ("letter.pdf", b"MZ\x90\x00", 0o644), ("todo.txt", b"#!/bin/sh\necho invented\n", 0o755),
    ("link.txt", b"[InternetShortcut]\r\nURL=file:///opt/invented/run\r\n", 0o644),
    ("page.html", b"\xef\xbb\xbf; invented\n[internetshortcut]\nURL=https://invented.example\n", 0o644),
    ("old", b"[kde desktop entry]\nExec=sh\n", 0o644)])
def test_a_file_the_default_app_would_run_is_not_handed_to_it(tree, monkeypatch, name, data, mode):
    programs = Programs(monkeypatch, {("gio", "open"): "", ("xdg-open",): ""})
    file = tree.root / name
    file.write_bytes(data)
    file.chmod(mode)
    link = tree.root / "innocent.pdf"
    link.unlink(missing_ok=True)
    link.symlink_to(file)
    for target in (str(file), f"file://{file}", str(link)):
        said = apps.open_app("", target)
        assert said.startswith("(I won't hand ") and "run it as a program" in said, (target, said)
    assert not programs.calls


@pytest.mark.parametrize("name, data, mode", [
    ("letter.pdf", b"%PDF-1.7 invented", 0o644), ("notes.txt", b"[Desktop Entry] is a heading here", 0o644),
    ("script.sh", b"#!/bin/sh\necho invented\n", 0o644)])
def test_an_ordinary_file_still_opens_in_its_default_app(tree, monkeypatch, name, data, mode):
    programs = Programs(monkeypatch, {("gio", "open"): ""})
    file = tree.root / name
    file.write_bytes(data)
    file.chmod(mode)
    assert apps.open_app("", str(file)).startswith("opened "), name
    assert programs.calls and programs.calls[-1][-1] == str(file)


@pytest.mark.parametrize("program", ["java", "wine", "mono", "javaw", "wine64"])
def test_java_wine_and_mono_run_what_they_are_given(tree, program):
    assert apps.runs_what_it_is_given(program)
    tree.entry(f"org.example.{program}", f"Some {program.title()}", exec=f"{program} %f")
    assert apps.runs_what_it_is_given(f"Some {program.title()}")
