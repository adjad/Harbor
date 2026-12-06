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

ROOT = Path(__file__).resolve().parents[1]


def mac_bundle(tmp_path: Path, info: object = None, *, plist: bool = True) -> Path:
    """A scratch Harbor.app layout; returns its Contents/Resources/backend/service."""
    contents = tmp_path / "Harbor.app" / "Contents"
    service = contents / "Resources" / "backend" / "service"
    service.mkdir(parents=True)
    if plist:
        (contents / "Info.plist").write_bytes(b"<plist/>")
    if isinstance(info, str):
        (contents / "Resources" / "build-info.json").write_text(info)
    elif info is not None:
        (contents / "Resources" / "build-info.json").write_text(json.dumps(info))
    return service


def test_a_source_checkout_has_whatsapp_unless_told_not_to(tmp_path):
    service = tmp_path / "checkout" / "service"
    service.mkdir(parents=True)
    assert build_features.packaged(service) is False
    assert build_features.decide_whatsapp(service, {}) is True
    assert build_features.decide_whatsapp(service, {"HARBOR_WHATSAPP": "1"}) is True
    assert build_features.decide_whatsapp(service, {"HARBOR_WHATSAPP": "0"}) is False
    assert build_features.decide_whatsapp(service, {"HARBOR_WHATSAPP": " 0 "}) is False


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
    (None, False),                                   # no build-info.json at all
    ({"version": "0.0.0"}, False),                    # built without the flag (older builds too)
    ({"whatsapp": False}, False),
    ({"whatsapp": "true"}, False),                    # only a real true counts
    ({"whatsapp": 1}, False),
    ("{not json", False),                             # unreadable
    (["whatsapp"], False),
    ({"whatsapp": True}, True),
])
def test_a_packaged_mac_build_reads_only_its_build_info(tmp_path, info, expected):
    service = mac_bundle(tmp_path, info)
    assert build_features.packaged(service) is True
    assert build_features.decide_whatsapp(service, {}) is expected
    # The environment never changes a packaged build's answer.
    assert build_features.decide_whatsapp(service, {"HARBOR_WHATSAPP": "1"}) is expected
    assert build_features.decide_whatsapp(service, {"HARBOR_WHATSAPP": "0"}) is expected


def test_an_unreadable_build_info_is_off(tmp_path):
    service = mac_bundle(tmp_path, {"whatsapp": True})
    info = service.parents[1] / "build-info.json"
    info.unlink()
    info.mkdir()                                      # a folder where the file should be
    assert build_features.decide_whatsapp(service, {"HARBOR_WHATSAPP": "1"}) is False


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

    from service.assistant import sync_status
    from service.proactive import acting
    from service.tools import action_tools, chat_tools, short_descriptions
    from service.tools.registry import REGISTRY
    out = {"ids": list(base.PLATFORM_IDS), "or": base.chat_app_names(), "and": base.chat_app_names("and"),
           "sync_ids": list(sync_status.PLATFORM_SOURCE_IDS), "reason": registry.NOT_CONNECTED_REASON,
           "adapters": sorted(registry.adapters())}
    text = [registry.NOT_CONNECTED_REASON, acting.ACTIONS["add_chats"],
            short_descriptions.SHORT["view_chats"], short_descriptions.SHORT["send_chat"]]
    for name in ("view_chats", "send_chat"):
        tool = REGISTRY[name]
        out[name + "_enum"] = tool.parameters["properties"]["app"]["enum"]
        text += [tool.description, tool.retrieval_description or "", tool.unavailable_reason or "",
                 *(tool.aliases or [])]
    out["text"] = text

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
    assert out["ids"] == ["slack", "discord"] == out["sync_ids"]
    assert out["adapters"] == ["discord", "slack"]
    assert out["or"] == "Slack or Discord" and out["and"] == "Slack and Discord"
    assert out["view_chats_enum"] == ["slack", "discord"] == out["send_chat_enum"]
    assert out["reason"] == ("No chat app is connected. Connect Slack or Discord in "
                             "Harbor's notch › Settings › Apps.")
    for line in out["text"]:
        assert "whatsapp" not in line.casefold(), line


def test_off_routes_refuse_whatsapp(off):
    out, _ = off
    assert out["listed"] == ["slack", "discord"]
    assert out["routes"] == [404, 404, 404, 404, 404]
    assert out["flag_after_routes"] is True                    # a refused connect wrote nothing


def test_off_tools_say_whatsapp_is_not_in_this_build(off):
    out, _ = off
    assert out["send"].startswith("(NOT sent — WhatsApp isn't part of this build of Harbor")
    assert "Nothing was sent." in out["send"]
    assert out["view"].startswith("(WhatsApp isn't part of this build of Harbor")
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
