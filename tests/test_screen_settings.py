"""The app-control switch and its routes (service/screen/settings.py, service/screen/api.py).

Off by default; only a real JSON true turns it on; the routes take the app's own JSON
request only; turning it off forgets every app allowed for good. Every value is invented;
the switch file and the grants file live in a tmp folder."""
from __future__ import annotations

import json
import os
import stat

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

from service.safety import grants
from service.screen import api, settings

PREVIEW = "com.example.preview"
NOTES = "com.example.notes"


@pytest.fixture(autouse=True)
def tmp_state(monkeypatch, tmp_path):
    monkeypatch.setenv("HARBOR_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(grants, "GRANTS_PATH", tmp_path / "grants.json")
    monkeypatch.setattr(grants, "_CACHE", {})
    import service.tools  # noqa: F401 - registers use_app
    from service.tools.registry import REGISTRY
    monkeypatch.setattr(REGISTRY["use_app"], "unavailable_reason", REGISTRY["use_app"].unavailable_reason)
    yield tmp_path


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(api.router)
    return TestClient(app)


def _file():
    return settings._path()


def _allow(bundle_id: str, name: str = "") -> None:
    assert grants.grant("use_app", {"bundle_id": bundle_id, "app": name}, decision="allow")["ok"]
    if name:
        settings.remember_name(bundle_id, name)


def test_off_by_default_and_hidden_from_the_model():
    from service.tools.registry import REGISTRY, routable_tool_names
    assert not _file().exists()
    assert settings.enabled() is False
    assert settings.state() == {"enabled": False, "apps": []}
    settings.sync_availability()
    assert REGISTRY["use_app"].unavailable_reason == settings.OFF_REASON
    assert "use_app" not in routable_tool_names()


def test_turning_on_offers_the_tool_and_writes_a_private_file():
    from service.tools.registry import routable_tool_names
    assert settings.save(enabled=True) == {"enabled": True, "apps": []}
    assert settings.enabled() and "use_app" in routable_tool_names()
    assert stat.S_IMODE(os.stat(_file()).st_mode) == 0o600
    assert json.loads(_file().read_text()) == {"enabled": True, "names": {}}
    settings.save(enabled=False)
    assert "use_app" not in routable_tool_names()


@pytest.mark.parametrize("value", ["true", 1, "1", None, {"on": True}, [True]])
def test_a_hand_edited_value_that_is_not_true_stays_off(value):
    _file().parent.mkdir(parents=True, exist_ok=True)
    _file().write_text(json.dumps({"enabled": value}))
    assert settings.enabled() is False


@pytest.mark.parametrize("text", ["", "{", "[true]", "true", "null"])
def test_a_broken_file_reads_as_off(text):
    _file().parent.mkdir(parents=True, exist_ok=True)
    _file().write_text(text)
    assert settings.enabled() is False and settings.state()["enabled"] is False


@pytest.mark.parametrize("value", ["true", 1, None])
def test_save_refuses_anything_but_a_bool(value):
    with pytest.raises(ValueError):
        settings.save(enabled=value)
    assert not _file().exists()


def test_turning_off_forgets_every_allowed_app_but_keeps_a_block():
    settings.save(enabled=True)
    _allow(PREVIEW, "Preview")
    _allow(NOTES, "Notes")
    assert grants.grant("use_app", {"bundle_id": "com.example.blocked"}, decision="deny")["ok"]
    assert settings.apps() == [{"bundle_id": PREVIEW, "name": "Preview"},
                               {"bundle_id": NOTES, "name": "Notes"}]
    assert settings.app_verdict(PREVIEW) == "allow"
    settings.save(enabled=False)
    assert settings.apps() == [] and settings.app_verdict(PREVIEW) is None
    assert json.loads(_file().read_text()) == {"enabled": False, "names": {}}
    # A block the person set is not an allowed app: it stays.
    assert settings.app_verdict("com.example.blocked") == "deny"


def test_a_tool_wide_block_blocks_every_app():
    assert grants.grant("use_app", {}, decision="deny")["ok"]
    assert settings.app_verdict(PREVIEW) == "deny"


def test_nothing_tool_wide_can_allow_every_app():
    assert not grants.is_grantable("use_app", {})
    assert not grants.is_grantable("use_app", {"task": "click Export"})
    assert grants.grant("use_app", {}, decision="allow", scoped=False)["ok"] is False
    assert grants.is_grantable("use_app", {"bundle_id": PREVIEW})
    assert grants.scope_for("use_app", {"bundle_id": PREVIEW, "app": "Preview"}) == PREVIEW
    assert settings.app_verdict(PREVIEW) is None


def test_get_reports_the_switch_and_named_apps(client):
    assert client.get("/assistant/app-control").json() == {"enabled": False, "apps": []}
    settings.save(enabled=True)
    _allow(PREVIEW, "Preview")
    _allow(NOTES)
    assert client.get("/assistant/app-control").json() == {
        "enabled": True, "apps": [{"bundle_id": PREVIEW, "name": "Preview"},
                                  {"bundle_id": NOTES, "name": NOTES}]}


def test_put_turns_it_on_and_off(client):
    on = client.put("/assistant/app-control", json={"enabled": True})
    assert on.status_code == 200 and on.json() == {"enabled": True, "apps": []}
    _allow(PREVIEW, "Preview")
    off = client.put("/assistant/app-control", json={"enabled": False})
    assert off.json() == {"enabled": False, "apps": []}
    assert settings.app_verdict(PREVIEW) is None


@pytest.mark.parametrize("body", [{"enabled": "true"}, {"enabled": 1}, {"enabled": None}, {},
                                  {"enabled": True, "apps": []}])
def test_put_refuses_a_body_that_is_not_one_strict_bool(client, body):
    assert client.put("/assistant/app-control", json=body).status_code == 422
    assert settings.enabled() is False


def test_the_routes_that_change_something_are_the_apps_own(client):
    page = client.put("/assistant/app-control", json={"enabled": True},
                      headers={"Origin": "https://example.com"})
    assert page.status_code == 403
    form = client.put("/assistant/app-control", content=b"enabled=true",
                      headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert form.status_code == 415
    assert settings.enabled() is False
    settings.save(enabled=True)
    _allow(PREVIEW, "Preview")
    assert client.request("DELETE", "/assistant/app-control/apps",
                          headers={"Origin": "https://example.com"}).status_code == 403
    assert settings.app_verdict(PREVIEW) == "allow"


def test_delete_forgets_the_apps_and_keeps_the_switch(client):
    settings.save(enabled=True)
    _allow(PREVIEW, "Preview")
    gone = client.request("DELETE", "/assistant/app-control/apps",
                          headers={"Content-Type": "application/json"})
    assert gone.status_code == 200 and gone.json() == {"enabled": True, "apps": []}
    assert settings.app_verdict(PREVIEW) is None


def test_the_service_mounts_the_routes():
    from service import main
    served = {(method.upper(), path) for path, methods in main.app.openapi()["paths"].items()
              for method in methods}
    assert {("GET", "/assistant/app-control"), ("PUT", "/assistant/app-control"),
            ("DELETE", "/assistant/app-control/apps")} <= served
