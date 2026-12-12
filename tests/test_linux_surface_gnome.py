"""The GNOME extension's files and the Python that talks to it: no GNOME needed."""
import json
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "linux"))

from harbor_shell.surface import gnome  # noqa: E402

EXT = ROOT / "linux" / "gnome-extension" / gnome.UUID
JS = (EXT / "extension.js").read_text(encoding="utf-8")
PY = (ROOT / "linux" / "harbor_shell" / "surface" / "gnome.py").read_text(encoding="utf-8")


def test_metadata_is_valid():
    meta = json.loads((EXT / "metadata.json").read_text(encoding="utf-8"))
    assert meta["uuid"] == gnome.UUID == EXT.name
    assert meta["settings-schema"] == gnome.SCHEMA
    assert meta["shell-version"] == ["46", "47", "48", "49", "50"]
    assert meta["name"] and meta["description"]


def test_schema_id_and_keys_match():
    root = ET.parse(EXT / "schemas" / f"{gnome.SCHEMA}.gschema.xml").getroot()
    schema = root.find("schema")
    assert schema.get("id") == gnome.SCHEMA
    keys = {k.get("name"): k.find("default").text for k in schema.findall("key")}
    assert tuple(keys) == gnome.KEY_ACTIONS
    assert keys["ask"] == '["<Control><Alt>space"]'
    assert keys["ask-voice"] == '["<Control><Alt><Shift>space"]'
    assert keys["look"] == '["<Control><Alt>l"]'
    assert keys["search"] == '["<Control><Alt>f"]'
    assert re.search(r"const KEYS = \[([^\]]*)\]", JS).group(1).replace("'", "").replace(" ", "").split(",") == list(
        gnome.KEY_ACTIONS
    )


def test_the_uuid_is_the_same_everywhere():
    assert re.fullmatch(r"[\w.-]+@[\w.-]+", gnome.UUID)
    assert (EXT / "icons" / "harbor-symbolic.svg").is_file()
    assert (EXT / "stylesheet.css").is_file()


def _members(xml_const):
    xml = re.search(rf"const {xml_const} = `(.*?)`;", JS, re.S).group(1)
    xml = re.sub(r"\$\{[^}]*\}", "x", xml)
    return ET.fromstring(xml).iter("method"), ET.fromstring(xml).iter("signal")


def test_every_bus_member_is_known_to_the_python_side():
    methods, signals = _members("SHELL_XML")
    for m in methods:
        assert f'"{m.get("name")}"' in PY, m.get("name")
    for s in signals:
        assert f'"{s.get("name")}"' in PY, s.get("name")
    methods, _ = _members("WINDOWS_XML")
    assert {m.get("name") for m in methods} == {"List", "Act"}
    for value in (gnome.HARBOR_NAME, gnome.SHELL_NAME, gnome.SHELL_PATH, gnome.WINDOWS_PATH):
        assert f"'{value}'" in JS, value
    assert gnome.SHELL_IFACE in JS
    assert gnome.WINDOWS_IFACE in JS


def test_the_extension_has_no_top_edge_and_puts_the_card_against_the_bar():
    """Linux Harbor has no notch: nothing waits at the top of the screen to open the card."""
    _methods, signals = _members("SHELL_XML")
    assert "EdgeTriggered" not in {s.get("name") for s in signals}
    for gone in ("EdgeTriggered", "EDGE_", "_buildSensors", "addTopChrome", "CARD_GAP"):
        assert gone not in JS and gone not in PY, gone
    assert re.search(r"const y = wa\.y;", JS), "the work area's top: right under the top bar"


def test_every_method_in_the_xml_has_a_handler_that_checks_the_caller():
    names = re.findall(r'<method name="(\w+)"', JS)
    assert len(names) == 10
    for name in names:
        assert re.search(rf"{name}Async: \(.*?\) => this\._guard\(", JS), name


def test_offered_only_on_gnome(tmp_path):
    for desktop, offered in (("ubuntu:GNOME", True), ("GNOME", True), ("KDE", False), ("", False)):
        got = gnome.extension_state(tmp_path, [], enabled=([], [], True), environ={"XDG_CURRENT_DESKTOP": desktop})
        assert got["offered"] is offered


def _put(base: Path):
    folder = base / "gnome-shell" / "extensions" / gnome.UUID
    folder.mkdir(parents=True)
    (folder / "metadata.json").write_text("{}")


def test_installed_in_home_or_a_data_dir(tmp_path):
    home, system = tmp_path / "home", tmp_path / "usr-share"
    env = {"XDG_CURRENT_DESKTOP": "GNOME"}
    none = gnome.extension_state(home, [system], enabled=([], [], True), environ=env)
    assert none == {"offered": True, "installed": False, "enabled": False, "needs_logout": False}
    _put(home / ".local" / "share")
    assert gnome.extension_state(home, [system], enabled=([], [], True), environ=env)["installed"]
    other = tmp_path / "other"
    _put(system)
    assert gnome.extension_state(other, [system], enabled=([], [], True), environ=env)["installed"]


def test_enabled_and_needs_logout(tmp_path):
    _put(tmp_path / ".local" / "share")
    env = {"XDG_CURRENT_DESKTOP": "GNOME"}

    def state(**kw):
        return gnome.extension_state(tmp_path, [], environ=env, **kw)

    assert state(enabled=([gnome.UUID], [], True))["enabled"]
    assert not state(enabled=([gnome.UUID], [gnome.UUID], True))["enabled"]
    assert not state(enabled=([gnome.UUID], [], False))["enabled"]
    assert not state(enabled=([], [], True))["enabled"]
    # The shell has not listed it: a log-out is needed. Not asked yet: no claim.
    assert state(enabled=([gnome.UUID], [], True), seen=[])["needs_logout"]
    assert not state(enabled=([gnome.UUID], [], True), seen=[gnome.UUID])["needs_logout"]
    assert not state(enabled=([gnome.UUID], [], True))["needs_logout"]


def test_copy_in_checks_and_copies(tmp_path):
    home = tmp_path / "home"
    assert gnome._copy_in(tmp_path / "missing", home)
    bad = tmp_path / "bad"
    bad.mkdir()
    (bad / "metadata.json").write_text('{"uuid": "other@x"}')
    assert "not Harbor" in gnome._copy_in(bad, home)
    assert gnome._copy_in(EXT, home) == ""
    assert (home / ".local/share/gnome-shell/extensions" / gnome.UUID / "extension.js").is_file()
    assert gnome._copy_in(EXT, home) == ""  # again over the top


class Lists:
    """GNOME's two lists, as Gio.Settings gives them."""

    written = 0

    def __init__(self, **lists):
        self.lists = lists

    def get_strv(self, key):
        return self.lists[key.split("-")[0]]

    def set_strv(self, key, value):
        self.lists[key.split("-")[0]] = value

    @classmethod
    def sync(cls):
        cls.written += 1


def test_removing_takes_the_copy_and_both_listings_and_nothing_else(tmp_path, monkeypatch):
    lists = Lists(enabled=["a@x", gnome.UUID], disabled=[gnome.UUID, "b@x"])
    monkeypatch.setattr(gnome, "_gnome_settings", lambda: lists)
    assert gnome._copy_in(EXT, tmp_path) == ""
    copy = tmp_path / ".local/share/gnome-shell/extensions" / gnome.UUID
    other = copy.with_name("a@x")
    other.mkdir()
    assert gnome.remove(tmp_path) == "" and Lists.written
    assert not copy.exists() and other.is_dir()
    assert lists.lists == {"enabled": ["a@x"], "disabled": ["b@x"]}
    assert gnome.remove(tmp_path) == ""     # nothing there is fine too
    gnome._list_extension(gnome.UUID, True)
    gnome._list_extension(gnome.UUID, True)
    assert lists.lists == {"enabled": ["a@x", gnome.UUID], "disabled": ["b@x"]}


def test_removing_a_link_leaves_what_it_points_at(tmp_path, monkeypatch):
    monkeypatch.setattr(gnome, "_gnome_settings", lambda: None)
    mine = tmp_path / "mine"
    mine.mkdir()
    link = gnome._user_dir(tmp_path)
    link.parent.mkdir(parents=True)
    link.symlink_to(mine)
    assert gnome.remove(tmp_path) == "" and mine.is_dir() and not link.is_symlink()


def test_a_copy_that_cannot_be_deleted_is_said(tmp_path, monkeypatch):
    monkeypatch.setattr(gnome, "_gnome_settings", lambda: None)
    gnome._copy_in(EXT, tmp_path)

    def refuse(_path):
        raise PermissionError

    monkeypatch.setattr(gnome.shutil, "rmtree", refuse)
    assert str(gnome._user_dir(tmp_path)) in gnome.remove(tmp_path)
