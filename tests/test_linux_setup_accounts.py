"""The accounts, extras and progress routes behind Settings and setup on Linux."""
from __future__ import annotations

import json
import logging
import os
import stat

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from service import paths
from service.setup import connections as c
from service.setup import extras as x
from service.setup import linux_api, progress

SECRET = "invented-pass-phrase-1"


@pytest.fixture(autouse=True)
def clean(monkeypatch, tmp_path):
    monkeypatch.setattr(c, "_KINDS", {})
    monkeypatch.setattr(x, "_EXTRAS", {})
    monkeypatch.setattr(paths, "MOE_DIR", tmp_path / "home")


@pytest.fixture
def web():
    app = FastAPI()
    app.include_router(linux_api.router)
    return TestClient(app)


class Mail:
    """An invented provider."""

    def __init__(self):
        self.saved: dict[str, dict] = {}
        self.result = c.Result("ok")
        self.error: Exception | None = None
        self.sends = True

    async def start(self, values, account):
        if self.error:
            raise self.error
        if self.result.state == "ok":
            self.saved[account or values["address"]] = values
        return self.result

    async def remove(self, account):
        del self.saved[account]

    async def set_option(self, account, option, value):
        self.sends = value

    def accounts(self):
        return [c.Account(a, a, options=(c.Option("send", "Send from here", value=self.sends),))
                for a in self.saved]

    def kind(self, **changes):
        base = dict(
            id="imap", title="Email", detail="Any address with an app password.", order=30, connect="form",
            fields=(c.Field("address", "Email", "email"), c.Field("password", "App password", "password"),
                    c.Field("port", "Port", "port", optional=True, advanced=True)),
            accounts=self.accounts, start=self.start, remove=self.remove, set_option=self.set_option)
        return c.Kind(**{**base, **changes})


def connect(web, **values):
    return web.post("/setup/accounts/imap",
                    json={"values": {"address": " sam@example.test ", "password": SECRET, **values}})


def test_connect_change_and_remove(web):
    mail = Mail()
    c.register(mail.kind())
    reply = connect(web)
    assert reply.status_code == 200 and reply.json()["result"]["state"] == "ok"
    assert mail.saved["sam@example.test"]["password"] == SECRET       # handed over exactly
    assert SECRET not in reply.text                                  # and never sent back
    account = reply.json()["kinds"][0]["accounts"][0]
    assert (account["id"], account["state"]) == ("sam@example.test", "ok")

    url = "/setup/accounts/imap/sam@example.test"
    assert web.post(url + "/option", json={"id": "send", "value": False}).status_code == 200
    assert mail.sends is False
    assert web.post(url + "/option", json={"id": "send", "value": "no"}).status_code == 400
    assert web.post(url + "/option", json={"id": "gone", "value": True}).status_code == 404
    gone = web.request("DELETE", url, headers={"content-type": "application/json"})
    assert gone.status_code == 200 and gone.json()["kinds"][0]["accounts"] == []


def test_a_failure_never_repeats_what_was_typed(web, caplog):
    mail = Mail()
    mail.error = RuntimeError(f"login refused for {SECRET}")
    c.register(mail.kind())
    with caplog.at_level(logging.DEBUG):
        reply = connect(web)
    assert reply.status_code == 502 and reply.json()["detail"] == c.FAILED
    assert SECRET not in reply.text and SECRET not in caplog.text
    # A body the route can't read is refused without being quoted.
    for raw in (f'{{"values": "{SECRET}", "x": 1}}', f'["{SECRET}"', json.dumps({"values": [SECRET]}),
                json.dumps({"values": {SECRET: "x"}})):
        bad = web.post("/setup/accounts/imap", content=raw, headers={"content-type": "application/json"})
        assert bad.status_code == 400 and SECRET not in bad.text


@pytest.mark.parametrize("values,says", [
    ({"address": " "}, "Email is needed."),
    ({"port": "70000"}, "Port is a number from 1 to 65535."),
    ({"password": ""}, "App password is needed."),
    ({"address": 4}, "Email can't be used."),
])
def test_bad_values_are_named_by_their_label(web, values, says):
    c.register(Mail().kind())
    reply = connect(web, **values)
    assert reply.status_code == 400 and reply.json()["detail"] == says


def test_a_hidden_or_broken_kind_never_empties_the_screen(web):
    def broken():
        raise OSError("no bus")
    c.register(Mail().kind())
    c.register(Mail().kind(id="microsoft", title="Microsoft", order=20, available=lambda: "Microsoft isn't set up in this version."))
    c.register(Mail().kind(id="phone", title="Phone", order=70, available=broken))
    c.register(Mail().kind(id="caldav", order=40, accounts=broken))
    kinds = web.get("/setup/accounts").json()["kinds"]
    assert [k["id"] for k in kinds] == ["imap", "caldav"]
    from service.linux.features import accounts
    assert accounts.doctor() == [
        ("Microsoft account", "limited", "Microsoft isn't set up in this version."),
        ("Phone account", "limited", "Harbor couldn't check this.")]
    assert web.post("/setup/accounts/microsoft", json={"values": {}}).status_code == 409
    assert web.post("/setup/accounts/nothing", json={"values": {}}).status_code == 404


def test_a_check_that_failed_is_not_the_same_as_no_account(web, monkeypatch):
    mail = Mail()
    c.register(mail.kind())
    connect(web)
    working = mail.accounts

    def no_bus():
        raise OSError(f"no bus for {SECRET}")
    c.register(mail.kind(accounts=no_bus))
    (row,) = web.get("/setup/accounts").json()["kinds"]
    assert row["accounts"] == [] and row["unchecked"] is True
    url = "/setup/accounts/imap/sam@example.test"
    for reply in (web.request("DELETE", url, headers={"content-type": "application/json"}),
                  web.post(url + "/option", json={"id": "send", "value": False}),
                  web.post("/setup/accounts/imap", json={"values": {}, "account": "sam@example.test"})):
        assert reply.status_code == 503 and reply.json()["detail"] == c.UNCHECKED
    assert mail.saved                                       # nothing was removed on a guess
    c.register(mail.kind(accounts=working))
    assert web.get("/setup/accounts").json()["kinds"][0]["unchecked"] is False
    gone = web.request("DELETE", "/setup/accounts/imap/other@example.test", headers={"content-type": "application/json"})
    assert gone.status_code == 404 and "isn't connected any more" in gone.json()["detail"]


def test_only_a_secure_page_is_opened(web):
    mail = Mail()
    c.register(mail.kind(connect="browser", fields=()))
    mail.result = c.Result("open", open_url="https://accounts.example.test/o")
    assert web.post("/setup/accounts/imap", json={"values": {}}).json()["result"]["open_url"]
    for bad in ("http://example.test", "file:///etc/hosts", "javascript:1", ""):
        mail.result = c.Result("open", open_url=bad)
        assert web.post("/setup/accounts/imap", json={"values": {}}).status_code == 502


def test_a_code_says_how_long_it_lasts(web):
    mail = Mail()
    c.register(mail.kind(connect="pair", fields=()))
    mail.result = c.Result("pair", code="123456", expires_in=120)
    result = web.post("/setup/accounts/imap", json={"values": {}}).json()["result"]
    assert (result["code"], result["expires_in"]) == ("123456", 120)


def test_registering_checks_the_shape():
    for change in ({"connect": "magic"}, {"fields": (c.Field("a", "A", "colour"),)},
                   {"fields": (c.Field("a", "A", "choice"),)},
                   {"fields": (c.Field("a", "A"), c.Field("a", "B"))}):
        with pytest.raises(ValueError):
            c.register(Mail().kind(**change))


def test_a_web_page_cannot_change_anything(web):
    c.register(Mail().kind())
    page = {"origin": "https://example.test"}
    assert web.post("/setup/accounts/imap", json={"values": {}}, headers=page).status_code == 403
    assert web.post("/setup/extras/speech", json={"action": "get"}, headers=page).status_code == 403
    assert web.put("/setup/progress", json={"finished": True}, headers=page).status_code == 403
    assert web.post("/setup/accounts/imap", content="{}", headers={"content-type": "text/plain"}).status_code == 415


def test_extras_are_listed_and_acted_on_once(web):
    calls, now = [], [x.Status("absent")]

    def did(name, then):
        async def run():
            calls.append(name)
            now[0] = x.Status(then, 1.7 if then == "getting" else None)
        return run
    x.register(x.Extra("speech", "Voice typing", "Lets you talk to Harbor.", 10, lambda: 480, lambda: now[0],
                       did("get", "getting"), did("stop", "absent"), did("remove", "absent")))
    x.register(x.Extra("cuda", "NVIDIA pack", "", 40, lambda: 1, lambda: now[0], did("no", "ready"),
                       did("no", "ready"), did("no", "ready"), available=lambda: "No NVIDIA card here."))
    rows = web.get("/setup/extras").json()["extras"]
    assert [(r["id"], r["size_mb"], r["state"]) for r in rows] == [("speech", 480, "absent")]
    for _ in range(2):
        row = web.post("/setup/extras/speech", json={"action": "get"}).json()["extras"][0]
    assert row["state"] == "getting" and row["progress"] == 1.0 and calls == ["get"]
    assert web.post("/setup/extras/cuda", json={"action": "get"}).status_code == 404
    assert web.post("/setup/extras/speech", json={"action": "burn"}).status_code == 400


def test_setup_is_resumed_where_it_stopped(web):
    assert web.get("/setup/progress").json() == {
        "finished": False, "step": "model", "done": [], "steps": list(progress.STEPS)}
    web.put("/setup/progress", json={"step": "accounts", "done": "model"})
    web.put("/setup/progress", json={"done": "computer"})
    now = web.get("/setup/progress").json()
    assert (now["step"], now["done"], now["finished"]) == ("accounts", ["model", "computer"], False)
    saved = paths.MOE_DIR / progress.FILE
    assert stat.S_IMODE(os.stat(saved).st_mode) == 0o600
    assert web.put("/setup/progress", json={"step": "nowhere"}).status_code == 400
    assert web.put("/setup/progress", json={"finished": "yes"}).status_code == 400
    saved.write_text('{"finished": 1, "step": 4, "done": "model"}')      # damaged: start again, don't fail
    assert progress.read()["step"] == "model" and progress.read()["finished"] is False
    assert web.put("/setup/progress", json={"finished": True}).json()["finished"] is True


def test_the_feature_file_mounts_these_routes_and_names_no_tool():
    from service.linux.features import accounts
    assert accounts.AREA == "accounts" and accounts.tools() == {}
    assert accounts.routers() == [linux_api.router]


def test_this_computer_lists_what_works_and_what_does_not(web, monkeypatch):
    from types import SimpleNamespace
    from service.linux import capabilities
    from service.setup import hardware
    monkeypatch.setattr(hardware, "current_hardware", lambda: hardware.Hardware("Invented CPU", 16))
    capabilities.use_features({"mail": SimpleNamespace(
        TOOLS={}, tools=dict, doctor=lambda: [("Mail", "missing", "No mail account is connected.")])})
    try:
        answer = web.get("/setup/computer").json()
    finally:
        capabilities.use_features(None)
    assert answer == {
        "hardware": {"chip": "Invented CPU", "ram_gb": 16, "tier": "standard"},
        "checks": [{"name": "Mail", "state": "missing", "text": "No mail account is connected."}]}
