"""service/hostplatform.py and the Linux-only branches that read it.

Every test sets the platform flags itself, so the module runs the same on macOS and
on Linux. With the macOS flags, the Mac behaviour is what it was before the Linux
build existed: the other suites cover that in depth, these check the switch points.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from service import hostplatform
from service.linux import wording
from tests import fake_proc
from service.config.endpoints import EndpointConfigurationError

ENGINE_KEY = "0123456789abcdef" * 4      # invented, the launcher's 64-hex shape


@pytest.fixture
def as_linux(monkeypatch):
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setattr(hostplatform, "IS_MACOS", False)
    monkeypatch.setattr(hostplatform, "IS_INTEL_MAC", False)


@pytest.fixture
def as_macos(monkeypatch):
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    monkeypatch.setattr(hostplatform, "IS_MACOS", True)


def _key_file(tmp_path: Path, mode: int = 0o600, text: str = ENGINE_KEY) -> Path:
    path = tmp_path / "engine.key"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    with os.fdopen(fd, "w") as out:
        out.write(text + "\n")
    os.chmod(path, mode)                   # the umask may have narrowed it
    return path


@pytest.fixture
def engine_env(monkeypatch, tmp_path):
    key = _key_file(tmp_path)
    monkeypatch.setenv("HARBOR_ENGINE_URL", "http://127.0.0.1:41234")
    monkeypatch.setenv("HARBOR_ENGINE_KEY_FILE", str(key))
    monkeypatch.setenv("HARBOR_ENGINE_MODEL", hostplatform.LINUX_GENERAL_MODEL)
    monkeypatch.setenv("HARBOR_ENGINE_CONTEXT", "16384")
    return key


# -- engine settings -------------------------------------------------------------

@pytest.mark.parametrize("url", [
    "http://127.0.0.1:41234", "http://127.0.0.1:41234/",
])
def test_engine_url_accepts_only_a_loopback_http_port(url):
    assert hostplatform.engine_url({"HARBOR_ENGINE_URL": url}) == "http://127.0.0.1:41234"


@pytest.mark.parametrize("url", [
    "", "https://127.0.0.1:41234", "http://localhost:41234", "http://[::1]:41234",
    "http://192.0.2.10:41234", "http://127.0.0.1", "http://127.0.0.1:80",
    "http://127.0.0.1:8000", "http://127.0.0.1:8765", "http://127.0.0.1:8791",
    "http://127.0.0.1:41234/v1", "http://127.0.0.1:41234?x=1", "http://user@127.0.0.1:41234",
    "http://127.0.0.1:041234", "http://127.0.0.1:99999",
])
def test_engine_url_refuses_everything_else(url):
    with pytest.raises(hostplatform.EngineSettingsError):
        hostplatform.engine_url({"HARBOR_ENGINE_URL": url})


def test_model_and_context_defaults_and_refusals():
    assert hostplatform.engine_model({}) == hostplatform.LINUX_GENERAL_MODEL
    assert hostplatform.engine_context({}) == 16384
    assert hostplatform.engine_context({"HARBOR_ENGINE_CONTEXT": "8192"}) == 8192
    for bad in ("1024", "lots", "-1", "16384.0", "２０４８"):
        with pytest.raises(hostplatform.EngineSettingsError):
            hostplatform.engine_context({"HARBOR_ENGINE_CONTEXT": bad})
    with pytest.raises(hostplatform.EngineSettingsError):
        hostplatform.engine_model({"HARBOR_ENGINE_MODEL": "../model"})


def test_key_file_is_read_when_private(tmp_path):
    path = _key_file(tmp_path)
    assert hostplatform.engine_key({"HARBOR_ENGINE_KEY_FILE": str(path)}) == ENGINE_KEY


def test_key_path_that_is_a_fifo_is_refused_without_hanging(tmp_path):
    fifo = tmp_path / "engine.key"
    os.mkfifo(fifo, 0o600)
    with pytest.raises(hostplatform.EngineSettingsError, match="regular file"):
        hostplatform.engine_key({"HARBOR_ENGINE_KEY_FILE": str(fifo)})


@pytest.mark.parametrize("mode", [0o640, 0o604, 0o660, 0o644])
def test_key_file_with_group_or_other_bits_is_refused(tmp_path, mode):
    path = _key_file(tmp_path, mode)
    with pytest.raises(hostplatform.EngineSettingsError, match="0600"):
        hostplatform.engine_key({"HARBOR_ENGINE_KEY_FILE": str(path)})


def test_key_file_missing_relative_linked_or_empty_is_refused(tmp_path):
    with pytest.raises(hostplatform.EngineSettingsError):
        hostplatform.engine_key({})
    with pytest.raises(hostplatform.EngineSettingsError):
        hostplatform.engine_key({"HARBOR_ENGINE_KEY_FILE": "engine.key"})
    with pytest.raises(hostplatform.EngineSettingsError):
        hostplatform.engine_key({"HARBOR_ENGINE_KEY_FILE": str(tmp_path / "absent.key")})
    real = _key_file(tmp_path)
    link = tmp_path / "link.key"
    link.symlink_to(real)
    with pytest.raises(hostplatform.EngineSettingsError):
        hostplatform.engine_key({"HARBOR_ENGINE_KEY_FILE": str(link)})
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(hostplatform.EngineSettingsError):
        hostplatform.engine_key({"HARBOR_ENGINE_KEY_FILE": str(_key_file(empty, text="short"))})


def test_engine_settings_needs_every_part(engine_env):
    settings = hostplatform.engine_settings()
    assert settings.url == "http://127.0.0.1:41234"
    assert settings.model == hostplatform.LINUX_GENERAL_MODEL and settings.context_window == 16384
    os.chmod(engine_env, 0o644)
    with pytest.raises(hostplatform.EngineSettingsError):
        hostplatform.engine_settings()


# -- platform detection ------------------------------------------------------------

def test_intel_mac_needs_macos(monkeypatch):
    import platform
    monkeypatch.setattr(platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(hostplatform, "IS_MACOS", False)
    assert hostplatform.intel_mac() is False          # Linux on x86-64 is not an Intel Mac
    monkeypatch.setattr(hostplatform, "IS_MACOS", True)
    assert hostplatform.intel_mac() is True
    monkeypatch.setattr(platform, "machine", lambda: "arm64")
    assert hostplatform.intel_mac() is False


def test_the_three_intel_checks_follow_hostplatform(monkeypatch):
    import platform
    from service import config
    from service.config import provider_credentials
    monkeypatch.setattr(platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(hostplatform, "IS_MACOS", False)
    assert not config._intel_mac() and not provider_credentials._reuse_enabled()
    monkeypatch.setattr(hostplatform, "IS_MACOS", True)
    assert config._intel_mac() and provider_credentials._reuse_enabled()


def test_engine_mode_is_external_on_linux(monkeypatch):
    from service.engine import mode
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setattr(mode, "engine_present", lambda root=None: True)
    monkeypatch.setattr(mode, "unsupported_reason", lambda root=None, mac_version=None: None)
    assert mode._configured_mode(lambda: False) == mode.EXTERNAL
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    monkeypatch.setattr(mode, "selection_unset", lambda: True)
    assert mode._configured_mode(lambda: False) == mode.BUNDLED


# -- who is listening on the engine's port ----------------------------------------

PORT, ME, STRANGER = 41234, os.geteuid(), os.geteuid() + 1000     # invented


def test_our_own_engine_listener_is_accepted(tmp_path):
    proc = fake_proc.write(tmp_path, v4=[
        fake_proc.row("127.0.0.1", PORT, ME, 5001),
        fake_proc.row("127.0.0.1", 40000, STRANGER, 5002),          # another port: not ours to judge
        fake_proc.row("127.0.0.2", PORT, STRANGER, 5003),           # never offered 127.0.0.1's connections
        fake_proc.row("192.0.2.7", PORT, STRANGER, 5004),
        fake_proc.row("127.0.0.1", PORT, STRANGER, 5005, fake_proc.ESTABLISHED),
    ], v6=[fake_proc.row("2001:db8::7", PORT, STRANGER, 5006),
           fake_proc.row("::1", PORT, STRANGER, 5007),
           fake_proc.row("::ffff:192.0.2.7", PORT, STRANGER, 5008)])
    assert hostplatform.engine_listeners(PORT, proc) == frozenset({"5001"})
    # No tcp6 at all (IPv6 turned off) is not an error.
    fake_proc.write(tmp_path, v4=[fake_proc.row("127.0.0.1", PORT, ME, 5001)])
    assert hostplatform.engine_listeners(PORT, proc) == frozenset({"5001"})


def test_every_listener_of_ours_on_the_port_is_named(tmp_path):
    proc = fake_proc.write(tmp_path, v4=[fake_proc.row("127.0.0.1", PORT, ME, 5001),
                                         fake_proc.row("0.0.0.0", PORT, ME, 5002)],
                           v6=[fake_proc.row("::", PORT, ME, 5003),
                               fake_proc.row("::ffff:127.0.0.1", PORT, ME, 5004)])
    assert hostplatform.engine_listeners(PORT, proc) == frozenset({"5001", "5002", "5003", "5004"})


@pytest.mark.parametrize("v4,v6", [
    (["127.0.0.1"], []),                     # the engine died and a stranger took its address
    (["0.0.0.0"], []),
    ([], ["::ffff:127.0.0.1"]),              # an IPv6 socket bound to the IPv4 address
    ([], ["::ffff:0.0.0.0"]),
])
def test_another_users_listener_is_refused(tmp_path, v4, v6):
    def table(mine):
        rows4 = [fake_proc.row(a, PORT, STRANGER, 6000 + n) for n, a in enumerate(v4)]
        rows6 = [fake_proc.row(a, PORT, STRANGER, 6100 + n) for n, a in enumerate(v6)]
        return fake_proc.write(tmp_path, v4=mine + rows4, v6=rows6)
    # Without our own engine listening, which is when a stranger can be there at all. The
    # kernel lets none of these listen beside ours; they are refused then too, in case.
    for mine in ([], [fake_proc.row("127.0.0.1", PORT, ME, 5001)]):
        if mine and v4 == ["127.0.0.1"]:
            continue
        with pytest.raises(hostplatform.EngineSettingsError, match="another user") as caught:
            hostplatform.engine_listeners(PORT, table(mine))
        assert not isinstance(caught.value, hostplatform.EngineGoneError)


def test_another_users_ipv6_any_socket_cannot_stop_the_engine(tmp_path):
    """Beside our listener it can only be IPv6-only, which gets no IPv4 connection; if it
    counted, any user could stop Harbor's engine by binding one. Without our listener the
    engine is gone, whoever else is there."""
    stranger = fake_proc.row("::", PORT, STRANGER, 6100)
    proc = fake_proc.write(tmp_path, v4=[fake_proc.row("127.0.0.1", PORT, ME, 5001)], v6=[stranger])
    assert hostplatform.engine_listeners(PORT, proc) == frozenset({"5001"})
    fake_proc.write(tmp_path, v4=[], v6=[stranger])
    with pytest.raises(hostplatform.EngineGoneError):
        hostplatform.engine_listeners(PORT, proc)


def test_a_stopped_engine_is_reported_as_gone(tmp_path):
    for v4, v6 in (([], []), ([fake_proc.row("0.0.0.0", PORT, ME, 5002)], []),
                   ([fake_proc.row("127.0.0.1", PORT, ME, 5001, fake_proc.ESTABLISHED)], []),
                   # llama-server binds the IPv4 address itself: nothing else is the engine.
                   ([], [fake_proc.row("::ffff:127.0.0.1", PORT, ME, 5003)]),
                   ([], [fake_proc.row("::", PORT, ME, 5004)])):
        with pytest.raises(hostplatform.EngineGoneError, match="not listening"):
            hostplatform.engine_listeners(PORT, fake_proc.write(tmp_path, v4=v4, v6=v6))


def test_a_user_the_kernel_cannot_name_is_refused(tmp_path, monkeypatch):
    """In a user namespace with no mapping, this process and every stranger are printed
    with the same overflow uid, so the table cannot tell them apart."""
    proc = fake_proc.write(tmp_path, v4=[fake_proc.row("127.0.0.1", PORT, 65534, 5001)], v6=[])
    monkeypatch.setattr(os, "geteuid", lambda: 65534)
    with pytest.raises(hostplatform.EngineSettingsError, match="can't tell apart"):
        hostplatform.engine_listeners(PORT, proc)
    # The number is the kernel's setting, not always 65534.
    monkeypatch.setattr(os, "geteuid", lambda: 4321)
    fake_proc.write(tmp_path, v4=[fake_proc.row("127.0.0.1", PORT, 4321, 5001)], v6=[])
    assert hostplatform.engine_listeners(PORT, proc) == frozenset({"5001"})
    (proc / "sys" / "kernel").mkdir(parents=True)
    (proc / "sys" / "kernel" / "overflowuid").write_text("4321\n")
    with pytest.raises(hostplatform.EngineSettingsError, match="can't tell apart"):
        hostplatform.engine_listeners(PORT, proc)
    # With that setting hidden, the namespace's own map still says who it can name.
    (proc / "sys" / "kernel" / "overflowuid").unlink()
    (proc / "self").mkdir()
    for uid_map, named in (("         0          0 4294967295\n", True), ("0 100000 65536\n", True),
                           ("0 100000 1000\n", False), ("", False), ("not a map\n", False)):
        (proc / "self" / "uid_map").write_text(uid_map)
        if named:
            assert hostplatform.engine_listeners(PORT, proc) == frozenset({"5001"})
        else:
            with pytest.raises(hostplatform.EngineSettingsError, match="can't tell apart"):
                hostplatform.engine_listeners(PORT, proc)


def test_an_unreadable_socket_table_is_refused_not_trusted(tmp_path):
    with pytest.raises(hostplatform.EngineSettingsError, match="/proc/net/tcp is missing"):
        hostplatform.engine_listeners(PORT, tmp_path / "absent")
    proc = fake_proc.write(tmp_path, v4=[fake_proc.row("127.0.0.1", PORT, ME, 5001)], v6=[])
    (proc / "net" / "tcp6").unlink()
    (proc / "net" / "tcp6").mkdir()                       # reading it fails, and not as "absent"
    with pytest.raises(hostplatform.EngineSettingsError, match="tcp6 can't be read"):
        hostplatform.engine_listeners(PORT, proc)
    (proc / "net" / "tcp6").rmdir()
    # A listening row on our port that cannot be read might be a stranger's: never skipped.
    good, port = fake_proc.row("127.0.0.1", PORT, ME, 5001), f"{PORT:04X}"
    for bad in (f"   1: 7F:{port} 00000000:0000 0A 0:0 0:0 0 1000 0 77\n",         # short address
                f"   1: 0100007F:{port} 00000000:0000 0A 0:0 0:0 0 someone 0 77\n",
                f"   1: 0100007F:{port} 00000000:0000 0A 0:0 0:0 0 1000\n",        # no inode
                f"   1: 0100007G:{port} 00000000:0000 0A 0:0 0:0 0 1000 0 77\n"):
        fake_proc.write(tmp_path, v4=[good, bad], v6=[])
        with pytest.raises(hostplatform.EngineSettingsError, match="could not be read"):
            hostplatform.engine_listeners(PORT, proc)
    # Rows for other ports are passed over unread, however many and however odd.
    others = [fake_proc.row("127.0.0.1", 20000 + n, STRANGER, 7000 + n) for n in range(2000)]
    fake_proc.write(tmp_path, v4=[*others, "   1: 7F:9C40 00000000:0000 0A 0:0 0:0 0 x\n", good,
                                  # Our port as the far end of someone's connection, and of a listener.
                                  f"   2: 0200007F:9C41 0100007F:{port} 01 0:0 0:0 0 {STRANGER} 0 78\n",
                                  f"   3: 0200007F:9C42 0100007F:{port} 0A 0:0 0:0 0 {STRANGER} 0 79\n"], v6=[])
    assert hostplatform.engine_listeners(PORT, proc) == frozenset({"5001"})


@pytest.mark.skipif(sys.byteorder != "little", reason="the literal rows below are little-endian")
def test_the_kernels_own_row_text_is_read():
    """Rows as a little-endian Linux prints them, not as tests/fake_proc.py writes them."""
    v4 = ["   0: 0100007F:A0F2 00000000:0000 0A 00000000:00000000 00:00000000 00000000  1000"
          "        0 73422 1 0000000000000000 100 0 0 10 0\n",
          "   1: 0100007F:1F90 00000000:0000 0A 00000000:00000000 00:00000000 00000000  1001"
          "        0 73425 1 0000000000000000 100 0 0 10 0\n"]
    assert [(str(a), u, i) for a, u, i in hostplatform._listening(v4, 8, 41202)] == [
        ("127.0.0.1", 1000, "73422")]
    v6 = ["   0: 0000000000000000FFFF00000100007F:A0F2 00000000000000000000000000000000:0000 0A "
          "00000000:00000000 00:00000000 00000000  1000        0 73423 1 0000000000000000 100 0 0 10 0\n",
          "   1: 00000000000000000000000001000000:A0F2 00000000000000000000000000000000:0000 0A "
          "00000000:00000000 00:00000000 00000000  1000        0 73424 1 0000000000000000 100 0 0 10 0\n"]
    assert [(str(a), u, i) for a, u, i in hostplatform._listening(v6, 32, 41202)] == [
        ("::ffff:127.0.0.1", 1000, "73423"), ("::1", 1000, "73424")]


# -- endpoint, roles, thinking -----------------------------------------------------

def test_linux_local_endpoint_is_the_launchers_engine(as_linux, engine_env):
    from service.config.endpoints import endpoint, role_target
    ep = endpoint()
    assert (ep.name, ep.base_url, ep.managed, ep.provider, ep.api_prefix, ep.credential_ref) == (
        "local", "http://127.0.0.1:41234", True, "llama-server", "/v1", "linux_engine")
    assert ep.api_key() == ENGINE_KEY
    for role in ("agent", "fast", "router", "general"):
        target = role_target(role)
        assert target.endpoint == ep
        assert target.model == hostplatform.LINUX_GENERAL_MODEL
        assert target.context_window == 16384
    assert role_target("embedding").model != hostplatform.LINUX_GENERAL_MODEL


def test_linux_local_endpoint_refuses_without_launcher_settings(as_linux, monkeypatch, tmp_path):
    from service.config.endpoints import endpoint
    with pytest.raises(EndpointConfigurationError, match="HARBOR_ENGINE_URL"):
        endpoint()
    monkeypatch.setenv("HARBOR_ENGINE_URL", "http://127.0.0.1:41234")
    with pytest.raises(EndpointConfigurationError, match="unauthenticated"):
        endpoint()
    monkeypatch.setenv("HARBOR_ENGINE_KEY_FILE", str(_key_file(tmp_path, 0o644)))
    with pytest.raises(EndpointConfigurationError, match="0600"):
        endpoint().api_key()


def test_llama_server_profile_and_key_are_never_configurable(as_linux, engine_env):
    from service.config.endpoints import Endpoint, endpoint_from_config
    for cfg in ({"base_url": "http://127.0.0.1:41234", "provider": "llama-server"},
                {"base_url": "https://example.invalid", "provider": "llama-server"},
                {"base_url": "http://127.0.0.1:41234", "credential_ref": "linux_engine"}):
        with pytest.raises(EndpointConfigurationError):
            endpoint_from_config("local", cfg)
        with pytest.raises(EndpointConfigurationError):
            endpoint_from_config("cloud", cfg)
    # The key goes only to the managed Linux engine endpoint.
    stray = Endpoint("cloud", "https://example.invalid", "linux_engine", False, 5.0, "openai-compatible")
    with pytest.raises(EndpointConfigurationError):
        stray.api_key()


def test_macos_ignores_the_engine_variables(as_macos, engine_env):
    from service.config.endpoints import Endpoint, endpoint
    from service.config import model_context_window, role_to_model
    ep = endpoint()
    assert (ep.provider, ep.credential_ref) == ("omlx", "local_omlx")
    assert role_to_model("agent") != hostplatform.LINUX_GENERAL_MODEL
    assert model_context_window(hostplatform.LINUX_GENERAL_MODEL) == 8000
    linux = Endpoint("local", "http://127.0.0.1:41234", "linux_engine", True, 10.0, "llama-server")
    with pytest.raises(EndpointConfigurationError):
        linux.api_key()


def test_thinking_rules_for_the_linux_model(as_linux, engine_env):
    from service.config import (no_thinking_kwargs, thinking_after_tool_required,
                                thinking_kwargs, is_tool_capable)
    model = hostplatform.LINUX_GENERAL_MODEL
    assert no_thinking_kwargs(model) == {"chat_template_kwargs": {"enable_thinking": False}}
    assert thinking_kwargs(model, on=True) == {}
    assert thinking_after_tool_required(model)
    assert is_tool_capable(model)


def test_thinking_rules_unchanged_on_macos(as_macos):
    from service.config import no_thinking_kwargs, thinking_after_tool_required
    # Gemma 4 family prefixes (including E2B / QAT variants) match on every platform.
    assert no_thinking_kwargs(hostplatform.LINUX_GENERAL_MODEL) == {
        "chat_template_kwargs": {"enable_thinking": False}}
    assert thinking_after_tool_required(hostplatform.LINUX_GENERAL_MODEL)
    assert no_thinking_kwargs("gemma-4-E4B-it-oQ4e-mtp") == {
        "chat_template_kwargs": {"enable_thinking": False}}
    # Non-Gemma models remain untouched on macOS.
    assert no_thinking_kwargs("qwen3-8b-4bit") == {}
    assert not thinking_after_tool_required("qwen3-8b-4bit")


# -- tools and sandboxes -----------------------------------------------------------

# What a Linux Harbor offers the model: the web, files and documents, arithmetic, memory
# and saved knowledge, and its own status.
LINUX_TOOLS = {
    "calculate", "convert_units", "world_time",
    "web_search", "web_fetch", "wikipedia_summary", "get_weather", "get_stock_price",
    "find_place", "travel_time",
    "list_dir", "read_file", "write_file", "move_path", "write_document", "spreadsheet_ops",
    "remember", "recall", "forget", "search_conversations",
    "read_knowledge", "save_knowledge", "edit_knowledge", "delete_knowledge",
    "harbor_capabilities", "harbor_mcp", "harbor_status",
}

def test_mac_only_tools_are_hidden_on_linux(monkeypatch):
    import service.skills.tools  # noqa: F401
    import service.tools  # noqa: F401
    from service.tools.registry import REGISTRY, routable_tool_names
    for name in [*hostplatform.MAC_ONLY_TOOLS, *LINUX_TOOLS]:
        monkeypatch.setattr(REGISTRY[name], "unavailable_reason", REGISTRY[name].unavailable_reason)
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    assert hostplatform.hide_mac_only_tools() == []
    assert "open_app" in routable_tool_names()
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    hidden = hostplatform.hide_mac_only_tools()
    assert set(hidden) == set(hostplatform.MAC_ONLY_TOOLS)
    assert REGISTRY["open_app"].unavailable_reason == "This needs macOS; it isn't available in the Linux build yet."
    assert REGISTRY["view_emails"].unavailable_reason == "Mail isn't available in the Linux build yet."
    routable = routable_tool_names()
    assert not (set(hostplatform.MAC_ONLY_TOOLS) & routable)
    # Exactly these are offered on Linux: a tool added to the registry later must be
    # placed on one side or the other on purpose.
    assert {name for name in routable if not REGISTRY[name].internal} == LINUX_TOOLS


def test_a_switch_cannot_bring_a_hidden_tool_back_on_linux(monkeypatch):
    import service.tools  # noqa: F401
    from service.tools import behavior_tools
    from service.tools.registry import REGISTRY
    for name in behavior_tools.BEHAVIOR_TOOL_NAMES:
        monkeypatch.setattr(REGISTRY[name], "unavailable_reason", "Behavior learning is off (invented).")
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    hostplatform.hide_mac_only_tools()
    monkeypatch.setattr(behavior_tools, "_unavailable", lambda: "")
    behavior_tools.sync_availability()
    for name in behavior_tools.BEHAVIOR_TOOL_NAMES:
        assert REGISTRY[name].unavailable_reason == hostplatform.MAC_ONLY_TOOLS[name]
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    behavior_tools.sync_availability()
    assert all(REGISTRY[name].unavailable_reason == "" for name in behavior_tools.BEHAVIOR_TOOL_NAMES)


def test_every_hidden_reason_is_a_whole_sentence():
    # A request only a hidden tool could meet is answered with the reason itself.
    for name, reason in hostplatform.MAC_ONLY_TOOLS.items():
        assert reason[0].isupper() and reason.endswith(".") and "Linux build" in reason, name


def test_the_model_is_told_what_the_linux_build_lacks(monkeypatch):
    from service.router import model_led
    spec = model_led.ToolSpec(name="calculate", description="invented", parameters={}, category="compute")
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    assert wording.index_note() not in model_led.CapabilityCatalog.build([spec]).prompt()
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    for compact in (False, True):
        assert wording.index_note() in model_led.CapabilityCatalog.build([spec]).prompt(compact=compact)


def test_questions_about_harbor_get_the_linux_answer(monkeypatch):
    import asyncio
    import service.tools  # noqa: F401
    from service.tools import misc_t1
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    for topic in ("", "identity", "privacy", "howto"):
        text = misc_t1.harbor_capabilities(topic=topic)
        assert text == wording.about()
    asked = misc_t1.harbor_capabilities(query="can you send texts and read my email?")
    assert asked.startswith("Mail isn't available in the Linux build yet.")
    assert "Messages isn't available" in asked and asked.endswith(wording.about())
    from service import model_only
    hint = model_only.harbor_self_hint()
    assert "Linux build" in hint and "Option-Space" not in hint and "notch" not in hint
    from pathlib import Path
    from service.tools import builtin
    denied = builtin._tcc_message(Path("/invented/place"), "reading")
    assert "permission denied" in denied and "macOS" not in denied and "System Settings" not in denied
    assert "Mac" not in wording.about() and "notch" not in wording.about()
    assert "Mac" not in wording.NO_SWITCHES and "notch" not in wording.NO_SWITCHES
    assert "Linux build" in asyncio.run(misc_t1.harbor_status(topic="sync"))


@pytest.mark.parametrize("query, tools", [
    # A word inside another word, or a file kind, is not a question about that ability.
    ("can you edit text files?", []),
    ("can you read a text file for me?", []),
    ("can you open a text editor?", []),
    ("what can you do with my context", []),
    ("can you prevent typos in a file?", []),
    ("can you eventually learn this?", []),
    ("can you help with my history essay?", []),
    ("can you help me study for a history test?", []),
    ("can you open a notebook file?", []),
    ("write some footnotes", []),
    ("noted, thanks", []),
    # The abilities themselves still get their sentence.
    ("can you send texts?", ["view_messages"]),
    ("can you text Dana?", ["view_messages"]),
    ("can you send a text to Dana?", ["view_messages"]),
    ("can you read my text messages?", ["view_messages"]),
    ("do you do texting?", ["view_messages"]),
    ("can you write plain text?", ["view_messages"]),
    ("send texts and read my email?", ["view_emails", "view_messages"]),
    ("can you add an event to my calendar?", ["get_upcoming"]),
    ("what events do I have today?", ["get_upcoming"]),
    ("can you set a reminder?", ["add_reminder"]),
    ("can you set a timer?", ["set_timer"]),
    ("can you search my notes?", ["search_notes"]),
    ("make a note for me", ["search_notes"]),
    ("can you look up a contact?", ["lookup_contact"]),
    ("can you search my browser history?", ["search_browser_history"]),
    ("can you read my browser history file?", ["search_browser_history"]),
    ("what's in my browsing history?", ["search_browser_history"]),
    ("can you search my history?", ["search_browser_history"]),
    ("can you search my history for the recipe site?", ["search_browser_history"]),
    ("can you summarize my chat history?", ["search_browser_history"]),
    ("tell me the history of Rome", ["search_browser_history"]),
    ("can you do a history search?", ["search_browser_history"]),
    ("open my history page", ["search_browser_history"]),
    ("delete history items", ["search_browser_history"]),
    ("can you help with my history homework?", []),
    ("I have a history class at noon", []),
    ("do you use skills?", ["use_skill"]),
    ("can you check my gmail?", ["view_emails"]),
])
def test_linux_ability_sentences_match_whole_words(monkeypatch, query, tools):
    import service.tools  # noqa: F401
    from service.tools import misc_t1
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    text = misc_t1.harbor_capabilities(query=query)
    assert text.endswith(wording.about())
    said = [line for line in text[:-len(wording.about())].split("\n\n") if line]
    assert said == list(dict.fromkeys(hostplatform.MAC_ONLY_TOOLS[t] for t in tools))


def test_mac_only_reason_names_real_tools():
    import service.skills.tools  # noqa: F401 - registers use_skill
    import service.tools  # noqa: F401 - registers every built-in tool
    from service.tools.registry import REGISTRY
    assert set(hostplatform.MAC_ONLY_TOOLS) <= set(REGISTRY)


def test_mac_only_reason_is_empty_on_macos(as_macos):
    assert all(hostplatform.mac_only_reason(name) == "" for name in hostplatform.MAC_ONLY_TOOLS)


def test_skill_tools_are_not_offered_on_linux_without_a_sandbox(monkeypatch):
    from pathlib import Path
    import service.skills as skills
    from service.skills import tools as skill_tools
    from service.tools.registry import REGISTRY
    skill = skills.Skill(name="fixture-linux", description="invented", body="",
                         path=Path("/nonexistent") / "fixture-linux",
                         tools=[{"name": "fixture_linux_tool", "description": "invented", "command": "true"}])
    try:
        monkeypatch.setattr(hostplatform, "IS_LINUX", False)
        assert skill_tools.register_skill_tools({"fixture-linux": skill}) == ["fixture_linux_tool"]
        monkeypatch.setattr(hostplatform, "IS_LINUX", True)
        monkeypatch.setattr("service.linux.sandbox.known", lambda: ("missing", None))
        assert skill_tools.register_skill_tools({"fixture-linux": skill}) == []
        assert "fixture_linux_tool" not in REGISTRY
    finally:
        monkeypatch.setattr(hostplatform, "IS_LINUX", False)
        skill_tools.register_skill_tools({})


def test_linux_hardware_reads_proc(tmp_path):
    from service.setup import hardware
    (tmp_path / "meminfo").write_text("MemTotal:       16314284 kB\nMemFree: 1 kB\n")
    (tmp_path / "cpuinfo").write_text("processor\t: 0\nmodel name\t: Example CPU 9000\n")
    found = hardware._linux_hardware(tmp_path)
    assert (found.chip, found.ram_gb, found.tier) == ("Example CPU 9000", 16, "standard")
    assert hardware._linux_hardware(tmp_path / "absent") == hardware.Hardware("Unknown CPU", 0)


def test_setup_guide_names_the_linux_engine(as_linux):
    from service.setup import guide
    from service.setup.hardware import Hardware
    for running, state in ((True, "ok"), (False, "warn")):
        status = guide.build_status(
            hardware=Hardware("Example CPU", 16), omlx=guide.OmlxState(False, running),
            installed=[hostplatform.LINUX_GENERAL_MODEL] if running else [], models_source="live",
            roles={}, externals=[], tool_capable=[])
        engine = next(c for c in status["checks"] if c["id"] == "engine")
        assert engine["state"] == state and "llama.cpp" in engine["title"]


def test_macos_privacy_names_version_aware():
    assert hostplatform.uses_files_and_folders("15.5") is False
    assert hostplatform.uses_files_and_folders("26.4") is False
    assert hostplatform.uses_files_and_folders("27.3") is False
    assert hostplatform.uses_files_and_folders("27.4") is True
    assert hostplatform.uses_files_and_folders("28.0") is True

    assert hostplatform.files_access_name("27.3") == "Full Disk Access"
    assert hostplatform.files_access_name("27.4") == "Files & Folders"
    assert "Full Disk Access" in hostplatform.files_access_path(">", "27.3")
    assert "Files & Folders > Harbor (\u24d8) > +" in hostplatform.files_access_path(">", "27.4")

    assert hostplatform.accessibility_names("26.4") == ("Accessibility access", "Accessibility")
    assert hostplatform.accessibility_names("27.2") == (
        "Device Control and Data Access (called Accessibility before macOS 27)",
        "Device Control and Data Access",
    )
    assert hostplatform.accessibility_names("27.3") == (
        "System & App Protection Override (formerly Accessibility)",
        "System & App Protection Override",
    )
    assert hostplatform.accessibility_pane_name("27.4") == "System & App Protection Override"
    assert hostplatform.accessibility_pane_name("26.4") == "Accessibility"
