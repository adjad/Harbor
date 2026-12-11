"""The status icon's decisions, the menu's layout and the notification store; none needs GTK.
tests/linux/shell/check_tray.py runs the same code on a real session bus."""
from __future__ import annotations

import html
import stat
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "linux"))
from harbor_shell.card import notifications, tray, trayicon  # noqa: E402
from harbor_shell.card.status import Status  # noqa: E402
from harbor_shell.card.tray import MenuModel, TrayItem  # noqa: E402


def test_kind_follows_the_mac_order_with_recording_first():
    assert Status().kind == "none"
    assert Status(setup_aside=True).kind == "setup"
    assert Status(due=3).kind == "due"
    assert Status(due=3, setup_aside=True).kind == "setup"      # due counts only when setup is not set aside
    assert Status(due=3, ready=True).kind == "ready"
    assert Status(due=3, ready=True, working=True).kind == "working"
    assert Status(working=True, recording=True, ready=True).kind == "recording"
    assert Status(setup_needed=True).kind == "none"             # only the menu cares


def test_labels_are_short_plain_words():
    assert Status().label == "Harbor"
    assert Status(due=2).label == "2 due"
    assert Status(working=True).label == "Working"
    assert Status(recording=True).label == "Recording"
    assert Status(download=0.426).label == "Downloading the model, 43%"
    assert Status(working=True, download=0.5).label == "Working. Downloading the model, 50%"
    assert Status(download=7.0).percent == 100 and Status(download=-1).percent == 0


def test_pixel_conversion_little_endian_unpremultiplies():
    # cairo word 0xAARRGGBB on a little-endian machine is the bytes B G R A, premultiplied.
    half_red = bytes((0, 0, 100, 200))
    assert trayicon.to_network_argb(half_red, byteorder="little") == bytes((200, 128, 0, 0))
    assert trayicon.to_network_argb(bytes((5, 6, 7, 255)), byteorder="little") == bytes((255, 7, 6, 5))
    assert trayicon.to_network_argb(bytes((9, 9, 9, 0)), byteorder="little") == bytes(4)


def test_pixel_conversion_big_endian_keeps_the_order():
    assert trayicon.to_network_argb(bytes((255, 1, 2, 3)), byteorder="big") == bytes((255, 1, 2, 3))
    assert trayicon.to_network_argb(bytes((200, 100, 0, 0)), byteorder="big") == bytes((200, 128, 0, 0))


def test_pixmaps_come_in_every_size():
    pytest.importorskip("cairo")
    found = trayicon.pixmaps(Status(due=2, download=0.4))
    assert [(w, h) for w, h, _ in found] == [(s, s) for s in (16, 22, 24, 32, 48, 64, 96)]
    assert all(len(data) == w * h * 4 for w, h, data in found)
    assert found[0][2] != trayicon.pixmaps(Status(due=2, download=0.4), dim=True)[0][2]


def items(*names):
    return [TrayItem(n, n.title()) for n in names]


def test_menu_numbers_stay_put_when_the_list_changes():
    m = MenuModel()
    m.update(items("open", "quit"))
    first = m.props(2)
    assert first == {"label": "Quit"}
    assert m.update(items("settings", "open", "quit")) is True
    assert m.props(2) == {"label": "Quit"}           # same number, same item
    assert m.choice(2) == "quit" and m.choice(3) == "settings"
    assert m.update(items("settings", "open", "quit")) is False


def test_revision_moves_only_when_something_shows_differently():
    m = MenuModel()
    m.update(items("open"))
    start = m.revision
    m.update(items("open"))
    assert m.revision == start
    m.update([TrayItem("open", "Open", enabled=False)])
    assert m.revision == start + 1


def test_item_properties():
    m = MenuModel()
    m.update([TrayItem("a", "Turn on_off", enabled=False, checked=True), TrayItem("", "", separator=True),
              TrayItem("b", "Plain", checked=False)])
    assert m.props(1) == {"label": "Turn on__off", "enabled": False, "toggle-type": "checkmark", "toggle-state": 1}
    assert m.props(2) == {"type": "separator"}
    assert m.props(3)["toggle-state"] == 0
    assert m.props(1, ["label"]) == {"label": "Turn on__off"}
    assert m.choice(1) is None and m.choice(2) is None      # disabled and separator do nothing


def test_layout_has_the_root_and_its_children():
    m = MenuModel()
    m.update(items("open", "quit"))
    revision, (number, props, kids) = m.layout(0, -1)
    assert revision == m.revision and number == 0 and props == {"children-display": "submenu"}
    assert [(n, p["label"]) for n, p, _ in kids] == [(1, "Open"), (2, "Quit")]
    assert m.layout(0, 0)[1][2] == []
    assert m.layout(1, -1)[1][2] == []
    assert m.layout(0, -1, ["label"])[1][1] == {}


def test_unknown_ids_are_not_errors_in_the_model():
    m = MenuModel()
    m.update(items("open"))
    assert m.layout(99, -1) is None and m.props(99) is None and m.choice(99) is None
    assert not m.known(99) and m.known(0) and m.known(1)
    assert [n for n, _ in m.group([1, 99, 0])] == [1, 0]
    assert [n for n, _ in m.group([])] == [0, 1]


def test_duplicate_ids_and_separators_get_their_own_numbers():
    m = MenuModel()
    m.update([TrayItem("a", "A"), TrayItem("a", "A again"), TrayItem("", "", separator=True),
              TrayItem("", "", separator=True)])
    assert [n for n, _ in m.group([])] == [0, 1, 2, 3, 4]


def test_the_module_imports_without_gi():
    assert "gi" not in sys.modules
    assert tray.WATCHER == "org.kde.StatusNotifierWatcher"


def test_notify_arguments():
    caps = {"actions", "body-markup"}
    app, replaces, icon, title, body, actions, hints, timeout = notifications.notify_args(
        "Hi", "a < b & c", [("do", "Do it")], caps, False, 7)
    assert (app, replaces, icon, title, timeout) == ("Harbor", 7, "com.harbor.assistant", "Hi", -1)
    assert body == "a &lt; b &amp; c"
    assert actions == ["default", "Open", "do", "Do it"]
    assert hints == {"desktop-entry": ("s", "com.harbor.assistant"), "urgency": ("y", 1)}


def test_a_plain_server_gets_no_actions_and_no_escaping():
    *_, body, actions, hints, _ = notifications.notify_args("Hi", "a < b", [("do", "Do it")], set(), True, 0)
    assert body == "a < b" and actions == [] and hints["urgency"] == ("y", 2)


def test_what_an_email_says_cannot_mark_up_a_notification():
    sly = '<b>Paid</b> <a href="https://example.com">here</a> <img src="file:///etc/passwd"/> &lt;i&gt;'
    body = notifications.notify_args("Hi", sly, [], {"body-markup", "body-hyperlinks", "body-images"}, False, 0)[4]
    assert "<" not in body and ">" not in body
    assert html.unescape(body) == sly, "and it is shown as it was written"


def test_a_notification_takes_any_text():
    *_, title, body, _actions, _hints, _ = notifications.notify_args("Hi \ud83d", "a\0b \ude00", [], set(), False, 0)
    assert (title, body) == ("Hi \ufffd", "a\ufffdb \ufffd")


def test_key_store_persists_and_keeps_the_last_500(tmp_path):
    path = tmp_path / "deep" / "sent.json"
    store = notifications.KeyStore(path)
    for n in range(520):
        store.add(f"k{n}")
    store.add("k519")
    again = notifications.KeyStore(path)
    assert "k519" in again and "k20" in again and "k19" not in again
    assert len(path.read_text()) < 10_000


def test_key_store_files_are_private(tmp_path):
    path = tmp_path / "harbor" / "sent.json"
    notifications.KeyStore(path).add("a")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert [p.name for p in path.parent.iterdir()] == ["sent.json"]      # no temp file left


def test_key_store_ignores_a_damaged_file(tmp_path):
    path = tmp_path / "sent.json"
    path.write_text("{not json")
    store = notifications.KeyStore(path)
    assert "x" not in store
    store.add("x")
    assert "x" in notifications.KeyStore(path)


def test_key_store_survives_a_folder_it_cannot_write(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("")
    store = notifications.KeyStore(blocker / "sent.json")
    store.add("a")
    assert "a" in store
