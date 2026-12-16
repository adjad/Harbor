"""Harbor's icons as plain drawing data on a 16 by 16 grid, with no theme lookup.

Each icon is a list of shapes drawn in the current text colour with a 1.5 stroke:
  ("line", x, y, x, y, ...)       an open polyline          ("poly", ...)  a closed one
  ("fill", x, y, ...)             a filled polygon
  ("circle", cx, cy, r)           an outline                ("dot", cx, cy, r) a filled disc
  ("arc", cx, cy, r, from, to)    degrees, clockwise from three o'clock
  ("rect", x, y, w, h, r)         a rounded outline         ("block", ...) a filled one
  ("curve", x, y, (x1, y1, x2, y2, x, y), ...)  cubic curves from a start point
`resolve` also takes the SF Symbol name the Swift view uses, so a ported page can keep it.
"""
from __future__ import annotations

ICONS: dict[str, list[tuple]] = {
    "check": [("line", 3, 8.5, 6.5, 12, 13, 4.5)],
    "close": [("line", 4, 4, 12, 12), ("line", 12, 4, 4, 12)],
    "plus": [("line", 8, 3, 8, 13), ("line", 3, 8, 13, 8)],
    "minus": [("line", 3, 8, 13, 8)],
    "more": [("dot", 3.5, 8, 1.2), ("dot", 8, 8, 1.2), ("dot", 12.5, 8, 1.2)],
    "menu": [("line", 3, 4.5, 13, 4.5), ("line", 3, 8, 13, 8), ("line", 3, 11.5, 13, 11.5)],
    "chevron-up": [("line", 4, 10, 8, 6, 12, 10)],
    "chevron-down": [("line", 4, 6, 8, 10, 12, 6)],
    "chevron-left": [("line", 10, 4, 6, 8, 10, 12)],
    "chevron-right": [("line", 6, 4, 10, 8, 6, 12)],
    "arrow-up": [("line", 8, 13, 8, 3.5), ("line", 4, 7.5, 8, 3.5, 12, 7.5)],
    "arrow-down": [("line", 8, 3, 8, 12.5), ("line", 4, 8.5, 8, 12.5, 12, 8.5)],
    "arrow-right": [("line", 3, 8, 12.5, 8), ("line", 8.5, 4, 12.5, 8, 8.5, 12)],
    "arrow-left": [("line", 13, 8, 3.5, 8), ("line", 7.5, 4, 3.5, 8, 7.5, 12)],
    "open": [("line", 5, 11, 11.5, 4.5), ("line", 6, 4.5, 11.5, 4.5, 11.5, 10)],
    "open-box": [("rect", 2.5, 2.5, 11, 11, 2.5), ("line", 6, 10, 10, 6), ("line", 6.7, 6, 10, 6, 10, 9.3)],
    "refresh": [("arc", 8, 8.3, 5, -20, 270), ("line", 8, 1.2, 10.4, 3.3, 8, 5.5)],
    "undo": [("arc", 8, 8.3, 5, 270, 560), ("line", 8, 1.2, 5.6, 3.3, 8, 5.5)],
    "sync": [("arc", 8, 8, 5.2, 195, 330), ("arc", 8, 8, 5.2, 15, 150),
             ("line", 13.4, 2.9, 12.8, 5.9, 9.9, 5.2), ("line", 2.6, 13.1, 3.2, 10.1, 6.1, 10.8)],
    "reply": [("line", 6.5, 3.5, 2.5, 7.5, 6.5, 11.5),
              ("curve", 2.5, 7.5, (9, 7.5, 13.5, 7.5, 13.5, 13))],
    "compose": [("curve", 8, 3, (4, 3, 3, 3, 3, 5), (3, 8, 3, 10, 3, 11), (3, 13, 4, 13, 5, 13),
                 (8, 13, 10, 13, 11, 13), (13, 13, 13, 12, 13, 8)),
                ("poly", 6.2, 10, 6.6, 7.9, 12, 2.5, 13.6, 4.1, 8.2, 9.6)],
    "settings": [("circle", 8, 8, 2.2), ("gear", 8, 8, 4.7, 6.4, 8)],
    "pin": [("line", 5.5, 2.5, 10.5, 2.5), ("line", 6.2, 2.5, 6.2, 6.5, 4, 9.5, 12, 9.5, 9.8, 6.5, 9.8, 2.5),
            ("line", 8, 9.5, 8, 14)],
    "pin-on": [("line", 5.5, 2.5, 10.5, 2.5), ("fill", 6.2, 2.5, 6.2, 6.5, 4, 9.5, 12, 9.5, 9.8, 6.5, 9.8, 2.5),
               ("line", 6.2, 6.5, 4, 9.5, 12, 9.5, 9.8, 6.5), ("line", 8, 9.5, 8, 14)],
    "window": [("rect", 2, 3, 12, 10, 2), ("line", 2, 6, 14, 6)],
    "columns": [("rect", 2, 3, 12, 10, 2), ("line", 8, 3, 8, 13)],
    "stack": [("rect", 2, 3, 12, 10, 2), ("line", 2, 8, 14, 8)],
    "sidebar": [("rect", 2, 3, 12, 10, 2), ("line", 6, 3, 6, 13)],
    "attach": [("curve", 13, 7.5, (10.5, 10, 9, 11.5, 7.8, 12.7), (6.2, 14.3, 3.9, 14.1, 2.9, 12.8),
                (1.8, 11.4, 2, 9.8, 3.2, 8.6), (5, 6.8, 6.5, 5.2, 8.4, 3.3),
                (9.6, 2.1, 11.2, 2.2, 12, 3.1), (12.9, 4.1, 12.7, 5.4, 11.8, 6.3),
                (10, 8.1, 8.6, 9.5, 7, 11.1), (5.9, 12.1, 4.5, 10.9, 5.4, 9.8),
                (6.8, 8.4, 8.2, 7, 9.3, 5.9))],
    "eye": [("curve", 1.5, 8, (3.5, 4.8, 5.5, 3.6, 8, 3.6), (10.5, 3.6, 12.5, 4.8, 14.5, 8),
             (12.5, 11.2, 10.5, 12.4, 8, 12.4), (5.5, 12.4, 3.5, 11.2, 1.5, 8)), ("dot", 8, 8, 2.1)],
    "mic": [("rect", 6, 1.8, 4, 7.6, 2), ("arc", 8, 7.5, 4.6, 0, 180), ("line", 8, 12.1, 8, 14.4),
            ("line", 5.6, 14.4, 10.4, 14.4)],
    "mic-off": [("rect", 6, 1.8, 4, 7.6, 2), ("arc", 8, 7.5, 4.6, 0, 180), ("line", 8, 12.1, 8, 14.4),
                ("line", 2.5, 2.5, 13.5, 13.5)],
    "stop": [("block", 4, 4, 8, 8, 1.5)],
    "stop-circle": [("circle", 8, 8, 6), ("block", 5.7, 5.7, 4.6, 4.6, 0.8)],
    "play": [("fill", 5, 3, 13, 8, 5, 13)],
    "pause": [("block", 4, 3.5, 2.8, 9, 0.8), ("block", 9.2, 3.5, 2.8, 9, 0.8)],
    "record": [("circle", 8, 8, 6), ("dot", 8, 8, 3)],
    "speaker": [("poly", 2, 6, 4.5, 6, 8, 3, 8, 13, 4.5, 10, 2, 10), ("arc", 8.2, 8, 3, -45, 45),
                ("arc", 8.2, 8, 5.6, -45, 45)],
    "copy": [("rect", 5.5, 5.5, 8, 8.5, 1.8), ("line", 3.2, 10.6, 2.6, 9.8, 2.6, 3.4, 3.6, 2.3, 9.4, 2.3, 10.4, 3)],
    "search": [("circle", 7, 7, 4.4), ("line", 10.4, 10.4, 14, 14)],
    "bell": [("curve", 3, 11.5, (4.4, 10, 4, 8.5, 4.2, 6.6), (4.5, 4, 6, 2.6, 8, 2.6),
              (10, 2.6, 11.5, 4, 11.8, 6.6), (12, 8.5, 11.6, 10, 13, 11.5)), ("line", 3, 11.5, 13, 11.5),
             ("arc", 8, 12.2, 1.7, 0, 180)],
    "clock": [("circle", 8, 8, 6), ("line", 8, 4.5, 8, 8, 10.6, 9.4)],
    "history": [("arc", 8, 8, 5.6, 200, 510), ("line", 2, 3.4, 2.6, 6.6, 5.7, 6), ("line", 8, 5, 8, 8.2, 10.3, 9.4)],
    "hourglass": [("line", 4, 2, 12, 2), ("line", 4, 14, 12, 14),
                  ("poly", 5, 2, 11, 2, 11, 4.5, 8, 8, 11, 11.5, 11, 14, 5, 14, 5, 11.5, 8, 8, 5, 4.5)],
    "snooze": [("curve", 13, 9.8, (12, 13, 8.5, 14.4, 5.6, 13), (2.6, 11.5, 1.8, 7.6, 3.8, 5),
                (4.6, 4, 5.6, 3.3, 6.6, 3), (5.6, 5.6, 6.2, 8, 8, 9.2), (9.6, 10.2, 11.4, 10.4, 13, 9.8)),
               ("line", 10, 2, 13.4, 2, 10, 6, 13.4, 6)],
    "calendar": [("rect", 2, 3, 12, 11, 2), ("line", 2, 6.4, 14, 6.4), ("line", 5.2, 1.6, 5.2, 4),
                 ("line", 10.8, 1.6, 10.8, 4)],
    "mail": [("rect", 1.8, 3.2, 12.4, 9.6, 2), ("line", 2.4, 4.4, 8, 8.8, 13.6, 4.4)],
    "message": [("curve", 4.5, 13.6, (4.9, 12.8, 5, 12.2, 4.9, 11.7), (2.9, 10.7, 1.8, 9.2, 1.8, 7.4),
                 (1.8, 4.7, 4.5, 2.6, 8, 2.6), (11.5, 2.6, 14.2, 4.7, 14.2, 7.4), (14.2, 10.1, 11.5, 12.2, 8, 12.2),
                 (7.2, 12.9, 6, 13.6, 4.5, 13.6))],
    "person": [("circle", 8, 5.4, 2.8), ("arc", 8, 14.2, 5.2, 190, 350)],
    "people": [("circle", 6, 5.6, 2.5), ("arc", 6, 13.6, 4.4, 190, 350), ("arc", 10.6, 5.6, 2.5, -100, 100),
               ("arc", 10.6, 13.6, 3.8, 285, 350)],
    "hand": [("curve", 4.2, 8.6, (4.2, 6, 4.2, 5, 4.2, 4.4), (4.2, 3.2, 6, 3.2, 6, 4.4)),
             ("line", 6, 7.6, 6, 3), ("line", 8, 7.2, 8, 2.4), ("line", 10, 7.6, 10, 3.2),
             ("curve", 12, 5, (12, 7, 12, 8.5, 12, 10), (12, 12.6, 10.4, 14, 8.2, 14),
              (5.6, 14, 4.8, 12.6, 2.6, 9.4))],
    "lock": [("rect", 3.2, 7, 9.6, 7, 1.8), ("arc", 8, 6, 3, 180, 360), ("line", 5, 6, 5, 7), ("line", 11, 6, 11, 7)],
    "key": [("circle", 5.2, 8, 3), ("line", 8.2, 8, 14, 8, 14, 10.6), ("line", 11.4, 8, 11.4, 10)],
    "shield": [("poly", 8, 1.8, 13.2, 3.8, 13.2, 7.8, 11.6, 11.4, 8, 14.2, 4.4, 11.4, 2.8, 7.8, 2.8, 3.8),
               ("line", 8, 5, 8, 8.6), ("dot", 8, 10.9, 0.9)],
    "warning": [("poly", 8, 2.2, 14.4, 13.2, 1.6, 13.2), ("line", 8, 6.2, 8, 9.4), ("dot", 8, 11.3, 0.8)],
    "alert": [("circle", 8, 8, 6), ("line", 8, 4.8, 8, 8.6), ("dot", 8, 11, 0.9)],
    "info": [("circle", 8, 8, 6), ("line", 8, 7.4, 8, 11.2), ("dot", 8, 5, 0.9)],
    "help": [("circle", 8, 8, 6), ("curve", 6, 6.4, (6, 4, 10, 4, 10, 6.4), (10, 7.8, 8, 7.8, 8, 9.2)),
             ("dot", 8, 11.4, 0.8)],
    "check-circle": [("circle", 8, 8, 6), ("line", 5.2, 8.2, 7.2, 10.2, 10.9, 6)],
    "done": [("disc-check", 8, 8, 6.4)],
    "circle": [("circle", 8, 8, 6)],
    "dot": [("dot", 8, 8, 2.5)],
    "spark": [("star4", 8, 8, 6.4)],
    "sparkles": [("star4", 6.4, 9, 5), ("star4", 12.2, 3.8, 2.7)],
    "bolt": [("poly", 9, 1.8, 3.6, 9, 7.6, 9, 7, 14.2, 12.4, 7, 8.4, 7)],
    "sun": [("circle", 8, 8, 2.8), ("rays", 8, 8, 4.9, 6.6, 8)],
    "globe": [("circle", 8, 8, 6), ("line", 2, 8, 14, 8),
              ("curve", 8, 2, (4.6, 5, 4.6, 11, 8, 14), (11.4, 11, 11.4, 5, 8, 2))],
    "cloud": [("curve", 4.6, 12.4, (1, 12.4, 1, 7.6, 4.4, 7.6), (4.6, 2.6, 11, 2.8, 11.2, 6.8),
               (15.2, 6.8, 15, 12.4, 11.4, 12.4), (9, 12.4, 7, 12.4, 4.6, 12.4))],
    "wifi": [("arc", 8, 12, 8.6, 227, 313), ("arc", 8, 12, 5.2, 227, 313), ("dot", 8, 11.8, 1.3)],
    "download": [("line", 8, 2, 8, 9.6), ("line", 4.6, 6.4, 8, 9.8, 11.4, 6.4), ("line", 2.6, 10.6, 2.6, 13.4, 13.4, 13.4, 13.4, 10.6)],
    "save": [("line", 8, 1.8, 8, 9.4), ("line", 5, 6.6, 8, 9.6, 11, 6.6),
             ("line", 5.4, 5, 3, 5, 3, 14, 13, 14, 13, 5, 10.6, 5)],
    "file": [("poly", 4, 1.8, 9.4, 1.8, 12.6, 5, 12.6, 14.2, 4, 14.2), ("line", 9, 2, 9, 5.4, 12.4, 5.4)],
    "file-search": [("line", 6, 14.2, 3, 14.2, 3, 1.8, 8.4, 1.8, 11.6, 5, 11.6, 6.4), ("circle", 9.8, 10.2, 2.6),
                    ("line", 11.8, 12.2, 13.8, 14.2)],
    "folder": [("poly", 1.8, 3.4, 6, 3.4, 7.6, 5.2, 14.2, 5.2, 14.2, 13, 1.8, 13)],
    "tray": [("poly", 4, 3, 12, 3, 14.2, 9, 14.2, 13, 1.8, 13, 1.8, 9),
             ("line", 1.8, 9, 5.4, 9, 6.4, 10.8, 9.6, 10.8, 10.6, 9, 14.2, 9)],
    "trash": [("line", 2.6, 4, 13.4, 4), ("line", 6, 4, 6, 2.2, 10, 2.2, 10, 4),
              ("line", 4, 4, 4.8, 14, 11.2, 14, 12, 4)],
    "study": [("poly", 8, 3, 15, 6.4, 8, 9.8, 1, 6.4), ("curve", 4, 8, (4, 10, 4, 11, 4, 11.4), (6, 13.6, 10, 13.6, 12, 11.4), (12, 11, 12, 10, 12, 8))],
    "books": [("rect", 2, 2.6, 3.2, 11, 0.8), ("rect", 6.2, 2.6, 3.2, 11, 0.8), ("poly", 10.6, 4, 12.8, 3.4, 15, 13, 12.8, 13.6)],
    "list": [("line", 6.5, 4, 14, 4), ("line", 6.5, 8, 14, 8), ("line", 6.5, 12, 14, 12),
             ("line", 1.6, 4, 2.6, 5, 4.4, 2.8), ("line", 1.6, 8, 2.6, 9, 4.4, 6.8), ("line", 1.6, 12, 2.6, 13, 4.4, 10.8)],
    "chart": [("line", 2, 2, 2, 14, 14, 14), ("line", 5.4, 11, 5.4, 8), ("line", 8.6, 11, 8.6, 4.6), ("line", 11.8, 11, 11.8, 6.6)],
    "chip": [("rect", 4, 4, 8, 8, 1.4), ("line", 6.4, 4, 6.4, 1.8), ("line", 9.6, 4, 9.6, 1.8), ("line", 6.4, 12, 6.4, 14.2),
             ("line", 9.6, 12, 9.6, 14.2), ("line", 4, 6.4, 1.8, 6.4), ("line", 4, 9.6, 1.8, 9.6), ("line", 12, 6.4, 14.2, 6.4), ("line", 12, 9.6, 14.2, 9.6)],
    "drive": [("rect", 1.8, 4.6, 12.4, 6.8, 1.8), ("dot", 11.2, 8, 0.9), ("line", 4.4, 8, 7.4, 8)],
    "battery": [("rect", 1.4, 5, 11.4, 6, 1.6), ("block", 3.2, 6.8, 5.6, 2.4, 0.4), ("line", 14.6, 7, 14.6, 9)],
    "power": [("arc", 8, 8.6, 5.2, -55, 235), ("line", 8, 1.8, 8, 7.6)],
    "terminal": [("rect", 1.8, 2.8, 12.4, 10.4, 2), ("line", 4.6, 6, 7, 8, 4.6, 10), ("line", 8.4, 10.4, 11.4, 10.4)],
    "text-cursor": [("line", 8, 3.4, 8, 12.6), ("line", 6, 2.2, 8, 3.4, 10, 2.2), ("line", 6, 13.8, 8, 12.6, 10, 13.8)],
    "phone": [("rect", 4.4, 1.6, 7.2, 12.8, 1.8), ("line", 7, 12.2, 9, 12.2)],
}

# SF Symbol names the Swift views use -> the icon drawn here.
SF = {
    "checkmark": "check", "xmark": "close", "xmark.circle.fill": "close", "ellipsis": "more",
    "chevron.up": "chevron-up", "chevron.down": "chevron-down", "chevron.left": "chevron-left",
    "chevron.right": "chevron-right", "arrow.up": "arrow-up", "arrow.up.circle.fill": "arrow-up",
    "arrow.right": "arrow-right", "arrow.right.circle.fill": "arrow-right",
    "arrow.down.circle": "download", "arrow.up.right": "open", "arrow.up.right.square": "open-box",
    "arrow.clockwise": "refresh", "arrow.clockwise.circle": "refresh", "arrow.counterclockwise": "undo",
    "arrow.uturn.backward": "undo", "arrow.triangle.2.circlepath": "sync",
    "arrowshape.turn.up.left.fill": "reply", "square.and.pencil": "compose", "gearshape": "settings",
    "pin.fill": "pin-on", "macwindow": "window", "rectangle.split.2x1": "columns",
    "rectangle.split.1x2": "stack", "sidebar.left": "sidebar", "paperclip": "attach",
    "eye.trianglebadge.exclamationmark": "eye", "mic.slash": "mic-off", "stop.fill": "stop",
    "stop.circle": "stop-circle", "play.rectangle": "play", "record.circle": "record",
    "doc.on.doc": "copy", "magnifyingglass": "search", "sparkle.magnifyingglass": "search",
    "clock.arrow.circlepath": "history", "moon.zzz": "snooze", "calendar.badge.checkmark": "calendar",
    "envelope": "mail", "envelope.badge": "mail", "bubble.left": "message", "person.2": "people",
    "person.crop.circle": "person", "person.crop.circle.badge.questionmark": "person",
    "person.crop.circle.badge.exclamationmark": "person", "hand.raised": "hand", "key.fill": "key",
    "exclamationmark.shield": "shield", "exclamationmark.triangle": "warning",
    "exclamationmark.triangle.fill": "warning", "exclamationmark.circle": "alert",
    "info.circle": "info", "questionmark.circle": "help", "questionmark": "help",
    "checkmark.circle": "check-circle", "checkmark.seal": "check-circle", "checkmark.circle.fill": "done",
    "sparkle": "spark", "sun.max": "sun", "safari": "globe", "square.and.arrow.down": "save",
    "doc.text": "file", "doc.text.magnifyingglass": "file-search", "text.viewfinder": "file-search",
    "graduationcap": "study", "books.vertical": "books", "checklist": "list", "chart.bar": "chart",
    "chart.bar.xaxis": "chart", "cpu": "chip", "internaldrive": "drive",
    "externaldrive.badge.checkmark": "drive", "battery.75percent": "battery",
    "square.stack.3d.up": "stack", "text.cursor": "text-cursor", "plus.circle": "plus",
    "minus.circle": "minus", "binoculars.fill": "search",
}


def resolve(name: str) -> str:
    """The icon for a Harbor or SF Symbol name; an unknown name is a mistake, not a blank."""
    if name in ICONS:
        return name
    if name in SF:
        return SF[name]
    raise KeyError(f"no icon named {name!r}; add it to kit/icons.py")


def draw(cr, name: str, size: float, colour: tuple[float, float, float, float], weight: float = 1.5) -> None:
    """Draws the icon on a cairo context, from (0, 0) to (size, size)."""
    import math

    cr.save()
    cr.scale(size / 16, size / 16)
    cr.set_source_rgba(*colour)
    cr.set_line_width(weight)
    cr.set_line_cap(1)
    cr.set_line_join(1)
    for shape, *v in ICONS[resolve(name)]:
        cr.new_path()
        filled = False
        if shape in ("line", "poly", "fill"):
            cr.move_to(v[0], v[1])
            for x, y in zip(v[2::2], v[3::2]):
                cr.line_to(x, y)
            if shape != "line":
                cr.close_path()
            filled = shape == "fill"
        elif shape in ("circle", "dot", "disc-check"):
            cr.arc(v[0], v[1], v[2], 0, 2 * math.pi)
            filled = shape != "circle"
        elif shape == "arc":
            cr.arc(v[0], v[1], v[2], math.radians(v[3]), math.radians(v[4]))
        elif shape in ("rect", "block"):
            x, y, w, h, r = v
            for cx, cy, start in ((x + w - r, y + r, -90), (x + w - r, y + h - r, 0),
                                  (x + r, y + h - r, 90), (x + r, y + r, 180)):
                cr.arc(cx, cy, r, math.radians(start), math.radians(start + 90))
            cr.close_path()
            filled = shape == "block"
        elif shape == "curve":
            cr.move_to(v[0], v[1])
            for part in v[2:]:
                cr.curve_to(*part)
        elif shape == "gear":
            cx, cy, inner, outer, teeth = v
            step = math.pi / teeth
            for k in range(teeth):
                base = 2 * k * step
                for angle, radius in ((-0.62, inner), (-0.36, outer), (0.36, outer), (0.62, inner)):
                    a = base + angle * step
                    (cr.line_to if cr.has_current_point() else cr.move_to)(cx + radius * math.cos(a), cy + radius * math.sin(a))
            cr.close_path()
        elif shape == "rays":
            cx, cy, inner, outer, count = v
            for k in range(count):
                a = 2 * math.pi * k / count
                cr.move_to(cx + inner * math.cos(a), cy + inner * math.sin(a))
                cr.line_to(cx + outer * math.cos(a), cy + outer * math.sin(a))
        elif shape == "star4":
            cx, cy, r = v
            near = r * 0.16
            cr.move_to(cx, cy - r)
            for px, py in ((cx + r, cy), (cx, cy + r), (cx - r, cy), (cx, cy - r)):
                x0, y0 = cr.get_current_point()
                mx = cx + (near if x0 + px > 2 * cx else -near)
                my = cy + (near if y0 + py > 2 * cy else -near)
                cr.curve_to(mx, my, mx, my, px, py)
            cr.close_path()
            filled = True
        if filled:
            cr.fill()
        else:
            cr.stroke()
        if shape == "disc-check":
            cr.save()
            cr.set_operator(9)  # cairo's DEST_OUT: the tick is cut out of the disc
            cr.move_to(5.1, 8.2)
            cr.line_to(7.2, 10.3)
            cr.line_to(11, 5.9)
            cr.stroke()
            cr.restore()
    cr.restore()
