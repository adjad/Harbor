"""Contacts Harbor reads and writes itself (docs/linux/subsystems/messages-contacts-phone.md).

Used on Linux, where there is no Apple Contacts. Every source (Harbor's own cards, CardDAV, Google,
a vCard folder) is read into `Person` rows; service/providers/contacts/sync.py unions them into the
snapshot the message and mail tools already read (service/tools/imessage_tools.apply_contacts_sync).
Nothing here runs on a Mac.
"""
