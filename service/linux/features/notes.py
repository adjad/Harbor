"""Notes on Linux: tools, doctor rows, background upkeep and the HTTP router."""
from __future__ import annotations

import asyncio
import os
import time

from service import hostplatform

AREA = "notes"
TOOLS = {"create_note": (), "append_note": (), "delete_note": (), "search_notes": ()}

POLL_SECONDS = 60.0
READ_AT_LEAST_EVERY = 24 * 3600.0
_CACHE_SECONDS = 5.0

DESCRIPTIONS = {
    "create_note": (
        "Create a NEW note in the user's notes folder: 'take a note', 'jot this down', 'save this to "
        "my notes', a list. Still a note when it mentions a day or time (not add_reminder), and "
        "not remember or write_file. `checklist=true` formats one item per line."),
    "append_note": (
        "Add lines to the END of an EXISTING note, found by part of its title. Use "
        "this for 'add milk to my shopping list'. If several notes match the title, "
        "it asks which one rather than guessing."),
    "delete_note": "Delete one note, by exact title. It is moved to the Trash.",
    "search_notes": (
        "Get the RAW, verbatim content of the user's notes, which are Markdown files in their notes "
        "folder, not a summary. Use when the user asks about something they wrote down or saved: "
        "a list, an idea, a code/password they jotted, project notes, etc. Pass `query` to search "
        "titles/folders/body for a keyword. Pass `period` for a date RANGE ('this month', 'last "
        "week') or `day` for one specific day ('today', 'yesterday', 'YYYY-MM-DD') when the user "
        "NAMED a time. Omit both for a question with no time in it to get the most recently "
        "modified notes. A search needs EVERY significant word of `query` to appear in the note (any "
        "order); a miss means no matching note, and the result says whether the folder was re-read "
        "just now or only a snapshot of known age was searched, so report it truthfully and never "
        "swap in unrelated notes. Covers roughly the 500 most recent notes."),
}

# The terse-schema versions of the two whose Mac text names an app (short_descriptions.py).
_SHORT = {
    "create_note": "Create a NEW note in the notes folder; not write_file.",
    "search_notes": "Raw verbatim text of the user's notes, the 500 newest (not a summary); keyword or date.",
}

_cached: tuple[float, dict[str, str]] | None = None


def apply_descriptions() -> None:
    """Show the model Linux wording."""
    if not hostplatform.IS_LINUX:
        return
    from service.tools.registry import REGISTRY
    for name, text in DESCRIPTIONS.items():
        tool = REGISTRY.get(name)
        if tool is not None:
            tool.description = text
    from service.tools.short_descriptions import SHORT
    SHORT.update(_SHORT)


def invalidate() -> None:
    global _cached
    _cached = None


def tools() -> dict[str, str]:
    global _cached
    now = time.monotonic()
    if _cached and now - _cached[0] < _CACHE_SECONDS:
        return dict(_cached[1])
    try:
        from service.providers.notes import folder
        state, _kind, sentence = folder.quick_state()
    except Exception:  # noqa: BLE001 - never raises
        state, sentence = "unavailable", "Harbor can't check your notes folder right now."
    result = {name: ("" if state == "ok" else sentence) for name in TOOLS}
    _cached = (now, result)
    return dict(result)


def doctor() -> list[tuple[str, str, str]]:
    from service.providers.notes import folder
    rows: list[tuple[str, str, str]] = []
    try:
        state, _kind, sentence = folder.quick_state()
    except Exception:  # noqa: BLE001
        state, sentence = "unavailable", "Harbor can't check your notes folder right now."
    if state == "ok":
        n = len(folder.roots())
        rows.append(("notes folder", "ok", f"{n} notes folder{'s' if n != 1 else ''} chosen and readable."))
    else:
        rows.append(("notes folder", "missing", sentence))
    from service.providers.notes import trash
    home = trash._home_trash()
    probe = home if os.path.isdir(home) else os.path.dirname(home)
    while probe and not os.path.isdir(probe):
        probe = os.path.dirname(probe)
    if probe and os.access(probe, os.W_OK):
        rows.append(("notes trash", "ok", "Deleted notes go to your Trash."))
    else:
        rows.append(("notes trash", "limited",
                     "Harbor can't write to your Trash folder, so it won't delete notes."))
    return rows


async def _keep_current() -> None:
    from service.linux import capabilities
    from service.providers.notes import folder
    from service.tools import notes_tools
    last_read = 0.0
    signature = None
    known = tools()
    while True:
        try:
            # A folder that went away, or came back: the tools follow it.
            if (now_known := await asyncio.to_thread(tools)) != known:
                known = now_known
                await asyncio.to_thread(capabilities.changed, "notes")
            if time.time() - last_read >= READ_AT_LEAST_EVERY or last_read == 0.0:
                await asyncio.to_thread(folder.read_and_publish)
                last_read = time.time()
                signature = await asyncio.to_thread(folder.signature)
            else:
                now = await asyncio.to_thread(folder.signature)
                if now != signature:
                    signature = now
                    notes_tools.mark_notes_changed()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - keep polling
            pass
        await asyncio.sleep(POLL_SECONDS)


def _register_screen() -> None:
    """The row on the accounts page, when the build has one (service/setup/connections.py)."""
    try:
        from service.setup import connections as c
    except ImportError:
        return
    from service.providers.notes import api, folder

    def listed() -> list:
        return [c.Account(root, os.path.basename(root) or root, "ok" if folder.readable(root) else "error",
                          root if folder.readable(root) else folder.UNREADABLE_SENTENCE)
                for root in folder.load_settings()["roots"]]

    async def choose(values: dict, _account: str | None):
        try:
            await asyncio.to_thread(folder.add_root, values["path"])
        except folder.NotesFolderError as exc:
            return c.Result("retry", str(exc))
        await api.changed()
        return c.Result("ok")

    async def forget(root: str) -> None:
        """Harbor stops reading the folder. The notes in it stay where they are."""
        await asyncio.to_thread(folder.remove_root, root)
        await api.changed()

    c.register(c.Kind(
        "notes", "Notes", "A folder of Markdown files, such as an Obsidian vault.", 60, "folder",
        accounts=listed, start=choose, remove=forget, many=True, action="Choose folder",
        fields=(c.Field("path", "Folder", "path"),)))


def start(app) -> None:
    """First report at startup (so Day never waits on a source that stays silent),
    then a light directory poll every minute and a full read at least daily."""
    from service.linux import capabilities
    apply_descriptions()
    _register_screen()
    capabilities.background(_keep_current(), "notes")


def routers() -> list:
    from service.providers.notes.api import router
    return [router]
