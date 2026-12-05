"""Settings › Models › Advanced: saving, validation and folder listing. Invented data only;
no engine is started and no port is used."""
import asyncio
import json
import stat
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from service import advanced_settings as A
from service import advanced_settings_api as api
from service import hostplatform
from service.engine import manager as engine_manager
from service.inference import power_tier as P
from service.inference import omlx_client
from service.inference import providers


@pytest.fixture(autouse=True)
def private_state(monkeypatch, tmp_path):
    monkeypatch.setattr(A, "SETTINGS_PATH", tmp_path / "advanced" / "settings.json")
    monkeypatch.setattr(P, "SETTINGS_PATH", tmp_path / "power" / "settings.json")
    for name in P._ENV.values():
        monkeypatch.delenv(name, raising=False)
    own = tmp_path / "engine" / "models"
    own.mkdir(parents=True)
    monkeypatch.setattr(A, "own_folder", lambda: own)
    monkeypatch.setattr(api, "_bundled", lambda: True)
    monkeypatch.setattr(P, "capping_engine", lambda: True)
    return own


def _model(folder: Path, name: str, *, complete: bool = True) -> Path:
    path = folder / name
    path.mkdir(parents=True)
    (path / "config.json").write_text("{}")
    if complete:
        (path / "model.safetensors").write_bytes(b"x")
    return path


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(api.router)
    return TestClient(app)


def _post(client, body):
    return client.post("/settings/advanced", json=body)


# --- sampling ---------------------------------------------------------------------

def test_sampling_saves_and_survives_a_reread(tmp_path):
    A.save({"sampling": {"temperature": 0.7, "top_p": 0.9, "top_k": 40}})
    assert A.sampling() == {"temperature": 0.7, "top_p": 0.9, "top_k": 40}
    mode = stat.S_IMODE(A.SETTINGS_PATH.stat().st_mode)
    assert mode == 0o600
    # A partial change keeps the rest; None goes back to the model's own value.
    A.save({"sampling": {"top_k": None}})
    assert A.sampling() == {"temperature": 0.7, "top_p": 0.9, "top_k": None}
    assert json.loads(A.SETTINGS_PATH.read_text())["sampling"] == {"temperature": 0.7, "top_p": 0.9}


@pytest.mark.parametrize("body, message", [
    ({"temperature": 2.5}, "Temperature must be a number from 0 to 2."),
    ({"temperature": -0.1}, "Temperature must be a number from 0 to 2."),
    ({"temperature": "hot"}, "Temperature must be a number from 0 to 2."),
    ({"temperature": True}, "Temperature must be a number from 0 to 2."),
    ({"top_p": 0}, "Top-p must be more than 0 and at most 1."),
    ({"top_p": 1.2}, "Top-p must be more than 0 and at most 1."),
    ({"top_k": -1}, "Top-k must be a whole number from 0 to 1000 (0 means no limit)."),
    ({"top_k": 2.5}, "Top-k must be a whole number from 0 to 1000 (0 means no limit)."),
    ({"top_k": 5000}, "Top-k must be a whole number from 0 to 1000 (0 means no limit)."),
    ({"min_p": 0.1}, "Unknown sampling setting: min_p."),
])
def test_out_of_range_sampling_is_refused_and_nothing_is_saved(body, message):
    A.save({"sampling": {"temperature": 0.5}})
    with pytest.raises(ValueError) as error:
        A.save({"sampling": {"top_p": 0.8, **body}})
    assert str(error.value) == message
    assert A.sampling() == {"temperature": 0.5, "top_p": None, "top_k": None}


def test_a_hand_edited_bad_value_reads_as_the_model_default():
    A.SETTINGS_PATH.parent.mkdir(parents=True)
    A.SETTINGS_PATH.write_text(json.dumps({"sampling": {"temperature": 9, "top_k": 20}}))
    assert A.sampling() == {"temperature": None, "top_p": None, "top_k": 20}
    assert A.sampling_fields() == {"top_k": 20}


def test_sampling_goes_to_the_local_engine_only_and_never_over_a_calls_own_value():
    A.save({"sampling": {"temperature": 0.6, "top_p": 0.9, "top_k": 32}})
    local, cloud = SimpleNamespace(managed=True), SimpleNamespace(managed=False)
    assert omlx_client._sampling_fields(local) == {"top_p": 0.9, "top_k": 32}
    assert omlx_client._sampling_fields(cloud) == {}
    assert omlx_client._default_temperature(local, None) == 0.6
    assert omlx_client._default_temperature(local, 0.0) == 0.0     # a classifier keeps its 0
    assert omlx_client._default_temperature(cloud, None) is None
    # The payload: the caller's extra fields still win over the person's top-p.
    payload = omlx_client.OMLXClient._payload(
        "Invented-Model", [{"role": "user", "content": "hi"}], None, None,
        omlx_client._default_temperature(local, None), 64, False,
        **{**omlx_client._sampling_fields(local), "top_p": 0.5})
    assert payload["temperature"] == 0.6 and payload["top_p"] == 0.5 and payload["top_k"] == 32


def test_unset_sampling_sends_nothing():
    local = SimpleNamespace(managed=True)
    assert omlx_client._sampling_fields(local) == {}
    assert omlx_client._default_temperature(local, None) is None


# --- the whole request body each engine gets ----------------------------------------

_HI = [{"role": "user", "content": "hi"}]
_GEMMA_LINUX = hostplatform.LINUX_GENERAL_MODEL
_BASE = [("model", "Invented-Model"), ("messages", _HI), ("max_tokens", 64)]

# Each kind of client: (provider, managed, endpoint name). The Mac's engine, two cloud
# providers and a person's own local provider; the Linux build's llama-server is last.
_MAC = ("omlx", True, "local")
_ELSEWHERE = [("openrouter", False, "remote"), ("gemini", False, "remote"),
              ("openai-compatible", False, "local_provider")]
_LINUX = ("llama-server", True, "local")


def _sent_bodies(kind, model="Invented-Model", **call):
    """The exact request bodies a client of `kind` sends for one plain call and one
    streamed call, recorded in process (no engine, no port)."""
    provider_name, managed, endpoint_name = kind
    sent = []

    def reply(request):
        sent.append(request.content)
        if json.loads(request.content).get("stream"):
            chunks = [{"choices": [{"index": 0, "delta": {"content": "ok"}}]},
                      {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}]
            text = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
            return httpx.Response(200, content=text.encode(),
                                  headers={"content-type": "text/event-stream"})
        return httpx.Response(200, json={"choices": [{"index": 0, "finish_reason": "stop",
                                                      "message": {"role": "assistant", "content": "ok"}}]})

    client = omlx_client.OMLXClient.__new__(omlx_client.OMLXClient)
    client.provider = providers.provider(provider_name)
    client.managed, client.endpoint_name, client.target = managed, endpoint_name, None
    client.api_prefix, client.wire = client.provider.api_prefix, provider_name
    client.base_url = "http://127.0.0.1:9" if managed else "https://provider.invalid"
    client._client = httpx.AsyncClient(base_url=client.base_url, transport=httpx.MockTransport(reply))

    async def run():
        try:
            await client._chat(model, _HI, max_tokens=64, **call)
            [event async for event in client._stream_events(model, _HI, max_tokens=64, **call)]
        finally:
            await client._client.aclose()
    asyncio.run(run())
    assert len(sent) == 2
    return [json.loads(body) for body in sent]


def _as_before(kind):
    """What a client of `kind` sends when sampling adds nothing: the base fields, and for
    OpenRouter its standing provider routing, which every OpenRouter request carries."""
    from service.inference.remote_policy import OPENROUTER_PROVIDER_ROUTING
    extra = [("provider", dict(OPENROUTER_PROVIDER_ROUTING))] if kind[0] == "openrouter" else []
    return [[*_BASE, ("stream", False), *extra], [*_BASE, ("stream", True), *extra]]


def _items(body):
    """A body as its ordered items: equal items mean the same bytes on the wire."""
    return list(body.items())


@pytest.mark.parametrize("kind", [_MAC, *_ELSEWHERE])
def test_unset_sampling_leaves_every_other_engines_body_as_it_was(kind):
    bodies = _sent_bodies(kind)
    assert [_items(b) for b in bodies] == _as_before(kind)
    # Gemma on any of them gets nothing added either: only the Linux engine needs it.
    bodies = _sent_bodies(kind, model=_GEMMA_LINUX)
    assert all(not {"temperature", "top_p", "top_k"} & set(b) for b in bodies)


def test_a_persons_sampling_reaches_the_macs_engine_only_as_before():
    A.save({"sampling": {"temperature": 0.6, "top_p": 0.9, "top_k": 32}})
    bodies = _sent_bodies(_MAC)
    assert [_items(b) for b in bodies] == [
        [*_BASE, ("stream", stream), ("temperature", 0.6), ("top_p", 0.9), ("top_k", 32)]
        for stream in (False, True)]
    for kind in _ELSEWHERE:
        bodies = _sent_bodies(kind)
        assert [_items(b) for b in bodies] == _as_before(kind)


def test_the_linux_engine_gets_gemmas_sampling_not_llama_servers_defaults():
    # llama-server has no per-model settings Harbor can seed, so without these it would
    # sample at its own defaults (top-k 40) instead of the profile the Mac's engine uses.
    from service.setup.catalog import GEMMA_E2B_MTP
    profile = GEMMA_E2B_MTP.engine_profile
    bodies = _sent_bodies(_LINUX, model=_GEMMA_LINUX)
    assert [_items(b) for b in bodies] == [
        [("model", _GEMMA_LINUX), ("messages", _HI), ("max_tokens", 64), ("stream", stream),
         ("temperature", 0.8), ("top_p", 0.95), ("top_k", 64)]
        for stream in (False, True)]
    assert (profile["temperature"], profile["top_p"], profile["top_k"]) == (0.8, 0.95, 64)


def test_on_the_linux_engine_a_calls_own_value_and_then_the_persons_still_win():
    bodies = _sent_bodies(_LINUX, model=_GEMMA_LINUX, temperature=0.0, top_p=0.5)
    assert all((b["temperature"], b["top_p"], b["top_k"]) == (0.0, 0.5, 64) for b in bodies)
    A.save({"sampling": {"temperature": 0.6, "top_k": 32}})
    bodies = _sent_bodies(_LINUX, model=_GEMMA_LINUX)
    assert all((b["temperature"], b["top_p"], b["top_k"]) == (0.6, 0.95, 32) for b in bodies)
    bodies = _sent_bodies(_LINUX, model=_GEMMA_LINUX, temperature=0.2)
    assert all((b["temperature"], b["top_p"], b["top_k"]) == (0.2, 0.95, 32) for b in bodies)


def test_a_temperature_set_for_the_linux_engine_at_launch_is_not_overridden(monkeypatch):
    # HARBOR_ENGINE_TEMPERATURE starts llama-server with that temperature for requests
    # that name none (the package's smoke test uses 0). Gemma's catalog temperature must
    # not be sent over it; its top-p and top-k still are, and the person's own setting
    # and a call's own value still win.
    monkeypatch.setenv("HARBOR_ENGINE_TEMPERATURE", "  ")      # blank is unset
    assert all(b["temperature"] == 0.8 for b in _sent_bodies(_LINUX, model=_GEMMA_LINUX))
    monkeypatch.setenv("HARBOR_ENGINE_TEMPERATURE", "0")
    bodies = _sent_bodies(_LINUX, model=_GEMMA_LINUX)
    assert [_items(b) for b in bodies] == [
        [("model", _GEMMA_LINUX), ("messages", _HI), ("max_tokens", 64), ("stream", stream),
         ("top_p", 0.95), ("top_k", 64)]
        for stream in (False, True)]
    bodies = _sent_bodies(_LINUX, model=_GEMMA_LINUX, temperature=0.3)
    assert all(b["temperature"] == 0.3 for b in bodies)
    A.save({"sampling": {"temperature": 0.6}})
    bodies = _sent_bodies(_LINUX, model=_GEMMA_LINUX)
    assert all(b["temperature"] == 0.6 for b in bodies)


def test_another_model_on_the_linux_engine_gets_no_gemma_profile():
    # A model set by hand with HARBOR_ENGINE_MODEL: Harbor knows no profile for it, so
    # only the person's own settings are sent and llama-server's defaults do the rest.
    bodies = _sent_bodies(_LINUX)
    assert [_items(b) for b in bodies] == [[*_BASE, ("stream", False)], [*_BASE, ("stream", True)]]
    A.save({"sampling": {"top_k": 32}})
    bodies = _sent_bodies(_LINUX)
    assert all(b["top_k"] == 32 and "temperature" not in b and "top_p" not in b for b in bodies)


# --- GPU power caps (the existing Save power caps) ----------------------------------

def test_gpu_caps_save_beside_the_switch_and_keep_it():
    P.set_save_when_away(False)
    P.set_cap_watts({P.BATTERY: 20, P.LOW: 0})
    assert P.save_when_away() is False
    assert P.watts(P.BATTERY) == 20 and P.watts(P.LOW) is None
    assert P.cap_watts_state() == {P.LOW: 0, P.BATTERY: 20}
    # Turning the switch back on keeps the watts.
    P.set_save_when_away(True)
    assert P.saved_watts() == {P.LOW: 0, P.BATTERY: 20}
    P.set_cap_watts({P.BATTERY: None})
    assert P.watts(P.BATTERY) == 15


def test_the_environment_override_still_wins(monkeypatch):
    P.set_cap_watts({P.LOW: 6})
    monkeypatch.setenv(P._ENV[P.LOW], "12")
    assert P.watts(P.LOW) == 12


@pytest.mark.parametrize("value", [1, 1001, -5, 7.5, "10", True])
def test_out_of_range_gpu_caps_are_refused(value):
    with pytest.raises(ValueError) as error:
        P.set_cap_watts({P.BATTERY: value})
    assert "GPU limit must" in str(error.value)
    assert P.saved_watts() == {}


# --- model folders ----------------------------------------------------------------

def test_folder_listing_covers_every_configured_folder(tmp_path, private_state):
    own = private_state
    _model(own, "Invented-Own-4B")
    first, second = tmp_path / "Disk A", tmp_path / "Disk B"
    _model(first, "Invented-Alpha-7B")
    _model(first / "invented-org", "Invented-Beta-3B")         # oMLX's two-level layout
    _model(first, "Invented-Partial", complete=False)           # an interrupted download
    _model(second, "Invented-Gamma-1B")
    A.save({"model_folders": [str(first), str(second)]})
    rows = A.folder_listing()
    assert [r["path"] for r in rows] == [str(own), str(first), str(second)]
    assert rows[0]["own"] and rows[0]["models"] == ["Invented-Own-4B"]
    assert rows[1]["models"] == ["Invented-Alpha-7B", "Invented-Beta-3B"]
    assert rows[2]["models"] == ["Invented-Gamma-1B"]
    assert A.engine_folders() == [first, second]


def test_a_missing_folder_is_shown_but_not_given_to_the_engine(tmp_path):
    gone = tmp_path / "Unplugged"
    gone.mkdir()
    A.save({"model_folders": [str(gone)]})
    gone.rmdir()
    rows = A.folder_listing()
    assert rows[1] == {"path": str(gone), "own": False, "available": False, "models": []}
    assert A.engine_folders() == []


def test_no_choice_means_the_usual_folders(monkeypatch, tmp_path):
    usual = tmp_path / "usual"
    usual.mkdir()
    monkeypatch.setattr(engine_manager, "user_model_dirs", lambda own=None: [usual])
    assert A.custom_folders() is None
    assert A.engine_folders() == [usual]
    A.save({"model_folders": []})
    assert A.engine_folders() == []                 # the person removed them all
    A.save({"model_folders": None})
    assert A.engine_folders() == [usual]


def test_bad_folders_are_refused(tmp_path, private_state):
    real = tmp_path / "Models"
    real.mkdir()
    link = tmp_path / "Shortcut"
    link.symlink_to(real)
    cases = [
        (["relative/models"], "Use the full path of the model folder."),
        ([str(tmp_path / "nowhere")], "isn't a folder on this Mac."),
        ([str(link)], "is a shortcut."),
        ([str(real), str(real)], "is listed twice."),
        ([str(private_state)], "Harbor's own model folder"),
        (["/"], "not the whole disk or home folder."),
        ([str(real)] * 9, "at most 8 model folders"),
        ("not a list", "must be a list of paths."),
    ]
    for value, message in cases:
        with pytest.raises(ValueError) as error:
            A.save({"model_folders": value})
        assert message in str(error.value), (value, str(error.value))
    assert A.custom_folders() is None


def test_the_engine_drops_a_folder_harbor_listed_and_keeps_admin_ui_ones(tmp_path):
    layout = engine_manager.EngineLayout(tmp_path / "code", tmp_path / "data")
    first, second, admin = (tmp_path / n for n in ("first", "second", "admin-added"))
    for folder in (first, second, admin):
        folder.mkdir()
    m = engine_manager.EngineManager(layout, api_key="k" * 40, extra_model_dirs=[first, second])
    m.prepare()
    doc = json.loads(layout.settings_path.read_text())
    assert doc["model"]["model_dirs"] == [str(layout.models_dir), str(first), str(second)]
    # The person adds one in oMLX's admin UI, then removes `second` in Harbor.
    doc["model"]["model_dirs"].append(str(admin))
    layout.settings_path.write_text(json.dumps(doc))
    m.extra_model_dirs = [first]
    m.prepare()
    dirs = json.loads(layout.settings_path.read_text())["model"]["model_dirs"]
    assert dirs == [str(layout.models_dir), str(first), str(admin)]


# --- the route --------------------------------------------------------------------

def test_route_saves_everything_and_reads_it_back(client, tmp_path):
    folder = tmp_path / "Invented Models"
    _model(folder, "Invented-Delta-2B")
    r = _post(client, {"sampling": {"temperature": 0.4, "top_k": 50},
                       "gpu": {"battery_w": 18, "background_w": 8},
                       "model_folders": [str(folder)]})
    assert r.status_code == 200, r.text
    state = client.get("/settings/advanced").json()
    assert state["sampling"] == {"temperature": 0.4, "top_p": None, "top_k": 50}
    assert state["gpu"]["battery_w"] == 18 and state["gpu"]["background_w"] == 8
    assert state["model_folders"]["custom"] is True
    assert state["model_folders"]["folders"][1]["models"] == ["Invented-Delta-2B"]
    assert state["limits"]["temperature"] == [0.0, 2.0]


def test_route_refuses_with_a_plain_message_and_saves_nothing(client):
    r = _post(client, {"sampling": {"temperature": 0.3}, "gpu": {"battery_w": 5000}})
    assert r.status_code == 400
    assert r.json()["detail"] == "On battery GPU limit must be 0 (no limit) or 2–1000 W."
    assert A.sampling()["temperature"] is None          # the good value wasn't saved either
    r = _post(client, {"gpu": {"battery_w": 12}, "sampling": {"top_p": 3}})
    assert r.status_code == 400 and r.json()["detail"].startswith("Top-p must")
    assert P.saved_watts() == {}
    assert _post(client, {"colour": "blue"}).json()["detail"] == "Unknown setting: colour."


def test_route_refuses_a_browser_page(client):
    r = client.post("/settings/advanced", json={"sampling": {"temperature": 0.3}},
                    headers={"Origin": "https://example.invalid"})
    assert r.status_code == 403
    r = client.post("/settings/advanced", content="{}", headers={"Content-Type": "text/plain"})
    assert r.status_code == 415


def test_restart_is_asked_for_only_when_the_running_engine_lists_other_folders(monkeypatch, tmp_path):
    from service.engine import runtime
    layout = engine_manager.EngineLayout(tmp_path / "code", tmp_path / "data")
    extra = tmp_path / "extra"
    extra.mkdir()
    m = engine_manager.EngineManager(layout, api_key="k" * 40, extra_model_dirs=[])
    m.prepare()
    monkeypatch.setattr(runtime, "_manager", m)
    monkeypatch.setattr(m, "running", lambda: True)
    assert api._restart_required() is False
    A.save({"model_folders": [str(extra)]})
    api._refresh_engine_folders()
    assert m.extra_model_dirs == [extra]
    assert api._restart_required() is True
    m.prepare()                      # the next engine start
    assert api._restart_required() is False


def test_a_value_that_rounds_out_of_range_is_refused():
    with pytest.raises(ValueError):
        A.save({"sampling": {"top_p": 0.0004}})
    assert A.sampling()["top_p"] is None


def test_a_saved_folder_on_an_unplugged_disk_does_not_block_other_changes(tmp_path):
    disk, other, more = tmp_path / "Disk", tmp_path / "Other", tmp_path / "More"
    for folder in (disk, other, more):
        folder.mkdir()
    A.save({"model_folders": [str(disk), str(other)]})
    disk.rmdir()
    A.save({"model_folders": [str(disk), str(other), str(more)]})    # add one
    assert A.custom_folders() == [str(disk), str(other), str(more)]
    A.save({"model_folders": [str(disk), str(more)]})                # remove another
    assert A.custom_folders() == [str(disk), str(more)]
    # A missing folder that was never saved is still refused.
    with pytest.raises(ValueError):
        A.save({"model_folders": [str(disk), str(tmp_path / "Never")]})


def test_the_switch_and_the_watts_never_drop_each_others_change():
    import threading
    def flip():
        for i in range(40):
            P.set_save_when_away(i % 2 == 0)
    def caps():
        for i in range(40):
            P.set_cap_watts({P.BATTERY: 10 + i})
    threads = [threading.Thread(target=flip), threading.Thread(target=caps)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert P.saved_watts()[P.BATTERY] == 49
    assert P.save_when_away() is False
