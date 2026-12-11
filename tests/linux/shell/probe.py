
import builtins, os, sys, time
from pathlib import Path
R = Path(__file__).resolve().parents[3]; sys.path.insert(0, str(R / "linux"))
builtins.PROBE = int(sys.argv[1])
T0 = time.monotonic()
import gi
gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk
from harbor_shell.kit import shot, theme, widgets as w
from harbor_shell.kit.fake import FakeContext
from harbor_shell.pages.ask import PAGE, preview
Gtk.init_check(); look = theme.install(portal=False); look.set(reduced_motion=True)
t = lambda: round((time.monotonic() - T0) * 1000)
def walk(x):
    yield x
    c = x.get_first_child()
    while c: yield from walk(c); c = c.get_next_sibling()
def has(view): return any(isinstance(x, Gtk.Label) and x.get_mapped() and "due this week" in x.get_text() for x in walk(view.talk))
for n in range(2):
    ctx = FakeContext(PAGE); preview._ready(ctx)
    made = PAGE.build(ctx)
    win = Gtk.Window(child=w.Pinned(w.vbox(made, css="harbor h-surface"), 640), decorated=False)
    a = t(); win.present(); ctx.show(); b = t()
    clock = win.get_frame_clock(); began = [0]; frames = []
    clock.connect("before-paint", lambda *_: began.__setitem__(0, t())); clock.connect("after-paint", lambda *_: frames.append(t() - began[0]))
    shot.settle(150); c = t()
    btn = next(x for x in walk(made) if isinstance(x, Gtk.Button) and getattr(x, "text_label", None) and x.text_label.get_label() == "What's due this week?")
    btn.emit("clicked"); p = t()
    while not has(made) and t() - p < 10000: GLib.MainContext.default().iteration(True)
    s = t(); shot.settle(300)
    print(f"window {n}: startup {a}, present {b-a}, settle(150) took {c-b}, shown after {s-p} ms, renderer {type(win.get_renderer()).__name__}, frames {frames}", flush=True)
    win.destroy()
