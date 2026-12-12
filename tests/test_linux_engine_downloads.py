"""Linux: downloading models and the NVIDIA engine, and the routes Settings uses."""
from __future__ import annotations

import errno
import io
import tarfile
import threading
import time
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from service.engine.linux import cuda, devices, downloads, layout, memory, runtime, state
from service.engine.linux.downloads import Downloads, Job
from service.engine.linux.memory import Memory

SMALL, LARGE = (model.id for model in layout.lock().models)
FetchError = layout.shell("fetch").FetchError


def _asset(name: str, size: int = 100):
    return SimpleNamespace(name=name, size=size, url=f"https://example.invalid/{name}")


class Fetch:
    """The shell's fetch: each name's outcomes in turn, "ok" or an error's text."""
    FetchError = FetchError

    def __init__(self, **outcomes):
        self.outcomes, self.calls, self.hold = outcomes, [], None

    def fetch(self, asset, dest, *, allowed, progress):
        self.calls.append(asset.name)
        progress(asset.size // 2, asset.size)
        if self.hold is not None:
            self.hold.wait(5)
            progress(asset.size // 2 + 1, asset.size)
        outcome = (self.outcomes.get(asset.name.partition(".")[0]) or ["ok"]).pop(0)
        if outcome != "ok":
            raise FetchError(*(outcome if isinstance(outcome, tuple) else (outcome, "offline")))
        progress(asset.size, asset.size)
        dest.write_bytes(b"x" * asset.size)


def _wait(job: Job, seconds: float = 5) -> Job:
    end = time.monotonic() + seconds
    while job.active() and time.monotonic() < end:
        time.sleep(0.01)
    return job


@pytest.fixture
def job(tmp_path, monkeypatch):
    monkeypatch.setattr(downloads, "SPARE_BYTES", 0)
    return Job("m", "A model", [(_asset(name), tmp_path / name) for name in ("one.gguf", "two.gguf")])


def test_a_download_finishes_and_reports(job):
    done = []
    Downloads(fetch=Fetch(), finished=done.append).start(job)
    _wait(job)
    assert (job.state, job.view()["done_bytes"], job.view()["total_bytes"]) == ("done", 200, 200)
    time.sleep(0.05)
    assert done == [job]


def test_a_dropped_connection_is_tried_again_and_a_wrong_file_is_not(job):
    waits = []
    fetch = Fetch(one=["connection reset", "expected 100 bytes", "ok"], two=[("SHA-256 mismatch", "damaged")])
    Downloads(fetch=fetch, sleep=lambda s: waits.append(job.view()["retrying"])).start(job)
    _wait(job)
    assert fetch.calls == ["one.gguf"] * 3 + ["two.gguf"] and waits and all(waits)
    assert (job.state, job.reason, job.view()["retrying"]) == ("failed", "damaged", False)
    assert "wasn't kept" in job.error


def test_stopping_keeps_the_part_and_a_second_request_joins_the_first(job):
    fetch = Fetch()
    fetch.hold = threading.Event()
    queue = Downloads(fetch=fetch)
    queue.start(job)
    while not fetch.calls:
        time.sleep(0.01)
    assert queue.start(Job("m", "A model", job.files)) is job
    assert queue.cancel("m") and not queue.cancel("other")
    fetch.hold.set()
    assert _wait(job).state == "cancelled" and len(fetch.calls) == 1


def test_a_full_disk_is_said_before_anything_is_fetched(job, monkeypatch):
    monkeypatch.setattr(downloads.shutil, "disk_usage", lambda path: SimpleNamespace(free=150))
    fetch = Fetch()
    Downloads(fetch=fetch).start(job)
    assert _wait(job).state == "failed" and "free space" in job.error and fetch.calls == []
    assert job.reason == "full"


@pytest.mark.parametrize("outcome, reason", [
    (("no route", "offline"), "offline"), (("HTTP 404", "refused"), "refused"), (("odd", "other"), "other")])
def test_a_failure_says_why_in_one_word(job, outcome, reason):
    fetch = Fetch(one=[outcome] * downloads.RETRIES)
    Downloads(fetch=fetch, sleep=lambda s: None).start(job)
    assert _wait(job).view()["reason"] == reason
    assert len(fetch.calls) == (1 if reason == "refused" else downloads.RETRIES)


def test_a_disk_that_fills_up_on_the_way_is_said(job):
    fetch = Fetch()

    def full(*args, **kwargs):
        raise OSError(errno.ENOSPC, "No space left on device")
    fetch.fetch = full
    Downloads(fetch=fetch).start(job)
    assert _wait(job).reason == "full" and "disk is full" in job.error


def test_only_files_already_begun_count_towards_the_space_needed(tmp_path):
    (tmp_path / "one.gguf.partial").write_bytes(b"x" * 40)
    assert downloads._missing_bytes([(_asset("one.gguf"), tmp_path / "one.gguf")]) == 60


# -- the NVIDIA engine ---------------------------------------------------------------------------

def _nvidia(root, version):
    (root / "sys/module/nvidia").mkdir(parents=True, exist_ok=True)
    (root / "sys/module/nvidia/version").write_text(version + "\n")


def test_the_nvidia_engine_is_offered_only_where_it_works(tmp_path):
    assert "No NVIDIA card" in cuda.available(tmp_path, "x86_64")
    _nvidia(tmp_path, "550.90.07")
    assert "570.26 or newer" in cuda.available(tmp_path, "x86_64")
    _nvidia(tmp_path, "580.65.06")
    assert cuda.available(tmp_path, "x86_64") == ""
    assert cuda.available(tmp_path, "aarch64")


NVIDIA = {"libcudart.so.12", "libcublas.so.12", "libcublasLt.so.12"}


def _archive(path, members):
    with tarfile.open(path, "w:gz") as out:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            if data is None:
                info.type, info.linkname = tarfile.SYMTYPE, "/etc/passwd"
            else:
                info.size = len(data)
            out.addfile(info, io.BytesIO(data or b""))
    return path


def test_only_the_server_and_its_libraries_leave_the_nvidia_archives(tmp_path):
    others = ("llama-connect", "ggml-rpc-server", "libggml-rpc.so", "llama-cli", "llama", "libllama-cli-impl.so",
              "llama-server.sh", "bin/llama-server", "libx.so")
    engine = _archive(tmp_path / "a.tar.gz", {f"llama-b1/{name}": b"e" for name in (*cuda._NEEDED, *others)})
    libraries = _archive(tmp_path / "b.tar.gz", {f"cudart/{name}": b"c" for name in (*NVIDIA, "nvidia-smi", "libcuda.so.1")})
    cuda.unpack([engine, libraries], tmp_path / "cuda")
    assert {path.name for path in (tmp_path / "cuda").iterdir()} == cuda._NEEDED | NVIDIA


@pytest.mark.parametrize("lost", ["llama-server", "libggml-cuda.so", "libggml-cpu-haswell.so", "libcublasLt.so.12"])
def test_an_nvidia_archive_without_a_needed_file_is_refused(tmp_path, lost):
    archive = _archive(tmp_path / "a.tar.gz", {f"x/{name}": b"e" for name in (cuda._NEEDED | NVIDIA) - {lost}})
    with pytest.raises(RuntimeError, match="incomplete"):
        cuda.unpack([archive], tmp_path / "p" / "cuda")
    assert not list((tmp_path / "p").iterdir())


@pytest.mark.parametrize("extra", [{"x/../../out": b"o"}, {"x/link": None}])       # outside the folder; a link to elsewhere
def test_a_bad_nvidia_archive_leaves_nothing(tmp_path, extra):
    archive = _archive(tmp_path / "a.tar.gz", {**{f"x/{name}": b"e" for name in cuda._NEEDED | NVIDIA}, **extra})
    with pytest.raises(Exception):
        cuda.unpack([archive], tmp_path / "p" / "cuda")
    assert not list((tmp_path / "p").iterdir()) and not (tmp_path / "out").exists()


# -- routes --------------------------------------------------------------------------------------

@pytest.fixture
def page(tmp_path, monkeypatch):
    here: set[str] = set()
    for name in ("data_dir", "logs_dir", "run_dir", "models_dir"):
        monkeypatch.setattr(layout, name, lambda: tmp_path)
    monkeypatch.setattr(layout, "installed", lambda asset: asset.name in here)
    monkeypatch.setattr(cuda, "server", lambda: None)
    monkeypatch.setattr(devices, "driver_stamp", lambda: [])
    card = devices.Device("Vulkan0", "vulkan", "AMD Radeon RX 1", devices.DISCRETE, 8192, 8000)
    engine = runtime.Runtime(list_devices=lambda server: ([card], ""), read_memory=lambda: Memory(16384, 12000),
                             pressure=lambda: memory.NORMAL)
    monkeypatch.setattr(runtime, "_runtime", engine)
    from service.engine.linux.api import router
    app = FastAPI()
    app.include_router(router)
    return SimpleNamespace(client=TestClient(app), engine=engine, here=here)


def test_the_page_names_one_recommended_model_and_where_it_runs(page):
    body = page.client.get("/engine/linux").json()
    assert [(row["id"], row["recommended"], row["installed"]) for row in body["models"]] == [
        (SMALL, False, False), (LARGE, True, False)]
    assert body["device"]["name"] == "AMD Radeon RX 1" and body["device"]["recommend"] == "local"
    assert [row["kind"] for row in body["devices"]] == ["gpu", "cpu"] and body["local"]


def test_a_computer_too_small_is_sent_to_a_cloud_provider(page, monkeypatch):
    monkeypatch.setattr(page.engine, "_read_memory", lambda: Memory(4096, 3000))
    monkeypatch.setattr(page.engine, "_devices", [])
    body = page.client.get("/engine/linux").json()
    assert not body["local"] and "cloud provider" in body["no_local_reason"]
    assert "This computer has 4.0 GB of memory" in body["no_local_reason"]
    assert body["device"]["recommend"] == "cloud" and body["recommended"] is None


def test_choices_are_saved_and_checked(page):
    body = page.client.post("/engine/linux/choice", json={"model": SMALL, "device": "cpu:CPU"}).json()
    assert {name: body["choice"][name] for name in ("model", "device", "layers", "context")} == \
        {"model": SMALL, "device": "cpu:CPU", "layers": "auto", "context": 0}
    assert body["choice"]["set_in_file"] == []
    body = page.client.post("/engine/linux/choice", json={"layers": 20, "context": 32768}).json()
    assert (body["choice"]["layers"], body["choice"]["context"]) == ("20", 32768)
    for wrong in ({"layers": "most"}, {"layers": -1}, {"layers": "²"}, {"layers": "①"}, {"context": 4096},
                  {"context": "32768"}):
        answer = page.client.post("/engine/linux/choice", json=wrong)
        assert answer.status_code == 422 and "invalid literal" not in answer.text
    assert page.client.post("/engine/linux/choice", json={"model": "../x"}).status_code == 422
    assert page.client.post("/engine/linux/choice", json={}).status_code == 422
    assert page.client.post("/engine/linux/choice", json={"model": ["x"]}).status_code == 422


def test_a_choice_a_full_disk_keeps_from_being_saved_is_undone_and_explained(page, monkeypatch):
    before = page.client.get("/engine/linux").json()["choice"]

    def full(*_args):
        raise OSError(errno.ENOSPC, "No space left on device")
    monkeypatch.setattr(state, "write_private", full)
    answer = page.client.post("/engine/linux/choice", json={"device": "cpu:CPU"})
    assert answer.status_code == 409 and "disk isn't full" in answer.json()["detail"]
    assert page.client.get("/engine/linux").json()["choice"] == before


def test_downloading_takes_the_model_its_picture_reader_and_the_search_and_test_models(page, monkeypatch):
    queued = []
    monkeypatch.setattr(page.engine.downloads, "start", queued.append)
    assert page.client.post("/engine/linux/download", json={"model": SMALL}).status_code == 200
    pinned = layout.lock()
    names = [asset.name for asset, _ in queued[0].files]
    assert names == [pinned.selftest.file.name, pinned.models[0].file.name, pinned.models[0].projector.name,
                     pinned.embedding.file.name]
    assert page.client.post("/engine/linux/download", json={"model": "other"}).status_code == 422


def test_removing_a_model_deletes_only_its_files(page, tmp_path):
    model = layout.lock().models[0]
    (tmp_path / model.file.name).write_bytes(b"x")
    (tmp_path / "mine.gguf").write_bytes(b"x")
    assert page.client.delete(f"/engine/linux/models/{SMALL}").status_code == 200
    assert not (tmp_path / model.file.name).exists() and (tmp_path / "mine.gguf").exists()
    assert page.client.delete("/engine/linux/models/..%2Fmine.gguf").status_code in (404, 422)


def test_downloads_go_on_after_the_step_that_follows_one_fails(tmp_path):
    def broken(job):
        raise OSError("no space")
    queue = Downloads(fetch=Fetch(), finished=broken)
    for name in ("first", "second"):
        asset = _asset(name)
        assert _wait(queue.start(Job(name, name, [(asset, tmp_path / name)]))).state == "done"


def test_a_file_whose_stamp_cannot_be_kept_is_read_once(tmp_path, monkeypatch):
    import hashlib
    fetch, folder = layout.shell("fetch"), tmp_path / "models"
    folder.mkdir()
    (folder / "m.gguf").write_bytes(b"x" * 1000)
    asset = SimpleNamespace(size=1000, sha256=hashlib.sha256(b"x" * 1000).hexdigest(), name="m.gguf")
    reads, real = [], fetch.sha256_file
    monkeypatch.setattr(fetch, "sha256_file", lambda path: (reads.append(path), real(path))[1])
    folder.chmod(0o500)
    try:
        assert all(fetch.verified(folder / "m.gguf", asset) for _ in range(3)) and len(reads) == 1
    finally:
        folder.chmod(0o700)
    (folder / "m.gguf").write_bytes(b"y" * 1000)            # another file is read again
    assert not fetch.verified(folder / "m.gguf", asset)


def test_download_after_stop_carries_on_once_the_stopped_one_has_ended(job):
    fetch = Fetch()
    fetch.hold = threading.Event()
    queue = Downloads(fetch=fetch)
    queue.start(job)
    while not fetch.calls:
        time.sleep(0.01)
    queue.cancel("m")
    again = queue.start(Job("m", "A model", job.files))
    assert again is not job and queue.start(Job("m", "A model", job.files)) is again
    fetch.hold.set()
    assert _wait(again).state == "done" and job.state == "cancelled"


def test_a_model_deleted_while_it_downloads_stops_the_download_first(page, tmp_path, monkeypatch):
    monkeypatch.setattr(downloads, "SPARE_BYTES", 0)
    model = layout.lock().models[0]
    part = tmp_path / (model.file.name + ".partial")
    writing = threading.Event()

    def fetch(asset, dest, *, allowed, progress):
        while True:
            part.write_bytes(b"x")
            writing.set()
            time.sleep(0.02)
            progress(1, asset.size)
    monkeypatch.setattr(page.engine.downloads, "_fetch", SimpleNamespace(fetch=fetch, FetchError=FetchError))
    monkeypatch.setattr(downloads, "_missing_bytes", lambda files: 0)
    assert page.client.post("/engine/linux/download", json={"model": SMALL}).status_code == 200
    assert writing.wait(5)
    body = page.client.delete(f"/engine/linux/models/{SMALL}").json()
    assert [(row["state"], row["error"]) for row in body["downloads"]] == [("cancelled", "")]
    time.sleep(0.1)
    assert not part.exists()


def test_a_model_that_cannot_be_deleted_yet_says_so_in_words(page, tmp_path, monkeypatch):
    import fcntl
    name = layout.lock().models[0].file.name
    (tmp_path / name).write_bytes(b"x")
    with open(tmp_path / (name + ".lock"), "w") as held:            # `harbor setup` in a terminal
        fcntl.flock(held, fcntl.LOCK_EX)
        answer = page.client.delete(f"/engine/linux/models/{SMALL}")
        assert answer.status_code == 409 and "being downloaded" in answer.json()["detail"]
    monkeypatch.setattr(page.engine.downloads, "stop", lambda job_id: False)
    answer = page.client.delete(f"/engine/linux/models/{SMALL}")
    assert answer.status_code == 409 and "still stopping" in answer.json()["detail"]
    assert (tmp_path / name).exists()


@pytest.mark.parametrize("wrong", ["offset", "nothing left"])
def test_a_server_that_cannot_resume_costs_the_part_and_not_the_download(tmp_path, wrong):
    import hashlib
    import urllib.error
    fetch = layout.shell("fetch")
    data = b"x" * 1000
    asset = SimpleNamespace(name="m.gguf", url="https://example.invalid/m", size=1000,
                            sha256=hashlib.sha256(data).hexdigest())
    (tmp_path / "m.gguf.partial").write_bytes(data[:400])

    class Reply(io.BytesIO):
        def __init__(self, status, body, **headers):
            super().__init__(body)
            self.status, self.headers = status, headers

    def server(request, timeout):
        if not request.has_header("Range"):
            return Reply(200, data)
        if wrong == "offset":
            return Reply(206, data, **{"Content-Range": "bytes 0-999/1000"})
        raise urllib.error.HTTPError(asset.url, 416, "Range Not Satisfiable", {}, None)
    get = lambda: fetch.fetch(asset, tmp_path / "m.gguf", allowed=[asset.url], urlopen=server)  # noqa: E731
    with pytest.raises(fetch.FetchError) as caught:
        get()
    assert caught.value.kind == "damaged"
    assert get().read_bytes() == data
