"""The browser link on Linux: Harbor's extension for Chromium-family browsers and Firefox,
over a sealed loopback connection. Threat notes and design: docs/linux/BROWSER_LINK.md.

    wire.py      the cryptography, with no socket
    pairings.py  who is paired, and the keys
    listener.py  the port, pairing and live connections

IMPORTANT: no port is open until the person starts pairing a browser, or has paired one.
"""
