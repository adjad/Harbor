"""Harbor's reach into a Linux desktop: apps, windows, settings, clipboard, files, screen.

Every backend follows three rules:

- A program is run from an argument list and never through a shell; text the model wrote
  is one argument, or goes in on stdin.
- What this session can do is probed, not assumed. A tool with no working backend says
  what would make it work and is not offered (service/linux/features/{system,files,screen}.py).
- A change is read back where the desktop allows it, and reported as asked for, not as
  done, where it does not.

The service never imports `gi`. Work only the card can do (the clipboard on GNOME, reading
the document on screen) is asked of the shell through `shell.ask`.
"""
