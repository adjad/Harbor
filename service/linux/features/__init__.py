"""One file per area, found by name: service/linux/features/<area>.py. Adding the file
is all it takes; there is no list to edit (service/linux/capabilities.py reads them).

    AREA = "calendar"                          # the file's name

    def tools() -> dict[str, str]:             # tool -> "" (works now) or one whole sentence
    def doctor() -> list[tuple[str, str, str]]:    # (name, "ok"|"limited"|"missing", sentence)
    def start(app) -> None:                    # optional: once, on the service's event loop
    def routers() -> list:                     # optional: FastAPI routers
    def forget() -> list[str]:                 # optional: Reset Harbor (may block or be async)

tools() and doctor() answer from what is already known: no network, no D-Bus call, no
waiting. When an answer changes, call capabilities.changed(AREA). The module is imported
before the service starts, so import heavy or optional packages inside functions.
A file whose name starts with "_" is a helper, not an area.

forget() removes what the area keeps outside Harbor's own folder, such as a saved sign-in in
the keyring. It returns one sentence for each thing it could not remove. An area with nothing
to offer the model can still have one: its tools() returns {}.
"""
