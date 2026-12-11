# harbor-wl-helper

A small native Wayland client for Harbor's Linux build, written in C. The Harbor service spawns it as a
child with pipes. It reports idle time (`ext-idle-notify-v1`), the frontmost application
(`wlr-foreign-toplevel-management` v3) and can hold idle off (`idle-inhibit`). Links only libwayland-client.

## Contract

Arguments: `--idle SECONDS` (1..86400, default 60), `--no-windows`.
Stdout, one JSON object per line, flushed:

    {"event":"ready","idle":true,"windows":true,"inhibit":true}   protocols the compositor offers
    {"event":"idle","after":60}      the person has been idle that long
    {"event":"active"}               and is back
    {"event":"front","app_id":"org.gnome.Nautilus"}   activated window changed; "" for none

Only `app_id` is reported, never a window title. Strings are escaped as JSON; invalid UTF-8 bytes become U+FFFD.
Stdin, one command per line: `inhibit on`, `inhibit off`, `quit`.
Exit 0 on `quit`, stdin EOF (so also when the program that started it dies) or the compositor closing. Exit 3 with one stderr line when there is
no Wayland display. If no protocol is offered it prints `ready` with all false and exits 0.
Idle uses `get_input_idle_notification` when the compositor offers version 2, so a video player
inhibiting idle does not hide that the person left; otherwise `get_idle_notification`. The first seat is used.

## Build

    make            # build/harbor-wl-helper; OUT=dir to change; needs gcc, wayland-scanner, libwayland-dev, wayland-protocols
    make check      # escaping test, needs only a C compiler

`ext-idle-notify-v1` and `idle-inhibit` come from the system `wayland-protocols`. The `ext-idle-notify-v1` copy
in `protocols/` (version 2) is used when the system one is older (Ubuntu 24.04 ships 1.34, version 1). The wlr
foreign-toplevel XML is vendored in `protocols/` with its licence header, upstream wlr-protocols; it is not MIT
but a permissive licence in the file's own header.

## Not proven

- It runs in CI under headless sway (`tests/linux/shell/check_wl_helper.py`), not yet on a real desktop.
- Compositors may ignore an idle inhibitor on a surface that is never mapped, which is what this creates.
- Behaviour on seat or global removal and with more than one seat is untested against a real compositor.
- GNOME does not offer these protocols; Harbor uses Mutter's D-Bus there instead.
