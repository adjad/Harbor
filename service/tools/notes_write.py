"""Writing to Notes.app — the other half of `search_notes`.

Harbor could read the user's notes and not write one. "Take a note", "add that to
my packing list" and "jot this down" are T1 daily-driver requests in the
Capability Atlas, and every one of them had to go through `write_file` (a text
file on disk, which is NOT where the user keeps notes and does not sync) or be
declined outright.

Unlike `search_notes`, which reads a cache the Swift app syncs once a day, these
drive Notes.app live over AppleScript. After each write the cache is marked as
missing that change (notes_tools.mark_notes_changed), so the next search asks
the app for a fresh read first instead of answering from the older snapshot.

TCC: Notes automation access is already granted (NotesReader.swift uses it), so
these need no new permission prompt.
"""
from __future__ import annotations

import json
import re
import subprocess
import time

from service import hostplatform
from service.tools.registry import not_done, register

_TIMEOUT = 25
_VERIFY_TRIES = 4
_VERIFY_WAIT_S = 0.6


def _osa(script: str) -> subprocess.CompletedProcess:
    return subprocess.run(["osascript", "-e", script],
                          capture_output=True, text=True, timeout=_TIMEOUT)


_TRASH_NAMES_FILE = ("/System/Library/PrivateFrameworks/NotesShared.framework/Versions/A/Resources/"
                     "Localizable.loctable")
_trash_names: tuple[str, ...] | None = None


def trash_names() -> tuple[str, ...]:
    """Every name Notes gives its Recently Deleted folder, one per language, read from Notes'
    own translations: AppleScript shows the folder under the Mac's language ("Zuletzt
    gelöscht") and has no other way to tell it. English alone when they can't be read."""
    global _trash_names
    if _trash_names is None:
        names = {"Recently Deleted"}
        try:
            import plistlib
            with open(_TRASH_NAMES_FILE, "rb") as handle:
                table = plistlib.load(handle)
            for strings in table.values():
                name = strings.get("Recently Deleted") if isinstance(strings, dict) else None
                if isinstance(name, str) and 0 < len(name) <= 80 and "\n" not in name:
                    names.add(name)
        except Exception:  # noqa: BLE001 — another macOS layout: the English name still works
            pass
        _trash_names = tuple(sorted(names))
    return _trash_names


def _trash_list() -> str:
    """The names as an AppleScript list, for `{…} does not contain (name of f)`."""
    return "{" + ", ".join(f'"{_esc(name)}"' for name in trash_names()) + "}"


def _esc(s: str) -> str:
    """Escape for embedding in an AppleScript string literal."""
    return s.replace("\\", "\\\\").replace('"', '\\"')


def _html(text: str) -> str:
    """Notes bodies are HTML. Newlines must become <br> or the whole note
    collapses onto one line — which looks like data loss to the user even
    though every character is technically still there."""
    out = (text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))
    return out.replace("\n", "<br>")


_BULLET = re.compile(r"^\s*[-*•]\s+(\S.*)$")
_NUMBERED = re.compile(r"^\s*\d+[.)]\s+(\S.*)$")


def _item_text(line: str) -> str:
    """One list line without its "- " / "* " / "• " / "1. " marker."""
    m = _BULLET.match(line) or _NUMBERED.match(line)
    return (m.group(1) if m else line).strip()


def _body_html(text: str, plain_div: bool = False) -> str:
    """A note body: "- " / "* " / "• " lines become <ul> items and "1. " lines
    <ol> items, with the marker dropped. Left as text, Notes showed it beside
    its own bullet ("• - Demo point 1"). Other lines keep the <br> rule above.
    `plain_div` puts each run of plain lines in its own <div> (for appending to
    a note's end, where the lists already are blocks and need no wrapper)."""
    def wrap(html: str) -> str:
        return f"<div>{html}</div>" if plain_div else html

    parts: list[str] = []
    plain: list[str] = []
    items: list[str] = []
    kind = ""

    def close_list():
        nonlocal kind
        if kind:
            parts.append(f"<{kind}>" + "".join(f"<li>{i}</li>" for i in items) + f"</{kind}>")
            items.clear()
            kind = ""

    for line in text.split("\n"):
        m_b, m_n = _BULLET.match(line), _NUMBERED.match(line)
        this = "ul" if m_b else "ol" if m_n else ""
        if not this:
            close_list()
            plain.append(line)
            continue
        if plain:
            parts.append(wrap(_html("\n".join(plain))))
            plain.clear()
        if kind != this:
            close_list()
            kind = this
        items.append(_html((m_b or m_n).group(1).strip()))
    close_list()
    if plain:
        parts.append(wrap(_html("\n".join(plain))))
    return "".join(parts)


_BULLET_ASK = re.compile(r"\b(?:bullets?|bullet\s+points?|list\s+items?|checklist\s+items?)\b", re.I)


def _asked_for_bullet() -> bool:
    """The person's own message this turn asked for a bullet or list item."""
    from service.tools.self_send import turn_text
    return bool(_BULLET_ASK.search(turn_text()))


_LIST_ASK = re.compile(r"\b(?:bullets?|bullet\s+points?|(?:check)?list|list\s+items?)\b", re.I)
_LIST_JOIN = re.compile(r"\s*[,;]\s*(and\s+)?", re.I)
_LIST_AND = re.compile(r"\s+and\s+", re.I)


def _split_one_list_line(body: str) -> str:
    """"Alpha, Beta, Gamma" as one "- " line each, when the person's own
    message this turn asked for bullets or a list and the body is that single
    run ("…with three bullet points: Alpha, Beta, Gamma" was written as ONE
    bullet, 2026-11-13 real-model run). Anything else is returned unchanged:
    several lines, a sentence, or a turn that asked for no list."""
    from service.tools.self_send import turn_text
    lines = [line for line in (body or "").split("\n") if line.strip()]
    if len(lines) != 1 or not _LIST_ASK.search(turn_text()):
        return body
    parts = _LIST_JOIN.split(_item_text(lines[0]).rstrip("."))
    pieces, oxford = parts[0::2], parts[1::2]
    # "mac and cheese, bread, salt and pepper": with commas, only the last
    # item's "and" joins two items (none after ", and"); an earlier one is part
    # of its item. With no comma at all, every "and" joins.
    if not oxford or not oxford[-1]:
        pieces[-1:] = _LIST_AND.split(pieces[-1])
    items = [i.strip() for i in pieces if i.strip()]
    if len(items) < 2 or any(len(i.split()) > 5 for i in items):
        return body
    return "\n".join(f"- {i}" for i in items)


def _changed() -> None:
    """A write reached Notes (or may have): the next search re-reads Notes."""
    try:
        from service.tools import notes_tools
        notes_tools.mark_notes_changed()
    except Exception:  # noqa: BLE001 — the write itself already happened
        pass


def _err(p: subprocess.CompletedProcess) -> str | None:
    if p.returncode == 0:
        return None
    msg = (p.stderr or "").strip()
    if "-1743" in msg or "not allowed" in msg.lower():
        return ("(Notes automation isn't permitted yet. Grant it in System "
                "Settings > Privacy & Security > Automation > Harbor > Notes.)")
    return f"(error talking to Notes: {msg or 'unknown error'})"


@register(
    "create_note",
    "Create a NEW note in the user's Notes.app: 'take a note', 'jot this down', 'save this to "
    "my notes', a list. Still a note when it mentions a day or time (not add_reminder), and "
    "not remember or write_file. `checklist=true` formats one item per line.",
    {
        "type": "object",
        "properties": {
            "title": {"type": "string", "description": "The note's title — its first line."},
            "body": {"type": "string", "description": "The note's contents. Newlines are preserved."},
            "folder": {"type": "string", "description": "Optional Notes folder name. Defaults to the default folder."},
            "checklist": {"type": "boolean", "description": "Render body lines as a checklist."},
        },
        "required": ["title"],
    },
    category="notes_write",
    aliases=["take a note about this", "jot this down for me",
             "start a note for the packing list", "make a note that the wifi password is hunter2",
             "write this down somewhere I'll find it",
             "create a shopping list note"],
)
def create_note(title: str, body: str = "", folder: str = "",
                checklist: bool = False) -> str:
    title = (title or "").strip()
    if not title:
        return not_done("(error: create_note needs a `title`.)",
                        question="What should the note be called?")

    body = _split_one_list_line(body)
    if hostplatform.IS_LINUX:
        return _linux_create(title, body, folder, checklist)
    if checklist and body.strip():
        items = "".join(f"<li>{_html(_item_text(ln))}</li>"
                        for ln in body.splitlines() if ln.strip())
        body_html = f"<ul>{items}</ul>"
    else:
        body_html = _body_html(body)
    full = f"<div><b>{_html(title)}</b></div>{body_html}"

    if folder.strip():
        script = (f'tell application "Notes"\n'
                  f'  if not (exists folder "{_esc(folder.strip())}") then\n'
                  f'    return "NOFOLDER"\n'
                  f'  end if\n'
                  f'  make new note at folder "{_esc(folder.strip())}" '
                  f'with properties {{body:"{_esc(full)}"}}\n'
                  f'  return "OK"\n'
                  f'end tell')
    else:
        script = (f'tell application "Notes"\n'
                  f'  make new note with properties {{body:"{_esc(full)}"}}\n'
                  f'  return "OK"\n'
                  f'end tell')

    p = _osa(script)
    if p.stdout.strip() != "NOFOLDER":
        _changed()
    if (e := _err(p)) is not None:
        return e
    if p.stdout.strip() == "NOFOLDER":
        # The script returned before its `make new note`.
        return not_done(f"(There's no Notes folder called {folder!r}. "
                        f"Leave `folder` out to use the default folder.)",
                        question=f"There's no Notes folder called “{folder}”, so I didn't create the note. "
                                 "Should I use the default folder?")
    kind = "checklist" if checklist else "note"
    return f"Created the {kind} \"{title}\" in Notes."


@register(
    "append_note",
    "Add lines to the END of an EXISTING note, found by part of its title. Use "
    "this for 'add milk to my shopping list'. If several notes match the title, "
    "it asks which one rather than guessing.",
    {
        "type": "object",
        "properties": {
            "title": {"type": "string", "description": "Part of the existing note's title, e.g. 'shopping'."},
            "text": {"type": "string", "description": "The line(s) to add at the end."},
            "bullet": {"type": "boolean", "description": "true when the user asked for a bullet or list item."},
        },
        "required": ["title", "text"],
    },
    category="notes_write",
    aliases=["add milk to my shopping list", "put that on my packing list",
             "add a line to the meeting note", "tack this onto my ideas note"],
)
def append_note(title: str, text: str, bullet: bool = False) -> str:
    title = (title or "").strip()
    text = (text or "").strip()
    # A bullet is a real list item. "Add one more bullet to that note" sent
    # "<div>Demo point 4</div>", a plain line, and Harbor called it a bullet
    # (2026-11-13 real-model run). When the note ends in a list, the new lines
    # join that list; when a bullet was asked for, they start one; otherwise
    # they stay the plain lines they were.
    lines = [line for line in text.split("\n") if line.strip()]
    items = "".join(f"<li>{_html(_item_text(line))}</li>" for line in lines)
    if (bullet is True or _asked_for_bullet()) and not any(
            _BULLET.match(line) or _NUMBERED.match(line) for line in lines):
        text = "\n".join(f"- {line.strip()}" for line in lines)
    if not title:
        return not_done("(error: append_note needs the `title` of the note to add to.)",
                        question="Which note should I add that to?")
    if not text:
        return not_done("(error: append_note needs `text` to add.)",
                        question="What should I add to the note?")
    if hostplatform.IS_LINUX:
        return _linux_append(title, text)

    # Matching happens INSIDE AppleScript rather than by listing every note and
    # filtering here: the note bodies are the user's personal content and there
    # is no reason to pull all of them into this process to find one title.
    # A note in Recently Deleted is never a target (as in _find_notes).
    script = (
        f'tell application "Notes"\n'
        f'  set found to (every note whose name contains "{_esc(title)}")\n'
        f'  set hits to {{}}\n'
        f'  repeat with n in found\n'
        f'    if {_trash_list()} does not contain (name of container of n) then set end of hits to contents of n\n'
        f'  end repeat\n'
        f'  if (count of hits) is 0 then return "NONE"\n'
        # One note titled exactly this wins over longer titles that contain
        # it: otherwise "Groceries" beside "Groceries 2025" could never be
        # picked, since its own exact title matched both again.
        f'  if (count of hits) > 1 then\n'
        f'    set exact to {{}}\n'
        f'    repeat with n in hits\n'
        f'      if (name of n) is "{_esc(title)}" then set end of exact to contents of n\n'
        f'    end repeat\n'
        f'    if (count of exact) is 1 then set hits to exact\n'
        f'  end if\n'
        f'  if (count of hits) > 1 then\n'
        f'    set out to ""\n'
        f'    repeat with n in hits\n'
        f'      set out to out & (name of n) & "\\n"\n'
        f'    end repeat\n'
        f'    return "MANY:" & out\n'
        f'  end if\n'
        f'  set target to item 1 of hits\n'
        f'  set b to body of target\n'
        f'  set e to b\n'
        f'  repeat while (length of e) > 1 and (e ends with linefeed or e ends with return or e ends with " ")\n'
        f'    set e to text 1 thru -2 of e\n'
        f'  end repeat\n'
        f'  set closer to ""\n'
        f'  repeat with c in {{"</ul></div>", "</ol></div>", "</ul>", "</ol>"}}\n'
        f'    if closer is "" and e ends with (c as text) then set closer to (c as text)\n'
        f'  end repeat\n'
        f'  if closer is not "" and (length of e) > (length of closer) then\n'
        f'    set body of target to (text 1 thru -((length of closer) + 1) of e) & "{_esc(items)}" & closer\n'
        f'  else\n'
        f'    set body of target to b & "{_esc(_body_html(text, plain_div=True))}"\n'
        f'  end if\n'
        f'  return "OK:" & (name of target)\n'
        f'end tell')

    p = _osa(script)
    out = p.stdout.strip()
    if out != "NONE" and not out.startswith("MANY:"):
        _changed()
    if (e := _err(p)) is not None:
        return e
    # NONE and MANY: the script returned before its `set body`.
    if out == "NONE":
        return not_done(f"No note has {title!r} in its title. Use create_note to start one.",
                        question=f"I couldn't find a note called “{title}”, so nothing was added. "
                                 "Should I start a new one?")
    if out.startswith("MANY:"):
        names = [n for n in out[5:].splitlines() if n.strip()]
        listed = "\n".join(f"  - {n}" for n in names[:8])
        return not_done(f"Several notes match {title!r} — which one?\n{listed}",
                        question=f"Several notes match “{title}”, so nothing was added. Which one?\n{listed}")
    name = out[3:] if out.startswith("OK:") else title
    return f"Added it to \"{name}\"."




def delete_note_reason(title: str, folder: str = "") -> str:
    """The confirmation card's line for delete_note (policy.decide and the
    card's folder lookup both use it, so they cannot word it differently)."""
    title = " ".join(str(title or "").split())[:120]
    folder = " ".join(str(folder or "").split())[:80]
    where = f"from the “{folder}” folder" if folder else "from Notes"
    if hostplatform.IS_LINUX:
        where = f"from the “{folder}” folder" if folder else "from your notes folder"
        return (f"deletes the note “{title}” {where}. It goes to the Trash, "
                "where you can restore it — always confirmed")
    return (f"deletes the note “{title}” {where}. Notes keeps it in Recently "
            "Deleted for 30 days — always confirmed")


def _find_notes(title: str, folder: str):
    """Notes whose title is exactly `title` (case-insensitive), outside
    Recently Deleted: a list of (note id, folder id, folder name, title), or
    "NOFOLDER", or an error string."""
    if hostplatform.IS_LINUX:
        return _linux_find(title, folder)
    row = ('    set out to out & (id of n) & tab & (id of f) & tab & (name of f) '
           '& tab & (name of n) & linefeed\n')
    if folder:
        # Every folder of that name, not `folder "<name>"`: each account has
        # its own "Notes" folder, and that form gives only the first one, so a
        # note in another account's folder of the same name was never found.
        script = (f'tell application "Notes"\n'
                  f'  set fs to (every folder whose name is "{_esc(folder)}")\n'
                  f'  if (count of fs) is 0 then return "NOFOLDER"\n'
                  f'  set out to ""\n'
                  f'  repeat with i from 1 to (count of fs)\n'
                  f'  set f to item i of fs\n'
                  f'  if {_trash_list()} does not contain (name of f) then\n'
                  f'  repeat with n in (every note of f whose name is "{_esc(title)}")\n'
                  f'{row}'
                  f'  end repeat\n'
                  f'  end if\n'
                  f'  end repeat\n'
                  f'  return "HITS:" & out\n'
                  f'end tell')
    else:
        script = (f'tell application "Notes"\n'
                  f'  set out to ""\n'
                  f'  repeat with n in (every note whose name is "{_esc(title)}")\n'
                  f'    set f to container of n\n'
                  f'    if {_trash_list()} does not contain (name of f) then\n'
                  f'  {row}'
                  f'    end if\n'
                  f'  end repeat\n'
                  f'  return "HITS:" & out\n'
                  f'end tell')
    p = _osa(script)
    if (e := _err(p)) is not None:
        return e
    out = p.stdout.strip("\n")
    if out.strip() == "NOFOLDER":
        return "NOFOLDER"
    if not out.startswith("HITS:"):
        return f"(error talking to Notes: unexpected reply {out[:80]!r})"
    hits = []
    for line in out[5:].splitlines():
        parts = line.split("\t")
        # Exact title only: never a note that merely contains the words.
        if len(parts) == 4 and parts[3].strip().casefold() == title.casefold():
            hits.append(tuple(parts))
    return hits


_SAID_NOTE = re.compile(
    r"\b(?:delete|remove|erase|trash|bin|get\s+rid\s+of)\s+(?:the|my|that|this)\s+"
    r"(?:note\s+(?:called|titled|named)\s+)?[\"“']?(.+?)[\"”']?(?:\s+note)?\s*[.!?]*$", re.I)


def _title_as_said(title: str, folder: str) -> str:
    """The title in the person's own words when the model shortened it. With
    "Harbor test note" and "Harbor test note 2" both in Notes, "Delete the Harbor
    test note 2 note" reached the card as "Harbor test note" and the wrong note
    was offered (2026-11-13, real Mac). Used only when what they typed
    contains the model's title and is itself a note's exact title."""
    from service.tools.self_send import turn_text
    said = _SAID_NOTE.search(" ".join(turn_text().split()))
    if not said:
        return title
    typed = said.group(1).strip()
    if typed.casefold() == title.casefold() or title.casefold() not in typed.casefold():
        return title
    hits = _find_notes(typed, folder)
    return typed if isinstance(hits, list) and hits else title


def delete_note_card(args: dict) -> tuple[dict, str] | None:
    """For the confirmation card: the call bound to the one note's folder and
    a reason naming it, or None when there is not exactly one match (the tool
    then refuses after the card without deleting anything). Read-only."""
    title = str(args.get("title") or "").strip()
    folder = str(args.get("folder") or "").strip()
    if not title:
        return None
    title = _title_as_said(title, folder)
    hits = _find_notes(title, folder)
    if not isinstance(hits, list) or len(hits) != 1:
        return None
    return {**args, "title": title, "folder": hits[0][2]}, delete_note_reason(hits[0][3], hits[0][2])


@register(
    "delete_note",
    "Delete one note, by exact title.",
    {
        "type": "object",
        "properties": {
            "title": {"type": "string", "description": "The note's exact title."},
            "folder": {"type": "string", "description": "Optional folder to look in."},
        },
        "required": ["title"],
    },
    category="notes_write",
    aliases=["delete my packing list note", "remove the note called groceries",
             "get rid of the old meeting note", "trash my ideas note"],
)
def delete_note(title: str, folder: str = "") -> str:
    title = " ".join((title or "").split())
    folder = (folder or "").strip()
    if not title:
        return not_done("(error: delete_note needs the exact `title` of the note.)",
                        question="Which note should I delete?")

    title = _title_as_said(title, folder)
    hits = _find_notes(title, folder)
    if hits == "NOFOLDER":
        return not_done(f"(There's no Notes folder called {folder!r}. Nothing was deleted.)",
                        question=f"There's no Notes folder called “{folder}”, so I didn't delete anything. "
                                 "Which folder is the note in?")
    if isinstance(hits, str):
        # Only the lookup ran: nothing was deleted.
        return not_done(hits)
    where = f" in the “{folder}” folder" if folder else ""
    if not hits:
        return not_done(f"No note is titled exactly {title!r}{where}. Nothing was deleted.",
                        question=f"I couldn't find a note titled “{title}”{where}, so nothing was deleted. "
                                 "What is its exact title?")
    if len(hits) > 1:
        listed = "\n".join(f"  - {h[3]} (folder: {h[2]})" for h in hits[:8])
        return not_done(f"Several notes are titled {title!r}; nothing was deleted. Which one?\n{listed}",
                        question=f"Several notes are titled “{title}”, so nothing was deleted. "
                                 f"Which folder is the one to delete in?\n{listed}")

    note_id, folder_id, folder_name, name = hits[0]
    if hostplatform.IS_LINUX:
        return _linux_delete(note_id, folder_name, name)
    p = _osa(f'tell application "Notes"\n'
             f'  delete note id "{_esc(note_id)}"\n'
             f'  return "OK"\n'
             f'end tell')
    _changed()
    if (e := _err(p)) is not None:
        # The script may have stopped after the delete: say so, never not_done.
        return (f"{e} I can't tell whether “{name}” was deleted. "
                "Check Notes (and Recently Deleted) before trying again.")

    # Success only once a read-back shows the note has left that folder.
    # On a real Mac the deletes worked and this check still said it could not
    # confirm them (2026-11-13): it ran before Notes had moved the note, or
    # stopped on the moved note's container. Reading the moved note's container
    # may fail, so that part cannot stop the check, and the check is repeated
    # while Notes settles. The folder listing decides.
    check = (f'tell application "Notes"\n'
             f'  set still to false\n'
             f'  try\n'
             f'    if exists note id "{_esc(note_id)}" then\n'
             f'      if (id of container of note id "{_esc(note_id)}") is "{_esc(folder_id)}" then set still to true\n'
             f'    end if\n'
             f'  end try\n'
             f'  if still then return "STILL"\n'
             f'  set out to ""\n'
             f'  repeat with n in (every note of folder id "{_esc(folder_id)}" whose name is "{_esc(name)}")\n'
             f'    set out to out & (name of n) & linefeed\n'
             f'  end repeat\n'
             f'  return "LEFT:" & out\n'
             f'end tell')
    remaining = None
    for attempt in range(_VERIFY_TRIES):
        if attempt:
            time.sleep(_VERIFY_WAIT_S)
        v = _osa(check)
        left = v.stdout.strip("\n") if v.returncode == 0 else ""
        if left.startswith("LEFT:"):
            remaining = [n for n in left[5:].splitlines() if n.strip().casefold() == name.strip().casefold()]
        elif left.strip() == "STILL":
            remaining = [name]
        else:
            remaining = None
        if remaining == []:
            break
    if remaining is None:
        return (f"(couldn't confirm the delete: Notes took the delete of “{name}” but did not answer "
                "the check afterwards. It is probably in Recently Deleted; look in Notes before trying again.)")
    if remaining:
        return (f"(couldn't confirm the delete: Notes still lists “{name}” in {folder_name}. "
                "Check Notes before trying again.)")
    return (f"Deleted the note “{name}” from {folder_name}. "
            "Notes keeps it in Recently Deleted for 30 days.")


# --- Linux: the same tools over a folder of Markdown files -------------------

def _md_body(text: str) -> str:
    """Plain Markdown: list markers become "- " or "N. ", other lines stay."""
    out = []
    for line in (text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        m_b, m_n = _BULLET.match(line), _NUMBERED.match(line)
        if m_b:
            out.append(f"- {m_b.group(1).strip()}")
        elif m_n:
            number = re.match(r"\s*(\d+)", line).group(1)
            out.append(f"{number}. {m_n.group(1).strip()}")
        else:
            out.append(line.rstrip())
    return "\n".join(out)


def _linux_unavailable() -> str:
    from service.providers.notes import folder as nf
    state, _kind, sentence = nf.quick_state()
    return sentence if state != "ok" else ""


def _linux_create(title: str, body: str, folder: str, checklist: bool) -> str:
    from service.providers.notes import folder as nf
    if (why := _linux_unavailable()):
        return not_done(why)
    if checklist and body.strip():
        text = "\n".join(f"- [ ] {nf.item_text(ln)}" for ln in body.splitlines() if ln.strip())
    else:
        text = _md_body(body)
    folder = folder.strip()
    try:
        made = nf.create(folder, title, nf.render_note(title, text))
    except nf.FolderMissing:
        return not_done(f"(There's no notes folder called {folder!r}. "
                        f"Leave `folder` out to use the default folder.)",
                        question=f"There's no notes folder called “{folder}”, so I didn't create the note. "
                                 "Should I use the default folder?")
    except nf.WriteUnknown as e:
        _changed()
        return f"({e})"
    except nf.NotesFolderError as e:
        return not_done(str(e))
    _changed()
    kind = "checklist" if checklist else "note"
    where = f" in the “{made.folder}” folder" if made.folder else " in your notes folder"
    return f"Created the {kind} \"{title}\"{where}."


def _linux_append(title: str, text: str) -> str:
    from service.providers.notes import folder as nf
    if (why := _linux_unavailable()):
        return not_done(why)
    hits = nf.find_by_title(title)
    if len(hits) > 1:
        exact = [h for h in hits if h.title.casefold() == title.casefold()]
        if len(exact) == 1:
            hits = exact
    if not hits:
        return not_done(f"No note has {title!r} in its title. Use create_note to start one.",
                        question=f"I couldn't find a note called “{title}”, so nothing was added. "
                                 "Should I start a new one?")
    if len(hits) > 1:
        listed = "\n".join(f"  - {h.title}" + (f" ({h.folder})" if h.folder else "") for h in hits[:8])
        return not_done(f"Several notes match {title!r} — which one?\n{listed}",
                        question=f"Several notes match “{title}”, so nothing was added. Which one?\n{listed}")
    note = hits[0]
    try:
        nf.append(note, _md_body(text))
    except nf.WriteUnknown as e:
        _changed()
        return f"({e})"
    except nf.NotesFolderError as e:
        return not_done(str(e))
    _changed()
    return f"Added it to \"{note.title}\"."


def _linux_find(title: str, folder: str):
    """The same answer _find_notes gives: (id, folder id, folder, title) rows,
    "NOFOLDER", or an error string."""
    from service.providers.notes import folder as nf
    if (why := _linux_unavailable()):
        return why
    label = ""
    if folder:
        try:
            label = nf.resolve_folder(folder)[2]
        except nf.FolderMissing:
            return "NOFOLDER"
        except nf.NotesFolderError as e:
            return str(e)
    hits = nf.find_by_title(title, folder=label, exact=True)
    return [(json.dumps([h.root, list(h.parts), h.name]), h.folder, h.folder, h.title) for h in hits]


def _linux_delete(note_id: str, folder_name: str, name: str) -> str:
    from service.providers.notes import folder as nf
    from service.providers.notes.trash import TrashRefused
    root, parts, file_name = json.loads(note_id)
    ref = nf.NoteRef(root, tuple(parts), file_name, name, folder_name, 0.0)
    try:
        nf.trash_note(ref)
    except (TrashRefused, nf.NotesFolderError) as e:
        # Both stop before anything is moved.
        return not_done(f"{e} Nothing was deleted.")
    _changed()
    if nf.note_exists(ref):
        return (f"(couldn't confirm the delete: “{name}” is still in its folder. "
                "Look in your notes folder and the Trash before trying again.)")
    return f"Moved the note “{name}” to the Trash."
