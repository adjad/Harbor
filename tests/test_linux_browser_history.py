"""Browser history on Linux: the reader, its switch, its routes and its feature file.

Every history file here is a small SQLite database built in tmp_path with invented pages.
HOME and every config variable point at tmp_path, so no real browser profile (and nothing
under ~/.moe) is ever opened. The platform is pinned to the Mac in tests, so IS_LINUX is
patched where a test needs Linux.
"""
from __future__ import annotations

import asyncio
import importlib
import importlib.util
import json
import os
import sqlite3
import sys
import threading
import time
import types
from pathlib import Path

import pytest

from service import hostplatform
from service.browser import history_api, history_reader as R
from service.tools import browser_history_tools as REAL_TOOLS, cache_store
from service.tools.registry import REGISTRY

NOW = 1_900_000_000.0
DAY = 86400


# -- fixtures --------------------------------------------------------------------------------

@pytest.fixture
def box(tmp_path, monkeypatch):
    """A fake home, config folder, Harbor folder and temp folder; Linux tools with a clean cache."""
    home = tmp_path / "home"
    (tmp_path / "tmp").mkdir()
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.delenv("CHROME_CONFIG_HOME", raising=False)
    monkeypatch.setenv("HARBOR_HOME", str(tmp_path / "moe"))
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path / "tmp"))
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setattr(hostplatform, "IS_MACOS", False)
    monkeypatch.setattr(cache_store, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setitem(REGISTRY, "search_browser_history", REGISTRY["search_browser_history"])
    spec = importlib.util.spec_from_file_location("bh_linux_probe", REAL_TOOLS.__file__)
    tools = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tools)
    monkeypatch.setattr(R, "_tools", lambda: tools)
    for name, value in dict(_enabled=None, _generation=0, _revision=0, _reading=False, _again=False,
                            _wake=None).items():
        monkeypatch.setattr(R, name, value)
    monkeypatch.setattr(R, "_last", {})
    monkeypatch.setattr(R, "_listeners", [])
    # Harbor's own window, and a model on the person's own devices: set by hand, as the card's socket and
    # the agent loop would. Tests of the refusals change these.
    window = {"proven": True}
    monkeypatch.setattr("service.harbor_reset.caller_is_shell", lambda request: window["proven"])
    from service.memory.retrieval import mail_facts_allowed
    token = mail_facts_allowed.set(True)
    yield types.SimpleNamespace(home=home, tmp=tmp_path, tools=tools, config=home / ".config", window=window)
    mail_facts_allowed.reset(token)


def chromium_time(epoch):
    return int((epoch + 11_644_473_600) * 1_000_000)


def chromium_db(path: Path, rows, wal=False):
    """rows: (url, title, epoch seconds). Returns the open connection when wal is True."""
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, isolation_level=None)
    if wal:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA wal_autocheckpoint=0")
    db.execute("CREATE TABLE urls (id INTEGER PRIMARY KEY, url TEXT, title TEXT)")
    db.execute("CREATE TABLE visits (id INTEGER PRIMARY KEY, url INTEGER, visit_time INTEGER)")
    if wal:
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    for n, (url, title, epoch) in enumerate(rows, 1):
        db.execute("INSERT INTO urls VALUES (?, ?, ?)", (n, url, title))
        db.execute("INSERT INTO visits VALUES (?, ?, ?)", (n, n, chromium_time(epoch)))
    if wal:
        return db
    db.close()


def firefox_db(path: Path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, isolation_level=None)
    db.execute("CREATE TABLE moz_places (id INTEGER PRIMARY KEY, url TEXT, title TEXT)")
    db.execute("CREATE TABLE moz_historyvisits (id INTEGER PRIMARY KEY, place_id INTEGER, visit_date INTEGER)")
    for n, (url, title, epoch) in enumerate(rows, 1):
        db.execute("INSERT INTO moz_places VALUES (?, ?, ?)", (n, url, title))
        db.execute("INSERT INTO moz_historyvisits VALUES (?, ?, ?)", (n, n, int(epoch * 1_000_000)))
    db.close()


def page(name="alpha", age=1.0):
    return (f"https://{name}.example.test/{name}", f"{name} page", time.time() - age * 3600)


def browser(id_):
    return next(b for b in R.BROWSERS if b.id == id_)


def hosts(lines):
    return [line.split(" | ")[1] for line in lines]


def sync(**kw):
    return asyncio.run(R.sync(**kw))


# -- one line --------------------------------------------------------------------------------

def test_format_line_keeps_host_path_title_only():
    line = R.format_line(1.5, "https://user:secret@Shop.example.test:8443/a/b?token=zzz&q=x#frag", "Cart")
    assert line == "1.500 | shop.example.test | /a/b | Cart"
    assert R.format_line(1.5, "https://example.test", "t") == "1.500 | example.test | / | t"


def test_format_line_only_http_and_https():
    for url in ("ftp://example.test/x", "file:///etc/hosts", "about:blank", "data:text/plain,hi",
                "chrome-extension://abc/page.html", "https:///nohost", "not a url"):
        assert R.format_line(1.0, url, "t") is None


def test_title_cannot_forge_another_row():
    line = R.format_line(1.0, "https://a.example.test/x", "one\r\ntwo | 5.0 | evil.example.test | /x | y z\x00")
    assert "\n" not in line and "\r" not in line and " " not in line and "\x00" not in line
    assert len(line.split(" | ")) == 4
    assert R.format_line(1.0, "https://a.example.test/p%0Aq%20r%7Cs", "t").split(" | ")[2] == "/p q r/s"


# -- where the files are ---------------------------------------------------------------------

CHROMIUM_ROOTS = [
    ("chrome", ".config/google-chrome"), ("chrome", ".config/google-chrome-beta"),
    ("chrome", ".config/google-chrome-unstable"),
    ("chrome", ".var/app/com.google.Chrome/config/google-chrome"),
    ("chromium", ".config/chromium"), ("chromium", "snap/chromium/common/chromium"),
    ("chromium", ".var/app/org.chromium.Chromium/config/chromium"),
    ("brave", ".config/BraveSoftware/Brave-Browser"),
    ("brave", ".var/app/com.brave.Browser/config/BraveSoftware/Brave-Browser"),
    ("edge", ".config/microsoft-edge"), ("edge", ".var/app/com.microsoft.Edge/config/microsoft-edge"),
    ("vivaldi", ".config/vivaldi"), ("opera", ".config/opera"),
]


@pytest.mark.parametrize("id_, rel", CHROMIUM_ROOTS)
def test_each_chromium_root_is_read(box, id_, rel):
    chromium_db(box.home / rel / "Default" / "History", [page("one")])
    read = R.read_browser(browser(id_))
    assert read.found and read.read and hosts(read.lines) == ["one.example.test"]


FIREFOX_ROOTS = [".mozilla/firefox", ".config/mozilla/firefox", "snap/firefox/common/.mozilla/firefox",
                 ".var/app/org.mozilla.firefox/.mozilla/firefox"]


@pytest.mark.parametrize("rel", FIREFOX_ROOTS)
def test_each_firefox_root_is_read(box, rel):
    root = box.home / rel
    firefox_db(root / "abc.default" / "places.sqlite", [page("fox")])
    (root / "profiles.ini").write_text("[Profile0]\nName=default\nIsRelative=1\nPath=abc.default\n")
    read = R.read_browser(browser("firefox"))
    assert read.read and hosts(read.lines) == ["fox.example.test"]


def test_config_variables_are_honoured(box, monkeypatch):
    xdg, chrome_home = box.tmp / "xdg", box.tmp / "chromecfg"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    monkeypatch.setenv("CHROME_CONFIG_HOME", str(chrome_home))
    chromium_db(xdg / "vivaldi" / "Default" / "History", [page("viv")])
    chromium_db(chrome_home / "google-chrome" / "Default" / "History", [page("chr")])
    firefox_db(xdg / "mozilla/firefox" / "p1" / "places.sqlite", [page("fox")])
    (xdg / "mozilla/firefox" / "profiles.ini").write_text("[Profile0]\nPath=p1\n")
    assert hosts(R.read_browser(browser("vivaldi")).lines) == ["viv.example.test"]
    assert hosts(R.read_browser(browser("chrome")).lines) == ["chr.example.test"]
    assert hosts(R.read_browser(browser("firefox")).lines) == ["fox.example.test"]
    monkeypatch.setenv("XDG_CONFIG_HOME", "relative/path")      # ignored, as a relative path is
    assert R.read_browser(browser("vivaldi")).found is False


def test_opera_history_directly_in_the_root(box):
    chromium_db(box.config / "opera" / "History", [page("op")])
    assert hosts(R.read_browser(browser("opera")).lines) == ["op.example.test"]


def test_chromium_profiles_from_local_state_and_fallback(box):
    root = box.config / "google-chrome"
    chromium_db(root / "Default" / "History", [page("d", 5)])
    chromium_db(root / "Profile 2" / "History", [page("p2", 3)])
    chromium_db(root / "Profile 7" / "History", [page("p7", 1)])
    # Local State lists two of the three: the third is not a profile Chrome knows.
    (root / "Local State").write_text(json.dumps(
        {"profile": {"info_cache": {"Default": {}, "Profile 2": {}}}}))
    assert hosts(R.read_browser(browser("chrome")).lines) == ["p2.example.test", "d.example.test"]
    (root / "Local State").write_text("{ not json")
    assert hosts(R.read_browser(browser("chrome")).lines) == [
        "p7.example.test", "p2.example.test", "d.example.test"]      # fallback, newest first


def test_firefox_profiles_ini_installs_ini_and_two_roots(box):
    old, new = box.home / ".mozilla/firefox", box.config / "mozilla/firefox"
    firefox_db(old / "aaa.default" / "places.sqlite", [page("old", 4)])
    firefox_db(old / "bbb.work" / "places.sqlite", [page("work", 2)])
    firefox_db(new / "aaa.default" / "places.sqlite", [page("dupe", 1)])       # same id: old wins
    firefox_db(new / "ccc.new" / "places.sqlite", [page("fresh", 3)])
    firefox_db(old / "zzz.stray" / "places.sqlite", [page("stray", 1)])        # not listed: not read
    (old / "profiles.ini").write_text(
        "[Profile0]\nName=a\nIsRelative=1\nPath=aaa.default\n\n[Profile1]\nName=b\nPath=bbb.work\n")
    (new / "profiles.ini").write_text("[Profile0]\nPath=aaa.default\n")
    (new / "installs.ini").write_text("[ABCDEF]\nDefault=ccc.new\nLocked=1\n")
    assert hosts(R.read_browser(browser("firefox")).lines) == [
        "work.example.test", "fresh.example.test", "old.example.test"]


def test_epochs_and_window(box):
    now = time.time()
    chromium_db(box.config / "chromium" / "Default" / "History",
                [("https://new.example.test/", "n", now - 60), ("https://old.example.test/", "o", now - 40 * DAY)])
    firefox_db(box.home / ".mozilla/firefox/p/places.sqlite",
               [("https://fnew.example.test/", "n", now - 120), ("https://fold.example.test/", "o", now - 40 * DAY)])
    (box.home / ".mozilla/firefox/profiles.ini").write_text("[Profile0]\nPath=p\n")
    for id_, host in (("chromium", "new"), ("firefox", "fnew")):
        read = R.read_browser(browser(id_), now=now)
        assert hosts(read.lines) == [f"{host}.example.test"]
        assert abs(float(read.lines[0].split(" | ")[0]) - (now - (60 if id_ == "chromium" else 120))) < 1


def test_row_cap_newest_first_across_profiles(box, monkeypatch):
    monkeypatch.setattr(R, "ROW_LIMIT", 3)
    root = box.config / "chromium"
    chromium_db(root / "Default" / "History", [page(f"d{i}", i + 1) for i in range(5)])
    chromium_db(root / "Profile 1" / "History", [page(f"p{i}", i + 1.5) for i in range(5)])
    read = R.read_browser(browser("chromium"))
    assert hosts(read.lines) == ["d0.example.test", "p0.example.test", "d1.example.test"]


def test_wal_with_uncheckpointed_rows(box):
    path = box.config / "chromium" / "Default" / "History"
    live = chromium_db(path, [page("inwal", 1), page("inwal2", 2)], wal=True)
    try:
        assert os.path.getsize(str(path) + "-wal") > 0
        read = R.read_browser(browser("chromium"))
        assert hosts(read.lines) == ["inwal.example.test", "inwal2.example.test"]
        assert os.listdir(R.copy_root()) == []
    finally:
        live.close()


def test_original_is_never_opened_by_sqlite(box, monkeypatch):
    path = box.config / "chromium" / "Default" / "History"
    chromium_db(path, [page()])
    opened = []
    real = sqlite3.connect
    monkeypatch.setattr(R.sqlite3, "connect", lambda p, *a, **k: opened.append(str(p)) or real(p, *a, **k))
    before = path.read_bytes()
    R.read_browser(browser("chromium"))
    assert opened and all(str(path) not in p and R.copy_root() in p for p in opened)
    assert path.read_bytes() == before


def test_torn_copy_is_retried_once(box, monkeypatch):
    chromium_db(box.config / "chromium" / "Default" / "History", [page("x")])
    calls = {"n": 0}
    real = R._signature

    def shaky(path):
        calls["n"] += 1
        out = real(path)
        return out + ["torn"] if calls["n"] == 2 else out        # the first copy's second look differs

    monkeypatch.setattr(R, "_signature", shaky)
    assert hosts(R.read_browser(browser("chromium")).lines) == ["x.example.test"]
    calls["n"] = -100                                             # always torn: gives up, no row
    monkeypatch.setattr(R, "_signature", lambda p: [calls.__setitem__("n", calls["n"] + 1), calls["n"]])
    read = R.read_browser(browser("chromium"))
    assert read.found and not read.read
    assert os.listdir(R.copy_root()) == []


def test_corrupt_file_is_unavailable_and_copy_is_deleted(box):
    (box.config / "chromium" / "Default").mkdir(parents=True)
    (box.config / "chromium" / "Default" / "History").write_bytes(b"this is not a database" * 50)
    chromium_db(box.config / "vivaldi" / "Default" / "History", [page("ok")])
    assert R.read_browser(browser("chromium")).__dict__ == {"lines": [], "found": True, "read": False}
    assert os.listdir(R.copy_root()) == []
    assert R.read_browser(browser("vivaldi")).read


def test_paths_that_escape_the_root_are_refused(box):
    outside = box.tmp / "outside"
    chromium_db(outside / "History", [page("secret")])
    root = box.config / "chromium"
    chromium_db(root / "Default" / "History", [page("fine")])
    (root / "Profile 3").symlink_to(outside, target_is_directory=True)          # a link out
    (root / "Local State").write_text(json.dumps({"profile": {"info_cache": {
        "Default": {}, "Profile 3": {}, "../../outside": {}, "/abs": {}, "Profile 9": {}}}}))
    assert hosts(R.read_browser(browser("chromium")).lines) == ["fine.example.test"]
    # A History file that is itself a link to a file outside.
    (root / "Profile 4").mkdir()
    (root / "Profile 4" / "History").symlink_to(outside / "History")
    (root / "Local State").write_text(json.dumps({"profile": {"info_cache": {"Default": {}, "Profile 4": {}}}}))
    assert hosts(R.read_browser(browser("chromium")).lines) == ["fine.example.test"]
    # Firefox: relative and absolute paths that leave the root, and a link that does.
    ff = box.home / ".mozilla/firefox"
    firefox_db(outside / "places.sqlite", [page("secretfox")])
    firefox_db(ff / "ok" / "places.sqlite", [page("fox")])
    (ff / "link").symlink_to(outside, target_is_directory=True)
    (ff / "profiles.ini").write_text(
        f"[Profile0]\nPath=ok\n[Profile1]\nPath=../../outside\n[Profile2]\nIsRelative=0\nPath={outside}\n"
        "[Profile3]\nPath=link\n")
    assert hosts(R.read_browser(browser("firefox")).lines) == ["fox.example.test"]


def test_a_link_that_stays_inside_the_root_is_followed(box):
    root = box.config / "chromium"
    chromium_db(root / "real" / "History", [page("inside")])
    (root / "Default").symlink_to(root / "real", target_is_directory=True)
    assert hosts(R.read_browser(browser("chromium")).lines) == ["inside.example.test"]


def test_missing_browsers_are_not_found(box):
    reads = R.read_all()
    assert set(reads) == set(R.BROWSER_IDS)
    assert all(not r.found and not r.read for r in reads.values())


# -- the switch ------------------------------------------------------------------------------

def search(box, **kw):
    return asyncio.run(box.tools.search_browser_history_impl(**kw))


def test_off_by_default_and_nothing_is_opened(box, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("opened while off")
    for name in ("roots_for", "read_all", "read_browser", "read_database"):
        monkeypatch.setattr(R, name, boom)
    monkeypatch.setattr(sqlite3, "connect", boom)
    assert R.is_enabled() is False
    assert sync() is False
    assert asyncio.run(R._pass(None)) is False
    R.publish_off()
    assert box.tools.browser_history_sync_state() == "disabled"
    assert "turned off" in search(box) and "Privacy" in search(box)
    assert R.status()["state"] == "disabled"
    assert all(not b["read"] and b["count"] == 0 for b in R.status()["browsers"])


@pytest.mark.parametrize("content", [b"", b"1\n", b'"true"', b"yes", b"[true]", b"{}", b"false", b"\xff\xfe"])
def test_anything_but_json_true_is_off(box, content):
    path = R.switch_path()
    path.parent.mkdir(parents=True)
    path.write_bytes(content)
    assert R.is_enabled() is False


def test_switch_file_is_private_and_true_means_on(box):
    R.set_enabled(True)
    path = R.switch_path()
    assert json.loads(path.read_text()) is True
    assert path.stat().st_mode & 0o777 == 0o600
    monkey_off = R._enabled
    R._enabled = None
    assert R.is_enabled() is True and monkey_off
    R.set_enabled(False)
    assert json.loads(path.read_text()) is False and path.stat().st_mode & 0o777 == 0o600


def test_enabled_sync_publishes_every_browser_and_search_works(box):
    chromium_db(box.config / "chromium" / "Default" / "History", [page("news"), page("shop", 2)])
    firefox_db(box.home / ".mozilla/firefox/p/places.sqlite", [page("fox", 3)])
    (box.home / ".mozilla/firefox/profiles.ini").write_text("[Profile0]\nPath=p\n")
    R.set_enabled(True)
    assert sync() is True
    t = box.tools
    assert tuple(t._BROWSERS) == R.BROWSER_IDS and "safari" not in t._BROWSERS
    assert t.browser_history_sync_state() == "ready"
    assert all(t._completed >= set(R.BROWSER_IDS) for _ in [0])
    assert t._available["chromium"] and t._available["firefox"] and not t._available["chrome"]
    out = search(box, query="shop")
    assert "shop.example.test" in out and "[chromium]" in out
    assert "[firefox]" in search(box, query="fox")
    status = R.status()
    assert status["enabled"] and status["state"] == "ready"
    by = {b["id"]: b for b in status["browsers"]}
    assert by["chromium"]["read"] and by["chromium"]["count"] == 2 and by["firefox"]["count"] == 1
    assert not by["chrome"]["read"] and by["chrome"]["count"] == 0
    assert "example.test" not in json.dumps(status)
    assert R.NOT_FOUND == t._reason["chrome"]


def test_unreadable_everywhere_says_so_on_linux(box):
    R.set_enabled(True)
    assert sync() is True
    assert box.tools.browser_history_sync_state() == "unavailable"
    text = search(box)
    assert "Chrome" in text and "Firefox" in text and "Safari" not in text and "Full Disk" not in text
    assert "this Mac" not in text


def test_turning_off_clears_rows_at_once(box):
    chromium_db(box.config / "chromium" / "Default" / "History", [page("gone")])
    R.set_enabled(True)
    sync()
    assert box.tools._all_rows() and cache_store.load("browser_history_chromium")
    R.set_enabled(False)
    assert box.tools._all_rows() == []
    assert cache_store.load("browser_history_chromium") == ""
    assert box.tools.browser_history_sync_state() == "disabled"
    assert box.tools.current_browser_snapshot() is None
    assert R.status()["browsers"][1]["count"] == 0


def test_turning_off_beats_a_running_read(box, monkeypatch):
    chromium_db(box.config / "chromium" / "Default" / "History", [page("late")])
    R.set_enabled(True)
    started, release = threading.Event(), threading.Event()
    real = R._read_in_thread

    def slow(generation, now):
        started.set()
        release.wait(10)
        return real(generation, now)

    monkeypatch.setattr(R, "_read_in_thread", slow)

    async def scenario():
        task = asyncio.create_task(R.sync())
        await asyncio.to_thread(started.wait, 10)
        R.set_enabled(False)
        release.set()
        return await task

    assert asyncio.run(scenario()) is False
    assert box.tools._all_rows() == [] and box.tools.browser_history_sync_state() == "disabled"
    assert cache_store.load("browser_history_chromium") == ""


def test_off_then_on_during_a_read_drops_the_old_read_and_reads_again(box, monkeypatch):
    chromium_db(box.config / "chromium" / "Default" / "History", [page("again")])
    R.set_enabled(True)
    started, release = threading.Event(), threading.Event()
    real, seen = R._read_in_thread, []

    def slow(generation, now):
        seen.append(generation)
        if len(seen) == 1:
            started.set()
            release.wait(10)
        return real(generation, now)

    monkeypatch.setattr(R, "_read_in_thread", slow)

    async def scenario():
        task = asyncio.create_task(R.sync())
        await asyncio.to_thread(started.wait, 10)
        R.set_enabled(False)
        R.set_enabled(True)
        await R.sync()                 # arrives during the read: runs after it
        release.set()
        return await task

    assert asyncio.run(scenario()) is True
    assert len(set(seen)) == 2 and "again.example.test" in search(box)


def test_revision_is_above_the_stored_one_after_a_restart(box, monkeypatch):
    R.set_enabled(True)
    sync()
    first = box.tools._revision
    stored = json.loads(cache_store.load("browser_history_privacy"))
    assert stored == {"revision": first, "enabled": True} and first > 0
    # A restart: the tool module reloads its stored state and the reader forgets its counter.
    spec = importlib.util.spec_from_file_location("bh_linux_probe2", REAL_TOOLS.__file__)
    reborn = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(reborn)
    assert reborn._revision == first
    monkeypatch.setattr(R, "_tools", lambda: reborn)
    monkeypatch.setattr(R, "_revision", 0)
    assert sync() is True
    assert reborn._revision > first and reborn.browser_history_sync_state() in ("ready", "unavailable")
    # Even a clear made right after the restart is accepted.
    R.set_enabled(False)
    assert reborn._enabled is False


def test_startup_with_switch_off_publishes_disabled_without_opening(box, monkeypatch):
    monkeypatch.setattr(R, "roots_for", lambda b: (_ for _ in ()).throw(AssertionError("opened")))

    async def scenario():
        task = asyncio.create_task(R.run_forever(interval=60))
        await asyncio.sleep(0.2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    assert box.tools.browser_history_sync_state() == "disabled"
    assert json.loads(cache_store.load("browser_history_privacy"))["enabled"] is False


def test_schedule_reads_at_start_on_enable_and_on_the_timer(box):
    chromium_db(box.config / "chromium" / "Default" / "History", [page("sched")])

    async def until(check):
        for _ in range(100):
            if check():
                return True
            await asyncio.sleep(0.05)
        return False

    async def scenario():
        task = asyncio.create_task(R.run_forever(interval=0.3))
        assert await until(lambda: R._wake is not None)
        R.set_enabled(True)                                 # wakes the loop: a read at once
        assert await until(lambda: box.tools._all_rows())
        first = box.tools._revision
        assert await until(lambda: box.tools._revision > first)      # the timer ran another
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())


def test_start_with_switch_on_reads(box):
    chromium_db(box.config / "chromium" / "Default" / "History", [page("boot")])
    R.set_enabled(True)
    R._wake = None

    async def scenario():
        task = asyncio.create_task(R.run_forever(interval=60))
        for _ in range(100):
            if box.tools._all_rows():
                break
            await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    assert "boot.example.test" in search(box)


# -- the Mac does not change -----------------------------------------------------------------

def test_mac_tools_are_unchanged(monkeypatch):
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    assert REAL_TOOLS._BROWSERS == ("safari", "chrome")
    assert REAL_TOOLS._required_names() == "safari and chrome"
    with pytest.raises(ValueError, match="^enabled snapshot requires safari and chrome$"):
        REAL_TOOLS.apply_browser_history_sync({"revision": 10 ** 12, "enabled": True, "browsers": {}})
    tool = REGISTRY["search_browser_history"]
    assert "Safari/Chrome browsing history" in tool.description
    assert tool.description.endswith("Browser History in Settings.")
    from service.tools import short_descriptions
    assert short_descriptions.SHORT["search_browser_history"] == (
        "Safari/Chrome history, last 30 days (site and title only); keyword or date.")
    assert max(len(v) for v in short_descriptions.SHORT.values()) <= short_descriptions.MAX_LEN


def test_linux_wording_has_no_apple_words(box):
    assert "Safari" not in box.tools._LINUX_DESCRIPTION and "Mac" not in box.tools._LINUX_DESCRIPTION
    with pytest.raises(ValueError, match="every browser: chrome, chromium"):
        box.tools.apply_browser_history_sync({"revision": 10 ** 12, "enabled": True, "browsers": {}})


# -- the routes ------------------------------------------------------------------------------

@pytest.fixture
def client(box):
    from fastapi import FastAPI
    from starlette.testclient import TestClient
    app = FastAPI()
    app.include_router(history_api.router)
    with TestClient(app) as c:
        yield c


def test_get_reports_state_and_counts_never_pages(box, client):
    chromium_db(box.config / "chromium" / "Default" / "History", [page("private")])
    body = client.get("/browser-history").json()
    assert body["enabled"] is False and body["state"] == "disabled"
    assert [b["id"] for b in body["browsers"]] == list(R.BROWSER_IDS)
    assert set(body["browsers"][0]) == {"id", "name", "read", "count"}
    assert client.put("/browser-history", json={"enabled": True}).json()["enabled"] is True
    sync()
    text = client.get("/browser-history").text
    assert "private" not in text and "example.test" not in text
    assert client.get("/browser-history").json()["state"] == "ready"
    assert client.put("/browser-history", json={"enabled": False}).json() == client.get("/browser-history").json()
    assert box.tools._all_rows() == []


def test_put_refuses_origin_non_json_extras_and_non_booleans(box, client):
    for headers in ({"Origin": "https://evil.example.test"}, {"Origin": "null"}):
        assert client.put("/browser-history", json={"enabled": True}, headers=headers).status_code == 403
    assert client.put("/browser-history", content='{"enabled": true}',
                      headers={"Content-Type": "text/plain"}).status_code == 415
    assert client.put("/browser-history", data={"enabled": "true"}).status_code == 415
    assert client.put("/browser-history", json={"enabled": True, "extra": 1}).status_code == 422
    for bad in ("true", 1, None):
        assert client.put("/browser-history", json={"enabled": bad}).status_code == 422
    assert client.put("/browser-history", json={}).status_code == 422
    assert R.is_enabled() is False
    assert not R.switch_path().exists()


# -- the feature file ------------------------------------------------------------------------

@pytest.fixture
def feature(box, monkeypatch):
    calls = []
    fake = types.ModuleType("service.linux.capabilities")
    fake.changed = lambda area=None: calls.append(area)
    fake.background = lambda work, name: (work.close(), calls.append(("background", name)))[0]
    monkeypatch.setitem(sys.modules, "service.linux.capabilities", fake)
    module = importlib.import_module("service.linux.features.browser")
    R._listeners.clear()
    R.add_listener(module._moved)
    return module, calls


def test_feature_tools_doctor_and_changed(box, feature):
    module, calls = feature
    assert module.AREA == "browser"
    off = module.tools()["search_browser_history"]
    assert off.endswith(".") and off.count(".") == 1 and "Privacy" in off
    assert module.doctor()[0][1] == "ok"
    R.set_enabled(True)
    assert calls == ["browser"] and module.tools()["search_browser_history"] == ""
    assert module.doctor()[0][1] == "limited"
    chromium_db(box.config / "chromium" / "Default" / "History", [page()])
    sync()
    row = module.doctor()[0]
    assert row[1] == "ok" and "Chromium" in row[2]
    R.set_enabled(False)
    assert calls == ["browser", "browser"] and module.tools()["search_browser_history"] == off


def test_feature_start_and_routers(box, feature):
    module, calls = feature
    module.start(object())
    assert ("background", "browser-history") in calls
    assert module.routers()[0] is history_api.router      # the browser link's route comes after it



# -- only Harbor's own window moves the switch ------------------------------------------------

@pytest.mark.parametrize("proof", ["no", "raises"])
def test_an_unproven_caller_cannot_move_the_switch(box, client, monkeypatch, proof):
    def unknown(request):
        raise OSError("the kernel could not say")
    for start in (False, True):
        R.set_enabled(start)
        box.window["proven"] = False
        if proof == "raises":
            monkeypatch.setattr("service.harbor_reset.caller_is_shell", unknown)
        reply = client.put("/browser-history", json={"enabled": not start})
        assert reply.status_code == 403 and "Harbor's own window" in reply.text
        assert R.is_enabled() is start and R._load_switch(R.switch_path()) is start
        box.window["proven"] = True
        monkeypatch.setattr("service.harbor_reset.caller_is_shell", lambda request: box.window["proven"])


# -- turning it off ---------------------------------------------------------------------------

def test_turning_off_writes_false_before_anything_is_cleared(box, monkeypatch):
    chromium_db(box.config / "chromium" / "Default" / "History", [page("gone")])
    R.set_enabled(True)
    sync()
    order = []
    import service.paths as paths
    real_write, real_publish = paths.private_write_bytes, R._publish
    monkeypatch.setattr(paths, "private_write_bytes", lambda p, data: (order.append(("write", data)), real_write(p, data)))
    monkeypatch.setattr(R, "_publish", lambda body: (order.append(("clear", R.is_enabled())), real_publish(body))[1])
    R.set_enabled(False)
    assert order == [("write", b"false\n"), ("clear", False)]
    assert R._load_switch(R.switch_path()) is False and box.tools._all_rows() == []


def test_a_failed_write_still_stops_and_clears_and_says_so(box, monkeypatch):
    chromium_db(box.config / "chromium" / "Default" / "History", [page("gone")])
    R.set_enabled(True)
    sync()
    import service.paths as paths

    def full(path, data):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(paths, "private_write_bytes", full)
    with pytest.raises(OSError):
        R.set_enabled(False)
    assert R.is_enabled() is False and box.tools._all_rows() == []
    assert box.tools.browser_history_sync_state() == "disabled"


# -- copies, leftovers and the time limit ------------------------------------------------------

def test_copies_go_under_harbors_own_cache_folder(box, monkeypatch):
    chromium_db(box.config / "chromium" / "Default" / "History", [page("here")])
    made = []
    real = R.tempfile.mkdtemp

    def mkdtemp(**kw):
        made.append(kw.get("dir"))
        return real(**kw)
    monkeypatch.setattr(R.tempfile, "mkdtemp", mkdtemp)
    R.set_enabled(True)
    assert sync() is True
    root = R.copy_root()
    assert made and set(made) == {root} and str(box.tmp / "moe") in root
    assert os.stat(root).st_mode & 0o777 == 0o700 and os.listdir(root) == []


def test_leftover_copies_are_swept_when_the_schedule_starts(box):
    root = Path(R.copy_root())
    for parent in (root, box.tmp / "tmp"):
        (parent / "harbor-history-left1").mkdir()
        (parent / "harbor-history-left1" / "history.db").write_bytes(b"x")
    old = time.time() - R.OLD_COPY_S - 60
    os.utime(box.tmp / "tmp" / "harbor-history-left1", (old, old))
    (box.tmp / "tmp" / "someone-elses").mkdir()
    (box.tmp / "tmp" / "harbor-history-a-file").write_bytes(b"not a folder")

    async def go():
        task = asyncio.create_task(R.run_forever(interval=60))
        await asyncio.sleep(0.3)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    asyncio.run(go())
    assert not (root / "harbor-history-left1").exists() and not (box.tmp / "tmp" / "harbor-history-left1").exists()
    assert (box.tmp / "tmp" / "someone-elses").exists() and (box.tmp / "tmp" / "harbor-history-a-file").exists()


def test_a_pass_that_runs_out_of_time_publishes_nothing(box, monkeypatch):
    chromium_db(box.config / "chromium" / "Default" / "History", [page("slow")])
    R.set_enabled(True)
    monkeypatch.setattr(R, "PASS_LIMIT_S", 0.0)
    assert sync() is False and box.tools._all_rows() == []
    assert os.listdir(R.copy_root()) == []


def test_the_first_query_is_stopped_too(box, monkeypatch):
    path = box.config / "chromium" / "Default" / "History"
    chromium_db(path, [page(f"p{i}") for i in range(50)])
    seen = {"started": False, "stopped_inside": False}
    real = sqlite3.connect

    def connect(*a, **k):
        db = real(*a, **k)

        def set_progress_handler(fn, n):
            db.set_progress_handler(fn, 1)               # ask at every step, so 50 rows are enough

        def execute(sql, *args):
            if not sql.startswith("PRAGMA"):
                seen["started"] = True                   # time runs out once the query starts
            try:
                return db.execute(sql, *args)
            except sqlite3.OperationalError:
                seen["stopped_inside"] = seen["started"]
                raise
        return types.SimpleNamespace(set_progress_handler=set_progress_handler, execute=execute,
                                     close=db.close)
    monkeypatch.setattr(sqlite3, "connect", connect)
    with pytest.raises(R.ReadCancelled):
        R._query(str(path), "chromium", NOW, lambda: not seen["started"])
    assert seen["stopped_inside"]


# -- never to a cloud model --------------------------------------------------------------------

@pytest.mark.parametrize("setting", ["cloud model", "everything", "everything with parity"])
def test_results_never_reach_a_cloud_model(box, monkeypatch, setting):
    chromium_db(box.config / "chromium" / "Default" / "History", [page("secret-page")])
    R.set_enabled(True)
    sync()
    assert "secret-page" in search(box)                   # answered on their own devices
    from service.memory.retrieval import mail_facts_allowed
    from service.inference import remote_policy
    if setting == "cloud model":
        token = mail_facts_allowed.set(False)             # the loop's answer for a cloud endpoint
    else:
        token = mail_facts_allowed.set(True)
        monkeypatch.setattr(remote_policy, "remote_only_profile", lambda: object())
        if setting == "everything with parity":
            monkeypatch.setattr(remote_policy, "remote_parity", lambda: True)
    try:
        said = search(box)
    finally:
        mail_facts_allowed.reset(token)
    assert said == box.tools.LOCAL_ONLY and "secret-page" not in said


def test_outside_an_agent_turn_nothing_is_read(box):
    from service.memory.retrieval import mail_facts_allowed
    token = mail_facts_allowed.set(False)
    try:
        assert search(box) == box.tools.LOCAL_ONLY
    finally:
        mail_facts_allowed.reset(token)


def test_the_mac_is_unchanged_by_the_cloud_rule(box, monkeypatch):
    from service.memory.retrieval import mail_facts_allowed
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    token = mail_facts_allowed.set(False)
    try:
        assert search(box) != box.tools.LOCAL_ONLY
    finally:
        mail_facts_allowed.reset(token)


def test_a_fresh_copy_in_the_old_temp_folder_is_left_alone(box):
    """Another Harbor (an older build) may be copying there right now."""
    tmp = box.tmp / "tmp"
    for name in ("harbor-history-fresh", "harbor-history-stale"):
        (tmp / name).mkdir()
        (tmp / name / "history.db").write_bytes(b"x")
    now = time.time()
    os.utime(tmp / "harbor-history-fresh", (now - R.PASS_LIMIT_S, now - R.PASS_LIMIT_S))
    os.utime(tmp / "harbor-history-stale", (now - R.OLD_COPY_S - 1, now - R.OLD_COPY_S - 1))
    assert R.sweep_copies(now) == 1
    assert (tmp / "harbor-history-fresh" / "history.db").exists()
    assert not (tmp / "harbor-history-stale").exists()
    assert R.OLD_COPY_S >= R.PASS_LIMIT_S + 600
