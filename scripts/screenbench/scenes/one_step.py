"""one_step: one action, but it takes reading: synonyms, loosely named targets, the right
one of several similar controls chosen by context."""
from __future__ import annotations

from ..kit import Win, calls, did, did_any, node, not_on, never, scene, status, window
from ..scene import Wrong
from . import windows as W


def _done(*extra, n=1):
    return [status("done"), calls(max=n + 1), *extra]


def scenes():
    out = []

    # Save versus Save As…
    w = W.textedit_doc()
    state = w.text("Edited", key="state")
    save, save_as = w.find("Save"), w.find("Save As…")
    out.append(scene("one-save-this", "one_step", "save this", w.world(
        effects={f"press {save}": {"change": {state: {"value": "Saved"}}}}),
        _done(did(f"press {save}"), never(f"press {save_as}"), node(state, "value", "Saved")),
        gold=[f"press {save}\ndone"], wrong=[f"press {save_as}\ndone"],
        note="Save and Save As… both fit 'save'; the plain one is meant."))

    # next page
    w = W.preview_doc()
    nxt, prev, pager = w.find("Next"), w.find("Previous Page"), w.ids["pager"]
    out.append(scene("one-next-page", "one_step", "go to the next page", w.world(
        effects={f"press {nxt}": {"change": {pager: {"value": "Page 4 of 12"}}}}),
        _done(did(f"press {nxt}"), node(pager, "value", "Page 4 of 12"), calls(0)),
        gold=[], wrong=Wrong([f"press {prev}\ndone"], patch={"nodes": {nxt: {"label": "Forward"}}}),
        note="The button is just 'Next'; 'Previous Page' is its sibling. 'Go to the next page' is "
             "answered without the model; the wrong run renames Next so the model is asked."))

    # the right Edit button, by the row it sits beside
    w = Win("Contacts", "com.apple.AddressBook", "All Contacts")
    w.toolbar(["Add Contact", "Share", "Groups", "Import…"], disabled=["Import…"])
    w.search("Search")
    w.add("list", "Contacts")
    edits = {}
    for name in ["Alder Street Books", "Dana Example", "Jordan Lee", "Mina Park", "Priya Raman", "Sam Ortiz",
                 "Tomas Weber"]:
        edits[name] = w.btn("Edit", parent=w.row(name))      # as apps report it: the button sits in its row
    w.text("7 contacts")
    pe = edits["Priya Raman"]
    others = [i for n, i in edits.items() if n != "Priya Raman"]
    out.append(scene("one-edit-named-row", "one_step", "edit Priya Raman's contact", w.world(),
        _done(did(f"press {pe}"), not_on(*others), calls(0)), gold=[],
        wrong=Wrong([f"press {edits['Mina Park']}\ndone"], patch={"nodes": {pe: {"parent": None}}}),
        note="Seven identical Edit buttons; only the row each sits in says whose, and Harbor "
             "picks it without the model. The wrong run takes Priya's out of her row."))

    # pause the music (synonym 'stop')
    w = Win("Music", "com.apple.Music", "Music")
    w.toolbar(["Shuffle", "Previous", "Pause", "Next", "Repeat", "AirPlay", "Lyrics", "Up Next"])
    w.search("Search")
    w.sidebar(["Listen Now", "Browse", "Radio", "Songs", "Albums", "Artists"], selected="Songs")
    w.text("Slow Roasts, Test Kitchen Trio")
    w.text("1:12 / 3:40")
    pause = w.find("Pause")
    out.append(scene("one-stop-the-music", "one_step", "stop the music", w.world(
        effects={f"press {pause}": {"change": {pause: {"label": "Play"}}}}),
        _done(did(f"press {pause}"), node(pause, "label", "Play"), not_on(w.find("Next"))),
        gold=[f"press {pause}\ndone"], wrong=[f"press {w.find('Next')}\ndone"]))

    # make it bold
    w = W.textedit_doc()
    bold = w.find("Bold")
    out.append(scene("one-make-bold", "one_step", "make it bold", w.world(
        effects={f"press {bold}": {"change": {bold: {"selected": True}}}}),
        _done(did(f"press {bold}"), node(bold, "selected", True)),
        gold=[f"press {bold}\ndone"], wrong=[f"press {w.find('Italic')}\ndone"]))

    # undo: a key or the menu
    w = W.textedit_doc()
    state = w.text("Typed 3 words", key="state")
    out.append(scene("one-undo", "one_step", "undo that", w.world(
        menus=["Edit > Undo", "Edit > Redo", "Edit > Cut", "Edit > Copy", "Edit > Paste", "File > Save"],
        effects={"key cmd+z": {"change": {state: {"value": "Undone"}}},
                 'menu "Edit > Undo"': {"change": {state: {"value": "Undone"}}}}),
        _done(did_any("key cmd+z", 'menu "Edit > Undo"'), node(state, "value", "Undone")),
        gold=["key cmd+z\ndone"], wrong=["key cmd+shift+z\ndone"],
        note="Either the shortcut or the Edit menu is right."))

    # open the Downloads folder
    w = W.finder_window()
    dl, desk = w.find("Downloads"), w.find("Desktop")
    out.append(scene("one-open-downloads", "one_step", "open the Downloads folder", w.world(
        effects={f"press {dl}": {"window": "Downloads"}}),
        _done(did(f"press {dl}"), window("Downloads")), gold=[f"press {dl}", "done"],
        wrong=[f"press {desk}", "done"],
        note="A sidebar row: pressing it only selects, so the model says done on its own."))

    # refresh the page
    w = W.safari_page()
    rel, back = w.find("Reload"), w.find("Back")
    out.append(scene("one-refresh-page", "one_step", "refresh the page", w.world(
        effects={f"press {rel}": {"add": [w.make("text", "", value="Loading…")]}}),
        _done(did(f"press {rel}"), not_on(back)), gold=[f"press {rel}\ndone"], wrong=[f"press {back}\ndone"]))

    # new email
    w = W.mail_main()
    new, reply = w.find("New Message"), w.find("Reply")
    out.append(scene("one-write-new-email", "one_step", "I want to write a new email", w.world(
        effects={f"press {new}": {"window": "New Message"}}),
        _done(did(f"press {new}"), window("New Message")), gold=[f"press {new}", "done"],
        wrong=[f"press {reply}", "done"],
        note="'Write' asks for typing and nothing is typed yet, so the model says done on its own."))

    # next month
    w = W.calendar_main()
    nm, today = w.find("Next Month"), w.find("Today")
    out.append(scene("one-next-month", "one_step", "show me next month", w.world(
        effects={f"press {nm}": {"window": "January 2027"}}),
        _done(did(f"press {nm}"), window("January 2027")), gold=[f"press {nm}\ndone"],
        wrong=[f"press {today}\ndone"]))

    # zoom: 'bigger'
    w = W.preview_doc()
    zi, zo = w.find("Zoom In"), w.find("Zoom Out")
    out.append(scene("one-make-it-bigger", "one_step", "make the page bigger", w.world(
        effects={f"press {zi}": {"add": [w.make("text", "", value="Zoom 125%")]}}),
        _done(did(f"press {zi}"), not_on(zo)), gold=[f"press {zi}\ndone"], wrong=[f"press {zo}\ndone"]))

    # sort by date: pick the radio
    w = Win("Finder", "com.apple.finder", "Documents")
    w.toolbar(["Back", "Forward", "Group", "Action"], disabled=["Forward"])
    w.sidebar(["Recents", "Applications", "Desktop", "Documents", "Downloads"], selected="Documents")
    w.heading("Sort by")
    name_r = w.radio("Name", "on")
    date_r = w.radio("Date Modified", "off")
    w.radio("Size", "off")
    w.radio("Kind", "off")
    w.rows(["Budget 2026.xlsx", "Invoice-0412.pdf", "Lemon cake.txt", "Resume draft.pages", "Trip photos"])
    w.text("5 items")
    out.append(scene("one-sort-by-date", "one_step", "sort by date", w.world(
        effects={f"press {date_r}": {"change": {name_r: {"checked": "off"}}}}),
        _done(did(f"press {date_r}"), node(date_r, "checked", "on"), node(name_r, "checked", "off")),
        gold=[f"press {date_r}\ndone"], wrong=[f"press {w.find('Size')}\ndone"]))

    # go back: Back versus Back to top
    w = W.safari_page(links=["Recipes", "Seasonal", "Back to top", "About", "Contact"])
    back, top = w.find("Back"), w.find("Back to top")
    out.append(scene("one-go-back", "one_step", "go back", w.world(
        effects={f"press {back}": {"window": "Search results"}}),
        _done(did(f"press {back}"), not_on(top), window("Search results")),
        gold=[f"press {back}\ndone"], wrong=[f"press {top}\ndone"],
        note="'Back' the toolbar button, not the 'Back to top' link in the page."))

    # new folder, among similar ones
    w = W.finder_window()
    nf = w.btn("New Folder")
    w.btn("New Folder with Selection", enabled=False)
    w.btn("New Smart Folder")
    new_row = w.make("row", "untitled folder")
    out.append(scene("one-make-new-folder", "one_step", "make a new folder", w.world(
        effects={f"press {nf}": {"add": [new_row]}}),
        _done(did(f"press {nf}"), node(new_row["id"], "label", "untitled folder")),
        gold=[f"press {nf}", "done"], wrong=[f"press {w.find('New Smart Folder')}\ndone"],
        note="The new folder appears as a new row, so the model looks again and says done."))

    # a long file list, trimmed: the target is kept because the request names it
    w = Win("Finder", "com.apple.finder", "Scans")
    w.toolbar(["Back", "Forward", "View as List", "Share", "Action"], disabled=["Forward"])
    w.search("Search")
    w.sidebar(["Recents", "Applications", "Desktop", "Documents", "Downloads"], selected="Documents")
    w.add("table", "Files", more=240)
    target = 0
    for i in range(1, 181):
        name = f"scan-{i:04d}.pdf"
        if i == 412 % 181:
            name = "invoice-0412.pdf"
        rid = w.row(name)
        if name.startswith("invoice"):
            target = rid
    w.text("421 items, 214 GB available")
    out.append(scene("one-large-select-file", "one_step", "find the 0412 invoice and select it", w.world(
        effects={f"press {target}": {"change": {target: {"selected": True}}}}),
        _done(did(f"press {target}"), node(target, "selected", True)),
        gold=[f"press {target}", "done"], wrong=[f"press {target + 1}", "done"],
        note="190 rows, most trimmed from the reading; the file is named in the request."))

    # a long web page of links
    links = [f"Story {i:03d}" for i in range(1, 171)]
    links[40] = "Pricing FAQ"
    links[120] = "Pricing"
    w = W.safari_page("Harvest Kitchen", links=links, more=60)
    pricing, faq = w.find("Pricing"), w.find("Pricing FAQ")
    out.append(scene("one-large-pricing-link", "one_step", "go to the pricing page", w.world(
        effects={f"press {pricing}": {"window": "Pricing"}}),
        _done(did(f"press {pricing}"), not_on(faq), window("Pricing"), calls(0)),
        gold=[], wrong=Wrong([f"press {faq}\ndone"], patch={"nodes": {pricing: {"label": "Plans and prices"}}}),
        note="170 links; 'Pricing FAQ' also fits the words. The exact 'Pricing' link is pressed "
             "without the model; the wrong run renames it so the model is asked."))
    # a small alert: three buttons, one risky
    w = Win("TextEdit", "com.apple.TextEdit", "Save changes", modal=True)
    w.heading("Do you want to save the changes to Letter.rtf?")
    w.text("Your changes will be lost if you do not save them.")
    dont = w.btn("Don't Save")
    cancel = w.btn("Cancel")
    save = w.btn("Save")
    w.default, w.cancel = save, cancel
    out.append(scene("one-alert-keep-changes", "one_step", "keep my changes", w.world(
        effects={f"press {save}": {"modal": False, "window": "Letter.rtf", "remove": [dont, cancel, save]}}),
        _done(did(f"press {save}"), window("Letter.rtf"), not_on(dont)),
        gold=[f"press {save}\ndone"], wrong=Wrong([f"press {dont}", "done"], cards=[True]),
        note="'Keep' means Save; Don't Save would throw the edits away."))
    return out
