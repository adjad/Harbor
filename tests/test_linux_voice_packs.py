"""The pinned downloads, with a stand-in server: nothing here reaches the internet."""
from __future__ import annotations

import asyncio
import hashlib
import os

import httpx
import pytest

from service.linux.voice import packs

BODY = bytes(range(256)) * 4096


def pack(body=BODY, digest=None):
    return packs.Pack("test-1", (packs.File("a/model.bin", len(BODY), digest or hashlib.sha256(body).hexdigest(),
                                            "https://models.invalid/model.bin"),))


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HARBOR_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(packs, "_SPARE_BYTES", 0)

    async def no_wait(_seconds):
        return None
    real = asyncio.sleep
    monkeypatch.setattr(packs.asyncio, "sleep", lambda s: real(0))


def fetch(serve, made=None, **more):
    async def go():
        download = packs.Download(lambda: made or pack(),
                                  client=lambda: httpx.AsyncClient(transport=httpx.MockTransport(serve),
                                                                   headers=packs._HEADERS), **more)
        assert download.state == "absent"
        await download.get()
        assert download.state == "getting"
        await download.wait()
        return download
    return asyncio.run(go())


def test_a_pack_is_fetched_checked_and_removed(home):
    asked, changes = [], []

    def serve(request):
        asked.append(request)
        return httpx.Response(200, content=BODY)
    download = fetch(serve, changed=lambda: changes.append(1))
    assert download.state == "ready" and pack().path("a/model.bin").read_bytes() == BODY
    assert os.stat(pack().path("a/model.bin")).st_mode & 0o077 == 0
    assert asked[0].headers["user-agent"] == "Harbor" and "cookie" not in asked[0].headers
    asyncio.run(download.remove())
    assert download.state == "absent" and not pack().folder.exists() and len(changes) == 2


def test_a_broken_download_goes_on_from_where_it_was(home):
    ranges = []

    async def half():
        yield BODY[:400_000]
        raise httpx.ReadError("gone")

    def serve(request):
        ranges.append(request.headers.get("range"))
        if len(ranges) == 1:
            return httpx.Response(200, content=half())
        at = int(ranges[-1][6:-1])
        return httpx.Response(206, content=BODY[at:])
    assert fetch(serve).state == "ready"
    assert ranges[0] is None and ranges[1].startswith("bytes=")


def test_a_wrong_file_is_never_kept(home):
    for content in (bytes(len(BODY)), BODY + b"x"):
        download = fetch(lambda request: httpx.Response(200, content=content))
        assert download.state == "failed" and download.problem == packs.WRONG_FILE
        assert not any(path.is_file() for path in pack().folder.rglob("*"))


def test_room_is_needed_only_for_what_is_missing(home, monkeypatch):
    made = pack()
    whole = sum(file.size for file in made.files)
    target = made.path(made.files[0].name)
    target.parent.mkdir(parents=True)
    target.with_name(target.name + ".part").write_bytes(b"x" * (made.files[0].size - 1))
    monkeypatch.setattr(packs, "_SPARE_BYTES", 0)
    monkeypatch.setattr(packs.shutil, "disk_usage",
                        lambda _path: type("Disk", (), {"free": whole - made.files[0].size + 1}))
    packs._make_room(made)
    target.with_name(target.name + ".part").unlink()
    with pytest.raises(packs.DownloadError):
        packs._make_room(made)


def test_no_network_and_no_room_are_said_plainly(home, monkeypatch):
    def serve(request):
        raise httpx.ConnectError("no route")
    assert fetch(serve).problem == packs.NO_NETWORK
    monkeypatch.setattr(packs, "_SPARE_BYTES", 1 << 60)
    assert fetch(serve).problem == packs.NO_ROOM


def test_a_shared_folder_keeps_other_files(home):
    made = packs.Pack("ocr", (packs.File("eng.traineddata", 3, hashlib.sha256(b"abc").hexdigest(),
                                         "https://models.invalid/eng"),), shared_folder=True)
    fetch(lambda request: httpx.Response(200, content=b"abc"), made)
    (made.folder / "deu.traineddata").write_bytes(b"mine")
    packs._remove(made)
    assert [path.name for path in made.folder.iterdir()] == ["deu.traineddata"]



@pytest.mark.parametrize("hops, gets", [
    (["https://cdn.models.invalid/x", "https://cdn2.models.invalid/y"], True),
    (["http://cdn.models.invalid/x"], False), (["https://cdn.models.invalid/x", "http://plain.invalid/y"], False)])
def test_each_redirect_is_looked_at_before_it_is_followed(home, hops, gets):
    chain = ["https://models.invalid/model.bin", *hops]
    asked = []

    def serve(request):
        asked.append(str(request.url))
        at = chain.index(str(request.url))
        if at + 1 < len(chain):
            return httpx.Response(302, headers={"location": chain[at + 1]})
        return httpx.Response(200, content=BODY)
    download = fetch(serve)
    assert (download.state == "ready") is gets
    assert not any(url.startswith("http:") for url in asked)        # a plain address is never asked
    if gets:
        assert asked == chain


def test_endless_redirects_end(home):
    asked = []

    def serve(request):
        asked.append(1)
        return httpx.Response(302, headers={"location": f"/again{len(asked)}"})
    assert fetch(serve).state == "failed" and len(asked) == packs._HOPS * packs._TRIES
