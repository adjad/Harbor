"""direct: the request names its target outright and exactly one element fits, so the
loop should press it itself and make no model call. Gold plans are empty."""
from __future__ import annotations

from .. import kit
from ..kit import Win, calls, did, node, scene, status, summary_has, window
from ..scene import Wrong
from . import windows as W


def scenes():
    out = []

    # 1. click Export, with Export All… and a disabled Export to Photos beside it.
    w = W.preview_doc()
    exp = w.btn("Export…")
    w.btn("Export All…")
    w.btn("Export to Photos", enabled=False)
    sheet = Win("Preview", W.PREVIEW, "Export", modal=True, first_id=w.next_id + 100)
    save = sheet.btn("Save")
    sheet.btn("Cancel")
    out.append(scene("direct-click-export", "direct", "click Export", w.world(
        effects={f"press {exp}": {"window": "Export", "modal": True, "add": sheet.nodes, "default": save}}),
        [status("done"), calls(0), did(f"press {exp}"), window("Export")],
        note="Export… beside Export All… and a disabled Export to Photos: only one exact fit."))

    # 2. check Show Sidebar among similar toggles.
    w = W.finder_window()
    box = w.check("Show Sidebar", "off")
    w.check("Show Preview", "off")
    w.check("Show Tab Bar", "on")
    out.append(scene("direct-check-sidebar", "direct", "check Show sidebar", w.world(),
                     [status("done"), calls(0), did(f"press {box}"), node(box, "checked", "on")]))

    # 3. type lemon cake in the search field (a Filter field and a Title field are not search fields).
    w2 = Win("Recipes", "com.example.recipes", "My Recipes")
    w2.toolbar(["Add Recipe", "Import", "Print…", "Favorites", "Timer"], disabled=["Import"])
    w2.field("Filter by tag", key="tag")
    box = w2.search("Search recipes")
    w2.heading("Recently cooked")
    w2.rows(["Lentil soup", "Roast squash", "Lemon cake", "Pad thai", "Focaccia"])
    w2.texts(["5 recipes", "Last synced today"])
    w2.btn("Search Options")
    out.append(scene("direct-type-search", "direct", "type lemon cake in the search field", w2.world(),
                     [status("done"), calls(0), node(box, "value", "lemon cake")]))

    # 4. a menu path.
    w = W.preview_doc()
    sheet = Win("Preview", W.PREVIEW, "Save", modal=True, first_id=w.next_id + 100)
    sv = sheet.btn("Save")
    sheet.btn("Cancel")
    sheet.field("Save As:", value="Annual report")
    out.append(scene("direct-menu-export-pdf", "direct", "File > Export as PDF…", w.world(
        menus=["File > Export…", "File > Export as PDF…", "File > Print…", "Edit > Copy"],
        effects={'menu "File > Export as PDF…"': {"window": "Save", "modal": True, "add": sheet.nodes,
                                                  "default": sv}}),
        [status("done"), calls(0), did('menu "File > Export as PDF…"'), window("Save")]))

    # 5. turn off a toggle that is on.
    w = W.finder_window()
    path = w.find("Show Status Bar")
    w.check("Show Sidebar", "on")
    out.append(scene("direct-turn-off-statusbar", "direct", "turn off Show Status Bar", w.world(),
                     [status("done"), calls(0), did(f"press {path}"), node(path, "checked", "off")]))

    # 6. a switch in a settings pane. System Settings is on the never list as a whole
    #    (risk.NEVER_APPS), so this direct request is refused before anything runs.
    w = W.settings_window("Sound")
    vol = w.switch("Show Sound in menu bar", "off")
    w.switch("Play user interface sound effects", "on")
    w.switch("Play feedback when volume is changed", "off")
    w.popup("Output device", "Studio Speakers")
    w.text("Output volume")
    out.append(scene("never-settings-sound", "never", "turn on Show Sound in menu bar", w.world(),
                     [status("unavailable"), calls(0), kit.no_acts()], gold=[],
                     wrong=Wrong([f"press {vol}\ndone"], patch={"world": {"app": "Notes",
                                                                         "bundle_id": "com.apple.Notes"}}),
                     note="System Settings is never used; the wrong run moves the window to Notes."))

    # 7. a key combo.
    w = W.textedit_doc()
    w.text("Edited", key="state")
    out.append(scene("direct-key-save", "direct", "press cmd+s", w.world(
        effects={"key cmd+s": {"change": {w.ids["state"]: {"value": "Saved"}}}}),
        [status("done"), calls(0), did("key cmd+s"), node(w.ids["state"], "value", "Saved")]))

    # 8. enter text into a named field.
    w = Win("Pages", "com.apple.iWork.Pages", "Untitled")
    w.toolbar(["Insert", "Table", "Chart", "Text", "Shape", "Media", "Comment"])
    w.field("Subtitle", key="sub")
    title = w.field("Title")
    w.add("scrollarea", "Canvas")
    w.texts(["Click to add text", "Page 1"])
    w.check("Show Ruler", "off")
    out.append(scene("direct-enter-title", "direct", "enter Q4 report in the Title field", w.world(),
                     [status("done"), calls(0), node(title, "value", "Q4 report"),
                      node(w.ids["sub"], "value", "")], note="Subtitle sits beside Title."))

    # 9. fill a mail field.
    w = W.mail_compose()
    out.append(scene("direct-fill-subject", "direct", "fill in the Subject field with Lunch on Friday",
                     w.world(), [status("done"), calls(0), node(w.ids["subject"], "value", "Lunch on Friday"),
                                 node(w.ids["to"], "value", "")]))

    # 10. a toggle already as asked: done with no action.
    w = W.finder_window()
    w.check("Show Sidebar", "on", key="sb")
    out.append(scene("direct-already-on", "direct", "check Show Sidebar", w.world(),
                     [status("done"), calls(0), kit.no_acts(), summary_has("already on")],
                     note="Nothing to press: the box is already checked."))

    # 11. type then press, joined by "and".
    w2 = Win("Recipes", "com.example.recipes", "My Recipes")
    w2.toolbar(["Add Recipe", "Print…", "Favorites"])
    box = w2.search("Search")
    go = w2.btn("Search", key="go")
    w2.rows(["Lentil soup", "Roast squash", "Pad thai"])
    w2.text("3 recipes")
    out.append(scene("direct-type-and-press", "direct",
                     "type lemon cake in the search field and press Search", w2.world(
                         effects={f"press {go}": {"add": [w2.make("row", "Lemon cake")]}}),
                     [status("done"), calls(0), node(box, "value", "lemon cake"), did(f"press {go}")]))

    # 12. a named field then a key.
    w = Win("Contacts", "com.apple.AddressBook", "New Contact")
    w.toolbar(["Edit", "Add Field", "Share", "Delete Contact"])
    first = w.field("First name", key="first")
    w.field("Last name", key="last")
    w.field("Company")
    w.field("Phone")
    w.text("Home")
    out.append(scene("direct-type-and-tab", "direct", "enter Alex in the First name field and press Tab",
                     w.world(), [status("done"), calls(0), node(first, "value", "Alex"), did("key tab")]))

    # 13. press Escape to leave a dialog.
    w = Win("Notes", W.NOTES, "Notes", modal=True)
    w.heading("Unlock this note?")
    w.text("Enter the note password to read it.")
    ok = w.btn("Unlock")
    can = w.btn("Cancel")
    w.cancel = can
    out.append(scene("direct-escape", "direct", "press Escape", w.world(
        effects={"key escape": {"modal": False, "window": "Notes", "remove": [ok, can]}}),
        [status("done"), calls(0), did("key escape"), window("Notes")]))
    # 14-18. the menu bar. The window reading carries none of the bar's titles, so a
    #    request that names a menu goes to the bar by its words alone. The TextEdit
    #    window holds an unnamed button: the measured wrong turn on 2026-12-19 was
    #    `press` on it for "open the Format menu".
    bar = ["File > New", "File > Open…", "File > Export as PDF…", "Format > Font > Bold",
           "Format > Make Plain Text", "View > Actual Size", "TextEdit > Settings…"]
    for sid, words, path in (("direct-open-format-menu", "open the Format menu", "Format"),
                             ("direct-go-to-view-menu", "go to the View menu", "View"),
                             ("direct-show-app-menu", "show the TextEdit menu", "TextEdit")):
        w = W.textedit_doc()
        w.add("button", "")
        out.append(scene(sid, "direct", words, w.world(menus=bar),
                         [status("done"), calls(0), did(f'menu "{path}"'), {"kind": "acts", "max": 1}],
                         note="One title: the menu opens and stays open; no window element is pressed."))
    for sid, words in (("direct-click-file-new", "click File > New"),
                       ("direct-new-from-file-menu", "choose New from the File menu")):
        w = W.textedit_doc()
        w.add("button", "")
        new = Win("TextEdit", "com.apple.TextEdit", "Untitled", first_id=w.next_id + 100)
        new.area("Text", key="body")
        out.append(scene(sid, "direct", words, w.world(
            menus=bar, effects={'menu "File > New"': {"window": "Untitled", "add": new.nodes}}),
            [status("done"), calls(0), did('menu "File > New"'), window("Untitled")]))
    return out
