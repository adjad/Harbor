"""One file per area, found by name: service/linux/features/<area>.py. Adding the file
is all it takes (service/linux/capabilities.py reads them). capabilities.OWNERS gives each
tool its one area, and a file that declares another area's tool is refused that tool. A new
tool, or one that changes hands, is a line there.

    AREA = "calendar"                          # the file's name
    TOOLS = {                                  # every tool the area owns -> executor kinds it needs
        "get_upcoming": (),
        "add_calendar_event": ("create_calendar_event",),
    }

    def tools() -> dict[str, str]:             # tool -> "" (works now) or one whole sentence
    def doctor() -> list[tuple[str, str, str]]:    # (name, "ok"|"limited"|"missing", sentence)
    def start(app) -> None:                    # optional: once, on the service's event loop
    def routers() -> list:                     # optional: FastAPI routers
    def forget() -> list[str]:                 # optional: Reset Harbor (may block or be async)

TOOLS is written out as plain text (no names, calls or * in it): it is read without running
the file, so the tools of a file that breaks can still be hidden. Include the Linux-only tools
the area registers; an area with none writes TOOLS = {}. tools() may only answer for names in
TOOLS; one it leaves out is not offered. A tool is offered once every kind it needs has an
executor ("send_email|send_message": either). capabilities.NEEDS adds the kinds of the
built-in tools, so leaving one out here changes nothing.

Anything a file raises, SystemExit too, hides its tools and is shown by `harbor doctor`; the
service goes on. routers() returns plain APIRouters with HTTP routes, no WebSockets.
Routes come only from routers(): the service's routes are closed before start(app) runs, so a
file that adds one there fails to start. GET never changes anything, not even a setting; what
does is a POST, PUT, PATCH or DELETE, and is listed with the reason it is safe in
LINUX_ONLY_CHANGES (tests/test_linux_hidden_routes.py). A route whose path the service or an
earlier area already has, under any method, is refused.

tools() and doctor() answer from what is already known: no network, no D-Bus call, no
waiting (a slow one is logged). When an answer changes, call capabilities.changed(AREA). The module is imported
before the service starts, so import heavy or optional packages inside functions.
A file whose name starts with "_" is a helper, not an area.

forget() removes what the area keeps outside Harbor's own folder, such as a saved sign-in in
the keyring. It returns one sentence for each thing it could not remove. An area with nothing
to offer the model can still have one: its tools() returns {}.
"""
