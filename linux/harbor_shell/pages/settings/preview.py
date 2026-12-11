"""Invented scenes for Settings (kit/preview.py)."""
from __future__ import annotations

from .scenes import short, whole

HOURS = {"working": {"start_minute": 540, "end_minute": 1020, "days": [0, 1, 2, 3, 4]},
         "quiet": {"start_minute": 1320, "end_minute": 480}, "offer_moves": True, "is_set": True,
         "brief_times": None, "max_brief_times": 8}


def _general(ctx):
    ctx.api.reply("GET", "/voice/voices", {
        "voices": [{"id": "amy", "name": "Amy", "language": "en-GB", "installed": True}],
        "voice": "auto", "using": "amy", "rate": 1.0, "replies": "afterVoice"})


def general(ctx):
    _general(ctx)


def general_gnome(ctx):
    """GNOME with its extension offered, no voice, and one hotkey another app already has."""
    ctx.api.reply("GET", "/voice/voices", {"detail": "Not Found"}, 404)
    ctx.shell.gnome = {"offered": True, "installed": False, "enabled": False, "needs_logout": False}
    ctx.shell.keys[0].update(state="failed", detail="Another app uses them.")
    ctx.shell.keys[1].update(state="manual", detail="")


def _brief(ctx, act: bool = False):
    ctx.save_setting("harbor.quickSettings.section", "brief")
    ctx.api.reply("GET", "/assistant/summary_schedule", {"times": {"morning": 8, "evening": 20}})
    ctx.api.reply("GET", "/assistant/hours", HOURS)
    ctx.api.reply("GET", "/assistant/proactive/act", {
        "enabled": act, "new_short": [], "note": "", "does_short": [
            "Also adds them from texts, group chats and verified emails", "Holds time on your Day for work due soon"]})
    ctx.api.reply("GET", "/profile", {"profile": {"tone": "gentle", "detail": "thorough"}})
    ctx.api.reply("GET", "/linux/capabilities", {"tools": {}, "checks": []})


def brief(ctx):
    _brief(ctx)


def brief_act(ctx):
    _brief(ctx)
    return lambda page: page.model.act(("brief_act",), True)


def advanced(ctx):
    ctx.save_setting("harbor.quickSettings.section", "advanced")
    ctx.api.reply("GET", "/settings/advanced", {"sampling": {"temperature": 0.7, "top_p": None, "top_k": None}})
    ctx.api.reply("GET", "/skills", {"skills": [{"name": "humanizer", "enabled": True}]})
    ctx.api.reply("GET", "/assistant/mail/drafted-line", {"enabled": False})
    ctx.api.reply("GET", "/memory_saver", {"applies": False})
    return lambda page: page.model.act(("more", "advanced_words"), True)


SCENES = {**whole({"general": general, "general-gnome": general_gnome, "brief": brief, "brief-act": brief_act,
                   "advanced": advanced}), "brief-short": short(brief)}
