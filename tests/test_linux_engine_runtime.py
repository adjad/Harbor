"""The Linux engine the service owns, against a real child process that stands in for
llama-server (tests/linux_engine_fake.py): starting on demand, falling back, crashes,
unloading, the private socket and the checks on it."""
from __future__ import annotations

import asyncio
import errno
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
from service.engine.linux import choose, cuda, devices, layout, memory, process, runtime, selftest
from service.engine.linux.downloads import Job
from service.engine.linux.memory import Memory
from service.inference import linux_transport
from tests import linux_crash_seam
from service.inference.inference_errors import ModelLoadError, ModelMemoryLimitError, ModelNotDownloadedError

FAKE = Path(__file__).with_name("linux_engine_fake.py")
SMALL, LARGE = (model.id for model in layout.lock().models)
CARD = "Vulkan0: AMD Radeon RX 1 (8192 MiB, 8000 MiB free)"
CARD_KEY = "vulkan:AMD Radeon RX 1"


def _short_folder() -> str | None:
    """A new folder short enough for the engine's sockets (107 bytes with "/search.sock"):
    under $TMPDIR, or under /tmp where $TMPDIR is long (Simulation QA's runner), else None."""
    for where in (None, "/tmp"):
        try:
            folder = tempfile.mkdtemp(prefix="hb", dir=where)
        except OSError:
            continue
        if len(os.fsencode(folder)) + len("/search.sock") <= layout.SOCKET_PATH_LIMIT:
            return folder
        shutil.rmtree(folder, ignore_errors=True)
    return None


def _refused() -> str | None:
    folder = _short_folder()
    if folder is None:
        return "needs a temporary folder short enough for a socket path"
    try:
        with socket.socket(socket.AF_UNIX) as probe:
            probe.bind(f"{folder}/s")
    except OSError:
        return "needs Unix sockets (refused by this sandbox)"
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    return None


NO_SOCKETS = _refused()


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
        monkeypatch.setattr(process, "_spawn", linux_crash_seam.spawner(process._spawn))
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
def bench(quiet_bench):
    """For tests that start an engine. Simulation QA on a Mac refuses its socket; Linux runs them."""
    if NO_SOCKETS:
        pytest.skip(NO_SOCKETS)
    if len(os.fsencode(quiet_bench.folder)) + len("/search.sock") > layout.SOCKET_PATH_LIMIT:
        pytest.skip("needs a temporary folder short enough for a socket path")
    return quiet_bench


@pytest.fixture
def quiet_bench(monkeypatch):
    """For tests in which no engine starts."""
    monkeypatch.setattr(layout, "only_looking", False)      # put back after a doctor test
    # Short where it can be: a socket path has 107 bytes. Tests that start no engine run in a long one too.
    folder = Path(_short_folder() or tempfile.mkdtemp(prefix="hb"))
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


# -- what must not go wrong quietly ----------------------------------------------------------------

SEARCH = layout.lock().embedding.file.name


def _until(true, seconds: float = 15.0) -> None:
    end = time.monotonic() + seconds
    while not true():
        assert time.monotonic() < end, "it never happened"
        time.sleep(0.02)


def test_a_card_that_is_only_busy_is_tested_again_later(bench):
    bench.plan(devices=[CARD], fail_devices=["Vulkan0"])        # a game holds its memory
    bench.runtime.measure()
    assert CARD_KEY not in bench.runtime.state.results and not bench.runtime.needs_measuring()
    bench.plan(devices=[CARD])
    bench.now += runtime.RETRY_AFTER_S
    assert bench.runtime.needs_measuring()
    bench.runtime.measure()
    assert bench.runtime.ladder()[0].device.id == "Vulkan0"


def test_a_crash_for_lack_of_memory_is_not_the_drivers_fault(tmp_path):
    log = tmp_path / "engine.log"
    for text, fault in (("vk::Device::allocateMemory: ErrorOutOfDeviceMemory", False), ("vk: ErrorDeviceLost", True)):
        log.write_text(text)
        assert selftest.crashed(-signal.SIGABRT, log) is fault
    assert selftest.crashed(-signal.SIGSEGV) and not selftest.crashed(-signal.SIGKILL) and not selftest.crashed(1)


def test_no_test_starts_without_the_memory_for_it(quiet_bench):
    bench = quiet_bench
    bench.memory = Memory(16384, 900)
    bench.runtime.measure()
    assert bench.starts() == [] and bench.runtime.state.results == {}


def test_a_full_disk_never_costs_the_engine(bench, monkeypatch):
    def full():
        raise OSError(errno.ENOSPC, "No space left on device")
    bench.plan(devices=[CARD])
    monkeypatch.setattr(bench.runtime.state, "save", full)
    hold = bench.runtime.lease()
    assert hold.engine.plan.device.id == "Vulkan0" and bench.runtime.engine() is hold.engine
    with pytest.raises(OSError):                                # a choice that wasn't kept says so
        bench.runtime.choose(device="cpu:CPU")
    assert bench.runtime.state.device == "auto"


def test_a_full_disk_still_hands_over_after_a_crash(bench, monkeypatch):
    def full():
        raise OSError(errno.ENOSPC, "No space left on device")
    bench.plan(devices=[CARD], crash_devices=["Vulkan0"])
    monkeypatch.setattr(bench.runtime.state, "save", full)
    assert bench.runtime.lease().engine.plan.device.id == "none"


def test_an_error_after_the_start_leaves_no_engine_behind(bench, monkeypatch):
    bench.plan(devices=[CARD])
    made, real = [], process.Child.__init__

    def init(self, *args, **kwargs):
        real(self, *args, **kwargs)
        made.append(self)

    def broken(*args, **kwargs):
        raise RuntimeError("unexpected")
    monkeypatch.setattr(process.Child, "__init__", init)
    monkeypatch.setattr(selftest, "ask", broken)
    with pytest.raises(RuntimeError, match="unexpected"):
        bench.runtime.lease()
    assert made and not made[0].alive()


def test_making_room_leaves_the_next_search_engine_whole(bench, monkeypatch):
    bench.here.add(SEARCH)
    bench.runtime.lease(runtime.EMBED).close()
    old, real = bench.runtime.engine(runtime.EMBED).child, process.Child.stop
    stopping, go = threading.Event(), threading.Event()

    def slow(self, *args, **kwargs):
        if self is old:
            stopping.set()
            go.wait(20)
        return real(self, *args, **kwargs)
    monkeypatch.setattr(process.Child, "stop", slow)
    bench.runtime._read_memory = lambda: Memory(16384, 6100 if go.is_set() else 2000)      # none before search went (1 GB stays free)
    chat = threading.Thread(target=lambda: bench.runtime.lease().close())
    chat.start()
    assert stopping.wait(10)
    holds = []
    search = threading.Thread(target=lambda: holds.append(bench.runtime.lease(runtime.EMBED)))
    search.start()
    time.sleep(0.3)
    go.set()
    chat.join(20)
    search.join(20)
    assert holds[0].child is not old and holds[0].child.alive()
    assert holds[0].child.socket.exists() and holds[0].child.key_file.exists()


def test_a_question_in_the_gap_keeps_its_engine(bench, monkeypatch):
    bench.runtime.lease().close()
    real, held = bench.runtime._clear, []

    def clear(name):
        if not held:
            held.append(bench.runtime.lease())
        return real(name)
    monkeypatch.setattr(bench.runtime, "_clear", clear)
    bench.runtime.measure()
    assert held[0].child.alive() and bench.runtime.engine() is held[0].engine


def test_a_broken_card_hands_over_to_the_next_card(bench):
    bench.plan(devices=["Vulkan0: Intel Arc A770 (16000 MiB, 15000 MiB free)",
                        "Vulkan1: AMD Radeon RX 1 (8192 MiB, 8000 MiB free)"], crash_devices=["Vulkan0"])
    assert bench.runtime.lease().engine.plan.device.id == "Vulkan1"


def test_a_failed_listing_drops_nothing_and_is_tried_again(bench):
    bench.plan(devices=[CARD])
    bench.runtime.measure()
    bench.runtime.close()
    answers = [([], "The graphics driver didn't answer."), devices.list_devices(bench.server)]
    bench.runtime = again = runtime.Runtime(
        clock=lambda: bench.now, read_memory=lambda: bench.memory, pressure=lambda: bench.pressure,
        list_devices=lambda server: answers.pop(0))
    assert again.devices() == [] and again.devices() == [] and len(answers) == 1
    assert CARD_KEY in again.state.results
    again.tick()
    assert len(answers) == 1
    bench.now += runtime.RELIST_AFTER_S
    again.tick()
    assert again.ladder()[0].device.id == "Vulkan0"


def test_a_better_model_is_used_once_it_is_here(bench):
    bench.plan(devices=[CARD], speeds={"Vulkan0": [1500.0, 60.0]})        # quick enough for it
    bench.runtime.measure()
    bench.runtime.lease().close()
    bench.here.add(LARGE)
    bench.runtime._downloaded(Job(LARGE, "", []))
    assert bench.runtime._settle_wanted and bench.runtime.settle()
    assert bench.runtime.lease().engine.plan.model == LARGE


def test_a_model_is_not_deleted_while_it_is_tested_or_loading(bench, monkeypatch):
    file = bench.folder / "m.gguf"
    file.write_bytes(b"x")
    monkeypatch.setattr(layout, "model_file", lambda asset: file)
    bench.plan(answer_s=30)
    measuring = threading.Thread(target=bench.runtime.measure)
    measuring.start()
    _until(bench.starts)
    began = time.monotonic()
    bench.runtime.remove_model(SMALL)
    assert time.monotonic() - began < 10 and not file.exists() and bench.runtime.state.results == {}
    measuring.join(10)
    file.write_bytes(b"x")
    bench.plan(load_s=1.0)
    hold = []
    loading = threading.Thread(target=lambda: hold.append(bench.runtime.lease()))
    loading.start()
    _until(lambda: len(bench.starts()) == 2)
    with pytest.raises(RuntimeError, match="using this model"):
        bench.runtime.remove_model(SMALL)
    loading.join(10)
    assert file.exists() and hold[0].child.alive()


def test_closing_during_a_cards_first_test_is_quick(bench):
    bench.plan(devices=[CARD], answer_s=30)
    errors = []

    def ask():
        try:
            bench.runtime.lease()
        except Exception as error:  # noqa: BLE001
            errors.append(error)
    asking = threading.Thread(target=ask)
    asking.start()
    _until(lambda: bench.runtime.testing)
    began = time.monotonic()
    bench.runtime.close()
    asking.join(10)
    assert not asking.is_alive() and time.monotonic() - began < 5
    assert isinstance(errors[0], runtime.Stopping) and bench.runtime.state.results == {}


def test_the_doctor_writes_nothing_at_all(tmp_path, monkeypatch):
    """Not the data folder, its permissions, or a stamp beside a model someone copied in."""
    from service.engine.linux import devices, layout
    from service.linux.features import engine as area
    home = tmp_path / "home"
    monkeypatch.setattr(layout, "only_looking", False)
    monkeypatch.setattr(runtime, "_runtime", None)
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setattr(devices, "list_devices", lambda server, **_: ([], devices.NO_CARD))
    monkeypatch.setattr(runtime.Runtime.__init__, "__kwdefaults__",
                        {**runtime.Runtime.__init__.__kwdefaults__, "list_devices": devices.list_devices})
    monkeypatch.setenv("HARBOR_HOME", str(home))
    for name in ("HARBOR_ENGINE_OWNER", "HARBOR_ENGINE_URL", "HARBOR_MODEL_DIR"):
        monkeypatch.delenv(name, raising=False)
    area.probe()
    assert area.doctor() and not home.exists()

    models = home / "engine" / "models"
    models.mkdir(parents=True)
    home.chmod(0o755)
    small, model = layout.lock().selftest.file, layout.lock().models[0].file
    for asset in (small, model):
        with (models / asset.name).open("wb") as file:
            file.truncate(asset.size)       # takes no room on the disk
    monkeypatch.setattr(memory, "read", lambda: Memory(32768, 30000))
    monkeypatch.setattr(runtime.Runtime.__init__, "__kwdefaults__",
                        {**runtime.Runtime.__init__.__kwdefaults__, "read_memory": memory.read})
    fetch, read = layout.shell("fetch"), []
    monkeypatch.setattr(fetch, "sha256_file", lambda path: read.append(path.name) or small.sha256)
    monkeypatch.setattr(runtime, "_runtime", None)
    before = sorted(home.rglob("*"))
    area.probe()
    row = area.doctor()[0]
    assert row[:2] == ("Local model", "limited") and "Runs on the processor" in row[2] and "checks the model file" in row[2]
    assert layout.installed(small) and read == []       # doctor's own "Model" row is the one that reads it
    assert sorted(home.rglob("*")) == before and stat.S_IMODE(home.stat().st_mode) == 0o755
    # The service itself still remembers what it checked.
    monkeypatch.setenv("HARBOR_ENGINE_OWNER", "service")
    area._runtime()
    assert layout.installed(small) and read == [small.name] and layout.checked(small) and len(sorted(home.rglob("*"))) > len(before)


def test_the_doctor_only_looks(bench, monkeypatch):
    from service.linux.features import engine as area
    bench.plan(devices=[CARD])
    bench.runtime.measure()
    before = (bench.folder / "linux.json").read_text()
    bench.plan(devices=[])                                      # its own process sees no card
    bench.again()
    monkeypatch.setattr(runtime, "_runtime", bench.runtime)
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    for name in ("HARBOR_ENGINE_OWNER", "HARBOR_ENGINE_URL"):
        monkeypatch.delenv(name, raising=False)
    area.probe()
    assert area.doctor() and (bench.folder / "linux.json").read_text() == before
    monkeypatch.setenv("HARBOR_ENGINE_URL", "http://127.0.0.1:9")       # the launcher runs it instead
    assert area.doctor() == []


def test_old_nvidia_engines_are_removed(bench):
    for name in ("cuda-b1", f"cuda-{layout.lock().engine_tag}"):
        (bench.folder / name).mkdir()
    cuda.remove_old()
    assert [path.name for path in bench.folder.glob("cuda-*")] == [f"cuda-{layout.lock().engine_tag}"]


async def test_a_hung_engine_is_replaced(owned, monkeypatch):
    monkeypatch.setattr(runtime, "HUNG_S", 1.0)
    owned.runtime.lease().close()
    first = owned.runtime.engine().child
    owned.runtime.check_doubted()
    assert first.alive()
    owned.runtime.unload()
    owned.plan(answer_s=3600)                       # stuck in the driver, yet it answers /slots
    owned.runtime.lease().close()
    first = owned.runtime.engine().child
    async with httpx.AsyncClient(transport=linux_transport.OwnedEngineTransport(runtime.CHAT_URL),
                                 base_url=runtime.CHAT_URL, timeout=1) as client:
        with pytest.raises(httpx.HTTPError):
            await _ask(client)
    await asyncio.to_thread(owned.runtime.check_doubted)
    owned.plan()
    hold = await runtime.lease()
    assert hold.child is not first and not first.alive()
    hold.close()


async def test_an_answer_the_person_stops_costs_no_restart(owned):
    owned.plan(answer_s=0.5)
    async with httpx.AsyncClient(transport=linux_transport.OwnedEngineTransport(runtime.CHAT_URL),
                                 base_url=runtime.CHAT_URL, timeout=0.2) as client:
        with pytest.raises(httpx.HTTPError):
            await _ask(client)
    assert owned.runtime.engine().doubted
    await asyncio.to_thread(owned.runtime.check_doubted)
    assert owned.runtime.engine() is not None and not owned.runtime.engine().doubted


async def test_a_page_that_goes_away_during_a_load_keeps_no_hold(owned):
    owned.plan(load_s=2.4)

    async def gone(event):
        raise ConnectionError("gone")
    with pytest.raises(ConnectionError):
        await runtime.ensure_chat(emit=gone)
    await asyncio.to_thread(_until, lambda: owned.runtime.engine())
    await asyncio.sleep(0.2)
    assert owned.runtime.engine().uses == 0
    owned.runtime.unload()
    inside = asyncio.Event()

    async def stuck(event):
        inside.set()
        await asyncio.sleep(60)
    asking = asyncio.ensure_future(runtime.ensure_chat(emit=stuck))
    await inside.wait()
    await asyncio.to_thread(_until, lambda: owned.runtime.engine())
    await asyncio.sleep(0.2)
    asking.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asking
    await asyncio.sleep(0.1)
    assert owned.runtime.engine().uses == 0


async def test_a_second_cancel_keeps_no_hold(owned, monkeypatch):
    import httpcore

    async def slow(self):
        await asyncio.sleep(60)
    owned.plan(answer_s=5)
    owned.runtime.lease().close()
    monkeypatch.setattr(httpcore.AsyncConnectionPool, "aclose", slow)
    transport = linux_transport.OwnedEngineTransport(runtime.CHAT_URL)
    asking = asyncio.ensure_future(transport.handle_async_request(
        httpx.Request("POST", runtime.CHAT_URL + "/v1/chat/completions", json={"messages": []})))
    for _ in range(2):
        await asyncio.sleep(0.4)
        asking.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asking
    assert owned.runtime.engine().uses == 0


async def test_questions_waiting_for_a_load_hold_up_nothing_else(owned):
    owned.plan(load_s=3)
    waiting = [asyncio.ensure_future(runtime.lease()) for _ in range(40)]
    await asyncio.sleep(0.3)
    began = time.monotonic()
    await asyncio.to_thread(lambda: None)
    assert time.monotonic() - began < 1
    for hold in await asyncio.gather(*waiting):
        hold.close()
    assert len(owned.starts()) == 1


async def test_naming_the_model_reads_no_files(owned, monkeypatch):
    from service.config import role_to_model
    owned.runtime.devices()
    owned.runtime.installed()

    def never(asset):
        raise AssertionError("a file was checked on the event loop")
    monkeypatch.setattr(layout, "installed", never)
    assert role_to_model("agent") == SMALL


async def test_the_search_model_is_neither_health_nor_in_the_way(owned):
    from service import memory_saver
    from service.inference.omlx_client import OMLXClient
    owned.here = {SEARCH}
    client = OMLXClient()
    try:
        with pytest.raises(ModelNotDownloadedError):
            await client.health()
        owned.here.add(SMALL)
        owned.runtime.lease(runtime.EMBED).close()
        assert await memory_saver.load_for_brief(client, asked=True) not in ("others", "pressure")
    finally:
        await client.aclose()


def test_the_engines_area_loads_and_its_routes_mount(owned):
    from fastapi import FastAPI
    from service.linux import capabilities
    from service.linux.features import engine as area
    app = FastAPI()
    capabilities.use_features({"engine": area})
    try:
        capabilities.mount(app)
        assert len([path for path in app.openapi()["paths"] if path.startswith("/engine/linux")]) == 7
        owned.runtime.devices()                 # none here, which is a row of its own
        assert [row[:2] for row in capabilities.doctor()] == [("Local model", "ok"), ("Graphics", "limited")]
    finally:
        capabilities.use_features(None)


IRIS = "Vulkan0: Intel(R) Iris(R) Xe Graphics (12000 MiB, 11000 MiB free)"
IRIS_KEY = "vulkan:Intel(R) Iris(R) Xe Graphics"


async def test_an_engine_that_is_only_slow_is_kept(owned, monkeypatch):
    monkeypatch.setattr(runtime, "HUNG_S", 3.0)
    owned.plan(answer_s=1.5)
    async with httpx.AsyncClient(transport=linux_transport.OwnedEngineTransport(runtime.CHAT_URL),
                                 base_url=runtime.CHAT_URL, timeout=0.5) as client:
        with pytest.raises(httpx.HTTPError):
            await _ask(client)
    first = owned.runtime.engine()
    await asyncio.to_thread(owned.runtime.check_doubted)
    assert owned.runtime.engine() is first and not first.hung


async def test_listing_again_never_holds_up_the_event_loop(owned):
    from service.config import role_to_model
    inside, go = threading.Event(), threading.Event()
    answers = [([], "The graphics driver didn't answer.")]

    def lister(server):
        if answers:
            return answers.pop()
        inside.set()
        go.wait(20)
        return [], "The graphics driver didn't answer."
    owned.runtime._list_devices = lister
    owned.runtime.installed()
    owned.runtime.devices()
    owned.now += runtime.RELIST_AFTER_S
    ticking = threading.Thread(target=owned.runtime.tick)
    ticking.start()
    assert await asyncio.to_thread(inside.wait, 10)
    began = time.monotonic()
    role_to_model("agent")
    took = time.monotonic() - began
    go.set()
    ticking.join(10)
    assert took < 1


async def test_a_choice_made_during_an_answer_is_applied_after_it(owned, monkeypatch):
    owned.plan(devices=[CARD])
    owned.runtime.measure()
    hold = owned.runtime.lease()
    owned.runtime.choose(device="cpu:CPU")
    hold.close()
    real = asyncio.sleep
    monkeypatch.setattr(runtime.asyncio, "sleep", lambda seconds: real(0.01 if seconds == 5 else seconds))
    housekeeping = asyncio.ensure_future(runtime.run())
    try:
        for _ in range(500):
            if owned.runtime.engine() is None:
                break
            await real(0.02)
        assert owned.runtime.engine() is None and not owned.runtime._settle_wanted
    finally:
        housekeeping.cancel()


def test_an_engine_left_behind_is_cleared_away_before_a_new_one_starts(bench, monkeypatch):
    order = []

    def reap(record):
        order.append(record.stem)
        time.sleep(0.3 if record.stem == "chat" else 0)
        record.with_suffix(".sock").unlink(missing_ok=True)
    monkeypatch.setattr(process, "reap_orphan", reap)
    preparing = threading.Thread(target=bench.runtime.prepare)
    preparing.start()
    _until(lambda: order)
    hold = bench.runtime.lease()
    preparing.join(10)
    assert hold.child.alive() and hold.child.socket.exists()


def test_the_small_test_gives_way_too(bench):
    bench.here.add(layout.lock().selftest.file.name)
    bench.plan(devices=[IRIS], check_s=30)
    bench.runtime.devices()
    bench.runtime.state.record("cpu:CPU", True, speed=choose.Speed(100, 10))
    measuring = threading.Thread(target=bench.runtime.measure)
    measuring.start()
    _until(bench.starts)
    time.sleep(0.5)
    began = time.monotonic()
    bench.runtime.lease().close()
    assert time.monotonic() - began < 8
    measuring.join(10)
    assert IRIS_KEY not in bench.runtime.state.results


def test_no_engine_is_left_when_its_record_cannot_be_written(bench, monkeypatch):
    real, pids = process.write_private, []

    def write(path, value):
        if path.suffix == ".pid":
            pids.append(json.loads(value)["pid"])
            raise OSError(errno.ENOSPC, "No space left on device")
        return real(path, value)
    monkeypatch.setattr(process, "write_private", write)
    with pytest.raises(OSError):
        bench.runtime.lease()
    with pytest.raises(ProcessLookupError):
        os.kill(pids[0], 0)


def test_a_chosen_device_that_is_gone_leaves_the_choice_to_harbor(bench):
    bench.plan(devices=[IRIS], speeds={"none": [50, 5], "Vulkan0": [300, 14]})
    bench.runtime.measure()
    bench.runtime.choose(device=IRIS_KEY)
    bench.plan(devices=[IRIS.replace("Graphics", "Graphics (TGL)")], speeds={"none": [50, 5], "Vulkan0": [300, 14]})
    again = bench.again()
    assert again.needs_measuring()
    again.measure()
    assert again.ladder()[0].device.id == "Vulkan0"


def test_an_engine_that_cannot_be_ended_holds_nothing_up(bench, monkeypatch):
    import subprocess
    monkeypatch.setattr(process, "KILL_TIMEOUT", 0.2)
    bench.here.add(SEARCH)
    bench.runtime.lease().close()
    stuck = bench.runtime.engine().child
    wait, poll = stuck.process.wait, stuck.process.poll

    def never(timeout=None):
        assert timeout is not None, "an endless wait"
        raise subprocess.TimeoutExpired("engine", timeout)
    stuck.process.wait, stuck.process.poll = never, lambda: None
    assert bench.runtime.unload()
    with pytest.raises(process.StillThere, match="Restart the computer"):    # never a second one beside it
        bench.runtime.lease()
    bench.runtime.measure()
    assert len(bench.starts()) == 1 and "Restart" in bench.runtime.last_error
    assert json.loads(stuck.record.read_text())["pid"] == stuck.pid         # for Harbor after a restart
    bench.runtime.lease(runtime.EMBED).close()                              # search is no chat model
    stuck.process.wait, stuck.process.poll = wait, poll
    wait(10)
    assert bench.runtime.lease().child is not stuck and bench.runtime.last_error == ""


def test_closing_gives_all_engines_one_deadline(bench):
    bench.here.add(SEARCH)
    holds = [bench.runtime.lease(), bench.runtime.lease(runtime.EMBED)]
    for hold in holds:
        os.kill(hold.child.pid, signal.SIGSTOP)             # deaf to a polite request
    began = time.monotonic()
    bench.runtime.close()
    assert time.monotonic() - began < runtime.CLOSE_S + 2
    assert not any(hold.child.alive() for hold in holds)


# -- memory -----------------------------------------------------------------------------------------

PICTURES = layout.lock().models[0].projector.name


def test_no_model_loads_without_the_memory_for_it_and_the_person_is_told(bench):
    from service.engine.linux import api
    bench.memory = Memory(7700, 250)
    with pytest.raises(runtime.NotEnoughMemory, match="isn't enough free memory to run Harbor's model.*3.4 GB free"):
        bench.runtime.lease()
    assert bench.starts() == []
    assert isinstance(runtime.as_load_error(runtime.NotEnoughMemory("x")), ModelMemoryLimitError)
    shown = api.device_view()
    assert shown["state"] == "failed" and "Close some programs" in shown["detail"]
    bench.memory = Memory(7700, 4000)
    assert api.device_view()["state"] != "failed"               # it was true then, not now
    bench.runtime.lease().close()
    assert bench.starts() == ["none"]


@pytest.mark.parametrize("now, level", [(Memory(7700, 250), memory.NORMAL), (Memory(16384, 12000), memory.WARN)])
async def test_opening_harbor_loads_nothing_when_memory_is_short(owned, monkeypatch, now, level):
    from service import memory_saver
    from service.inference.omlx_client import OMLXClient
    monkeypatch.setattr(memory_saver, "pressure_level", lambda: level)
    owned.memory = now
    client = OMLXClient()
    try:
        answer = await memory_saver.prewarm(client)
        await memory_saver.settle_prewarm()
        assert owned.starts() == [] and (answer == "pressure" or level == memory.NORMAL)
    finally:
        await client.aclose()


@pytest.mark.parametrize("after, starts", [(3800, 2), (2400, 1)])     # 512 MB stays free beside it at 7.7 GB
def test_memory_is_measured_again_after_search_made_room(bench, after, starts):
    bench.here.add(SEARCH)
    bench.runtime.lease(runtime.EMBED).close()
    bench.runtime._read_memory = lambda: Memory(7700, 2100 if bench.runtime.engine(runtime.EMBED) else after)
    if starts == 2:
        bench.runtime.lease().close()
    else:
        with pytest.raises(runtime.NotEnoughMemory):
            bench.runtime.lease()
    assert len(bench.starts()) == starts and bench.runtime.engine(runtime.EMBED) is None


def test_pictures_need_room_of_their_own_and_a_refusal_keeps_the_running_engine(bench, monkeypatch):
    monkeypatch.setattr(memory, "own_mb", lambda pid: 2900)
    bench.here.add(PICTURES)
    bench.memory = Memory(8000, 3950)                           # the text model and 512 MB beside it
    bench.runtime.lease().close()
    running = bench.runtime.engine()
    bench.memory = Memory(8000, 500)                            # less than the picture reader takes
    with pytest.raises(runtime.NotEnoughMemory, match="look at pictures"):
        bench.runtime.lease(vision=True)
    assert bench.runtime.engine() is running
    bench.memory = Memory(8000, 2050)                           # beside what the running one gives back
    bench.runtime._read_memory = lambda: Memory(8000, 2050 if bench.runtime.engine() else 5050)
    assert bench.runtime.lease(vision=True).engine.plan.projector


def test_only_the_memory_an_engine_really_gives_back_counts_for_a_picture(bench, monkeypatch):
    """2,000 MB free and 1,300 MB of the engine's own: the rest of it is the mapped model file,
    which is in the 2,000 already. Stopping it would end in a refusal and no engine."""
    bench.here |= {PICTURES, SEARCH}
    bench.memory = Memory(8000, 4550)
    bench.runtime.lease().close()
    running, own = bench.runtime.engine(), {}
    monkeypatch.setattr(memory, "own_mb", lambda pid: own.get(pid, 0))
    own[running.child.pid] = 1300
    bench.memory = Memory(8000, 2550)
    with pytest.raises(runtime.NotEnoughMemory, match="look at pictures"):
        bench.runtime.lease(vision=True)
    assert bench.runtime.engine() is running and len(bench.starts()) == 1
    # A search model nobody is using would go as well, and then there is room.
    search = bench.runtime.lease(runtime.EMBED)
    own[search.child.pid] = 1000
    assert bench.runtime._no_room_for_pictures()                # in use, so it stays
    search.close()
    assert not bench.runtime._no_room_for_pictures()


def test_own_memory_is_read_without_the_mapped_file(tmp_path):
    (tmp_path / "7").mkdir()
    (tmp_path / "7" / "status").write_text("VmRSS:\t 4096000 kB\nRssAnon:\t 1024000 kB\nRssFile:\t 3072000 kB\n")
    assert memory.own_mb(7, tmp_path) == 1000 and memory.own_mb(8, tmp_path) == 0


@pytest.mark.parametrize("how", ["crashes in use", "fails to start"])
def test_a_chip_that_fails_without_its_picture_reader_is_not_picked_again(bench, how):
    """Ordinary with built-in graphics: the reader was left out for lack of memory. 24 GB, where it
    is planned at all on shared memory; 1.5 GB stays free beside the model."""
    bench.here.add(PICTURES)
    bench.memory = Memory(24576, 4650)
    bench.plan(devices=[IRIS], speeds={"none": [50, 5], "Vulkan0": [300, 14]})
    bench.runtime.measure()
    assert bench.runtime.ladder()[0].projector and bench.runtime.ladder()[0].device.id == "Vulkan0"
    if how == "fails to start":
        bench.plan(devices=[IRIS], fail_devices=["Vulkan0"])
        bench.runtime.lease().close()
        bench.runtime.unload()
    else:
        for _ in range(runtime.CRASHES):
            hold = bench.runtime.lease()
            assert hold.engine.plan.device.id == "Vulkan0" and not hold.engine.plan.projector
            os.kill(hold.child.pid, signal.SIGKILL)
            hold.child.process.wait(5)
            hold.close()
    tried = len(bench.starts())
    bench.runtime.lease().close()
    assert bench.starts()[tried:] == ["none"]
    assert bench.runtime.model()[0] == SMALL


def test_a_failure_with_pictures_says_nothing_about_text(quiet_bench):
    quiet_bench.memory = Memory(24576, 18000)       # where the picture reader stays loaded on the processor
    quiet_bench.here.add(PICTURES)
    plan = quiet_bench.runtime.ladder()[0]
    text = choose.replace(plan, projector=False)
    quiet_bench.runtime._failed[plan.key] = (quiet_bench.now, "why")
    assert plan.projector and quiet_bench.runtime._usable([plan, text]) == [text]


@pytest.mark.parametrize("first", [runtime.CHAT, runtime.EMBED])
def test_chat_and_search_starting_together_never_take_the_same_memory(bench, first):
    """3,550 MB free: enough for either, with 512 MB left beside it. Free memory shows nothing of
    one that is still loading."""
    bench.here.add(SEARCH)
    bench.memory = Memory(7700, 3550)
    bench.plan(load_s=1.5)

    def start():
        try:
            bench.runtime.lease(first).close()
        except runtime.NotEnoughMemory:
            assert first == runtime.EMBED       # stopped for the chat model, and refused while that loads
    starting = threading.Thread(target=start)
    starting.start()
    _until(bench.starts)
    if first == runtime.CHAT:
        with pytest.raises(runtime.NotEnoughMemory, match="search by meaning"):
            bench.runtime.lease(runtime.EMBED)
    else:
        bench.runtime.lease().close()                           # chat comes first: search is stopped for it
        assert bench.runtime.engine(runtime.EMBED) is None
    starting.join(10)
    assert bench.runtime.engine() is not None and bench.runtime._promised == {}
    bench.memory = Memory(7700, 1812)                           # it has loaded: what is free is true again
    bench.runtime.lease(runtime.EMBED).close()


def test_the_picture_reader_stays_out_where_only_the_text_model_fits(bench):
    bench.here.add(PICTURES)
    bench.memory = Memory(24576, 4650)                          # planned at 24 GB; only text fits now
    assert not bench.runtime.lease().engine.plan.projector


def test_a_card_still_needs_some_system_memory(bench):
    bench.plan(devices=[CARD])
    bench.memory = Memory(16384, 200)
    with pytest.raises(runtime.NotEnoughMemory):
        bench.runtime.lease()
    assert bench.starts() == []


def _cache(bench) -> int:
    arguments = json.loads((bench.folder / "starts.jsonl").read_text().splitlines()[-1])["arguments"]
    return int(arguments[arguments.index("--cache-ram") + 1])


@pytest.mark.parametrize("now, most", [(Memory(7700, 6000), 256), (Memory(16384, 12000), 512),
                                       (Memory(32768, 30000), 1024), (Memory(32768, 5148), 370)])
def test_earlier_conversations_get_what_the_computer_can_spare(bench, now, most):
    bench.memory = now
    bench.runtime.lease().close()
    assert _cache(bench) == pytest.approx(most, abs=20)


def test_the_smaller_model_stands_in_for_one_there_is_no_memory_for(bench):
    from service.engine.linux import api
    bench.here |= {SMALL, LARGE}
    bench.memory = Memory(16384, 4550)                          # E2B and 1 GB beside it; not E4B
    bench.runtime.choose(model=LARGE)
    bench.runtime.lease().close()
    assert bench.runtime.engine().plan.model == SMALL
    assert "Gemma 4 E4B, so Harbor is using Gemma 4 E2B" in api.device_view()["detail"]
    bench.memory = Memory(16384, 600)                           # with the smaller one loaded
    assert bench.runtime.settle() is False and bench.runtime.engine() is not None      # it would only come back
    bench.memory = Memory(16384, 9000)
    assert bench.runtime.settle() and bench.runtime.lease().engine.plan.model == LARGE
    assert api.device_view()["detail"] == ""


def test_the_chat_model_is_refused_before_anything_starts(quiet_bench):
    quiet_bench.memory = Memory(7700, 250)
    with pytest.raises(runtime.NotEnoughMemory, match="Close some programs"):
        quiet_bench.runtime.lease()
    assert quiet_bench.starts() == []


def test_search_does_not_start_without_the_memory_for_it(quiet_bench):
    bench = quiet_bench
    bench.here.add(SEARCH)
    bench.memory = Memory(7700, 900)
    with pytest.raises(runtime.NotEnoughMemory, match="search by meaning"):
        bench.runtime.lease(runtime.EMBED)
    assert bench.starts() == []


def test_search_leaves_the_live_reserve_free_too(quiet_bench):
    """Enough free for the search model alone, but not with the live reserve left beside it."""
    bench = quiet_bench
    bench.here.add(SEARCH)
    reserve = choose.live_reserve_mb(Memory(7700, 0))
    bench.memory = Memory(7700, runtime.EMBED_WORKING_MB + reserve // 2)
    assert bench.memory.usable_mb >= runtime.EMBED_WORKING_MB
    with pytest.raises(runtime.NotEnoughMemory, match="search by meaning"):
        bench.runtime.lease(runtime.EMBED)
    assert bench.starts() == []


# -- one chat model, and nothing left behind ---------------------------------------------------------

LINUX_ONLY = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="needs Linux's /proc and prctl")


def test_a_question_before_the_startup_work_ends_the_old_engine_first(bench, monkeypatch):
    order, real = [], bench.runtime._child
    monkeypatch.setattr(process, "reap_orphan", lambda record: order.append(record.stem))
    monkeypatch.setattr(bench.runtime, "_child", lambda *a, **kw: order.append("start") or real(*a, **kw))
    hold = bench.runtime.lease()
    assert order == ["chat", "check", "start"]
    bench.runtime.prepare()
    assert order == ["chat", "check", "start", "search"]        # and never the one that runs now
    assert hold.child.alive()


def test_an_old_engine_that_cannot_be_ended_keeps_a_new_one_away(bench, monkeypatch, tmp_path):
    proc, pid, sent = tmp_path / "proc", 4_000_001, []
    (proc / str(pid)).mkdir(parents=True)
    stat_file = proc / str(pid) / "stat"
    stat_file.write_text(f"{pid} (llama-server) " + " ".join(["D"] + ["0"] * 18 + ["777"]))
    (proc / str(pid) / "exe").symlink_to(os.path.realpath(bench.server))
    record = bench.folder / "chat.pid"
    record.write_text(json.dumps({"pid": pid, "started": "777", "server": str(bench.server)}))
    for name in ("STOP_TIMEOUT", "KILL_TIMEOUT"):
        monkeypatch.setattr(process, name, 0.1)
    real = process.reap_orphan
    with monkeypatch.context() as patch:
        patch.setattr(process, "reap_orphan", lambda path: real(path, proc))
        patch.setattr(process.os, "kill", lambda *args: sent.append(args))
        with pytest.raises(process.StillThere):
            bench.runtime.lease()
    assert sent == [(pid, signal.SIGTERM), (pid, signal.SIGKILL)] and record.exists() and bench.starts() == []
    stat_file.write_text(stat_file.read_text().replace(") D", ") Z"))      # ended; only its entry is left
    assert bench.runtime.lease().child.alive()


@LINUX_ONLY
def test_a_real_engine_left_behind_is_gone_before_a_question_starts_one(bench):
    old = process.Child(bench.server, ["--model", "x"], name="chat", socket=layout.socket_path("chat"),
                        log=bench.folder / "old.log")
    old.wait_ready(10)
    record = json.loads(old.record.read_text())
    old.record.write_text(json.dumps({**record, "server": os.path.realpath(f"/proc/{old.pid}/exe")}))
    hold = bench.runtime.lease()
    assert not process.start_time(old.pid) and hold.child.alive() and hold.child.record.exists()
    old.process.wait(5)


def test_an_engine_never_leaves_a_core_file(bench):
    bench.runtime.lease().close()
    soft, hard = json.loads((bench.folder / "starts.jsonl").read_text())["core"]
    assert soft == hard and soft in (0, 1)


def test_the_child_asks_to_end_with_the_service(monkeypatch):
    from types import SimpleNamespace
    asked, left = [], []
    monkeypatch.setattr(process.sys, "platform", "linux")
    monkeypatch.setattr(process.ctypes, "CDLL", lambda *a, **kw: SimpleNamespace(prctl=lambda *a: asked.append(a)))
    monkeypatch.setattr(process.os, "umask", lambda mask: 0)
    monkeypatch.setattr(process.resource, "setrlimit", lambda *a: None)
    monkeypatch.setattr(process.os, "_exit", left.append)
    hook = process._child_hook()
    monkeypatch.setattr(process.os, "getppid", os.getpid)
    hook()
    assert asked == [(1, signal.SIGTERM, 0, 0, 0)] and left == []
    monkeypatch.setattr(process.os, "getppid", lambda: 1)       # the service ended before it could ask
    hook()
    assert left == [1]


@LINUX_ONLY
def test_the_engine_ends_with_the_service_and_not_with_the_thread_that_started_it(bench):
    import subprocess
    import textwrap
    service = subprocess.Popen([sys.executable, "-c", textwrap.dedent(f"""
        import threading, time
        from pathlib import Path
        from service.engine.linux import process
        made = []
        def start():
            made.append(process.Child(Path({str(bench.server)!r}), ["--model", "x"], name="o",
                                      socket=Path({str(bench.folder / 'o.sock')!r}), log=Path({str(bench.folder / 'o.log')!r})))
        starter = threading.Thread(target=start)
        starter.start()
        starter.join()
        made[0].wait_ready(20)
        time.sleep(0.5)
        print(made[0].pid, made[0].alive(), flush=True)
        time.sleep(60)""")], stdout=subprocess.PIPE, text=True, cwd=Path(__file__).parent.parent)
    try:
        pid, alive = service.stdout.readline().split()
        assert alive == "True" and process.start_time(int(pid))
    finally:
        service.kill()
        service.wait()
    _until(lambda: not process.start_time(int(pid)), 10)


def test_the_memory_report_sets_what_was_taken_beside_what_harbor_counts(bench, monkeypatch, capsys, tmp_path):
    from service.engine.linux import report
    taken = iter(range(1000, 9000, 100))
    monkeypatch.setattr(report.memory, "read", lambda: bench.memory)
    monkeypatch.setattr(report, "_taken", lambda pid: {"own": next(taken), "file": 5, "peak": 4000, "swapped": 0})
    bench.here.add(PICTURES)
    assert report.main(["--memory", "--no-download", "--json", str(tmp_path / "r.json")]) == 0
    done = json.loads((tmp_path / "r.json").read_text())["memory"]
    assert [(row["pictures"], row["ok"], len(row["steps"])) for row in done] == [(False, True, 6), (True, True, 7)]
    assert done[0]["counted_mb"] == 3242 and "Harbor counts on 3242 MB. It took 1500 MB" in capsys.readouterr().out
    status = tmp_path / "7" / "status"
    status.parent.mkdir()
    status.write_text("Name:\tx\nVmHWM:\t 4096 kB\nRssAnon:\t 2048 kB\nRssFile:\t 1024 kB\nVmSwap:\t 0 kB\n")
    monkeypatch.undo()
    assert report._taken(7, tmp_path) == {"own": 2, "file": 1, "peak": 4, "swapped": 0}


def test_clearing_leftovers_never_fails_on_a_socket_path_too_long(quiet_bench, monkeypatch):
    # A runner's temporary folder can be long. No engine can have started at a socket path
    # that can't exist, so there is nothing to end there. A start still refuses, with the
    # sentence that says what to do (the start builds the same path).
    long = quiet_bench.folder / ("x" * 120)
    monkeypatch.setattr(layout, "run_dir", lambda: long)
    for name in (runtime.CHAT, runtime.EMBED):
        quiet_bench.runtime._clear_leftovers(name)
    with pytest.raises(layout.LayoutError, match="Set HARBOR_HOME to a shorter one"):
        layout.socket_path(runtime.CHAT)


def test_no_model_loads_while_the_kernel_is_fighting_for_memory(bench):
    """Plenty free, but the kernel's pressure measure is critical: a load now is how a computer freezes."""
    bench.memory = Memory(16384, 12000)
    bench.runtime._pressure = lambda: memory.CRITICAL
    with pytest.raises(runtime.NotEnoughMemory):
        bench.runtime.lease()
    assert bench.starts() == []
    bench.runtime._pressure = lambda: memory.NORMAL
    bench.runtime.lease().close()
    assert bench.starts() == ["none"]


def test_a_load_takes_less_context_rather_than_the_last_free_memory(quiet_bench):
    """Planned with a long context; by the time it loads, only the least context fits beside the
    live reserve. It loads with that, never into the reserve."""
    model = layout.lock().model(SMALL)
    plan = choose.Plan(SMALL, devices.CPU, 65536, "0")
    least = choose.replace(plan, context=choose.CONTEXT)
    reserve = choose.live_reserve_mb(Memory(16384, 0))
    free = choose.system_need_mb(model, least) + reserve + 10
    assert free < choose.system_need_mb(model, plan) + reserve
    quiet_bench.memory = Memory(16384, free)
    fitted = quiet_bench.runtime._fitted(plan)
    assert fitted is not None and fitted.context == choose.CONTEXT
    quiet_bench.memory = Memory(16384, free - 20)
    assert quiet_bench.runtime._fitted(plan) is None
