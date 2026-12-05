"""Read and validate engine.lock.json: the only source of what Harbor downloads.

Every archive and the model are pinned by size and SHA-256. A field that does not
have the exact expected shape (including a placeholder left as "TODO") fails here,
before anything is fetched or started.
"""
from __future__ import annotations

import json
import platform
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

ARCHES = ("x86_64", "aarch64")
_MACHINE_ARCH = {"x86_64": "x86_64", "amd64": "x86_64", "aarch64": "aarch64", "arm64": "aarch64"}
# Downloads come from these hosts only, over HTTPS.
_BASE_URLS = {
    "engine": re.compile(r"https://github\.com/ggml-org/llama\.cpp/releases/download/[^/?#]+/"),
    "python": re.compile(r"https://github\.com/astral-sh/python-build-standalone/releases/download/[0-9]{8}/"),
}
_SHA256 = re.compile(r"[0-9a-f]{64}")
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]*")
_REVISION = re.compile(r"[0-9a-f]{40}")
_REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*")
_MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


class LockError(ValueError):
    pass


@dataclass(frozen=True)
class Asset:
    name: str
    size: int
    sha256: str
    url: str


@dataclass(frozen=True)
class Lock:
    doc: dict

    @property
    def model_id(self) -> str:
        return self.doc["model"]["id"]

    @property
    def model_context(self) -> int:
        return self.doc["model"]["context"]

    @property
    def engine_root(self) -> str:
        return self.doc["engine"]["root"]

    @property
    def engine_server(self) -> str:
        return self.doc["engine"]["server"]

    def engine_asset(self, arch: str) -> Asset:
        return _asset(self.doc["engine"], arch)

    def python_asset(self, arch: str) -> Asset:
        return _asset(self.doc["python"], arch)

    def model_asset(self) -> Asset:
        model = self.doc["model"]
        url = f"https://huggingface.co/{model['repo']}/resolve/{model['revision']}/{quote(model['file'])}"
        return Asset(model["file"], model["size"], model["sha256"], url)

    def allowed_urls(self) -> frozenset[str]:
        urls = {self.model_asset().url}
        for arch in ARCHES:
            urls.add(self.engine_asset(arch).url)
            urls.add(self.python_asset(arch).url)
        return frozenset(urls)


def _asset(section: dict, arch: str) -> Asset:
    if arch not in ARCHES:
        raise LockError(f"unsupported architecture: {arch}")
    entry = section["assets"][arch]
    # quote() turns the "+" in python-build-standalone names into %2B, as GitHub serves them.
    return Asset(entry["name"], entry["size"], entry["sha256"], section["base_url"] + quote(entry["name"]))


def host_arch(machine: str | None = None) -> str:
    machine = (machine or platform.machine()).lower()
    if machine not in _MACHINE_ARCH:
        raise LockError(f"unsupported architecture: {machine}")
    return _MACHINE_ARCH[machine]


def _require(condition: bool, where: str) -> None:
    if not condition:
        raise LockError(f"engine.lock.json: invalid {where}")


def _size(value) -> bool:
    return type(value) is int and value > 0


def _check_assets(section: dict, where: str) -> None:
    assets = section.get("assets")
    _require(isinstance(assets, dict) and set(assets) == set(ARCHES), f"{where}.assets")
    for arch, entry in assets.items():
        _require(isinstance(entry, dict) and set(entry) == {"name", "size", "sha256"}, f"{where}.assets.{arch}")
        _require(isinstance(entry["name"], str) and _NAME.fullmatch(entry["name"]) is not None,
                 f"{where}.assets.{arch}.name")
        _require(_size(entry["size"]), f"{where}.assets.{arch}.size")
        _require(isinstance(entry["sha256"], str) and _SHA256.fullmatch(entry["sha256"]) is not None,
                 f"{where}.assets.{arch}.sha256")


def validate(doc) -> Lock:
    _require(isinstance(doc, dict) and doc.get("schema") == 1
             and set(doc) == {"schema", "engine", "model", "python"}, "document")
    engine, model, python = doc["engine"], doc["model"], doc["python"]
    _require(isinstance(engine, dict)
             and set(engine) == {"name", "license", "tag", "base_url", "root", "server", "assets"}, "engine")
    _require(isinstance(engine["tag"], str) and re.fullmatch(r"b[0-9]+", engine["tag"]) is not None, "engine.tag")
    _require(isinstance(engine["base_url"], str) and _BASE_URLS["engine"].fullmatch(engine["base_url"]) is not None
             and engine["base_url"].endswith(f"/{engine['tag']}/"), "engine.base_url")
    _require(engine["root"] == f"llama-{engine['tag']}", "engine.root")
    _require(engine["server"] == "llama-server", "engine.server")
    _check_assets(engine, "engine")

    _require(isinstance(model, dict) and set(model) == {
        "id", "license", "repo", "revision", "file", "size", "sha256", "context"}, "model")
    _require(isinstance(model["id"], str) and _MODEL_ID.fullmatch(model["id"]) is not None, "model.id")
    _require(isinstance(model["repo"], str) and _REPO.fullmatch(model["repo"]) is not None, "model.repo")
    _require(isinstance(model["revision"], str) and _REVISION.fullmatch(model["revision"]) is not None,
             "model.revision")
    _require(isinstance(model["file"], str) and _NAME.fullmatch(model["file"]) is not None
             and model["file"].endswith(".gguf"), "model.file")
    _require(_size(model["size"]), "model.size")
    _require(isinstance(model["sha256"], str) and _SHA256.fullmatch(model["sha256"]) is not None, "model.sha256")
    _require(type(model["context"]) is int and 2048 <= model["context"] <= 262144, "model.context")

    _require(isinstance(python, dict)
             and set(python) == {"name", "license", "version", "release", "base_url", "assets"}, "python")
    _require(isinstance(python["version"], str) and re.fullmatch(r"3\.13\.[0-9]+", python["version"]) is not None,
             "python.version")
    _require(isinstance(python["base_url"], str) and _BASE_URLS["python"].fullmatch(python["base_url"]) is not None
             and python["base_url"].endswith(f"/{python['release']}/"), "python.base_url")
    _check_assets(python, "python")
    for arch, entry in python["assets"].items():
        _require(entry["name"].startswith(f"cpython-{python['version']}+{python['release']}-")
                 and entry["name"].endswith("-unknown-linux-gnu-install_only.tar.gz"), f"python.assets.{arch}.name")
    return Lock(doc)


def load(path: Path) -> Lock:
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise LockError(f"engine.lock.json unreadable: {error}") from None
    return validate(doc)
