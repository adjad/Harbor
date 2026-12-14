"""The WhatsApp build switch (service/build_features.py): how a build decides,
and what a build without WhatsApp offers, accepts and keeps. The off state runs
in a child Python with a scratch Harbor home, because the platform list is
fixed when the service starts. Every name, id and message here is invented."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

# Nothing here touches Harbor's data folder in this process: the child below gets
# its own scratch HARBOR_HOME.
from service import build_features
from service.platforms import base

ROOT = Path(__file__).resolve().parents[1]


def mac_bundle(tmp_path: Path, info: object = None, *, plist: bool = True) -> Path:
    """A scratch Harbor.app layout; returns its Contents/Resources/backend/service.
    `info` is what the build wrote in build_features.json beside the service's modules."""
    contents = tmp_path / "Harbor.app" / "Contents"
    service = contents / "Resources" / "backend" / "service"
    service.mkdir(parents=True)
    if plist:
        (contents / "Info.plist").write_bytes(b"<plist/>")
    if isinstance(info, str):
        (service / build_features.FEATURES_FILE).write_text(info)
    elif info is not None:
        (service / build_features.FEATURES_FILE).write_text(json.dumps(info))
    return service


def test_a_source_checkout_has_whatsapp_unless_told_not_to(tmp_path):
    service = tmp_path / "checkout" / "service"
    service.mkdir(parents=True)
    assert build_features.packaged(service) is False
    assert build_features.decide_whatsapp(service, {}) is True
    assert build_features.decide_whatsapp(service, {"HARBOR_WHATSAPP": "1"}) is True
    assert build_features.decide_whatsapp(service, {"HARBOR_WHATSAPP": "0"}) is False
    assert build_features.decide_whatsapp(service, {"HARBOR_WHATSAPP": " 0 "}) is False


def test_the_browser_link_is_off_unless_a_build_asked_for_it(tmp_path):
    decide = build_features.decide_browser_link
    service = tmp_path / "checkout" / "service"
    service.mkdir(parents=True)
    assert decide(service, {}) is False and decide(service, {"HARBOR_BROWSER_LINK": "1"}) is True
    assert not any(decide(service, {"HARBOR_BROWSER_LINK": value}) for value in ("", "0", "yes", "true"))
    on = {"HARBOR_BROWSER_LINK": "1"}                       # ignored by every packaged build
    for number, (info, wanted) in enumerate([(None, False), ({}, False), ("not json", False), ([], False),
                                             ({"whatsapp": True}, False), ({"browser_link": "true"}, False),
                                             ({"browser_link": 1}, False), ({"browser_link": True}, True)]):
        assert decide(mac_bundle(tmp_path / str(number), info), on) is wanted, info


def test_the_browser_link_stays_off_when_deciding_fails(monkeypatch):
    def broken(*args, **kwargs):
        raise OSError("synthetic")
    monkeypatch.setattr(build_features, "decide_browser_link", broken)
    build_features.reset_for_tests()
    try:
        assert build_features.browser_link_enabled() is False
    finally:
        build_features.reset_for_tests()


def test_the_source_tree_carries_no_features_file():
    # Only a build writes it. A tracked copy would be packaged as it stands by a build that
    # copies the sources and does not write its own (the Linux package).
    assert not (ROOT / "service" / build_features.FEATURES_FILE).exists()
    tracked = subprocess.run(["git", "-C", str(ROOT), "ls-files", "--", "service/" + build_features.FEATURES_FILE],
                             text=True, capture_output=True, timeout=60)
    if tracked.returncode == 0:                      # not every test run has git or a checkout
        assert tracked.stdout.strip() == ""


def test_this_checkout_runs_with_whatsapp_on():
    if os.environ.get("HARBOR_WHATSAPP", "").strip() == "0":
        pytest.skip("run with HARBOR_WHATSAPP=0")
    from service.platforms import base
    assert build_features.packaged() is False
    assert build_features.whatsapp_enabled() is True
    assert base.PLATFORM_IDS == ("whatsapp", "slack", "discord")
    assert base.chat_app_names() == "WhatsApp, Slack or Discord"
    assert base.chat_app_names("and") == "WhatsApp, Slack and Discord"
    assert base.chat_app_labels() == ("WhatsApp", "Slack", "Discord")


@pytest.mark.parametrize("info, expected", [
    (None, False),                                   # no build_features.json at all (older builds too)
    ({"version": "0.0.0"}, False),                    # built without the flag
    ({"whatsapp": False}, False),
    ({"whatsapp": "true"}, False),                    # only a real true counts
    ({"whatsapp": 1}, False),
    ("{not json", False),                             # unreadable
    (["whatsapp"], False),
    ({"whatsapp": True}, True),
])
def test_a_packaged_mac_build_reads_only_its_own_features_file(tmp_path, info, expected):
    service = mac_bundle(tmp_path, info)
    assert build_features.packaged(service) is True
    assert build_features.decide_whatsapp(service, {}) is expected
    # The environment never changes a packaged build's answer.
    assert build_features.decide_whatsapp(service, {"HARBOR_WHATSAPP": "1"}) is expected
    assert build_features.decide_whatsapp(service, {"HARBOR_WHATSAPP": "0"}) is expected


def test_an_unreadable_features_file_is_off(tmp_path):
    service = mac_bundle(tmp_path, {"whatsapp": True})
    info = service / build_features.FEATURES_FILE
    info.unlink()
    info.mkdir()                                      # a folder where the file should be
    assert build_features.decide_whatsapp(service, {"HARBOR_WHATSAPP": "1"}) is False


def test_build_info_outside_the_backend_is_not_what_decides(tmp_path):
    # The app's build-info.json says the same thing, but the service never reads it for this.
    service = mac_bundle(tmp_path, {"whatsapp": False})
    (service.parents[1] / "build-info.json").write_text(json.dumps({"whatsapp": True}))
    assert build_features.decide_whatsapp(service, {}) is False
    other = mac_bundle(tmp_path / "second", None)
    (other.parents[1] / "build-info.json").write_text(json.dumps({"whatsapp": True}))
    assert build_features.decide_whatsapp(other, {}) is False


def test_a_packaged_build_opens_nothing_outside_its_backend_to_decide(tmp_path):
    # The build's relocated smoke fails when the packaged backend opens a file of the bundle
    # outside its own folder while it is imported, and this is read at import.
    service = mac_bundle(tmp_path, {"whatsapp": True})
    (service.parents[1] / "build-info.json").write_text(json.dumps({"whatsapp": True}))
    child = textwrap.dedent("""
        import json, os, sys
        from pathlib import Path
        from service import build_features
        opened = []
        watching = [False]
        def audit(event, args):
            if watching[0] and event in ("open", "os.listdir", "os.scandir") and isinstance(args[0], (str, bytes, os.PathLike)):
                opened.append(os.fsdecode(args[0]))
        sys.addaudithook(audit)
        watching[0] = True
        answer = build_features.decide_whatsapp(Path(sys.argv[1]), {})
        watching[0] = False
        print(json.dumps({"answer": answer, "opened": opened}))
    """)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("HARBOR_", "MOE_"))}
    env.update({"PYTHONPATH": str(ROOT), "PYTHONDONTWRITEBYTECODE": "1", "HARBOR_HOME": str(tmp_path / "home")})
    done = subprocess.run([sys.executable, "-B", "-c", child, str(service)], env=env, text=True,
                          capture_output=True, timeout=60)
    assert done.returncode == 0, done.stderr[-2000:]
    result = json.loads(done.stdout.strip().splitlines()[-1])
    backend = service.parent.resolve()
    assert result["answer"] is True
    assert result["opened"], "the features file was never opened"
    assert all(Path(path).resolve().is_relative_to(backend) for path in result["opened"]), result["opened"]


def test_a_packaged_linux_build_has_no_key_so_it_is_off(tmp_path):
    lib = tmp_path / "harbor-linux" / "lib" / "harbor"
    service = lib / "backend" / "service"
    service.mkdir(parents=True)
    (lib / "build-info.json").write_text(json.dumps({"version": "0.0.0", "commit": "0" * 40}))
    assert build_features.packaged(service) is True
    assert build_features.decide_whatsapp(service, {"HARBOR_WHATSAPP": "1"}) is False


def test_the_answer_is_read_once_and_reset_for_tests(monkeypatch):
    calls = []

    def decide():
        calls.append(1)
        return False
    monkeypatch.setattr(build_features, "decide_whatsapp", decide)
    build_features.reset_for_tests()
    try:
        assert build_features.whatsapp_enabled() is False
        assert build_features.whatsapp_enabled() is False
        assert len(calls) == 1

        def broken():
            raise RuntimeError("synthetic")
        monkeypatch.setattr(build_features, "decide_whatsapp", broken)
        build_features.reset_for_tests()
        assert build_features.whatsapp_enabled() is False      # fail closed
    finally:
        monkeypatch.undo()
        build_features.reset_for_tests()


# --- a build without WhatsApp ------------------------------------------------------

OFF_CHILD = textwrap.dedent('''
    import asyncio, json, sys
    from service.paths import MOE_DIR
    folder = MOE_DIR / "platforms" / "whatsapp"
    folder.mkdir(parents=True)
    (folder / "enabled").write_text("1\\n")
    (folder / "messages.json").write_text(json.dumps([{"platform": "whatsapp", "channel_id": "chat-1",
                                                       "message_id": "w1", "timestamp": 1, "text": "hi"}]))
    (folder / ".messages.json.abc.tmp").write_text("[]")
    (folder / ".enabled.def.tmp").write_text("1\\n")        # a flag write cut off by a crash
    slack = {"channels": [{"id": "C100", "label": "#general", "kind": "channel"}], "selected": ["C100"],
             "missing": [], "revision": 2}
    (MOE_DIR / "platforms" / "selection.json").write_text(json.dumps({
        "whatsapp": {"channels": [{"id": "chat-1", "label": "Sam", "kind": "dm"}], "selected": ["chat-1"],
                     "missing": [], "revision": 1},
        "slack": slack}))

    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from service.platforms import api, base, credentials, registry, selection
    credentials.has_token = lambda account: False
    import service.proactive.store as proactive_store_module
    scrubbed = []
    class FakeProactive:
        def forget_chat_quotes(self, ids, *, app=None):
            scrubbed.append((sorted(ids), app))
            return 0
    proactive_store_module.store = lambda: FakeProactive()

    from service import hostplatform
    from service.assistant import sync_status
    from service.proactive import acting
    from service.tools import action_tools, chat_tools, short_descriptions
    from service.tools.registry import REGISTRY
    out = {"ids": list(base.PLATFORM_IDS), "or": base.chat_app_names(), "and": base.chat_app_names("and"),
           "whatsapp_source": sync_status.source_status("whatsapp")["state"],
           "shown": list(sync_status.shown_source_ids()), "reason": registry.NOT_CONNECTED_REASON,
           "adapters": sorted(registry.adapters()), "is_linux": hostplatform.IS_LINUX}
    text = [registry.NOT_CONNECTED_REASON, acting.ACTIONS["add_chats"],
            short_descriptions.SHORT["view_chats"], short_descriptions.SHORT["send_chat"]]
    for name in ("view_chats", "send_chat"):
        tool = REGISTRY[name]
        out[name + "_enum"] = tool.parameters["properties"]["app"]["enum"]
        text += [tool.description, tool.retrieval_description or "", tool.unavailable_reason or "",
                 *(tool.aliases or [])]
    out["text"] = text
    # A stored yes that names the WhatsApp chat key (given by a build that has it) is harmless here:
    # the key is nowhere a person can see, and the other keys keep working.
    said = 1_700_000_000.0
    acting._path().write_text(json.dumps({"enabled": True, "enabled_at": said, "asked": True, "covers": {
        key: said for key in ("add", "add_more", "add_chats", "add_chats_whatsapp", "hold", "follow_up")}}))
    state = acting.state()
    out["acting"] = {"keys": list(acting.ACTIONS), "short": list(acting.SHORT), "pending": acting.pending(),
                     "enabled": [acting.enabled("add_chats"), acting.enabled("add_chats_whatsapp")],
                     "state_text": json.dumps(state), "slack_words": acting.ACTIONS["add_chats"],
                     "slack_short": acting.SHORT["add_chats"]}
    from service import harbor_about
    out["acting"]["about"] = [harbor_about.acting(), *harbor_about._auto_add_lines(reply=False, hold=False)]
    out["acting"]["about_chats"] = list(harbor_about._auto_add_chats())

    c = TestClient(FastAPI())
    c.app.include_router(api.router)
    out["listed"] = [p["id"] for p in c.get("/platforms").json()["platforms"]]
    sync = {"records": [], "channels": [{"id": "chat-1", "label": "Sam"}]}
    out["routes"] = [c.post("/platforms/whatsapp/connect", json={}).status_code,
                     c.post("/platforms/whatsapp/sync", json=sync).status_code,
                     c.post("/platforms/whatsapp/disconnect", json={}).status_code,
                     c.get("/platforms/whatsapp/channels").status_code,
                     c.post("/platforms/whatsapp/channels", json={"selected": ["chat-1"]}).status_code]
    out["flag_after_routes"] = (folder / "enabled").is_file()

    out["send"] = str(asyncio.run(action_tools.send_chat("whatsapp", "Sam", "running late")))
    out["view"] = str(asyncio.run(chat_tools.view_chats_impl("WhatsApp")))
    out["unknown_send"] = str(asyncio.run(action_tools.send_chat("telegram", "Sam", "running late")))

    asyncio.run(registry.start_all())
    out["folder_after_start"] = folder.exists()
    out["selection_after_start"] = json.loads((MOE_DIR / "platforms" / "selection.json").read_text())
    out["slack_still_picked"] = sorted(selection.selected("slack"))
    out["scrubbed"] = scrubbed
    from service.platforms import whatsapp
    out["second_erase"] = whatsapp.erase_left_over()
    # A file Harbor never wrote keeps the folder: no erase, no line, on every later start.
    folder.mkdir()
    (folder / "stray.dat").write_text("x")
    out["stray_erase"] = [whatsapp.erase_left_over(), whatsapp.erase_left_over()]
    out["stray_kept"] = (folder / "stray.dat").is_file()

    # Asked for WhatsApp, with Slack connected: nothing goes out on Slack or Messages.
    from service import model_only
    from service.agent import loop
    from service.safety import intent_guard
    from service.tools import get_tool
    chat, message, email = get_tool("send_chat"), get_tool("send_message"), get_tool("send_email")
    later = get_tool("schedule_send")
    to_later = {"to": "Sam", "text": "Hop on", "channel": "messages", "when": "18:00"}
    to_slack = {"app": "slack", "to": "Sam", "text": "I'm running late"}
    to_messages = {"to": "Sam", "text": "I'm running late"}
    asked = "whatsapp Sam I'm running late"
    guard = lambda tool, args, prompt, previous="": intent_guard.problem(tool, args, prompt, previous_user=previous)
    out["guard"] = {
        "slack": guard(chat, to_slack, asked),
        "whatsapp_app": guard(chat, {**to_slack, "app": "whatsapp"}, asked),
        "messages": guard(message, to_messages, asked),
        "messages_noun": guard(message, to_messages, "send Sam a whatsapp message saying I'm running late"),
        "email": guard(email, {"to": "sam@example.test", "subject": "Late", "body": "I'm running late"},
                       "send Sam a whatsapp saying I'm running late"),
        "yes_after": guard(chat, to_slack, "yes", asked),
        "on_slack_after": guard(chat, to_slack, "send it on slack", asked),
        "both_named": guard(chat, to_slack, "whatsapp Sam I'm running late, or slack him if that fails"),
        "text_too": guard(message, to_messages, "whatsapp Sam I'm running late, or text him"),
        "slack_only": guard(chat, to_slack, "slack Sam I'm running late"),
        "text_only": guard(message, to_messages, "text Sam I'm running late"),
    }
    # WhatsApp asked for as the way to send, in each place a request can put it.
    out["channel"] = {prompt: guard(tool, args, prompt) for tool, args, prompt in (
        # as the verb
        (message, to_messages, "ok, whatsapp Sam I'm running late"),
        (message, to_messages, "email Jo the address and whatsapp Sam I'm running late"),
        (message, to_messages, "WhatsApp Sam: running late"),
        # right after the send verb
        (message, to_messages, "message Sam on WhatsApp that I'm running late"),
        (message, to_messages, "tell Sam on WhatsApp I'm running late"),
        (message, to_messages, "tell Sam on whats app I'm running late"),
        (message, to_messages, "send it to Sam via whatsapp"),
        (message, to_messages, "send Sam a note over WhatsApp saying I'm running late"),
        (message, to_messages, "send it through WhatsApp"),
        (message, to_messages, "let Sam know by WhatsApp that I'm running late"),
        (message, to_messages, "ask Sam on WhatsApp if he's free"),
        (message, to_messages, "reply to Sam on WhatsApp saying I'm on my way"),
        (chat, to_slack, "post it in the team WhatsApp group"),
        # the message mentions WhatsApp too: the request's shape decides, not the call's text
        (message, {"to": "Sam", "text": "Did you see my WhatsApp status?"},
         "message Sam on WhatsApp: did you see my WhatsApp status?"),
        (message, {"to": "Sam", "text": "The WhatsApp group moved"},
         "send Sam a WhatsApp saying the WhatsApp group moved"),
        (message, {"to": "Sam", "text": "Can you send the photos on WhatsApp?"},
         "message Sam on WhatsApp to send the photos"),
        (message, {"to": "Sam", "text": "Running late (sent from WhatsApp)"}, "send Sam a WhatsApp: running late"),
        # as the noun
        (message, to_messages, "send a WhatsApp to Sam saying I'm running late"),
        (message, to_messages, "send Sam a WhatsApp message: running late"),
        (message, to_messages, "send Sam a whatsapp"),
        (message, to_messages, "send a quick WhatsApp to Sam that I'm running late"),
        (message, to_messages, "send Sam a short WhatsApp saying running late"),
        (message, to_messages, "send Sam a quick WhatsApp"),
        (message, to_messages, "send Sam a quick WhatsApp: running late"),
        # whose WhatsApp it answers
        (message, to_messages, "reply to Sam's WhatsApp saying I'm on my way"),
        (message, to_messages, "respond to Sam's WhatsApp message saying I'm on my way"),
        (message, to_messages, "reply to Sam’s whatsapp: on my way"),
        (message, to_messages, "send it to Sam's WhatsApp"),
        # the WhatsApp group is who gets it
        (message, to_messages, "tell the family WhatsApp group I'm running late"),
        (message, to_messages, "message the family whatsapp group: running late"),
        (message, to_messages, "send it to the WhatsApp group"),
        (chat, to_slack, "post it to our WhatsApp group"),
        # in front of the request
        (message, to_messages, "on WhatsApp, tell Sam I'm running late"),
        (message, to_messages, "On whatsapp tell Sam I'm running late"),
        (message, to_messages, "via WhatsApp, let Sam know I'm running late"),
        (message, to_messages, "use WhatsApp to tell Sam I'm running late"),
        (message, to_messages, "using whatsapp, text Sam I'm running late"),
        # "text" and "message" as the verb of a WhatsApp send do not name Messages
        (message, to_messages, "text Sam on WhatsApp that I'm running late"),
        (message, to_messages, "text Sam via WhatsApp: running late"),
        # at the end of the request
        # "on WhatsApp" at the end only after at most three words with no clause of their own
        (message, to_messages, "tell Sam hi on WhatsApp"),
        (message, to_messages, "send Sam the address on WhatsApp"),
        (message, to_messages, "tell Sam I'm running late via WhatsApp"),
        (message, to_messages, "tell Sam I'm running late over whatsapp please"),
        (message, to_messages, "let Sam know I'm running late through WhatsApp"),
        (message, to_messages, "tell Sam I'm running late using WhatsApp"),
        (message, to_messages, "Tell Sam I'm running late via WhatsApp. Thanks!"),
        (email, {"to": "sam@example.test", "subject": "Late", "body": "I'm running late"},
         "tell Sam I'm running late via WhatsApp"),
        (later, to_later, "at 6pm tell Sam I'm running late via WhatsApp"),
    )}
    # WhatsApp only mentioned in what the message says, or another app named too:
    # sent on the app the call names.
    out["content"] = {prompt: guard(tool, args, prompt) for tool, args, prompt in (
        (message, {"to": "Mom", "text": "I'll call you tonight"}, "let mom know I'll call her on WhatsApp tonight"),
        (message, {"to": "Mom", "text": "I'll call you tonight"}, "tell mom I'll call her on WhatsApp tonight"),
        (message, {"to": "Mom", "text": "I'll call you"}, "tell mom I'll call her on WhatsApp"),
        (message, {"to": "Sam", "text": "Are you around?"}, "send Sam a message asking if he's on WhatsApp"),
        (message, {"to": "Sam", "text": "Are you around?"}, "ask Sam if he's on WhatsApp"),
        (message, {"to": "Sam", "text": "Use my other number"}, "tell Sam my WhatsApp is broken so use this number"),
        (email, {"to": "dana@example.test", "subject": "Group", "body": "I made a group for us."},
         "send Dana a note that I made a WhatsApp group"),
        (chat, {"app": "slack", "to": "#ops", "text": "It is down right now"}, "post in #ops that whatsapp is down"),
        (message, to_messages, 'tell Sam "see you on WhatsApp"'),
        # "a <word> WhatsApp <noun or clause>" is what the message says
        (message, {"to": "Sam", "text": "Try this one instead"}, "send Sam a good WhatsApp alternative"),
        (message, {"to": "Sam", "text": "A new feature is out"}, "text Sam a new WhatsApp feature is out"),
        (message, {"to": "Sam", "text": "Here is a trick"}, "text Sam a cool WhatsApp trick"),
        (message, {"to": "Sam", "text": "New stickers"}, "send Sam a new WhatsApp sticker pack"),
        (message, {"to": "Sam", "text": "You will laugh"}, "text Sam a funny WhatsApp story"),
        # "to <verb>" after the person is what they are asked to do
        (message, {"to": "Sam", "text": "Call me"}, "tell Sam to call me on WhatsApp"),
        (message, {"to": "Sam", "text": "Add me please"}, "message Sam to add me to the WhatsApp group"),
        (message, {"to": "Sam", "text": "Send me the pics"}, "ask Sam to send me the pics on WhatsApp"),
        (message, {"to": "Sam", "text": "Call me later"}, "ask Sam to video call me on WhatsApp later"),
        (message, {"to": "Sam", "text": "Add me"}, "tell Sam to add me on WhatsApp"),
        (message, {"to": "Sam", "text": "Find me"}, "tell Sam to find me on WhatsApp"),
        (message, {"to": "Sam", "text": "Message me"}, "tell Sam to message me on WhatsApp"),
        # a send inside the message is not the request's
        (message, {"to": "Sam", "text": "I sent the photos"}, "tell Sam I sent the photos on WhatsApp"),
        (message, {"to": "Sam", "text": "Here it is"}, "send Sam the address from the WhatsApp chat"),
        # a call or a chat that happens on WhatsApp
        (message, {"to": "Sam", "text": "I'm on now"}, "text Sam that I'm on WhatsApp now"),
        (message, {"to": "Sam", "text": "I'll be there"}, "tell Sam I'll be on WhatsApp"),
        (message, {"to": "Sam", "text": "Talk soon"}, "tell Sam I'll message him on WhatsApp"),
        (message, {"to": "Sam", "text": "See you"}, "text Sam I'll see you on WhatsApp"),
        (message, {"to": "Sam", "text": "Reach me there"}, "tell Sam he can reach me on WhatsApp"),
        (message, {"to": "Sam", "text": "Let's talk"}, "tell Sam we can talk on WhatsApp"),
        # a trailing "on WhatsApp" after words with a clause of their own, or more than three words
        (message, to_messages, "tell Sam to hop on WhatsApp"),
        (message, to_messages, "text Sam to get on WhatsApp"),
        (message, to_messages, "tell Sam to RSVP on WhatsApp"),
        (message, to_messages, "tell Sam I can't get on WhatsApp"),
        (message, to_messages, "tell Sam I'm late, I'll explain on WhatsApp"),
        (message, to_messages, "text Sam I'll fill him in on WhatsApp"),
        (message, to_messages, "text Sam the photos are up on WhatsApp"),
        (message, to_messages, "tell Sam I'm available on WhatsApp"),
        (message, to_messages, "tell Sam I'm online on WhatsApp"),
        (message, to_messages, "tell Sam I'm reachable on WhatsApp"),
        (message, to_messages, "tell Sam I uploaded the video on WhatsApp"),
        (message, to_messages, "text Sam thanks for the invite on WhatsApp"),
        (message, to_messages, "text Sam thanks for the photos on WhatsApp"),
        (message, to_messages, "tell Sam I'm running late on WhatsApp"),
        (message, to_messages, "text Sam I'm running late, on whatsapp"),
        (message, to_messages, "text Sam I'm running late on WhatsApp"),
        (email, {"to": "sam@example.test", "subject": "Late", "body": "I'm running late"},
         "tell Sam I'm running late on WhatsApp"),
        (later, to_later, "at 6pm text Sam to hop on WhatsApp"),
        # "via WhatsApp" at the end of a clause that calls or sends there
        (message, to_messages, "tell Sam I'll send the photos via WhatsApp"),
        (message, to_messages, "tell Sam I'll send the photos via WhatsApp later"),
        (message, to_messages, "tell Sam to call me via WhatsApp"),
        # the person's own "text" with WhatsApp only at the end: unclear, so sent as asked
        (message, to_messages, "text Sam the address on WhatsApp"),
        (message, to_messages, "text Sam I'm running late via WhatsApp"),
        # "to the WhatsApp group" inside the message, not who gets it
        (message, to_messages, "tell Sam the group moved to WhatsApp"),
        (message, to_messages, "send Sam the link to the WhatsApp group"),
        (message, to_messages, "send Sam the invite to the WhatsApp group"),
        (message, to_messages, "tell Sam to add me to the WhatsApp group"),
        # WhatsApp declined
        (message, to_messages, "text him instead, not on WhatsApp"),
        (message, to_messages, "message Sam, not via WhatsApp"),
        (message, to_messages, "send it by text instead of WhatsApp"),
        (email, {"to": "dana@example.test", "subject": "Hi", "body": "Hi"}, "email Dana rather than using WhatsApp"),
        (message, to_messages, "just text it, not via WhatsApp"),
        (message, to_messages, "text Sam I'm running late, not over WhatsApp"),
        (message, to_messages, "don't whatsapp him, text him"),
        # about the app, not on it
        (message, {"to": "Sam", "text": "Here is the link"}, "text Sam the WhatsApp group link"),
        (message, {"to": "Sam", "text": "Here is the invite"}, "send Sam the WhatsApp group invite"),
        (message, {"to": "Sam", "text": "It's quiet"}, "tell Sam the whatsapp group is quiet"),
        (message, {"to": "Sam", "text": "Yours is down"}, "tell Sam his whatsapp is down"),
        (message, {"to": "Sam", "text": "Saw it"}, "tell Sam I saw Dana's WhatsApp status"),
        (message, {"to": "Sam", "text": "I left"}, "text Sam that I left the WhatsApp group"),
        (message, {"to": "Sam", "text": "Deleted it"}, "let Sam know I deleted WhatsApp"),
        (message, {"to": "Sam", "text": "On my way"}, "On WhatsApp, Sam said he's late. Tell him I'm on my way"),
        # another app named as well
        (message, to_messages, "text Sam by SMS, not WhatsApp"),
        (message, to_messages, "text Sam on WhatsApp, or by SMS if not"),
        (message, to_messages, "send Sam an iMessage, he has no WhatsApp"),
        (email, {"to": "sam@example.test", "subject": "Late", "body": "I'm running late"}, "email Sam on WhatsApp"),
        (email, {"to": "sam@example.test", "subject": "Link", "body": "Here is the link"},
         "email Sam the WhatsApp group link"),
    )}
    # A bare go-ahead reads the request before it; one that names an app or a person does not.
    followups = {"whatsapp": "whatsapp Sam I'm running late",
                 "draft": "draft a WhatsApp to Sam saying I'm running late",
                 "content": "tell mom I'll call her on WhatsApp tonight", "text": "text Sam I'm running late",
                 "explain": "tell Sam I'm late, I'll explain on WhatsApp", "instead": "ok, text him instead",
                 "unrelated": "what's the weather tomorrow"}
    out["followups"] = {f"{prompt} <- {previous}": guard(tool, args, prompt, followups[previous])
                        for tool, args, prompt, previous in (
        (message, to_messages, "send it", "whatsapp"),
        (message, to_messages, "ok send it", "whatsapp"),
        (message, to_messages, "Send it.", "draft"),
        (message, to_messages, "yes send that now", "draft"),
        (message, to_messages, "go ahead", "draft"),
        (message, to_messages, "yes", "whatsapp"),
        (chat, to_slack, "please send it", "whatsapp"),
        (message, to_messages, "send it by text", "whatsapp"),
        (message, to_messages, "send it on iMessage", "whatsapp"),
        (email, {"to": "sam@example.test", "subject": "Late", "body": "I'm running late"}, "send it by email",
         "whatsapp"),
        (message, to_messages, "send it to Sam", "whatsapp"),
        (message, {"to": "Mom", "text": "I'll call you tonight"}, "send it", "content"),
        (message, to_messages, "send it", "text"),
        # a short lead clause before the go-ahead
        (message, to_messages, "looks good, send it", "whatsapp"),
        (message, to_messages, "sounds good, send it", "whatsapp"),
        (message, to_messages, "that's good, send", "whatsapp"),
        (message, to_messages, "perfect, send that now", "whatsapp"),
        (message, to_messages, "yes, send it to him", "whatsapp"),
        (message, to_messages, "Looks good, send it.", "draft"),
        # the message before did not ask for WhatsApp as the way to send, or this one names another way
        (message, to_messages, "send it", "explain"),
        (message, to_messages, "looks good, send it", "explain"),
        (message, to_messages, "send it", "instead"),
        (message, to_messages, "send it", "unrelated"),
        (message, to_messages, "send it as a text, not on WhatsApp", "whatsapp"),
        (message, to_messages, "yes, send it to Dana", "whatsapp"),
        (message, to_messages, "ok text it, send it", "whatsapp"),
    )}
    # Every pattern stays linear on long hostile input.
    import time
    started = time.perf_counter()
    for hostile in ("tell Sam on " * 5000, "send " * 8000 + "whatsapp", "whatsapp, " * 5000,
                    "tell Sam I " * 4000 + "on whatsapp", "send to the " * 4000 + "whatsapp",
                    "use whatsapp to " * 3000, "a " * 20000 + "on whatsapp", "ask Sam " * 5000 + "whatsapp",
                    "not on " * 5000 + "whatsapp", "a quick " * 5000 + "whatsapp", "tell Sam to " * 4000 + "on whatsapp",
                    "tell Sam I " * 4000 + "via whatsapp", "looks good, " * 3000 + "send it"):
        guard(message, to_messages, hostile)
        guard(message, to_messages, "send it", hostile)
    out["hostile_seconds"] = time.perf_counter() - started
    out["gate"] = [model_only.chat_send_allowed(asked), model_only.chat_send_allowed("slack Sam I'm running late")]
    out["system_note"] = "WhatsApp isn't part of this build of Harbor." in loop.SYSTEM
    print("RESULT " + json.dumps(out))
''')


@pytest.fixture(scope="module")
def off(tmp_path_factory):
    home = tmp_path_factory.mktemp("whatsapp-off")
    env = {**os.environ, "HARBOR_WHATSAPP": "0", "HARBOR_HOME": str(home / "harbor"),
           "PYTHONPATH": str(ROOT), "PYTHONDONTWRITEBYTECODE": "1"}
    done = subprocess.run([sys.executable, "-B", "-c", OFF_CHILD], cwd=ROOT, env=env,
                          capture_output=True, text=True, timeout=240)
    lines = [line for line in done.stdout.splitlines() if line.startswith("RESULT ")]
    assert done.returncode == 0 and lines, done.stdout[-4000:] + done.stderr[-4000:]
    return json.loads(lines[-1][len("RESULT "):]), done.stderr


def test_off_lists_and_offers_only_slack_and_discord(off):
    out, _ = off
    assert out["ids"] == ["slack", "discord"]
    # The sync list keeps its fixed ids (it may not import service.platforms at import time: the
    # behaviour engine's import fence); WhatsApp is simply never connected, so never shown.
    assert out["whatsapp_source"] == "disabled" and "whatsapp" not in out["shown"]
    assert out["adapters"] == ["discord", "slack"]
    assert out["or"] == "Slack or Discord" and out["and"] == "Slack and Discord"
    assert out["view_chats_enum"] == ["slack", "discord"] == out["send_chat_enum"]
    # The child's own platform: the suite may pin this process to the Mac while the child runs as the host.
    settings = "Harbor's Settings" if out["is_linux"] else "Harbor's notch › Settings › Apps"
    assert out["reason"] == f"No chat app is connected. Connect Slack or Discord in {settings}."
    for line in out["text"]:
        assert "whatsapp" not in line.casefold(), line


def test_off_the_whatsapp_chat_key_exists_nowhere_a_person_can_see(off):
    out, _ = off
    mine = out["acting"]
    assert "add_chats_whatsapp" not in mine["keys"] and "add_chats_whatsapp" not in mine["short"]
    assert mine["pending"] == [] and mine["enabled"] == [True, False]
    assert mine["about_chats"] == [True, False]
    for line in [mine["state_text"], *mine["about"]]:
        assert "whatsapp" not in line.casefold(), line
    assert "Slack direct message" in mine["slack_words"] and "Slack chats" in mine["slack_short"]


def test_the_slack_chat_wording_is_the_same_with_and_without_whatsapp(off):
    from service.proactive import acting
    out, _ = off
    assert out["acting"]["slack_words"] == acting.ACTIONS["add_chats"]
    assert out["acting"]["slack_short"] == acting.SHORT["add_chats"]


def test_off_routes_refuse_whatsapp(off):
    out, _ = off
    assert out["listed"] == ["slack", "discord"]
    assert out["routes"] == [404, 404, 404, 404, 404]
    assert out["flag_after_routes"] is True                    # a refused connect wrote nothing


def test_off_tools_say_whatsapp_is_not_in_this_build(off):
    out, _ = off
    # Linux says why instead: WhatsApp works only through its Mac app. Both sentences are
    # written out: this process may be pinned to the Mac while the child runs as the host.
    absent = ("Harbor can't use WhatsApp on Linux, because it works through WhatsApp's Mac app"
              if out["is_linux"] else "WhatsApp isn't part of this build of Harbor")
    assert out["send"].startswith(f"(NOT sent — {absent}")
    assert "Nothing was sent." in out["send"]
    assert out["view"].startswith(f"({absent}")
    assert out["unknown_send"] == "(NOT sent — unknown app 'telegram': use slack or discord.)"


def test_off_service_start_erases_harbors_own_whatsapp_copy(off):
    out, stderr = off
    assert out["folder_after_start"] is False
    assert "whatsapp" not in out["selection_after_start"]
    assert out["selection_after_start"]["slack"]["selected"] == ["C100"]
    assert out["slack_still_picked"] == ["C100"]
    assert len(out["scrubbed"]) == 1
    ids, app = out["scrubbed"][0]
    assert app == "WhatsApp" and len(ids) == 1 and ids[0].startswith("chats:")
    assert stderr.count("WhatsApp isn't part of this build: erased Harbor's copy of its chats.") == 1
    assert out["second_erase"] is False                       # nothing left: no second line


def test_off_service_start_erases_the_flags_temp_files_and_a_stray_file_logs_nothing(off):
    out, stderr = off
    # The cut-off flag write was erased with the rest (the folder is gone).
    assert out["folder_after_start"] is False
    assert out["stray_erase"] == [False, False] and out["stray_kept"] is True
    assert stderr.count("erased Harbor's copy of its chats") == 1


def test_off_a_whatsapp_request_is_never_sent_another_way(off):
    out, _ = off
    guard = out["guard"]
    for key in ("slack", "whatsapp_app", "messages", "messages_noun", "email", "yes_after"):
        assert guard[key] and "NOT run" in guard[key], key
        assert "WhatsApp isn't part of this build of Harbor." in guard[key], key
    # The person named the other app too, or never named WhatsApp: untouched.
    for key in ("on_slack_after", "both_named", "text_too", "slack_only", "text_only"):
        assert guard[key] is None, (key, guard[key])
    for prompt, why in out["channel"].items():
        assert why and "WhatsApp isn't part of this build of Harbor." in why, prompt
    for prompt, why in out["content"].items():
        assert why is None, (prompt, why)
    stopped = {"send it <- whatsapp", "ok send it <- whatsapp", "Send it. <- draft", "yes send that now <- draft",
               "go ahead <- draft", "yes <- whatsapp", "please send it <- whatsapp",
               "looks good, send it <- whatsapp", "sounds good, send it <- whatsapp", "that's good, send <- whatsapp",
               "perfect, send that now <- whatsapp", "yes, send it to him <- whatsapp",
               "Looks good, send it. <- draft"}
    for turn, why in out["followups"].items():
        if turn in stopped:
            assert why and "WhatsApp isn't part of this build of Harbor." in why, turn
        else:
            assert why is None, (turn, why)
    assert len(out["channel"]) + len(out["content"]) + len(out["followups"]) >= 120
    # A few milliseconds when linear; a quadratic pattern would take minutes.
    assert out["hostile_seconds"] < 20
    # "whatsapp" alone no longer offers send_chat; "slack" still does.
    assert out["gate"] == [False, True]
    assert out["system_note"] is True


def test_a_bundle_that_cannot_be_probed_counts_as_packaged_and_off(tmp_path, monkeypatch):
    service = mac_bundle(tmp_path, {"whatsapp": True})
    real = Path.is_file

    def denied(self):
        if self.name in ("Info.plist", "build-info.json"):
            raise PermissionError(13, "synthetic")
        return real(self)
    monkeypatch.setattr(Path, "is_file", denied)
    assert build_features.packaged(service) is True
    assert build_features.decide_whatsapp(service, {}) is False
    assert build_features.decide_whatsapp(service, {"HARBOR_WHATSAPP": "1"}) is False
    # A folder too shallow to be a bundle is still a plain checkout.
    monkeypatch.undo()
    assert build_features.packaged(Path("/service")) is False


def test_on_the_guard_and_the_gate_are_unchanged():
    if os.environ.get("HARBOR_WHATSAPP", "").strip() == "0":
        pytest.skip("run with HARBOR_WHATSAPP=0")
    from service import model_only
    from service.platforms import base
    from service.safety import intent_guard
    from service.tools import get_tool
    assert base.LEFT_OUT_APPS == () and base.left_out_apps_note() == ""
    assert model_only.chat_send_allowed("whatsapp Sam I'm running late") is True
    args = {"app": "slack", "to": "Sam", "text": "I'm running late"}
    assert intent_guard.problem(get_tool("send_chat"), args, "whatsapp Sam I'm running late") is None
