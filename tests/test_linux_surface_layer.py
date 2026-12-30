"""surface/layer.py: PyGObject 3.52+ (GIRepository 3.0), GIRepository 2.0, and typelib isolation."""
from __future__ import annotations

import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "linux"))

from harbor_shell.surface import layer  # noqa: E402


def _make_own(tmp_path: Path, *, with_typelibs: bool = True) -> Path:
    own = tmp_path / "layer-shell"
    own.mkdir()
    if with_typelibs:
        (own / "girepository-1.0").mkdir()
    return own


def _install_fake_gi(monkeypatch, *, version_info=None, versions: dict[str, object]):
    """Install a fake `gi` + `gi.repository` module supporting only the given GIRepository versions."""
    required: list[tuple[str, str]] = []
    loaded: dict[str, object] = {}

    gi = types.ModuleType("gi")
    if version_info is not None:
        gi.version_info = version_info

    def require_version(namespace: str, version: str) -> None:
        required.append((namespace, version))
        if namespace != "GIRepository" or version not in versions:
            raise ValueError(f"Namespace {namespace} not available for version {version}")
        loaded[namespace] = versions[version]

    gi.require_version = require_version

    repository = types.ModuleType("gi.repository")

    def _getattr(name: str):
        if name in loaded:
            return loaded[name]
        raise AttributeError(name)

    repository.__getattr__ = _getattr
    gi.repository = repository

    monkeypatch.setitem(sys.modules, "gi", gi)
    monkeypatch.setitem(sys.modules, "gi.repository", repository)
    monkeypatch.delitem(sys.modules, "gi.repository.GIRepository", raising=False)
    return required


@pytest.fixture(autouse=True)
def _reset_loaded(monkeypatch):
    monkeypatch.setattr(layer, "_loaded", False)


def test_preload_returns_false_without_wayland_display(monkeypatch, tmp_path):
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    called: list[str] = []
    monkeypatch.setattr(layer.ctypes, "CDLL", lambda name, mode=0: called.append(name))
    assert layer.preload(_make_own(tmp_path)) is False
    assert called == [] and not layer.loaded()


def test_system_library_never_prepends_bundled_typelibs(monkeypatch, tmp_path):
    """When the system libgtk4-layer-shell.so.0 loads, Harbor must not prepend its bundled typelibs."""
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    own = _make_own(tmp_path)
    loaded_libs: list[str] = []

    def fake_cdll(name: str, mode: int = 0):
        loaded_libs.append(name)
        return object()

    monkeypatch.setattr(layer.ctypes, "CDLL", fake_cdll)
    prepend_calls: list[tuple[str, str]] = []

    class _Repo:
        @classmethod
        def dup_default(cls):
            return cls()

        def prepend_search_path(self, path: str) -> None:
            prepend_calls.append(("search", path))

        def prepend_library_path(self, path: str) -> None:
            prepend_calls.append(("library", path))

    required = _install_fake_gi(
        monkeypatch,
        version_info=(3, 52, 0),
        versions={"3.0": types.SimpleNamespace(Repository=_Repo)},
    )

    assert layer.preload(own) is True
    assert layer.loaded() is True
    assert loaded_libs == [layer.LIBRARY]
    assert required == []
    assert prepend_calls == []


def test_bundled_library_uses_girepository_3_0_on_pygobject_3_52(monkeypatch, tmp_path):
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    own = _make_own(tmp_path)
    bundled_so = str(own / layer.LIBRARY)
    loaded_libs: list[str] = []

    def fake_cdll(name: str, mode: int = 0):
        loaded_libs.append(name)
        if name == layer.LIBRARY:
            raise OSError("not installed on system")
        return object()

    monkeypatch.setattr(layer.ctypes, "CDLL", fake_cdll)
    calls: list[tuple[str, str]] = []

    class _Repo3:
        @classmethod
        def dup_default(cls):
            calls.append(("dup_default", ""))
            return cls()

        def prepend_search_path(self, path: str) -> None:
            calls.append(("search", path))

        def prepend_library_path(self, path: str) -> None:
            calls.append(("library", path))

    required = _install_fake_gi(
        monkeypatch,
        version_info=(3, 52, 0),
        versions={"3.0": types.SimpleNamespace(Repository=_Repo3)},
    )

    assert layer.preload(own) is True
    assert layer.loaded() is True
    assert loaded_libs == [layer.LIBRARY, bundled_so]
    assert required == [("GIRepository", "3.0")]
    assert calls == [
        ("dup_default", ""),
        ("search", str(own / "girepository-1.0")),
        ("library", str(own)),
    ]


def test_bundled_library_uses_girepository_2_0_with_get_default(monkeypatch, tmp_path):
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    own = _make_own(tmp_path)
    bundled_so = str(own / layer.LIBRARY)

    def fake_cdll(name: str, mode: int = 0):
        if name == layer.LIBRARY:
            raise OSError("not installed on system")
        assert name == bundled_so
        return object()

    monkeypatch.setattr(layer.ctypes, "CDLL", fake_cdll)
    calls: list[tuple[str, str]] = []

    class _Repo2:
        @classmethod
        def get_default(cls):
            calls.append(("get_default", ""))
            return cls()

        def prepend_search_path(self, path: str) -> None:
            calls.append(("search", path))

        def prepend_library_path(self, path: str) -> None:
            calls.append(("library", path))

    # No version_info: tries 3.0 first, falls back cleanly to 2.0.
    required = _install_fake_gi(
        monkeypatch,
        versions={"2.0": types.SimpleNamespace(Repository=_Repo2)},
    )

    assert layer.preload(own) is True
    assert required == [("GIRepository", "3.0"), ("GIRepository", "2.0")]
    assert calls == [
        ("get_default", ""),
        ("search", str(own / "girepository-1.0")),
        ("library", str(own)),
    ]


@pytest.mark.parametrize("version_info, expected_version", [
    ((3, 48, 2), "2.0"),
    ((3, 52, 0), "3.0"),
])
def test_dual_girepository_selects_matching_version_for_pygobject(monkeypatch, tmp_path, version_info, expected_version):
    """When both GIRepository 2.0 and 3.0 typelibs exist, match PyGObject's own major version."""
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    own = _make_own(tmp_path)
    monkeypatch.setattr(
        layer.ctypes,
        "CDLL",
        lambda name, mode=0: (_ for _ in ()).throw(OSError("no system")) if name == layer.LIBRARY else object(),
    )
    picked: list[str] = []

    class _Repo2:
        @classmethod
        def get_default(cls):
            return cls()

        def prepend_search_path(self, path: str) -> None:
            picked.append(f"2.0:search:{path}")

        def prepend_library_path(self, path: str) -> None:
            picked.append(f"2.0:lib:{path}")

    class _Repo3:
        @classmethod
        def dup_default(cls):
            return cls()

        def prepend_search_path(self, path: str) -> None:
            picked.append(f"3.0:search:{path}")

        def prepend_library_path(self, path: str) -> None:
            picked.append(f"3.0:lib:{path}")

    required = _install_fake_gi(
        monkeypatch,
        version_info=version_info,
        versions={
            "2.0": types.SimpleNamespace(Repository=_Repo2),
            "3.0": types.SimpleNamespace(Repository=_Repo3),
        },
    )

    assert layer.preload(own) is True
    assert required == [("GIRepository", expected_version)]
    assert picked == [
        f"{expected_version}:search:{own / 'girepository-1.0'}",
        f"{expected_version}:lib:{own}",
    ]


def test_preload_returns_false_when_neither_system_nor_bundled_loads(monkeypatch, tmp_path):
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    own = _make_own(tmp_path)
    monkeypatch.setattr(layer.ctypes, "CDLL", lambda name, mode=0: (_ for _ in ()).throw(OSError("missing")))
    assert layer.preload(own) is False
    assert layer.loaded() is False


def test_bundled_library_succeeds_even_when_pygobject_is_missing(monkeypatch, tmp_path):
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    own = _make_own(tmp_path)
    monkeypatch.setattr(
        layer.ctypes,
        "CDLL",
        lambda name, mode=0: (_ for _ in ()).throw(OSError("no system")) if name == layer.LIBRARY else object(),
    )
    monkeypatch.setitem(sys.modules, "gi", None)
    assert layer.preload(own) is True
    assert layer.loaded() is True


def test_bundled_library_supports_girepository_2_0_staticmethods(monkeypatch, tmp_path):
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    own = _make_own(tmp_path)
    monkeypatch.setattr(
        layer.ctypes,
        "CDLL",
        lambda name, mode=0: (_ for _ in ()).throw(OSError("no system")) if name == layer.LIBRARY else object(),
    )
    calls: list[tuple[str, str]] = []

    class _StaticRepo2:
        @staticmethod
        def prepend_search_path(path: str) -> None:
            calls.append(("search", path))

        @staticmethod
        def prepend_library_path(path: str) -> None:
            calls.append(("library", path))

    _install_fake_gi(monkeypatch, version_info=(3, 48, 0), versions={"2.0": types.SimpleNamespace(Repository=_StaticRepo2)})
    assert layer.preload(own) is True
    assert calls == [("search", str(own / "girepository-1.0")), ("library", str(own))]
