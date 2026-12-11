"""The speech process (with a stand-in model), and the pinned downloads (with a stand-in server)."""
from __future__ import annotations

import asyncio
import hashlib
import os
import sys

import httpx
import pytest

from service.linux.voice import engine, models, packs, worker
from service.linux.voice.engine import Engine, VoiceFailed

ROOT = engine._ROOT
STANDIN = f"""
import sys, time; sys.path.insert(0, {ROOT!r})
from service.linux.voice import worker
class Ears:
    def __init__(self, model):
        if model.get("broken"): raise RuntimeError("secret words")
    def begin(self): return []
    def take(self, heard, pcm, live=True): heard.append(len(pcm)); return str(sum(heard))
    def finish(self, heard): return "total " + str(sum(heard))
class Mouth:
    rate = 24000
    def __init__(self, model): pass
    def say(self, sentence, voice, speed):
        if sentence == "crash": import os; os._exit(3)
        print("noise from a library")
        time.sleep(0.05); return bytes(60000)
worker.BUILDERS.update(ears=Ears, mouth=Mouth)
worker.main()
"""
EARS, MOUTH = {"kind": "ears"}, {"kind": "mouth"}


def run(work):
    async def go():
        made = Engine("test", command=[sys.executable, "-I", "-B", "-c", STANDIN], idle_s=0.3)
        try:
            return await asyncio.wait_for(work(made), 30)
        finally:
            await made.close()
    return asyncio.run(go())


def test_words_arrive_while_the_person_talks():
    async def work(ears):
        async with ears.open(EARS) as job:
            await job.send({"op": "listen"})
            await job.sound(bytes(640))
            first = await job.read()
            await job.sound(bytes(640))
            await job.send({"op": "end"})
            seen = [first]
            while not job.over:
                seen.append(await job.read())
            return seen
    assert run(work) == [{"partial": "640"}, {"partial": "1280"}, {"final": "total 1280"}]


def test_one_clip_and_the_same_process_again():
    async def work(ears):
        pids = []
        for _ in range(2):
            async with ears.open(EARS) as job:
                await job.send({"op": "hear"})
                await job.sound(bytes(10))
                assert await job.read() == {"final": "total 10"}
            pids.append(ears._process.pid)
        return pids
    first, second = run(work)
    assert first == second


def test_stopping_early_ends_speech_and_keeps_the_process():
    async def work(mouth):
        async with mouth.open(MOUTH) as job:
            assert job.rate == 24000
            await job.send({"op": "speak", "sentences": ["a"] * 200, "voice": {}, "speed": 1})
            assert len(await job.read()) == 48000
        assert mouth.loaded
        async with mouth.open(MOUTH) as job:
            await job.send({"op": "speak", "sentences": ["a"], "voice": {}, "speed": 1})
            return [len(await job.read()), len(await job.read()), await job.read()]
    assert run(work) == [48000, 12000, {"end": True}]


def test_a_crash_is_a_failure_and_the_next_job_works():
    async def work(mouth):
        with pytest.raises(VoiceFailed):
            async with mouth.open(MOUTH) as job:
                await job.send({"op": "speak", "sentences": ["crash"], "voice": {}, "speed": 1})
                await job.read()
        assert not mouth.loaded
        async with mouth.open(MOUTH) as job:
            await job.send({"op": "speak", "sentences": [], "voice": {}, "speed": 1})
            return await job.read()
    assert run(work) == {"end": True}


def test_a_model_that_will_not_load_says_only_what_kind_of_error():
    async def work(ears):
        with pytest.raises(VoiceFailed) as failed:
            await ears.warm(EARS | {"broken": True})
        assert not ears.loaded
        return str(failed.value)
    assert run(work) == "RuntimeError"


def test_the_process_ends_when_idle():
    async def work(ears):
        await ears.warm(EARS)
        process = ears._process
        await asyncio.wait_for(process.wait(), 5)
        assert not ears.loaded
    run(work)


def test_a_job_cancelled_over_and_over_never_spoils_the_next():
    """A web request that goes away is cancelled again on every turn of the event loop."""
    async def work(mouth):
        async def speak():
            async with mouth.open(MOUTH) as job:
                await job.send({"op": "speak", "sentences": ["a"] * 500, "voice": {}, "speed": 1})
                while True:
                    await job.read()
        task = asyncio.create_task(speak())
        await asyncio.sleep(0.5)
        process = mouth._process
        while not task.done():
            task.cancel()
            await asyncio.sleep(0)
        async with mouth.open(MOUTH) as job:
            await job.send({"op": "speak", "sentences": ["a"], "voice": {}, "speed": 1})
            seen = [len(await job.read()), len(await job.read()), await job.read()]
        return seen, mouth._process is process
    assert run(work) == ([48000, 12000, {"end": True}], True)


def test_cancelling_a_job_leaves_no_job_behind():
    async def work(mouth):
        async def speak():
            async with mouth.open(MOUTH) as job:
                await job.send({"op": "speak", "sentences": ["a"] * 500, "voice": {}, "speed": 1})
                while True:
                    await job.read()
        task = asyncio.create_task(speak())
        await asyncio.sleep(0.5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not mouth.busy
        async with mouth.open(MOUTH) as job:
            await job.send({"op": "speak", "sentences": [], "voice": {}, "speed": 1})
            assert await job.read() == {"end": True}
    run(work)


# --- downloads ----------------------------------------------------------------------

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


# --- a model that hears whole clips, heard again while the person talks ----------------------

class FakeRecognizer:
    """One word for each second of sound, and a record of how much it was given."""

    def __init__(self):
        self.given = []

    def create_stream(self):
        outer = self

        class Stream:
            def accept_waveform(self, _rate, samples):
                outer.given.append(len(samples) / 16000)
                self.result = type("Result", (), {"text": " ".join(["word"] * round(len(samples) / 16000))})
        return Stream()

    def decode_stream(self, _stream):
        return None


def whole_ears(recognizer, moonshine=False):
    ears = object.__new__(worker.WholeEars)
    ears._recognizer, ears._moonshine = recognizer, moonshine
    return ears


def test_words_appear_while_the_person_talks():
    recognizer = FakeRecognizer()
    ears = whole_ears(recognizer)
    clip = ears.begin()
    shown = [ears.take(clip, bytes(3200)) for _ in range(30)]          # 3 s, a tenth at a time
    assert shown[0] == "" and shown[-1] == "word word word"
    assert len(recognizer.given) == 5                                   # every 0.6 s, not every piece
    assert ears.finish(clip) == "word word word"


def test_a_long_recording_is_heard_in_windows_and_only_once():
    recognizer = FakeRecognizer()
    ears = whole_ears(recognizer)
    clip = ears.begin()
    ears.take(clip, bytes(60 * 32000), live=False)
    words = ears.finish(clip)
    assert abs(len(words.split()) - 60) <= 1 and max(recognizer.given) <= ears.WINDOW_S
    assert abs(sum(recognizer.given) - 60) < 0.01


def test_what_no_one_said_is_dropped():
    class Says(FakeRecognizer):
        def __init__(self, text):
            super().__init__()
            self.text = text

        def decode_stream(self, stream):
            stream.result.text = self.text
    for said, heard in (("1. Move the review.", "Move the review."), ("♪♪♪", ""), ("15% of $80", "15% of $80")):
        ears = whole_ears(Says(said), moonshine=True)
        clip = ears.begin()
        ears.take(clip, bytes(32000), live=False)
        assert ears.finish(clip) == heard


@pytest.mark.parametrize("computer, pack, kind", [
    ("en_GB", models.ENGLISH, "moonshine"), ("de_AT", models.EUROPEAN, "nemo"),
    ("ja_JP", models.ENGLISH, "moonshine"), (None, models.ENGLISH, "moonshine")])
def test_the_speech_model_fits_the_computers_language(monkeypatch, computer, pack, kind):
    monkeypatch.setattr(models.locale, "getlocale", lambda: (computer, "UTF-8"))
    assert models.ears_pack() is pack and models.EARS_DOWNLOAD.pack is pack
    asked = models.ears()
    assert asked["kind"] == kind and {name for name in ("encoder", "decoder", "tokens")} <= asked.keys()
    assert ("joiner" in asked) is (kind == "nemo")


def test_the_european_model_is_credited_where_it_is_offered(monkeypatch):
    from service.linux.voice import downloads
    offered = {}
    page = type(sys)("service.setup.extras")
    page.Extra = lambda **entry: offered.__setitem__(entry["id"], entry)
    page.Status, page.register = None, lambda _entry: None
    monkeypatch.setitem(sys.modules, "service.setup.extras", page)
    for pack, credited in ((models.EUROPEAN, True), (models.ENGLISH, False)):
        monkeypatch.setattr(models, "ears_pack", lambda: pack)
        downloads.register()
        assert ("NVIDIA" in offered["speech"]["detail"] and "CC BY 4.0" in offered["speech"]["detail"]) is credited
