"""The day brief, the day plan, what's new, and what Harbor has learned, on Linux.

These read what Harbor already keeps. A source nobody connected is named as unknown in the
answer, so none of them waits for an account. The four that use learned routines are also
hidden while "Learn my routines" is off: behavior_tools.sync_availability keeps that switch,
as on a Mac, so it is not repeated here.
"""
from __future__ import annotations

AREA = "today"
TOOLS = {
    "daily_brief": (), "get_my_day_plan": (), "get_recent_activity": (), "collect_task_evidence": (),
    "search_coverage": (), "predict_my_day": (), "my_patterns": (), "correct_pattern": (), "describe_me": (),
}

BRIEF = "Brief and Day"
ROUTINES = "Learning your routines"


def tools() -> dict[str, str]:
    return dict.fromkeys(TOOLS, "")


def doctor() -> list[tuple[str, str, str]]:
    from service import behavior_switch
    if behavior_switch.enabled():
        learning = (ROUTINES, "ok", "On. Harbor learns from the accounts you connect.")
    elif not behavior_switch.setting_readable():
        learning = (ROUTINES, "limited", "Harbor can't read its settings file, so learning is off until it is fixed.")
    else:
        learning = (ROUTINES, "limited", "Off. Turn on “Learn my routines” in Harbor's Settings to use it.")
    return [(BRIEF, "ok", "Made from the accounts you connect."), learning]
