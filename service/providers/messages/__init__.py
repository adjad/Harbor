"""Texts on Linux, through KDE Connect and an Android phone (docs/linux/subsystems/
messages-contacts-phone.md).

  numbers.py     phone numbers: one form for matching, one for dialing
  feed.py        texts -> the same V2 and V3 lines the Mac reader posts
  kdeconnect.py  the D-Bus calls to KDE Connect, and nothing else
  source.py      reads while a phone is connected here, and publishes the feed
  send.py        carries out send_message
  attachments.py texted files, fetched from the phone only when asked for
  setup.py       the "phone" entry in Settings

IMPORTANT rules:
- Nothing is asked of KDE Connect until the person connects a phone in Harbor. Pairing the
  phone with KDE Connect alone turns nothing on.
- KDE Connect never says whether a text arrived, so no text is ever reported as delivered.
  "sent" needs the phone's own copy of it; anything less is unknown and never sent again.
"""
