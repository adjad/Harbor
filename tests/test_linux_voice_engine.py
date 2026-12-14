"""The speech process, with a stand-in model. The pinned downloads are tested in test_linux_voice_packs.py."""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time

import pytest

from service.linux.voice import engine, models, worker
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


# --- what the speech process gets --------------------------------------------------------------

def test_the_speech_process_gets_no_keys_proxies_or_python_settings(monkeypatch):
    """Only the locale passes, from the helpers' cleaned environment. Every locale variable is
    set here, because a runner may set any of them (the Mac's sets LC_ALL)."""
    for name, value in {"HARBOR_API_KEY": "invented-key", "HTTPS_PROXY": "http://proxy.invalid:1",
                        "PYTHONPATH": "/somewhere/else", "PYTHONSTARTUP": "/somewhere/start.py",
                        "LD_PRELOAD": "/somewhere/lib.so", "LANG": "en_GB.UTF-8", "LC_ALL": "en_GB.UTF-8",
                        "LC_CTYPE": "de_DE.UTF-8", "LANGUAGE": "de", "TMPDIR": "/tmp/somewhere",
                        "HOME": "/home/sam", "DISPLAY": ":0", "XAUTHORITY": "/home/sam/.Xauthority",
                        "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/4242/hb-invented-bus"}.items():
        monkeypatch.setenv(name, value)
    assert engine._environment() == {"PATH": "/usr/bin:/bin", "OMP_WAIT_POLICY": "PASSIVE", "LANG": "en_GB.UTF-8",
                                     "LC_ALL": "en_GB.UTF-8", "LC_CTYPE": "de_DE.UTF-8"}
    for name in engine._LOCALE:
        monkeypatch.delenv(name)
    assert engine._environment() == {"PATH": "/usr/bin:/bin", "OMP_WAIT_POLICY": "PASSIVE"}
    command = Engine("hearing")._command
    assert command[0] == sys.executable and "-I" in command and command.index("-I") < command.index("-c")


def _order(command) -> dict:
    """What the sandbox's helper is handed: the rules and the command."""
    return json.loads(os.pread(command.order.fileno(), 1 << 20, 0))


def test_the_speech_process_runs_in_the_sandbox_with_no_network(monkeypatch, tmp_path):
    from service import hostplatform
    from service.linux import sandbox
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setattr(sandbox, "_found", sandbox.Form("landlock", "/usr/bin/bwrap", True, False))
    pack = tmp_path / "home" / "models" / "kokoro-v1"
    model = {"kind": "kokoro", "model": str(pack / "model.onnx"), "lexicons": {"us": str(pack / "lexicon-us-en.txt")}}
    argv = [sys.executable, "-I", "-B", "-c", "pass"]
    command, given, bare = engine._launch(argv, model)
    assert isinstance(command, sandbox.Command) and given == command.given and not bare
    policy = _order(command)["policy"]
    assert policy["net"] == "none" and policy["write"] == [] and policy["work"] == [] and policy["view"] == "empty"
    assert os.path.realpath(pack) in policy["give"] and str(tmp_path / "home") not in policy["give"]
    assert policy["cpu"] == 0 and policy["memory"] > 0
    assert _order(command)["argv"] == argv


@pytest.fixture
def no_sandbox(monkeypatch):
    """Linux where no form of the sandbox works; each check takes a while, as a real one can."""
    from service import hostplatform
    from service.linux import sandbox
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)

    def none_here():
        time.sleep(0.4)
        raise sandbox.Unavailable(sandbox.NOT_HERE)
    monkeypatch.setattr(sandbox, "_form", none_here)
    monkeypatch.setattr(sandbox, "_found", None)
    monkeypatch.setattr(sandbox, "_checked_at", None)        # still checking, as far as anyone knows


def _started(name: str) -> Engine:
    """An engine as the service makes it, but that starts the stand-in model."""
    made = Engine(name)
    made._command = [sys.executable, "-I", "-B", "-c", STANDIN]
    return made


def test_without_a_sandbox_each_process_says_so_for_itself(no_sandbox, monkeypatch):
    """Hearing that runs bare is said even after speaking started, and the other way round."""
    from service.linux.features import voice as feature
    hearing, speaking = _started("hearing"), _started("speaking")
    monkeypatch.setattr(engine, "ears", hearing)
    monkeypatch.setattr(engine, "mouth", speaking)

    async def work():
        try:
            await hearing.warm(EARS)
            assert engine.unsealed() == {"hearing": engine.NOT_SEALED["hearing"], "speaking": ""}
            monkeypatch.setattr(engine, "_launch", lambda argv, model: (argv, {}, False))   # sealed this time
            await speaking.warm(MOUTH)
        finally:
            await hearing.close()
            await speaking.close()
    asyncio.run(work())
    assert engine.unsealed() == {"hearing": engine.NOT_SEALED["hearing"], "speaking": ""}
    rows = {name: (state, text) for name, state, text in feature.doctor()}
    assert rows["hearing sandbox"] == ("limited", engine.NOT_SEALED["hearing"])
    assert rows["speaking sandbox"][1] != engine.NOT_SEALED["speaking"]


@pytest.mark.parametrize("sandboxed", [True, False], ids=["sandbox", "no-sandbox"])
@pytest.mark.parametrize("where", ["home", "keyrings", "harbor-passwords"])
def test_a_model_in_a_folder_the_sandbox_refuses_is_never_started(monkeypatch, tmp_path, sandboxed, where):
    """Not in the sandbox, and not without it either: the person is told it can't be used."""
    from service import hostplatform
    from service.linux import sandbox
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    if sandboxed:
        monkeypatch.setattr(sandbox, "_found", sandbox.Form("landlock", "/usr/bin/bwrap", True, False))
    else:
        monkeypatch.setattr(sandbox, "_form", lambda: (_ for _ in ()).throw(sandbox.Unavailable(sandbox.NOT_HERE)))
    folder = {"home": home, "keyrings": home / ".local" / "share" / "keyrings",
              "harbor-passwords": home / ".local" / "share" / "harbor"}[where]
    model = {"kind": "kokoro", "model": str(folder / "model.onnx")}
    with pytest.raises(engine.VoiceFailed) as refused:
        engine._launch([sys.executable, "-I", "-B", "-c", "pass"], model)
    assert str(refused.value) == engine.REFUSED

    started = []

    async def spawn(*argv, **_):
        started.append(argv)
        raise AssertionError("started")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    made = Engine("speaking")

    async def work():
        with pytest.raises(engine.VoiceFailed):
            await made.warm(model)
    asyncio.run(work())
    assert not started and not made.loaded and not made.bare


@pytest.fixture
def jailed(monkeypatch, tmp_path):
    """Linux with a working sandbox and an invented home; the home folder."""
    from service import hostplatform
    from service.linux import sandbox
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setattr(sandbox, "_found", sandbox.Form("landlock", "/usr/bin/bwrap", True, False))
    return home


def test_a_link_that_leads_into_home_is_refused(jailed, tmp_path):
    """The folder is judged where it really is, not where the link says."""
    link = tmp_path / "models-elsewhere"
    link.symlink_to(jailed, target_is_directory=True)
    with pytest.raises(engine.VoiceFailed) as refused:
        engine._launch([sys.executable, "-I", "-B", "-c", "pass"], {"kind": "kokoro", "model": str(link / "model.onnx")})
    assert str(refused.value) == engine.REFUSED


def test_a_model_in_an_ordinary_folder_runs_in_the_sandbox(jailed):
    """The other side of the rule: a models folder of another program's is given, read only."""
    folder = jailed / ".local" / "share" / "other" / "models"
    folder.mkdir(parents=True)
    command, given, bare = engine._launch([sys.executable, "-I", "-B", "-c", "pass"],
                                          {"kind": "kokoro", "model": str(folder / "model.onnx")})
    policy = _order(command)["policy"]
    assert not bare and given == command.given and os.path.realpath(folder) in policy["give"]
    assert policy["write"] == [] and policy["net"] == "none"


def test_checking_the_sandbox_never_holds_up_the_service(no_sandbox):
    """The check runs in a thread: everything else on the event loop goes on meanwhile."""
    made = _started("hearing")

    async def work():
        ticks = 0

        async def tick():
            nonlocal ticks
            while True:
                await asyncio.sleep(0.02)
                ticks += 1
        ticking = asyncio.create_task(tick())
        try:
            await made.warm(EARS)
        finally:
            ticking.cancel()
            await made.close()
        return ticks
    assert asyncio.run(work()) >= 10 and made.bare


def test_a_speech_process_is_started_the_way_launch_says(monkeypatch):
    """The engine starts what _launch gives it, with what it hands over, for its model."""
    asked = []

    def launch(argv, model):
        asked.append((argv[:3], model))
        return [sys.executable, "-I", "-B", "-c", STANDIN], {}, False
    monkeypatch.setattr(engine, "_launch", launch)

    async def work():
        made = Engine("speaking")
        try:
            await made.warm(MOUTH)
            return made.loaded
        finally:
            await made.close()
    assert asyncio.run(work()) and asked == [([sys.executable, "-I", "-B"], MOUTH)]
