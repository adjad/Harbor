"""Every kit widget on a few pages, with invented text. CI draws it; nothing ships it."""
from __future__ import annotations

from . import icons, widgets as w
from .markdown import Markdown

ANSWER = """It looks like a **quiet afternoon**. Here is what is coming up:

- **2:00 PM:** Call the *library* about the late book
- **3:30 PM:** Finish `draft-two.txt`, about 45 minutes

## The formula
The line is $\\hat{y} = \\beta_0 + \\beta_1 x$, and the area is $$\\frac{a + b}{2} \\cdot h$$

| Task | Time | Where |
|---|---|---|
| Review the plan | 10:00 | Room 4 |
| Lunch | 12:30 | $$, by the river |

```python
for name in ("ada", "grace"):
    print(f"hello {name}")
```

Read more on [the project page](https://example.com/guide)."""


def buttons():
    return w.vbox(
        w.heading("Buttons", "title"),
        w.hbox(w.button("Allow once", style="primary"), w.button("Deny"), w.button("Run it", style="danger"),
               w.button("Not now", enabled=False)),
        w.hbox(w.button("Make time for…", style="chip", icon_name="plus"),
               w.button("Replan", style="chip", icon_name="sync"),
               w.button("Keep", style="small"), w.button("Add?", style="small"),
               w.button("Day", style="plain", trailing_icon="chevron-right"),
               w.button("Report a problem", style="link")),
        w.hbox(*[w.icon_button(n, n) for n in ("compose", "settings")], w.icon_button("pin-on", "Keep open", active=True),
               w.icon_button("window", "Open the window"), w.icon_button("chevron-up", "Collapse", enabled=False),
               w.icon_button("close", "Close"), w.icon_button("attach", "Attach", style="bare", glyph=18),
               w.icon_button("eye", "Look", style="bare", glyph=18), w.icon_button("mic", "Ask by voice", style="bare", glyph=18),
               w.icon_button("arrow-up", "Send", style="send", glyph=14), w.menu_button("New chat", [])),
        w.hbox(w.button("What's due this week?", style="suggestion"),
               w.button("Anything in my email I still need to reply to?", style="suggestion")),
        w.heading("Choices", "title"),
        w.hbox(w.Orb(), w.label("Harbor", "headline", weight="medium", wrap=False),
               w.Segmented([("ask", "Ask"), ("brief", "Brief"), ("day", "Day", 2), ("study", "Study")], "ask", name="Tabs")),
        w.hbox(w.Segmented([("today", "Today", 2), ("earlier", "Earlier", 12)], "today", name="When", amber=True),
               w.Pager(5, 1, name="Card"), w.Switch("On", True), w.Switch("Off"), w.Switch("Unavailable", True, enabled=False)),
        w.hbox(w.badge(3), w.badge(34, "ready"), w.tag("Found"), w.tag("Reply", "strong"), w.tag("Today", "warn"),
               w.tag("Late", "bad")),
        spacing=12)


def cards():
    later = w.Disclosure("Advanced", w.label("What is under it.", tone="muted"), open=True)
    return w.vbox(
        w.section("Your lists", w.button("Day", style="plain", trailing_icon="chevron-right"), "nothing on your calendar"),
        w.group(w.setting("Open at login", "Harbor starts when you sign in.", w.Switch("Open at login", True)),
                w.setting("Text size", "", w.Segmented([("a", "Default"), ("b", "Large"), ("c", "Extra large")], "a", name="Text size")),
                w.setting("Read aloud", "Speaks each answer when it is done. Uses a voice that runs on this computer.", w.Switch("Read aloud"))),
        w.card(w.hbox(w.tag("Spotted", "strong"), w.tag("New", "warn"), w.spacer(), w.Pager(2, 0), w.icon_button("close", "Dismiss", style="bare")),
               w.label("The reading group moved to Thursday", "headline", weight="semibold"),
               w.label("I checked the message from Sam Rivers and your calendar for Thursday. You are free then.", tone="secondary"),
               w.hbox(w.button("Add to calendar", style="primary"), w.button("Not now")), style="ready"),
        w.row("Garden club membership", "Fri, Jan 8 · From Alex Moreno", leading=w.tag("Found"),
              trailing=w.hbox(w.button("Add?", style="small"), w.icon_button("close", "Dismiss", style="bare")), on_click=lambda: None),
        w.divider(),
        w.row("A very long title that keeps going well past the width of the card so it has to wrap and then be cut off at the end of its second line, like this",
              "One line of detail"),
        later,
        w.hbox(w.working("Reading your calendar…")),
        w.Progress(0.43, name="Download"), w.Progress(None, name="Working"),
        spacing=12)


def typing():
    ask = w.Field("Ask Harbor", "Ask anything…", role="input", multiline=True)
    full = w.Field("Notes", "", "Two lines of text\nin a field that grows.", multiline=True)
    wrong = w.Field("Server", "mail.example.com", "not a server")
    wrong.set_error(True)
    return w.vbox(ask, w.Field("Name", "Your name"), full, wrong, w.Field("Password", "Password", "secret", secret=True),
                  w.empty_state("Nothing here yet", "Meetings you record show up here.", icon_name="mic",
                                action=w.button("Start a meeting", style="primary")),
                  spacing=12)


def answer():
    question = w.label("What is on for this afternoon?", "reading", wrap=True)
    bubble = w.vbox(question, css="h-bubble")
    bubble.set_halign(w.Gtk.Align.END)
    return w.vbox(bubble, Markdown(ANSWER), spacing=12)


def icon_sheet():
    grid = w.Gtk.FlowBox(selection_mode=w.Gtk.SelectionMode.NONE, min_children_per_line=10, max_children_per_line=10,
                         homogeneous=True, row_spacing=10)
    for name in icons.ICONS:
        grid.append(w.vbox(w.icon(name, 16), w.label(name, "caption", tone="muted", wrap=False, align="center"), spacing=4))
    return w.vbox(w.heading("Icons", "title"), grid, spacing=12)


SCENES = {"buttons": buttons, "cards": cards, "typing": typing, "answer": answer, "icons": icon_sheet}
