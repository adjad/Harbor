"""What a cloud model gets while nobody is using Harbor. Settings, setup and the Brief all say it from
here, so they can't say different things. Standard library only.

Each claim is the service's own behaviour when a cloud model does everything
(remote_policy.cloud_everything_active). Change this when that changes:
- four builds a day unless the person picks the times, no such limit in quiet hours, and no model
  call between builds (brief_pace.automatic_plan, proactive/cycle.run_cycle's `light`);
- whole emails and chats (mail_gists), events, reminders and to-dos (proactive/judge);
- mail read one email at a time for reminders and facts (mail_memory/runner);
- event titles and routine facts, with "Learn my routines" on (behavior_switch.phraser_enabled).
Closing the window doesn't stop it; quitting Harbor from its tray icon does, until Harbor starts again
(tests/test_linux_quit_stops_background.py: the service's stop ends the cycles and a Daily Summary under
way, and a service that won't stop is ended). Turning off Everything takes effect only when Harbor
restarts (config.cloud_provider_settings' restart_required), so until then the Brief says so (until_restart).
"""
from __future__ import annotations


def in_background(name: str) -> str:
    """`name`: the provider, as the person knows it."""
    return (f"This goes on while Harbor's window is closed. Usually about four times a day, and in your quiet hours "
            f"whenever something new arrives, {name} gets your recent emails and chats, the names in them, the titles "
            f"and times of your events and reminders, and your to-dos, to prepare your Brief. In between, it gets your "
            f"emails one at a time, going back up to 200 days, so Harbor can find reminders and facts about you in "
            f"them. With Learn my routines on, it also gets event titles and facts about your routines. This "
            f"background work uses {name} only with Everything on. Closing the window doesn't stop it; quitting "
            f"Harbor from its tray icon does, until Harbor starts again. To stop it, turn off Everything in "
            f"Settings › Models and restart Harbor.")


def until_restart(name: str) -> str:
    """Everything turned off, while the running service still sends to `name` until it restarts."""
    return (f"Everything is turned off, but until Harbor restarts, {name} still gets your recent emails and chats, "
            f"your events, reminders and to-dos, and your emails one at a time while Harbor's window is closed. "
            f"To stop it now, quit Harbor from its tray icon and start it again.")
