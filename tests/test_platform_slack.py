"""The Slack adapter (service/platforms/slack.py) against a faked Slack: an httpx
MockTransport for the Web API and an in-memory Socket Mode websocket. No network,
no Keychain (credentials.read_token is replaced), store and selection under the
test's HARBOR_HOME. Every name, id, token and message here is invented."""
from __future__ import annotations

from tests.platform_test_home import require_isolated_harbor_home
require_isolated_harbor_home()

import asyncio  # noqa: E402
import json
import logging
import shutil
import time
import urllib.parse

import httpx
import pathlib

import pytest

from service import delegate
from service.paths import MOE_DIR
from service.platforms import credentials, registry, selection, store
from service.platforms.base import Channel
from service.platforms.slack import SlackAdapter
from service.platforms.slack_api import SlackHTTP
from service.platforms.slack_events import FloodGuard, plain_text, strip_mention

# Invented tokens, assembled at run time so no token-shaped literal sits in the
# source (secret scanners); the adapter only checks the xoxp-/xoxb-/xapp- prefix.
_FAKE = "FAKE0TEST0ONLY"
USER_TOKEN = "-".join(["xox" + "p", _FAKE, "user", "0" * 8])
BOT_TOKEN = "-".join(["xox" + "b", _FAKE, "bot", "0" * 8])
APP_TOKEN = "-".join(["xa" + "pp", _FAKE, "app", "0" * 8])
KIND = {USER_TOKEN: "user", BOT_TOKEN: "bot", APP_TOKEN: "app"}

TEAM, OWNER, BOT_USER = "T0TEST", "U0OWNER", "U0BOT"
NOW = time.time()
ALL_USER_SCOPES = ("channels:read,groups:read,im:read,mpim:read,channels:history,groups:history,"
                   "im:history,mpim:history,users:read,chat:write")
SECRET_TEXT = "the cake recipe is in the blue folder"

PEOPLE = {"U0SAM1": ("Sam Rivera", "sam"), "U0SAM2": ("Sam Okafor", "sammy"),
          "U0ALEX": ("Alex Kim", "alex"), OWNER: ("Robin Test", "robin")}


GENERAL, ALEX = "#general", "Alex Kim"


def out(**body) -> dict:
    """A chat.post* body as the adapter sends it: Slack's parsing off."""
    return {**body, "parse": "none", "link_names": False}


def ts(offset: float) -> str:
    return f"{NOW - offset:.6f}"


class FakeSlack:
    """Routes by Web API method; records (method, token kind, params)."""

    def __init__(self):
        self.calls: list[tuple[str, str, dict]] = []
        self.routes: dict = {}
        self.history: dict[str, list[dict]] = {}
        self.replies: dict[tuple[str, str], list[dict]] = {}
        self.user_scopes = ALL_USER_SCOPES
        self.bot_scopes = "app_mentions:read,chat:write,im:history,im:write"
        self.sessions_opened = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", 1)[-1]
        token = request.headers.get("authorization", "").split(" ", 1)[-1]
        kind = KIND.get(token, "other")
        if request.headers.get("content-type", "").startswith("application/json"):
            params = json.loads(request.content or b"{}")
        else:
            params = dict(urllib.parse.parse_qsl(request.content.decode()))
        self.calls.append((method, kind, params))
        route = self.routes.get(method) or getattr(self, "r_" + method.replace(".", "_"), None)
        result = route(params, kind, request) if callable(route) else route
        if isinstance(result, Exception):
            raise result
        if isinstance(result, httpx.Response):
            return result
        if result is None:
            return httpx.Response(200, json={"ok": False, "error": "unknown_method"})
        result = dict(result)
        headers = result.pop("_headers", {})
        return httpx.Response(result.pop("_status", 200), json=result, headers=headers)

    def called(self, method: str) -> list[dict]:
        return [p for m, _k, p in self.calls if m == method]

    # -- default behaviour --------------------------------------------------
    def r_auth_test(self, params, kind, request):
        if kind == "user":
            return {"ok": True, "url": "https://example-team.slack.com/", "team": "Example Team",
                    "user": "robin", "team_id": TEAM, "user_id": OWNER,
                    "_headers": {"x-oauth-scopes": self.user_scopes}}
        if kind == "bot":
            return {"ok": True, "url": "https://example-team.slack.com/", "team": "Example Team",
                    "user": "harbor", "team_id": TEAM, "user_id": BOT_USER, "bot_id": "B0BOT",
                    "_headers": {"x-oauth-scopes": self.bot_scopes}}
        return {"ok": False, "error": "invalid_auth"}

    def r_users_info(self, params, kind, request):
        real, handle = PEOPLE.get(params["user"], ("", ""))
        if not real:
            return {"ok": False, "error": "user_not_found"}
        return {"ok": True, "user": {"id": params["user"], "name": handle, "real_name": real,
                                     "profile": {"real_name": real, "display_name": handle}}}

    def r_users_conversations(self, params, kind, request):
        pages = {
            "public_channel": [[{"id": "C0GEN", "name": "general"}],
                               [{"id": "C0RND", "name": "random"},
                                {"id": "C0OLD", "name": "old", "is_archived": True}]],
            "private_channel": [[{"id": "G0SEC", "name": "launch-plans", "is_private": True}]],
            "mpim": [[{"id": "G0MP", "name": "mpdm-robin--sam--alex-1", "is_mpim": True}]],
            "im": [[{"id": "D0SAM1", "is_im": True, "user": "U0SAM1"},
                    {"id": "D0SAM2", "is_im": True, "user": "U0SAM2"},
                    {"id": "D0ALEX", "is_im": True, "user": "U0ALEX"},
                    {"id": "D0GONE", "is_im": True, "user": "U0GONE", "is_user_deleted": True}]],
        }[params["types"]]
        index = int(params.get("cursor") or 0)
        nxt = str(index + 1) if index + 1 < len(pages) else ""
        return {"ok": True, "channels": pages[index], "response_metadata": {"next_cursor": nxt}}

    def r_conversations_history(self, params, kind, request):
        oldest = float(params.get("oldest") or 0)
        msgs = [m for m in self.history.get(params["channel"], []) if float(m["ts"]) > oldest]
        return {"ok": True, "messages": sorted(msgs, key=lambda m: -float(m["ts"])), "has_more": False}

    def r_conversations_replies(self, params, kind, request):
        # As Slack does: the parent, and only the replies newer than `oldest`.
        oldest = float(params.get("oldest") or 0)
        return {"ok": True, "messages": [m for m in self.replies.get((params["channel"], params["ts"]), [])
                                         if m["ts"] == params["ts"] or float(m["ts"]) > oldest]}

    def r_apps_connections_open(self, params, kind, request):
        if kind != "app":
            return {"ok": False, "error": "invalid_auth"}
        self.sessions_opened += 1
        return {"ok": True, "url": f"wss://wss-test.slack.example/link/?ticket={self.sessions_opened}"}

    def r_conversations_info(self, params, kind, request):
        if kind == "bot" and params["channel"].startswith("D0BOT"):
            return {"ok": True, "channel": {"id": params["channel"], "is_im": True, "user": "U0ALEX"}}
        return {"ok": False, "error": "channel_not_found"}

    def r_conversations_open(self, params, kind, request):
        if kind != "bot":
            return {"ok": False, "error": "not_allowed_token_type"}
        if params["users"] == "U0GONE":
            return {"ok": False, "error": "user_disabled"}
        return {"ok": True, "channel": {"id": "D0BOT" + params["users"][2:]}}

    def r_chat_postMessage(self, params, kind, request):
        return {"ok": True, "channel": params["channel"], "ts": "1900000000.000100",
                "message": {"text": params.get("text", "")}}

    def r_chat_postEphemeral(self, params, kind, request):
        return {"ok": True, "message_ts": "1900000000.000200"}

    def r_chat_getPermalink(self, params, kind, request):
        return {"ok": True, "channel": params["channel"],
                "permalink": f"https://example-team.slack.com/archives/{params['channel']}/p1900000000000100"}


class FakeWS:
    """One Socket Mode connection: plays `frames`, records acks, then either
    stays open (hold) until cancelled or closes."""

    def __init__(self, frames, hold=False):
        self.frames = list(frames)
        self.hold = hold
        self.sent: list[dict] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def __aiter__(self):
        return self

    async def __anext__(self):
        await asyncio.sleep(0.005)
        if self.frames:
            frame = self.frames.pop(0)
            return json.dumps(frame) if isinstance(frame, dict) else frame
        if self.hold:
            await asyncio.Event().wait()
        raise StopAsyncIteration

    async def send(self, data):
        self.sent.append(json.loads(data))


def envelope(event: dict, n: int, event_id: str | None = None) -> dict:
    return {"envelope_id": f"env-{n}", "type": "events_api", "accepts_response_payload": False,
            "payload": {"type": "event_callback", "team_id": TEAM, "event_id": event_id or f"Ev{n}",
                        "event": event}}


def msg(channel: str, offset: float, text: str, user: str = "U0SAM1", **extra) -> dict:
    return {"type": "message", "channel": channel, "user": user, "text": text, "ts": ts(offset),
            **extra}


# -- fixtures ---------------------------------------------------------------------

@pytest.fixture(autouse=True)
def clean_state(monkeypatch):
    shutil.rmtree(MOE_DIR / "platforms", ignore_errors=True)
    store._reset_for_tests()
    selection._reset_for_tests()
    credentials.forget()
    yield
    store._reset_for_tests()
    selection._reset_for_tests()
    credentials.forget()
    shutil.rmtree(MOE_DIR / "platforms", ignore_errors=True)


@pytest.fixture
def tokens(monkeypatch):
    saved = {"slack-user": USER_TOKEN}

    def fake_read(account):
        return saved.get(account)
    monkeypatch.setattr(credentials, "read_token", fake_read)
    monkeypatch.setattr(credentials, "_security", lambda args: pytest.fail("real Keychain read"))
    return saved


def bound_send(adapter, to: str, text: str):
    """prepare (the card's binding) -> confirm_preview (the card) -> the approved send."""
    import service.tools  # noqa: F401
    from service.tools.action_tools import (confirm_preview, human_reviewed_content,
                                            prepare_send_recipient)
    from service.tools.registry import REGISTRY, run_tool
    registry._adapters["slack"] = adapter
    registry.sync_tool_availability()
    args, problem = prepare_send_recipient(REGISTRY["send_chat"], {"app": "slack", "to": to,
                                                                   "text": text})
    if problem is not None:
        return problem, None, None
    card = confirm_preview("send_chat", args)

    async def go():
        with human_reviewed_content():
            return await run_tool(REGISTRY["send_chat"], args)
    return None, card, asyncio.run(go())


@pytest.fixture
def slack_in_registry():
    registry.adapters()
    original = dict(registry._adapters)
    yield
    registry._adapters.clear()
    registry._adapters.update(original)
    registry.sync_tool_availability()


def make(fake: FakeSlack, sessions=None) -> tuple[SlackAdapter, list[float]]:
    adapter = SlackAdapter()
    slept: list[float] = []

    async def fast_sleep(seconds):
        slept.append(seconds)
        await asyncio.sleep(0.001)
    adapter.sleep = fast_sleep
    adapter.transport = httpx.MockTransport(fake)
    if sessions is not None:
        def opener(url):
            assert url.startswith("wss://")
            if not sessions:
                raise OSError("no more sessions")
            return sessions.pop(0)
        adapter.ws_connect = opener
    return adapter, slept


async def connect_and_discover(adapter: SlackAdapter, picked=()) -> list[Channel]:
    status = await adapter.connect()
    assert status.connected, status
    found = await adapter.list_channels()
    selection.set_discovered("slack", found)
    selection.set_selected("slack", list(picked))
    return list(found.channels)


async def until(condition, seconds: float = 3.0) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("timed out waiting")
        await asyncio.sleep(0.01)


def stored(channel=None):
    return {m.message_id: m for m in store.messages("slack", channel)}


# -- connect and status -----------------------------------------------------------

def test_connect_names_workspace_and_user_and_keeps_tokens_out(tokens, caplog):
    caplog.set_level(logging.DEBUG)
    fake = FakeSlack()
    adapter, _ = make(fake)
    status = asyncio.run(adapter.connect())
    assert status.connected and status.state == "connected"
    assert status.account_label == "Example Team · robin"
    assert ("auth.test", "user", {}) in fake.calls
    for text in (repr(status), repr(adapter.describe()), caplog.text):
        assert USER_TOKEN not in text and USER_TOKEN[5:20] not in text


def test_user_token_alone_is_enough(tokens):
    fake = FakeSlack()
    adapter, _ = make(fake)
    status = asyncio.run(adapter.connect())
    assert status.connected
    assert "app-level" not in status.detail and "For the bot" not in status.detail
    assert not any(kind in {"bot", "app"} for _m, kind, _p in fake.calls)


@pytest.mark.parametrize("code, words", [("invalid_auth", "didn't accept"),
                                         ("token_revoked", "revoked"),
                                         ("token_expired", "expired")])
def test_bad_or_expired_user_token_is_a_clear_error(tokens, code, words):
    fake = FakeSlack()
    fake.routes["auth.test"] = {"ok": False, "error": code}
    adapter, _ = make(fake)
    status = asyncio.run(adapter.connect())
    assert not status.connected and status.state == "error"
    assert words in status.detail
    assert USER_TOKEN not in status.detail


def test_missing_user_token_and_wrong_kind_of_token(tokens):
    tokens.clear()
    adapter, _ = make(FakeSlack())
    status = asyncio.run(adapter.connect())
    assert not status.connected and "xoxp-" in status.detail
    tokens["slack-user"] = BOT_TOKEN
    status = asyncio.run(adapter.connect())
    assert not status.connected and "xoxp-" in status.detail


def test_missing_scopes_are_named(tokens):
    fake = FakeSlack()
    fake.user_scopes = "channels:read,channels:history,users:read"
    adapter, _ = make(fake)
    status = asyncio.run(adapter.connect())
    assert status.connected
    for scope in ("chat:write", "im:history", "groups:read", "mpim:history"):
        assert scope in status.detail
    assert "channels:read" not in status.detail.split("reinstall it:")[1]


def test_bot_with_missing_scope_and_without_app_token(tokens):
    tokens.update({"slack-bot": BOT_TOKEN})
    fake = FakeSlack()
    fake.bot_scopes = "chat:write"
    adapter, _ = make(fake)
    status = asyncio.run(adapter.connect())
    assert status.connected
    assert "app_mentions:read" in status.detail and "im:history" in status.detail
    assert "app-level token" in status.detail


# -- channels ----------------------------------------------------------------------

def test_list_channels_paginates_groups_and_names_people(tokens):
    fake = FakeSlack()
    adapter, _ = make(fake)

    async def run():
        await adapter.connect()
        return await adapter.list_channels()
    discovery = asyncio.run(run())
    assert discovery.complete and discovery.complete_groups == frozenset({TEAM})
    found = list(discovery.channels)
    by_id = {c.id: c for c in found}
    assert set(by_id) == {"C0GEN", "C0RND", "G0SEC", "G0MP", "D0SAM1", "D0SAM2", "D0ALEX"}
    # Bare names: kind and workspace live in Channel.kind / group_label.
    assert by_id["C0RND"].label == "#random"                    # from the second page
    assert by_id["G0SEC"].label == "#launch-plans" and by_id["G0SEC"].kind == "channel"
    assert by_id["G0MP"].label == "robin, sam, alex" and by_id["G0MP"].kind == "group"
    assert by_id["D0SAM1"].label == "Sam Rivera" and by_id["D0SAM1"].kind == "dm"
    assert all(c.group_id == TEAM and c.group_label == "Example Team" for c in found)
    assert [c.kind for c in found] == sorted((c.kind for c in found),
                                             key={"channel": 0, "group": 1, "dm": 2}.get)
    cursors = [p.get("cursor") for p in fake.called("users.conversations")
               if p["types"] == "public_channel"]
    assert cursors == [None, "1"]
    assert not fake.called("conversations.history")             # listing reads no messages


def test_dm_name_lookups_stop_at_their_budget_and_fill_in_later(tokens):
    # The notch waits 60 s for the listing: name lookups, one users.info per
    # DM, stop once their budget is spent, and those DMs show the person's id
    # until the next refresh (nothing is cached for them).
    from service.platforms import slack as slack_module
    fake = FakeSlack()
    adapter, slept = make(fake)
    clock = [1000.0]
    adapter.clock = lambda: clock[0]
    base = fake.r_users_info

    def slow(params, kind, request):
        clock[0] += slack_module.DM_NAME_BUDGET_S * 0.6
        return base(params, kind, request)
    fake.routes["users.info"] = slow

    async def run():
        await adapter.connect()
        first = {c.id: c.label for c in (await adapter.list_channels()).channels}
        cached = set(adapter._rt.names)
        second = {c.id: c.label for c in (await adapter.list_channels()).channels}
        return first, cached, second
    first, cached, second = asyncio.run(run())
    assert (first["D0SAM1"], first["D0SAM2"], first["D0ALEX"]) == ("Sam Rivera", "Sam Okafor",
                                                                   "U0ALEX")
    assert "U0ALEX" not in cached
    assert second["D0ALEX"] == "Alex Kim"
    assert len(fake.called("users.info")) == 3                    # each person looked up once


def test_a_rate_limited_name_lookup_never_holds_up_the_listing(tokens):
    fake = FakeSlack()
    adapter, slept = make(fake)
    fake.routes["users.info"] = {"ok": False, "error": "ratelimited",
                                 "_status": 429, "_headers": {"retry-after": "30"}}

    async def run():
        await adapter.connect()
        return await adapter.list_channels()
    found = {c.id: c.label for c in asyncio.run(run()).channels}
    assert found["D0SAM1"] == "U0SAM1" and found["D0ALEX"] == "U0ALEX"
    assert not [s for s in slept if s >= 1]                       # no waiting out the 429
    assert len(fake.called("users.info")) == 1                    # and no more asking meanwhile


def test_a_skipped_type_is_a_partial_discovery_that_retires_nothing(tokens):
    fake = FakeSlack()
    adapter, _ = make(fake)
    asyncio.run(connected(adapter, picked=("C0GEN", "G0SEC")))
    store.add(store.ChatMessage(platform="slack", channel_id="G0SEC", channel_label="#launch-plans",
                                channel_kind="channel", sender_id="U0SAM1", sender_name="Sam Rivera",
                                direction="in", timestamp=NOW - 30, text="plan b",
                                message_id="G0SEC:1"))
    base = fake.r_users_conversations

    def no_private(params, kind, request):
        if params["types"] == "private_channel":
            return {"ok": False, "error": "missing_scope", "needed": "groups:read"}
        return base(params, kind, request)
    fake.routes["users.conversations"] = no_private

    async def run():
        await adapter.connect()
        discovery = await adapter.list_channels()
        selection.set_discovered("slack", discovery)
        return discovery, adapter.status()
    discovery, status = asyncio.run(run())
    assert discovery.complete is False and discovery.complete_groups == frozenset()
    assert "G0SEC" not in {c.id for c in discovery.channels}
    assert "groups:read" in status.detail
    # Nothing outside what was listed in full is retired, marked or erased.
    assert selection.selected("slack") == frozenset({"C0GEN", "G0SEC"})
    assert not selection.missing("slack")
    assert [m.text for m in store.messages("slack", "G0SEC")] == ["plan b"]

    def broken(params, kind, request):
        if params["types"] == "im":
            return {"ok": False, "error": "internal_error"}
        return base(params, kind, request)
    fake.routes["users.conversations"] = broken

    async def again():
        await adapter.connect()
        return await adapter.list_channels()
    assert asyncio.run(again()).complete is False

    fake.routes["users.conversations"] = {"ok": False, "error": "token_revoked"}
    with pytest.raises(Exception):       # a bad token: the old list stays as it is
        asyncio.run(again())


# -- the selection gate --------------------------------------------------------------

def test_polling_fetches_and_stores_picked_channels_only(tokens):
    fake = FakeSlack()
    fake.history = {
        "C0GEN": [msg("C0GEN", 300, "standup moved to 10"),
                  msg("C0GEN", 200, "ok", user=OWNER),
                  msg("C0GEN", 100, "", subtype="channel_join"),
                  msg("C0GEN", 50, "deploy done", bot_id="B0CI", subtype="bot_message")],
        "C0RND": [msg("C0RND", 100, SECRET_TEXT)],
    }
    adapter, slept = make(fake)

    async def run():
        await connect_and_discover(adapter, picked=["C0GEN"])
        await adapter.start_listener(store.add)
        await until(lambda: store.sync_state("slack") == "ready" and adapter.status().detail)
        status = adapter.status()
        await adapter.stop_listener()
        return status
    status = asyncio.run(run())
    assert {p["channel"] for p in fake.called("conversations.history")} == {"C0GEN"}
    texts = sorted(m.text for m in store.messages("slack"))
    assert texts == ["ok", "standup moved to 10"]
    mine = next(m for m in store.messages("slack") if m.text == "ok")
    assert mine.direction == "out" and mine.sender_name == "You"
    theirs = next(m for m in store.messages("slack") if m.text != "ok")
    assert theirs.sender_name == "Sam Rivera" and theirs.channel_label == GENERAL
    assert theirs.url.startswith("https://example-team.slack.com/archives/C0GEN/p")
    assert "checking" in status.detail.lower()


def test_polling_reads_new_replies_and_edits_in_older_threads(tokens):
    # conversations.history holds only top-level messages, so a reply to a
    # thread whose parent was read in an earlier poll shows only on that parent.
    from service.platforms import slack as slack_module
    fake = FakeSlack()
    parent = msg("C0GEN", 3600, "thread start", reply_count=1, latest_reply=ts(3500))
    fake.history = {"C0GEN": [parent]}
    fake.replies = {("C0GEN", ts(3600)): [parent, msg("C0GEN", 3500, "first reply",
                                                      thread_ts=ts(3600))]}
    adapter, _ = make(fake)
    clock = [1000.0]
    adapter.clock = lambda: clock[0]

    async def run():
        await connect_and_discover(adapter, picked=["C0GEN"])
        await adapter._read_channel("C0GEN", store.add)
        assert sorted(m.text for m in store.messages("slack")) == ["first reply", "thread start"]
        parent.update(text="thread start (edited)", reply_count=2, latest_reply=ts(10),
                      edited={"user": "U0SAM1", "ts": ts(5)})
        fake.replies[("C0GEN", ts(3600))].append(
            msg("C0GEN", 10, "late reply", user="U0ALEX", thread_ts=ts(3600)))
        clock[0] += 120
        await adapter._read_channel("C0GEN", store.add)          # the next poll: only newer
        assert float(fake.called("conversations.history")[-1]["oldest"]) == float(ts(3600))
        clock[0] += slack_module.THREAD_RESCAN_S
        await adapter._read_channel("C0GEN", store.add)          # the window again
        replies_read = len(fake.called("conversations.replies"))
        clock[0] += slack_module.THREAD_RESCAN_S
        await adapter._read_channel("C0GEN", store.add)          # nothing new: no replies call
        assert len(fake.called("conversations.replies")) == replies_read
    asyncio.run(run())
    assert sorted(m.text for m in store.messages("slack")) == [
        "first reply", "late reply", "thread start (edited)"]


def test_a_first_reply_or_edit_is_found_after_a_newer_message_was_polled(tokens):
    # Polls move the read cursor to the newest top-level message. A first reply
    # (or an edit) that landed before that newer message must still be found
    # by the next whole-window pass, at every pass, not lost behind the cursor.
    from service.platforms import slack as slack_module
    fake = FakeSlack()
    first = msg("C0GEN", 3600, "who can cover Friday?")
    second = msg("C0GEN", 3500, "lunch order?")
    fake.history = {"C0GEN": [first, second]}
    adapter, _ = make(fake)
    clock = [1000.0]
    adapter.clock = lambda: clock[0]

    async def poll_then_rescan():
        clock[0] += 120
        await adapter._read_channel("C0GEN", store.add)          # only newer
        clock[0] += slack_module.THREAD_RESCAN_S
        await adapter._read_channel("C0GEN", store.add)          # the window again

    async def run():
        await connect_and_discover(adapter, picked=["C0GEN"])
        await adapter._read_channel("C0GEN", store.add)
        # A first reply and an edit, then a newer top-level message.
        first.update(reply_count=1, latest_reply=ts(3000))
        fake.replies[("C0GEN", ts(3600))] = [first, msg("C0GEN", 3000, "I can", user="U0ALEX",
                                                        thread_ts=ts(3600))]
        second.update(text="lunch order? (edited)", edited={"user": "U0SAM1", "ts": ts(2990)})
        fake.history["C0GEN"].append(msg("C0GEN", 2900, "standup in 5"))
        await poll_then_rescan()
        assert sorted(m.text for m in store.messages("slack")) == [
            "I can", "lunch order? (edited)", "standup in 5", "who can cover Friday?"]
        # Again, one pass later: the cursor kept moving meanwhile.
        second.update(reply_count=1, latest_reply=ts(2000))
        fake.replies[("C0GEN", ts(3500))] = [second, msg("C0GEN", 2000, "pizza", user="U0ALEX",
                                                         thread_ts=ts(3500))]
        first.update(text="who can cover Friday? (edited)", edited={"user": "U0SAM1",
                                                                     "ts": ts(1990)})
        fake.history["C0GEN"].append(msg("C0GEN", 1900, "standup done"))
        await poll_then_rescan()
    asyncio.run(run())
    assert sorted(m.text for m in store.messages("slack")) == [
        "I can", "lunch order? (edited)", "pizza", "standup done", "standup in 5",
        "who can cover Friday? (edited)"]


def test_a_thread_left_out_by_the_per_pass_cap_is_read_by_a_later_pass(tokens):
    # Only MAX_THREADS_PER_CHANNEL threads are read in one pass. One left out
    # is read by a later pass, even after newer messages moved the cursor.
    from service.platforms import slack as slack_module
    fake = FakeSlack()
    count = slack_module.MAX_THREADS_PER_CHANNEL + 1
    parents = [msg("C0GEN", 7200 - 60 * n, f"question {n}", reply_count=1,
                   latest_reply=ts(5000 - 60 * n)) for n in range(count)]
    fake.history = {"C0GEN": list(parents)}
    fake.replies = {("C0GEN", p["ts"]): [p, msg("C0GEN", 5000 - 60 * n, f"answer {n}",
                                                user="U0ALEX", thread_ts=p["ts"])]
                    for n, p in enumerate(parents)}
    adapter, _ = make(fake)
    clock = [1000.0]
    adapter.clock = lambda: clock[0]

    async def run():
        await connect_and_discover(adapter, picked=["C0GEN"])
        await adapter._read_channel("C0GEN", store.add)
        assert "answer 0" not in {m.text for m in store.messages("slack")}   # the oldest, cut
        fake.history["C0GEN"].append(msg("C0GEN", 4000, "later"))
        clock[0] += 120
        await adapter._read_channel("C0GEN", store.add)          # only newer
        # Five newer replies keep the cut thread out of the next pass too.
        for k, p in enumerate(parents[1:], start=1):
            p.update(reply_count=2, latest_reply=ts(3000 - 60 * k))
            fake.replies[("C0GEN", p["ts"])].append(
                msg("C0GEN", 3000 - 60 * k, f"more {k}", user="U0ALEX", thread_ts=p["ts"]))
        clock[0] += slack_module.THREAD_RESCAN_S
        await adapter._read_channel("C0GEN", store.add)
        assert "answer 0" not in {m.text for m in store.messages("slack")}
        clock[0] += slack_module.THREAD_RESCAN_S
        await adapter._read_channel("C0GEN", store.add)
    asyncio.run(run())
    texts = {m.text for m in store.messages("slack")}
    assert {"answer 0", "more 1", "more 5"} <= texts


@pytest.mark.parametrize("code", ["channel_not_found", "not_in_channel", "missing_scope"])
def test_a_picked_chat_slack_refuses_holds_back_none_of_the_others(tokens, code):
    # A picked chat the owner left, or one deleted or archived, stays picked
    # ("Not found"). It is skipped and named in the status; the chats that
    # were read are ready to ask about.
    fake = FakeSlack()
    fake.history = {"C0GEN": [msg("C0GEN", 300, "standup moved to 10")]}

    def history(params, kind, request):
        if params["channel"] == "G0SEC":
            return {"ok": False, "error": code, "needed": "groups:history"}
        return fake.r_conversations_history(params, kind, request)
    fake.routes["conversations.history"] = history
    adapter, _ = make(fake)

    async def run():
        await connect_and_discover(adapter, picked=["C0GEN", "G0SEC"])
        await adapter._read_picked(store.add)
        await adapter._read_picked(store.add)
    asyncio.run(run())
    assert [m.text for m in store.messages("slack")] == ["standup moved to 10"]
    assert store.sync_state("slack") == "ready"
    detail = adapter.status().detail
    if code == "missing_scope":
        assert "groups:history" in detail and "won't let" not in detail
    else:
        assert "won't let Harbor read some chats you picked" in detail


def test_a_rate_limited_pass_still_holds_back_readiness(tokens):
    fake = FakeSlack()
    fake.routes["conversations.history"] = {"ok": False, "error": "ratelimited",
                                            "_status": 429, "_headers": {"retry-after": "120"}}
    adapter, _ = make(fake)

    async def run():
        await connect_and_discover(adapter, picked=["C0GEN"])
        return await adapter._read_picked(store.add)
    assert asyncio.run(run()) is False
    assert store.sync_state("slack") == "syncing"


@pytest.mark.parametrize("while_connected", [True, False])
def test_a_chat_unpicked_and_picked_again_gets_its_history_back(tokens, slack_in_registry,
                                                                while_connected):
    # Unpicking erases a chat's messages; picking it again must read its
    # window afresh, not only what is newer than the earlier read.
    from service.platforms import api
    fake = FakeSlack()
    fake.history = {"C0GEN": [msg("C0GEN", 86400, "yesterday-ish plan"),
                              msg("C0GEN", 600, "lunch at 1")]}
    adapter, _ = make(fake)
    registry._adapters["slack"] = adapter

    async def run():
        await connect_and_discover(adapter, picked=["C0GEN"])
        await adapter._read_picked(store.add)
        assert sorted(m.text for m in store.messages("slack")) == ["lunch at 1",
                                                                   "yesterday-ish plan"]
        conn = adapter._rt.conn
        if not while_connected:
            adapter._rt.conn = None            # e.g. a reconnect that failed meanwhile
        await api.set_channels("slack", {"selected": []})
        assert store.messages("slack") == []
        await api.set_channels("slack", {"selected": ["C0GEN"]})
        adapter._rt.conn = conn
        await adapter._read_picked(store.add)
    asyncio.run(run())
    assert sorted(m.text for m in store.messages("slack")) == ["lunch at 1", "yesterday-ish plan"]


def test_a_read_in_flight_when_a_chat_is_picked_again_leaves_no_stale_cursor(tokens,
                                                                            slack_in_registry):
    # A read already waiting on Slack when the chat is unpicked and picked again
    # finishes afterwards. Its cursor (and its threads' cursors) belong to the
    # erased messages: storing them would keep the chat's history from being
    # read again.
    from service.platforms import api
    from service.platforms import slack as slack_module
    fake = FakeSlack()
    parent = msg("C0GEN", 7200, "thread start", reply_count=1, latest_reply=ts(7100))
    fake.history = {"C0GEN": [msg("C0GEN", 86400, "yesterday-ish plan"), parent,
                              msg("C0GEN", 600, "lunch at 1")]}
    fake.replies = {("C0GEN", ts(7200)): [parent, msg("C0GEN", 7100, "a reply",
                                                      thread_ts=ts(7200))]}
    # As Slack does: the parent, and only the replies newer than `oldest`.
    fake.routes["conversations.replies"] = lambda params, kind, request: {
        "ok": True, "messages": [m for m in fake.replies[(params["channel"], params["ts"])]
                                 if m["ts"] == params["ts"]
                                 or float(m["ts"]) > float(params["oldest"])]}
    adapter, _ = make(fake)
    clock = [1000.0]
    adapter.clock = lambda: clock[0]
    registry._adapters["slack"] = adapter
    everything = ["a reply", "late reply", "lunch at 1", "thread start", "yesterday-ish plan"]

    async def run():
        await connect_and_discover(adapter, picked=["C0GEN"])
        await adapter._read_picked(store.add)
        assert len(store.messages("slack")) == 4
        # A new reply in the older thread, read by the next whole-window pass.
        parent.update(reply_count=2, latest_reply=ts(300))
        fake.replies[("C0GEN", ts(7200))].append(msg("C0GEN", 300, "late reply",
                                                     thread_ts=ts(7200)))
        clock[0] += slack_module.THREAD_RESCAN_S
        entered, release = asyncio.Event(), asyncio.Event()
        call = adapter._call

        async def held(method, token, params=None, **kw):
            if method == "conversations.history" and not entered.is_set():
                entered.set()
                await release.wait()
            return await call(method, token, params, **kw)
        adapter._call = held
        in_flight = asyncio.create_task(adapter._read_channel("C0GEN", store.add))
        await entered.wait()
        await api.set_channels("slack", {"selected": []})
        assert store.messages("slack") == []
        await api.set_channels("slack", {"selected": ["C0GEN"]})
        release.set()
        await in_flight
        await adapter._read_picked(store.add)
    asyncio.run(run())
    assert sorted(m.text for m in store.messages("slack")) == everything


def test_a_mention_of_the_owner_is_marked_by_account_id_never_by_name(tokens):
    """mentions_owner comes from Slack's own <@id> markup naming the owner's account. A typed
    "@Robin Test" (a lookalike, or anyone writing the name) is not a mention of the owner."""
    fake = FakeSlack()
    fake.history = {"C0GEN": [msg("C0GEN", 300, f"<@{OWNER}> dinner Friday 7pm?"),
                              msg("C0GEN", 200, "@Robin Test dinner Friday 7pm?", user="U0SAM2"),
                              msg("C0GEN", 100, "<@U0ALEX> can you take this one?")]}
    adapter, _slept = make(fake)

    async def run():
        await connect_and_discover(adapter, picked=["C0GEN"])
        await adapter.start_listener(store.add)
        await until(lambda: store.sync_state("slack") == "ready")
        await adapter.stop_listener()
    asyncio.run(run())
    marked = {(m.sender_name, m.text): m.mentions_owner for m in store.messages("slack")}
    assert marked == {("Sam Rivera", "@Robin Test dinner Friday 7pm?"): True,     # <@owner-id>
                      ("Sam Okafor", "@Robin Test dinner Friday 7pm?"): False,    # the name, typed
                      ("Sam Rivera", "@Alex Kim can you take this one?"): False}


def test_quiet_mac_polls_less_often(tokens, monkeypatch):
    from service.platforms import slack as slack_module
    fake = FakeSlack()
    adapter, slept = make(fake)
    monkeypatch.setattr(slack_module, "_quiet", lambda: True)

    async def run():
        await connect_and_discover(adapter, picked=["C0GEN"])
        await adapter.start_listener(store.add)
        await until(lambda: slack_module.QUIET_POLL_S in slept)
        await adapter.stop_listener()
    asyncio.run(run())
    assert slack_module.POLL_S not in slept


# -- Socket Mode -------------------------------------------------------------------------

def socket_setup(tokens, frames_per_session, *, hold_last=True, bot=False):
    tokens["slack-app"] = APP_TOKEN
    if bot:
        tokens["slack-bot"] = BOT_TOKEN
    sessions = [FakeWS(frames, hold=hold_last and i == len(frames_per_session) - 1)
                for i, frames in enumerate(frames_per_session)]
    fake = FakeSlack()
    adapter, slept = make(fake, sessions=list(sessions))
    return fake, adapter, sessions, slept


def test_socket_events_are_acked_and_stored_with_edits_deletes_and_threads(tokens):
    frames = [
        {"type": "hello", "num_connections": 1, "debug_info": {"approximate_connection_time": 18060}},
        envelope(msg("C0GEN", 30, "lunch at noon?", channel_type="channel"), 1),
        envelope(msg("C0GEN", 29, "in the thread", thread_ts=ts(30), channel_type="channel"), 2),
        envelope({"type": "message", "subtype": "message_changed", "channel": "C0GEN",
                  "hidden": True, "ts": ts(20),
                  "message": {"type": "message", "user": "U0SAM1", "text": "lunch at 1?",
                              "ts": ts(30), "edited": {"user": "U0SAM1", "ts": ts(20)}}}, 3),
        envelope(msg("C0GEN", 28, "to be removed"), 4),
        envelope({"type": "message", "subtype": "message_deleted", "channel": "C0GEN",
                  "hidden": True, "deleted_ts": ts(28), "ts": ts(10)}, 5),
        envelope(msg("C0GEN", 27, "beep", bot_id="B0OTHER", subtype="bot_message"), 6),
        envelope(msg("C0GEN", 26, "", subtype="channel_join"), 7),
        envelope(msg("C0RND", 25, SECRET_TEXT, channel_type="channel"), 8),
        envelope(msg("C0GEN", 30, "lunch at noon?"), 9, event_id="Ev1"),   # a redelivery
    ]
    fake, adapter, sessions, _ = socket_setup(tokens, [frames])

    async def run():
        await connect_and_discover(adapter, picked=["C0GEN"])
        await adapter.start_listener(store.add)
        await until(lambda: len(sessions[0].sent) == 9 and not sessions[0].frames)
        await asyncio.sleep(0.1)
        status = adapter.status()
        await adapter.stop_listener()
        return status
    status = asyncio.run(run())
    assert [a["envelope_id"] for a in sessions[0].sent] == [f"env-{n}" for n in range(1, 10)]
    assert all(set(a) == {"envelope_id"} for a in sessions[0].sent)
    held = stored()
    assert sorted(m.text for m in held.values()) == ["in the thread", "lunch at 1?"]
    reply = next(m for m in held.values() if m.text == "in the thread")
    assert reply.channel_id == "C0GEN" and "thread_ts=" in reply.url
    assert {p["channel"] for p in fake.called("conversations.history")} == {"C0GEN"}
    assert "live" in status.detail
    assert SECRET_TEXT not in json.dumps([m.to_dict() for m in held.values()])


def test_reconnects_after_refresh_and_backfills_each_time(tokens):
    first = [{"type": "hello"}, envelope(msg("C0GEN", 40, "before refresh"), 1),
             {"type": "disconnect", "reason": "refresh_requested", "debug_info": {"host": "x"}}]
    second = [{"type": "hello"}, envelope(msg("C0GEN", 20, "after refresh"), 2)]
    fake, adapter, sessions, _ = socket_setup(tokens, [first, second])
    fake.history = {"C0GEN": [msg("C0GEN", 35, "sent while away")]}

    async def run():
        await connect_and_discover(adapter, picked=["C0GEN"])
        await adapter.start_listener(store.add)
        await until(lambda: {"before refresh", "after refresh", "sent while away"}
                    <= {m.text for m in store.messages("slack")})
        await until(lambda: len(fake.called("conversations.history")) >= 2)
        await adapter.stop_listener()
    asyncio.run(run())
    assert fake.sessions_opened == 2
    assert len(sessions[1].sent) == 1


def test_a_chat_picked_after_hello_gets_its_history_now(tokens, slack_in_registry):
    # The usual order: connect (hello, a backfill of nothing picked), then pick.
    from service.platforms import api
    fake, adapter, sessions, _ = socket_setup(tokens, [[{"type": "hello"}]])
    fake.history = {"C0GEN": [msg("C0GEN", 20 * 3600, "sam sent this this morning")]}
    registry._adapters["slack"] = adapter

    async def run():
        await connect_and_discover(adapter, picked=[])
        await adapter.start_listener(store.add)
        await until(lambda: store.sync_state("slack") == "ready")
        assert fake.called("conversations.history") == []
        await api.set_channels("slack", {"selected": ["C0GEN"]})
        await until(lambda: store.messages("slack"))
        status = adapter.status()
        await adapter.stop_listener()
        return status
    status = asyncio.run(run())
    assert [m.text for m in store.messages("slack")] == ["sam sent this this morning"]
    assert "live" in status.detail and fake.sessions_opened == 1


@pytest.mark.parametrize("failure", [lambda: httpx.Response(503, text="Service Unavailable"),
                                     lambda: httpx.ReadTimeout("slow")])
def test_one_chat_failing_its_socket_backfill_leaves_slack_readable(tokens, failure):
    # Socket Mode is live and storing messages. A timeout or a 5xx on one
    # chat's history, in a backfill hours after the last one, must not skip
    # the other chats or make all of Slack unreadable until the next hello.
    fake, adapter, sessions, _ = socket_setup(tokens, [[{"type": "hello"}]])
    fake.history = {"C0GEN": [msg("C0GEN", 600, "standup moved to 10")],
                    "C0RND": [msg("C0RND", 500, "lunch?")]}
    failing: set = set()

    def history(params, kind, request):
        if params["channel"] in failing:
            return failure()
        return fake.r_conversations_history(params, kind, request)
    fake.routes["conversations.history"] = history

    async def backfill_with(channels):
        failing.clear()
        failing.update(channels)
        with store._lock:
            store._store("slack").read_at -= 3 * 3600      # the last good read, hours ago
        before = len(fake.called("conversations.history"))
        adapter._request_backfill()
        await until(lambda: len(fake.called("conversations.history")) > before
                    and adapter._rt.backfill_task.done())
        return {p["channel"] for p in fake.called("conversations.history")[before:]}

    async def run():
        await connect_and_discover(adapter, picked=["C0GEN", "C0RND"])
        await adapter.start_listener(store.add)
        await until(lambda: store.sync_state("slack") == "ready" and len(store.messages("slack")) == 2)
        fake.history["C0RND"].append(msg("C0RND", 100, "after the refresh"))
        assert await backfill_with({"C0GEN"}) == {"C0GEN", "C0RND"}
        assert "after the refresh" in {m.text for m in store.messages("slack")}
        assert store.sync_state("slack") == "ready"
        assert "Some recent history couldn't be fetched from Slack" in adapter.status().detail
        await backfill_with(set())                  # a later one that works
        assert "couldn't be fetched" not in adapter.status().detail
        await backfill_with({"C0GEN", "C0RND"})     # nothing could be read
        assert store.unavailable("slack") == ("Slack couldn't be reached", "network")
        await adapter.stop_listener()
    asyncio.run(run())


def test_a_polled_read_that_cannot_reach_slack_still_says_so(tokens):
    fake = FakeSlack()
    fake.routes["conversations.history"] = httpx.Response(503, text="Service Unavailable")
    adapter, _ = make(fake)

    async def run():
        await connect_and_discover(adapter, picked=["C0GEN", "C0RND"])
        adapter._rt.mode = "polling"
        return await adapter._read_picked(store.add)
    assert asyncio.run(run()) is False
    assert store.unavailable("slack") == ("Slack couldn't be reached", "network")
    assert len(fake.called("conversations.history")) == 1               # the next poll retries


def test_socket_failures_back_off_then_fall_back_to_polling(tokens):
    fake, adapter, sessions, slept = socket_setup(tokens, [])
    fake.history = {"C0GEN": [msg("C0GEN", 60, "polled in")]}

    async def run():
        await connect_and_discover(adapter, picked=["C0GEN"])
        await adapter.start_listener(store.add)
        await until(lambda: any(m.text == "polled in" for m in store.messages("slack")))
        status = adapter.status()
        await adapter.stop_listener()
        return status
    status = asyncio.run(run())
    assert fake.sessions_opened == 3                    # three tries, then polling
    backoffs = [s for s in slept if 0.5 < s < 10]
    assert len(backoffs) >= 2 and backoffs[1] > backoffs[0]
    assert "every few minutes" in status.detail


def test_a_rejected_app_token_falls_back_to_polling_and_says_so(tokens):
    fake, adapter, sessions, _ = socket_setup(tokens, [[{"type": "hello"}]])
    fake.routes["apps.connections.open"] = {"ok": False, "error": "invalid_auth"}

    async def run():
        await connect_and_discover(adapter, picked=["C0GEN"])
        await adapter.start_listener(store.add)
        await until(lambda: len(fake.called("conversations.history")) >= 1)
        status = adapter.status()
        await adapter.stop_listener()
        return status
    status = asyncio.run(run())
    assert "app-level token" in status.detail


def test_stop_listener_ends_every_task(tokens):
    fake, adapter, sessions, _ = socket_setup(tokens, [[{"type": "hello"}]])

    async def run():
        await connect_and_discover(adapter, picked=["C0GEN"])
        await adapter.start_listener(store.add)
        await until(lambda: adapter.status().detail.startswith("Reading"))
        await adapter.stop_listener()
        await asyncio.sleep(0.05)
        others = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
        return others
    assert asyncio.run(run()) == []


# -- rate limits -------------------------------------------------------------------------

def test_retry_after_is_honoured():
    calls = []

    def handler(request):
        calls.append(time.monotonic())
        if len(calls) == 1:
            return httpx.Response(429, headers={"Retry-After": "7"})
        return httpx.Response(200, json={"ok": True, "messages": []})
    waits: list[float] = []
    now = [1000.0]

    async def sleep(seconds):
        waits.append(seconds)
        now[0] += seconds
    http = SlackHTTP(transport=httpx.MockTransport(handler), sleep=sleep, clock=lambda: now[0])
    result = asyncio.run(http.call("conversations.history", USER_TOKEN, {"channel": "C0GEN"}))
    assert result.data["ok"] and len(calls) == 2
    assert waits == [7.0]


def test_a_long_retry_after_is_not_slept_through_and_blocks_the_method():
    from service.platforms.slack_api import RateLimited

    def handler(request):
        return httpx.Response(429, headers={"Retry-After": "600"})
    http = SlackHTTP(transport=httpx.MockTransport(handler), sleep=lambda s: pytest.fail("slept"))
    with pytest.raises(RateLimited) as err:
        asyncio.run(http.call("conversations.history", USER_TOKEN, {"channel": "C0GEN"}))
    assert err.value.retry_after == 600.0
    assert http.wait_left("conversations.history") > 500
    assert http.wait_left("chat.postMessage") == 0


# -- sending -----------------------------------------------------------------------------

async def connected(adapter, picked=("C0GEN",)):
    await connect_and_discover(adapter, picked=picked)


def test_send_posts_as_the_owner_and_reports_the_permalink(tokens):
    fake = FakeSlack()
    adapter, _ = make(fake)

    async def run():
        await connected(adapter)
        return await adapter.send("C0GEN", "Build is green.")
    result = asyncio.run(run())
    assert result.status == "sent" and result.dispatch_started
    assert result.permalink.startswith("https://example-team.slack.com/archives/C0GEN/")
    assert result.display == GENERAL
    method, kind, params = [c for c in fake.calls if c[0] == "chat.postMessage"][0]
    assert kind == "user" and params == out(channel="C0GEN", text="Build is green.")


def test_send_timeout_after_dispatch_is_unknown(tokens):
    fake = FakeSlack()
    fake.routes["chat.postMessage"] = lambda p, k, request: httpx.ReadTimeout("slow", request=request)
    adapter, _ = make(fake)

    async def run():
        await connected(adapter)
        return await adapter.send("C0GEN", "hello")
    result = asyncio.run(run())
    assert result.status == "unknown" and result.dispatch_started


@pytest.mark.parametrize("answer", [
    lambda request: httpx.Response(502, text="Bad Gateway"),
    lambda request: httpx.Response(200, text="<html>proxy</html>"),
    lambda request: httpx.Response(200, json={"error": "not_in_channel"}),    # no "ok"
    lambda request: httpx.RemoteProtocolError("dropped", request=request),
    lambda request: httpx.ReadTimeout("slow", request=request),
])
def test_unreadable_or_dropped_answers_are_unknown_never_refusals(tokens, answer):
    fake = FakeSlack()
    fake.routes["chat.postMessage"] = lambda p, k, request: answer(request)
    adapter, _ = make(fake)

    async def run():
        await connected(adapter)
        return await adapter.send("C0GEN", "hello")
    result = asyncio.run(run())
    assert result.status == "unknown" and result.dispatch_started
    assert result.refused_by_platform is False
    assert len(fake.called("chat.postMessage")) == 1                        # never retried


def test_connect_is_two_bounded_checks_and_no_lookups(tokens):
    tokens.update({"slack-bot": BOT_TOKEN, "slack-app": APP_TOKEN})
    fake = FakeSlack()
    timeouts = []
    base = fake.r_auth_test

    def auth(params, kind, request):
        timeouts.append(request.extensions.get("timeout", {}).get("read"))
        return base(params, kind, request)
    fake.routes["auth.test"] = auth
    adapter, _ = make(fake)
    asyncio.run(adapter.connect())
    assert [m for m, _k, _p in fake.calls] == ["auth.test", "auth.test"]
    assert timeouts and all(t is not None and t <= 10.0 for t in timeouts)

    fake.routes["auth.test"] = {"ok": False, "_status": 429, "_headers": {"Retry-After": "45"}}
    adapter2, slept = make(fake)
    status = asyncio.run(adapter2.connect())
    assert not status.connected and "slow down" in status.detail and 45.0 not in slept


def test_send_that_never_left_is_not_sent(tokens):
    fake = FakeSlack()
    fake.routes["chat.postMessage"] = lambda p, k, request: httpx.ConnectError("offline", request=request)
    adapter, _ = make(fake)

    async def run():
        await connected(adapter)
        return await adapter.send("C0GEN", "hello")
    result = asyncio.run(run())
    assert result.status == "not_sent" and result.dispatch_started is False


def test_slack_refusals_and_rate_limits_are_never_reported_as_sent(tokens):
    fake = FakeSlack()
    adapter, _ = make(fake)
    outcomes = {}

    async def run():
        await connected(adapter)
        fake.routes["chat.postMessage"] = {"ok": False, "error": "not_in_channel"}
        outcomes["refused"] = await adapter.send("C0GEN", "hello")
        fake.routes["chat.postMessage"] = {"ok": False, "error": "missing_scope", "needed": "chat:write"}
        outcomes["scope"] = await adapter.send("C0GEN", "hello")
        outcomes["after_scope"] = await adapter.send("C0GEN", "hello")
    asyncio.run(run())
    refused = outcomes["refused"]
    assert refused.status == "not_sent" and refused.refused_by_platform is True
    assert "aren't in" in refused.error and "not_in_channel" in refused.error
    assert outcomes["scope"].refused_by_platform and "chat:write" in outcomes["scope"].error
    # Known missing scope: refused here, before anything leaves.
    assert outcomes["after_scope"].dispatch_started is False
    assert len(fake.called("chat.postMessage")) == 2

    fake2 = FakeSlack()
    fake2.routes["chat.postMessage"] = {"ok": False, "_status": 429, "_headers": {"Retry-After": "30"}}
    adapter2, slept = make(fake2)

    async def limited():
        await connected(adapter2)
        first = await adapter2.send("C0GEN", "hello")
        second = await adapter2.send("C0GEN", "hello")
        return first, second
    first, second = asyncio.run(limited())
    assert first.status == "not_sent" and "rate limiting" in first.error
    assert first.refused_by_platform is True
    assert second.dispatch_started is False and "wait" in second.error
    assert len(fake2.called("chat.postMessage")) == 1 and 30.0 not in slept


def test_send_only_to_picked_chats(tokens):
    fake = FakeSlack()
    adapter, _ = make(fake)

    async def run():
        await connected(adapter, picked=("C0GEN", "D0ALEX"))
        return (await adapter.send("C0RND", "hi"), await adapter.send("D0SAM1", "hi"),
                await adapter.send("D0ALEX", "hi"), await adapter.send("Alex Kim", "hi"))
    unpicked, unpicked_dm, dm, by_name = asyncio.run(run())
    for refused in (unpicked, unpicked_dm, by_name):        # send() takes an id, never a name
        assert refused.status == "not_sent" and refused.dispatch_started is False
    assert dm.status == "sent" and dm.display == ALEX
    assert [p["channel"] for p in fake.called("chat.postMessage")] == ["D0ALEX"]


def test_resolve_target_returns_picked_chats_only_and_never_guesses(tokens):
    fake = FakeSlack()
    adapter, _ = make(fake)
    asyncio.run(connected(adapter, picked=("C0GEN", "D0SAM1", "D0SAM2")))
    assert adapter.resolve_target("#general") == ("C0GEN", GENERAL)
    assert adapter.resolve_target("general") == ("C0GEN", GENERAL)
    assert adapter.resolve_target("Sam Rivera") == ("D0SAM1", "Sam Rivera")
    assert adapter.resolve_target("sammy") == ("D0SAM2", "Sam Okafor")      # their handle
    ambiguous = adapter.resolve_target("Sam")
    assert isinstance(ambiguous, str) and "More than one" in ambiguous
    for unpicked in ("#random", "Alex Kim", "alex"):                         # known, not picked
        reason = adapter.resolve_target(unpicked)
        assert isinstance(reason, str) and "Pick it" in reason, unpicked
    assert isinstance(adapter.resolve_target("Jordan"), str)
    assert adapter.resolve_target("  ") == "Who should it go to?"
    selection.set_selected("slack", ["C0GEN", "D0ALEX"])
    assert adapter.resolve_target("alex") == ("D0ALEX", ALEX)               # one picked Alex


# -- the bot ---------------------------------------------------------------------------------

def mention(n: int, text: str, user: str = "U0ALEX", **extra) -> dict:
    return envelope({"type": "app_mention", "channel": "C0GEN", "user": user, "text": text,
                     "ts": ts(100 - n), "event_ts": ts(100 - n), **extra}, n)


def run_bot(tokens, frames, reply, *, bot_scopes=None, picked=("C0GEN",), wait_for=None):
    fake, adapter, sessions, _ = socket_setup(tokens, [[{"type": "hello"}, *frames]], bot=True)
    if bot_scopes is not None:
        fake.bot_scopes = bot_scopes
    asked: list[delegate.DelegateRequest] = []

    async def handle(request):
        asked.append(request)
        return reply(request) if callable(reply) else reply
    adapter.delegate_handle = handle

    async def run():
        await connect_and_discover(adapter, picked=picked)
        await adapter.start_listener(store.add)
        await until(lambda: not sessions[0].frames and len(sessions[0].sent) == len(frames))
        if wait_for:
            await until(lambda: wait_for(fake, asked))
        await asyncio.sleep(0.1)
        await adapter.stop_listener()
    asyncio.run(run())
    return fake, asked


def test_mention_goes_to_the_delegate_and_a_private_reply_is_ephemeral(tokens):
    fake, asked = run_bot(
        tokens, [mention(1, f"<@{BOT_USER}> is Robin free thursday?", thread_ts=ts(500))],
        delegate.DelegateReply("Robin is busy Thursday.", "private"),
        wait_for=lambda f, a: f.called("chat.postEphemeral"))
    assert len(asked) == 1
    request = asked[0]
    assert request.platform == "slack" and request.workspace_id == TEAM
    assert request.channel_id == "C0GEN" and request.asker_id == "U0ALEX"
    assert request.asker_name == "Alex Kim" and request.text == "is Robin free thursday?"
    assert request.private_possible is True and request.thread_id == ts(500)
    (posted,) = [c for c in fake.calls if c[0] == "chat.postEphemeral"]
    assert posted[1] == "bot"
    assert posted[2] == out(channel="C0GEN", user="U0ALEX", text="Robin is busy Thursday.",
                            thread_ts=ts(500))
    assert not fake.called("chat.postMessage")


def test_channel_reply_is_posted_in_thread_and_none_posts_nothing(tokens):
    fake, _ = run_bot(tokens, [mention(1, f"<@{BOT_USER}> hi")],
                      delegate.DelegateReply("Hello!", "channel"),
                      wait_for=lambda f, a: f.called("chat.postMessage"))
    (posted,) = [c for c in fake.calls if c[0] == "chat.postMessage"]
    assert posted[1] == "bot" and posted[2] == out(channel="C0GEN", text="Hello!", thread_ts=ts(99))
    fake, asked = run_bot(tokens, [mention(1, f"<@{BOT_USER}> hi")], None,
                          wait_for=lambda f, a: a)
    assert asked and not fake.called("chat.postMessage") and not fake.called("chat.postEphemeral")


def test_private_reply_that_cannot_be_private_posts_nothing(tokens):
    fake, asked = run_bot(tokens, [mention(1, f"<@{BOT_USER}> secret?")],
                          lambda r: delegate.DelegateReply("only for you", "private"),
                          bot_scopes="app_mentions:read,im:history",
                          wait_for=lambda f, a: a)
    assert asked and asked[0].private_possible is False
    assert not fake.called("chat.postMessage") and not fake.called("chat.postEphemeral")


def test_ephemeral_failure_never_falls_back_to_a_public_post(tokens):
    tokens_ = tokens
    fake, adapter, sessions, _ = socket_setup(tokens_, [[{"type": "hello"},
                                                          mention(1, f"<@{BOT_USER}> q")]], bot=True)
    fake.routes["chat.postEphemeral"] = {"ok": False, "error": "user_not_in_channel"}

    async def handle(request):
        return delegate.DelegateReply("answer", "private")
    adapter.delegate_handle = handle

    async def run():
        await connect_and_discover(adapter, picked=["C0GEN"])
        await adapter.start_listener(store.add)
        await until(lambda: fake.called("chat.postEphemeral"))
        await asyncio.sleep(0.05)
        await adapter.stop_listener()
    asyncio.run(run())
    assert not fake.called("chat.postMessage")


def test_bot_dm_is_answered_in_the_dm_and_owner_dms_are_not_questions(tokens):
    dm_to_bot = envelope({"type": "message", "channel": "D0BOTALEX", "channel_type": "im",
                          "user": "U0ALEX", "text": "are you around?", "ts": ts(50)}, 1)
    owner_dm = envelope({"type": "message", "channel": "D0SAM1", "channel_type": "im",
                         "user": "U0SAM1", "text": SECRET_TEXT, "ts": ts(40)}, 2)
    bot_echo = envelope({"type": "message", "channel": "D0BOTALEX", "channel_type": "im",
                         "user": BOT_USER, "bot_id": "B0BOT", "text": "echo", "ts": ts(30)}, 3)
    fake, asked = run_bot(tokens, [dm_to_bot, owner_dm, bot_echo],
                          delegate.DelegateReply("Yes.", "private"),
                          wait_for=lambda f, a: f.called("chat.postMessage"))
    assert [r.text for r in asked] == ["are you around?"]
    assert asked[0].private_possible and asked[0].thread_id == ""
    (posted,) = [c for c in fake.calls if c[0] == "chat.postMessage"]
    assert posted[1] == "bot" and posted[2] == out(channel="D0BOTALEX", text="Yes.")
    # The DM with the bot is not the owner's chat history (not picked): nothing stored.
    assert not any(m.channel_id == "D0BOTALEX" for m in store.messages("slack"))


def test_bots_and_the_bot_itself_are_ignored_and_floods_are_cut_off(tokens):
    frames = [mention(1, f"<@{BOT_USER}> loop", user=BOT_USER),
              mention(2, f"<@{BOT_USER}> beep", bot_id="B0OTHER")]
    frames += [mention(n, f"<@{BOT_USER}> question {n}") for n in range(3, 13)]
    fake, asked = run_bot(tokens, frames, None, wait_for=lambda f, a: len(a) >= 4)
    assert [r.text for r in asked] == ["question 3", "question 4", "question 5", "question 6"]


def test_flood_guard_window_and_total():
    now = [0.0]
    guard = FloodGuard(per_asker=2, total=3, window=60.0, clock=lambda: now[0])
    assert guard.allow("a") and guard.allow("a") and not guard.allow("a")
    assert guard.allow("b") and not guard.allow("c")      # total reached
    now[0] = 61.0
    assert guard.allow("a") and guard.allow("c")


def test_text_helpers():
    assert strip_mention(f"<@{BOT_USER}>  when is   lunch?", BOT_USER) == "when is lunch?"
    assert plain_text("hi <@U0SAM1> see <#C0GEN|general> &amp; <https://example.com|docs> <!here>",
                      lambda uid: "Sam Rivera") == "hi @Sam Rivera see #general & docs (https://example.com) @here"


# -- privacy -------------------------------------------------------------------------------

def test_tokens_and_message_text_are_never_logged(tokens, caplog):
    caplog.set_level(logging.DEBUG)
    tokens.update({"slack-bot": BOT_TOKEN})
    frames = [envelope(msg("C0GEN", 30, SECRET_TEXT, channel_type="channel"), 1),
              mention(2, f"<@{BOT_USER}> {SECRET_TEXT}")]
    fake, _ = run_bot(tokens, frames, delegate.DelegateReply(SECRET_TEXT, "private"),
                      wait_for=lambda f, a: f.called("chat.postEphemeral"))
    for secret in (USER_TOKEN, BOT_TOKEN, APP_TOKEN, SECRET_TEXT):
        assert secret not in caplog.text


def test_registry_lists_the_real_slack_adapter():
    adapter = registry.get("slack")
    assert isinstance(adapter, SlackAdapter)
    fields = {f["account"] for f in adapter.describe()["setup"]["fields"]}
    assert fields == {"slack-user", "slack-bot", "slack-app"}


# -- later answers (service.delegate.drain) ----------------------------------------------

def delivery(asker="U0ALEX", text="Robin is free now.", workspace=TEAM, channel="C0GEN"):
    from service.delegate.engine import Delivery
    return Delivery(platform="slack", workspace_id=workspace, channel_id=channel, asker_id=asker,
                    thread_id=ts(400), text=text, follow_up="fu-1")


def run_drain(tokens, batches, *, bot=True, bot_scopes=None, wait_for=None, start=True):
    tokens["slack-app"] = APP_TOKEN
    if bot:
        tokens["slack-bot"] = BOT_TOKEN
    fake = FakeSlack()
    if bot_scopes is not None:
        fake.bot_scopes = bot_scopes
    adapter, _ = make(fake, sessions=[FakeWS([{"type": "hello"}], hold=True)])
    drained: list[str] = []

    async def drain(platform):
        drained.append(platform)
        return batches.pop(0) if batches else []
    adapter.delegate_drain = drain

    async def run():
        await connect_and_discover(adapter, picked=["C0GEN"])
        if start:
            await adapter.start_listener(store.add)
            await until(lambda: drained and (wait_for is None or wait_for(fake)))
            await asyncio.sleep(0.05)
            await adapter.stop_listener()
        count = len(drained)
        await asyncio.sleep(0.05)
        assert len(drained) == count            # nothing drained once stopped
        return adapter.status()
    status = asyncio.run(run())
    return fake, drained, status


def test_a_drained_answer_becomes_a_dm_to_that_asker_only(tokens):
    fake, drained, _ = run_drain(tokens, [[delivery()]],
                                 wait_for=lambda f: f.called("chat.postMessage"))
    assert drained[0] == "slack"
    opened = [c for c in fake.calls if c[0] == "conversations.open"]
    assert opened == [("conversations.open", "bot", {"users": "U0ALEX"})]
    posts = [c for c in fake.calls if c[0] == "chat.postMessage"]
    assert posts == [("chat.postMessage", "bot", out(channel="D0BOTALEX", text="Robin is free now."))]
    assert not fake.called("chat.postEphemeral")


def test_an_undeliverable_answer_is_dropped_never_posted_in_a_channel(tokens):
    items = [delivery(asker="U0GONE"),                         # Slack won't open the DM
             delivery(workspace="T0OTHER"),                    # another workspace
             delivery(asker=BOT_USER), delivery(text="  ")]    # the bot itself; nothing to say
    fake, _, _ = run_drain(tokens, [items], wait_for=lambda f: f.called("conversations.open"))
    assert [p["users"] for p in fake.called("conversations.open")] == ["U0GONE"]
    assert not fake.called("chat.postMessage") and not fake.called("chat.postEphemeral")

    fake, _, status = run_drain(tokens, [[delivery()]], bot_scopes="app_mentions:read,chat:write,im:history")
    assert "im:write" in status.detail
    assert not fake.called("conversations.open") and not fake.called("chat.postMessage")


def test_nothing_is_drained_while_disconnected_or_without_the_bot(tokens):
    fake, drained, _ = run_drain(tokens, [[delivery()]], start=False)
    assert drained == []
    # Without a bot token the listener runs but never drains.
    tokens["slack-app"] = APP_TOKEN
    tokens.pop("slack-bot", None)
    fake = FakeSlack()
    adapter, _ = make(fake, sessions=[FakeWS([{"type": "hello"}], hold=True)])
    calls = []

    async def drain(platform):
        calls.append(platform)
        return [delivery()]
    adapter.delegate_drain = drain

    async def run():
        await connect_and_discover(adapter, picked=["C0GEN"])
        await adapter.start_listener(store.add)
        await until(lambda: adapter.status().detail.startswith("Reading"))
        await asyncio.sleep(0.05)
        await adapter.stop_listener()
        await adapter.disconnect()
        assert await adapter._deliver_pending() == 0        # disconnected: no drain
    asyncio.run(run())
    assert calls == [] and not fake.called("chat.postMessage")


# -- review repairs -----------------------------------------------------------------------

@pytest.mark.parametrize("code", ["fatal_error", "internal_error", "request_timeout",
                                  "service_unavailable", "something_new"])
def test_slack_errors_that_may_have_posted_are_unknown(tokens, code):
    fake = FakeSlack()
    fake.routes["chat.postMessage"] = {"ok": False, "error": code}
    adapter, _ = make(fake)

    async def run():
        await connected(adapter)
        return await adapter.send("C0GEN", "hello")
    result = asyncio.run(run())
    assert result.status == "unknown" and result.refused_by_platform is False
    assert result.dispatch_started


@pytest.mark.parametrize("code", ["channel_not_found", "is_archived", "msg_too_long", "no_text",
                                  "restricted_action", "restricted_action_read_only_channel",
                                  "invalid_auth", "token_revoked"])
def test_slack_errors_that_prove_nothing_was_posted_are_refusals(tokens, code):
    fake = FakeSlack()
    fake.routes["chat.postMessage"] = {"ok": False, "error": code}
    adapter, _ = make(fake)

    async def run():
        await connected(adapter)
        return await adapter.send("C0GEN", "hello")
    result = asyncio.run(run())
    assert result.status == "not_sent" and result.refused_by_platform is True
    assert code in result.error


def test_a_socket_that_drops_after_hello_backs_off_and_never_backfills_twice_at_once(tokens, monkeypatch):
    from service.platforms import slack as slack_module
    monkeypatch.setattr(slack_module, "SOCKET_FAILURES_BEFORE_POLLING", 50)
    monkeypatch.setattr(slack_module, "HISTORY_CALLS_PER_HOUR", 5)
    sessions_frames = [[{"type": "hello"}] for _ in range(8)]
    fake, adapter, sessions, slept = socket_setup(tokens, sessions_frames, hold_last=True)
    fake.history = {"C0GEN": [msg("C0GEN", 60, "hi")], "C0RND": [msg("C0RND", 60, "yo")]}
    active = [0]
    peak = [0]

    async def run():
        await connect_and_discover(adapter, picked=["C0GEN", "C0RND"])
        reads = adapter._read_picked_locked

        async def slow_read(sink):
            active[0] += 1
            peak[0] = max(peak[0], active[0])
            try:
                await asyncio.sleep(0.03)
                return await reads(sink)
            finally:
                active[0] -= 1
        adapter._read_picked_locked = slow_read
        await adapter.start_listener(store.add)
        await until(lambda: fake.sessions_opened == 8)
        await asyncio.sleep(0.3)
        await adapter.stop_listener()
    asyncio.run(run())
    backoffs = [x for x in slept if 0.5 < x < 400]
    assert len(backoffs) >= 6
    assert all(b > a for a, b in zip(backoffs[:5], backoffs[1:6]))      # never reset to 1 s
    assert peak[0] == 1                                                # one read at a time
    assert len(fake.called("conversations.history")) <= 5              # the hourly budget


def test_a_connection_that_stayed_up_reconnects_at_once_on_refresh(tokens, monkeypatch):
    from service.platforms import slack as slack_module
    monkeypatch.setattr(slack_module, "STABLE_SOCKET_S", 0.0)
    first = [{"type": "hello"}, {"type": "disconnect", "reason": "refresh_requested"}]
    fake, adapter, sessions, slept = socket_setup(tokens, [first, [{"type": "hello"}]])

    async def run():
        await connect_and_discover(adapter, picked=["C0GEN"])
        await adapter.start_listener(store.add)
        await until(lambda: fake.sessions_opened == 2)
        await adapter.stop_listener()
    asyncio.run(run())
    assert not [x for x in slept if 0.5 < x < 400]


def test_broadcast_pings_are_sent_as_plain_text(tokens):
    fake = FakeSlack()
    adapter, _ = make(fake)

    async def run():
        await connected(adapter)
        return await adapter.send("C0GEN", "<!channel> ship it <!here|here> <!subteam^S0ENG|@eng> "
                                           "<!everyone> cc <@U0SAM1> @here")
    assert asyncio.run(run()).status == "sent"
    (body,) = fake.called("chat.postMessage")
    assert body["parse"] == "none" and body["link_names"] is False
    text = body["text"]
    for ping in ("<!channel>", "<!here|here>", "<!subteam^S0ENG|@eng>", "<!everyone>"):
        assert ping not in text and ping.replace("<", "&lt;").replace(">", "&gt;") in text
    assert "<@U0SAM1>" in text and text.endswith("@here")


# (typed text, what it showed as before (the earlier code's body through
# plain_text), what it must show as now). Slack reads &, < and > as markup, so
# a link, a channel link, a date or an entity in the text was rewritten; only
# one person's mention (<@U…>) is meant to stay live, as the docs say.
OUTBOUND_CASES = [
    ("Lunch at noon?", "Lunch at noon?", "Lunch at noon?"),
    ("Tom & Jerry", "Tom & Jerry", "Tom & Jerry"),
    ("a < b and c > d", "a < b and c > d", "a < b and c > d"),
    ("5 > 3 & 2 < 4", "5 > 3 & 2 < 4", "5 > 3 & 2 < 4"),
    ("Use Vec<String> and press <Enter>", "Use Vec<String> and press <Enter>",
     "Use Vec<String> and press <Enter>"),
    ("see https://example.invalid/page?a=1&b=2", "see https://example.invalid/page?a=1&b=2",
     "see https://example.invalid/page?a=1&b=2"),
    ("<sam@example.invalid>", "<sam@example.invalid>", "<sam@example.invalid>"),
    ("-> and <-", "-> and <-", "-> and <-"),
    ("<3 you", "<3 you", "<3 you"),
    ("@here plain", "@here plain", "@here plain"),
    ("x<y>z", "x<y>z", "x<y>z"),
    ("<>", "<>", "<>"),
    ("line1\n<b>bold</b>", "line1\n<b>bold</b>", "line1\n<b>bold</b>"),
    ("Price: $5 & up", "Price: $5 & up", "Price: $5 & up"),
    ("<!channel> look", "<!channel> look", "<!channel> look"),
    ("<!here|here> now", "<!here|here> now", "<!here|here> now"),
    ("<!subteam^S0TEAM|@design> review", "<!subteam^S0TEAM|@design> review",
     "<!subteam^S0TEAM|@design> review"),
    ("<!everyone>", "<!everyone>", "<!everyone>"),
    ("<@U0SAM1> can you check?", "@U0SAM1 can you check?", "@U0SAM1 can you check?"),
    ("<@U0SAM1|sam> hi", "@sam hi", "@sam hi"),
    ("<@W0SAM2> thanks", "@W0SAM2 thanks", "@W0SAM2 thanks"),
    # Rewritten before, shown as typed now:
    ("<https://example.invalid|your invoice>", "your invoice (https://example.invalid)",
     "<https://example.invalid|your invoice>"),
    ("<https://example.invalid>", "https://example.invalid", "<https://example.invalid>"),
    ("<mailto:sam@example.invalid>", "mailto:sam@example.invalid", "<mailto:sam@example.invalid>"),
    ("<#C0GEN> is the place", "#C0GEN is the place", "<#C0GEN> is the place"),
    ("<#C0GEN|general>", "#general", "<#C0GEN|general>"),
    ("&lt;tag&gt;", "<tag>", "&lt;tag&gt;"),
    ("&amp; already escaped", "& already escaped", "&amp; already escaped"),
    ("&#60;script&#62;", "<script>", "&#60;script&#62;"),
    ("<!-- note -->", "", "<!-- note -->"),
    ("<!date^1392734382^{date}|Feb 18>", "", "<!date^1392734382^{date}|Feb 18>"),
    ("Reply to <@U0SAM1>, cc <#C0RND>", "Reply to @U0SAM1, cc #C0RND",
     "Reply to @U0SAM1, cc <#C0RND>"),
]


@pytest.mark.parametrize("typed,before,shown", OUTBOUND_CASES)
def test_outbound_text_posts_as_typed(typed, before, shown):
    import re
    from service.platforms.slack import _outbound
    body = _outbound("C0GEN", typed)["text"]
    assert plain_text(body) == shown
    if before == typed:
        assert shown == before                      # what was right stays right
    live = re.sub(r"<@[UW][A-Z0-9]+(?:\|[^<>]*)?>", "", body)
    assert "<" not in live and ">" not in live      # no markup but one person's mention


def test_outbound_escaping_is_slack_s_own():
    from service.platforms.slack import _outbound
    assert _outbound("C0GEN", "Tom & Jerry <3")["text"] == "Tom &amp; Jerry &lt;3"
    assert _outbound("C0GEN", "<https://example.invalid|y>")["text"] == \
        "&lt;https://example.invalid|y&gt;"
    assert _outbound("C0GEN", "&lt; <@U0SAM1>")["text"] == "&amp;lt; <@U0SAM1>"


def test_a_delegate_reply_cannot_ping_the_channel(tokens):
    fake, _ = run_bot(tokens, [mention(1, f"<@{BOT_USER}> hi")],
                      delegate.DelegateReply("<!channel> look", "channel"),
                      wait_for=lambda f, a: f.called("chat.postMessage"))
    (posted,) = fake.called("chat.postMessage")
    assert posted["text"] == "&lt;!channel&gt; look"


def test_a_picked_chat_missing_from_the_listing_is_kept(tokens, slack_in_registry):
    """A complete listing that no longer shows a picked chat never erases it:
    it stays picked with its messages, marked not found, and the card refuses it."""
    fake = FakeSlack()
    adapter, _ = make(fake)
    asyncio.run(connected(adapter, picked=("C0GEN", "D0ALEX")))
    store.add(store.ChatMessage(platform="slack", channel_id="D0ALEX", channel_label="Alex Kim",
                                channel_kind="dm", sender_id="U0ALEX", sender_name="Alex Kim",
                                direction="in", timestamp=NOW - 30, text="see you at 3",
                                message_id="D0ALEX:1"))
    base = fake.r_users_conversations

    def short(params, kind, request):            # the listing now leaves out D0ALEX
        page = base(params, kind, request)
        page["channels"] = [c for c in page["channels"] if c["id"] != "D0ALEX"]
        return page
    fake.routes["users.conversations"] = short

    async def run():
        await adapter.connect()
        discovery = await adapter.list_channels()
        selection.set_discovered("slack", discovery)
        return discovery
    discovery = asyncio.run(run())
    assert discovery.complete is True
    assert selection.selected("slack") == frozenset({"C0GEN", "D0ALEX"})
    assert selection.missing("slack") == frozenset({"D0ALEX"})
    assert [m.text for m in store.messages("slack", "D0ALEX")] == ["see you at 3"]
    problem, card, _receipt = bound_send(adapter, "Alex Kim", "hi")
    assert problem is not None and "not found" in str(problem) and card is None
    assert not fake.called("chat.postMessage")


def test_truncation_keeps_every_picked_chat_and_says_so(tokens, monkeypatch):
    fake = FakeSlack()
    adapter, _ = make(fake)
    asyncio.run(connected(adapter, picked=("D0SAM2",)))     # a DM, which sorts last
    monkeypatch.setattr(selection, "MAX_CHANNELS", 3)

    async def run():
        await adapter.connect()
        found = await adapter.list_channels()
        return found, adapter.status()
    found, status = asyncio.run(run())
    assert found.complete is False                         # cut short: retires nothing
    assert len(found.channels) == 3 and "D0SAM2" in {c.id for c in found.channels}
    assert "aren't shown" in status.detail and "4 aren't" in status.detail


def test_a_person_named_like_a_channel_never_looks_like_one(tokens, slack_in_registry):
    PEOPLE["U0ALEX"] = ("#general‮", "#general")
    try:
        fake = FakeSlack()
        adapter, _ = make(fake)
        asyncio.run(connected(adapter, picked=("C0GEN", "D0ALEX")))
        dm = selection.channel("slack", "D0ALEX")
        assert dm.kind == "dm" and "‮" not in dm.label
        # The kind comes from the platform's field, never from the name.
        assert adapter.describe_target("D0ALEX") == "Slack direct message with #general in Example Team"
        refused = adapter.resolve_target("#general")         # a channel and a person: ambiguous
        assert isinstance(refused, str) and "More than one" in refused
        problem, card, _ = bound_send(adapter, "#general", "hi")
        assert problem is not None and card is None and not fake.called("chat.postMessage")
        selection.set_selected("slack", ["D0ALEX"])          # only the person is picked
        problem, card, receipt = bound_send(adapter, "#general", "hi")
        assert problem is None
        assert "To: Slack direct message with #general in Example Team" in card
        assert str(receipt).startswith("Sent to Slack direct message with #general in Example Team")
        assert [p["channel"] for p in fake.called("chat.postMessage")] == ["D0ALEX"]
    finally:
        PEOPLE["U0ALEX"] = ("Alex Kim", "alex")


def test_the_card_and_receipt_name_app_kind_chat_and_workspace(tokens, slack_in_registry):
    fake = FakeSlack()
    adapter, _ = make(fake)
    asyncio.run(connected(adapter, picked=("C0GEN", "D0SAM1")))
    assert adapter.describe_target("C0GEN") == "Slack channel #general in Example Team"
    assert adapter.describe_target("D0SAM1") == "Slack direct message with Sam Rivera in Example Team"
    assert adapter.describe_target("nope") == ""
    problem, card, receipt = bound_send(adapter, "Sam Rivera", "Running late")
    assert problem is None
    assert card == "App: Slack\nTo: Slack direct message with Sam Rivera in Example Team\n\nRunning late"
    assert str(receipt).startswith("Sent to Slack direct message with Sam Rivera in Example Team")
    assert [p["channel"] for p in fake.called("chat.postMessage")] == ["D0SAM1"]


def test_every_resolved_name_is_registered_for_masking_and_the_owner_is_known(tokens):
    from service.platforms import names
    names.forget("slack")
    frames = [{"type": "hello"},
              envelope(msg("C0GEN", 30, "<@U0SAM2> and <@U0OWNER> can you look?"), 1)]
    fake, adapter, sessions, _ = socket_setup(tokens, [frames])

    async def run():
        await connect_and_discover(adapter, picked=["C0GEN"])
        await adapter.start_listener(store.add)
        await until(lambda: store.messages("slack") and adapter.owner_names())
        await adapter.stop_listener()
    asyncio.run(run())
    held = names.registered()
    for name in ("Sam Rivera", "Sam Okafor", "sammy", "Alex Kim", "Robin Test"):
        assert name in held, name
    (stored_msg,) = store.messages("slack")
    assert stored_msg.text == "@Sam Okafor and @Robin Test can you look?"
    assert adapter.owner_user_id() == OWNER
    assert adapter.owner_names()[0] == "Robin Test" and "robin" in adapter.owner_names()
    names.forget("slack")


# -- the token never leaves the request ---------------------------------------------------

@pytest.mark.parametrize("failure", [httpx.ConnectError, httpx.ReadTimeout, 500, 404])
def test_a_failed_call_never_shows_the_token(failure, caplog):
    """The token rides only in the Authorization header. A failed call raises an
    error with no reference to httpx's request (not even as __context__), and
    nothing logged or raised carries the token."""
    import traceback
    from service.platforms.slack_api import SlackError
    caplog.set_level(logging.DEBUG)

    def handler(request):
        if isinstance(failure, int):
            return httpx.Response(failure, json={"ok": False, "error": "channel_not_found"})
        raise failure(f"synthetic failure for {request.url} {dict(request.headers)}", request=request)
    http = SlackHTTP(transport=httpx.MockTransport(handler), sleep=lambda s: pytest.fail("slept"))
    with pytest.raises(SlackError) as caught:
        asyncio.run(http.call("chat.postMessage", USER_TOKEN, {"channel": "C0GEN", "text": "hi"}))
    exc = caught.value
    assert exc.__context__ is None and exc.__cause__ is None
    shown = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    assert USER_TOKEN not in shown + str(exc) + repr(exc.args)
    assert USER_TOKEN not in caplog.text


# --- what httpx and httpcore log (service/platforms/log_redaction.py) ---------

TRACE = 5      # httpcore's and httpx's own TRACE level, below DEBUG


@pytest.mark.parametrize("token", [USER_TOKEN, BOT_TOKEN, "-".join(["xapp", "1", _FAKE, "0" * 8])])
def test_a_slack_token_in_an_authorization_header_at_trace_is_scrubbed(token, caplog):
    import logging
    headers = [(b"Host", b"slack.com"), (b"Authorization", f"Bearer {token}".encode()),
               (b"Content-Type", b"application/json")]
    log = logging.getLogger("httpcore.http11")
    with caplog.at_level(TRACE, logger="httpcore.http11"):
        log.log(TRACE, "send_request_headers.started request=<Request [b'POST']> headers=%r", headers)
        log.log(TRACE, "send_request_headers.started headers=" + repr(headers))
        log.log(TRACE, "Authorization: Bearer %s", token)
        log.log(TRACE, "token on its own %s", token)
        log.log(TRACE, "wss://wss-primary.slack.com/link/?ticket=%s&app_id=A0", "t" * 40)
    mine = [r for r in caplog.records if r.name == "httpcore.http11"]
    assert len(mine) == 5
    shown = caplog.text + "".join(r.getMessage() + repr(r.args) + repr(r.msg) for r in mine)
    assert token not in shown and _FAKE not in shown and "t" * 40 not in shown
    assert "slack.com" in shown and "application/json" in shown and "app_id=A0" in shown


def test_log_redaction_is_installed_with_the_package_for_a_slack_only_session():
    """Importing only the Slack client (no Discord module) already installs it,
    and so does the service's own start-up import."""
    import subprocess
    import sys
    code = (
        "import logging, sys\n"
        "import service.platforms.slack_api\n"
        "assert 'service.platforms.discord_rest' not in sys.modules\n"
        "assert getattr(logging.getLogRecordFactory(), '_harbor_redacts_http_logs', False)\n"
        "r = logging.getLogRecordFactory()('httpcore.connection', 10, 'f', 1, 'Authorization: Bearer %s', ('s' * 30,), None)\n"
        "assert 's' * 30 not in r.getMessage(), r.getMessage()\n"
        "print('ok')\n")
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0 and done.stdout.strip() == "ok", done.stderr
    main = (pathlib.Path(__file__).resolve().parents[1] / "service" / "main.py").read_text()
    assert "from service.platforms.api import router as platforms_router" in main
