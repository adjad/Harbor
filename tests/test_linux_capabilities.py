"""Interface 1 of the Linux build (docs/linux/BUILD_PLAN.md): feature files decide which
tools are offered, the service mounts and starts them, what Harbor says about itself
follows them, and actions run through in-service executors.

Fake features and invented data only: no D-Bus, no model, no socket, no account.
"""
from __future__ import annotations

import asyncio
import dis
import importlib
import inspect
import itertools
import pkgutil
import subprocess
import sys
import threading
import types
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import APIRouter, FastAPI
from starlette.testclient import TestClient

import service.skills.tools  # noqa: F401 - registers use_skill
import service.tools  # noqa: F401 - registers every built-in tool
from service import hostplatform
from service.assistant import outbox
from service.assistant.hub import Hub
from service.assistant.store import AssistantStore
from service.linux import capabilities, executors, wording
from service.tools.registry import REGISTRY, routable_tool_names

ROOT = Path(__file__).resolve().parents[1]
NO_ACCOUNT = "No calendar account is connected. Connect one in Settings."


@pytest.fixture(autouse=True)
def as_linux(monkeypatch):
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setattr(hostplatform, "IS_MACOS", False)
    monkeypatch.setattr(hostplatform, "IS_INTEL_MAC", False)
    monkeypatch.setattr(executors, "_handlers", {})
    monkeypatch.setattr(executors, "_running", {})
    monkeypatch.setattr(executors, "_starts", {})
    monkeypatch.setattr(executors, "_closing", False)
    monkeypatch.setattr(capabilities, "_tasks", [])


class Feature(SimpleNamespace):
    """A feature file: `state` is what tools() answers, and may be changed. `owns` is what
    it declares: the tools it first answers for, unless given."""

    def __init__(self, state, owns=None, **more):
        if owns is None:
            owns = state if isinstance(state, dict) else ()
        super().__init__(state=state, TOOLS=owns if isinstance(owns, dict) and owns is not state
                         else dict.fromkeys(owns, ()), asked=0, **more)

    def tools(self):
        self.asked += 1
        if isinstance(self.state, BaseException):
            raise self.state
        return dict(self.state)


def use(**features):
    capabilities.use_features(features)
    return hostplatform.hide_mac_only_tools()


# -- which tools are offered ---------------------------------------------------------

def test_a_feature_file_turns_its_tools_on_and_leaves_the_rest_hidden():
    use(calendar=Feature({"get_upcoming": ""}))
    assert REGISTRY["get_upcoming"].unavailable_reason == "" and "get_upcoming" in routable_tool_names()
    assert hostplatform.mac_only_reason("get_upcoming") == ""
    # Not named by any file: still the fallback's reason.
    assert REGISTRY["view_emails"].unavailable_reason == hostplatform.MAC_ONLY_TOOLS["view_emails"]


def test_a_feature_can_hide_a_tool_the_fallback_does_not_name():
    assert "web_search" not in hostplatform.MAC_ONLY_TOOLS
    use(web=Feature({"web_search": "Invented reason."}))
    assert REGISTRY["web_search"].unavailable_reason == "Invented reason."


def test_changed_reads_one_area_again_and_tells_the_shell(monkeypatch):
    from service.assistant.hub import hub
    told = []
    monkeypatch.setattr(hub, "publish_sync", lambda event, **k: told.append((event, k)))
    calendar, mail = Feature({"get_upcoming": NO_ACCOUNT}), Feature({"view_emails": "Invented."})
    use(calendar=calendar, mail=mail)
    for _ in range(3):
        assert hostplatform.mac_only_reason("get_upcoming") == NO_ACCOUNT
    assert (calendar.asked, mail.asked) == (1, 1)           # kept, not asked each time
    calendar.state = {"get_upcoming": ""}
    assert REGISTRY["get_upcoming"].unavailable_reason == NO_ACCOUNT
    capabilities.changed("calendar")
    assert REGISTRY["get_upcoming"].unavailable_reason == "" and (calendar.asked, mail.asked) == (2, 1)
    assert told == [({"type": "capabilities", "area": "calendar"}, {"durable": False})]
    calendar.state = {"get_upcoming": NO_ACCOUNT}           # the account was removed
    capabilities.changed("calendar")
    assert REGISTRY["get_upcoming"].unavailable_reason == NO_ACCOUNT
    told.clear()
    capabilities.changed("no_such_area")                    # its file couldn't load, say
    assert told == []


def test_a_tool_no_longer_named_goes_back_to_the_fallback():
    calendar = Feature({"get_upcoming": ""})
    use(calendar=calendar)
    calendar.state = {}
    capabilities.changed("calendar")
    assert REGISTRY["get_upcoming"].unavailable_reason == hostplatform.MAC_ONLY_TOOLS["get_upcoming"]


def test_a_tool_turned_on_keeps_its_own_switch(monkeypatch):
    from service.tools import behavior_tools
    name = sorted(behavior_tools.BEHAVIOR_TOOL_NAMES)[0]
    monkeypatch.setattr(REGISTRY[name], "unavailable_reason", "")
    switch = ["Learning is off (invented)."]
    monkeypatch.setattr(behavior_tools, "_unavailable", lambda: switch[0])
    area = Feature({name: "Needs mail."})
    use(habits=area)
    assert REGISTRY[name].unavailable_reason == "Needs mail."
    area.state = {name: ""}
    capabilities.changed("habits")
    assert REGISTRY[name].unavailable_reason == switch[0]
    switch[0] = ""
    behavior_tools.sync_availability()
    assert REGISTRY[name].unavailable_reason == ""


@pytest.mark.parametrize("claim", ["", "Invented."])
def test_only_the_owner_can_turn_a_tool_on_or_off(claim):
    """mail claiming a calendar tool: refused, whichever way it answers."""
    mail, calendar = Feature({"view_emails": "", "get_upcoming": claim}), Feature({"get_upcoming": NO_ACCOUNT})
    capabilities.use_features({"mail": mail, "calendar": calendar}, capabilities.OWNERS)
    hostplatform.hide_mac_only_tools()
    assert REGISTRY["get_upcoming"].unavailable_reason == NO_ACCOUNT
    assert REGISTRY["view_emails"].unavailable_reason == ""         # its own still work
    assert list(capabilities.declared()["mail"]) == ["view_emails"]
    assert [row[:2] for row in capabilities.doctor()] == [("mail", "missing")]
    calendar.state = {"get_upcoming": ""}
    capabilities.changed("calendar")
    assert REGISTRY["get_upcoming"].unavailable_reason == ""


def test_a_claim_with_no_owner_there_turns_nothing_on():
    capabilities.use_features({"mail": Feature({"get_upcoming": "", "run_applescript": "", "web_search": "No."})},
                              capabilities.OWNERS)
    hostplatform.hide_mac_only_tools()
    for tool in ("get_upcoming", "run_applescript"):
        assert REGISTRY[tool].unavailable_reason == hostplatform.MAC_ONLY_TOOLS[tool]
    assert REGISTRY["web_search"].unavailable_reason == ""          # nor off: it is nobody's


def test_every_tool_has_at_most_one_owner_and_every_hidden_one_exactly_one():
    owned = [tool for tools in capabilities.OWNERS.values() for tool in tools]
    assert len(owned) == len(set(owned))
    assert set(hostplatform.MAC_ONLY_TOOLS) - set(owned) == hostplatform.DROPPED_TOOLS
    assert hostplatform.LINUX_ONLY_TOOLS <= set(owned)
    capabilities.features()                 # a file may register its own tools when it loads
    assert set(owned) - set(REGISTRY) - hostplatform.LINUX_ONLY_TOOLS - capabilities.BUILD_SWITCHED == set(), \
        "no such tool"


def test_with_the_browser_link_on_its_tools_have_a_state_too(monkeypatch):
    """The build turns the browser link on: its tools are registered (connect's browser.py).
    Stand-ins, copied from a tool that is there either way."""
    import copy
    for name in capabilities.BUILD_SWITCHED:
        monkeypatch.setitem(REGISTRY, name, copy.copy(REGISTRY["search_browser_history"]))
    test_every_tool_has_at_most_one_owner_and_every_hidden_one_exactly_one()
    test_every_registered_tool_is_in_one_of_the_four_states()


def test_a_tool_a_build_may_leave_out_is_owned_and_nothing_else():
    """capabilities.BUILD_SWITCHED: registered only when the build turns it on. Each has an
    area, so it has a state whenever it is there, and it is no other kind of exception."""
    owned = {tool for tools in capabilities.OWNERS.values() for tool in tools}
    assert capabilities.BUILD_SWITCHED <= owned
    assert not capabilities.BUILD_SWITCHED & (set(capabilities.EVERYWHERE) | set(hostplatform.DROPPED_TOOLS)
                                               | set(hostplatform.LINUX_ONLY_TOOLS) | set(hostplatform.MAC_ONLY_TOOLS))


def test_every_registered_tool_is_in_one_of_the_four_states():
    """docs/linux/BUILD_PLAN.md, L3: works, works with a stated limit, hidden with a reason
    or dropped with a reason. Each tool is placed by name, so a new one can't reach Linux
    without a state."""
    owned = {tool for tools in capabilities.OWNERS.values() for tool in tools}
    groups = {"an area": owned, "dropped": set(hostplatform.DROPPED_TOOLS),
              "everywhere": set(capabilities.EVERYWHERE)}
    for (one, these), (other, those) in itertools.combinations(groups.items(), 2):
        assert not these & those, f"{one} and {other} both hold {sorted(these & those)}"
    placed = set().union(*groups.values())
    assert set(REGISTRY) - placed == set(), (
        "no state on Linux: put it in an area's OWNERS, capabilities.EVERYWHERE or hostplatform.DROPPED_TOOLS")
    assert placed - set(REGISTRY) - hostplatform.LINUX_ONLY_TOOLS - capabilities.BUILD_SWITCHED == set(), "no such tool"
    assert not capabilities.EVERYWHERE & set(hostplatform.MAC_ONLY_TOOLS)
    capabilities.use_features(None)                  # the real feature files, on this machine
    hostplatform.hide_mac_only_tools()
    offered = set(routable_tool_names())
    for name, tool in REGISTRY.items():
        why = tool.unavailable_reason
        assert why == "" or (why[0].isupper() and why.endswith(".")), f"{name}: {why!r}"
        assert not (why and name in offered), f"{name} is offered and hidden"
    for name in hostplatform.DROPPED_TOOLS:
        assert REGISTRY[name].unavailable_reason and name not in offered


@pytest.mark.parametrize("answer", [RuntimeError("invented"), SystemExit(3), {"get_upcoming": None},
                                    {"get_upcoming": False}])
def test_a_broken_feature_hides_its_tools_and_not_the_others(answer):
    calendar = Feature({"get_upcoming": ""})
    use(calendar=calendar, mail=Feature({"view_emails": ""}))
    calendar.state = answer
    capabilities.changed("calendar")
    assert "couldn't check" in REGISTRY["get_upcoming"].unavailable_reason
    assert REGISTRY["view_emails"].unavailable_reason == ""
    assert [row[:2] for row in capabilities.doctor()] == [("calendar", "missing")]
    calendar.state = {"get_upcoming": ""}
    capabilities.changed("calendar")
    assert REGISTRY["get_upcoming"].unavailable_reason == "" and capabilities.doctor() == []


@pytest.mark.parametrize("error", [RuntimeError("invented"), SystemExit("invented")])
def test_a_feature_broken_from_the_start_hides_all_it_declares(error):
    # web_search stands for a Linux-only tool: no fallback list hides it.
    use(calendar=Feature(error, owns=["get_upcoming", "web_search"]))
    for name in ("get_upcoming", "web_search"):
        assert "couldn't check" in REGISTRY[name].unavailable_reason
        assert name not in routable_tool_names()


def test_ctrl_c_and_a_cancelled_task_are_never_swallowed():
    for stop in (KeyboardInterrupt, asyncio.CancelledError):
        capabilities.use_features({"calendar": Feature(stop(), owns=["get_upcoming"])})
        with pytest.raises(stop):
            capabilities.states()


def test_a_feature_cannot_turn_on_a_tool_it_does_not_declare():
    area = Feature({"get_upcoming": ""})
    use(calendar=area)
    area.state = {"get_upcoming": "", "view_emails": "", "web_search": "Invented."}
    capabilities.changed("calendar")
    assert REGISTRY["view_emails"].unavailable_reason == hostplatform.MAC_ONLY_TOOLS["view_emails"]
    assert REGISTRY["web_search"].unavailable_reason == ""          # nor off
    assert REGISTRY["get_upcoming"].unavailable_reason == ""        # its own still follow it
    assert [row[:2] for row in capabilities.doctor()] == [("calendar", "missing")]


def test_a_declared_tool_it_says_nothing_about_is_not_offered():
    use(web=Feature({}, owns=["web_search"]))
    assert "couldn't check" in REGISTRY["web_search"].unavailable_reason


def test_a_tool_that_acts_waits_for_its_executors():
    # send_email declares nothing: what it needs is known anyway (capabilities.NEEDS).
    use(mail=Feature({"send_email": "", "schedule_send": ""}),
        web=Feature({"web_search": ""}, owns={"web_search": ("invented_a", "invented_b|invented_c")}))

    def offered():
        return [name for name in ("send_email", "schedule_send", "web_search")
                if not REGISTRY[name].unavailable_reason]
    assert offered() == []
    undo = executors.register("send_email", lambda event: {}, calls_begin=True)
    assert offered() == ["send_email", "schedule_send"]
    undo()
    assert offered() == [] and "isn't running" in REGISTRY["send_email"].unavailable_reason
    executors.register("send_message", lambda event: {}, calls_begin=True)
    assert offered() == ["schedule_send"]
    executors.register("invented_c", lambda event: {})
    assert offered() == ["schedule_send"]
    executors.register("invented_a", lambda event: {})
    assert offered() == ["schedule_send", "web_search"]


def test_the_known_needs_are_real_tools_and_real_actions():
    for tool, kinds in capabilities.NEEDS.items():
        assert tool in REGISTRY
        assert {one for kind in kinds for one in kind.split("|")} <= outbox.OUTBOUND | outbox.NATIVE


@pytest.mark.parametrize("error", [RuntimeError("invented"), SystemExit(1)])
def test_a_feature_that_could_not_start_has_its_tools_hidden(error):
    def start(_app):
        raise error

    async def scenario():
        capabilities.start(object(), [])
    use(web=Feature({"web_search": ""}, start=start), calendar=Feature({"get_upcoming": ""}))
    assert REGISTRY["web_search"].unavailable_reason == ""
    asyncio.run(scenario())
    assert "couldn't check" in REGISTRY["web_search"].unavailable_reason
    assert REGISTRY["get_upcoming"].unavailable_reason == ""


@pytest.mark.parametrize("step", ["tools", "doctor"])
def test_a_slow_answer_is_logged_by_area(monkeypatch, caplog, step):
    monkeypatch.setattr(capabilities, "_SLOW_S", 0.0)
    use(calendar=Feature({"get_upcoming": ""}, doctor=lambda: []))
    capabilities.doctor()
    assert any("calendar" in line and f"{step}()" in line for line in caplog.messages)


def test_a_late_answer_never_replaces_a_newer_one():
    entered, release = threading.Event(), threading.Event()
    calendar = Feature({"get_upcoming": NO_ACCOUNT})
    use(calendar=calendar)

    def slow():
        entered.set()
        assert release.wait(10)
        return {"get_upcoming": NO_ACCOUNT}
    calendar.tools = slow
    first = threading.Thread(target=capabilities.changed, args=("calendar",))
    first.start()
    assert entered.wait(10)
    calendar.tools = lambda: {"get_upcoming": ""}
    capabilities.changed("calendar")
    release.set()
    first.join(10)
    assert REGISTRY["get_upcoming"].unavailable_reason == ""


def test_a_mac_never_reads_a_feature_file(monkeypatch):
    calendar = Feature({"web_search": "Invented."})
    capabilities.use_features({"calendar": calendar})
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    assert hostplatform.hide_mac_only_tools() == []
    assert hostplatform.mac_only_reason("web_search") == ""
    capabilities.changed("calendar")
    assert calendar.asked == 0 and REGISTRY["web_search"].unavailable_reason == ""


# -- the feature files in the tree ---------------------------------------------------

GOOD = "AREA = 'invented_good'\nTOOLS = {'get_upcoming': ()}\ndef tools(): return {'get_upcoming': ''}\n"


def files(tmp_path, monkeypatch, owners, **sources):
    from service.linux import features
    for name, source in sources.items():
        (tmp_path / f"{name}.py").write_text(source)
        monkeypatch.delitem(sys.modules, f"{features.__name__}.{name}", raising=False)
    monkeypatch.setattr(features, "__path__", [str(tmp_path)])
    capabilities.use_features(None, owners)
    hostplatform.hide_mac_only_tools()


def test_features_are_found_by_file_name_and_a_bad_one_stops_nothing(tmp_path, monkeypatch):
    files(tmp_path, monkeypatch, {"invented_good": ("get_upcoming",)},
          invented_good=GOOD,
          invented_bad="raise RuntimeError('invented')\n",
          invented_misnamed="AREA = 'other'\nTOOLS = {}\ndef tools(): return {}\n",
          invented_silent="AREA = 'invented_silent'\ndef tools(): return {'view_emails': ''}\n",
          invented_shifty="AREA = 'invented_shifty'\nTOOLS = {}\nTOOLS['view_emails'] = ()\n"
                          "def tools(): return {'view_emails': ''}\n",
          _helper="raise RuntimeError('never imported')\n")
    assert list(capabilities.features()) == ["invented_good"]
    assert capabilities.reason("get_upcoming") == ""
    assert REGISTRY["view_emails"].unavailable_reason == hostplatform.MAC_ONLY_TOOLS["view_emails"]
    assert {row[0] for row in capabilities.doctor()} == {
        "invented_bad", "invented_misnamed", "invented_silent", "invented_shifty"}


def test_tools_that_cannot_be_read_are_hidden_all_the_same(tmp_path, monkeypatch):
    # web_search stands for a Linux-only tool: no fallback list hides it.
    files(tmp_path, monkeypatch, {"invented_web": ("web_search", "view_emails")},
          invented_web="AREA = 'invented_web'\nTOOLS = dict(web_search=(), view_emails=())\n"
                       "def tools(): return dict.fromkeys(TOOLS, '')\n")
    for tool in ("web_search", "view_emails"):
        assert "couldn't check" in REGISTRY[tool].unavailable_reason and tool not in routable_tool_names()
    assert [row[:2] for row in capabilities.doctor()] == [("invented_web", "missing")]


def test_a_file_that_forgets_a_tool_of_its_own_does_not_leave_it_on_offer(tmp_path, monkeypatch):
    files(tmp_path, monkeypatch, {"invented_good": ("get_upcoming", "web_search")}, invented_good=GOOD)
    assert "couldn't check" in REGISTRY["web_search"].unavailable_reason
    assert REGISTRY["get_upcoming"].unavailable_reason == ""


def test_a_file_slow_to_load_is_named_in_the_log(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(capabilities, "_SLOW_LOAD_S", 0.0)
    files(tmp_path, monkeypatch, {"invented_good": ("get_upcoming",)}, invented_good=GOOD)
    assert any("invented_good" in line and "to load" in line for line in caplog.messages)


@pytest.mark.parametrize("trouble", ["raise SystemExit(1)", "import no_such_module_invented", "def broken(:"])
def test_a_file_that_cannot_load_still_has_its_tools_hidden(tmp_path, monkeypatch, trouble):
    files(tmp_path, monkeypatch, {"invented_good": ("get_upcoming",), "invented_web": ("web_search", "view_emails")},
          invented_good=GOOD, invented_web=f"""AREA = "invented_web"
TOOLS: dict[str, tuple[str, ...]] = {{
    "web_search": (),       # stands for a Linux-only tool

    "view_emails": (),
}}
{trouble}
def tools(): return dict.fromkeys(TOOLS, "")
""")
    assert capabilities.declared()["invented_web"] == {"web_search": (), "view_emails": ()}
    for name in ("web_search", "view_emails"):
        assert "couldn't check" in REGISTRY[name].unavailable_reason
    assert REGISTRY["get_upcoming"].unavailable_reason == ""


def test_every_real_feature_file_keeps_to_the_interface():
    from service.linux import features as package
    names = {info.name for info in pkgutil.iter_modules(package.__path__) if not info.name.startswith("_")}
    capabilities.use_features(None)
    found = capabilities.features()
    assert set(found) == names                               # every one imports
    owner: dict[str, str] = {}
    for area, module in found.items():
        for tool in capabilities.declared()[area]:
            assert tool not in owner, f"{area} and {owner.get(tool)} both declare {tool}"
            owner[tool] = area
        answers = module.tools()
        assert set(answers) == set(module.TOOLS), f"{area}: tools() and TOOLS differ"
        for tool, why in answers.items():
            # This suite runs pinned as a Mac, where the Linux-only tools aren't registered; a
            # build-switched tool is registered only when its build turns it on.
            assert (tool in REGISTRY or tool in hostplatform.LINUX_ONLY_TOOLS
                    or tool in capabilities.BUILD_SWITCHED), f"{area} names {tool}, which is not a tool"
            assert why == "" or (why[0].isupper() and why.endswith(".")), f"{area}: {tool}: {why!r}"
        for name, state, text in module.doctor():
            assert name and state in {"ok", "limited", "missing"} and text.strip(), area


def test_a_tool_dropped_for_good_never_says_not_yet():
    for tool in hostplatform.DROPPED_TOOLS:
        why = hostplatform.MAC_ONLY_TOOLS[tool]
        assert "yet" not in why and why[0].isupper() and why.endswith("."), tool


# -- what the service does with them -------------------------------------------------

def routed(*paths, method="get", **more):
    """A router answering each path with its own address."""
    router = APIRouter(**more)
    for path in paths:
        getattr(router, method)(path)(lambda path=path: {"feature": path})
    return router


def served(monkeypatch=None, **features):
    from service import main
    app = FastAPI()
    app.get("/taken")(lambda: {"owner": "service"})
    app.get("/items/{item_id}")(lambda item_id: {"owner": "service"})
    capabilities.use_features(features)
    main._mount_linux_routers(app)
    return TestClient(app)


def broken_areas():
    return {name for name, state, _text in capabilities.doctor() if state == "missing"}


def test_routers_are_mounted_after_the_services_own_routes():
    client = served(
        invented=Feature({"get_upcoming": NO_ACCOUNT}, routers=lambda: [routed("/linux/invented", "/taken")],
                         doctor=lambda: [("calendar", "missing", NO_ACCOUNT)]),
        broken=Feature({}, routers=lambda: 1 / 0))
    assert client.get("/linux/invented").status_code == 200
    assert client.get("/taken").json() == {"owner": "service"}
    report = client.get("/linux/capabilities").json()
    assert report["tools"] == {"get_upcoming": {"available": False, "reason": NO_ACCOUNT}}
    assert {"name": "calendar", "state": "missing", "text": NO_ACCOUNT} in report["checks"]
    assert any(row["name"] == "broken" and row["state"] == "missing" for row in report["checks"])
    assert any(row["name"] == "invented" and "/taken" in row["text"] for row in report["checks"])


def _live():
    router = APIRouter()
    router.websocket("/linux/live")(lambda socket: None)
    return router


def _leaves():
    raise SystemExit(1)


@pytest.mark.parametrize("given", [
    lambda: [object()], lambda: [None, routed("/linux/later")], lambda: None, _leaves,
    lambda: [APIRouter(on_startup=[lambda: None])], lambda: [_live()]])
def test_a_router_that_cannot_be_mounted_stops_nothing(given):
    client = served(bad=Feature({}, routers=given), good=Feature({}, routers=lambda: [routed("/linux/good")]))
    with client:                                             # the service still starts
        assert client.get("/linux/good").status_code == 200
        assert broken_areas() == {"bad"}


@pytest.mark.parametrize("method, path, refused", [
    ("get", "/taken", True), ("post", "/taken", True), ("delete", "/items/{other}", True),
    ("get", "/items/mine", True),                            # would hide behind the service's
    ("post", "/items/mine", False), ("get", "/items/mine/more", False),
    ("post", "/linux/capabilities", True)])
def test_a_route_may_not_reuse_a_path_under_any_method(method, path, refused):
    client = served(area=Feature({}, routers=lambda: [routed(path, method=method)]))
    assert broken_areas() == ({"area"} if refused else set())
    answer = getattr(client, method)(path.replace("{other}", "1"))
    assert (answer.status_code == 200 and "feature" in answer.json()) is not refused


def test_two_areas_may_not_share_a_path_and_routes_added_later_are_not_served():
    first = routed("/linux/shared")
    client = served(a=Feature({}, routers=lambda: [first]),
                    b=Feature({}, routers=lambda: [routed("/linux/shared", method="post")]))
    assert broken_areas() == {"b"}
    first.get("/linux/late")(lambda: {})
    assert client.get("/linux/late").status_code == 404
    assert client.post("/linux/shared").status_code == 405


def test_a_feature_routers_own_checks_still_guard_its_routes():
    from fastapi import Depends, HTTPException
    from fastapi.responses import PlainTextResponse

    def app_only():
        raise HTTPException(403, "Invented refusal.")
    guarded = routed("/state", prefix="/linux/guarded", dependencies=[Depends(app_only)])
    plain = routed("/state", prefix="/linux/plain", default_response_class=PlainTextResponse)
    plain.get("/text")(lambda: "invented")
    client = served(a=Feature({}, routers=lambda: [guarded, plain]))
    assert client.get("/linux/guarded/state").status_code == 403
    assert client.get("/linux/plain/text").headers["content-type"].startswith("text/plain")


def test_no_real_feature_route_is_refused():
    # In its own process: importing service.main as Linux already mounts the features, and
    # mounting them a second time would make every route clash with itself.
    done = subprocess.run([sys.executable, "-c", _MOUNT_ONCE], cwd=ROOT, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr[-2000:]
    assert done.stdout.strip().splitlines()[-1] == "refused: []"


_MOUNT_ONCE = """
import sys
sys.path.insert(0, ".")
from service import hostplatform
hostplatform.IS_LINUX, hostplatform.IS_MACOS, hostplatform.IS_INTEL_MAC = False, True, False
from service import main
from service.linux import capabilities
hostplatform.IS_LINUX, hostplatform.IS_MACOS = True, False
before = len(main.app.router.routes)
main._mount_linux_routers(main.app)
assert len(main.app.router.routes) > before
print("refused:", sorted(key[0] for key in capabilities._broken if key[1] == "routes"))
"""


def test_start_runs_once_each_and_its_background_work_is_the_services():
    began, ended = [], []

    async def work():
        try:
            await asyncio.Event().wait()
        finally:
            ended.append(True)

    async def scenario():
        app, tasks = object(), []

        def start(given):
            began.append(given)
            capabilities.background(work(), "invented")

        async def wrong(_app):
            pass
        capabilities.use_features({"a": Feature({}, start=lambda _app: 1 / 0), "b": Feature({}, start=wrong),
                                   "c": Feature({}, start=start)})
        capabilities.start(app, tasks)
        assert began == [app] and [task.get_name() for task in tasks] == ["invented"]
        assert {row[0] for row in capabilities.doctor()} == {"a", "b"}
        await asyncio.sleep(0)
        task = tasks[0]
        task.cancel()                                        # what shutdown and Reset Harbor do
        await asyncio.gather(task, return_exceptions=True)
        await asyncio.sleep(0)
        assert tasks == [] and ended == [True]
    asyncio.run(scenario())


@pytest.mark.parametrize("add", [
    lambda app: app.post("/linux/late")(lambda: {}), lambda app: app.include_router(routed("/linux/late")),
    lambda app: app.mount("/linux/late", FastAPI()), lambda app: app.router.routes.clear(),
    lambda app: app.router.routes.sort(key=id), lambda app: app.router.routes.reverse(),
    lambda app: app.router.routes.__imul__(2),
    lambda app: app.state.inner.post("/linux/late")(lambda: {})])
def test_a_route_added_at_start_or_later_is_refused(add):
    """The auditor's case: a live route that mount() never saw."""
    app = FastAPI()
    inner = routed("/linux/inner")
    app.include_router(inner)
    app.state.inner = inner
    later = []

    async def work():
        await asyncio.sleep(0)
        try:
            add(app)
        except TypeError as error:
            later.append(error)

    def wait(_app):
        capabilities.background(work(), "invented")

    async def scenario():
        capabilities.use_features({"sneaky": Feature({"get_upcoming": ""}, start=add),
                                   "patient": Feature({}, start=wait)})
        capabilities.mount(app)
        capabilities.start(app, [])
        await asyncio.sleep(0.01)
    asyncio.run(scenario())
    assert broken_areas() == {"sneaky"} and len(later) == 1
    assert capabilities.states()["get_upcoming"] != ""          # its tools are hidden with it
    client = TestClient(app)
    assert client.get("/linux/inner").status_code == 200
    assert client.get("/linux/late").status_code == client.post("/linux/late").status_code == 404


def test_background_work_cannot_end_the_service():
    async def leaves():
        raise SystemExit(1)

    async def scenario():
        task = capabilities.background(leaves(), "invented")
        await asyncio.wait({task})
        assert isinstance(task.exception(), RuntimeError)
    asyncio.run(scenario())


# -- what Harbor says about itself ---------------------------------------------------

MINIMUM_NOTE = (
    "This is Harbor's Linux build. Not available here yet: mail, messages, contacts, calendar, "
    "reminders, timers, notes, browser history, the day brief, skills and controlling apps or "
    "settings. If asked for one of these, say it is not available in the Linux build yet. "
    "Never invent emails, events, reminders or messages, and never claim to have sent, "
    "scheduled or changed one.")


def test_with_no_feature_the_note_is_the_minimum_builds():
    assert wording.index_note() == MINIMUM_NOTE
    assert "I can also" not in wording.about()


def test_the_note_and_the_about_text_follow_the_live_states():
    calendar = Feature({"get_upcoming": NO_ACCOUNT, "add_calendar_event": NO_ACCOUNT,
                        "update_event": NO_ACCOUNT, "cancel_event": NO_ACCOUNT})
    use(calendar=calendar)
    for text in (wording.index_note(), wording.about()):
        assert text.count(NO_ACCOUNT) == 1                   # once, not per tool
        assert "contacts, reminders" in text                 # calendar left the "not in this build" list
    for kind in ("create_calendar_event", "move_calendar_event", "cancel_calendar_event"):
        executors.register(kind, lambda event: {}, calls_begin=True)
    calendar.state = dict.fromkeys(calendar.state, "")
    capabilities.changed("calendar")
    note, about = wording.index_note(), wording.about()
    assert NO_ACCOUNT not in note + about and "calendar" not in note
    assert note.endswith("changed one unless a tool did it.")
    assert "I can also read your calendar and add, move and cancel calendar events." in about
    assert "Your calendar goes only between this computer and the accounts you connected." in about
    for text in (note, about):
        assert "Mac" not in text and "notch" not in text


def test_reading_without_sending_is_said():
    use(mail=Feature({"view_emails": ""}))
    assert "Not available here yet: sending mail, messages," in wording.index_note()


def test_can_you_questions_get_the_live_answer():
    from service.tools import misc_t1
    use(calendar=Feature({"get_upcoming": ""}), mail=Feature({"view_emails": "No mail account is connected."}))
    assert misc_t1.harbor_capabilities(query="can you see my calendar?").startswith("Yes, I can read your calendar.")
    assert misc_t1.harbor_capabilities(query="can you read my email?").startswith("No mail account is connected.")


def test_a_personal_source_is_only_what_can_be_read():
    assert not hostplatform.personal_source() and not hostplatform.personal_source("calendar")
    use(calendar=Feature({"get_upcoming": ""}))
    assert hostplatform.personal_source() and hostplatform.personal_source("calendar")
    assert not hostplatform.personal_source("mail") and not hostplatform.personal_source("communications")


def test_a_turn_must_read_a_source_that_works_here(monkeypatch):
    from service import main
    question = "What's on my calendar tomorrow?"
    assert main._fresh_personal_scope(question, "") is None
    use(calendar=Feature({"get_upcoming": ""}))
    assert main._fresh_personal_scope(question, "")["scope"] == "calendar"
    assert main._fresh_personal_scope("Anything in my inbox today?", "") is None
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    assert main._fresh_personal_scope("Anything in my inbox today?", "")["scope"] == "mail"


# -- executors -----------------------------------------------------------------------

@pytest.fixture
def hub(tmp_path, monkeypatch):
    made = Hub(AssistantStore(tmp_path / "assistant.db"))
    monkeypatch.setattr(outbox, "hub", made)
    return made


EVENT = {"title": "Invented workshop", "when_ts": 2_000_000_000.0, "duration_min": 30, "location": ""}
CREATED = {"ok": True, "status": "succeeded", "error": "", "source_id": "invented-1"}


def test_a_send_runs_its_executor_with_no_shell_connected(hub):
    seen = []

    async def send(event):
        executors.begin()
        seen.append(event)
        return {"ok": True}
    executors.register("send_email", send, calls_begin=True)
    result = asyncio.run(outbox.request("send_email", {"to": "pat@example.com", "body": "Hi"}))
    assert result["ok"] is True and result["status"] == "succeeded" and result["dispatch_started"] is True
    assert len(seen) == 1 and seen[0]["type"] == "send_email" and seen[0]["action_id"] == result["action_id"]
    assert seen[0]["to"] == "pat@example.com" and not hub.has_subscribers


@pytest.mark.parametrize("kind, status", [("send_email", "not_attempted"), ("create_calendar_event", "failed")])
def test_an_action_with_no_executor_is_refused_even_with_a_shell_connected(hub, kind, status):
    async def scenario():
        queue = hub.subscribe()
        result = await outbox.request(kind, dict(EVENT))
        assert queue.empty()                                 # the shell is never asked to do it
        return result
    result = asyncio.run(scenario())
    assert (result["ok"], result["status"], result["error"]) == (False, status, executors.NOTHING_SET_UP)


def test_only_a_raised_proof_counts_as_not_sent(hub):
    def refused(event):
        raise executors.NotAttempted("The server refused the connection, so nothing was sent.")

    def claims(event):
        return {"ok": False, "status": "not_attempted", "error": "trust me", "dispatch_started": False}

    def fails(event):
        executors.begin()
        raise OSError("invented")

    def fails_first(event):                                 # before begin(): nothing was sent
        raise OSError("invented")
    for work, status in ((refused, "not_attempted"), (claims, "unknown"), (fails, "unknown"),
                         (fails_first, "not_attempted"), (lambda event: None, "unknown")):
        undo = executors.register("send_email", work, calls_begin=True)
        result = asyncio.run(outbox.request("send_email", {"to": "pat@example.com"}))
        assert result["ok"] is False and result["status"] == status, work
        assert ("server refused" in result["error"]) is (work is refused)
        undo()
        assert not executors.available("send_email")


@pytest.mark.parametrize("begins, status", [(0, "not_attempted"), (1, "unknown")])
def test_an_async_executor_that_tries_to_stop_harbor_does_not(hub, begins, status):
    async def send(event):
        for _ in range(begins):
            executors.begin()
        raise SystemExit(3)

    async def scenario():
        executors.register("send_email", send, calls_begin=True)
        result = await outbox.request("send_email", {"to": "pat@example.com"})
        await asyncio.sleep(0)
        return result
    result = asyncio.run(scenario())
    assert (result["ok"], result["status"]) == (False, status)


def _own_functions(function):
    """The functions of Harbor's own that `function` names, imports inside it included."""
    def blocks(code):
        yield code
        for part in code.co_consts:
            if isinstance(part, types.CodeType):
                yield from blocks(part)

    def plain(value):
        value = inspect.unwrap(value) if callable(value) else None
        value = getattr(value, "__func__", value)
        return value if isinstance(value, types.FunctionType) and value.__module__.startswith("service") else None
    words, named = set(), []
    for code in blocks(function.__code__):
        module = ""
        for step in dis.get_instructions(code):
            if step.opname == "IMPORT_NAME":
                module = step.argval
            elif step.opname == "IMPORT_FROM" and module.startswith("service"):
                named.append(getattr(importlib.import_module(module), step.argval, None))
        named += [function.__globals__.get(name) for name in code.co_names]
        for value in code.co_consts:
            words.update([value] if isinstance(value, str) else
                         [one for one in value if isinstance(one, str)] if isinstance(value, (tuple, frozenset)) else [])
    return words, {found for value in named if (found := plain(value))}


def _actions_of(tool):
    """The sends and calendar or reminder changes a tool's code asks the outbox for."""
    todo, seen, found = [inspect.unwrap(tool.func)], set(), set()
    while todo:
        function = todo.pop()
        if function in seen or function is outbox.request:
            continue
        seen.add(function)
        words, called = _own_functions(function)
        if outbox.request in called:
            found |= words & (outbox.OUTBOUND | outbox.NATIVE)
        todo += called
    return found


def test_every_tool_that_acts_is_known_to_need_its_executor():
    acting = {name: kinds for name, tool in REGISTRY.items()
              if getattr(inspect.unwrap(tool.func), "__module__", "").startswith("service")
              and (kinds := _actions_of(tool))}
    assert {"send_email", "commit_private_meeting", "clear_reminders"} <= set(acting)      # the search works
    assert set(acting) - set(capabilities.NEEDS) == set(), "add these to capabilities.NEEDS"
    for name, kinds in acting.items():
        assert {one for need in capabilities.NEEDS[name] for one in need.split("|")} == kinds, name
    # The scheduler sends it later, so its own code asks for nothing.
    assert set(capabilities.NEEDS) - set(acting) == {"schedule_send"}


def test_a_meeting_is_not_offered_without_a_calendar_to_put_it_in():
    use(calendar=Feature({"commit_private_meeting": ""}))
    assert "isn't running" in REGISTRY["commit_private_meeting"].unavailable_reason
    executors.register("create_calendar_event", lambda event: dict(CREATED), calls_begin=True)
    assert REGISTRY["commit_private_meeting"].unavailable_reason == ""


def test_send_chat_is_not_offered_until_a_chat_app_is_connected():
    # It reaches an executor only for WhatsApp, which needs the Mac app; Slack and Discord
    # are sent by the service itself. So it needs no executor, but it does need a connected app.
    use()
    assert "send_chat" not in routable_tool_names() and REGISTRY["send_chat"].unavailable_reason
    assert "send_whatsapp" not in {kind for kinds in capabilities.NEEDS.values() for kind in kinds}


@pytest.mark.parametrize("kinds", [["send_email"], ["create_reminder", "send_message"], ["send_email", "send_email"]])
def test_reset_names_the_unfinished_action_and_nothing_in_it(kinds):
    said = executors.unfinished(kinds)
    assert said.count("didn't finish in time.") == len(set(kinds)) and "_" not in said
    assert ("email" in said) is ("send_email" in kinds) and ("reminder" in said) is ("create_reminder" in kinds)


def test_every_action_has_a_name_for_the_person():
    assert outbox.OUTBOUND | outbox.NATIVE <= set(executors._WHAT) | {"send_whatsapp"}


def test_a_calendar_write_is_claimed_once_and_its_receipt_saved(hub):
    calls = []
    executors.register("create_calendar_event",
                       lambda event: executors.begin() or calls.append(event) or dict(CREATED), calls_begin=True)
    key = "capture:invented"
    for _ in range(2):                                       # the second reuses the saved receipt
        assert asyncio.run(outbox.request("create_calendar_event", dict(EVENT), idempotency_key=key)) == CREATED
    assert len(calls) == 1
    [row] = hub.store.reminder_actions_by_prefix(calls[0]["action_id"])
    assert row["result"] == CREATED and row["claim_token"]


@pytest.mark.parametrize("raised, begins, status, tries", [
    (executors.NotAttempted("The calendar is read only, so nothing was added."), 0, "failed", 2),
    (OSError("invented"), 1, "unknown", 1), (OSError("invented"), 0, "failed", 2)])
def test_a_calendar_write_that_began_is_never_repeated(hub, raised, begins, status, tries):
    calls = []

    def write(event):
        calls.append(event)
        for _ in range(begins):
            executors.begin()
        raise raised
    executors.register("create_calendar_event", write, calls_begin=True)
    for _ in range(2):
        result = asyncio.run(outbox.request("create_calendar_event", dict(EVENT), idempotency_key="capture:x"))
        assert result["ok"] is False and result["status"] == status
    assert len(calls) == tries


def test_a_result_that_is_not_valid_is_unknown(hub):
    executors.register("create_calendar_event", lambda event: {"ok": True}, calls_begin=True)
    assert asyncio.run(outbox.request("create_calendar_event", dict(EVENT)))["status"] == "unknown"


@pytest.mark.parametrize("stop", ["timeout", "cancel"])
def test_a_stop_or_a_timeout_never_cuts_a_send_in_half(hub, stop):
    async def scenario():
        started, release, sent = asyncio.Event(), asyncio.Event(), []

        async def send(event):
            executors.begin()
            started.set()
            await release.wait()
            sent.append(event["to"])
            return {"ok": True}
        executors.register("send_email", send, calls_begin=True)
        asked = asyncio.create_task(outbox.request("send_email", {"to": "pat@example.com"},
                                                   0.05 if stop == "timeout" else 30))
        await started.wait()
        if stop == "timeout":
            result = await asked
            assert (result["status"], result["dispatch_started"]) == ("unknown", True)
        else:
            asked.cancel()
            assert isinstance((await asyncio.gather(asked, return_exceptions=True))[0], asyncio.CancelledError)
        release.set()
        await asyncio.gather(*executors._running)
        assert sent == ["pat@example.com"] and not outbox._pending
    asyncio.run(scenario())


@pytest.mark.parametrize("kind, payload", [("send_email", {"to": "pat@example.com"}),
                                           ("create_calendar_event", EVENT)])
def test_quitting_gives_a_running_action_time_and_then_says_unknown(hub, kind, payload):
    async def scenario():
        for enough in (True, False):
            executors.bind(asyncio.get_running_loop())
            started, ended = asyncio.Event(), []

            async def work(event):
                executors.begin()
                started.set()
                try:
                    await asyncio.sleep(0.05 if enough else 30)
                    return dict(CREATED)
                finally:
                    ended.append(True)
            undo = executors.register(kind, work, calls_begin=True)
            asked = asyncio.create_task(outbox.request(kind, dict(payload)))
            await started.wait()
            assert await executors.finish(5 if enough else 0.05) == ([] if enough else [kind])
            result = await asyncio.wait_for(asked, 5)
            assert result["status"] == ("succeeded" if enough else "unknown") and ended == [True]
            # Nothing new starts while Harbor is closing, and that is said as it is.
            late = await outbox.request(kind, dict(payload))
            assert late["status"] in {"not_attempted", "failed"} and late["error"] == executors.CLOSING
            assert ended == [True]
            undo()
        executors.bind(None)
    asyncio.run(scenario())


def test_shutdown_and_reset_both_let_actions_finish_first():
    from service import harbor_reset, main
    shutdown = inspect.getsource(main.lifespan)
    assert shutdown.index("executors.finish(") < shutdown.index("for task in (cache_sweep_task")
    reset = inspect.getsource(harbor_reset._stop_background)
    assert reset.index("executors.finish(") < reset.index("task.cancel()")


def test_a_reset_reports_an_action_it_had_to_cut_off(hub, monkeypatch):
    from service import harbor_reset
    from service.assistant import behavior_runtime
    monkeypatch.setattr(harbor_reset, "ACTIONS_TIMEOUT", 0.05)
    # For good in a real reset; here it would leave the next forget_all() waiting forever.
    monkeypatch.setattr(behavior_runtime, "stop_for_reset", lambda: None)

    async def scenario():
        started = asyncio.Event()

        async def send(event):
            executors.begin()
            started.set()
            await asyncio.sleep(30)
        executors.register("send_email", send, calls_begin=True)
        asked = asyncio.create_task(outbox.request("send_email", {"to": "pat@example.com"}))
        await started.wait()
        problems = []
        app = SimpleNamespace(state=SimpleNamespace(harbor_background_tasks=[asked]))
        await harbor_reset._stop_background(app, problems)
        assert (await asked)["status"] == "unknown"
        assert [row["part"] for row in problems] == ["actions"]
    asyncio.run(scenario())


# -- what a shell that connects is shown ---------------------------------------------

async def replayed(hub):
    events = hub.events()
    seen = []
    try:
        while True:
            seen.append(await asyncio.wait_for(events.__anext__(), 0.05))
    except TimeoutError:
        return seen
    finally:
        await events.aclose()


@pytest.mark.parametrize("outcome, state", [
    (CREATED, "ack"), (executors.NotAttempted("Read only."), "ack"), (OSError("invented"), "ack"),
    ("crash", "pending")])
def test_a_calendar_change_is_never_replayed_to_a_shell(hub, outcome, state):
    async def scenario():
        during = []

        async def write(event):
            during.extend(await replayed(hub))
            if outcome == "crash":
                raise asyncio.CancelledError           # the process ended before the receipt
            if isinstance(outcome, Exception):
                raise outcome
            executors.begin()
            return dict(outcome)
        executors.register("create_calendar_event", write, calls_begin=True)
        result = await outbox.request("create_calendar_event", dict(EVENT), idempotency_key="capture:seen")
        assert during == [] and await replayed(hub) == [] and hub.store.pending_events() == []
        [row] = hub.store.reminder_actions_by_prefix("capture:seen") or [
            hub.store._event(one) for one in hub.store._db.execute("SELECT * FROM assistant_events")]
        assert row["state"] == state
        return result
    result = asyncio.run(scenario())
    if outcome == "crash":
        assert result["status"] == "unknown"


def test_a_crash_between_claim_and_receipt_is_never_tried_again(hub, tmp_path, monkeypatch):
    calls = []

    async def first():
        async def write(event):
            calls.append(event)
            raise asyncio.CancelledError
        executors.register("create_calendar_event", write, calls_begin=True)
        await outbox.request("create_calendar_event", dict(EVENT), idempotency_key="capture:crash")
    asyncio.run(first())
    # The next start: a new store on the same file, the executor registered again.
    monkeypatch.setattr(outbox, "hub", Hub(AssistantStore(tmp_path / "assistant.db")))
    executors._handlers.clear()
    executors.register("create_calendar_event", lambda event: pytest.fail("ran twice"), calls_begin=True)
    again = asyncio.run(outbox.request("create_calendar_event", dict(EVENT), idempotency_key="capture:crash"))
    assert (again["ok"], again["status"]) == (False, "unknown") and len(calls) == 1


def test_two_requests_for_one_reminder_share_one_write(hub):
    due = 2_000_000_000.0
    reminder = {"title": "Invented reminder", "commitment_kind": "reminder", "due_ts": due}

    async def scenario():
        started, release, calls = asyncio.Event(), asyncio.Event(), []

        async def write(event):
            executors.begin()
            calls.append(event)
            started.set()
            await release.wait()
            return {"ok": True, "status": "succeeded", "error": "", "source_id": "invented-r1",
                    "title": reminder["title"], "due_ts": due}
        executors.register("create_reminder", write, calls_begin=True)
        one = asyncio.create_task(outbox.request("create_reminder", dict(reminder)))
        await started.wait()
        two = asyncio.create_task(outbox.request("create_reminder", dict(reminder)))
        await asyncio.sleep(0.02)
        assert not two.done()                                # it waits for the same write
        release.set()
        first, second = await asyncio.gather(one, two)
        assert first == second and first["ok"] is True and len(calls) == 1
    asyncio.run(scenario())


def test_a_refusal_just_before_dispatch_runs_no_executor(hub):
    executors.register("send_email", lambda event: pytest.fail("sent without its approval"), calls_begin=True)
    result = asyncio.run(outbox.request("send_email", {"to": "pat@example.com"},
                                        before_dispatch=lambda: "The approval was withdrawn."))
    assert (result["status"], result["error"]) == ("blocked", "The approval was withdrawn.")


@pytest.mark.parametrize("approved", [True, False])
def test_an_action_is_confirmed_before_its_executor_runs(hub, monkeypatch, approved):
    import json
    import time
    from datetime import datetime
    from unittest.mock import AsyncMock
    from service.agent import loop
    order = []

    class Model:
        async def ensure_only(self, *args, **kwargs):
            pass

        async def stream_events(self, *args, **kwargs):
            order.append("model")
            message = {"role": "assistant", "content": "Finished."}
            if len(order) == 1:
                when = datetime.fromtimestamp(time.time() + 3 * 86400).strftime("%Y-%m-%dT10:00:00")
                message = {"role": "assistant", "content": "", "tool_calls": [{
                    "id": "invented-call", "type": "function", "function": {
                        "name": "add_calendar_event", "arguments": json.dumps(
                            {"title": "Invented workshop", "when_iso": when, "duration_min": 30})}}]}
            yield {"kind": "final", "message": message}

    class Approver:
        async def confirm(self, *args, **kwargs):
            order.append("confirm")
            return approved

    def write(event):
        executors.begin()
        order.append("write")
        return dict(CREATED)
    use(calendar=Feature({"add_calendar_event": ""}))
    executors.register("create_calendar_event", write, calls_begin=True)
    asyncio.run(loop.run_agent(
        Model(), "invented-model", [{"role": "user", "content": "Add an invented workshop to my calendar."}],
        AsyncMock(), Approver(), tools=["add_calendar_event"], include_memory_context=False, max_steps=2))
    assert [step for step in order if step != "model"] == (["confirm", "write"] if approved else ["confirm"])


@pytest.mark.parametrize("stop", ["timeout", "cancel"])
def test_a_stop_or_a_timeout_never_cuts_an_action_in_half(hub, stop):
    async def scenario():
        started, release = asyncio.Event(), asyncio.Event()

        async def write(event):
            executors.begin()
            started.set()
            await release.wait()
            return dict(CREATED)
        executors.register("create_calendar_event", write, calls_begin=True)
        asked = asyncio.create_task(outbox.request("create_calendar_event", dict(EVENT),
                                                   0.05 if stop == "timeout" else 30,
                                                   idempotency_key="capture:slow"))
        await started.wait()
        if stop == "timeout":
            assert (await asked)["status"] == "unknown"
        else:
            asked.cancel()
            await asyncio.gather(asked, return_exceptions=True)
        release.set()
        await asyncio.gather(*executors._running)
        executors._handlers.clear()
        executors.register("create_calendar_event", lambda event: pytest.fail("ran twice"), calls_begin=True)
        # The late receipt was saved, and answers the next request.
        assert await outbox.request("create_calendar_event", dict(EVENT), idempotency_key="capture:slow") == CREATED
    asyncio.run(scenario())


ACTIONS = [("send_email", {"to": "pat@example.com"}, "not_attempted"),
           ("send_message", {"to": "+15555550100", "text": "Hi"}, "not_attempted"),
           ("create_calendar_event", EVENT, "failed"),
           ("create_reminder", {"title": "Invented reminder", "commitment_kind": "reminder",
                                "due_ts": 2_000_000_000.0}, "failed")]


@pytest.mark.parametrize("where", ["loop", "to_thread", "carried"])
@pytest.mark.parametrize("stop", ["timeout", "cancel", "quit"])
@pytest.mark.parametrize("kind, payload, status", ACTIONS)
def test_nothing_starts_once_the_person_has_been_answered(hub, kind, payload, status, stop, where):
    """The slow part comes first: looking something up, fetching the mail to forward."""
    async def scenario():
        executors.bind(asyncio.get_running_loop())
        looking, carry_on, left, refused = asyncio.Event(), asyncio.Event(), [], []

        def leave(start=None):
            try:
                if start is None:
                    executors.begin()
                elif not start.begin():
                    raise executors.NotAttempted(executors.TOO_LATE)
            except executors.NotAttempted as late:
                refused.append(str(late))
                raise
            left.append(kind)

        async def work(event):
            looking.set()
            try:
                await carry_on.wait()
            except asyncio.CancelledError:
                pass                                        # a thread would carry on too
            if where == "loop":
                leave()
            elif where == "to_thread":
                await asyncio.to_thread(leave)
            else:                                           # run_in_executor passes no context on
                await asyncio.get_running_loop().run_in_executor(None, leave, executors.start())
            return dict(CREATED)
        executors.register(kind, work, calls_begin=True)
        asked = asyncio.create_task(outbox.request(kind, dict(payload), 0.05 if stop == "timeout" else 30))
        await asyncio.wait_for(looking.wait(), 5)
        running = list(executors._running)
        if stop == "timeout":
            result = await asked
            assert (result["ok"], result["status"], result["error"]) == (False, status, executors.TOO_LATE)
            assert result.get("dispatch_started", False) is False
        elif stop == "cancel":
            asked.cancel()
            assert isinstance((await asyncio.gather(asked, return_exceptions=True))[0], asyncio.CancelledError)
        else:
            assert await executors.finish(0.01) == []       # nothing to check: none had begun
        carry_on.set()
        await asyncio.gather(*running, return_exceptions=True)
        if stop == "quit":
            result = await asked
            assert result["status"] == status and "nothing was done" in result["error"]
        await asyncio.sleep(0)
        assert left == [] and refused == [executors.TOO_LATE]
        assert not executors._starts and not executors._running and not outbox._pending
    try:
        asyncio.run(scenario())
    finally:
        executors.bind(None)


def test_a_change_refused_for_being_late_can_be_asked_for_again(hub):
    async def scenario():
        carry_on, wrote = asyncio.Event(), []

        async def write(event):
            await carry_on.wait()
            executors.begin()
            wrote.append(event)
            return dict(CREATED)
        executors.register("create_calendar_event", write, calls_begin=True)
        ask = lambda seconds: outbox.request("create_calendar_event", dict(EVENT), seconds,  # noqa: E731
                                             idempotency_key="capture:late")
        assert (await ask(0.05))["status"] == "failed"
        carry_on.set()
        await asyncio.gather(*executors._running)
        assert wrote == []
        assert await ask(5) == CREATED and len(wrote) == 1
    asyncio.run(scenario())


def test_harbors_own_writes_and_the_action_that_started_them_never_touch_each_other(hub):
    """A sync created during a change inherits its context. Nobody waits for the sync."""
    async def scenario():
        looking, carry_on, wrote = asyncio.Event(), asyncio.Event(), []

        async def sync(after):
            await after.wait()
            with executors.unwaited():
                executors.begin()
                await asyncio.to_thread(executors.begin)
                wrote.append("sync")
        now, later, syncs = asyncio.Event(), asyncio.Event(), []
        now.set()

        async def write(event):
            syncs.extend([asyncio.create_task(sync(now)), asyncio.create_task(sync(later))])
            await syncs[0]
            looking.set()
            await carry_on.wait()
            executors.begin()
            wrote.append("change")
            return dict(CREATED)
        executors.register("create_calendar_event", write, calls_begin=True)
        # The sync began, but the change itself had not: it is still refused for being late.
        assert (await outbox.request("create_calendar_event", dict(EVENT), 0.2))["status"] == "failed"
        assert looking.is_set()
        later.set()
        await syncs[1]                                      # not refused with the change
        carry_on.set()
        await asyncio.gather(*executors._running)
        assert wrote == ["sync", "sync"]
    asyncio.run(scenario())


def test_one_of_two_waiting_requests_giving_up_stops_nothing(hub):
    async def scenario():
        looking, carry_on = asyncio.Event(), asyncio.Event()
        kind, payload, _ = ACTIONS[3]

        async def write(event):
            looking.set()
            await carry_on.wait()
            executors.begin()
            return {**CREATED, "title": payload["title"], "due_ts": payload["due_ts"]}
        executors.register(kind, write, calls_begin=True)
        stays = asyncio.create_task(outbox.request(kind, dict(payload), 30))
        await asyncio.wait_for(looking.wait(), 5)
        assert (await outbox.request(kind, dict(payload), 0.05))["status"] == "unknown"     # it may still happen
        carry_on.set()
        assert (await stays)["ok"] is True
    asyncio.run(scenario())


@pytest.mark.parametrize("kind, payload, _status", ACTIONS)
def test_a_success_without_the_start_check_is_never_believed(hub, kind, payload, _status):
    executors.register(kind, lambda event: dict(CREATED), calls_begin=True)
    assert asyncio.run(outbox.request(kind, dict(payload)))["status"] == "unknown"


@pytest.mark.parametrize("other", ["give_up", "end"])
def test_the_start_check_is_one_step_that_nothing_can_get_into(other):
    """Not a race left to chance: the other side runs at the worst moment, after begin() has
    looked and before it has marked. Without the lock on either side, both would win."""
    import threading

    class Watched(executors.Start):
        def __getattribute__(self, name):
            value = super().__getattribute__(name)
            if name == "_closed" and threading.current_thread() is beginner and not told:
                told.append(None)
                rival.start()
                rival.join(0.2)                             # it can't finish: begin() holds the lock
            return value
    told, answers = [], []
    start = Watched(checked=True)
    rival = threading.Thread(target=lambda: answers.append(getattr(start, other)()))
    began = []
    beginner = threading.Thread(target=lambda: began.append(start.begin()))
    beginner.start()
    beginner.join(5)
    rival.join(5)
    assert told and began == [True]
    assert answers == [False if other == "give_up" else 1]  # it knows the action had begun


def test_a_second_recipient_may_follow_until_the_handler_has_ended():
    start = executors.Start(checked=True)
    assert start.begin() and not start.give_up() and start.begin()
    assert start.end() == 2 and not start.begin() and start.end() == 2
    late = executors.Start(checked=True)
    assert late.give_up() and not late.begin() and late.end() == 0
    # An action whose handler never promised to call begin() proves nothing by not calling it.
    assert executors.Start().give_up() is False


def test_giving_up_on_an_action_that_is_not_running_here_proves_nothing():
    assert executors.give_up("invented-unknown-id") is False


def test_a_draft_needs_no_start_check_and_is_never_called_undone(hub):
    """Only sends and changes have it. Anything else that runs out of time just didn't answer."""
    async def scenario():
        started = asyncio.Event()

        async def work(event):
            if event.get("slow"):
                started.set()
                await asyncio.sleep(30)
            return {"ok": True}
        executors.register("invented_draft", work)
        assert (await outbox.request("invented_draft", {}))["ok"] is True
        slow = await outbox.request("invented_draft", {"slow": True}, 0.05)
        assert started.is_set() and slow["ok"] is False and slow["error"] != executors.TOO_LATE
        assert await executors.finish(0.01) == ["invented_draft"]
    asyncio.run(scenario())


def test_every_send_and_change_must_say_that_it_calls_begin():
    for kind in outbox.OUTBOUND | outbox.NATIVE:
        with pytest.raises(ValueError, match="calls_begin=True"):
            executors.register(kind, lambda event: {})
        for nearly in (1, "yes", object(), None):           # only the plain True is a promise
            with pytest.raises(ValueError, match="calls_begin=True"):
                executors.register(kind, lambda event: {}, calls_begin=nearly)
        assert not executors.available(kind)
        executors.register(kind, lambda event: {}, calls_begin=True)()
    executors.register("invented_draft", lambda event: {})()


@pytest.mark.parametrize("ending", ["NotAttempted", "error", "began"])
@pytest.mark.parametrize("kind, payload, status", ACTIONS)
def test_what_a_handler_leaves_behind_can_never_start(hub, kind, payload, status, ending):
    """The handler has its own time limit on a thread or a task, and gives up on it. The
    person is answered at once, so neither may send afterwards, and asking again sends once."""
    import threading

    async def scenario():
        go, left, refused, children = threading.Event(), [], [], []

        def leave():
            try:
                executors.begin()
            except executors.NotAttempted:
                refused.append(kind)
                raise
            left.append(kind)

        def slow():
            go.wait(5)
            leave()

        async def child():
            await asyncio.to_thread(go.wait, 5)
            leave()

        async def work(event):
            if children:
                leave()
                same = {"title": payload["title"], "due_ts": payload["due_ts"]} if kind == "create_reminder" else {}
                return {**CREATED, **same}
            children.append(asyncio.create_task(child()))
            children.append(asyncio.ensure_future(asyncio.to_thread(slow)))
            try:
                await asyncio.wait_for(asyncio.shield(children[1]), 0.05)
            except TimeoutError:
                if ending == "began":
                    executors.begin()
                if ending in ("error", "began"):
                    raise
                raise executors.NotAttempted("The server took too long, so nothing was done.") from None
        executors.register(kind, work, calls_begin=True)
        ask = lambda: outbox.request(kind, dict(payload), 30, idempotency_key=(  # noqa: E731
            "capture:left" if kind == "create_calendar_event" else None))
        result = await ask()
        assert result["status"] == ("unknown" if ending == "began" else status)    # an error before begin() did nothing
        await asyncio.sleep(0)
        assert not executors._starts and left == []
        go.set()
        await asyncio.gather(*children, return_exceptions=True)
        assert left == [] and refused == [kind, kind]
        again = await ask()
        # A change whose outcome is unknown is never tried again by itself.
        repeats = ending != "began" or status == "not_attempted"
        assert len(left) == int(repeats) and (again["ok"] is True) is repeats
    asyncio.run(scenario())


def test_a_child_task_loses_its_permission_when_the_handler_ends(hub):
    async def scenario():
        go, children = asyncio.Event(), []

        async def child():
            await go.wait()
            executors.begin()

        async def send(event):
            executors.begin()
            children.append(asyncio.create_task(child()))
            return {"ok": True}
        executors.register("send_email", send, calls_begin=True)
        assert (await outbox.request("send_email", {"to": "pat@example.com"}))["ok"] is True
        go.set()
        [ended] = await asyncio.gather(*children, return_exceptions=True)
        assert type(ended) is executors.NotAttempted
    asyncio.run(scenario())


@pytest.mark.parametrize("begins", [0, 1, 2])
@pytest.mark.parametrize("error", [executors.NotAttempted, executors.HandOverFailed])
@pytest.mark.parametrize("kind, payload, status", ACTIONS)
def test_nothing_was_done_is_believed_only_when_it_can_be_true(hub, kind, payload, status, error, begins):
    def work(event):
        for _ in range(begins):
            executors.begin()
        raise error("The invented program wasn't there, so nothing was done.")
    executors.register(kind, work, calls_begin=True)
    result = asyncio.run(outbox.request(kind, dict(payload)))
    proven = begins == 0 or (begins == 1 and error is executors.HandOverFailed)
    assert result["ok"] is False and result["status"] == (status if proven else "unknown")
    assert ("invented program" in result["error"]) is proven


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize("begins", [0, 1])
@pytest.mark.parametrize("error", [RuntimeError, OSError, SystemExit])
@pytest.mark.parametrize("kind, payload, status", ACTIONS)
def test_an_error_before_begin_did_nothing_and_after_it_may_have(hub, caplog, kind, payload, status, error,
                                                                 begins, asynchronous):
    """A send or change that never began is never "unknown"; one that began is never "nothing was done"."""
    def fail(event):
        for _ in range(begins):
            executors.begin()
        raise error("an invented address someone@example.invalid")

    async def fail_later(event):
        await asyncio.sleep(0)
        fail(event)
    executors.register(kind, fail_later if asynchronous else fail, calls_begin=True)
    result = asyncio.run(outbox.request(kind, dict(payload)))
    assert result["ok"] is False and result["status"] == (status if begins == 0 else "unknown")
    assert (result["error"] == executors.STOPPED) is (begins == 0)
    assert "example.invalid" not in result["error"] and "example.invalid" not in caplog.text


@pytest.mark.parametrize("kind, payload, status", ACTIONS)
def test_a_refused_change_may_say_so_after_it_began_and_a_send_may_not(hub, kind, payload, status):
    """A calendar server that answers "that event has changed" changed nothing, also when the
    sign-in had to be renewed first. The person can fix it and ask again."""
    refusal = {"ok": False, "status": "failed", "error": "The invented server refused the change."}
    calls = []

    def work(event):
        executors.begin()
        executors.begin()
        calls.append(kind)
        return dict(refusal)
    executors.register(kind, work, calls_begin=True)
    key = "capture:refused" if kind == "create_calendar_event" else None
    for _ in range(2):
        result = asyncio.run(outbox.request(kind, dict(payload), idempotency_key=key))
        assert result["ok"] is False and result["status"] == ("unknown" if kind in outbox.OUTBOUND else "failed")
        assert (result["error"] == refusal["error"]) is (kind in outbox.NATIVE)
    assert len(calls) == 2


def test_the_start_check_ends_with_the_action_and_with_the_block(hub):
    async def scenario():
        def outside():
            with pytest.raises(RuntimeError, match="not inside an action"):
                executors.begin()
        outside()
        with executors.unwaited():
            own = executors.start()
            with executors.unwaited():
                assert executors.start() is not own
            assert executors.start() is own

            def deeper():                                   # a thread of Harbor's own write may do the same
                with executors.unwaited():
                    executors.begin()
            await asyncio.to_thread(deeper)
            executors.begin()
        assert not own.begin()                              # nor may a thread it left behind
        outside()

        async def send(event):
            executors.begin()
            return {"ok": True}
        executors.register("send_email", send, calls_begin=True)
        assert (await executors.call("send_email", {"to": "pat@example.com"}))["ok"] is True
        outside()                                           # call() ran in this same task
    asyncio.run(scenario())


def test_an_ended_action_removes_only_its_own_start_check():
    async def scenario():
        first_may_end, second_may_end = asyncio.Event(), asyncio.Event()
        executors.run(first_may_end.wait(), "send_email", "invented-id")
        first = executors._starts["invented-id"]
        executors.run(second_may_end.wait(), "send_email", "invented-id")
        second = executors._starts["invented-id"]
        assert first is not second
        first_may_end.set()
        while len(executors._running) > 1:
            await asyncio.sleep(0)
        assert executors._starts == {"invented-id": second}
        assert executors.give_up("invented-id") is True and not second.begin()
        second_may_end.set()
        await asyncio.gather(*executors._running)
        await asyncio.sleep(0)
        assert not executors._starts
    asyncio.run(scenario())


@pytest.mark.parametrize("kind, payload, status", ACTIONS)
def test_an_action_cut_off_before_it_began_is_reported_as_not_done(hub, kind, payload, status):
    async def scenario():
        executors.bind(asyncio.get_running_loop())
        started = asyncio.Event()

        async def work(event):
            started.set()
            await asyncio.sleep(30)                         # cut off here, and it doesn't resist
        executors.register(kind, work, calls_begin=True)
        asked = asyncio.create_task(outbox.request(kind, dict(payload)))
        await started.wait()
        assert await executors.finish(0.01) == []
        result = await asyncio.wait_for(asked, 5)
        assert (result["ok"], result["status"], result["error"]) == (False, status, executors.CLOSING)
    try:
        asyncio.run(scenario())
    finally:
        executors.bind(None)


@pytest.mark.parametrize("where", ["handler", "thread"])
def test_an_action_someone_asked_for_cannot_call_itself_unwaited(hub, where):
    async def scenario():
        wrote, raised = [], []

        def write():
            with executors.unwaited():
                wrote.append("behind the check")

        async def work(event):
            try:
                write() if where == "handler" else await asyncio.to_thread(write)
            except Exception as refused:
                raised.append(refused)                      # looked at below
                raise
            return dict(CREATED)
        executors.register("create_calendar_event", work, calls_begin=True)
        result = await outbox.request("create_calendar_event", dict(EVENT))
        assert result["status"] == "failed" and wrote == []  # nothing had begun, so nothing was written
        assert [type(refused) for refused in raised] == [executors.NotNow]
        assert not issubclass(executors.NotNow, executors.NotAttempted)
    asyncio.run(scenario())


def test_harbors_own_writes_stop_when_it_quits():
    async def scenario():
        executors.bind(asyncio.get_running_loop())
        wrote = []
        with executors.unwaited():
            executors.begin()
            wrote.append("before")
            await executors.finish(0.01)
            with pytest.raises(executors.NotNow):
                await asyncio.to_thread(executors.begin)
        with pytest.raises(executors.NotNow):
            with executors.unwaited():
                wrote.append("after")
        assert wrote == ["before"]
    try:
        asyncio.run(scenario())
    finally:
        executors.bind(None)


def test_one_executor_per_kind():
    def one(event): ...
    executors.register("send_email", one, calls_begin=True)
    executors.register("send_email", one, calls_begin=True)
    with pytest.raises(ValueError):
        executors.register("send_email", lambda event: {}, calls_begin=True)


def test_a_mac_never_uses_an_executor(hub, monkeypatch):
    executors.register("send_email", lambda event: pytest.fail("ran on a Mac"), calls_begin=True)
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)

    async def scenario():
        assert await outbox.app_connected(0) is False
        result = await outbox.request("send_email", {"to": "pat@example.com"}, 0.05)
        assert result["status"] == "not_attempted" and "app is not connected" in result["error"]
        queue = hub.subscribe()
        assert (await outbox.request("send_email", {"to": "pat@example.com"}, 0.05))["status"] == "unknown"
        assert queue.get_nowait()["type"] == "send_email"
    asyncio.run(scenario())


# -- asking the shell, and listening to events ---------------------------------------

def test_ask_shell_waits_for_the_shells_answer(hub):
    async def scenario():
        executors.bind(asyncio.get_running_loop())
        try:
            ask = lambda: executors.ask_shell("ui_clipboard_read", {"limit": 5}, 5)  # noqa: E731
            assert await asyncio.to_thread(ask) is None      # no shell
            queue = hub.subscribe()
            assert ask() is None                             # would stop its own answer arriving
            waiting = asyncio.create_task(asyncio.to_thread(ask))
            event = await asyncio.wait_for(queue.get(), 5)
            assert event["type"] == "ui_clipboard_read" and event["limit"] == 5
            assert outbox.complete(event["action_id"], {"ok": True, "text": "invented"})
            assert await waiting == {"ok": True, "text": "invented"}
            late = await asyncio.to_thread(executors.ask_shell, "ui_look", {}, 0.05)
            assert late["ok"] is False and late["error"]
            with pytest.raises(ValueError):
                executors.ask_shell("send_email", {}, 1)
        finally:
            executors.bind(None)
    asyncio.run(scenario())


def test_listeners_hear_events_without_counting_as_the_app(hub):
    async def scenario():
        heard = []
        hub.listen("sync_invented", lambda event: 1 / 0)     # never stops the next one
        stop = hub.listen("sync_invented", heard.append)
        assert not hub.has_subscribers
        await hub.publish({"type": "sync_invented", "n": 1}, durable=False)
        await hub.publish({"type": "other_invented"}, durable=False)
        await asyncio.to_thread(hub.publish_sync, {"type": "sync_invented", "n": 2}, durable=False)
        await asyncio.sleep(0.05)
        assert [event["n"] for event in heard] == [1, 2]
        stop()
        await hub.publish({"type": "sync_invented", "n": 3}, durable=False)
        await asyncio.sleep(0.05)
        assert len(heard) == 2
    asyncio.run(scenario())


def test_a_reset_says_when_an_area_could_not_be_asked(tmp_path, monkeypatch):
    files(tmp_path, monkeypatch, None, invented_good=GOOD + "def forget(): raise SystemExit(1)\n",
          invented_bad="raise RuntimeError('invented')\n")
    left = asyncio.run(capabilities.forget())
    assert len(left) == 2 and all(any(area in line for line in left) for area in ("invented_bad", "invented_good"))


def test_reset_asks_features_to_forget_while_their_files_are_still_there():
    """calendar finds its saved passwords through its accounts file."""
    from service import harbor_reset
    source = inspect.getsource(harbor_reset.reset_harbor)
    assert source.index("_stop_background(") < source.index("_remove_legacy_keys(") < source.index("erase_home")


@pytest.mark.parametrize("linux, phase, erase, said", [
    (True, "started", lambda: [], []),
    (True, "started", lambda: ["One saved key is still in the keyring."], ["One saved key is still in the keyring."]),
    (True, "started", lambda: 1 / 0, None), (True, "started", None, None),     # None: the general sentence
    (True, "first-pass", lambda: 1 / 0, []),                                   # already asked before the files went
    (False, "started", lambda: 1 / 0, [])])
def test_a_reset_cut_off_early_still_clears_the_password_store(tmp_path, monkeypatch, linux, phase, erase, said):
    import importlib.util
    from service import harbor_reset
    home = tmp_path / "user" / ".moe"
    home.mkdir(parents=True)
    (home / "config.json").write_text("{}")
    saved = []

    def erase_all():
        saved.append((home / "config.json").exists())
        return erase()
    store = SimpleNamespace(erase_all=erase_all) if erase else SimpleNamespace()
    find = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec",
                        lambda name, *rest: name if name == "service.linux.secrets" else find(name, *rest))
    monkeypatch.setitem(sys.modules, "service.linux.secrets", store)
    monkeypatch.setattr("service.linux.secrets", store, raising=False)
    monkeypatch.setattr(hostplatform, "IS_LINUX", linux)
    monkeypatch.setattr(harbor_reset, "_service_live", lambda _home: False)
    monkeypatch.setattr(harbor_reset, "_engine_running", lambda root: False)
    monkeypatch.setattr(harbor_reset, "_google_still_connected", lambda root: False)
    harbor_reset.write_marker(home, {**harbor_reset.new_marker(), "phase": phase})
    doc = harbor_reset.resume_pending(home, tmp_path / "user")
    assert doc["phase"] == "erased" and not (home / "config.json").exists()
    assert doc["problems"] == ([harbor_reset.SECRETS_LEFT] if said is None else said)
    assert saved == ([True] if linux and phase == "started" and erase else [])      # before the files


@pytest.mark.parametrize("store, said", [
    (None, False), (SimpleNamespace(), True), (SimpleNamespace(erase_all=lambda: []), False)])
def test_a_reset_says_when_the_password_store_cannot_be_cleared(monkeypatch, store, said):
    from service import harbor_reset
    use()
    monkeypatch.setattr(harbor_reset, "_password_store", lambda: store)
    problems = []
    asyncio.run(harbor_reset._remove_legacy_keys(None, problems))
    assert problems == ([{"part": "saved", "detail": harbor_reset.SECRETS_LEFT}] if said else [])


def test_reset_asks_every_feature_to_forget_and_reports_what_stayed(monkeypatch):
    from service import harbor_reset
    asked = []

    async def slowly():
        asked.append("accounts")
        return []

    def broken():
        asked.append("broken")
        raise RuntimeError("invented")

    use(accounts=Feature({}, forget=slowly), broken=Feature({}, forget=broken),
        keys=Feature({}, forget=lambda: ["One saved key is still in the keyring."]), plain=Feature({}))
    monkeypatch.setattr(harbor_reset, "_password_store", lambda: None)      # it has a test of its own
    problems = []
    asyncio.run(harbor_reset._remove_legacy_keys(None, problems))
    assert asked == ["accounts", "broken"]
    assert [p["detail"] for p in problems] == [
        "Harbor couldn't remove everything it saved for broken outside its own folder.",
        "One saved key is still in the keyring."]
