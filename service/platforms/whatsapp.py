"""WhatsApp adapter: STUB until the WhatsApp builder replaces this file.

The real one reads the WhatsApp Mac app's local store from Swift
(WhatsAppReader.swift, Full Disk Access) and receives V3-style records on
POST /platforms/whatsapp/sync; it sends through the app (WhatsAppSender.swift)
by asking the Swift app over the outbox (event type "send_whatsapp").
Contract: service/platforms/base.py and docs/platforms.md.
"""
from __future__ import annotations

from service.platforms.base import AdapterStatus, Capabilities, PlatformAdapter, Setup


class WhatsAppAdapter(PlatformAdapter):
    id = "whatsapp"
    label = "WhatsApp"
    capabilities = Capabilities(can_read=True, can_send=True, has_channels=True,
                                delegate=False, native_reader=True)
    setup = Setup(kind="full_disk_access", steps=(
        "Install WhatsApp for Mac and sign in.",
        "Give Harbor Full Disk Access in System Settings › Privacy & Security.",
        "Pick the chats Harbor may read below.",
    ))

    def status(self) -> AdapterStatus:
        return AdapterStatus(detail="WhatsApp isn't available in this build yet.")


ADAPTER = WhatsAppAdapter()
