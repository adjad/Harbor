"""Lab only: save what the Linux service sends to its engine for invented questions.

Run with LAB_CAPTURE_OUT=<dir> and a throwaway HARBOR_HOME. Never merged.
"""
import json
import os
from pathlib import Path

import pytest

from service import hostplatform
from tests import test_llama_server_engine as fake
from tests.test_llama_server_engine import engine  # noqa: F401 - the fixture

pytestmark = pytest.mark.skipif(not os.environ.get("LAB_CAPTURE_OUT"), reason="lab capture only")

# id, question, the tool a good answer needs ("" = none), and a call the fake engine
# makes so the step after the tool result is captured too (local tools only).
CASES = [
    ("calc_named", "Use the calculate tool to work out 48271 * 9173, then tell me the result.", "calculate", {"expression": "48271 * 9173"}),
    ("calc_hint", "Use the calculator to work out 48271 * 9173.", "calculate", {"expression": "48271 * 9173"}),
    ("calc_plain", "What is 48271 times 9173?", "calculate", {"expression": "48271 * 9173"}),
    ("calc_word", "I bought 37 boxes at 18.45 each and got 12% off the total. What did I pay?", "calculate", None),
    ("unit", "How many kilometres is 847.3 miles?", "", None),
    ("timezone", "If it is 3:40 pm in Tokyo, what time is it in Denver?", "", None),
    ("weather", "What's the weather in Lisbon right now?", "", None),
    ("web", "Search the web for the latest Blender release.", "", None),
    ("file", "Read ~/Documents/zebra-list.txt and tell me what is in it.", "", None),
    ("remember", "Remember that my locker number is 4417.", "", None),
    ("none_sky", "Why is the sky blue? Answer in one sentence.", "", None),
    ("none_capital", "What is the capital of France? Answer in one word.", "", None),
    ("none_haiku", "Write a haiku about autumn rain.", "", None),
]


@pytest.mark.parametrize("case", CASES, ids=[c[0] for c in CASES])
async def test_capture(engine, monkeypatch, tmp_path, case):  # noqa: F811
    import httpx
    from service import main
    from service.inference.omlx_client import OMLXClient
    from service.memory import context
    from service.memory.store import SessionStore
    name, question, _, call = case
    hostplatform.hide_mac_only_tools()
    store = SessionStore(tmp_path / "sessions.db")
    monkeypatch.setattr(main, "store", store)
    monkeypatch.setattr(context, "store", store)
    made = []
    if call is not None:
        handler = engine.server.RequestHandlerClass
        plain = handler.do_POST

        def do_POST(self):
            if made or self.path != "/v1/chat/completions":
                return plain(self)
            record = self._record()
            made.append(1)
            assert record["body"].get("stream")
            chunks = [
                {"choices": [{"index": 0, "delta": {"reasoning_content": "I should use the calculator."}}]},
                {"choices": [{"index": 0, "delta": {"tool_calls": [{"index": 0, "id": "call_1", "type": "function",
                    "function": {"name": "calculate", "arguments": json.dumps(call)}}]}}]},
                {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]}]
            payload = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
            self._send(200, payload.encode(), "text/event-stream")
        monkeypatch.setattr(handler, "do_POST", do_POST)
    # The prompt names the computer's account holder: a made-up one, never the real one.
    import pwd
    real = pwd.getpwuid(os.getuid()).pw_gecos.split(",")[0].strip()
    client = OMLXClient()
    monkeypatch.setattr(main, "client", client, raising=False)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),
                                     base_url="http://127.0.0.1:8765") as http:
            response = await http.post("/agent", json={"prompt": question, "debug": False})
    finally:
        await client.aclose()
    chats = [r["body"] for r in engine.requests if r["path"] == "/v1/chat/completions"]
    text = json.dumps(chats, ensure_ascii=False)
    chats = json.loads(text.replace(real, "Sam Example") if real else text)
    out = Path(os.environ["LAB_CAPTURE_OUT"])
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{name}.json").write_text(json.dumps(
        {"case": name, "question": question, "requests": chats}, indent=1, ensure_ascii=False))
    print(name, len(chats), [len(c.get("tools") or []) for c in chats],
          [len(json.dumps(c)) for c in chats], fake._sse(response.text)[-1]["type"])
