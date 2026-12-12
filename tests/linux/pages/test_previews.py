"""Every picture's invented data is what the page reads: no unanswered call, and the wording rule."""
from __future__ import annotations

import importlib

import pytest

from tests.linux.pages.fakes import check_words, said
from harbor_shell.kit.fake import FakeContext
from harbor_shell.pages import discover

MODELS = {"meet": "MeetModel", "research": "ResearchModel", "ideate": "IdeateModel", "learned": "LearnedModel",
          "settings": "SettingsModel", "study": "StudyModel",
          "setup": "SetupModel"}
SCENES = [(page, scene) for page in MODELS
          for scene in importlib.import_module(f"harbor_shell.pages.{page}.preview").SCENES]


def test_every_page_loads():
    pages, problems = discover()
    assert problems == {} and set(MODELS) <= {page.id for page in pages}


@pytest.mark.parametrize("page, scene", SCENES, ids=[f"{p}-{s}" for p, s in SCENES])
def test_scene(page, scene):
    ctx = FakeContext()
    after = importlib.import_module(f"harbor_shell.pages.{page}.preview").SCENES[scene](ctx)
    model = getattr(importlib.import_module(f"harbor_shell.pages.{page}.model"), MODELS[page])(ctx)
    ctx.show()
    if callable(after):
        after(type("Page", (), {"model": model}))
    queued = ctx.api._replies
    missing = [f"{c.method} {c.path}" for c in ctx.api.calls if c.method != "STREAM" and not queued.get((c.method, c.path))]
    assert missing == []
    assert said(model).strip()
    check_words(model)


def test_the_keyring_pictures_show_the_keyring_question():
    from harbor_shell.pages.settings import preview
    from harbor_shell.pages.settings.model import SettingsModel
    shown = []
    for scene in ("keyring-gone", "keyring-leave"):
        ctx = FakeContext()
        after = preview.SCENES[scene](ctx)
        model = SettingsModel(ctx)
        ctx.show()
        if callable(after):
            after(type("Page", (), {"model": model}))
        shown.append(said(model))
    assert "that keyring isn't there now" in shown[0]
    assert shown[0] != shown[1]
