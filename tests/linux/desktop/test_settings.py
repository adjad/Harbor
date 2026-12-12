"""Wi-Fi, Bluetooth, dark mode, Do Not Disturb, the screen reader and mute, on made-up desktops."""
from __future__ import annotations

import pytest

from service.linux import bus
from service.linux.bus import BusError
from service.linux.desktop import levels, settings
from tests.linux.desktop.fakes import FakeBus, Programs, session, use_buses

NM, NMP = "org.freedesktop.NetworkManager", "/org/freedesktop/NetworkManager"
PORTAL = (bus.PORTAL, bus.PORTAL_PATH, "org.freedesktop.portal.Settings")


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(levels, "_SETTLE_SECONDS", 0)


def desktop(monkeypatch, name="gnome"):
    monkeypatch.setattr(settings.sessions, "detect", lambda: session(name))


def nm(wifi=True, hardware=True, enabled=True):
    props = {(NM, NMP, NM): {"WirelessHardwareEnabled": hardware, "WirelessEnabled": enabled}}
    if wifi:
        props[(NM, "/dev/0", NM + ".Device")] = {"DeviceType": 2}
    props[(NM, "/dev/1", NM + ".Device")] = {"DeviceType": 1}
    return FakeBus(props=props, methods={(NM, NM, "GetDevices"): ([["/dev/1", "/dev/0"]])})


def test_wifi_is_switched_and_read_back(monkeypatch):
    system = nm()
    use_buses(monkeypatch, system=system)
    assert settings.toggle("wifi", False) == "Wi-Fi turned off."
    assert system.sets == [(NM, NMP, NM, "WirelessEnabled", "b", False)]
    assert settings.toggle("Wi-Fi", True) == "Wi-Fi turned on."


def test_wifi_refusals(monkeypatch):
    use_buses(monkeypatch, system=nm(hardware=False))
    assert "switch on this computer is off" in settings.toggle("wifi", True)
    use_buses(monkeypatch, system=nm(wifi=False))
    assert settings.toggle("wifi", True) == "(There is no Wi-Fi in this computer.)"
    use_buses(monkeypatch, system=None)
    assert settings.toggle("wifi", True).startswith("(Harbor needs NetworkManager or iwd")


def test_wifi_that_does_not_change_is_not_called_done(monkeypatch):
    system = nm()
    system.set = lambda *a, **k: None          # accepted, but nothing happens
    use_buses(monkeypatch, system=system)
    assert settings.toggle("wifi", False) == \
        "(I asked for Wi-Fi to be turned off, but it still looks on.)"


def test_wifi_denied_says_why(monkeypatch):
    system = nm()

    def deny(*a, **k):
        raise BusError("org.freedesktop.NetworkManager.PermissionDenied", "Not authorized")
    system.set = deny
    use_buses(monkeypatch, system=system)
    assert settings.toggle("wifi", False) == \
        "(The computer didn't let Harbor change Wi-Fi: Not authorized.)"


def test_wifi_through_iwd(monkeypatch):
    iwd, path = "net.connman.iwd", "/net/connman/iwd/0/3"
    system = FakeBus(props={(iwd, path, iwd + ".Device"): {"Powered": True}},
                     methods={(iwd, "org.freedesktop.DBus.ObjectManager", "GetManagedObjects"):
                              ({path: {iwd + ".Device": {}}},)})
    use_buses(monkeypatch, system=system)
    assert settings.toggle("wifi", False) == "Wi-Fi turned off."
    assert system.sets[0][1:4] == (path, iwd + ".Device", "Powered")


def bluez(powered=(True,), block=False):
    ad = "org.bluez.Adapter1"
    objects = {f"/org/bluez/hci{i}": {ad: {}} for i in range(len(powered))}
    system = FakeBus(props={("org.bluez", p, ad): {"Powered": v} for p, v in zip(objects, powered)},
                     methods={("org.bluez", "org.freedesktop.DBus.ObjectManager", "GetManagedObjects"):
                              (objects,)})
    if block:
        def refuse(*a, **k):
            raise BusError("org.bluez.Error.Failed", "Blocked through rfkill")
        system.set = refuse
    return system


def test_bluetooth_every_adapter(monkeypatch):
    system = bluez((True, True))
    use_buses(monkeypatch, system=system)
    assert settings.toggle("bluetooth", False) == "Bluetooth turned off."
    assert len(system.sets) == 2
    use_buses(monkeypatch, system=bluez((False,), block=True))
    assert settings.toggle("bt", True).startswith("(Bluetooth is switched off with a switch or key")
    use_buses(monkeypatch, system=FakeBus(names=["org.bluez"], methods={
        ("org.bluez", "org.freedesktop.DBus.ObjectManager", "GetManagedObjects"): ({},)}))
    assert settings.toggle("bluetooth", True) == "(There is no Bluetooth in this computer.)"


def portal(value):
    return FakeBus(methods={(PORTAL[0], PORTAL[2], "ReadOne"): (value,)})


GSETTINGS = {("gsettings", "list-keys", "org.gnome.desktop.interface"): "color-scheme\ngtk-theme\n"}


def test_dark_mode_on_gnome_reads_the_portal(monkeypatch):
    desktop(monkeypatch)
    progs = Programs(monkeypatch, {**GSETTINGS, ("gsettings", "set"): ""})
    use_buses(monkeypatch, session=portal(1))
    assert settings.toggle("dark_mode", True) == "Dark mode turned on."
    assert progs.calls[-1] == ["gsettings", "set", "org.gnome.desktop.interface", "color-scheme", "prefer-dark"]
    use_buses(monkeypatch, session=portal(0))           # "no preference" is the light look
    assert settings.toggle("dark", False) == "Dark mode turned off."
    assert progs.calls[-1][-1] == "default"
    use_buses(monkeypatch, session=portal(2))
    assert settings.toggle("dark_mode", True).startswith("(I asked for dark mode to be turned on, but it still looks off")


def test_dark_mode_not_confirmed_when_the_portal_is_silent(monkeypatch):
    desktop(monkeypatch)
    Programs(monkeypatch, {**GSETTINGS, ("gsettings", "set"): ""})
    use_buses(monkeypatch, session=FakeBus())
    assert "couldn't check that it changed" in settings.toggle("dark_mode", True)


def test_dark_mode_other_compositors_say_who_follows(monkeypatch):
    desktop(monkeypatch, "sway")
    Programs(monkeypatch, {**GSETTINGS, ("gsettings", "set"): ""})
    use_buses(monkeypatch, session=portal(1))
    assert settings.toggle("dark_mode", True) == "Dark mode turned on. It applies to apps that follow it."
    desktop(monkeypatch, "xfce")
    assert settings.available()["dark_mode"] == "Harbor doesn't know how to change dark mode on Xfce."


def test_dark_mode_on_kde_keeps_a_custom_theme(monkeypatch):
    desktop(monkeypatch, "kde")
    progs = Programs(monkeypatch, {("kreadconfig6",): "BreezeLight\n", ("plasma-apply-colorscheme",): ""})
    use_buses(monkeypatch, session=portal(1))
    assert settings.toggle("dark_mode", True) == "Dark mode turned on."
    assert progs.calls[-1] == ["plasma-apply-colorscheme", "BreezeDark"]
    progs.answers[("kreadconfig6",)] = "Catppuccin\n"
    before = len(progs.calls)
    assert "won't replace it" in settings.toggle("dark_mode", True)
    assert not any(c[0] == "plasma-apply-colorscheme" for c in progs.calls[before:])


NOTIFY = "org.freedesktop.Notifications"


def server(name):
    return FakeBus(methods={(NOTIFY, NOTIFY, "GetServerInformation"): (name, "v", "1", "1.2")})


def test_do_not_disturb_dunst(monkeypatch):
    state = {"paused": "false"}

    def set_paused(argv, _):
        state["paused"] = argv[2]
        return ""
    progs = Programs(monkeypatch, {("dunstctl", "set-paused"): set_paused,
                                   ("dunstctl", "is-paused"): lambda *_: state["paused"]})
    use_buses(monkeypatch, session=server("dunst"))
    assert settings.toggle("dnd", True) == "Do Not Disturb turned on."
    assert settings.dnd_state() == (True, "")
    assert settings.toggle("do_not_disturb", False) == "Do Not Disturb turned off."
    assert progs.calls[0] == ["dunstctl", "set-paused", "true"]


def test_do_not_disturb_gnome_uses_show_banners(monkeypatch):
    banners = {"v": "true"}

    def write(argv, _):
        banners["v"] = argv[-1]
        return ""
    Programs(monkeypatch, {("gsettings", "list-keys", "org.gnome.desktop.notifications"): "show-banners\n",
                           ("gsettings", "set"): write,
                           ("gsettings", "get"): lambda *_: banners["v"] + "\n"})
    use_buses(monkeypatch, session=server("GNOME Shell"))
    assert settings.toggle("do_not_disturb", True) == "Do Not Disturb turned on."
    assert banners["v"] == "false"


def test_do_not_disturb_swaync_checks_what_dn_meant(monkeypatch):
    # If -dn did not mean "on", the read-back says so rather than the tool claiming success.
    Programs(monkeypatch, {("swaync-client", "-dn"): "", ("swaync-client", "-D"): "false\n"})
    use_buses(monkeypatch, session=server("Sway Notification Center"))
    assert settings.toggle("do_not_disturb", True) == \
        "(I asked for Do Not Disturb to be turned on, but it still looks off.)"


def test_do_not_disturb_mako_needs_its_mode(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_DIRS", str(tmp_path / "none"))
    modes = []

    def mode(argv, _):
        if "-a" in argv:
            modes.append("do-not-disturb")
        return "\n".join(modes)
    Programs(monkeypatch, {("makoctl", "mode"): mode})
    use_buses(monkeypatch, session=server("mako"))
    assert "[mode=do-not-disturb]" in settings.available()["do_not_disturb"]
    (tmp_path / "mako").mkdir()
    (tmp_path / "mako" / "config").write_text("[mode=do-not-disturb]\ninvisible=1\n")
    assert settings.available()["do_not_disturb"] == ""
    assert settings.toggle("do_not_disturb", True) == "Do Not Disturb turned on."


def test_do_not_disturb_unknown_server_is_named_and_cleaned(monkeypatch):
    Programs(monkeypatch)
    use_buses(monkeypatch, session=server("fancy\x1b[31mnotes"))
    reason = settings.available()["do_not_disturb"]
    assert "fancy" in reason and "\x1b" not in reason
    assert settings.dnd_state()[0] is None
    use_buses(monkeypatch, session=None)
    assert "can't find this desktop's notification server" in settings.available()["do_not_disturb"]


def test_screen_reader_needs_the_schema_and_orca(monkeypatch):
    state = {"v": "false"}

    def write(argv, _):
        state["v"] = argv[-1]
        return ""
    progs = Programs(monkeypatch, {
        ("gsettings", "list-keys", "org.gnome.desktop.a11y.applications"): "screen-reader-enabled\n",
        ("gsettings", "set"): write, ("gsettings", "get"): lambda *_: state["v"] + "\n"})
    assert "Orca" in settings.available()["screen_reader"]
    progs.installed.add("orca")
    assert settings.toggle("voiceover", True) == "The screen reader turned on."
    assert settings.toggle("screen_reader", False) == "The screen reader turned off."


def test_mute_reads_back_and_falls_back(monkeypatch):
    state = {"muted": False}

    def mute(argv, _):
        state["muted"] = argv[-1] == "1"
        return ""
    progs = Programs(monkeypatch, {
        ("wpctl", "set-mute"): mute,
        ("wpctl", "get-volume"): lambda *_: "Volume: 0.50" + (" [MUTED]" if state["muted"] else "")})
    assert settings.toggle("mute", True) == "Mute turned on."
    assert progs.calls[0] == ["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "1"]
    progs.answers[("wpctl", "set-mute")] = levels.proc.Result(1, err="no PipeWire")
    progs.answers[("pactl", "set-sink-mute")] = mute
    progs.answers[("pactl", "get-sink-volume")] = "Volume: front-left: 1 / 50% / -18 dB\n"
    progs.answers[("pactl", "get-sink-mute")] = lambda *_: "Mute: " + ("yes" if state["muted"] else "no")
    progs.answers[("wpctl", "get-volume")] = levels.proc.Result(1)
    assert settings.toggle("mute", False) == "Mute turned off."


def test_unknown_and_hostile_setting_names(monkeypatch):
    Programs(monkeypatch)
    said = settings.toggle("rm -rf /\n\x1b[2J", True)
    assert said.startswith("(error: I can't turn") and "\x1b" not in said and "\n" not in said
    assert set(settings.available()) == {"wifi", "bluetooth", "do_not_disturb", "dark_mode",
                                         "screen_reader", "mute"}
