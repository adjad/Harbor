"""Reads the calendars of this computer's calendar service (Evolution Data Server), which
GNOME Calendar and Evolution use. Run by evolution.py with the system's own Python, because
the library comes with the desktop and not with Harbor. It imports nothing of Harbor's.

One request as JSON on standard input, one answer as JSON on standard output:
  {"do": "calendars"}                    -> {"ok": true, "calendars": [{"id", "name", "me"}]}
  {"do": "read", "start": ts, "end": ts} -> the same, each with "events": [iCalendar text] or "failed": true
  anything that goes wrong               -> {"ok": false, "why": "missing" | "failed"}
It only reads, and it never prints what an error says, which may quote an event.
"""
import json
import sys
import time

CONNECT_SECONDS = 15


def answer(body):
    json.dump(body, sys.stdout)
    sys.stdout.flush()


def listed(result):
    """The list in an answer that PyGObject gives as (worked, list) or as the list alone."""
    if isinstance(result, tuple):
        result = next((part for part in result if isinstance(part, (list, tuple))), [])
    return list(result or [])


def moment(ts):
    return '(make-time "%s")' % time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(ts))


def calendars(EDataServer):
    """The enabled calendars the person has ticked in their calendar app."""
    registry = EDataServer.SourceRegistry.new_sync(None)
    for source in registry.list_sources(EDataServer.SOURCE_EXTENSION_CALENDAR):
        if source.get_enabled() and source.get_extension(EDataServer.SOURCE_EXTENSION_CALENDAR).get_selected():
            parent = source.get_parent()
            owner = registry.ref_source(parent) if parent else None
            yield source, (owner.get_display_name() if owner else "")


def read(ECal, source, start, end):
    client = ECal.Client.connect_sync(source, ECal.ClientSourceType.EVENTS, CONNECT_SECONDS, None)
    if isinstance(client, tuple):
        client = client[-1]
    try:
        me = client.get_backend_property_sync("cal-email-address", None)
        me = next((part for part in me if isinstance(part, str)), "") if isinstance(me, tuple) else me or ""
    except Exception:
        me = ""
    query = "(occur-in-time-range? %s %s)" % (moment(start), moment(end))
    return me, [part.as_ical_string() for part in listed(client.get_object_list_sync(query, None))]


def main():
    request = json.load(sys.stdin)
    try:
        import gi
        gi.require_version("EDataServer", "1.2")
        gi.require_version("ECal", "2.0")
        from gi.repository import ECal, EDataServer
    except (ImportError, ValueError):
        return answer({"ok": False, "why": "missing"})
    try:
        out = []
        for source, owner in calendars(EDataServer):
            entry = {"id": source.get_uid(), "name": source.get_display_name() or "", "owner": owner, "me": ""}
            if request.get("do") == "read":
                try:
                    entry["me"], entry["events"] = read(ECal, source, float(request["start"]), float(request["end"]))
                except Exception:
                    entry["failed"] = True
            out.append(entry)
        answer({"ok": True, "calendars": out})
    except Exception:
        answer({"ok": False, "why": "failed"})


if __name__ == "__main__":
    main()
