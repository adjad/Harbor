"""The shared stand-ins do what tests/linux/README.md says."""
from __future__ import annotations

import imaplib
import json
import smtplib
import urllib.error
import urllib.request

import pytest

from tests.linux.harness import need_loopback
from tests.linux.harness.openai_server import DEFAULT_REPLY, FakeOpenAI


def _post(url: str, body: dict, key: str = "") -> str:
    request = urllib.request.Request(url, json.dumps(body).encode(), {
        "Content-Type": "application/json", "Authorization": f"Bearer {key}"})
    return urllib.request.urlopen(request, timeout=10).read().decode()


def test_the_model_answers_calls_a_tool_and_streams(fake_openai):
    chat = fake_openai.base_url + "/chat/completions"
    fake_openai.reply_tool("calculate", {"expression": "2+2"})
    first = json.loads(_post(chat, {"messages": []}))["choices"][0]
    assert first["finish_reason"] == "tool_calls"
    assert json.loads(first["message"]["tool_calls"][0]["function"]["arguments"]) == {"expression": "2+2"}

    streamed = _post(chat, {"messages": [], "stream": True})
    events = [json.loads(line[6:]) for line in streamed.splitlines()
              if line.startswith("data: ") and line != "data: [DONE]"]
    text = "".join(event["choices"][0]["delta"].get("content") or "" for event in events)
    assert text == DEFAULT_REPLY and streamed.rstrip().endswith("data: [DONE]")
    assert len(fake_openai.requests) == 2


def test_the_model_refuses_a_wrong_key():
    need_loopback()
    server = FakeOpenAI(key="right")
    try:
        with pytest.raises(urllib.error.HTTPError, match="401"):
            _post(server.base_url + "/chat/completions", {"messages": []}, "wrong")
        assert "choices" in _post(server.base_url + "/chat/completions", {"messages": []}, "right")
        health = server.base_url.removesuffix("/v1") + "/health"       # as llama-server's: no key
        with urllib.request.urlopen(health, timeout=10) as answer:
            assert answer.status == 200
    finally:
        server.stop()


def test_mail_is_delivered_and_read_back(mail_server):
    mail_server.deliver(b"From: kim@example.test\r\nSubject: Lunch\r\n\r\nNoon?\r\n", "one")
    with imaplib.IMAP4("127.0.0.1", mail_server.port) as imap:
        imap.login(mail_server.user, mail_server.password)
        assert imap.select("INBOX") == ("OK", [b"1"])
        _, parts = imap.fetch("1", "(RFC822)")
        assert b"Subject: Lunch" in parts[0][1]


def test_sent_mail_is_kept_and_needs_a_sign_in(smtp_server):
    with smtplib.SMTP("127.0.0.1", smtp_server.port, timeout=10, local_hostname="[127.0.0.1]") as smtp:
        with pytest.raises(smtplib.SMTPSenderRefused):
            smtp.sendmail("robin@example.test", ["kim@example.test"], "Subject: no\r\n\r\n")
    with smtplib.SMTP("127.0.0.1", smtp_server.port, timeout=10, local_hostname="[127.0.0.1]") as smtp:
        smtp.login(smtp_server.user, smtp_server.password)
        smtp.sendmail("robin@example.test", ["kim@example.test"], "Subject: yes\r\n\r\n.dot\r\n")
    assert [(m["from"], m["to"]) for m in smtp_server.messages] == [
        ("robin@example.test", ["kim@example.test"])]
    assert b"\r\n.dot\r\n" in smtp_server.messages[0]["data"]


def test_the_calendar_server_makes_a_calendar(dav_server):
    import base64
    token = base64.b64encode(f"{dav_server.user}:{dav_server.password}".encode()).decode()
    url = f"{dav_server.url}{dav_server.user}/work/"
    for method, expected in (("MKCALENDAR", 201), ("PROPFIND", 207)):
        request = urllib.request.Request(url, method=method, headers={
            "Authorization": f"Basic {token}", "Depth": "0"})
        assert urllib.request.urlopen(request, timeout=10).status == expected


def test_mocked_services_answer_on_private_buses(session_bus, system_bus):
    system_bus.mock("upower", {"OnBattery": True})
    reply = system_bus.call("org.freedesktop.UPower", "/org/freedesktop/UPower",
                            "org.freedesktop.DBus.Properties.Get",
                            "org.freedesktop.UPower", "OnBattery")
    assert "true" in reply
    session_bus.mock("notification_daemon")
    assert session_bus.owned("org.freedesktop.Notifications")
    assert not session_bus.owned("org.freedesktop.UPower")


def test_both_screens_take_a_picture(screen):
    picture = screen.screenshot(f"harness-empty-{screen.kind}")
    assert picture.read_bytes().startswith(b"\x89PNG")
