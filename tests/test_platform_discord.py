"""Discord adapter (service/platforms/discord*.py) against a faked Discord: an
httpx MockTransport for the HTTP API and an in-memory Gateway. No network, no
Keychain (the token reader is replaced), no real ~/.moe (conftest's HARBOR_HOME).
Every name, id, token and message here is invented."""
from __future__ import annotations

import asyncio
import json
import logging
import shutil

import httpx
import pytest

from tests.platform_test_home import require_isolated_harbor_home

# Before anything from `service`: refuse to run unless HARBOR_HOME is a temp folder.
require_isolated_harbor_home()

from service.paths import MOE_DIR  # noqa: E402
from service.platforms import credentials, registry, selection, store  # noqa: E402
from service.platforms import discord as discord_mod  # noqa: E402
from service.platforms import discord_bot, discord_gateway  # noqa: E402
from service.platforms.discord import DiscordAdapter  # noqa: E402
from service.platforms.discord_channels import (READ_MESSAGE_HISTORY, SEND_MESSAGES, VIEW_CHANNEL)  # noqa: E402
from service.platforms.discord_gateway import GatewayClosed, GatewaySession  # noqa: E402
from service.platforms.base import Discovery  # noqa: E402

TOKEN = "MTAwMDAwMDAwMDAwMDAwMDAx.Gfakee." + "Z" * 38
BOT_ID = "100000000000000001"
APP_ID = "100000000000000002"
G1, G2 = "200000000000000001", "200000000000000002"
GENERAL, RANDOM, HIDDEN, NOHIST, THREAD = ("300000000000000001", "300000000000000002",
                                           "300000000000000003", "300000000000000004",
                                           "300000000000000005")
G2_GENERAL = "300000000000000011"
ROLE_BOT = "400000000000000001"
ASKER = "500000000000000001"
OTHER_BOT = "500000000000000009"
BASE_PERMS = VIEW_CHANNEL | SEND_MESSAGES | READ_MESSAGE_HISTORY | (1 << 38)


def msg(mid: int, channel: str = GENERAL, text: str = "Lunch at noon?", *, guild: str = G1,
        author: str = ASKER, name: str = "Robin", bot: bool = False, type_: int = 0, **extra):
    return {"id": str(600000000000000000 + mid), "channel_id": channel, "guild_id": guild,
            "type": type_, "content": text, "timestamp": "2026-12-01T10:00:00+00:00",
            "author": {"id": author, "username": name.lower(), "global_name": name, "bot": bot},
            "mentions": [], "attachments": [], **extra}


# --- a fake Discord HTTP API ----------------------------------------------------

class FakeDiscord:
    def __init__(self):
        self.token_ok = True
        self.flags = 1 << 19        # GATEWAY_MESSAGE_CONTENT_LIMITED
        self.requests: list[tuple[str, str, dict | None]] = []
        self.params: list[dict] = []
        self.history: dict[str, list[dict]] = {GENERAL: [msg(1), msg(2, text="Sure, see you")]}
        self.fail: dict[tuple[str, str], list] = {}   # (method, path) -> queued outcomes
        self.next_id = 700000000000000000

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def queue(self, method: str, path: str, *outcomes) -> None:
        self.fail.setdefault((method, path), []).extend(outcomes)

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/api/v10")
        body = json.loads(request.content) if request.content else None
        self.requests.append((request.method, path, body))
        self.params.append(dict(request.url.params))
        assert request.headers.get("user-agent", "").startswith("DiscordBot (")
        if request.headers.get("authorization") != f"Bot {TOKEN}" or not self.token_ok:
            return httpx.Response(401, json={"message": "401: Unauthorized", "code": 0})
        queued = self.fail.get((request.method, path))
        if queued:
            outcome = queued.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            if isinstance(outcome, httpx.Response):
                return outcome
        return self.route(request.method, path, body, request)

    def route(self, method, path, body, request):
        ok = lambda data, **h: httpx.Response(200, json=data, headers=h)  # noqa: E731
        if path == "/users/@me":
            return ok({"id": BOT_ID, "username": "helper", "global_name": "Helper Bot", "bot": True})
        if path == "/applications/@me":
            return ok({"id": APP_ID, "flags": self.flags, "bot": {"id": BOT_ID}})
        if path == "/users/@me/guilds":
            return ok([{"id": G1, "name": "Garden Club"}, {"id": G2, "name": "Chess Night"}])
        if path == "/gateway/bot":
            return ok({"url": "wss://gateway.discord.gg", "shards": 1})
        if path == f"/applications/{APP_ID}/commands":
            return ok([] if method == "GET" else {"id": "1", **(body or {})})
        if path in (f"/guilds/{G1}", f"/guilds/{G2}"):
            gid = path.rsplit("/", 1)[1]
            return ok({"id": gid, "owner_id": ASKER, "roles": [
                {"id": gid, "permissions": str(VIEW_CHANNEL | READ_MESSAGE_HISTORY)},
                {"id": ROLE_BOT, "permissions": str(SEND_MESSAGES | (1 << 38))}]})
        if path.startswith("/guilds/") and "/members/" in path:
            return ok({"roles": [ROLE_BOT]})
        if path == f"/guilds/{G1}/channels":
            return ok([
                {"id": GENERAL, "type": 0, "name": "general", "permission_overwrites": []},
                {"id": RANDOM, "type": 0, "name": "random", "permission_overwrites": []},
                {"id": HIDDEN, "type": 0, "name": "staff", "permission_overwrites": [
                    {"id": G1, "type": 0, "allow": "0", "deny": str(VIEW_CHANNEL)}]},
                {"id": NOHIST, "type": 0, "name": "announcements", "permission_overwrites": [
                    {"id": ROLE_BOT, "type": 0, "allow": "0", "deny": str(READ_MESSAGE_HISTORY)},
                    {"id": G1, "type": 0, "allow": "0", "deny": str(READ_MESSAGE_HISTORY)}]},
                {"id": "300000000000000099", "type": 2, "name": "voice",
                 "permission_overwrites": []},
            ])
        if path == f"/guilds/{G2}/channels":
            return ok([{"id": G2_GENERAL, "type": 0, "name": "general", "permission_overwrites": []}])
        if path == f"/guilds/{G1}/threads/active":
            return ok({"threads": [{"id": THREAD, "type": 11, "name": "plans", "parent_id": GENERAL,
                                    "thread_metadata": {"archived": False}}], "members": []})
        if path.endswith("/threads/active"):
            return ok({"threads": [], "members": []})
        if path.startswith("/channels/") and path.count("/") == 2 and method == "GET":
            cid = path.split("/")[2]
            for gid in (G1, G2):
                listing = self.route("GET", f"/guilds/{gid}/channels", None, request).json()
                listing += self.route("GET", f"/guilds/{gid}/threads/active", None,
                                      request).json()["threads"]
                for c in listing:
                    if c["id"] == cid:
                        return ok({**c, "guild_id": gid})
            return httpx.Response(404, json={"message": "Unknown Channel", "code": 10003})
        if path.startswith("/channels/") and path.endswith("/messages"):
            channel = path.split("/")[2]
            if method == "GET":
                # As Discord: the newest `limit`, or with `after` the `limit`
                # right after that id; either way newest first.
                rows = sorted(self.history.get(channel, []), key=lambda r: int(r["id"]))
                limit = int(request.url.params.get("limit") or 50)
                after = request.url.params.get("after")
                rows = ([r for r in rows if int(r["id"]) > int(after)][:limit] if after
                        else rows[-limit:])
                return ok(list(reversed(rows)), **{"x-ratelimit-bucket": "msgs",
                                                   "x-ratelimit-remaining": "4",
                                                   "x-ratelimit-reset-after": "1"})
            self.next_id += 1
            return ok({"id": str(self.next_id), "channel_id": channel, "content": body["content"]})
        if path.startswith("/interactions/") or path.startswith("/webhooks/"):
            return httpx.Response(204)
        if path == "/users/@me/channels":
            return ok({"id": "800000000000000001", "type": 1})
        return httpx.Response(404, json={"message": "Unknown", "code": 10003})

    def posts(self, prefix: str = "/channels/") -> list[tuple[str, dict]]:
        return [(p, b) for m, p, b in self.requests if m == "POST" and p.startswith(prefix)
                and p.endswith("/messages")]


# --- a fake Gateway -------------------------------------------------------------

class FakeConn(discord_gateway.Connection):
    def __init__(self, gateway: "FakeGateway", url: str):
        self.gateway, self.url = gateway, url
        self.inbox: asyncio.Queue = asyncio.Queue()
        self.sent: list[dict] = []
        self.closed_with: int | None = None

    def push(self, op: int, d=None, t: str | None = None) -> None:
        payload = {"op": op, "d": d}
        if op == 0:
            self.gateway.seq += 1
            payload.update(t=t, s=self.gateway.seq)
        self.inbox.put_nowait(json.dumps(payload))

    def dispatch(self, t: str, d) -> None:
        self.push(0, d, t)

    async def send(self, data: str) -> None:
        if self.closed_with is not None:
            raise GatewayClosed(self.closed_with)
        payload = json.loads(data)
        self.sent.append(payload)
        self.gateway.on_client(self, payload)

    async def recv(self) -> str:
        item = await self.inbox.get()
        if isinstance(item, GatewayClosed):
            raise item
        return item

    async def close(self, code: int = 1000) -> None:
        if self.closed_with is None:
            self.closed_with = code
            self.inbox.put_nowait(GatewayClosed(code))

    def server_close(self, code: int) -> None:
        self.inbox.put_nowait(GatewayClosed(code))


class FakeGateway:
    def __init__(self, interval_ms: int = 40):
        self.interval_ms = interval_ms
        self.conns: list[FakeConn] = []
        self.ack = True
        self.seq = 0
        self.identify_close: int | None = None   # close code sent after Identify

    async def connect(self, url: str) -> FakeConn:
        conn = FakeConn(self, url)
        self.conns.append(conn)
        conn.push(10, {"heartbeat_interval": self.interval_ms})
        return conn

    def on_client(self, conn: FakeConn, payload: dict) -> None:
        op = payload["op"]
        if op == 1 and self.ack:
            conn.push(11)
        elif op == 2:
            if self.identify_close:
                conn.server_close(self.identify_close)
                return
            conn.dispatch("READY", {"v": 10, "user": {"id": BOT_ID, "username": "helper"},
                                    "session_id": f"session-{len(self.conns)}",
                                    "resume_gateway_url": "wss://gateway-us-east1-b.discord.gg",
                                    "guilds": [], "application": {"id": APP_ID, "flags": 0}})
        elif op == 6:
            conn.dispatch("RESUMED", {})

    def sent_ops(self, conn_index: int = -1) -> list[int]:
        return [p["op"] for p in self.conns[conn_index].sent]


async def wait_for(predicate, timeout: float = 2.0) -> None:
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while not predicate():
        if loop.time() > end:
            raise AssertionError("timed out waiting")
        await asyncio.sleep(0.005)


async def no_wait(_seconds: float) -> None:
    await asyncio.sleep(0)


# --- fixtures ---------------------------------------------------------------------

@pytest.fixture(autouse=True)
def clean_state(monkeypatch):
    shutil.rmtree(MOE_DIR / "platforms", ignore_errors=True)
    store._reset_for_tests()
    selection._reset_for_tests()
    credentials.forget()

    async def fake_token(account):
        assert account == "discord-bot"
        return TOKEN
    # Never the real Keychain.
    monkeypatch.setattr(credentials, "read_token_async", fake_token)
    monkeypatch.setattr(credentials, "_security", lambda args: pytest.fail("Keychain touched"))
    registry.adapters()
    original = dict(registry._adapters)
    yield
    registry._adapters.clear()
    registry._adapters.update(original)
    store._reset_for_tests()
    selection._reset_for_tests()
    credentials.forget()
    shutil.rmtree(MOE_DIR / "platforms", ignore_errors=True)


@pytest.fixture
def fake():
    return FakeDiscord()


@pytest.fixture
def sleeps():
    return []


@pytest.fixture
def adapter(fake, sleeps):
    async def record_sleep(seconds):
        sleeps.append(seconds)
    gateway = FakeGateway()
    made = DiscordAdapter(transport=fake.transport(), ws_connect=gateway.connect,
                          sleep=record_sleep, pause=no_wait, jitter=lambda: 0.0)
    made.fake_gateway = gateway
    registry._adapters["discord"] = made
    return made


async def connected(adapter, *, pick=(GENERAL,)):
    status = await adapter.connect()
    assert status.connected, status.detail
    found = await adapter.list_channels()
    assert isinstance(found, Discovery) and found.complete
    selection.set_discovered("discord", found)
    selection.set_selected("discord", list(pick))
    return list(found.channels)


# --- connect and status -----------------------------------------------------------

async def test_connect_reports_bot_and_servers_and_scope(adapter, fake, caplog):
    caplog.set_level(logging.DEBUG)
    status = await adapter.connect()
    assert status.connected and status.state == "connected"
    assert status.account_label == "Helper Bot (bot) · 2 servers"
    assert "not your own DMs" in status.detail and "posted by the bot" in status.detail
    # /ask is registered once for the application.
    await wait_for(lambda: ("POST", f"/applications/{APP_ID}/commands")
                   in [(m, p) for m, p, _ in fake.requests])
    posted = [b for m, p, b in fake.requests if p.endswith("/commands") and m == "POST"][0]
    assert posted["name"] == "ask" and posted["options"][0]["type"] == 3
    assert TOKEN not in caplog.text
    assert TOKEN not in json.dumps(adapter.describe()) + json.dumps(status.to_dict())


async def test_bad_token_is_a_clear_error(adapter, fake):
    fake.token_ok = False
    status = await adapter.connect()
    assert not status.connected and status.state == "error"
    assert "didn't accept the bot token" in status.detail and TOKEN not in status.detail


async def test_missing_token(adapter, monkeypatch):
    async def none(account):
        return None
    monkeypatch.setattr(credentials, "read_token_async", none)
    status = await adapter.connect()
    assert not status.connected and "No Discord bot token" in status.detail


async def test_missing_message_content_intent_names_it_and_where(adapter, fake):
    fake.flags = 0
    status = await adapter.connect()
    assert not status.connected
    assert "Message Content intent" in status.detail
    assert "Bot › Privileged Gateway Intents" in status.detail


async def test_unreachable_discord(adapter, fake):
    fake.queue("GET", "/users/@me", httpx.ConnectError("offline"))
    status = await adapter.connect()
    assert not status.connected and "Couldn't reach Discord" in status.detail


# --- channels ----------------------------------------------------------------------

async def test_list_channels_groups_by_server_and_checks_permissions(adapter):
    await adapter.connect()
    found = await adapter.list_channels()
    assert found.complete and found.complete_groups == {G1, G2}
    by_id = {c.id: c for c in found.channels}
    assert set(by_id) == {GENERAL, RANDOM, THREAD, G2_GENERAL}   # no hidden, no history-less, no voice
    # The server is the group, not part of the label: describe_channel adds it once.
    assert by_id[GENERAL].label == "#general"
    assert by_id[GENERAL].group_label == "Garden Club"
    assert by_id[GENERAL].group_id == G1 and by_id[G2_GENERAL].group_label == "Chess Night"
    assert by_id[THREAD].label == "#general › plans" and by_id[THREAD].group_label == "Garden Club"
    assert all(c.kind == "channel" for c in found.channels)
    assert "Read Message History" in adapter.status().detail


async def test_no_readable_channel_is_reported(adapter, fake, monkeypatch):
    original = fake.route

    def route(method, path, body, request):
        if path.startswith("/guilds/") and path.count("/") == 2:
            gid = path.rsplit("/", 1)[1]
            return httpx.Response(200, json={"id": gid, "owner_id": ASKER, "roles": [
                {"id": gid, "permissions": "0"}, {"id": ROLE_BOT, "permissions": "0"}]})
        return original(method, path, body, request)
    fake.route = route
    await adapter.connect()
    assert (await adapter.list_channels()).channels == ()
    assert "View Channels and Read Message History" in adapter.status().detail


# --- the Gateway ---------------------------------------------------------------------

async def test_identify_heartbeat_and_resume_after_reconnect_request():
    gateway = FakeGateway(interval_ms=30)
    events, states = [], []

    async def on_dispatch(kind, d):
        events.append(kind)
    session = GatewaySession(TOKEN, "wss://gateway.discord.gg", connect=gateway.connect,
                             on_dispatch=on_dispatch, on_state=lambda s, c: states.append(s),
                             jitter=lambda: 0.0, pause=no_wait)
    task = asyncio.create_task(session.run())
    await wait_for(lambda: "READY" in events)
    first = gateway.conns[0]
    assert first.url == "wss://gateway.discord.gg/?v=10&encoding=json"
    identify = [p for p in first.sent if p["op"] == 2][0]["d"]
    assert identify["token"] == TOKEN
    assert identify["intents"] == (1 << 0) | (1 << 9) | (1 << 12) | (1 << 15)
    assert set(identify["properties"]) == {"os", "browser", "device"}
    await wait_for(lambda: gateway.sent_ops(0).count(1) >= 2)    # beats keep going while acked
    first.dispatch("MESSAGE_CREATE", msg(5))
    await wait_for(lambda: "MESSAGE_CREATE" in events)
    first.push(7)                                                # Reconnect
    await wait_for(lambda: "RESUMED" in events)
    second = gateway.conns[1]
    assert second.url.startswith("wss://gateway-us-east1-b.discord.gg/?v=10")
    resume = [p for p in second.sent if p["op"] == 6][0]["d"]
    assert resume == {"token": TOKEN, "session_id": "session-1", "seq": gateway.seq - 1}
    assert session.identifies == 1 and first.closed_with not in (1000, 1001)
    await session.stop()
    await asyncio.wait_for(task, 1)
    assert second.closed_with == 1000


async def test_missing_heartbeat_ack_reconnects_and_resumes():
    gateway = FakeGateway(interval_ms=20)
    gateway.ack = False
    events = []

    async def on_dispatch(kind, d):
        events.append(kind)
    session = GatewaySession(TOKEN, "wss://gateway.discord.gg", connect=gateway.connect,
                             on_dispatch=on_dispatch, jitter=lambda: 0.0, pause=no_wait)
    task = asyncio.create_task(session.run())
    await wait_for(lambda: len(gateway.conns) >= 2 and "RESUMED" in events)
    assert gateway.conns[0].closed_with == 4000        # zombied: not 1000/1001
    assert 6 in gateway.sent_ops(1)
    await session.stop()
    await asyncio.wait_for(task, 1)


async def test_invalid_session_identifies_again_or_resumes():
    gateway = FakeGateway(interval_ms=1000)
    events = []

    async def on_dispatch(kind, d):
        events.append(kind)
    session = GatewaySession(TOKEN, "wss://gateway.discord.gg", connect=gateway.connect,
                             on_dispatch=on_dispatch, jitter=lambda: 0.0, pause=no_wait)
    task = asyncio.create_task(session.run())
    await wait_for(lambda: events.count("READY") == 1)
    gateway.conns[0].push(9, False)                    # not resumable: identify again
    await wait_for(lambda: events.count("READY") == 2)
    assert session.identifies == 2 and session.resumes == 0
    assert 6 not in gateway.sent_ops(1)
    gateway.conns[1].push(9, True)                     # resumable
    await wait_for(lambda: "RESUMED" in events)
    assert session.resumes == 1 and session.identifies == 2
    await session.stop()
    await asyncio.wait_for(task, 1)


@pytest.mark.parametrize("code,expected", [(4014, "Message Content intent"),
                                           (4004, "didn't accept the bot token")])
async def test_fatal_gateway_close_stops_and_explains(adapter, code, expected):
    await connected(adapter)
    adapter.fake_gateway.identify_close = code
    await adapter.start_listener(store.add)
    await wait_for(lambda: adapter.status().state == "error")
    assert expected in adapter.status().detail and not adapter.status().connected
    assert len(adapter.fake_gateway.conns) == 1        # never retried
    assert store.sync_state("discord") == "unavailable"
    await adapter.stop_listener()


async def test_transient_close_reconnects_with_backoff(adapter):
    await connected(adapter)
    await adapter.start_listener(store.add)
    gateway = adapter.fake_gateway
    await wait_for(lambda: gateway.seq >= 1)
    gateway.conns[0].server_close(4000)
    await wait_for(lambda: len(gateway.conns) == 2 and gateway.sent_ops(1).count(6) == 1)
    assert adapter.status().connected
    await adapter.stop_listener()
    assert gateway.conns[1].closed_with == 1000


# --- reading: selection gate, backfill, edits and deletes --------------------------

async def test_listener_backfills_selected_channels_and_stores_only_those(adapter, fake):
    fake.history[RANDOM] = [msg(9, channel=RANDOM, text="not picked")]
    await connected(adapter)
    await adapter.start_listener(store.add)
    await wait_for(lambda: store.sync_state("discord") == "ready")
    fetched = [p for m, p, _ in fake.requests if m == "GET" and p.endswith("/messages")]
    assert fetched == [f"/channels/{GENERAL}/messages"]           # never an unpicked channel
    assert [m.text for m in store.messages("discord")] == ["Lunch at noon?", "Sure, see you"]
    held = store.messages("discord")[0]
    assert held.channel_label == "#general" and held.sender_name == "Robin"
    assert held.url == f"https://discord.com/channels/{G1}/{GENERAL}/{held.message_id}"

    conn = adapter.fake_gateway.conns[0]
    conn.dispatch("MESSAGE_CREATE", msg(20, text="Picked channel"))
    conn.dispatch("MESSAGE_CREATE", msg(21, channel=RANDOM, text="Unpicked channel"))
    conn.dispatch("MESSAGE_CREATE", msg(22, text="beep", author=OTHER_BOT, bot=True))
    conn.dispatch("MESSAGE_CREATE", msg(23, text="", type_=7))           # member joined
    conn.dispatch("MESSAGE_CREATE", msg(24, text="hook", webhook_id="1"))
    conn.dispatch("MESSAGE_CREATE", msg(25, text="Last one"))
    await wait_for(lambda: any(m.text == "Last one" for m in store.messages("discord")))
    texts = [m.text for m in store.messages("discord")]
    assert "Picked channel" in texts and "Unpicked channel" not in texts
    assert "beep" not in texts and "hook" not in texts and len(texts) == 4

    conn.dispatch("MESSAGE_UPDATE", {"id": msg(20)["id"], "channel_id": GENERAL, "guild_id": G1,
                                     "content": "Picked channel (edited)"})
    conn.dispatch("MESSAGE_DELETE", {"id": msg(25)["id"], "channel_id": GENERAL, "guild_id": G1})
    await wait_for(lambda: "Last one" not in [m.text for m in store.messages("discord")])
    assert "Picked channel (edited)" in [m.text for m in store.messages("discord")]
    await adapter.stop_listener()


async def test_backfill_after_a_gap_fetches_only_newer(adapter, fake):
    await connected(adapter)
    await adapter.start_listener(store.add)
    await wait_for(lambda: store.count("discord") == 2)
    gateway = adapter.fake_gateway
    gateway.conns[0].push(9, False)              # session lost: a new READY, a gap to fill
    await wait_for(lambda: len([p for m, p, _ in fake.requests
                                if m == "GET" and p.endswith("/messages")]) == 2)
    fetches = [q for (m, p, _), q in zip(fake.requests, fake.params)
               if m == "GET" and p.endswith("/messages")]
    assert fetches[0] == {"limit": "50"}
    assert fetches[1] == {"limit": "100", "after": msg(2)["id"]}     # only what may be missing
    assert store.count("discord") == 2                               # nothing duplicated
    await adapter.stop_listener()


def _history_fetches(fake) -> list[dict]:
    return [q for (m, p, _), q in zip(fake.requests, fake.params)
            if m == "GET" and p.endswith("/messages")]


async def test_backfill_after_a_long_gap_reads_forward_to_the_newest(adapter, fake):
    await connected(adapter)
    await adapter.start_listener(store.add)
    await wait_for(lambda: store.count("discord") == 2)
    fake.history[GENERAL] += [msg(100 + i, text=f"while away {i}") for i in range(250)]
    adapter.fake_gateway.conns[0].push(9, False)                 # a new session after the gap
    await wait_for(lambda: len(_history_fetches(fake)) == 4)
    await wait_for(lambda: store.count("discord") == 252)
    assert _history_fetches(fake)[1:] == [
        {"limit": "100", "after": msg(2)["id"]},
        {"limit": "100", "after": msg(199)["id"]},
        {"limit": "100", "after": msg(299)["id"]}]
    assert msg(349)["id"] in {m.message_id for m in store.messages("discord")}   # the newest
    await adapter.stop_listener()


async def test_backfill_past_its_page_cap_still_gets_the_newest(adapter, fake):
    await connected(adapter)
    await adapter.start_listener(store.add)
    await wait_for(lambda: store.count("discord") == 2)
    pages = discord_mod.BACKFILL_PAGES
    fake.history[GENERAL] += [msg(100 + i, text=f"while away {i}") for i in range(pages * 100 + 80)]
    adapter.fake_gateway.conns[0].push(9, False)
    await wait_for(lambda: len(_history_fetches(fake)) == pages + 2)
    await wait_for(lambda: store.count("discord") == 2 + pages * 100 + discord_mod.BACKFILL_MESSAGES)
    assert _history_fetches(fake)[-1] == {"limit": str(discord_mod.BACKFILL_MESSAGES)}
    held = {m.message_id for m in store.messages("discord")}
    assert msg(100 + pages * 100 + 79)["id"] in held                  # the newest is held:
    assert msg(100 + pages * 100)["id"] not in held                   # the gap is in the middle
    await adapter.stop_listener()


async def test_a_channel_picked_after_connecting_gets_its_history_now(adapter, fake):
    from service.platforms import api
    await connected(adapter, pick=())                 # the usual order: connect, then pick
    await adapter.start_listener(store.add)
    await wait_for(lambda: store.sync_state("discord") == "ready")
    assert _history_fetches(fake) == []
    await api.set_channels("discord", {"selected": [GENERAL]})
    await wait_for(lambda: store.count("discord") == 2)
    assert [m.text for m in store.messages("discord")] == ["Lunch at noon?", "Sure, see you"]
    await adapter.stop_listener()


async def test_a_pick_during_a_running_backfill_is_read_right_after_it(adapter, fake):
    from service.platforms import api
    fake.history[RANDOM] = [msg(9, channel=RANDOM, text="random talk")]
    await connected(adapter, pick=(RANDOM,))
    gate = asyncio.Event()
    original = adapter._history

    async def held_up(channel_id, after):
        await gate.wait()
        return await original(channel_id, after)
    adapter._history = held_up
    await adapter.start_listener(store.add)
    await wait_for(lambda: adapter._backfill_running)
    await api.set_channels("discord", {"selected": [GENERAL, RANDOM]})
    gate.set()
    await wait_for(lambda: store.count("discord") == 3)
    assert {m.channel_id for m in store.messages("discord")} == {GENERAL, RANDOM}
    await adapter.stop_listener()


def _many_channels(fake, count: int) -> list[str]:
    """`count` more text channels in the second server, each with one message."""
    ids = [f"3000000000001{n:05d}" for n in range(count)]
    listing = [{"id": G2_GENERAL, "type": 0, "name": "general", "permission_overwrites": []}] + [
        {"id": cid, "type": 0, "name": f"room-{n}", "permission_overwrites": []}
        for n, cid in enumerate(ids)]
    route = fake.route

    def with_many(method, path, body, request):
        if path == f"/guilds/{G2}/channels":
            return httpx.Response(200, json=listing)
        return route(method, path, body, request)
    fake.route = with_many
    for n, cid in enumerate(ids):
        fake.history[cid] = [msg(1000 + n, channel=cid, guild=G2, text=f"hello room {n}")]
    return ids


async def test_every_picked_channel_is_backfilled_however_many_are_picked(adapter, fake):
    # A server's "All" pill picks every channel at once: each gets its history.
    rooms = _many_channels(fake, 40)
    await connected(adapter, pick=rooms)
    await adapter.start_listener(store.add)
    await wait_for(lambda: store.sync_state("discord") == "ready")
    fetched = {p.split("/")[2] for m, p, _ in fake.requests if m == "GET" and p.endswith("/messages")}
    assert fetched == set(rooms)
    assert store.count("discord") == 40
    await adapter.stop_listener()


async def test_a_channel_picked_into_a_large_selection_is_read_first(adapter, fake):
    from service.platforms import api
    rooms = _many_channels(fake, 31)
    await connected(adapter, pick=rooms[:30])
    await adapter.start_listener(store.add)
    await wait_for(lambda: store.count("discord") == 30)
    before = len(_history_fetches(fake))
    await api.set_channels("discord", {"selected": rooms})
    await wait_for(lambda: store.count("discord") == 31)
    fetched = [p.split("/")[2] for m, p, _ in fake.requests if m == "GET" and p.endswith("/messages")]
    assert fetched[before] == rooms[30]                        # the new pick, ahead of the rest
    assert "hello room 30" in {m.text for m in store.messages("discord")}
    await adapter.stop_listener()


@pytest.mark.parametrize("failure", [
    httpx.Response(503, json={"message": "Service Unavailable", "code": 0}),
    httpx.ReadTimeout("slow"),
])
async def test_one_channel_failing_its_backfill_leaves_discord_readable(adapter, fake, failure):
    # The Gateway is live and storing messages: one channel's history request
    # failing must not make all of Discord unreadable, or skip the others.
    fake.history[RANDOM] = [msg(9, channel=RANDOM, text="random talk")]
    fake.queue("GET", f"/channels/{GENERAL}/messages", failure)
    await connected(adapter, pick=(GENERAL, RANDOM))
    await adapter.start_listener(store.add)
    await wait_for(lambda: store.sync_state("discord") != "syncing")
    assert store.sync_state("discord") == "ready"
    assert [m.text for m in store.messages("discord")] == ["random talk"]
    assert "Some recent history couldn't be fetched" in adapter.status().detail
    adapter.fake_gateway.conns[0].push(9, False)                 # a later backfill that works
    await wait_for(lambda: store.count("discord") == 3)
    assert "couldn't be fetched" not in adapter.status().detail
    await adapter.stop_listener()


async def test_backfill_skips_a_channel_deselected_meanwhile(adapter, fake):
    await connected(adapter, pick=(GENERAL, RANDOM))
    selection.set_selected("discord", [])
    assert await adapter.backfill() == 0
    assert not [p for m, p, _ in fake.requests if m == "GET" and p.endswith("/messages")]


# --- rate limits -------------------------------------------------------------------

async def test_429_waits_retry_after_then_succeeds(adapter, fake, sleeps):
    await connected(adapter)
    fake.queue("POST", f"/channels/{GENERAL}/messages", httpx.Response(
        429, json={"message": "You are being rate limited.", "retry_after": 0.75, "global": False},
        headers={"retry-after": "1", "x-ratelimit-bucket": "send"}))
    result = await adapter.send(GENERAL, "Hello garden")
    assert result.status == "sent" and sleeps == [0.75]


async def test_exhausted_bucket_waits_before_the_next_request(adapter, fake, sleeps):
    await connected(adapter)
    fake.queue("POST", f"/channels/{GENERAL}/messages", httpx.Response(
        200, json={"id": "700000000000000555"},
        headers={"x-ratelimit-bucket": "send", "x-ratelimit-remaining": "0",
                 "x-ratelimit-reset-after": "2.5"}))
    assert (await adapter.send(GENERAL, "one")).status == "sent"
    assert (await adapter.send(GENERAL, "two")).status == "sent"
    assert len(sleeps) == 1 and 2.0 < sleeps[0] <= 2.5


async def test_a_long_rate_limit_gives_up_without_sending(adapter, fake, sleeps):
    await connected(adapter)
    fake.queue("POST", f"/channels/{GENERAL}/messages", httpx.Response(
        429, json={"message": "slow", "retry_after": 120, "global": True}))
    result = await adapter.send(GENERAL, "hi")
    assert result.status == "not_sent" and sleeps == []


# --- sending -----------------------------------------------------------------------

async def test_send_posts_as_the_bot_with_a_link_and_no_pings(adapter, fake):
    await connected(adapter)
    result = await adapter.send(GENERAL, "@everyone the @here meeting moved")
    assert result.status == "sent" and result.dispatch_started
    assert result.permalink.startswith(f"https://discord.com/channels/{G1}/{GENERAL}/")
    assert "posted as the bot Helper Bot, not as you" in result.display
    (_path, body), = fake.posts()
    assert body["allowed_mentions"] == {"parse": []}


async def test_send_never_pings_even_a_user_mention_in_the_text(adapter, fake):
    # The card shows "<@id>" raw, not a resolved name: text copied from someone
    # else's message must not ping anyone.
    await connected(adapter)
    await adapter.send(GENERAL, f"<@{ASKER}> your plot is ready <@&{ROLE_BOT}> <@!{OTHER_BOT}>")
    (_path, body), = fake.posts()
    assert body["allowed_mentions"] == {"parse": []}


async def test_send_timeout_after_dispatch_is_unknown(adapter, fake):
    await connected(adapter)
    fake.queue("POST", f"/channels/{GENERAL}/messages", httpx.ReadTimeout("slow"))
    result = await adapter.send(GENERAL, "hello")
    assert result.status == "unknown" and result.dispatch_started


async def test_send_that_never_left_is_not_sent(adapter, fake):
    await connected(adapter)
    fake.queue("POST", f"/channels/{GENERAL}/messages", httpx.ConnectError("offline"))
    result = await adapter.send(GENERAL, "hello")
    assert result.status == "not_sent" and result.dispatch_started is False


async def test_send_refused_by_discord_is_not_called_unsent_for_certain(adapter, fake):
    await connected(adapter)
    fake.queue("POST", f"/channels/{GENERAL}/messages",
               httpx.Response(403, json={"message": "Missing Permissions", "code": 50013}))
    result = await adapter.send(GENERAL, "hello")
    assert result.status == "not_sent" and result.dispatch_started is True
    assert result.refused_by_platform is True and "permission" in result.error


@pytest.mark.parametrize("answer", [
    httpx.Response(404, json={"message": "Unknown Channel", "code": 10003}),
    httpx.Response(400, json={"message": "Invalid Form Body", "code": 50035}),
])
async def test_other_discord_4xx_refusals_are_proven_not_sent(adapter, fake, answer):
    await connected(adapter)
    fake.queue("POST", f"/channels/{GENERAL}/messages", answer)
    result = await adapter.send(GENERAL, "hello")
    assert result.status == "not_sent" and result.refused_by_platform is True


async def test_a_final_429_is_a_refusal_after_its_retries(adapter, fake, sleeps):
    await connected(adapter)
    limited = lambda: httpx.Response(429, json={"message": "slow", "retry_after": 0.1,  # noqa: E731
                                                "global": False})
    fake.queue("POST", f"/channels/{GENERAL}/messages", *[limited() for _ in range(4)])
    result = await adapter.send(GENERAL, "hello")
    assert result.status == "not_sent" and result.refused_by_platform is True
    assert len(fake.posts()) == 4 and len(sleeps) == 3


@pytest.mark.parametrize("answer", [
    httpx.Response(500, json={"message": "Internal error", "code": 0}),
    httpx.Response(403, text="<html>blocked</html>"),             # not Discord's readable answer
    httpx.ReadTimeout("slow"),
    httpx.RemoteProtocolError("dropped"),
])
async def test_never_a_refusal_for_5xx_unreadable_timeouts_or_drops(adapter, fake, answer):
    await connected(adapter)
    fake.queue("POST", f"/channels/{GENERAL}/messages", answer)
    result = await adapter.send(GENERAL, "hello")
    assert result.status == "unknown" and result.refused_by_platform is False


async def test_send_right_after_a_restart_checks_the_one_channel(fake, sleeps):
    await connected(_fresh(fake))
    restarted = _fresh(fake)                       # picked channels kept, nothing discovered
    fake.requests.clear()
    assert (await restarted.connect()).connected
    await asyncio.sleep(0.01)                      # let /ask registration finish
    assert not any(p.endswith("/channels") or "threads" in p or "/members/" in p
                   for m, p, _ in fake.requests)   # connect does no channel discovery
    fake.requests.clear()
    result = await restarted.send(GENERAL, "Back again")
    assert result.status == "sent"
    assert ("GET", f"/channels/{GENERAL}") in [(m, p) for m, p, _ in fake.requests]
    assert not any(p.endswith("/channels") or "threads" in p for m, p, _ in fake.requests)


async def test_send_after_restart_refuses_cleanly_when_it_cannot_check(fake):
    await connected(_fresh(fake))
    restarted = _fresh(fake)
    await restarted.connect()
    fake.queue("GET", f"/channels/{GENERAL}", httpx.ConnectError("offline"))
    result = await restarted.send(GENERAL, "hi")
    assert result.status == "not_sent" and result.dispatch_started is False
    assert fake.posts() == []


async def test_send_after_restart_refuses_where_the_bot_may_not_post(fake):
    original = fake.route

    def route(method, path, body, request):
        if path == f"/guilds/{G1}":
            return httpx.Response(200, json={"id": G1, "owner_id": ASKER, "roles": [
                {"id": G1, "permissions": str(VIEW_CHANNEL | READ_MESSAGE_HISTORY)},
                {"id": ROLE_BOT, "permissions": "0"}]})
        return original(method, path, body, request)
    await connected(_fresh(fake))
    fake.route = route
    restarted = _fresh(fake)
    await restarted.connect()
    result = await restarted.send(GENERAL, "hi")
    assert result.status == "not_sent" and result.dispatch_started is False
    assert "isn't allowed to post" in result.error and fake.posts() == []


def _fresh(fake) -> DiscordAdapter:
    async def no_sleep(_s):
        return None
    made = DiscordAdapter(transport=fake.transport(), ws_connect=FakeGateway().connect,
                          sleep=no_sleep, pause=no_wait, jitter=lambda: 0.0)
    registry._adapters["discord"] = made
    return made


async def test_a_delete_uses_store_remove(adapter, monkeypatch):
    await connected(adapter)
    adapter._sink = store.add
    adapter._on_message(msg(30, text="to be deleted"))
    monkeypatch.setattr(store, "replace", lambda *a, **k: pytest.fail("full replace on delete"))
    adapter._forget(GENERAL, [msg(30)["id"]])
    assert store.messages("discord") == []


async def test_send_never_reaches_an_unpicked_channel_or_overlong_text(adapter, fake):
    await connected(adapter)
    assert (await adapter.send(RANDOM, "hi")).dispatch_started is False
    assert (await adapter.send(GENERAL, "x" * 2001)).dispatch_started is False
    assert fake.posts() == []


async def test_resolve_target_exactly_one_channel(adapter):
    await connected(adapter, pick=(GENERAL, G2_GENERAL, THREAD))
    refused = adapter.resolve_target("#general")
    assert isinstance(refused, str) and "Garden Club" in refused and "Chess Night" in refused
    channel_id, display = adapter.resolve_target("general in Chess Night")
    assert channel_id == G2_GENERAL and "posted as the bot Helper Bot, not as you" in display
    assert adapter.resolve_target("plans")[0] == THREAD
    assert isinstance(adapter.resolve_target("#random"), str)       # not picked


async def test_send_chat_tool_card_and_receipt(adapter, fake):
    import service.tools  # noqa: F401
    from service.tools.action_tools import _chat_preview
    from service.tools.registry import REGISTRY
    await connected(adapter, pick=(G2_GENERAL,))
    card = _chat_preview({"app": "discord", "to": "#general", "text": "Board is set."})
    assert "posted as the bot Helper Bot, not as you" in card
    result = await REGISTRY["send_chat"].func(app="discord", to="#general", text="Board is set.")
    assert result == ("Sent to Discord channel #general in Chess Night, posted as the bot "
                      "Helper Bot, not as you.")


async def test_a_reply_sent_through_harbor_answers_an_earlier_mention(adapter, fake):
    # The owner's reply posted by send_chat is theirs ("out"), whichever arrives
    # first: Discord's answer to the post or the Gateway's copy of it. The bot's
    # other posts (answers to people who ask it) are not the owner's words.
    from service.assistant import chat_attention
    await connected(adapter)
    await adapter.start_listener(store.add)
    await wait_for(lambda: store.sync_state("discord") == "ready")
    conn = adapter.fake_gateway.conns[0]
    later = lambda minute: f"2026-12-01T10:{minute:02d}:00+00:00"  # noqa: E731
    conn.dispatch("MESSAGE_CREATE", msg(70, text="@Robin can you bring the projector Saturday?",
                                        name="Sam", timestamp=later(5)))
    conn.dispatch("MESSAGE_CREATE", msg(71, text="Plot day is Saturday.", author=BOT_ID,
                                        name="Helper Bot", bot=True, timestamp=later(6)))
    await wait_for(lambda: store.count("discord") == 4)
    when = store.messages("discord")[-1].timestamp + 60
    owners = ["Robin Vale"]
    assert len(chat_attention._candidates(store.messages("discord"), owners, when, 86400)) == 1

    first = await adapter.send(GENERAL, "Yes, I'll bring it")      # the post, then its copy
    posted = first.extra["message_id"]
    conn.dispatch("MESSAGE_CREATE", {**msg(0, text="Yes, I'll bring it", author=BOT_ID,
                                           name="Helper Bot", bot=True, timestamp=later(7)),
                                     "id": posted})
    await wait_for(lambda: any(m.message_id == posted for m in store.messages("discord")))
    held = {m.message_id: m for m in store.messages("discord")}
    assert held[posted].direction == "out" and held[posted].sender_name == "Helper Bot (your bot)"
    assert held[msg(71)["id"]].direction == "in"                    # not sent for the owner
    when = held[posted].timestamp + 60
    assert chat_attention._candidates(store.messages("discord"), owners, when, 86400) == []

    copy_first = str(fake.next_id + 1)                               # the copy, then the post
    conn.dispatch("MESSAGE_CREATE", {**msg(0, text="See you there", author=BOT_ID,
                                           name="Helper Bot", bot=True, timestamp=later(8)),
                                     "id": copy_first})
    await wait_for(lambda: any(m.message_id == copy_first for m in store.messages("discord")))
    assert (await adapter.send(GENERAL, "See you there")).extra["message_id"] == copy_first
    assert {m.message_id: m for m in store.messages("discord")}[copy_first].direction == "out"
    await adapter.stop_listener()


# --- the bot: /ask, mentions, DMs ----------------------------------------------------

@pytest.fixture
def delegate_calls(monkeypatch):
    from service import delegate
    calls, replies = [], []

    async def handle(request):
        calls.append(request)
        return replies.pop(0) if replies else None
    monkeypatch.setattr(delegate, "handle", handle)
    return calls, replies


def interaction(question: str = "Is the plot free Saturday?", *, guild: str = G1):
    data = {"id": "900000000000000001", "application_id": APP_ID, "type": 2, "token": "itok-1",
            "channel_id": GENERAL, "channel": {"id": GENERAL, "type": 0},
            "data": {"name": "ask", "type": 1,
                     "options": [{"name": "question", "type": 3, "value": question}]}}
    if guild:
        data.update(guild_id=guild, context=0, member={
            "nick": "Robin R", "user": {"id": ASKER, "username": "robin"}})
    else:
        data.update(context=1, user={"id": ASKER, "username": "robin", "global_name": "Robin"})
    return data


async def test_slash_command_defers_then_answers_privately(adapter, fake, delegate_calls):
    from service.delegate import DelegateReply
    calls, replies = delegate_calls
    await connected(adapter)
    replies.append(DelegateReply("Saturday is free after 2.", "private"))
    await discord_bot.on_interaction(adapter, interaction())
    request = calls[0]
    assert (request.platform, request.workspace_id, request.channel_id) == ("discord", G1, GENERAL)
    assert request.asker_id == ASKER and request.asker_name == "Robin R"
    assert request.text == "Is the plot free Saturday?" and request.private_possible is True
    deferred = [b for m, p, b in fake.requests if p.endswith("/callback")]
    assert deferred == [{"type": 5, "data": {"flags": 64}}]          # acknowledged, ephemeral
    edits = [(m, b) for m, p, b in fake.requests if p.endswith("/messages/@original")]
    assert edits == [("PATCH", {"content": "Saturday is free after 2.",
                                "allowed_mentions": {"parse": []}})]
    assert fake.posts() == []                                       # nothing in the channel


async def test_slash_command_channel_reply_and_none(adapter, fake, delegate_calls):
    from service.delegate import DelegateReply
    calls, replies = delegate_calls
    await connected(adapter)
    replies.append(DelegateReply("Everyone: plot day is Saturday.", "channel"))
    await discord_bot.on_interaction(adapter, interaction())
    (path, body), = fake.posts()
    assert path == f"/channels/{GENERAL}/messages" and body["allowed_mentions"] == {"parse": []}
    fake.requests.clear()
    await discord_bot.on_interaction(adapter, interaction())        # handle() returns None
    assert fake.posts() == []
    assert [m for m, p, _ in fake.requests if p.endswith("@original")] == ["DELETE"]


async def test_mention_with_private_only_reply_posts_nothing(adapter, fake, delegate_calls):
    from service.delegate import DelegateReply
    calls, replies = delegate_calls
    await connected(adapter)
    replies.append(DelegateReply("Only for you.", "private"))
    await adapter.start_listener(store.add)
    await wait_for(lambda: store.sync_state("discord") == "ready")
    conn = adapter.fake_gateway.conns[0]
    conn.dispatch("MESSAGE_CREATE", msg(40, channel=RANDOM, text=f"<@{BOT_ID}> is the plot free?"))
    await wait_for(lambda: calls)
    await asyncio.sleep(0.05)
    assert calls[0].text == "is the plot free?" and calls[0].private_possible is False
    assert fake.posts() == [] and not [p for m, p, _ in fake.requests if "/users/@me/channels" in p]
    assert store.messages("discord", RANDOM) == []                  # unpicked: not stored
    await adapter.stop_listener()


async def test_mention_with_channel_reply_replies_without_pings(adapter, fake, delegate_calls):
    from service.delegate import DelegateReply
    calls, replies = delegate_calls
    await connected(adapter)
    replies.append(DelegateReply("Yes, it's free.", "channel"))
    await discord_bot.on_message(adapter, msg(41, text=f"<@!{BOT_ID}> free?"))
    (path, body), = fake.posts()
    assert path == f"/channels/{GENERAL}/messages"
    assert body["allowed_mentions"] == {"parse": [], "replied_user": True}
    assert body["message_reference"]["message_id"] == msg(41)["id"]


async def test_dm_to_the_bot_is_private_and_answered_there(adapter, fake, delegate_calls):
    from service.delegate import DelegateReply
    calls, replies = delegate_calls
    await connected(adapter)
    replies.append(DelegateReply("Just between us: yes.", "private"))
    dm = msg(42, channel="800000000000000001", text="free saturday?", guild="")
    dm.pop("guild_id")
    assert discord_bot.addresses_bot(dm, BOT_ID)
    await discord_bot.on_message(adapter, dm)
    assert calls[0].private_possible is True and calls[0].workspace_id == ""
    (path, body), = fake.posts()
    assert path == "/channels/800000000000000001/messages" and "message_reference" not in body


async def test_bots_and_itself_are_ignored_and_flood_guard(adapter, fake, delegate_calls):
    calls, _ = delegate_calls
    await connected(adapter)
    await discord_bot.on_message(adapter, msg(50, text=f"<@{BOT_ID}> hi", author=OTHER_BOT, bot=True))
    await discord_bot.on_message(adapter, msg(51, text=f"<@{BOT_ID}> hi", author=BOT_ID))
    assert calls == []
    for i in range(8):
        await discord_bot.on_message(adapter, msg(60 + i, text=f"<@{BOT_ID}> q{i}"))
    assert len(calls) == discord_bot.FLOOD_LIMIT


async def test_disconnect_drops_the_token_and_stops(adapter):
    await connected(adapter)
    await adapter.start_listener(store.add)
    await wait_for(lambda: store.sync_state("discord") == "ready")
    await adapter.disconnect()
    assert adapter._token == "" and adapter._rest is None and not adapter.status().connected
    assert adapter.fake_gateway.conns[-1].closed_with == 1000
    assert discord_mod.ADAPTER is not adapter


# --- later replies drained from the delegate --------------------------------------

@pytest.fixture
def drained(monkeypatch):
    from service import delegate
    queue, calls = [], []

    async def drain(platform):
        calls.append(platform)
        items, queue[:] = list(queue), []
        return items
    monkeypatch.setattr(delegate, "drain", drain)
    return queue, calls


def delivery(asker: str = ASKER, text: str = "Robin is free at 3 now."):
    from service.delegate.engine import Delivery
    return Delivery("discord", G1, GENERAL, asker, "", text, "fu-1")


async def test_a_drained_reply_becomes_a_dm_to_that_asker(adapter, fake, drained):
    queue, calls = drained
    await connected(adapter)
    queue.append(delivery())
    assert await discord_bot.deliver_drained(adapter) == 1
    assert calls == ["discord"]
    opened = [b for m, p, b in fake.requests if p == "/users/@me/channels"]
    assert opened == [{"recipient_id": ASKER}]
    (path, body), = fake.posts()
    assert path == "/channels/800000000000000001/messages"       # the DM, not a server channel
    assert body == {"content": "Robin is free at 3 now.", "allowed_mentions": {"parse": []}}


async def test_an_undeliverable_reply_is_dropped_silently(adapter, fake, drained):
    queue, _ = drained
    await connected(adapter)
    fake.queue("POST", "/channels/800000000000000001/messages", httpx.Response(
        403, json={"message": "Cannot send messages to this user", "code": 50007}))
    queue.extend([delivery(), delivery(text="second")])
    assert await discord_bot.deliver_drained(adapter) == 1          # the first dropped, no retry
    assert [b["content"] for _, b in fake.posts()] == ["Robin is free at 3 now.", "second"]
    assert queue == []
    assert not [p for _, p in fake.posts() if p == f"/channels/{GENERAL}/messages"]


async def test_nothing_is_drained_while_disconnected(adapter, fake, drained):
    queue, calls = drained
    queue.append(delivery())
    assert await discord_bot.deliver_drained(adapter) == 0           # never connected
    await connected(adapter)
    await adapter.disconnect()
    assert await discord_bot.deliver_drained(adapter) == 0
    assert calls == [] and queue and fake.posts() == []


async def test_the_listener_drains_about_once_a_minute_and_stops_with_it(fake, drained):
    queue, calls = drained
    made = DiscordAdapter(transport=fake.transport(), ws_connect=FakeGateway().connect,
                          pause=no_wait, jitter=lambda: 0.0, drain_interval=0.02)
    registry._adapters["discord"] = made
    assert made.drain_interval == 0.02 and DiscordAdapter().drain_interval == 60.0
    await connected(made)
    queue.append(delivery())
    await made.start_listener(store.add)
    await wait_for(lambda: any(p == "/users/@me/channels" for m, p, _ in fake.requests))
    await made.stop_listener()
    seen = len(calls)
    await asyncio.sleep(0.06)
    assert len(calls) == seen                                       # stopped with the listener


# --- review repairs: partial discovery (M4) --------------------------------------

async def _refresh(adapter):
    """The notch's "Refresh list": POST /platforms/discord/channels/refresh. The
    route's native-only checks are covered in test_platforms.py; this calls its
    handler on the test's own event loop (the adapter's HTTP client lives there)."""
    from service.platforms import api
    return await api.refresh_channels("discord")


def _rename(fake, path: str, channel_id: str, name: str) -> None:
    original = fake.route

    def route(method, p, body, request):
        answer = original(method, p, body, request)
        if p == path:
            rows = answer.json()
            for row in rows:
                if row["id"] == channel_id:
                    row["name"] = name
            return httpx.Response(200, json=rows)
        return answer
    fake.route = route


@pytest.mark.parametrize("path,answer,failing", [
    (f"/guilds/{G2}/channels", httpx.Response(500, json={"message": "oops", "code": 0}), G2),
    (f"/guilds/{G2}", httpx.Response(403, json={"message": "Missing Access", "code": 50001}), G2),
    (f"/guilds/{G1}/threads/active", httpx.Response(503, json={"message": "busy", "code": 0}), G1),
    (f"/guilds/{G1}/threads/active", httpx.Response(403, json={"message": "no", "code": 50001}), G1),
    (f"/guilds/{G2}/members/{BOT_ID}", httpx.ReadTimeout("slow"), G2),
    (f"/guilds/{G1}/channels", httpx.Response(200, text="not json"), G1),
])
async def test_one_failing_server_keeps_its_chats_and_every_pick(adapter, fake, path, answer,
                                                                 failing):
    await connected(adapter, pick=(GENERAL, THREAD, G2_GENERAL))
    store.add(adapter._record(msg(70, channel=G2_GENERAL, guild=G2, text="keep me")))
    store.add(adapter._record(msg(71, channel=THREAD, text="thread keep")))
    healthy = G1 if failing == G2 else G2
    # The healthy server still refreshes (a renamed channel shows its new name).
    renamed_id = RANDOM if healthy == G1 else G2_GENERAL
    _rename(fake, f"/guilds/{healthy}/channels", renamed_id, "renamed")
    fake.queue("GET", path, answer)
    found = await adapter.list_channels()
    assert found.complete is False and failing not in found.complete_groups
    assert healthy in found.complete_groups
    fake.queue("GET", path, answer)
    payload = await _refresh(adapter)
    labels = {c["id"]: c["label"] for c in payload["channels"]}
    assert labels[renamed_id] == "#renamed"
    assert {GENERAL, THREAD, G2_GENERAL} <= set(labels)          # nothing retired
    assert set(payload["selected"]) == {GENERAL, THREAD, G2_GENERAL}
    assert selection.missing("discord") == frozenset()           # nothing marked not found
    assert [m.text for m in store.messages("discord", G2_GENERAL)] == ["keep me"]
    assert [m.text for m in store.messages("discord", THREAD)] == ["thread keep"]


async def test_a_failing_server_list_changes_nothing(adapter, fake):
    await connected(adapter, pick=(GENERAL, G2_GENERAL))
    before = [c.to_dict() for c in selection.discovered("discord")]
    fake.queue("GET", "/users/@me/guilds", httpx.Response(502, json={"message": "bad", "code": 0}))
    payload = await _refresh(adapter)
    assert payload["channels"] == before and set(payload["selected"]) == {GENERAL, G2_GENERAL}


async def test_a_rejected_token_during_discovery_keeps_the_picks(adapter, fake):
    await connected(adapter, pick=(GENERAL,))
    store.add(adapter._record(msg(72, text="still here")))
    fake.token_ok = False
    await _refresh(adapter)
    assert selection.selected("discord") == {GENERAL}
    assert selection.missing("discord") == frozenset()
    assert [m.text for m in store.messages("discord")] == ["still here"]
    assert not adapter.status().connected


async def test_servers_past_the_scan_cap_keep_their_channels(adapter, fake, monkeypatch):
    from service.platforms import discord_channels
    await connected(adapter, pick=(GENERAL, G2_GENERAL))
    monkeypatch.setattr(discord_channels, "MAX_GUILDS", 1)
    found = await adapter.list_channels()
    assert found.complete is False and found.complete_groups == {G1}
    await _refresh(adapter)
    assert selection.selected("discord") == {GENERAL, G2_GENERAL}
    assert selection.missing("discord") == frozenset()
    assert selection.channel("discord", G2_GENERAL) is not None


async def test_a_server_the_bot_left_is_marked_not_found_not_erased(adapter, fake):
    import service.tools  # noqa: F401
    from service.tools.registry import REGISTRY, not_sent_receipt
    await connected(adapter, pick=(GENERAL, G2_GENERAL))
    store.add(adapter._record(msg(73, channel=G2_GENERAL, guild=G2, text="left server")))
    original = fake.route

    def route(method, path, body, request):
        if path == "/users/@me/guilds":
            return httpx.Response(200, json=[{"id": G1, "name": "Garden Club"}])
        return original(method, path, body, request)
    fake.route = route
    found = await adapter.list_channels()
    assert found.complete is True and found.complete_groups == {G1}
    payload = await _refresh(adapter)
    # A complete listing: the picked chat stays, with its messages, marked not found.
    assert selection.selected("discord") == {GENERAL, G2_GENERAL}
    assert selection.missing("discord") == {G2_GENERAL}
    assert payload["missing"] == [G2_GENERAL]
    assert [m.text for m in store.messages("discord", G2_GENERAL)] == ["left server"]
    # Nothing goes to it.
    direct = await adapter.send(G2_GENERAL, "hello")
    assert direct.status == "not_sent" and direct.dispatch_started is False
    via_tool = await REGISTRY["send_chat"].func(app="discord", to="general in Chess Night",
                                                text="hello")
    assert not_sent_receipt(REGISTRY["send_chat"], via_tool)
    assert fake.posts() == []


def _archive_thread(fake, *, gone: bool = False) -> None:
    """The thread drops out of the active list: archived, or deleted (404)."""
    original = fake.route

    def route(method, path, body, request):
        if path == f"/guilds/{G1}/threads/active":
            return httpx.Response(200, json={"threads": [], "members": []})
        if path == f"/channels/{THREAD}" and method == "GET":
            if gone:
                return httpx.Response(404, json={"message": "Unknown Channel", "code": 10003})
            return httpx.Response(200, json={
                "id": THREAD, "type": 11, "name": "plans", "parent_id": GENERAL, "guild_id": G1,
                "thread_metadata": {"archived": True, "locked": False}})
        return original(method, path, body, request)
    fake.route = route


async def test_a_picked_thread_that_archives_is_not_marked_not_found(adapter, fake):
    await connected(adapter, pick=(GENERAL, THREAD))
    _archive_thread(fake)
    payload = await _refresh(adapter)
    assert payload["missing"] == [] and THREAD in [c["id"] for c in payload["channels"]]
    result = await adapter.send(THREAD, "Still on for Saturday?")
    assert result.status == "not_sent" and result.dispatch_started is False
    assert "archived" in result.error and fake.posts() == []
    restarted = _fresh(fake)                         # after a restart, the one-channel check
    await restarted.connect()
    again = await restarted.send(THREAD, "Still on for Saturday?")
    assert again.dispatch_started is False and "archived" in again.error


async def test_a_thread_that_becomes_active_again_is_posted_to_after_a_refusal(adapter, fake):
    await connected(adapter, pick=(GENERAL, THREAD))
    active = fake.route
    _archive_thread(fake)
    await _refresh(adapter)
    refused = await adapter.send(THREAD, "Still on for Saturday?")
    assert refused.status == "not_sent" and "archived" in refused.error
    fake.route = active                              # someone posts: Discord unarchives it
    result = await adapter.send(THREAD, "Still on for Saturday?")
    assert result.status == "sent" and [p for p, _ in fake.posts()] == [
        f"/channels/{THREAD}/messages"]


async def test_a_thread_still_archived_stays_refused_and_a_failed_recheck_keeps_it(adapter, fake):
    await connected(adapter, pick=(GENERAL, THREAD))
    active = fake.route
    _archive_thread(fake)
    await _refresh(adapter)
    fake.queue("GET", f"/channels/{THREAD}", httpx.Response(500, json={"message": "oops"}))
    first = await adapter.send(THREAD, "Still on for Saturday?")
    assert first.status == "not_sent" and "archived" in first.error
    again = await adapter.send(THREAD, "Still on for Saturday?")
    assert again.status == "not_sent" and "archived" in again.error and fake.posts() == []
    fake.route = active
    assert (await adapter.send(THREAD, "Still on for Saturday?")).status == "sent"


async def test_a_picked_thread_that_was_deleted_is_marked_not_found(adapter, fake):
    await connected(adapter, pick=(GENERAL, THREAD))
    _archive_thread(fake, gone=True)
    payload = await _refresh(adapter)
    assert payload["missing"] == [THREAD]


# --- review repairs: Gateway hosts (L5) -------------------------------------------

@pytest.mark.parametrize("url,ok", [
    ("wss://gateway.discord.gg", True),
    ("wss://gateway-us-east1-b.discord.gg/", True),
    ("wss://gateway.discord.com", True),
    ("ws://gateway.discord.gg", False),
    ("https://gateway.discord.gg", False),
    ("wss://discord.gg.attacker.example", False),
    ("wss://attackerdiscord.gg", False),
    ("wss://user:pw@gateway.discord.gg", False),
    ("wss://gateway.discord.gg:8443", False),
    ("wss://gateway.discord.gg/elsewhere", False),
    ("wss://gateway.discord.gg/?v=6", False),
    ("", False),
])
def test_only_discord_gateway_hosts_get_the_token(url, ok):
    assert discord_gateway.safe_gateway_url(url) is ok


async def test_an_unchecked_gateway_url_falls_back_to_the_default(adapter, fake):
    original = fake.route

    def route(method, path, body, request):
        if path == "/gateway/bot":
            return httpx.Response(200, json={"url": "ws://gateway.attacker.example"})
        return original(method, path, body, request)
    fake.route = route
    await connected(adapter)
    await adapter.start_listener(store.add)
    await wait_for(lambda: adapter.fake_gateway.conns)
    assert adapter.fake_gateway.conns[0].url == "wss://gateway.discord.gg/?v=10&encoding=json"
    await adapter.stop_listener()


async def test_an_unchecked_resume_url_identifies_afresh_on_the_default():
    gateway = FakeGateway(interval_ms=1000)
    events = []
    real = gateway.on_client

    def on_client(conn, payload):
        if payload["op"] == 2:
            conn.dispatch("READY", {"user": {"id": BOT_ID}, "session_id": "s-1",
                                    "resume_gateway_url": "wss://resume.attacker.example"})
            return
        real(conn, payload)
    gateway.on_client = on_client

    async def on_dispatch(kind, d):
        events.append(kind)
    session = GatewaySession(TOKEN, "wss://gateway.discord.gg", connect=gateway.connect,
                             on_dispatch=on_dispatch, jitter=lambda: 0.0, pause=no_wait)
    task = asyncio.create_task(session.run())
    await wait_for(lambda: events.count("READY") == 1)
    gateway.conns[0].push(7)                          # Reconnect
    await wait_for(lambda: events.count("READY") == 2)
    assert all("attacker" not in c.url for c in gateway.conns)
    assert 6 not in gateway.sent_ops(1) and 2 in gateway.sent_ops(1)
    await session.stop()
    await asyncio.wait_for(task, 1)


# --- review repairs: labels carry the server, names bounded (B1/M6) ----------------

async def test_names_are_cleaned_bounded_and_the_server_shown_once(adapter, fake):
    from service.platforms.base import LABEL_LIMIT
    from service.platforms.names import NAME_LIMIT, registered
    original = fake.route
    noisy = "Garden\u202e Club\n\x07" + "x" * 300

    def route(method, path, body, request):
        if path == "/users/@me/guilds":
            return httpx.Response(200, json=[{"id": G1, "name": noisy}])
        if path == f"/guilds/{G1}/channels":
            rows = original(method, path, body, request).json()
            rows[0]["name"] = "gen\u200beral\t" + "y" * 300
            return httpx.Response(200, json=rows)
        return original(method, path, body, request)
    fake.route = route
    await adapter.connect()
    found = {c.id: c for c in (await adapter.list_channels()).channels}
    general, thread = found[GENERAL], found[THREAD]
    for text in (general.label, general.group_label, thread.label):
        assert not any(ch in text for ch in "\u202e\u200b\n\t\x07")
    assert len(general.label) <= LABEL_LIMIT and len(thread.label) <= LABEL_LIMIT
    assert len(general.group_label) <= NAME_LIMIT
    assert general.group_label.startswith("Garden Club x")
    assert general.label.startswith("#general yyy") and "Garden" not in general.label
    assert thread.label.startswith("#general yyy") and thread.label.endswith(" › plans")
    selection.set_discovered("discord", list(found.values()))
    selection.set_selected("discord", [GENERAL])
    line = adapter.describe_target(GENERAL)
    assert line.startswith(f"Discord channel {general.label} in {general.group_label}")
    assert line.count("Garden Club") == 1
    assert line.endswith(", posted as the bot Helper Bot, not as you")
    # Mention targets are registered for cloud masking, not only senders.
    adapter._text({"content": f"hi <@{OTHER_BOT}>", "mentions": [
        {"id": OTHER_BOT, "username": "x", "global_name": "Quinn Mentioned"}]})
    assert "Quinn Mentioned" in registered()


async def test_the_bound_card_and_receipt_name_the_server_and_the_bot(adapter, fake):
    # prepare → confirm card → bound send → receipt, all through the shared code.
    import service.tools  # noqa: F401
    from service.tools.action_tools import _prepare_chat, confirm_preview
    from service.tools.registry import REGISTRY
    await connected(adapter, pick=(GENERAL, G2_GENERAL))
    args, refused = _prepare_chat({"app": "discord", "to": "general in Chess Night",
                                   "text": "Board is set."})
    assert refused is None
    line = "Discord channel #general in Chess Night, posted as the bot Helper Bot, not as you"
    card = confirm_preview("send_chat", args)
    assert line in card and "Garden Club" not in card and card.count("Chess Night") == 1
    receipt = await REGISTRY["send_chat"].func(**args)
    assert line in receipt and receipt.startswith("Sent to")
    (path, _body), = fake.posts()
    assert path == f"/channels/{G2_GENERAL}/messages"


def test_setup_steps_say_to_keep_the_bot_private():
    """A public bot can be added to any server by anyone with its id; strangers there would
    use up the delegate's shared limits. The setup steps say to turn that off."""
    first = DiscordAdapter.setup.steps[0]
    assert "turn off Public Bot" in first and "Requires OAuth2 Code Grant" in first


# --- the interaction token never leaves the request -------------------------------
# An interaction's token is part of the callback and follow-up URL paths. A
# failed request on those paths (unreachable, timeout, 4xx, 5xx) must not put it
# in a log record, an exception we raise, or anything kept afterwards.

ITOKEN = "aW50ZXJhY3Rpb24" + "-" + "Qx9" * 12        # invented, built from parts


def _failures(path: str, method: str):
    def boom(cls):
        def raise_(request):
            raise cls(f"synthetic failure for {request.url}", request=request)
        return raise_
    return [
        boom(httpx.ConnectError),
        boom(httpx.ReadTimeout),
        lambda request: httpx.Response(404, json={"message": f"Unknown {request.url}", "code": 10015}),
        lambda request: httpx.Response(500, text=f"upstream error at {request.url}"),
    ]


def _token_free(*texts) -> bool:
    return not any(ITOKEN in str(t) for t in texts)


@pytest.mark.parametrize("method,path", [
    ("POST", f"/interactions/900000000000000001/{ITOKEN}/callback"),
    ("PATCH", f"/webhooks/{APP_ID}/{ITOKEN}/messages/@original"),
    ("DELETE", f"/webhooks/{APP_ID}/{ITOKEN}/messages/@original"),
])
async def test_a_failed_interaction_request_never_shows_its_token(method, path, caplog):
    import traceback
    from service.platforms.discord_rest import DiscordError, DiscordREST, redact_path
    caplog.set_level(logging.DEBUG)
    for answer in _failures(path, method):
        rest = DiscordREST(TOKEN, transport=httpx.MockTransport(answer), sleep=no_wait)
        try:
            with pytest.raises(DiscordError) as caught:
                await rest.request(method, path, json={"type": 5})
        finally:
            await rest.aclose()
        exc = caught.value
        assert exc.__context__ is None and exc.__cause__ is None
        shown = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
        assert _token_free(str(exc), repr(exc), exc.args, shown)
        assert TOKEN not in shown
        assert _token_free(repr(rest._buckets), repr(rest._route_bucket))
    # A successful call is logged by httpx (when its logger is on) with the path redacted.
    rest = DiscordREST(TOKEN, transport=httpx.MockTransport(lambda r: httpx.Response(204)),
                       sleep=no_wait)
    try:
        await rest.request(method, path)
    finally:
        await rest.aclose()
    assert _token_free(caplog.text, *(r.getMessage() for r in caplog.records))
    assert "[token]" in caplog.text
    assert redact_path(f"https://discord.com/api/v10{path}") == \
        f"https://discord.com/api/v10{path}".replace(ITOKEN, "[token]")


@pytest.mark.parametrize("name", ["httpx", "httpcore", "httpcore.connection", "httpcore.http11",
                                  "httpcore.http2", "httpcore.proxy", "httpx.future_child"])
def test_a_token_path_is_scrubbed_from_any_httpx_or_httpcore_logger(name, caplog):
    """httpcore logs from child loggers, which a filter on the parent logger
    never sees: the record itself is rewritten, whichever logger made it."""
    from service.platforms import discord_rest
    discord_rest.install_log_redaction()      # a second call adds no second wrapper
    url = f"https://discord.com/api/v10/webhooks/{APP_ID}/{ITOKEN}/messages/@original"
    log = logging.getLogger(name)
    with caplog.at_level(logging.DEBUG, logger=name):
        log.debug("send_request_headers.started request=<Request [b'POST']> url=" + url)
        log.debug("HTTP Request: %s %s", "POST", url)
        log.debug("HTTP Request: %s %s", "POST", httpx.URL(url))
        log.debug("target %(url)s", {"url": url})
    mine = [r for r in caplog.records if r.name == name]
    assert len(mine) == 4
    for record in mine:
        assert _token_free(record.getMessage(), repr(record.msg), repr(record.args))
        assert "[token]" in record.getMessage()
    assert _token_free(caplog.text)


def test_log_redaction_leaves_other_loggers_alone_and_installs_once(caplog):
    from service.platforms import discord_rest
    first = logging.getLogRecordFactory()
    discord_rest.install_log_redaction()
    assert logging.getLogRecordFactory() is first
    text = f"/webhooks/{APP_ID}/not-a-secret-here/messages"
    with caplog.at_level(logging.DEBUG, logger="harbor.unrelated"):
        logging.getLogger("harbor.unrelated").debug(text)
    assert [r.getMessage() for r in caplog.records if r.name == "harbor.unrelated"] == [text]


def test_a_traceback_that_carries_a_webhook_url_is_scrubbed(caplog):
    """An exception whose text holds the URL: the traceback is formatted at
    redaction time, and only its scrubbed text reaches a handler."""
    url = f"https://discord.com/api/v10/webhooks/{APP_ID}/{ITOKEN}/messages/@original"
    log = logging.getLogger("httpcore.http11")
    with caplog.at_level(logging.DEBUG, logger="httpcore.http11"):
        try:
            raise RuntimeError(f"connect failed for {url}")
        except RuntimeError:
            log.exception("receive_response_headers.failed")
            log.debug("where", stack_info=True)
    records = [r for r in caplog.records if r.name == "httpcore.http11"]
    assert len(records) == 2
    failed = records[0]
    assert "RuntimeError: connect failed" in failed.exc_text and "[token]" in failed.exc_text
    assert _token_free(failed.exc_text, records[1].stack_info or "")
    # What a handler writes: a plain Formatter, and pytest's own.
    assert _token_free(logging.Formatter("%(message)s").format(failed), caplog.text)
    assert "[token]" in logging.Formatter("%(message)s").format(failed)


def test_log_redaction_chains_over_a_factory_that_was_there_first():
    from service.platforms import log_redaction
    url = f"https://discord.com/api/v10/interactions/900000000000000001/{ITOKEN}/callback"
    before = logging.getLogRecordFactory()
    seen = []

    def earlier(*args, **kwargs):
        record = logging.LogRecord(*args, **kwargs)
        record.from_earlier_factory = True
        seen.append(record.name)
        return record

    logging.setLogRecordFactory(earlier)
    try:
        log_redaction.install()
        wrapper = logging.getLogRecordFactory()
        assert wrapper is not earlier
        log_redaction.install()                               # idempotent
        assert logging.getLogRecordFactory() is wrapper
        record = wrapper("httpx", logging.INFO, __file__, 1, "HTTP Request: %s %s", ("POST", url), None)
        other = wrapper("harbor.unrelated", logging.INFO, __file__, 1, "see %s", (url,), None)
    finally:
        logging.setLogRecordFactory(before)
    assert record.from_earlier_factory and other.from_earlier_factory
    assert seen == ["httpx", "harbor.unrelated"]
    assert _token_free(record.getMessage()) and "[token]" in record.getMessage()
    assert other.getMessage() == f"see {url}"                 # only the two HTTP libraries


def test_a_record_that_cannot_be_checked_is_withheld_not_written(monkeypatch):
    from service.platforms import log_redaction
    monkeypatch.setattr(log_redaction, "redact_record", lambda record: 1 / 0)
    url = f"https://discord.com/api/v10/webhooks/{APP_ID}/{ITOKEN}"
    record = logging.getLogRecordFactory()("httpx", logging.INFO, __file__, 1, "GET %s", (url,), None)
    assert record.getMessage() == log_redaction.WITHHELD


def test_the_discord_bot_token_in_a_header_dump_is_scrubbed(caplog):
    headers = [(b"host", b"discord.com"), (b"authorization", f"Bot {TOKEN}".encode())]
    with caplog.at_level(logging.DEBUG, logger="httpcore.http2"):
        logging.getLogger("httpcore.http2").debug("send_request_headers headers=%r", headers)
        logging.getLogger("httpcore.http2").debug(f"Authorization: Bot {TOKEN}")
        logging.getLogger("httpcore.http2").debug(f"retrying with Bot {TOKEN} after 429")
    assert TOKEN not in caplog.text and TOKEN.split(".")[-1] not in caplog.text
    assert "discord.com" in caplog.text


async def test_a_failing_slash_command_keeps_its_token_out_of_logs_and_state(
        adapter, fake, delegate_calls, caplog):
    from service.delegate import DelegateReply
    calls, replies = delegate_calls
    await connected(adapter)
    caplog.set_level(logging.DEBUG)
    ask = interaction()
    ask["token"] = ITOKEN
    callback = f"/interactions/{ask['id']}/{ITOKEN}/callback"
    original = f"/webhooks/{APP_ID}/{ITOKEN}/messages/@original"
    # The acknowledgement can't reach Discord: nothing else is sent.
    fake.queue("POST", callback, httpx.ConnectError(f"no route to {callback}"))
    await discord_bot.on_interaction(adapter, ask)
    # Acknowledged, then the answer's edit fails on Discord's side (5xx), then a 4xx.
    for failure in (httpx.Response(500, text=f"oops {original}"),
                    httpx.Response(404, json={"message": f"Unknown Webhook {original}", "code": 10015})):
        replies.append(DelegateReply("Saturday is free after 2.", "private"))
        fake.queue("PATCH", original, failure)
        await discord_bot.on_interaction(adapter, ask)
    replies.append(DelegateReply("Saturday is free after 2.", "private"))
    fake.queue("PATCH", original, httpx.ReadTimeout(f"timed out {original}"))
    await discord_bot.on_interaction(adapter, ask)
    assert len(calls) == 3
    assert _token_free(caplog.text, *(r.getMessage() for r in caplog.records))
    assert _token_free(adapter.status().detail, repr(adapter._rest._buckets),
                       repr(adapter._rest._route_bucket))
    kept = [p.read_bytes() for p in (MOE_DIR / "platforms").rglob("*") if p.is_file()]
    assert not any(ITOKEN.encode() in blob for blob in kept)
