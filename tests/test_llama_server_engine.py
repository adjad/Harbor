"""The Linux build's engine path against an in-process fake llama-server.

The fake speaks only what llama-server has: GET /health, GET /v1/models and
POST /v1/chat/completions, and it requires the Bearer key. Every request it gets
is recorded, so the tests can prove that no oMLX route (/v1/models/status, /load,
/unload, /api/status, /v1/harbor/*, /admin/*) and no oMLX-only field or header is
ever sent. The platform flags are set by each test, so this runs on macOS and Linux.
"""
from __future__ import annotations

import json
import os
import socket
import socketserver
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from service import hostplatform
from tests import fake_proc


class QuickServer(ThreadingHTTPServer):
    """ThreadingHTTPServer without HTTPServer.server_bind's reverse lookup of its own
    address (socket.getfqdn), which can take many seconds on a hosted Mac."""

    def server_bind(self):
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    accepted = 0                # connections taken, whether or not a request followed

    def get_request(self):
        request = super().get_request()
        self.accepted += 1
        return request


ENGINE_KEY = "fedcba9876543210" * 4        # invented
MODEL = hostplatform.LINUX_GENERAL_MODEL
LLAMA_ROUTES = {("GET", "/health"), ("GET", "/v1/models"), ("POST", "/v1/chat/completions")}
# top_p and top_k are llama-server request fields too: Gemma's sampling is sent with each request.
OMLX_ONLY_FIELDS = {"gpu_power_limit_w", "min_p", "repetition_penalty"}


def _loopback_refusal() -> str | None:
    """Why this process cannot run a real loopback listener, or None. The macOS Simulation
    QA sandbox denies it; the tests that need one skip there, as tests/test_bundled_engine.py
    does, and run for real everywhere else."""
    try:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
    except OSError:
        return "needs loopback sockets (refused by this sandbox)"
    return None


def test_loopback_probe_reports_a_refused_bind(monkeypatch):
    def refuse(self, address):
        raise PermissionError("denied")
    monkeypatch.setattr(socket.socket, "bind", refuse)
    assert "loopback" in _loopback_refusal()


class FakeLlamaServer:
    def __init__(self):
        self.requests: list[dict] = []
        self.healthy = True
        self.answer = "Rayleigh scattering."
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _send(self, status, body, content_type="application/json"):
                data = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _record(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                outer.requests.append({"method": self.command, "path": self.path,
                                       "headers": {k.lower(): v for k, v in self.headers.items()},
                                       "body": json.loads(body) if body else None})
                if self.headers.get("Authorization") != f"Bearer {ENGINE_KEY}":
                    self._send(401, {"error": {"message": "Invalid API Key", "type": "authentication_error"}})
                    return None
                return outer.requests[-1]

            def do_GET(self):
                if self._record() is None:
                    return
                if self.path == "/health":
                    if outer.healthy:
                        self._send(200, {"status": "ok"})
                    else:
                        self._send(503, {"error": {"code": 503, "message": "Loading model"}})
                elif self.path == "/v1/models":
                    self._send(200, {"object": "list", "data": [
                        {"id": MODEL, "object": "model", "owned_by": "llamacpp", "created": 1}]})
                else:
                    self._send(404, {"error": {"code": 404, "message": "File Not Found"}})

            def do_POST(self):
                record = self._record()
                if record is None:
                    return
                if self.path != "/v1/chat/completions":
                    self._send(404, {"error": {"code": 404, "message": "File Not Found"}})
                    return
                if record["body"].get("stream"):
                    chunks = [{"choices": [{"index": 0, "delta": {"reasoning_content": "Think."}}]}]
                    chunks += [{"choices": [{"index": 0, "delta": {"content": piece}}]}
                               for piece in (outer.answer[:8], outer.answer[8:])]
                    chunks.append({"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]})
                    payload = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
                    self._send(200, payload.encode(), "text/event-stream")
                else:
                    self._send(200, {"object": "chat.completion", "model": MODEL, "choices": [{
                        "index": 0, "finish_reason": "stop",
                        "message": {"role": "assistant", "content": outer.answer}}],
                        "usage": {"prompt_tokens": 12, "completion_tokens": 4, "total_tokens": 16}})

        self.server = QuickServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def accepted(self, at_least=0):
        """How many connections the fake engine has taken. The server's thread takes
        one a moment after the client's connect returns, so wait briefly for `at_least`."""
        deadline = time.monotonic() + 5
        while self.server.accepted < at_least and time.monotonic() < deadline:
            time.sleep(0.01)
        return self.server.accepted

    def paths(self):
        return {(r["method"], r["path"]) for r in self.requests}


def _write_key(path, mode=0o600):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    with os.fdopen(fd, "w") as out:
        out.write(ENGINE_KEY + "\n")
    os.chmod(path, mode)
    return path


@pytest.fixture
def engine(monkeypatch, tmp_path):
    reason = _loopback_refusal()
    if reason:
        pytest.skip(reason)
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setattr(hostplatform, "IS_MACOS", False)
    monkeypatch.setattr(hostplatform, "IS_INTEL_MAC", False)
    server = FakeLlamaServer()
    key = _write_key(tmp_path / "engine.key")
    monkeypatch.setenv("HARBOR_ENGINE_URL", f"http://127.0.0.1:{server.port}")
    monkeypatch.setenv("HARBOR_ENGINE_KEY_FILE", str(key))
    monkeypatch.setenv("HARBOR_ENGINE_MODEL", MODEL)
    monkeypatch.setenv("HARBOR_ENGINE_CONTEXT", "16384")
    server.key_file = key
    # The kernel's socket table, made up so the tests run the same on macOS: the fake
    # engine's port is listed as this user's until a test rewrites the table.
    server.proc = tmp_path / "proc"
    server.listed = lambda uid=None, port=None: fake_proc.write(server.proc, v4=[fake_proc.row(
        "127.0.0.1", server.port if port is None else port,
        os.geteuid() if uid is None else uid, 4242)], v6=[])
    server.listed()
    monkeypatch.setattr(hostplatform, "PROC", server.proc)
    yield server
    server.close()


def _assert_only_llama_routes(server):
    assert server.requests, "nothing reached the engine"
    assert server.paths() <= LLAMA_ROUTES, server.paths() - LLAMA_ROUTES
    for request in server.requests:
        assert request["headers"].get("authorization") == f"Bearer {ENGINE_KEY}"
        assert not any(name.startswith("x-omlx") for name in request["headers"])
        body = request["body"] or {}
        assert not (OMLX_ONLY_FIELDS & set(body)), body


async def test_ask_turn_readiness_and_stream_use_only_llama_routes(engine):
    from service.config.endpoints import role_target
    from service.inference.omlx_client import OMLXClient
    from service.inference.readiness import TurnInferenceClient

    target = role_target("agent")
    assert target.model == MODEL and target.endpoint.provider == "llama-server"
    client = OMLXClient(target=target)
    started = []

    async def start_engine():
        started.append(True)

    turn = TurnInferenceClient(client, start_engine)
    try:
        events = [e async for e in turn.stream_events(
            MODEL, [{"role": "user", "content": "Why is the sky blue?"}], max_tokens=64,
            chat_template_kwargs={"enable_thinking": True})]
    finally:
        await client.aclose()
    assert started == []                               # the probe proved it: no start path
    assert "".join(e["text"] for e in events if e["kind"] == "content") == engine.answer
    assert [e["text"] for e in events if e["kind"] == "reasoning"] == ["Think."]
    assert events[-1]["kind"] == "final" and events[-1]["message"]["content"] == engine.answer
    _assert_only_llama_routes(engine)
    chat = [r for r in engine.requests if r["path"] == "/v1/chat/completions"]
    assert len(chat) == 1
    assert chat[0]["body"]["chat_template_kwargs"] == {"enable_thinking": True}
    assert chat[0]["body"]["model"] == MODEL and chat[0]["body"]["stream"] is True


async def test_health_ensure_only_residency_and_chat(engine):
    from service.inference.omlx_client import OMLXClient
    client = OMLXClient()          # the service's module-level client, as main.py builds it
    try:
        assert client.managed and client.endpoint_name == "local"
        assert await client.health() == {"status": "ok"}
        await client.ensure_only(MODEL, exclusive=True)
        assert await client.loaded_models() == [MODEL]
        await client.unload(MODEL)
        await client.load(MODEL)
        data = await client.chat(MODEL, [{"role": "user", "content": "hi"}], max_tokens=32,
                                 engine_headers={"X-oMLX-Cache-Store": "off"})
        assert data["choices"][0]["message"]["content"] == engine.answer
        from service.inference.omlx_client import ModelLoadError
        with pytest.raises(ModelLoadError):
            await client.ensure_only("gemma-4-E4B-it-oQ4e-mtp")   # not what the engine serves
        with pytest.raises(ModelLoadError):
            await client.load("some-other-model")
    finally:
        await client.aclose()
    _assert_only_llama_routes(engine)
    assert ("GET", "/health") in engine.paths()


async def test_engine_still_loading_is_not_healthy(engine):
    from service.inference.omlx_client import ModelLoadError, OMLXClient
    engine.healthy = False
    client = OMLXClient()
    try:
        with pytest.raises(ModelLoadError):
            await client.health()
    finally:
        await client.aclose()
    _assert_only_llama_routes(engine)


async def test_a_key_file_gone_unsafe_refuses_before_sending(engine):
    from service.inference.omlx_client import ModelLoadError, OMLXClient
    client = OMLXClient()
    os.chmod(engine.key_file, 0o644)
    try:
        with pytest.raises(ModelLoadError, match="0600"):
            await client.health()
        os.chmod(engine.key_file, 0o600)
        os.unlink(engine.key_file)
        with pytest.raises(ModelLoadError, match="key file"):
            await client.health()
    finally:
        await client.aclose()
    assert engine.requests == []


async def test_the_linux_transport_is_pinned_to_the_launchers_origin(engine):
    from service.inference.attributed_transport import CredentialTransport
    from service.inference.omlx_client import ModelLoadError
    import httpx
    other = FakeLlamaServer()
    try:
        transport = CredentialTransport(f"http://127.0.0.1:{other.port}", ENGINE_KEY, managed=True)
        assert transport.backend is None and transport.linux_engine is hostplatform
        assert transport.linux_backend.port == other.port
        async with httpx.AsyncClient(transport=transport, base_url=f"http://127.0.0.1:{other.port}") as c:
            with pytest.raises(ModelLoadError, match="HARBOR_ENGINE_URL"):
                await c.get("/health")
    finally:
        other.close()
    assert other.requests == [] and engine.requests == []


def _engine_transport(engine):
    from service.inference.attributed_transport import CredentialTransport
    import httpx
    origin = f"http://127.0.0.1:{engine.port}"
    return httpx.AsyncClient(transport=CredentialTransport(origin, ENGINE_KEY, managed=True),
                             base_url=origin)


async def test_another_users_listener_on_the_engine_port_gets_nothing(engine):
    """The engine died and another user's program took its port: it answers every
    request, so only the kernel's word on who owns the socket can stop the send."""
    from service.inference.omlx_client import ModelLoadError, OMLXClient
    engine.listed(uid=os.geteuid() + 1000)
    client = OMLXClient()
    try:
        with pytest.raises(ModelLoadError, match="another user's program") as caught:
            await client.health()
        assert caught.value.reason == "linux_engine_unverified"
        with pytest.raises(ModelLoadError, match="another user's program"):
            await client.chat(MODEL, [{"role": "user", "content": "A made-up question"}],
                              max_tokens=16)
    finally:
        await client.aclose()
    assert engine.requests == []


async def test_a_stopped_engine_is_a_failed_connection_and_nothing_is_sent(engine):
    """Nothing of ours listens there any more: the request fails as a refused connection
    does, without a connection being opened (something else may be about to take the port)."""
    import httpx
    engine.listed(port=engine.port + 1)
    async with _engine_transport(engine) as client:
        with pytest.raises(httpx.ConnectError):
            await client.get("/health")
    assert engine.requests == [] and engine.accepted() == 0


async def test_a_listener_that_changes_during_the_connect_gets_nothing(engine, monkeypatch):
    from service.inference.omlx_client import ModelLoadError
    seen = []

    def listeners(port):
        # The first reading comes before any connection; the second once it is open.
        seen.append(engine.accepted(at_least=len(seen)))
        return frozenset({"4242"}) if len(seen) == 1 else frozenset({"9999"})
    monkeypatch.setattr(hostplatform, "engine_listeners", listeners)
    async with _engine_transport(engine) as client:
        with pytest.raises(ModelLoadError, match="changed while Harbor was connecting") as caught:
            await client.get("/health")
    assert caught.value.reason == "linux_engine_unverified"
    assert seen == [0, 1] and engine.requests == []


async def test_a_listener_lost_during_the_connect_gets_nothing(engine, monkeypatch):
    import httpx
    seen = []

    def listeners(port):
        seen.append(engine.accepted(at_least=len(seen)))
        if len(seen) == 2:
            raise hostplatform.EngineGoneError("the engine is not listening any more")
        return frozenset({"4242"})
    monkeypatch.setattr(hostplatform, "engine_listeners", listeners)
    async with _engine_transport(engine) as client:
        with pytest.raises(httpx.ConnectError):
            await client.get("/health")
    assert seen == [0, 1] and engine.requests == []


async def test_every_request_is_checked_before_and_after_its_own_connect(engine, monkeypatch):
    from service.inference.omlx_client import ModelLoadError
    calls = []
    real = hostplatform.engine_listeners

    def listeners(port):
        calls.append(port)
        return real(port)
    monkeypatch.setattr(hostplatform, "engine_listeners", listeners)
    async with _engine_transport(engine) as client:
        for _ in range(3):
            assert (await client.get("/health")).status_code == 200
        assert calls == [engine.port] * 6 and len(engine.requests) == 3
        assert engine.accepted() == 3           # no connection is kept and used again
        # So a change is seen by the very next request on the same client.
        engine.listed(uid=os.geteuid() + 1000)
        with pytest.raises(ModelLoadError, match="another user's program"):
            await client.get("/health")
    assert len(engine.requests) == 3 and engine.accepted() == 3


async def test_the_embedder_and_reranker_clients_get_the_checked_transport(engine, monkeypatch):
    """They build their own HTTP client and ask bundled_transport for its transport: on
    Linux that must be the checked one, or the key and the text would go out unchecked."""
    from service.config.endpoints import Target, endpoint
    from service.inference.attributed_transport import CredentialTransport, bundled_transport
    from service.search import embedder
    origin = f"http://127.0.0.1:{engine.port}"
    checked = bundled_transport(origin, ENGINE_KEY)
    assert isinstance(checked, CredentialTransport) and checked.linux_backend.port == engine.port
    await checked.aclose()
    assert bundled_transport(f"http://127.0.0.1:{engine.port + 1}", ENGINE_KEY) is None
    assert bundled_transport("https://example.invalid", ENGINE_KEY) is None
    # Another name for this computer on the engine's port is checked too, and then refused.
    other = bundled_transport(f"http://localhost:{engine.port}", ENGINE_KEY)
    assert isinstance(other, CredentialTransport)
    await other.aclose()

    target = Target("embedding", endpoint(), "made-up-embedder")
    engine.listed(uid=os.geteuid() + 1000)
    # The refusal is the failure the embedder already falls back on, with the reason kept.
    with pytest.raises(embedder.EmbedUnavailable, match="another user's program"):
        await embedder._embed_batches(["An invented sentence."], timeout=5, target=target)
    assert engine.requests == [] and engine.accepted() == 0
    # With the engine's own listener the request does go out, with the launcher's key.
    engine.listed()
    with pytest.raises(embedder.EmbedUnavailable, match="404"):     # the fake has no such route
        await embedder._embed_batches(["An invented sentence."], timeout=5, target=target)
    assert [(r["method"], r["path"]) for r in engine.requests] == [("POST", "/v1/embeddings")]
    assert engine.requests[0]["headers"].get("authorization") == f"Bearer {ENGINE_KEY}"

    # A Mac is as before: only the bundled engine's port gets a checked transport.
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    monkeypatch.setattr(hostplatform, "IS_MACOS", True)
    assert bundled_transport(origin, ENGINE_KEY) is None


async def test_an_unreadable_socket_table_refuses_the_engine(engine, monkeypatch, tmp_path):
    from service.inference.omlx_client import ModelLoadError
    monkeypatch.setattr(hostplatform, "PROC", tmp_path / "no-proc-here")
    async with _engine_transport(engine) as client:
        with pytest.raises(ModelLoadError, match="who holds the engine's port is unknown"):
            await client.get("/health")
    assert engine.requests == []


@pytest.mark.skipif(not os.path.exists("/proc/net/tcp"),
                    reason="Linux only: reads the kernel's real socket table")
def test_the_real_socket_table_names_a_real_listener():
    """The made-up tables above follow the kernel's format; this reads the real one."""
    reason = _loopback_refusal()
    if reason:
        pytest.skip(reason)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        with pytest.raises(hostplatform.EngineGoneError):       # bound, not yet listening
            hostplatform.engine_listeners(port, hostplatform.PROC)
        listener.listen(1)
        assert hostplatform.engine_listeners(port, hostplatform.PROC) == frozenset(
            {str(os.fstat(listener.fileno()).st_ino)})
    with pytest.raises(hostplatform.EngineGoneError):
        hostplatform.engine_listeners(port, hostplatform.PROC)


async def test_the_launchers_key_replaces_any_caller_key(engine):
    from service.inference.omlx_client import OMLXClient
    client = OMLXClient(base_url=f"http://127.0.0.1:{engine.port}", api_key="caller-held-key")
    try:
        await client.models()
    finally:
        await client.aclose()
    _assert_only_llama_routes(engine)


async def test_ensure_omlx_only_checks_health_on_linux(engine, monkeypatch):
    from service import main
    from service.inference.omlx_client import ModelLoadError, OMLXClient

    async def no_cli(*args, **kwargs):
        raise AssertionError("the oMLX CLI must never run on Linux")
    monkeypatch.setattr(main, "_omlx_cli", no_cli)
    monkeypatch.setattr(main, "_omlx_cli_wait", no_cli)
    client = OMLXClient()
    monkeypatch.setattr(main, "client", client, raising=False)
    try:
        await main.ensure_omlx()
        assert await main.health() == {"status": "ok"}
        engine.healthy = False
        with pytest.raises(ModelLoadError, match="still starting"):
            await main.ensure_omlx()
        engine.close()                                    # nothing listening any more
        with pytest.raises(ModelLoadError, match="llama.cpp"):
            await main.ensure_omlx()
    finally:
        await client.aclose()
    _assert_only_llama_routes(engine)


async def test_the_after_turn_fold_runs_on_the_fast_role(engine):
    from service.config.endpoints import role_target
    from service.inference.omlx_client import OMLXClient
    from service.memory.context import require_resident
    target = role_target("fast")
    assert target.model == MODEL and target.endpoint.managed
    client = OMLXClient()
    try:
        await require_resident(client, target.model)
        await client.chat(target.model, [{"role": "user", "content": "fold"}], max_tokens=32)
    finally:
        await client.aclose()
    _assert_only_llama_routes(engine)


def test_lifespan_refuses_without_launcher_settings(monkeypatch):
    import asyncio
    from service import main
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setattr(hostplatform, "IS_MACOS", False)
    monkeypatch.delenv("HARBOR_ENGINE_URL", raising=False)

    async def start():
        async with main.lifespan(None):
            pass
    with pytest.raises(SystemExit, match="HARBOR_ENGINE_URL"):
        asyncio.run(start())


def test_macos_flags_keep_the_checked_backend(monkeypatch):
    from service.inference.attributed_transport import CheckedBackend, CredentialTransport
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    monkeypatch.setattr(hostplatform, "IS_MACOS", True)
    transport = CredentialTransport("http://127.0.0.1:8000", "", managed=True)
    assert isinstance(transport.backend, CheckedBackend) and transport.linux_engine is None
    assert CredentialTransport("https://example.invalid", "k", managed=False).linux_engine is None


def _sse(text):
    return [json.loads(line[5:]) for line in text.splitlines() if line.startswith("data:")]


async def test_agent_and_chat_routes_end_to_end(engine, monkeypatch, tmp_path):
    """POST /agent (the model-led Ask path), POST /chat and GET /health, through the
    real routes, readiness and transport, against the fake engine."""
    import httpx
    from service import main
    from service.inference.omlx_client import OMLXClient
    from service.memory import context
    from service.memory.store import SessionStore
    store = SessionStore(tmp_path / "sessions.db")
    monkeypatch.setattr(main, "store", store)
    monkeypatch.setattr(context, "store", store)
    client = OMLXClient()
    monkeypatch.setattr(main, "client", client, raising=False)
    assert main._managed_local_agent(client)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),
                                     base_url="http://127.0.0.1:8765") as http:
            response = await http.post("/agent", json={
                "prompt": "Why is the sky blue? Answer in one sentence.", "debug": False})
            events = _sse(response.text)
            chat = await http.post("/chat", json={"prompt": "hi", "max_tokens": 32})
            health = await http.get("/health")
    finally:
        await client.aclose()
    kinds = [e["type"] for e in events]
    assert "error" not in kinds, events
    assert kinds[-1] == "done"
    answer = "".join(e.get("text", "") for e in events if e["type"] in ("delta", "text"))
    assert answer.strip() == engine.answer
    assert chat.status_code == 200 and chat.json()["content"] == engine.answer
    assert health.status_code == 200 and health.json() == {"status": "ok"}
    _assert_only_llama_routes(engine)
