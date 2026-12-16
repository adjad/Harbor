"""Where Harbor gets personal data on Linux, inside the service.

On a Mac the app reads Calendar, Reminders and Notes and posts them here. On Linux
there is no app holding Apple's permissions, so one package per kind of data reads
and writes the person's own accounts and folders, and hands what it read to the same
functions the Mac's posts reach (``ingest.py``). Brief, Day, search and the tools keep
reading the same stores and receipts. The account providers here: mail, contacts,
calendar, tasks, notes, messages.

Nothing here runs on a Mac.
"""
