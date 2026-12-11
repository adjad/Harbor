"""Screenshots and Look: grim, the X11 helper and the portal, the privacy rules, and the
Wayland registry probe, all with the programs and buses replaced."""
from __future__ import annotations

import os
import stat
import shutil
import socket
import struct
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

from service.linux import bus
from service.linux.desktop import folders, power, private_apps, proc, screen, wayland_globals, windows
from service.linux.desktop import session as sessions
from service.linux.desktop.windows import Backend, Window
from service.linux.features import screen as feature
from tests.linux.desktop.fakes import FakeBus, Programs, session, use_buses

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 32
WLR = frozenset({"wl_compositor", "zwlr_screencopy_manager_v1"})


# -- the Wayland registry probe ----------------------------------------------------------

def _event(target, opcode, body):
    return struct.pack("=II", target, ((8 + len(body)) << 16) | opcode) + body


def _global(number, interface, version=1):
    raw = interface.encode() + b"\0"
    raw += b"\0" * (-len(raw) % 4)
    return _event(2, 0, struct.pack("=II", number, len(interface) + 1) + raw + struct.pack("=I", version))


class FakeCompositor:
    """Answers get_registry and sync the way a compositor does, as `script(sock)` says."""

    def __init__(self, script):
        self.folder = tempfile.mkdtemp(prefix="hw")
        self.path = os.path.join(self.folder, "wayland-test")
        self.server = socket.socket(socket.AF_UNIX)
        self.server.bind(self.path)
        self.server.listen(1)
        self.requests = b""
        self.thread = threading.Thread(target=self._serve, args=(script,), daemon=True)
        self.thread.start()

    def _serve(self, script):
        try:
            conn, _ = self.server.accept()
        except OSError:
            return
        with conn:
            while len(self.requests) < 24:
                got = conn.recv(24)
                if not got:
                    return
                self.requests += got
            script(conn)

    def close(self):
        self.server.close()
        os.unlink(self.path)
        os.rmdir(self.folder)


def _refusal() -> str | None:
    folder = tempfile.mkdtemp(prefix="hw")
    path = os.path.join(folder, "s")
    try:
        with socket.socket(socket.AF_UNIX) as probe:
            probe.bind(path)
        os.unlink(path)
    except OSError:
        return "needs Unix sockets (refused by this sandbox)"
    finally:
        os.rmdir(folder)
    return None


@pytest.fixture
def compositor():
    if reason := _refusal():
        pytest.skip(reason)
    made = []

    def start(script):
        made.append(FakeCompositor(script))
        return made[-1]
    yield start
    for each in made:
        each.close()


def test_the_registry_is_listed_with_the_requests_a_compositor_expects(compositor):
    def script(conn):
        # Two globals sent in one write, a split one, then the sync's answer.
        wire = _global(1, "wl_compositor", 6) + _global(2, "zwlr_screencopy_manager_v1", 3)
        conn.sendall(wire[:7])
        conn.sendall(wire[7:] + _global(3, "ext_data_control_manager_v1") + _event(3, 0, struct.pack("=I", 0)))
    fake = compositor(script)
    got = wayland_globals.names({"WAYLAND_DISPLAY": fake.path})
    assert got == {"wl_compositor", "zwlr_screencopy_manager_v1", "ext_data_control_manager_v1"}
    assert fake.requests == (struct.pack("=III", 1, (12 << 16) | 1, 2)
                             + struct.pack("=III", 1, (12 << 16) | 0, 3))


def test_a_name_without_a_slash_is_looked_for_in_the_runtime_folder(compositor):
    fake = compositor(lambda conn: conn.sendall(_global(1, "wl_shm") + _event(3, 0, b"\0" * 4)))
    got = wayland_globals.names({"WAYLAND_DISPLAY": "wayland-test", "XDG_RUNTIME_DIR": fake.folder})
    assert got == {"wl_shm"}


@pytest.mark.parametrize("script", [
    lambda conn: conn.sendall(_event(1, 0, struct.pack("=III", 1, 1, 1)) + _event(3, 0, b"\0" * 4)),
    lambda conn: conn.sendall(_event(2, 0, b"\0" * 8) + b"\xff\xff\xff\xff\xff\xff\xff\xff"),
    lambda conn: conn.sendall(_global(1, "wl_shm")),          # never says it is done
    lambda conn: None,                                        # hangs up
])
def test_a_compositor_that_misbehaves_gives_an_empty_set(compositor, monkeypatch, script):
    monkeypatch.setattr(wayland_globals, "_TIMEOUT", 0.3)
    fake = compositor(script)
    started = time.monotonic()
    assert wayland_globals.names({"WAYLAND_DISPLAY": fake.path}) == frozenset()
    assert time.monotonic() - started < 2


def test_no_socket_is_an_empty_set(tmp_path):
    assert wayland_globals.names({}) == frozenset()
    assert wayland_globals.names({"WAYLAND_DISPLAY": str(tmp_path / "none")}) == frozenset()


# -- the privacy rules ---------------------------------------------------------------------

def w(app, **kw):
    return Window(id=kw.pop("id", app), app_id=app, **kw)


def test_a_screen_picture_is_blocked_by_a_visible_password_manager_only():
    assert private_apps.verdict([w("org.keepassxc.KeePassXC.desktop")], None).blocked == \
        "Close or hide KeePassXC first."
    assert private_apps.verdict([w("1Password")], None).blocked == "Close or hide 1Password first."
    assert private_apps.verdict([w("com.bitwarden.desktop.helper")], None).blocked
    # Not showing: minimized, on another workspace, or not a password manager at all.
    assert not private_apps.verdict([w("keepassxc", minimized=True), w("keepassxc", visible=False)], None).blocked
    assert not private_apps.verdict([w("org.gnome.Nautilus"), w("com.harbor.assistant")], None).blocked


def test_a_window_picture_is_blocked_only_when_it_is_that_window():
    manager, notes = w("keepassxc"), w("org.gnome.TextEditor")
    assert private_apps.verdict([manager, notes], notes) == private_apps.Verdict()
    assert "holds passwords" in private_apps.verdict([manager, notes], manager).blocked


def test_browsers_and_private_windows_warn():
    one = private_apps.verdict([w("firefox")], None)
    assert not one.blocked and "Firefox" in one.warning
    private = private_apps.verdict([w("org.mozilla.firefox", title="Mozilla Firefox (Private Browsing)")], None)
    assert "private browsing window in Firefox" in private.warning
    # The word in a title means nothing for an app that is not a browser.
    assert private_apps.verdict([w("org.gnome.TextEditor", title="incognito.txt")], None) == private_apps.Verdict()


def test_names_are_plain_one_line_text():
    assert private_apps.plain("a\u202eb\x00\n  c\x1b") == "ab c"
    assert len(private_apps.plain("x" * 500)) == private_apps.MAX_NAME
    assert private_apps.name_of(w("org.gnome.TextEditor")) == "Texteditor"
    assert private_apps.name_of(w("")) == "Window"


# -- fixtures for taking pictures -------------------------------------------------------------

class Desk(Backend):
    name = "Test"

    def __init__(self, *open_windows):
        self.open = list(open_windows)

    def list(self):
        return list(self.open)


@pytest.fixture
def home(tmp_path, monkeypatch):
    run = Path(tempfile.mkdtemp(prefix="hr"))
    run.chmod(0o700)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(run))
    pictures = tmp_path / "Pictures"
    pictures.mkdir()
    monkeypatch.setattr(folders, "folder", lambda name: pictures if name == "pictures" else None)
    monkeypatch.setattr(time, "strftime", lambda fmt, *a: "20261211-120000")
    monkeypatch.setattr(power, "screen_locked", lambda: False)
    yield pictures
    shutil.rmtree(run, ignore_errors=True)


def on_desktop(monkeypatch, found, *, globals_=WLR, windows_=None, reason=""):
    monkeypatch.setattr(sessions, "detect", lambda *a, **k: found)
    monkeypatch.setattr(wayland_globals, "names", lambda *a, **k: globals_)
    desk = Desk(*(windows_ or []))
    monkeypatch.setattr(windows, "backend", lambda *a, **k: desk if windows_ is not None else (_ for _ in ()).throw(
        windows.WindowError("no list")))
    monkeypatch.setattr(windows, "reason", lambda *a, **k: reason)
    return desk


def grim(argv, stdin):
    Path(argv[-1]).write_bytes(PNG)
    return proc.Result(0)


def shots(home):
    return sorted(p.name for p in home.glob("*")) if home.exists() else []


# -- grim ----------------------------------------------------------------------------------------

def test_a_screen_picture_is_saved_once_and_the_private_copy_is_gone(home, monkeypatch):
    on_desktop(monkeypatch, session("sway"), windows_=[w("org.gnome.Nautilus")])
    Programs(monkeypatch, {("grim",): grim})
    said = screen.capture()
    assert said.startswith("Saved screenshot-20261211-120000.png to ")
    assert shots(home) == ["screenshot-20261211-120000.png"]
    assert (home / shots(home)[0]).read_bytes() == PNG
    assert list(sessions.private_dir().glob("*")) == []
    # Same second: a new name, nothing replaced.
    assert "screenshot-20261211-120000-1.png" in screen.capture()
    assert len(shots(home)) == 2


def test_a_named_file_is_never_replaced(home, monkeypatch, tmp_path):
    on_desktop(monkeypatch, session("sway"), windows_=[])
    Programs(monkeypatch, {("grim",): grim})
    target = tmp_path / "mine.png"
    target.write_bytes(b"precious")
    said = screen.capture("screen", str(target))
    assert said == "(There is already a file named mine.png there, so Harbor didn't replace it.)"
    assert target.read_bytes() == b"precious"
    assert screen.capture("screen", str(tmp_path / "other")).startswith("Saved other.png to ")
    assert screen.capture("screen", str(tmp_path) + "/").startswith("Saved screenshot-")


def test_a_screenshot_is_readable_only_by_its_owner(home, monkeypatch):
    on_desktop(monkeypatch, session("sway"), windows_=[])
    Programs(monkeypatch, {("grim",): grim})
    old = os.umask(0o022)
    try:
        assert screen.capture().startswith("Saved ")
    finally:
        os.umask(old)
    assert stat.S_IMODE((home / shots(home)[0]).stat().st_mode) == 0o600


def test_no_folder_is_made_for_a_screenshot(home, monkeypatch, tmp_path):
    on_desktop(monkeypatch, session("sway"), windows_=[])
    programs = Programs(monkeypatch, {("grim",): grim})
    for given in (str(tmp_path / "new" / "deeper" / "shot.png"), str(tmp_path / "new") + "/",
                  "Holiday/shot.png"):
        said = screen.capture("screen", given)
        assert said.startswith("(There is no folder at ") and "didn't save" in said, given
    assert not (tmp_path / "new").exists() and not (home / "Holiday").exists()
    assert not programs.calls                           # no picture taken
    home.rmdir()                                        # no Pictures folder: the home folder, not a new one
    assert screen.capture().startswith(f"Saved screenshot-20261211-120000.png to {Path.home()} ")
    assert not home.exists()
    (Path.home() / "screenshot-20261211-120000.png").unlink()


def test_an_area_is_picked_with_slurp_and_handed_to_grim_as_one_argument(home, monkeypatch):
    on_desktop(monkeypatch, session("sway"), windows_=[])
    programs = Programs(monkeypatch, {("slurp",): "10,20 300x200\n", ("grim",): grim})
    assert screen.capture("selection").startswith("Saved ")
    assert ["grim", "-g", "10,20 300x200"] == programs.calls[1][:3]
    Programs(monkeypatch, {("slurp",): "10,20 300x200; rm -rf ~\n", ("grim",): grim})
    assert screen.capture("selection").startswith("(The desktop gave an area Harbor couldn't read")


def test_backing_out_of_the_picker_is_the_exact_cancel_sentence(home, monkeypatch):
    on_desktop(monkeypatch, session("sway"), windows_=[])
    Programs(monkeypatch, {("slurp",): proc.Result(1, err="selection cancelled"), ("grim",): grim})
    assert screen.capture("selection") == "Screenshot cancelled — nothing was saved."
    assert shots(home) == []


def test_a_window_picture_is_of_the_front_window_not_harbors(home, monkeypatch):
    harbor = w("com.harbor.assistant", id="1", focused=True)
    editor = w("org.gnome.TextEditor", id="2", x=100, y=50, width=640, height=480)
    on_desktop(monkeypatch, session("sway"), windows_=[harbor, editor])
    programs = Programs(monkeypatch, {("grim",): grim})
    assert screen.capture("window").startswith("Saved ")
    assert programs.calls[0][:3] == ["grim", "-g", "100,50 640x480"]


def test_a_picture_with_a_password_manager_showing_is_refused_before_it_is_taken(home, monkeypatch):
    manager = w("org.keepassxc.KeePassXC", width=400, height=300)
    on_desktop(monkeypatch, session("sway"), windows_=[manager, w("org.gnome.Nautilus", focused=True)])
    programs = Programs(monkeypatch, {("grim",): grim})
    assert screen.capture() == "(Close or hide KeePassXC first.)"
    assert programs.calls == [] and shots(home) == []


def test_a_picture_of_a_window_holds_what_lies_over_it(home, monkeypatch):
    editor = w("org.gnome.TextEditor", id="2", focused=True, x=100, y=100, width=600, height=400)
    over = w("org.keepassxc.KeePassXC", id="3", x=500, y=300, width=400, height=300)
    far = w("org.keepassxc.KeePassXC", id="4", x=900, y=700, width=100, height=100)
    desk = on_desktop(monkeypatch, session("sway"), windows_=[editor, over])
    programs = Programs(monkeypatch, {("grim",): grim})
    assert screen.capture("window") == "(Close or hide KeePassXC first.)"
    assert screen.look("window").blocked == "Close or hide KeePassXC first."
    assert programs.calls == []
    desk.open = [editor, far, w("org.gnome.Nautilus", id="5", x=0, y=0, width=50, height=50)]
    assert screen.capture("window").startswith("Saved ")
    over_browser = w("firefox", id="6", x=0, y=0, width=300, height=300)
    desk.open = [editor, over_browser]
    assert "Firefox will be in this picture" in screen.capture("window")
    # The same window under the target: minimized or on another workspace is not in it.
    desk.open = [editor, w("keepassxc", id="7", x=0, y=0, width=900, height=900, minimized=True)]
    assert screen.capture("window").startswith("Saved ")


def test_a_password_manager_that_appears_while_the_picker_is_open_saves_nothing(home, monkeypatch):
    desk = on_desktop(monkeypatch, session("sway"), windows_=[w("org.gnome.Nautilus")])

    def pick_slowly(argv, stdin):
        desk.open.append(w("seahorse"))
        Path(argv[-1]).write_bytes(PNG)
        return proc.Result(0)
    Programs(monkeypatch, {("slurp",): "0,0 100x100", ("grim",): pick_slowly})
    assert screen.capture("selection") == "(Close or hide Passwords and Keys first.)"
    assert shots(home) == [] and list(sessions.private_dir().glob("*")) == []


def test_bitwardens_own_id_ends_in_desktop_and_is_still_known():
    assert private_apps.password_manager(w("com.bitwarden.desktop")) == "Bitwarden"
    assert private_apps.password_manager(w("org.keepassxc.KeePassXC.desktop")) == "KeePassXC"
    assert private_apps.browser(w("firefox.desktop")) == "Firefox"


def test_a_browser_in_the_picture_is_said_after_the_receipt(home, monkeypatch):
    on_desktop(monkeypatch, session("sway"), windows_=[w("firefox")])
    Programs(monkeypatch, {("grim",): grim})
    said = screen.capture()
    assert said.startswith("Saved ") and "Firefox will be in this picture" in said


def test_a_program_that_wrote_no_picture_is_a_failure(home, monkeypatch):
    on_desktop(monkeypatch, session("sway"), windows_=[])
    Programs(monkeypatch, {("grim",): lambda argv, stdin: proc.Result(0)})
    assert screen.capture() == "(The screenshot program finished, but no picture came out.)"
    Programs(monkeypatch, {("grim",): proc.Result(1, err="failed to create buffer")})
    assert screen.capture() == "(The screenshot program failed: failed to create buffer)"


def test_missing_tools_name_the_package(home, monkeypatch):
    on_desktop(monkeypatch, session("sway"), windows_=[])
    monkeypatch.setattr(bus, "portal_version", lambda *_: 0)
    Programs(monkeypatch, {})
    assert screen.available()["screen_capture"] == "Harbor needs the grim package to take screenshots on Sway."
    Programs(monkeypatch, {("grim",): grim})
    assert screen.available() == {"screen_capture": "", "look": ""}
    assert screen.capture("selection") == \
        "(Harbor needs the slurp package to pick part of the screen on Sway.)"


# -- X11 -------------------------------------------------------------------------------------------

def test_x11_pictures_go_through_the_helper_with_isolated_python(home, monkeypatch, tmp_path):
    helper = tmp_path / "x11_helper.py"
    helper.write_text("")
    monkeypatch.setattr(screen, "_X11_HELPER", helper)
    editor = w("gedit", id="0x3a00007", focused=True)
    on_desktop(monkeypatch, session("xfce", wayland=False), windows_=[editor])
    python = os.path.basename(sys.executable)

    def helper_run(argv, stdin):
        Path(argv[-1]).write_bytes(PNG)
        return proc.Result(0, '{"ok": true}')
    programs = Programs(monkeypatch, {(python,): helper_run})
    assert screen.capture("window").startswith("Saved ")
    assert programs.calls[0][1:] == ["-I", str(helper), "grab", "0x3a00007", programs.calls[0][-1]]
    assert screen.capture().startswith("Saved ")
    assert programs.calls[1][3:5] == ["grab", "root"]
    Programs(monkeypatch, {(python,): proc.Result(1, '{"error": "cannot open display"}')})
    assert screen.capture() == "(The screenshot failed: cannot open display)"


def test_x11_selection_uses_the_first_picker_installed(home, monkeypatch):
    on_desktop(monkeypatch, session("xfce", wayland=False), windows_=[])
    programs = Programs(monkeypatch, {("scrot", "-s"): grim})
    assert screen.capture("selection").startswith("Saved ")
    assert programs.calls[0][:2] == ["scrot", "-s"]
    Programs(monkeypatch, {("scrot", "-s"): proc.Result(1)})
    assert screen.capture("selection") == screen.CANCELLED


# -- the portal ------------------------------------------------------------------------------------

IFACE = "org.freedesktop.portal.Screenshot"


def portal_bus(monkeypatch, tmp_path, answer, *, version=2, targets=None):
    props = {"version": version, **({"AvailableTargets": targets} if targets is not None else {})}
    fake = FakeBus(props={(bus.PORTAL, bus.PORTAL_PATH, IFACE): props},
                   methods={(bus.PORTAL, IFACE, "Screenshot"): ("/handle",)}, signals=[answer])
    use_buses(monkeypatch, session=fake)
    return fake


def portal_file(folder: Path, data=PNG, name="Screenshot from 2026.png") -> Path:
    folder.mkdir(exist_ok=True)
    path = folder / name
    path.write_bytes(data)
    return path


def uri(path) -> str:
    from urllib.parse import quote
    return "file://" + quote(str(path))


def test_the_portal_picture_is_copied_and_the_portals_copy_deleted(home, monkeypatch, tmp_path):
    on_desktop(monkeypatch, session("gnome"), globals_=frozenset({"wl_compositor"}))
    theirs = portal_file(tmp_path / "portal")
    fake = portal_bus(monkeypatch, tmp_path, (":1.9", (0, {"uri": uri(theirs)})))
    Programs(monkeypatch, {})
    assert screen.capture().startswith("Saved screenshot-")
    assert (home / "screenshot-20261211-120000.png").read_bytes() == PNG
    assert not theirs.exists()
    options = fake.calls[-1][-1][-1]
    assert options["interactive"] == ("b", False) and "target" not in options


def test_a_window_or_area_is_interactive_and_names_its_target_when_offered(home, monkeypatch, tmp_path):
    on_desktop(monkeypatch, session("gnome"), globals_=frozenset())
    for region, want in (("window", 2), ("selection", 4)):
        theirs = portal_file(tmp_path / "portal", name=f"{region}.png")
        fake = portal_bus(monkeypatch, tmp_path, (":1.9", (0, {"uri": uri(theirs)})),
                          version=3, targets=1 | 2 | 4)
        assert screen.capture(region, str(tmp_path / f"{region}-out.png")).startswith("Saved ")
        options = fake.calls[-1][-1][-1]
        assert options["interactive"] == ("b", True) and options["target"] == ("u", want)


def test_cancelling_the_portal_dialog_is_the_exact_cancel_sentence(home, monkeypatch, tmp_path):
    on_desktop(monkeypatch, session("gnome"), globals_=frozenset())
    portal_bus(monkeypatch, tmp_path, (":1.9", (1, {})))
    assert screen.capture("window") == "Screenshot cancelled — nothing was saved."
    portal_bus(monkeypatch, tmp_path, (":1.9", (2, {})))
    assert screen.capture("window") == "(The desktop's screenshot service couldn't take the picture.)"
    use_buses(monkeypatch, session=FakeBus(
        props={(bus.PORTAL, bus.PORTAL_PATH, IFACE): {"version": 2}},
        methods={(bus.PORTAL, IFACE, "Screenshot"): ("/handle",)}))     # nobody ever answers
    assert "Nobody answered" in screen.capture("window")


def test_the_portal_files_that_are_refused(home, monkeypatch, tmp_path):
    on_desktop(monkeypatch, session("gnome"), globals_=frozenset())
    folder = tmp_path / "portal"
    real = portal_file(folder)
    link = folder / "link.png"
    link.symlink_to(real)
    (folder / "dir.png").mkdir()
    fifo = folder / "pipe.png"
    os.mkfifo(fifo)
    cases = {
        "a link": uri(link),
        "a folder": uri(folder / "dir.png"),
        "a pipe": uri(fifo),
        "a text file": uri(portal_file(folder, b"not a picture", "text.png")),
        "a missing file": uri(folder / "gone.png"),
        "another host": "file://elsewhere" + str(real),
        "another scheme": "https://example.com/x.png",
        "a relative path": "file:x.png",
    }
    for why, address in cases.items():
        portal_bus(monkeypatch, tmp_path, (":1.9", (0, {"uri": address})))
        said = screen.capture()
        assert said.startswith("(The desktop's screenshot file wasn't one Harbor could safely use"), why
    assert shots(home) == [] and real.exists()
    # Not ours.
    monkeypatch.setattr(screen, "_owned", lambda info: False)
    portal_bus(monkeypatch, tmp_path, (":1.9", (0, {"uri": uri(real)})))
    assert "safely use" in screen.capture()
    assert real.exists() and shots(home) == []


def test_a_portal_copy_that_cannot_be_deleted_is_said(home, monkeypatch, tmp_path):
    if os.getuid() == 0:
        pytest.skip("root can delete from a read-only folder")
    on_desktop(monkeypatch, session("gnome"), globals_=frozenset())
    folder = tmp_path / "portal"
    theirs = portal_file(folder)
    folder.chmod(0o500)
    try:
        portal_bus(monkeypatch, tmp_path, (":1.9", (0, {"uri": uri(theirs)})))
        said = screen.capture()
    finally:
        folder.chmod(0o700)
    assert said.startswith("Saved ") and "couldn't delete the desktop's own copy" in said


def test_no_screenshot_service_is_a_sentence_naming_it(home, monkeypatch, tmp_path):
    on_desktop(monkeypatch, session("gnome"), globals_=frozenset())
    use_buses(monkeypatch, session=None)
    assert screen.available()["screen_capture"] == \
        "Harbor needs the xdg-desktop-portal screenshot service to take screenshots on GNOME."


# -- Look ------------------------------------------------------------------------------------------

def test_look_keeps_a_private_picture_labelled_by_the_app(home, monkeypatch):
    editor = w("org.gnome.TextEditor", id="2", focused=True, width=500, height=400)
    on_desktop(monkeypatch, session("sway"), windows_=[editor])
    Programs(monkeypatch, {("slurp",): "0,0 100x100", ("grim",): grim})
    got = screen.look("window")
    assert (got.label, got.blocked, got.warning, got.must_confirm) == ("Texteditor", "", "", False)
    assert Path(got.image).parent == sessions.private_dir() and Path(got.image).read_bytes() == PNG
    assert screen.look("screen").label == "Screen"
    assert screen.look("selection").label == "Selected area"
    assert screen.look("everything").blocked
    assert screen.discard(got.image) and not Path(got.image).exists()


@pytest.mark.parametrize("kind,globals_", [("sway", WLR), ("x11", frozenset())])
def test_no_picture_is_taken_of_a_locked_screen(home, monkeypatch, kind, globals_):
    on_desktop(monkeypatch, session("sway") if kind == "sway" else session("xfce", wayland=False),
               globals_=globals_, windows_=[w("org.gnome.TextEditor", id="2", focused=True, width=9, height=9)])
    programs = Programs(monkeypatch, {("grim",): grim, ("slurp",): "0,0 9x9"})
    monkeypatch.setattr(power, "screen_locked", lambda: True)
    for region in screen.REGIONS:
        if kind == "x11" and region == "selection":
            continue                                    # needs a picker program, none here
        assert screen.capture(region) == f"({screen.LOCKED})"
        assert screen.look(region) == screen.Look(blocked=screen.LOCKED)
    assert programs.calls == [] and shots(home) == []


def test_a_picture_taken_as_the_screen_locks_is_dropped(home, monkeypatch):
    on_desktop(monkeypatch, session("sway"), windows_=[w("org.gnome.Nautilus")])
    locked = []
    monkeypatch.setattr(power, "screen_locked", lambda: bool(locked))

    def lock_meanwhile(argv, stdin):
        locked.append(True)
        return grim(argv, stdin)
    Programs(monkeypatch, {("grim",): lock_meanwhile})
    assert screen.capture() == f"({screen.LOCKED})" and shots(home) == []
    locked.clear()
    assert screen.look().blocked == screen.LOCKED
    assert list(sessions.private_dir().glob("*")) == []


def test_look_refuses_while_a_password_manager_shows(home, monkeypatch):
    on_desktop(monkeypatch, session("sway"), windows_=[w("com.bitwarden.desktop")])
    programs = Programs(monkeypatch, {("grim",): grim})
    got = screen.look("screen")
    assert got.blocked == "Close or hide Bitwarden first." and got.image == "" and programs.calls == []


def test_a_password_manager_that_appears_while_picking_is_caught_and_the_picture_dropped(home, monkeypatch):
    desk = on_desktop(monkeypatch, session("sway"), windows_=[w("org.gnome.Nautilus")])

    def pick_slowly(argv, stdin):
        desk.open.append(w("keepassxc"))
        Path(argv[-1]).write_bytes(PNG)
        return proc.Result(0)
    Programs(monkeypatch, {("slurp",): "0,0 100x100", ("grim",): pick_slowly})
    got = screen.look("selection")
    assert got.blocked == "Close or hide KeePassXC first."
    assert list(sessions.private_dir().glob("*")) == []


def test_without_a_window_list_look_asks_the_person_to_check(home, monkeypatch):
    on_desktop(monkeypatch, session("gnome"), globals_=frozenset())
    theirs = portal_file(home.parent / "p")
    portal_bus(monkeypatch, home.parent, (":1.9", (0, {"uri": uri(theirs)})))
    got = screen.look("screen")
    assert got.must_confirm and "can't tell whether a password manager" in got.warning
    # A window picked in the desktop's own dialog may have been the whole screen.
    theirs = portal_file(home.parent / "p")
    portal_bus(monkeypatch, home.parent, (":1.9", (0, {"uri": uri(theirs)})))
    picked = screen.look("window")
    assert picked.must_confirm and picked.warning == screen.CHOSEN and picked.label == "Window"


def test_a_browser_in_a_look_warns_and_must_be_confirmed(home, monkeypatch):
    on_desktop(monkeypatch, session("sway"), windows_=[w("org.mozilla.firefox", title="x")])
    Programs(monkeypatch, {("grim",): grim})
    got = screen.look("screen")
    assert got.must_confirm and "Firefox" in got.warning and got.blocked == ""


def test_old_looks_are_removed_and_discard_touches_only_ours(home, monkeypatch, tmp_path):
    on_desktop(monkeypatch, session("sway"), windows_=[])
    Programs(monkeypatch, {("grim",): grim})
    folder = sessions.private_dir()
    old = folder / ("look-" + "a" * 32 + ".png")
    fresh = folder / ("look-" + "b" * 32 + ".png")
    other = folder / "notes.txt"
    for item in (old, fresh, other):
        item.write_bytes(b"x")
    long_ago = time.time() - 700
    os.utime(old, (long_ago, long_ago))
    os.utime(other, (long_ago, long_ago))
    screen.look("screen")
    assert not old.exists() and fresh.exists() and other.exists()
    outside = tmp_path / ("look-" + "c" * 32 + ".png")
    outside.write_bytes(b"x")
    assert not screen.discard(str(outside)) and not screen.discard(str(other))
    assert not screen.discard(str(folder / ".." / fresh.name)) and outside.exists()
    assert screen.discard(str(fresh))


# -- the routes --------------------------------------------------------------------------------------

def capture_is(monkeypatch, reason=""):
    from service.linux import capabilities
    monkeypatch.setattr(capabilities, "reason", lambda tool: reason if tool == "screen_capture" else "?")


def test_look_takes_no_picture_while_screen_capture_is_hidden(home, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    capture_is(monkeypatch, "Screenshots are off here.")
    monkeypatch.setattr(screen, "look", lambda *_: pytest.fail("it took a picture"))
    app = FastAPI()
    app.include_router(feature.routers()[0])
    assert TestClient(app).post("/desktop/look", json={"region": "screen"}).json() == {
        "ok": False, "reason": "Screenshots are off here."}


def test_the_routes_hand_out_a_picture_by_a_random_id_that_expires(home, monkeypatch):
    capture_is(monkeypatch)
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    on_desktop(monkeypatch, session("sway"), windows_=[w("org.gnome.Nautilus")])
    Programs(monkeypatch, {("grim",): grim})
    app = FastAPI()
    for router in feature.routers():
        app.include_router(router)
    client = TestClient(app)
    made = client.post("/desktop/look", json={"region": "screen"}).json()
    assert made["ok"] and made["label"] == "Screen" and made["must_confirm"] is False
    assert len(made["image_id"]) >= 32
    got = client.get(f"/desktop/look/{made['image_id']}")
    assert got.content == PNG and got.headers["content-type"] == "image/png"
    assert client.get("/desktop/look/guessed").status_code == 404
    assert client.delete(f"/desktop/look/{made['image_id']}").json() == {"ok": True}
    assert client.get(f"/desktop/look/{made['image_id']}").status_code == 404
    assert list(sessions.private_dir().glob("*")) == []
    again = client.post("/desktop/look", json={}).json()
    key = again["image_id"]
    feature._pictures[key] = (feature._pictures[key][0], time.monotonic() - 1)
    assert client.get(f"/desktop/look/{key}").status_code == 404
    assert key in feature._pictures                         # a GET changes nothing
    feature._forget_expired()
    assert key not in feature._pictures and list(sessions.private_dir().glob("*")) == []


async def test_a_look_nobody_removed_is_gone_when_its_time_is_up(home, monkeypatch):
    import asyncio
    capture_is(monkeypatch)
    on_desktop(monkeypatch, session("sway"), windows_=[])
    Programs(monkeypatch, {("grim",): grim})
    later = []
    monkeypatch.setattr(asyncio.get_running_loop(), "call_later", lambda after, do, *a: later.append((after, do)))
    made = await feature.look(feature.Wanted())
    (after, do), = [item for item in later if item[1] is feature._forget_expired]
    assert made["ok"] and after > screen.LOOK_SECONDS
    feature._pictures[made["image_id"]] = (feature._pictures[made["image_id"]][0], time.monotonic() - 1)
    do()
    assert list(sessions.private_dir().glob("*")) == []


def test_a_blocked_look_is_a_reason_not_an_id(home, monkeypatch):
    capture_is(monkeypatch)
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    on_desktop(monkeypatch, session("sway"), windows_=[w("keepassxc")])
    Programs(monkeypatch, {("grim",): grim})
    app = FastAPI()
    app.include_router(feature.routers()[0])
    assert TestClient(app).post("/desktop/look", json={"region": "screen"}).json() == {
        "ok": False, "reason": "Close or hide KeePassXC first."}


def test_the_feature_reports_what_is_missing(home, monkeypatch):
    on_desktop(monkeypatch, session("sway"), windows_=[])
    monkeypatch.setattr(bus, "portal_version", lambda *_: 0)
    Programs(monkeypatch, {})
    feature.watch.refresh()
    assert feature.tools() == {"screen_capture": "Harbor needs the grim package to take screenshots on Sway."}
    assert [row[1] for row in feature.doctor()] == ["missing", "missing"]
    Programs(monkeypatch, {("grim",): grim})
    assert feature.watch.refresh()
    assert feature.tools() == {"screen_capture": ""}
