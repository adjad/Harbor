"""The Linux engine the service owns, against a real child process that stands in for
llama-server (tests/linux_engine_fake.py): starting on demand, falling back, crashes,
unloading, the private socket and the checks on it."""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import signal
import socket
import stat
import sys
import tempfile
import threading
import time
from pathlib import Path

import httpx
import pytest

from service import hostplatform
from service.engine.linux import choose, cuda, devices, layout, memory, process, runtime
from service.engine.linux.memory import Memory
from service.inference import linux_transport
from service.inference.inference_errors import ModelLoadError, ModelNotDownloadedError

FAKE = Path(__file__).with_name("linux_engine_fake.py")
SMALL, LARGE = (model.id for model in layout.lock().models)
CARD = "Vulkan0: AMD Radeon RX 1 (8192 MiB, 8000 MiB free)"
CARD_KEY = "vulkan:AMD Radeon RX 1"


def _refused() -> str | None:
    folder = tempfile.mkdtemp(prefix="hb")
    try:
        with socket.socket(socket.AF_UNIX) as probe:
            probe.bind(f"{folder}/s")
    except OSError:
        return "needs Unix sockets (refused by this sandbox)"
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    return None


pytestmark = pytest.mark.skipif(_refused() is not None, reason=_refused() or "")


class Bench:
    """A made-up computer: what it has, what its engine does, and a runtime on it."""

    def __init__(self, folder: Path, monkeypatch):
        self.folder, self.memory = folder, Memory(16384, 12000)
        self.pressure = memory.NORMAL
        self.here = {SMALL}
        self.now = 1000.0
        self.server = folder / "llama-server"
        self.server.write_text(f"#!{sys.executable}\n" + FAKE.read_text())
        self.server.chmod(0o755)
        for name, path in (("data_dir", folder), ("logs_dir", folder), ("run_dir", folder), ("server", self.server)):
            monkeypatch.setattr(layout, name, lambda path=path: path)
        files = {model.file.name: model.id for model in layout.lock().models}
        monkeypatch.setattr(layout, "installed", lambda asset: files.get(asset.name, asset.name) in self.here)
        monkeypatch.setattr(cuda, "server", lambda: None)
        monkeypatch.setattr(devices, "driver_stamp", lambda: ["driver:1"])
        self.runtime = runtime.Runtime(clock=lambda: self.now, read_memory=lambda: self.memory,
                                       pressure=lambda: self.pressure)
        monkeypatch.setattr(runtime, "_runtime", self.runtime)

    def plan(self, **values) -> None:
        (self.folder / "fake.json").write_text(json.dumps(values))

    def starts(self) -> list[str]:
        try:
            return [json.loads(line)["device"] for line in (self.folder / "starts.jsonl").read_text().splitlines()]
        except OSError:
            return []

    def again(self) -> runtime.Runtime:
        """The same computer after Harbor restarts."""
        self.runtime.close()
        self.runtime = runtime.Runtime(clock=lambda: self.now, read_memory=lambda: self.memory,
                                       pressure=lambda: self.pressure)
        return self.runtime


@pytest.fixture
def bench(monkeypatch):
    folder = Path(tempfile.mkdtemp(prefix="hb"))       # short: a socket path has 107 bytes
    folder.chmod(0o700)
    found = Bench(folder, monkeypatch)
    yield found
    found.runtime.close()
    shutil.rmtree(folder, ignore_errors=True)


def test_the_first_question_starts_the_engine_and_the_next_uses_it(bench):
    with_hold = bench.runtime.lease()
    assert bench.starts() == ["none"]
    assert with_hold.child.alive()
    with_hold.close()
    bench.runtime.lease().close()
    assert bench.starts() == ["none"]


def test_many_questions_at_once_start_one_engine(bench):
    bench.plan(load_s=0.3)
    holds, errors = [], []

    def ask():
        try:
            holds.append(bench.runtime.lease())
        except Exception as error:  # noqa: BLE001
            errors.append(error)
    threads = [threading.Thread(target=ask) for _ in range(6)]
    [thread.start() for thread in threads]
    [thread.join(20) for thread in threads]
    assert not errors and len(holds) == 6 and bench.starts() == ["none"]
    assert len({hold.child.pid for hold in holds}) == 1


def test_the_socket_key_and_record_are_private_and_the_key_is_not_on_the_command_line(bench):
    hold = bench.runtime.lease()
    child = hold.child
    assert stat.S_IMODE(child.key_file.stat().st_mode) == 0o600
    assert stat.S_IMODE(child.record.stat().st_mode) == 0o600
    assert stat.S_IMODE(child.socket.stat().st_mode) & 0o077 == 0
    start = json.loads((bench.folder / "starts.jsonl").read_text())
    assert child.key not in " ".join(start["arguments"])
    assert "--port" not in start["arguments"] and start["arguments"][start["arguments"].index("--host") + 1].endswith(".sock")
    assert not [name for name in start["env"] if name.startswith(("LLAMA", "HARBOR"))]
    hold.close()
    assert bench.runtime.unload()
    assert not child.socket.exists() and not child.key_file.exists() and not child.record.exists()


def test_a_card_that_refuses_hands_over_to_the_processor(bench):
    bench.plan(devices=[CARD], fail_devices=["Vulkan0"])
    hold = bench.runtime.lease()
    assert hold.engine.plan.device.id == "none" and bench.starts()[-1] == "none"
    assert CARD_KEY not in bench.runtime.state.refused()       # out of memory: not the card's fault


def test_a_driver_that_crashes_is_remembered_until_it_changes(bench, monkeypatch):
    bench.plan(devices=[CARD], crash_devices=["Vulkan0"])
    assert bench.runtime.lease().engine.plan.device.id == "none"
    assert bench.runtime.state.refused() == {CARD_KEY}
    tried = len(bench.starts())
    again = bench.again()
    again.lease().close()
    assert bench.starts()[tried:] == ["none"]
    monkeypatch.setattr(devices, "driver_stamp", lambda: ["driver:2"])
    bench.plan(devices=[CARD])
    assert bench.again().lease().engine.plan.device.id == "Vulkan0"


def test_a_card_that_writes_nonsense_never_answers_the_person(bench):
    bench.plan(devices=[CARD], wrong_devices=["Vulkan0"])
    assert bench.runtime.lease().engine.plan.device.id == "none"
    assert bench.runtime.state.refused() == {CARD_KEY}


def test_every_way_failing_says_so(bench):
    bench.plan(fail_devices=["none"])
    with pytest.raises(process.EngineStartError, match="stopped while starting"):
        bench.runtime.lease()
    assert bench.runtime.last_error


def test_nothing_installed_and_nothing_that_fits_are_different_answers(bench):
    bench.here = set()
    with pytest.raises(runtime.NotDownloaded):
        bench.runtime.lease()
    bench.memory = Memory(4096, 3000)
    with pytest.raises(runtime.NothingFits, match="cloud provider"):
        bench.runtime.lease()


def test_a_crash_is_recovered_and_two_crashes_change_the_way_it_runs(bench):
    bench.plan(devices=[CARD])
    for expected in ("Vulkan0", "Vulkan0"):
        hold = bench.runtime.lease()
        assert hold.engine.plan.device.id == expected
        os.kill(hold.child.pid, signal.SIGKILL)
        hold.child.process.wait(5)
        hold.close()
    third = bench.runtime.lease().engine.plan
    assert (third.device.id, third.layers) != ("Vulkan0", "all")


def test_idle_engines_go_and_one_in_use_never_does(bench):
    hold = bench.runtime.lease()
    bench.now += runtime.CHAT_IDLE_S * 2
    bench.pressure = memory.CRITICAL
    bench.runtime.tick()
    assert bench.runtime.engine() is not None
    hold.close()
    bench.pressure = memory.NORMAL
    bench.now += runtime.CHAT_IDLE_WARN_S
    bench.runtime.tick()
    assert bench.runtime.engine() is not None
    bench.pressure = memory.WARN
    bench.runtime.tick()
    assert bench.runtime.engine() is None
    bench.runtime.lease().close()           # and the next question brings it back


def test_measuring_picks_the_fastest_right_device_and_is_kept(bench):
    built_in = "Vulkan0: Intel(R) Iris(R) Xe Graphics (12000 MiB, 11000 MiB free)"
    bench.plan(devices=[built_in], speeds={"none": [100, 10], "Vulkan0": [300, 14]})
    assert bench.runtime.ladder()[0].device.id == "none"        # unmeasured: the safe one
    assert bench.runtime.needs_measuring()
    bench.runtime.measure()
    assert not bench.runtime.needs_measuring()
    assert bench.runtime.engine() is None
    again = bench.again()
    assert again.ladder()[0].device.id == "Vulkan0" and not again.needs_measuring()
    again.lease().close()
    assert again.speed() == choose.Speed(300, 14)


def test_a_question_cuts_a_measurement_short(bench):
    bench.plan(answer_s=30)
    measuring = threading.Thread(target=bench.runtime.measure)
    measuring.start()
    while not bench.starts():
        time.sleep(0.02)
    time.sleep(0.5)                          # it is reading the page by now
    began = time.monotonic()
    bench.runtime.lease().close()
    assert time.monotonic() - began < 10
    measuring.join(10)
    assert not measuring.is_alive() and bench.runtime.state.results == {}


def test_choosing_a_device_moves_the_engine_once_it_is_quiet(bench):
    bench.plan(devices=[CARD])
    hold = bench.runtime.lease()
    bench.runtime.choose(device="cpu:CPU")
    assert bench.runtime.engine() is hold.engine                # still answering
    hold.close()
    assert bench.runtime.settle()
    assert bench.runtime.lease().engine.plan.device.id == "none"
    with pytest.raises(ValueError):
        bench.runtime.choose(device="vulkan:No such card")
    with pytest.raises(ValueError):
        bench.runtime.choose(model="../elsewhere")


def test_a_picture_restarts_the_engine_with_its_picture_reader(bench):
    bench.memory = Memory(8000, 6000)
    projector = layout.lock().models[0].projector.name
    bench.here.add(projector)
    assert not bench.runtime.lease().close()
    assert not bench.runtime.engine().plan.projector
    hold = bench.runtime.lease(vision=True)
    assert hold.engine.plan.projector and len(bench.starts()) == 2
    bench.runtime.lease().close()
    assert len(bench.starts()) == 2


def test_closing_stops_everything_and_nothing_starts_after(bench):
    bench.here.add(layout.lock().embedding.file.name)
    chat, search = bench.runtime.lease(), bench.runtime.lease(runtime.EMBED)
    bench.runtime.close()
    assert not chat.child.alive() and not search.child.alive()
    with pytest.raises(runtime.Stopping):
        bench.runtime.lease()


def test_an_orphan_is_ended_only_when_it_is_the_very_process(bench, tmp_path):
    record = bench.folder / "chat.pid"
    proc = tmp_path / "proc"
    pid = os.getpid()
    (proc / str(pid)).mkdir(parents=True)
    fields = " ".join(["S"] + ["0"] * 18 + ["777"] + ["0"] * 5)
    (proc / str(pid) / "stat").write_text(f"{pid} (a name) (x) {fields}")
    (proc / str(pid) / "exe").symlink_to("/somewhere/else")
    assert process.start_time(pid, proc) == "777"
    for started in ("776", "777"):           # another start, then another program: never signalled
        record.write_text(json.dumps({"pid": pid, "started": started, "server": str(bench.server)}))
        assert process.reap_orphan(record, proc) is False
        assert not record.exists()


# -- requests ------------------------------------------------------------------------------------

@pytest.fixture
def owned(bench, monkeypatch):
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setenv("HARBOR_ENGINE_OWNER", "service")
    if not sys.platform.startswith("linux"):
        # macOS has no SO_PEERCRED: answer what Linux would for our own child.
        monkeypatch.setattr(linux_transport, "peer", lambda sock: (bench.runtime.engine().child.pid, os.getuid())
                            if bench.runtime.engine() else (0, 0))
    return bench


async def _ask(client):
    return await client.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "hello"}]})


async def test_the_client_starts_the_engine_on_its_first_question(owned):
    from service.inference.omlx_client import OMLXClient
    client = OMLXClient()
    try:
        assert (await client.health())["status"] == "ok" and await client.models() == [SMALL]
        assert (await client.status())["models"][0]["loaded"] is False
        assert owned.starts() == []                         # looking starts nothing
        said = []

        async def emit(event):
            said.append(event)
        await client.ensure_only(SMALL, emit=emit)
        assert (await client.status())["models"][0]["loaded"] is True
        response = await _ask(client._client)
        assert response.json()["choices"][0]["message"]["content"] == "The Marigold is blue."
        assert owned.runtime.engine().uses == 0
        await client.unload(SMALL)
        assert owned.runtime.engine() is None
    finally:
        await client.aclose()


async def test_opening_harbor_starts_the_engine_early(owned):
    from service import memory_saver
    from service.inference.omlx_client import OMLXClient
    client = OMLXClient()
    try:
        assert await client.loaded_models() == []
        assert await memory_saver.prewarm(client) == "loading"
        await memory_saver.settle_prewarm()
        assert len(await client.loaded_models()) == 1
    finally:
        await client.aclose()


async def test_a_hold_lasts_as_long_as_the_answer(owned):
    owned.plan(between_s=0.3)
    async with httpx.AsyncClient(transport=linux_transport.OwnedEngineTransport(runtime.CHAT_URL),
                                 base_url=runtime.CHAT_URL, timeout=20) as client:
        async with client.stream("POST", "/v1/chat/completions",
                                 json={"stream": True, "messages": []}) as response:
            async for _line in response.aiter_lines():
                assert owned.runtime.engine().uses == 1 and not owned.runtime.unload()
                break
        assert owned.runtime.engine().uses == 0


async def test_another_program_on_the_socket_gets_nothing(owned, monkeypatch):
    monkeypatch.setattr(linux_transport, "peer", lambda sock: (os.getpid(), os.getuid()))
    async with httpx.AsyncClient(transport=linux_transport.OwnedEngineTransport(runtime.CHAT_URL),
                                 base_url=runtime.CHAT_URL, timeout=20) as client:
        with pytest.raises(ModelLoadError, match="refused"):
            await _ask(client)
    assert owned.runtime.engine().uses == 0


async def test_a_caller_that_gives_up_leaves_no_hold_behind(owned):
    owned.plan(load_s=0.6)
    waiting = asyncio.ensure_future(runtime.lease())
    await asyncio.sleep(0.2)
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting
    for _ in range(100):
        engine = owned.runtime.engine()
        if engine is not None and engine.uses == 0:
            break
        await asyncio.sleep(0.05)
    assert owned.runtime.engine().uses == 0


async def test_a_missing_model_points_at_setup(owned):
    owned.here = set()
    with pytest.raises(ModelNotDownloadedError):
        await runtime.ensure_chat()


async def test_search_uses_its_own_engine_and_is_quiet_when_it_cannot(owned, monkeypatch):
    from service.config.endpoints import role_target
    from service.inference.attributed_transport import bundled_transport
    from service.search import embedder
    target = role_target("embedding")
    assert target.model == layout.lock().embedding.id and target.endpoint.base_url == runtime.EMBED_URL
    with pytest.raises(embedder.EmbedUnavailable):
        await embedder._embed(["one"], timeout=10)
    owned.here.add(layout.lock().embedding.file.name)
    if not sys.platform.startswith("linux"):
        monkeypatch.setattr(linux_transport, "peer",
                            lambda sock: (owned.runtime.engine(runtime.EMBED).child.pid, os.getuid()))
    assert len(await embedder._embed(["one", "two"], timeout=10)) == 2
    assert owned.runtime.engine() is None                   # the chat model wasn't loaded for it
    assert bundled_transport("http://127.0.0.1:1234", "k") is None


def test_roles_context_and_speed_follow_the_running_engine(owned, monkeypatch):
    monkeypatch.delenv("HARBOR_PERF_CLASS", raising=False)
    from service.config import model_context_window, no_thinking_capable, role_to_model
    from service.inference import throughput
    assert role_to_model("agent") == role_to_model("fast") == SMALL
    assert model_context_window(SMALL) == 16384
    assert {SMALL, LARGE} <= set(no_thinking_capable())
    assert throughput.perf_class().known is False
    owned.plan(speeds={"none": [100, 10]})
    owned.runtime.measure()
    owned.runtime.lease().close()
    assert (throughput.perf_class().prefill_tps, throughput.perf_class().slow) == (100, True)


def test_nothing_changes_without_the_launchers_word(monkeypatch):
    from service.engine.linux import managed
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.delenv("HARBOR_ENGINE_OWNER", raising=False)
    assert not managed()
    monkeypatch.setenv("HARBOR_ENGINE_OWNER", "service")
    assert managed()
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    assert not managed()


def test_doctor_looks_for_itself_in_a_process_of_its_own(bench, monkeypatch):
    from service import hostplatform
    from service.engine.linux import runtime
    from service.linux.features import engine as area
    bench.plan(devices=[CARD])
    monkeypatch.setattr(runtime, "_runtime", bench.runtime)
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.delenv("HARBOR_ENGINE_OWNER", raising=False)
    area.probe()
    rows = area.doctor()
    assert rows[0][0] == "Local model" and "AMD Radeon RX 1" in rows[0][2]
    assert bench.starts() == []
    monkeypatch.setenv("HARBOR_ENGINE_OWNER", "launcher")
    assert area.doctor() == []


def test_the_measuring_script_reports_every_device_and_nothing_private(bench, monkeypatch, capsys, tmp_path):
    from service.engine.linux import report
    bench.plan(devices=[CARD], speeds={"none": [100, 10], "Vulkan0": [900, 40]})
    bench.here.add(layout.lock().selftest.file.name)
    monkeypatch.setattr(report.memory, "read", lambda: bench.memory)
    monkeypatch.setattr(report, "_tool_calls", lambda child: 7)
    assert report.main(["--no-download", "--json", str(tmp_path / "r.json")]) == 0
    done = json.loads((tmp_path / "r.json").read_text())
    assert [(row["backend"], row["ok"], row["write_per_s"]) for row in done["results"]] == [
        ("vulkan", True, 40), ("cpu", True, 10)]
    assert done["choice"]["device"] == "AMD Radeon RX 1"
    said = capsys.readouterr().out + json.dumps(done)
    assert str(bench.folder) not in said and socket.gethostname() not in said
    assert bench.runtime.state.results == {}                     # it keeps no results
