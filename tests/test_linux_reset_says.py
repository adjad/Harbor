"""Reset Harbor on Linux, as a person sees it: the page never says it is done while something
Harbor saved is still there. The service's own reset code runs here, with a stand-in keyring
and invented values."""
from __future__ import annotations

import asyncio
import importlib.util
import json

import pytest

from service import harbor_reset, hostplatform
from service.linux import capabilities
from service.linux import secrets as S
from tests.linux.pages.fakes import FakeContext, press, said  # sets the import path
from tests.test_linux_secrets import VALUE, ring  # noqa: F401 - a fixture
from harbor_shell.pages.settings.model import SettingsModel  # noqa: E402

REPORTS = pytest.mark.skipif(not hasattr(harbor_reset, "SECRETS_LEFT"),
                             reason="this service doesn't report a password store it couldn't clear yet")
ERASES = pytest.mark.skipif(not hasattr(S, "erase_all"), reason="this password store can't clear everything yet")
CARD = pytest.mark.skipif(importlib.util.find_spec("harbor_shell.card") is None, reason="the card isn't merged yet")
SAVED = [("com.harbor.study", "openrouter"), ("com.harbor.cloud", "cloud-old"), ("com.harbor.mail", "sam@example.test")]


def reset(monkeypatch, ctx=None):
    """Press Reset in Settings. The service's part answers, and then the next start."""
    def service(_body):
        problems: list[dict] = []
        asyncio.run(harbor_reset._remove_legacy_keys(None, problems))
        return harbor_reset._reply(erased=True, accounts=0, problems=problems)

    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    ctx = ctx or FakeContext()
    ctx.routes["POST /assistant/reset_harbor"] = service
    model = SettingsModel(ctx)
    ctx.show(section="privacy")
    ctx.shell.restart_service = lambda done, **_: (ctx.events.send("was_reset", {"left": []}), done(""))
    press(model, "ask", "privacy_delete:reset")
    press(model, "privacy_reset")
    return said(model)


@pytest.fixture
def full(ring):  # noqa: F811
    for service, account in SAVED:
        S.set(service, account, VALUE)
    yield ring
    capabilities.use_features({})


@REPORTS
@ERASES
def test_a_full_store_is_empty_before_it_says_so(full, monkeypatch):
    from service.linux.features import security
    capabilities.use_features({"security": security})
    text = reset(monkeypatch)
    assert full.items == [] and "Harbor was reset." in text


@REPORTS
@ERASES
def test_a_locked_store_is_named(full, monkeypatch):
    from service.linux.features import security
    capabilities.use_features({"security": security})
    full.locked = True
    text = reset(monkeypatch)
    assert full.items and S.LEFT_IN_KEYRING in text and "Harbor was reset." not in text


@REPORTS
def test_a_service_that_cannot_clear_the_store_says_so(full, monkeypatch):
    monkeypatch.delattr(S, "erase_all", raising=False)
    text = reset(monkeypatch)
    assert full.items and harbor_reset.SECRETS_LEFT in text and "Harbor was reset." not in text


@CARD
def test_the_windows_own_file_is_gone_and_stays_gone(monkeypatch, tmp_path):
    from harbor_shell.card.settings import Settings
    file = tmp_path / "shell.json"
    kept = Settings(file)
    for key, value in {"userName": "Robin", "HarborCloudConsents": ["openrouter|openrouter.ai#reasoning"],
                       "HarborCloudUnusedKeys": [["cloud-old", "https://openrouter.ai"]]}.items():
        assert kept.set(key, value)
    ctx = FakeContext()
    ctx.setting, ctx.save_setting = kept.get, kept.set
    ctx.events.on("was_reset", lambda _event: kept.clear())         # the card's own handler comes first
    reset(monkeypatch, ctx)
    ctx.hide()
    ctx.show()
    left = json.loads(file.read_text()) if file.exists() else {}
    assert not {"userName", "HarborCloudConsents", "HarborCloudUnusedKeys"} & set(left)
