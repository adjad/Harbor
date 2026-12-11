"""What a cloud model gets while nobody is using Harbor. Settings, setup and the Brief all say it from
here, so they can't say different things. Standard library only.

Each claim is the service's own behaviour when a cloud model does everything
(remote_policy.cloud_everything_active): four builds a day unless the person picks the times
(brief_pace), whole emails and chats (mail_gists), events, reminders and to-dos (proactive/judge),
and older mail read for reminders and facts (mail_memory/runner). Change this when those change.
"""
from __future__ import annotations


def in_background(name: str) -> str:
    """`name`: the provider, as the person knows it."""
    return (f"This goes on while Harbor's window is closed. Usually about four times a day, and in smaller checks in "
            f"between, {name} gets your recent emails and chats, the names in them, the titles of your events and "
            f"reminders, and your to-dos, to prepare your Brief. It also gets older emails, so Harbor can find "
            f"reminders and facts about you in them. That happens only with Everything on. To stop it, turn off "
            f"Everything in Settings › Models.")
