"""engine.lock.json validation and the pinned, resumable download (no network)."""
from __future__ import annotations

import copy
import fcntl
import hashlib
import io
import json
import os
import sys
import threading
import urllib.error
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "linux"))
from harbor_shell import fetch, lock  # noqa: E402

LOCK_PATH = ROOT / "linux" / "engine.lock.json"


def _doc() -> dict:
    return json.loads(LOCK_PATH.read_text())


def test_repository_lock_is_valid_and_matches_the_contract():
    pinned = lock.load(LOCK_PATH)
    assert pinned.model_id == "gemma-4-E2B-it-qat-q4_0"
    assert pinned.model_context == 16384
    model = pinned.model_asset()
    assert model.url == ("https://huggingface.co/google/gemma-4-E2B-it-qat-q4_0-gguf/resolve/"
                         "675cff42a74c774d6cb76f76d8eacb49b48c9b93/gemma-4-E2B_q4_0-it.gguf")
    assert model.size == 3349516256
    engine = pinned.engine_asset("x86_64")
    assert engine.url == ("https://github.com/ggml-org/llama.cpp/releases/download/b12977/"
                          "llama-b12977-bin-ubuntu-vulkan-x64.tar.gz")
    assert engine.size == 36505403
    python = pinned.python_asset("aarch64")
    assert "%2B" in python.url and "+" not in python.url
    # Two chat models with their picture readers, the search and test models, two engines, two
    # Pythons and the NVIDIA engine's two files: nothing else can ever be downloaded.
    assert len(pinned.allowed_urls()) == 12
    assert [model.id for model in pinned.models] == ["gemma-4-E2B-it-qat-q4_0", "gemma-4-E4B-it-qat-q4_0"]
    assert all(model.projector for model in pinned.models)
    assert len(pinned.cuda_assets("x86_64")) == 2 and pinned.cuda_assets("aarch64") == ()


def test_setup_assets_includes_chat_projector_and_embedding():
    pinned = lock.load(LOCK_PATH)
    default_assets = pinned.setup_assets()
    assert [a.name for a in default_assets] == [
        "gemma-4-E2B_q4_0-it.gguf",
        "gemma-4-E2B-it-mmproj.gguf",
        "Qwen3-Embedding-0.6B-Q8_0.gguf",
    ]
    e4b_assets = pinned.setup_assets("gemma-4-E4B-it-qat-q4_0")
    assert [a.name for a in e4b_assets] == [
        "gemma-4-E4B_q4_0-it.gguf",
        "gemma-4-E4B-it-mmproj.gguf",
        "Qwen3-Embedding-0.6B-Q8_0.gguf",
    ]
    no_embed = pinned.setup_assets(include_embedding=False)
    assert [a.name for a in no_embed] == ["gemma-4-E2B_q4_0-it.gguf", "gemma-4-E2B-it-mmproj.gguf"]
    with pytest.raises(lock.LockError, match="unknown model"):
        pinned.setup_assets("no-such-model")


@pytest.mark.parametrize("mutate", [
    lambda d: d["models"][0].__setitem__("sha256", "TODO"),
    lambda d: d["engine"]["assets"]["x86_64"].__setitem__("sha256", "TODO-compute-after-download"),
    lambda d: d["python"]["assets"]["aarch64"].__setitem__("size", 0),
    lambda d: d["engine"]["assets"]["x86_64"].__setitem__("size", "36505403"),
    lambda d: d["engine"].__setitem__("base_url", "http://github.com/ggml-org/llama.cpp/releases/download/b12977/"),
    lambda d: d["engine"].__setitem__("base_url", "https://example.org/ggml-org/llama.cpp/releases/download/b12977/"),
    lambda d: d["python"].__setitem__("base_url",
                                      "https://github.com/someone/python-build-standalone/releases/download/20261201/"),
    lambda d: d["engine"]["assets"].pop("aarch64"),
    lambda d: d["engine"]["assets"]["x86_64"].__setitem__("name", "../llama-server"),
    lambda d: d["models"][1].__setitem__("revision", "main"),
    lambda d: d["models"][0].__setitem__("extra", 1),
    lambda d: d["models"][0]["projector"].__setitem__("sha256", "0"),
    lambda d: d["models"].append(d["models"][0]),
    lambda d: d.__setitem__("models", []),
    lambda d: d.pop("embedding"),
    lambda d: d["selftest"].__setitem__("repo", "../elsewhere"),
    lambda d: d["engine"]["cuda"]["assets"]["x86_64"][0].__setitem__("name", "../x.tar.gz"),
    lambda d: d["engine"]["cuda"].__setitem__("min_driver", "new"),
    lambda d: d["python"].__setitem__("version", "3.12.9"),
    lambda d: d.__setitem__("schema", 1),
])
def test_invalid_lock_is_refused(mutate):
    doc = copy.deepcopy(_doc())
    mutate(doc)
    with pytest.raises(lock.LockError):
        lock.validate(doc)


def test_unreadable_lock(tmp_path):
    (tmp_path / "engine.lock.json").write_text("{")
    with pytest.raises(lock.LockError):
        lock.load(tmp_path / "engine.lock.json")


def test_host_arch_names():
    assert lock.host_arch("x86_64") == lock.host_arch("AMD64") == "x86_64"
    assert lock.host_arch("aarch64") == lock.host_arch("arm64") == "aarch64"
    with pytest.raises(lock.LockError):
        lock.host_arch("riscv64")


# -- fetch --------------------------------------------------------------------------------------

PAYLOAD = b"invented model bytes " * 1000
URL = "https://huggingface.co/example/model/resolve/0000000000000000000000000000000000000000/m.gguf"


def _asset(payload: bytes = PAYLOAD) -> lock.Asset:
    return lock.Asset("m.gguf", len(PAYLOAD), hashlib.sha256(payload).hexdigest(), URL)


class _Response(io.BytesIO):
    def __init__(self, body: bytes, status: int = 200, headers: dict | None = None):
        super().__init__(body)
        self.status = status
        self.headers = headers or {}


class _Server:
    """A fake urlopen that honours Range like a real host."""

    def __init__(self, body: bytes, *, ranges: bool = True):
        self.body, self.ranges, self.requests = body, ranges, []

    def __call__(self, request, timeout):
        self.requests.append(dict(request.header_items()))
        wanted = request.get_header("Range")
        if wanted and self.ranges:
            start = int(wanted.split("=")[1].rstrip("-"))
            return _Response(self.body[start:], 206, {"Content-Range": f"bytes {start}-{len(self.body) - 1}/*"})
        return _Response(self.body)


def test_fetch_refuses_a_url_the_lock_does_not_name(tmp_path):
    with pytest.raises(fetch.FetchError, match="does not name"):
        fetch.fetch(_asset(), tmp_path / "m.gguf", allowed=set(), urlopen=_Server(PAYLOAD))
    assert not list(tmp_path.iterdir())


def test_fetch_repository_lock_refuses_other_urls(tmp_path):
    pinned = lock.load(LOCK_PATH)
    stranger = lock.Asset("x.gguf", 1, "0" * 64, "https://huggingface.co/other/repo/resolve/main/x.gguf")
    with pytest.raises(fetch.FetchError):
        fetch.fetch(stranger, tmp_path / "x.gguf", allowed=pinned.allowed_urls(), urlopen=_Server(b"x"))


def test_fetch_downloads_verifies_and_stamps(tmp_path):
    dest = tmp_path / "models" / "m.gguf"
    server = _Server(PAYLOAD)
    fetch.fetch(_asset(), dest, allowed={URL}, urlopen=server)
    assert dest.read_bytes() == PAYLOAD
    assert not (tmp_path / "models" / "m.gguf.partial").exists()
    assert fetch.verified(dest, _asset())
    # Already in place: no second request.
    fetch.fetch(_asset(), dest, allowed={URL}, urlopen=server)
    assert len(server.requests) == 1


def test_fetch_resumes_a_partial_download(tmp_path):
    dest = tmp_path / "m.gguf"
    (tmp_path / "m.gguf.partial").write_bytes(PAYLOAD[:5000])
    server = _Server(PAYLOAD)
    fetch.fetch(_asset(), dest, allowed={URL}, urlopen=server)
    assert server.requests[0]["Range"] == "bytes=5000-"
    assert dest.read_bytes() == PAYLOAD


def test_fetch_restarts_when_the_server_ignores_range(tmp_path):
    dest = tmp_path / "m.gguf"
    (tmp_path / "m.gguf.partial").write_bytes(b"x" * 5000)
    fetch.fetch(_asset(), dest, allowed={URL}, urlopen=_Server(PAYLOAD, ranges=False))
    assert dest.read_bytes() == PAYLOAD


def test_fetch_checksum_mismatch_deletes_the_download(tmp_path):
    dest = tmp_path / "m.gguf"
    tampered = PAYLOAD[:-1] + b"!"
    with pytest.raises(fetch.FetchError, match="SHA-256 mismatch"):
        fetch.fetch(_asset(), dest, allowed={URL}, urlopen=_Server(tampered))
    assert not dest.exists() and not (tmp_path / "m.gguf.partial").exists()


def test_fetch_refuses_more_bytes_than_pinned(tmp_path):
    with pytest.raises(fetch.FetchError, match="more data"):
        fetch.fetch(_asset(), tmp_path / "m.gguf", allowed={URL}, urlopen=_Server(PAYLOAD + b"extra"))
    assert not (tmp_path / "m.gguf.partial").exists()


def test_fetch_short_download_fails_and_keeps_partial_for_resume(tmp_path):
    with pytest.raises(fetch.FetchError, match="expected"):
        fetch.fetch(_asset(), tmp_path / "m.gguf", allowed={URL}, urlopen=_Server(PAYLOAD[:100]))
    assert (tmp_path / "m.gguf.partial").stat().st_size == 100
    fetch.fetch(_asset(), tmp_path / "m.gguf", allowed={URL}, urlopen=_Server(PAYLOAD))
    assert (tmp_path / "m.gguf").read_bytes() == PAYLOAD


def test_fetch_http_error(tmp_path):
    def refuse(request, timeout):
        raise urllib.error.HTTPError(request.full_url, 404, "Not Found", {}, None)
    with pytest.raises(fetch.FetchError, match="HTTP 404"):
        fetch.fetch(_asset(), tmp_path / "m.gguf", allowed={URL}, urlopen=refuse)


def test_verified_rehashes_when_the_file_changes(tmp_path):
    dest = tmp_path / "m.gguf"
    fetch.fetch(_asset(), dest, allowed={URL}, urlopen=_Server(PAYLOAD))
    stamp = dest.stat()
    dest.write_bytes(PAYLOAD[:-1] + b"?")      # same size, new content
    os.utime(dest, ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 1_000_000_000))
    assert not fetch.verified(dest, _asset())


def test_a_model_in_a_folder_harbor_cannot_write_to_is_read_once(tmp_path, monkeypatch):
    """No stamp can be left there, and this check runs before every start of the engine."""
    dest, read, real = tmp_path / "m.gguf", [], fetch.sha256_file
    dest.write_bytes(PAYLOAD)
    monkeypatch.setattr(fetch, "_stamp_path", lambda path: tmp_path / "missing" / "stamp")
    monkeypatch.setattr(fetch, "sha256_file", lambda path: read.append(path) or real(path))
    assert fetch.verified(dest, _asset()) and fetch.verified(dest, _asset())
    assert len(read) == 1 and not fetch.stamped(dest, _asset())


def test_redirects_to_plain_http_are_refused():
    handler = fetch._HttpsOnlyRedirects()
    with pytest.raises(fetch.FetchError):
        handler.redirect_request(None, None, 302, "Found", {}, "http://cdn.example/m.gguf")


class _SlowResponse(_Response):
    """Holds back the body until `release` is set, so a second fetch overlaps this one."""

    def __init__(self, body: bytes, release, **kw):
        super().__init__(body, **kw)
        self.release = release

    def read(self, *args):
        self.release.wait(30)       # only a guard against a hang; the waiter normally sets it
        return super().read(*args)


class _SlowServer(_Server):
    def __init__(self, body: bytes, release):
        super().__init__(body)
        self.release, self.served = release, 0
        self.started = threading.Event()

    def __call__(self, request, timeout):
        response = super().__call__(request, timeout)
        self.started.set()
        self.served += len(response.getvalue())
        return _SlowResponse(response.getvalue(), self.release, status=response.status,
                             headers=response.headers)


def test_two_fetches_of_one_file_download_it_once(tmp_path):
    dest = tmp_path / "models" / "m.gguf"
    release = threading.Event()
    server = _SlowServer(PAYLOAD, release)
    results, errors, waits = {}, [], []

    def run(name, waiting=None):
        try:
            results[name] = fetch.fetch(_asset(), dest, allowed={URL}, urlopen=server, waiting=waiting)
        except Exception as error:      # noqa: BLE001  (reported by the assertions below)
            errors.append(error)

    first = threading.Thread(target=run, args=("first",))
    first.start()
    assert server.started.wait(5)
    # The second fetch starts while the first is mid-download; the body is released
    # only once the second says it is waiting (or after 30 s, so a broken lock cannot hang).
    second = threading.Thread(target=run, args=("second", lambda: (waits.append(1), release.set())))
    second.start()
    first.join(60)
    second.join(60)
    assert not errors
    assert results == {"first": dest, "second": dest}
    assert waits == [1]
    assert dest.read_bytes() == PAYLOAD and fetch.verified(dest, _asset(), full=True)
    assert not (tmp_path / "models" / "m.gguf.partial").exists()
    assert len(server.requests) == 1 and server.served == len(PAYLOAD)


def test_a_lock_left_by_a_finished_or_crashed_run_does_not_block(tmp_path):
    dest = tmp_path / "m.gguf"
    fd = os.open(tmp_path / "m.gguf.lock", os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)
    os.close(fd)            # what the kernel does when the holder exits
    waits = []
    fetch.fetch(_asset(), dest, allowed={URL}, urlopen=_Server(PAYLOAD), waiting=lambda: waits.append(1))
    assert dest.read_bytes() == PAYLOAD and waits == []
