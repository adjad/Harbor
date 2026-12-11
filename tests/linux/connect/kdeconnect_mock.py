"""A python-dbusmock template that answers like KDE Connect with one paired phone.

Written from KDE Connect's published D-Bus interface; no code of it is used. One text per
conversation is announced, the rest only when asked for, as the real daemon does.
"""
import time

import dbus

BUS_NAME = "org.kde.kdeconnect"
MAIN_OBJ = "/modules/kdeconnect"
MAIN_IFACE = "org.kde.kdeconnect.daemon"
SYSTEM_BUS = False

DEVICE = "a1b2c3d4e5f6"
BASE = f"{MAIN_OBJ}/devices/{DEVICE}"
DEV_IFACE = "org.kde.kdeconnect.device"
CONV = "org.kde.kdeconnect.device.conversations"
SMS = "org.kde.kdeconnect.device.sms"
SIG = "isa(s)xiixixa(xsss)"


def message(body, number, ago, kind, thread, uid):
    return dbus.Struct((
        dbus.Int32(1), body, dbus.Array([dbus.Struct((number,), signature="s")], signature="(s)"),
        dbus.Int64(int((time.time() - ago) * 1000)), dbus.Int32(kind), dbus.Int32(kind == 2),
        dbus.Int64(thread), dbus.Int32(uid), dbus.Int64(-1), dbus.Array([], signature="(xsss)")), signature=SIG)


def load(mock, parameters):
    near = "True" if parameters.get("reachable", True) else "not args[0]"
    mock.AddMethod(MAIN_IFACE, "devices", "bb", "as", f"ret = ['{DEVICE}'] if {near} else []")
    mock.AddObject(BASE, DEV_IFACE, {"name": "Test phone"}, [
        ("hasPlugin", "s", "b", "ret = True"), ("isPluginEnabled", "s", "b", "ret = True")])
    import dbusmock
    device = dbusmock.get_object(BASE)
    device.texts = {7: [message("Lunch at noon?", "+12025550123", 60, 1, 7, 2),
                        message("Are you free?", "+12025550123", 3600, 1, 7, 1)]}
    device.make = message
    device.echo = parameters.get("echo", True)
    device.AddMethod(CONV, "activeConversations", "", "av", "ret = [rows[0] for rows in self.texts.values()]")
    device.AddMethod(CONV, "requestConversation", "xii", "", (
        f"for row in self.texts[int(args[0])][int(args[1]):int(args[2])]:\n"
        f"    self.EmitSignal('{CONV}', 'conversationUpdated', 'v', [row])"))
    mock.AddObject(BASE + "/sms", SMS, {}, [
        ("requestAllConversations", "", "", ""),
        ("requestConversation", "xxx", "", (
            f"phone = objects['{BASE}']\n"
            f"phone.EmitSignal('{CONV}', 'conversationLoaded', 'xt', "
            "[args[0], dbus.UInt64(len(phone.texts[int(args[0])]))])")),
        ("sendSms", "avsavx", "", (
            f"phone = objects['{BASE}']\n"
            "to = args[0][0]\n"
            "to = str(to[0]) if isinstance(to, tuple) else ''\n"          # a plain string arrives empty
            "row = phone.make(str(args[1]), to, 0, 2, 7, 50)\n"
            "phone.texts[7].insert(0, row)\n"
            "if phone.echo:\n"
            f"    phone.EmitSignal('{CONV}', 'conversationUpdated', 'v', [row])")),
    ])
