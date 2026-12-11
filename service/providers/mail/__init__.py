"""Mail accounts Harbor reads and sends from itself (docs/linux/subsystems/mail.md).

Used on Linux, where there is no Apple Mail. On a Mac nothing here runs: `source()` is
service/gmail_source.py, as it always was.
"""
from __future__ import annotations


def source():
    """What the mail tools read linked accounts through: every provider on Linux
    (service/providers/mail/reader.py, the same functions), gmail_source on a Mac."""
    from service import hostplatform
    if hostplatform.IS_LINUX:
        from service.providers.mail import reader
        return reader
    from service import gmail_source
    return gmail_source
