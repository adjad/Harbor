"""The pinned llama.cpp build, for real: devices, the private socket, and the runtime.

It uses a 19 MB story model, so this proves starting, loading, right answers and stopping.
It proves nothing about speed or about a real graphics card: hosted machines have none, and
the Vulkan part runs on Mesa's software renderer, which Harbor itself never chooses.
"""
from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import textwrap
import time
from pathlib import Path

import httpx
import pytest

from tests.linux.harness import LIVE

pytestmark = pytest.mark.skipif(not LIVE, reason="downloads llama.cpp; runs in the linux-live job")


@pytest.fixture(scope="module")
def pieces(tmp_path_factory):
    """(llama-server, the story model), downloaded and checked as Harbor does it."""
    from service.engine.linux import layout
    folder = tmp_path_factory.mktemp("engine")
    lock, fetch = layout.lock(), layout.shell("fetch")
    archive = lock.engine_asset(layout.arch())
    for asset in (archive, lock.selftest.file):
        for attempt in range(4):
            try:
                fetch.fetch(asset, folder / asset.name, allowed=lock.allowed_urls())
                break
            except fetch.FetchError:
                if attempt == 3:
                    raise
                time.sleep(5)
    with tarfile.open(folder / archive.name) as source:
        source.extractall(folder, filter="data")
    return folder / lock.engine_root / lock.engine_server, folder / lock.selftest.file.name


@pytest.fixture
def home(monkeypatch, pieces, on_linux):
    """Harbor's folders, with the story model standing in for every pinned model."""
    from service.engine.linux import cuda, layout, runtime
    folder = Path(tempfile.mkdtemp(prefix="hb"))
    server, story = pieces
    for name in ("data_dir", "logs_dir", "run_dir"):
        monkeypatch.setattr(layout, name, lambda: folder)
    monkeypatch.setattr(layout, "server", lambda: server)
    monkeypatch.setattr(layout, "model_file", lambda asset: story)
    pinned = layout.lock()
    here = {pinned.models[0].file.name, pinned.embedding.file.name, pinned.selftest.file.name}
    monkeypatch.setattr(layout, "installed", lambda asset: asset.name in here)
    monkeypatch.setattr(cuda, "server", lambda: None)
    monkeypatch.setenv("HARBOR_ENGINE_OWNER", "service")
    engine = runtime.Runtime()
    monkeypatch.setattr(runtime, "_runtime", engine)
    yield folder
    engine.close()
    for log in sorted(folder.glob("*.log*")):
        print(f"--- {log.name}\n{log.read_text(errors='replace')[-3000:]}")
    shutil.rmtree(folder, ignore_errors=True)


def test_the_listing_is_read_and_a_software_renderer_is_not_a_graphics_card(pieces):
    from service.engine.linux import devices
    from service.engine.linux.process import engine_environment
    environ = {**engine_environment(), "GGML_VK_VISIBLE_DEVICES": "0"}
    raw = subprocess.run([pieces[0], "-lv", "5", "--list-devices"], env=environ, capture_output=True, text=True,
                         timeout=120)
    print(raw.stdout, raw.stderr)
    assert raw.returncode == 0 and "Vulkan0: llvmpipe" in raw.stdout + raw.stderr
    assert "| uma: " in raw.stdout + raw.stderr, "the line Harbor tells built-in and separate cards apart with"
    assert devices.parse(raw.stdout + raw.stderr) == []
    assert devices.list_devices(pieces[0])[0] == []


@pytest.mark.parametrize("device", ["none", "Vulkan0"])
def test_the_self_test_passes_on_the_processor_and_through_vulkan(home, pieces, monkeypatch, device):
    from service.engine.linux import devices, layout, process, selftest
    if device != "none":
        monkeypatch.setenv("GGML_VK_VISIBLE_DEVICES", "0")
    target = devices.Device(device, "vulkan" if device != "none" else "cpu", "test", devices.CPU_KIND)
    result = selftest.check(lambda: process.Child(
        pieces[0], [*selftest.check_arguments(pieces[1], target), "-lv", "5"], name="check", socket=layout.socket_path("check"),
        log=home / "check.log"))
    log = (home / "check.log").read_text(errors="replace")
    assert result.ok, result.reason + log[-3000:]
    if device != "none":
        # Every layer went through Vulkan: 6 of the story model's and its output.
        assert "offloaded 7/7 layers" in log and "Vulkan0" in log, log[:6000]


async def test_a_question_goes_over_the_private_socket_to_our_own_child(home):
    from service.engine.linux import runtime
    from service.inference import linux_transport
    async with httpx.AsyncClient(transport=linux_transport.OwnedEngineTransport(runtime.CHAT_URL),
                                 base_url=runtime.CHAT_URL, timeout=120) as client:
        body = {"prompt": "Once upon a time", "n_predict": 24, "temperature": 0}
        answer = await client.post("/completion", json=body)
        assert "Lily" in answer.json()["content"]
        child = runtime.current().engine().child
        # The key is needed, and no TCP port was opened.
        with httpx.Client(transport=httpx.HTTPTransport(uds=str(child.socket)), base_url="http://engine") as bare:
            assert bare.post("/completion", json=body).status_code == 401
        listening = subprocess.run(["ss", "-ltnpH"], capture_output=True, text=True).stdout
        assert f"pid={child.pid}," not in listening
        assert child.key not in Path(f"/proc/{child.pid}/cmdline").read_text()
        # Another program of this user on the same path: refused, although it has the key.
        child.socket.unlink()
        impostor = subprocess.Popen([sys.executable, "-c", textwrap.dedent(f"""
            import socket, time
            s = socket.socket(socket.AF_UNIX); s.bind({str(child.socket)!r}); s.listen(); time.sleep(60)""")])
        try:
            while not child.socket.exists():
                time.sleep(0.05)
            with pytest.raises(RuntimeError, match="refused"):
                await client.post("/completion", json=body)
        finally:
            impostor.kill()
            impostor.wait()


async def test_search_vectors_come_from_their_own_engine(home):
    from service.engine.linux import runtime
    from service.search import embedder
    vectors = await embedder._embed(["a boat", "a bird"], timeout=60)
    assert len(vectors) == 2 and vectors[0] != vectors[1]
    assert runtime.current().engine() is None and runtime.current().engine(runtime.EMBED) is not None


def test_a_killed_engine_comes_back_and_a_killed_service_takes_its_engine_with_it(home, pieces):
    from service.engine.linux import process, runtime
    hold = runtime.current().lease()
    os.kill(hold.child.pid, signal.SIGKILL)
    hold.child.process.wait(10)
    hold.close()
    again = runtime.current().lease()
    assert again.child.alive() and again.child.pid != hold.child.pid
    again.close()
    service = subprocess.Popen([sys.executable, "-c", textwrap.dedent(f"""
        import time
        from pathlib import Path
        from service.engine.linux import process
        child = process.Child(Path({str(pieces[0])!r}), ["--model", {str(pieces[1])!r}, "--ctx-size", "256"], name="o",
                              socket=Path({str(home / 'o.sock')!r}), log=Path({str(home / 'o.log')!r}))
        child.wait_ready(60)
        print(child.pid, flush=True)
        time.sleep(60)""")], stdout=subprocess.PIPE, text=True)
    pid = int(service.stdout.readline())
    assert process.start_time(pid)
    service.kill()
    service.wait()
    deadline = time.monotonic() + 10
    while process.start_time(pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not process.start_time(pid)
