"""Settings › General, Brief and Advanced, and the page that holds the sections."""
import json
import stat

import pytest

from tests.linux.pages.fakes import FakeContext, check_words, press, said, type_in
from harbor_shell.pages.settings import spec
from harbor_shell.pages.settings.advanced import AdvancedPart
from harbor_shell.pages.settings.brief import ACT_WORDS, BriefPart, clock, step, suggested_times
from harbor_shell.pages.settings.general import GeneralPart, chosen_tabs
from harbor_shell.pages.settings.model import SettingsModel

VOICES = {"voices": [{"id": "k-amy", "name": "Amy", "language": "en-GB", "installed": True},
                     {"id": "k-amy2", "name": "Amy", "language": "en-US", "installed": True},
                     {"id": "k-lee", "name": "Lee", "language": "en-US", "installed": False}],
          "voice": "auto", "using": "k-amy", "rate": 1.0, "replies": "afterVoice"}
HOURS = {"working": {"start_minute": 540, "end_minute": 1020, "days": [0, 1, 2, 3, 4]},
         "quiet": {"start_minute": 1320, "end_minute": 480}, "offer_moves": True, "is_set": True,
         "brief_times": None, "max_brief_times": 8}
ACT = {"enabled": False, "asked": False, "does_short": list(ACT_WORDS)[:2] + list(ACT_WORDS)[4:],
       "agreed_short": [], "new_short": [], "note": ""}
TEXT = {"enabled": False, "handle": "", "kinds": {"reminders": True, "deadlines": True, "events": True,
                                                "urgent": True},
        "sent_today": 0, "daily_cap": 10, "last_test": None}
PHONE = "+1 555 010 0199"
CAN_TEXT = {"tools": {"send_message": {"available": True, "reason": ""}}, "checks": []}
BRIEF = {"GET /assistant/summary_schedule": {"times": {"morning": 8, "evening": 20}},
         "GET /assistant/hours": HOURS, "GET /assistant/proactive/act": ACT,
         "GET /profile": {"profile": {"tone": "gentle", "detail": "thorough"}},
         "GET /linux/capabilities": {"tools": {}, "checks": []}}
ADVANCED = {"GET /settings/advanced": {"sampling": {"temperature": 0.7, "top_p": None, "top_k": None},
                                       "limits": {"temperature": [0, 2], "top_p": [0, 1], "top_k": [0, 1000]}},
            "GET /skills": {"skills": [{"name": "humanizer", "enabled": True}]},
            "GET /assistant/mail/drafted-line": {"enabled": False},
            "GET /memory_saver": {"save_memory": False, "applies": True}}


def shown(kind, routes=None, set_up=None, **more):
    ctx = FakeContext(routes)
    if set_up:
        set_up(ctx)
    part = kind(ctx, **more)
    part.load()
    return ctx, part


def brief(**routes):
    return shown(BriefPart, {**BRIEF, **routes}, h24=False, zone="Europe/Paris")


def texting(**text):
    return brief(**{"GET /linux/capabilities": CAN_TEXT, "GET /assistant/text-me": {**TEXT, **text}})


def advanced(**routes):
    ctx, part = shown(AdvancedPart, {**ADVANCED, **routes})
    part.act(("more", "advanced_words"), True)
    return ctx, part


def control(part, verb, *args):
    return spec.find(part.view(), verb, *args)


def last(ctx, method="", path=""):
    return [body for m, p, body in ctx.sent if m == (method or m) and p.startswith(path)][-1]


# --- the page -------------------------------------------------------------------------------

class Section(spec.Model):
    def __init__(self, ctx, name):
        super().__init__(ctx)
        self.name, self.loads, self.left = name, 0, 0

    def blocks(self): return (spec.Text(f"This is {self.name}"),)
    def load(self): self.loads += 1
    def leave(self): self.left += 1


def settings(**kept):
    ctx, made = FakeContext(), {}
    ctx.settings.update(kept)

    def maker(name):
        return lambda c: made.setdefault(name, Section(c, name))
    names = ("general", "brief", "models", "privacy", "advanced")
    return ctx, SettingsModel(ctx, {name: maker(name) for name in names}), made


def test_a_section_is_made_when_opened_and_read_again_on_every_show():
    ctx, model, made = settings()
    assert not made
    ctx.show()
    assert list(made) == ["general"] and "This is general" in said(model)
    press(model, "section", value="privacy")
    assert "This is privacy" in said(model) and made["general"].left == 1
    ctx.hide()
    ctx.show()
    assert (made["privacy"].loads, made["privacy"].left, made["general"].loads) == (2, 1, 1)
    check_words(model)


def test_other_pages_open_settings_at_a_section_and_it_is_remembered():
    ctx, model, made = settings()
    ctx.show(section="models")
    assert model.section == "models" and list(made) == ["models"]
    model.open_at("nowhere")
    assert model.section == "models"
    model.open_at("advanced")
    assert made["advanced"].loads == 1
    assert settings(**ctx.settings)[1].section == "advanced"


def test_changing_section_drops_a_question():
    ctx, model, _ = settings()
    ctx.show()
    model.act(("ask", "brief_act"))
    model.open_at("brief")
    assert model.asking == ""


def test_my_sections_work_inside_the_page():
    ctx = FakeContext({**BRIEF, **ADVANCED})
    model = SettingsModel(ctx)
    ctx.show()
    for section in ("general", "brief", "advanced"):
        model.open_at(section)
        check_words(model)
    press(model, "advanced_mark", value=True)
    assert ("PUT", "/assistant/mail/drafted-line", {"enabled": True}) in ctx.sent


# --- changing one setting --------------------------------------------------------------------

def test_quick_presses_go_one_at_a_time_and_the_last_one_wins():
    ctx, part = brief(**{"PATCH /assistant/hours": lambda body: {**HOURS, **body}})
    ctx.slow = True
    for _ in range(3):
        press(part, "brief_moves", value=not control(part, "brief_moves").on)
    assert len([s for s in ctx.sent if s[0] == "PATCH"]) == 1
    assert control(part, "brief_moves").on is False
    ctx.answer()
    ctx.answer()
    assert [s[2] for s in ctx.sent if s[0] == "PATCH"] == [{"offer_moves": False}] * 2
    assert control(part, "brief_moves").on is False


def test_a_refusal_puts_back_what_the_service_last_confirmed():
    answers = [HOURS | {"offer_moves": False}, (422, {"detail": "Not now, sorry."})]
    ctx, part = brief(**{"PATCH /assistant/hours": lambda _b: answers.pop(0)})
    ctx.slow = True
    press(part, "brief_moves", value=False)
    press(part, "brief_moves", value=True)
    ctx.answer()
    ctx.answer()
    assert control(part, "brief_moves").on is False and "Not now, sorry." in said(part)


def test_a_read_that_set_out_before_a_change_is_dropped():
    ctx, part = brief(**{"PUT /assistant/proactive/act": {**ACT, "enabled": False}})
    ctx.routes["GET /assistant/proactive/act"] = {**ACT, "enabled": True}
    part.load()
    ctx.slow = True
    part.load()
    old, ctx.waiting = ctx.waiting, []
    press(part, "brief_act", value=False)
    ctx.answer()
    for answer in old:
        answer()
    assert control(part, "brief_act").on is False


# --- general ---------------------------------------------------------------------------------

def test_general_rows_come_from_the_shell():
    ctx, part = shown(GeneralPart)
    text = said(part)
    assert "Harbor opens at the top of the screen." in text
    assert "Space" in text and "Ask by voice" in text
    assert "GNOME extension" not in text and "Read answers aloud" not in text
    check_words(part)


def test_login_switch_goes_back_with_the_reason():
    ctx, part = shown(GeneralPart)
    press(part, "general_login", value=True)
    assert ctx.shell.starts_at_login and control(part, "general_login").on
    ctx.shell.problem = "Add this line to your desktop's settings: exec harbor"
    press(part, "general_login", value=False)
    assert control(part, "general_login").on and "exec harbor" in said(part)


def test_changing_a_key_shows_a_failed_one_as_failed():
    ctx, part = shown(GeneralPart)
    ctx.shell.keys[0].update(state="failed", detail="Another app uses them.")
    press(part, "general_key", "ask")
    assert ctx.shell.asked_keys == ["ask"]
    assert "These keys didn't work. Another app uses them." in said(part)


def test_a_key_that_is_set_by_hand_can_be_copied():
    line = "bindsym Mod4+space exec harbor ask"
    ctx, part = shown(GeneralPart, set_up=lambda c: c.shell.keys[0].update(state="manual", detail=line))
    press(part, "general_copy_key", "ask")
    assert ctx.copied == [line] and line in said(part)


def test_extension_is_offered_then_asks_to_log_out():
    ctx, part = shown(GeneralPart, set_up=lambda c: c.shell.gnome.update(offered=True))
    ctx.shell.problem = "The files couldn't be copied."
    press(part, "general_extension")
    assert "The files couldn't be copied." in said(part)
    ctx.shell.problem = ""
    press(part, "general_extension")
    assert "Log out and back in" in said(part) and "couldn't be copied" not in said(part)
    assert control(part, "general_extension") is None


@pytest.mark.parametrize("state", [dict(enabled=True), dict(needs_logout=True), dict(enabled=False)])
def test_an_installed_extension_can_be_removed_and_added_again(state):
    ctx, part = shown(GeneralPart, set_up=lambda c: c.shell.gnome.update(offered=True, installed=True, **state))
    ctx.shell.problem = "GNOME didn't let it go. Log out and back in, then try again."
    press(part, "general_extension_remove")
    assert ctx.shell.problem in said(part) and control(part, "general_extension_remove") is not None
    ctx.shell.problem = ""
    press(part, "general_extension_remove")
    assert ctx.shell.gnome["installed"] is False and control(part, "general_extension_remove") is None
    assert "didn't let it go" not in said(part) and "Log out" not in said(part)
    assert control(part, "general_extension") is not None          # Install, to add it again
    seconds, reread = ctx.timers[-1]
    assert seconds >= 1.0 and "in a window of its own" not in said(part)
    reread()
    assert "Harbor opens in a window of its own." in said(part)
    press(part, "general_extension")
    assert "Log out and back in" in said(part)


def test_an_extension_that_is_not_installed_has_nothing_to_remove():
    _ctx, part = shown(GeneralPart, set_up=lambda c: c.shell.gnome.update(offered=True))
    assert control(part, "general_extension") is not None and control(part, "general_extension_remove") is None


def test_tabs_keep_to_two_and_none_is_a_choice():
    assert chosen_tabs(None) == ("meet", "study") and chosen_tabs([]) == ()
    assert chosen_tabs(["ideate", "gone", "ideate", "study", "meet"]) == ("ideate", "study")
    ctx, part = shown(GeneralPart)
    press(part, "general_tab", value="ideate")
    assert "Remove one to add Ideate." in said(part) and not ctx.settings
    press(part, "general_tab", value="meet")
    press(part, "general_tab", value="ideate")
    assert ctx.settings["harbor.wildcardTabs"] == ["study", "ideate"]
    press(part, "general_ideate", value="sketch")
    assert ctx.settings["harbor.ideate.kind"] == "sketch"
    press(part, "general_tab", value="study")
    press(part, "general_tab", value="ideate")
    assert ctx.settings["harbor.wildcardTabs"] == [] and "None added yet." in said(part)
    assert control(part, "general_ideate") is None


@pytest.mark.parametrize("rung, extension", [("layer-shell", False), ("x11", False), ("window", True)])
def test_there_is_no_top_edge_to_open_from_and_an_old_choice_is_ignored(rung, extension):
    ctx = FakeContext()
    ctx.settings["edgePush"] = True     # saved by an older Harbor
    ctx.shell.rung = {"rung": rung, "sentence": "How it opens."}
    ctx.shell.extension = lambda: {"offered": True, "installed": extension, "enabled": extension, "needs_logout": False}
    part = GeneralPart(ctx)
    part.load()
    assert control(part, "general_edge") is None and not hasattr(part, "do_general_edge")
    assert ctx.settings["edgePush"] is True, "left as it was, and read by nothing"


def test_text_size_is_kept_as_a_number():
    ctx, part = shown(GeneralPart)
    press(part, "general_text_size", value="1.15")
    assert ctx.settings["textSize"] == 1.15 and control(part, "general_text_size").chosen == "1.15"


def test_voice_rows_and_choices():
    saved = dict(VOICES)
    ctx, part = shown(GeneralPart, {"GET /voice/voices": VOICES,
                                    "POST /voice/settings": lambda b: saved.update(b) or dict(saved)})
    options = dict(control(part, "general_voice").options)
    assert options["auto"] == "Automatic · Amy" and options["k-amy2"] == "Amy · US" and "k-lee" not in options
    press(part, "general_rate", value="1.3")
    press(part, "general_voice", value="k-amy2")
    assert control(part, "general_rate").chosen == "1.3" and control(part, "general_voice").chosen == "k-amy2"
    check_words(part)


def test_a_sample_can_be_stopped_and_leaving_stops_only_the_sample():
    ctx, part = shown(GeneralPart, {"GET /voice/voices": VOICES, "POST /voice/sample": {}})
    press(part, "general_sample")
    ctx.events.send("speaking", {"speaking": {"id": "s1"}})
    assert "Stop" in said(part)
    part.leave()
    assert ctx.sent[-1][1] == "/voice/speak/stop"
    ctx.events.send("speaking", {"speaking": {"id": "an answer"}})
    sent = len(ctx.sent)
    part.leave()
    assert len(ctx.sent) == sent


def test_a_sample_that_fails_says_why():
    ctx, part = shown(GeneralPart, {"GET /voice/voices": VOICES,
                                    "POST /voice/sample": (409, {"detail": "The sound device is busy."})})
    press(part, "general_sample")
    assert "The sound device is busy." in said(part) and "Hear it" in said(part)


def test_about_links_open_outside():
    ctx, part = shown(GeneralPart)
    part.act(("more", "general_policies"), True)
    for name in ("SUPPORT", "PRIVACY", "TERMS", "THIRD_PARTY_NOTICES"):
        press(part, "open_link", f"https://github.com/adjad/Harbor/blob/main/{name}.md")
    assert len(ctx.uris) == 4


# --- brief -----------------------------------------------------------------------------------

def test_clock_words_and_steps():
    assert [clock(m, False) for m in (0, 540, 720, 1050)] == ["Midnight", "9 AM", "Noon", "5:30 PM"]
    assert clock(1050, True) == "17:30"
    assert step(540, 1, 0, 1410, 1020) == 570 and step(555, -1, 0, 1410, 1020) == 540
    assert step(990, 1, 0, 1410, 1020) == 1050          # over the other end
    assert step(0, -1, 0, 1410, 1020) is None
    assert suggested_times(540, 1020) == [540, 720, 840, 1020]


def test_brief_shows_every_setting():
    ctx, part = brief()
    text = said(part)
    for words in ("About 4 times a day, 9 AM to 5 PM.", "Working hours", "10 PM", "Calm and kind"):
        assert words in text
    assert "Text me" not in text
    check_words(part)


def test_a_row_that_could_not_be_read_offers_another_try():
    ctx, part = brief(**{"GET /assistant/hours": (0, None)})
    assert spec.OFFLINE in said(part)
    ctx.routes["GET /assistant/hours"] = HOURS
    press(part, "brief_again", "hours")
    assert "About 4 times a day" in said(part)


def test_summary_times_are_sent_together():
    ctx, part = brief(**{"POST /assistant/summary_schedule": lambda b: b})
    press(part, "brief_summary", "morning", value="7")
    assert last(ctx, "POST") == {"times": {"morning": 7, "evening": 20}}
    assert control(part, "brief_summary", "morning").chosen == "7"


def test_brief_times_start_from_the_usual_day_and_keep_to_the_limits():
    ctx, part = brief(**{"PATCH /assistant/hours": lambda b: {**HOURS, **b}})
    press(part, "brief_updates", value="choose")
    assert last(ctx, "PATCH") == {"brief_times": [540, 720, 840, 1020]}
    assert "At 9 AM, Noon, 2 PM and 5 PM." in said(part)
    for minute in (0, 60, 120, 180):
        press(part, "brief_time", value=str(minute))
    sent = len(ctx.sent)
    press(part, "brief_time", value="240")
    assert len(ctx.sent) == sent and "That's the most for a day." in said(part)
    press(part, "brief_updates", value="auto")
    assert last(ctx, "PATCH") == {"brief_times": []} and "About 4 times a day" in said(part)


def test_the_last_brief_time_stays():
    ctx, part = brief(**{"GET /assistant/hours": {**HOURS, "brief_times": [555]}})
    press(part, "brief_time", value="555")
    assert "Keep at least one time" in said(part) and "9:15 AM" in said(part)


def test_working_hours_send_the_window_days_and_time_zone():
    ctx, part = brief(**{"PATCH /assistant/hours": lambda b: {**HOURS, **b}})
    press(part, "brief_window", "working", "start", 570)
    press(part, "brief_day", value="4")
    assert last(ctx, "PATCH") == {"working": {"start_minute": 570, "end_minute": 1020, "days": [0, 1, 2, 3]},
                                  "timezone": "Europe/Paris"}


def test_one_working_day_stays():
    ctx, part = brief(**{"GET /assistant/hours": {**HOURS, "working": {**HOURS["working"], "days": [2]}}})
    press(part, "brief_day", value="2")
    assert "Keep at least one working day." in said(part)


def test_quiet_hours_off_and_back_keeps_the_times():
    saved = {**HOURS, "quiet": {"start_minute": 1380, "end_minute": 420}}
    ctx, part = brief(**{"GET /assistant/hours": saved, "PATCH /assistant/hours": lambda b: {**saved, **b}})
    press(part, "brief_quiet", value=False)
    assert last(ctx, "PATCH") == {"quiet": {"start_minute": 0, "end_minute": 0}}
    assert "Harbor may notify you at any time." in said(part) and "Quiet from" not in said(part)
    press(part, "brief_quiet", value=True)
    assert last(ctx, "PATCH") == {"quiet": {"start_minute": 1380, "end_minute": 420}}


def test_acting_asks_first_and_a_refusal_shows_why():
    refusal = (403, {"detail": "Only the Harbor app can turn this on."})
    ctx, part = brief(**{"PUT /assistant/proactive/act": refusal})
    press(part, "brief_act", value=True)
    text = said(part)
    assert "your contacts' texts, group chats" in text and "never sends, replies, deletes or pays" in text
    assert not [s for s in ctx.sent if s[0] == "PUT"]
    check_words(part)
    press(part, "brief_act_yes", False)
    assert last(ctx, "PUT") == {"enabled": True}
    assert control(part, "brief_act").on is False and "Only the Harbor app can turn this on." in said(part)


def test_acting_goes_off_without_a_question_and_new_things_need_their_own_yes():
    on = {**ACT, "enabled": True, "new_short": [list(ACT_WORDS)[4], "Waters the plants"]}
    ctx, part = brief(**{"GET /assistant/proactive/act": on,
                         "PUT /assistant/proactive/act": {**on, "new_short": []}})
    press(part, "ask", "brief_act_new")
    assert "Waters the plants" in said(part) and "group chats" not in said(part)
    press(part, "brief_act_yes", True)
    assert last(ctx, "PUT") == {"enabled": True, "only_new": True} and "can do more now" not in said(part)
    press(part, "brief_act", value=False)
    assert last(ctx, "PUT") == {"enabled": False}


def test_the_lines_this_page_rewords_are_the_services_own():
    from service.proactive import acting
    assert set(acting.SHORT.values()) <= set(ACT_WORDS)


def test_tone_and_length_are_sent_together():
    ctx, part = brief(**{"PATCH /profile": lambda b: {"profile": b}})
    press(part, "brief_manner", "tone", value="direct")
    press(part, "brief_manner", "detail", value="short")
    assert last(ctx, "PATCH") == {"tone": "direct", "detail": "short"}
    assert "The answer first." in said(part)


def test_text_me_waits_for_a_number_then_saves_it():
    ctx, part = texting()
    ctx.routes["PUT /assistant/text-me"] = lambda b: {**TEXT, **b}
    press(part, "brief_text", value=True)
    assert "press Save and turn on" in said(part) and not [s for s in ctx.sent if s[0] == "PUT"]
    type_in(part, "brief_phone", "sam@example.test")
    press(part, "brief_phone_save")
    assert "doesn't look right" in said(part) and not [s for s in ctx.sent if s[0] == "PUT"]
    type_in(part, "brief_phone", PHONE)
    press(part, "brief_phone_save")
    assert last(ctx, "PUT") == {"enabled": True, "handle": "+15550100199", "kinds": TEXT["kinds"]}
    assert "Saved. Texts go to +15550100199." in said(part) and "Urgent mail and texts" in said(part)
    check_words(part)


def test_reading_text_me_again_never_replaces_a_number_being_typed():
    ctx, part = texting(enabled=True, handle="+15550100199")
    type_in(part, "brief_phone", "+1 555 010 01")
    part.load()
    assert part.draft("brief_phone") == "+1 555 010 01"


def test_a_test_text_asks_then_is_followed_to_its_end():
    ctx, part = texting(enabled=True, handle="+15550100199")
    ctx.routes["POST /assistant/text-me/test"] = {"queued": True, "key": "t1"}
    press(part, "ask", "brief_test")
    assert "One text goes to +15550100199." in said(part)
    assert not [s for s in ctx.sent if s[0] == "POST"]
    press(part, "brief_test_send")
    assert "on its way" in said(part)
    ctx.tick()
    assert ctx.timers
    ctx.routes["GET /assistant/text-me"] = {**TEXT, "enabled": True, "handle": "+15550100199",
                                           "last_test": {"key": "t1", "state": "sent", "reason": ""}}
    ctx.tick()
    assert "Test text sent." in said(part) and not ctx.timers


def test_following_a_test_text_gives_up_and_stops_when_left():
    ctx, part = texting(enabled=True, handle="+15550100199")
    ctx.routes["POST /assistant/text-me/test"] = {"queued": True, "key": "t1"}
    part.act(("brief_test_send",))
    part.leave()
    assert not ctx.timers and "on its way" not in said(part)
    part.act(("brief_test_send",))
    for _ in range(19):
        ctx.tick()
    assert "hasn't gone yet" in said(part) and not ctx.timers


# --- advanced --------------------------------------------------------------------------------

def test_advanced_shows_what_applies():
    ctx, part = advanced()
    assert part.draft("advanced_temperature") == "0.7" and "Save memory" in said(part)
    check_words(part)
    ctx, part = shown(AdvancedPart, {"GET /memory_saver": {"save_memory": True, "applies": False}})
    assert "Save memory" not in said(part) and "Write more like a person" not in said(part)
    press(part, "go", "learned")
    assert ctx.pages == [("learned", {})]


def test_sampling_is_checked_here_then_saved():
    ctx, part = advanced()
    ctx.routes["POST /settings/advanced"] = lambda b: b
    for key, text in (("temperature", "nan"), ("top_p", "0"), ("top_k", "4.5")):
        type_in(part, f"advanced_{key}", text)
    press(part, "advanced_sampling")
    text = said(part)
    assert "Type a number from 0 to 2." in text and "above 0, up to 1" in text and "a whole number" in text
    assert not [s for s in ctx.sent if s[0] == "POST"]
    for key, words in (("temperature", "0,4"), ("top_p", ""), ("top_k", "40")):
        type_in(part, f"advanced_{key}", words)
    press(part, "advanced_sampling")
    assert last(ctx, "POST") == {"sampling": {"temperature": 0.4, "top_p": None, "top_k": 40}}
    assert part.draft("advanced_temperature") == "0.4"
    press(part, "advanced_sampling_reset")
    assert last(ctx, "POST") == {"sampling": {"temperature": None, "top_p": None, "top_k": None}}
    assert part.draft("advanced_temperature") == ""


def test_a_refused_save_keeps_what_was_typed():
    ctx, part = advanced(**{"POST /settings/advanced": (400, {"detail": "Temperature must be lower."})})
    type_in(part, "advanced_temperature", "1.9")
    press(part, "advanced_sampling")
    assert "Temperature must be lower." in said(part) and part.draft("advanced_temperature") == "1.9"
    part.load()
    assert part.draft("advanced_temperature") == "1.9"


def test_reply_switches():
    ctx, part = advanced(**{"POST /skills/humanizer/enable": {"ok": False},
                            "PUT /assistant/mail/drafted-line": {"enabled": True}})
    press(part, "advanced_humanizer", value=False)
    assert control(part, "advanced_humanizer").on and "That didn't work." in said(part)
    press(part, "advanced_mark", value=True)
    assert control(part, "advanced_mark").on


CHATS = {"GET /chats": {"chats": [{"id": "c1", "title": "Plan a trip / May"}]},
         "GET /sessions/c1": {"ok": True, "session": {"id": "c1"}, "turns": [{"role": "user", "content": "Hi"}]}}


def test_a_chat_log_is_saved_for_this_person_only(tmp_path):
    ctx, part = advanced(**CHATS)
    press(part, "advanced_chats", value=True)
    assert "Look through it before you share it." in said(part)
    ctx.save_path = None
    press(part, "advanced_chat", "c1")
    assert "Saved" not in said(part) and control(part, "advanced_chat", "c1").enabled
    ctx.save_path = str(tmp_path / "log.json")
    press(part, "advanced_chat", "c1")
    assert json.loads((tmp_path / "log.json").read_text())["turns"][0]["content"] == "Hi"
    assert stat.S_IMODE((tmp_path / "log.json").stat().st_mode) == 0o600
    check_words(part)


def test_the_problem_report_has_no_chats(tmp_path):
    ctx, part = advanced(**CHATS, **{"GET /linux/capabilities": CAN_TEXT})
    ctx.save_path = str(tmp_path / "report.json")
    press(part, "advanced_report")
    report = json.loads((tmp_path / "report.json").read_text())
    assert report["surface"] == "layer-shell" and "turns" not in report
    assert not [s for s in ctx.sent if "/sessions" in s[1]]


@pytest.mark.parametrize("path, route, says", [
    ("missing/log.json", CAN_TEXT, "Choose another folder."), ("log.json", (0, None), spec.OFFLINE)])
def test_a_file_that_was_not_saved_says_so(tmp_path, path, route, says):
    ctx, part = advanced(**{"GET /linux/capabilities": route})
    ctx.save_path = str(tmp_path / path)
    press(part, "advanced_report")
    assert says in said(part) and not list(tmp_path.iterdir()) and control(part, "advanced_report").enabled


@pytest.mark.parametrize("asked, section", [
    ("accounts", "privacy"), ("calendar", "privacy"), ("reminders", "privacy"), ("notes", "privacy"),
    ("mail", "privacy"), ("privacy", "privacy"), ("models", "models"), ("gone", "general")])
def test_links_from_other_pages_open_the_right_section(asked, section):
    ctx = FakeContext()
    model = SettingsModel(ctx)
    ctx.show(section=asked)
    assert model.section == section
