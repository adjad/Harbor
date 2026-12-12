"""Calendars on Linux: Google, CalDAV servers, and .ics addresses and folders."""
from __future__ import annotations

import threading

AREA = "calendar"
TOOLS = {
    "get_upcoming": (), "get_past_events": (), "find_free_time": (), "plan_meeting": (),
    "add_calendar_event": ("create_calendar_event",), "commit_private_meeting": ("create_calendar_event",),
    "route_to_arrive": (),
    "update_event": ("move_calendar_event",), "cancel_event": ("cancel_calendar_event", "delete_reminder"),
}
_READS = ("get_upcoming", "get_past_events", "find_free_time", "plan_meeting")
_WRITES = ("add_calendar_event", "update_event", "cancel_event", "commit_private_meeting")
READ_ONLY = ("Harbor can read your calendars but not change them. Connect an account it can change, "
             "or reconnect Google and allow calendar changes, in Settings.")


def _writable(provider) -> bool:
    if provider.kind == "google":
        from service.providers.calendar import google
        return google.can_write(provider.label)
    return provider.writes


_known = threading.Lock()
_asked = 0                  # how many times tools() has been asked
_found: tuple[bool, bool] | None = None    # what the newest tools() found: (connected, writable)
_announced: tuple[bool, bool] | None = None    # what stale() last said needs asking about


def tools() -> dict[str, str]:
    global _asked, _found
    from service.providers.calendar import accounts, hub
    with _known:
        _asked += 1
        turn = _asked
        _found = None       # until this answer is in, nothing is known to be writable
    connected = accounts.providers()
    writes = any(_writable(p) for p in connected)
    with _known:
        if _asked == turn:
            _found = (bool(connected), writes)
    none = "" if connected else hub.NONE_CONNECTED
    closed = none or ("" if writes else READ_ONLY)
    return {"route_to_arrive": "", **dict.fromkeys(_READS, none), **dict.fromkeys(_WRITES, closed)}


def can_change() -> bool:
    """Whether a calendar change could work now (executors.ready). From what tools() last
    found, so it waits for no file, keyring or network. tools() is asked again when an
    account is connected here, and after a read that finds otherwise (stale())."""
    found = _found
    return found is not None and found[1] is True


def stale(providers) -> bool:
    """Whether the newest tools() answer no longer fits these accounts, as a read found them
    (a Google sign-in, or calendar changes allowed or taken away). True once for each state:
    when tools() keeps failing, the reads don't keep asking. Reads the keyring for Google,
    so call it off the event loop."""
    global _announced
    now = (bool(providers), any(_writable(p) for p in providers))
    with _known:
        if now in (_found, _announced):
            return False
        _announced = now
        return True


def doctor() -> list[tuple[str, str, str]]:
    from service.providers.calendar import accounts, hub
    connected = accounts.providers()
    if not connected:
        return [("Calendar", "missing", hub.NONE_CONNECTED)]
    rows = []
    for provider in connected:
        error, _kind, read_at = hub.state(provider.key)
        name = {"google": "Google Calendar", "caldav": "Calendar server"}.get(provider.kind, "Calendar file")
        if error:
            rows.append((name, "limited", error))
        elif read_at is None:
            rows.append((name, "limited", "Connected. Harbor hasn't read it yet."))
        else:
            rows.append((name, "ok", "Connected." if _writable(provider) else "Connected. Harbor can only read it."))
    return rows


def _options(provider) -> tuple:
    from service.providers.calendar import accounts, hub
    from service.setup.connections import Option
    hidden = accounts.hidden(provider.key)
    shown = tuple(Option(f"show:{c.id}", c.name, value=c.id not in hidden)
                  for c in hub.known_calendars(provider.key))
    return ((default_option(),) if provider.writes else ()) + _list_option(provider) + shown


def _list_option(provider) -> tuple:
    """"Sync reminders with", for an account that has to-do lists."""
    from service.providers.tasks import sync
    from service.setup.connections import Choice, Option
    lists = [info for info in sync.known_lists(provider.key) if info.writable]
    if not lists:
        return ()
    picked = sync.target()
    return (Option("reminders-list", "Sync reminders with", kind="choice",
                   value=picked[1] if picked and picked[0] == provider.key else "",
                   choices=(Choice("", "Nothing. They stay in Harbor."),
                            *(Choice(info.id, info.name) for info in lists)),
                   detail=sync.status()["error"]),)


def default_option():
    """"New events go to", for the screen of any account that can be written to."""
    from service.providers.calendar import accounts, hub
    from service.setup.connections import Choice, Option
    found = [Choice("", "Automatic")]
    for provider in accounts.providers():
        if _writable(provider):
            found += [Choice(f"{provider.key} {c.id}", f"{c.name} ({provider.label})")
                      for c in hub.known_calendars(provider.key) if c.writable]
    chosen = accounts.default()
    value = " ".join(chosen) if chosen else ""
    if value not in {c.value for c in found}:
        found.append(Choice(value, "A calendar Harbor can't reach now"))
    return Option("new-events", "New events go to", kind="choice", value=value, choices=tuple(found))


async def set_option(key: str, option_id: str, value) -> None:
    import asyncio

    from service.providers.calendar import accounts
    if option_id == "new-events":
        if value:
            await asyncio.to_thread(accounts.set_default, *str(value).split(" ", 1))
        else:
            await asyncio.to_thread(accounts.clear_default)
    elif option_id == "reminders-list":
        from service.providers.tasks import sync
        if value:
            await asyncio.to_thread(sync.choose, key, str(value))
        elif (picked := sync.target()) and picked[0] == key:
            await asyncio.to_thread(sync.stop)
    elif option_id.startswith("show:"):
        await asyncio.to_thread(accounts.set_hidden, key, option_id[5:], value is not True)


def _register_screens() -> None:
    """The account screens, when the build has them (service/setup/connections.py)."""
    try:
        from service.setup import connections as c
    except ImportError:
        return
    from service.providers.calendar import accounts, hub

    def listed(*kinds):
        def rows() -> list:
            found = []
            for provider in accounts.providers():
                if provider.kind not in kinds or not any(a["key"] == provider.key for a in accounts.saved()):
                    continue
                error, kind, read_at = hub.state(provider.key)
                state = ("reconnect" if kind == "caldav_auth_failed" else
                         "locked" if kind == "keyring_locked" else "error" if error
                         else "ok" if read_at else "working")
                found.append(c.Account(provider.key, provider.label, state, error, _options(provider)))
            return found
        return rows

    async def result(work):
        try:
            await work
        except accounts.AccountError as exc:
            return c.Result("retry", str(exc))
        return c.Result("ok")

    c.register(c.Kind(
        "caldav", "Calendar server", "Nextcloud, Fastmail, iCloud and any other CalDAV calendar.", 40, "form",
        accounts=listed("caldav"), many=True, remove=_remove, set_option=set_option,
        start=lambda v, _id: result(accounts.connect_caldav(v.get("server", ""), v["username"], v["password"])),
        fields=(c.Field("server", "Server address", "url", placeholder="https://cloud.example.org", optional=True,
                        help="Leave it empty if your user name is an email address."),
                c.Field("username", "User name or email"),
                c.Field("password", "Password", "password", help="Some services need an app password."))))
    c.register(c.Kind(
        "ics", "Calendar link", "A calendar someone shares at an .ics address. Harbor only reads it.", 42, "form",
        accounts=listed("ics"), many=True, remove=_remove, set_option=set_option,
        start=lambda v, _id: result(accounts.connect_address(v["address"])),
        # Such an address is often all it takes to read the calendar, so it is typed like a password.
        fields=(c.Field("address", "Address", "password"),)))
    c.register(c.Kind(
        "evolution", "This computer's calendars", "What GNOME Calendar or Evolution shows. Harbor only reads them.",
        45, "form", accounts=listed("eds"), remove=_remove, set_option=set_option, action="Turn on",
        start=lambda _v, _id: result(accounts.connect_evolution())))


async def _remove(key: str) -> None:
    from service.providers.calendar import accounts
    await accounts.disconnect(key)


def start(app) -> None:
    from service.assistant.hub import hub as events
    from service.linux import capabilities, executors
    from service.providers.calendar import executor, hub, tools as calendar_tools
    calendar_tools.install()
    for kind in executor.KINDS:
        executors.register(kind, executor.handle, calls_begin=True, can_run=can_change)
    events.listen("sync_assistant_sources_now", lambda event: hub.refresh_soon()
                  if "calendar" in (event.get("sources") or ["calendar"]) else None)
    _register_screens()
    capabilities.background(hub.run(), "calendars")
    try:
        from service.linux import signals
    except ImportError:
        return                      # the loop's own clock catches a wake within 90 seconds
    signals.on_resume(hub.refresh_soon)


def routers() -> list:
    from service.providers.calendar.api import router
    return [router]


async def forget() -> list[str]:
    """Reset Harbor: the passwords and .ics addresses in the keyring, outside Harbor's folder."""
    from service.providers.calendar import accounts
    return await accounts.forget_secrets()
