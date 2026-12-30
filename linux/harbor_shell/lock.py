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
class Shape:
    """What a chat model's memory depends on, from its GGUF header: its layers, the longest context
    it was trained for, its attention memory per 1,024 tokens (MiB, f16, the layers that keep their
    own), and its per-layer embedding table (MiB), which stays in system memory, mapped."""
    layers: int
    context_max: int
    kv_mb_per_1k: int
    lookup_mb: int


@dataclass(frozen=True)
class Model:
    """One pinned GGUF and, when it can read pictures, its vision projector."""
    id: str
    label: str
    context: int
    file: Asset
    projector: Asset | None = None
    shape: Shape | None = None          # chat models only


@dataclass(frozen=True)
class Lock:
    doc: dict

    # The first model is the default: what `harbor setup` downloads when nothing has
    # been chosen for this computer.
    @property
    def model_id(self) -> str:
        return self.doc["models"][0]["id"]

    @property
    def model_context(self) -> int:
        return self.doc["models"][0]["context"]

    @property
    def models(self) -> tuple[Model, ...]:
        return tuple(_model(entry) for entry in self.doc["models"])

    @property
    def embedding(self) -> Model:
        return _model(self.doc["embedding"])

    @property
    def selftest(self) -> Model:
        """A 19 MB model every device answers a fixed prompt with, before a large download."""
        return _model(self.doc["selftest"])

    def model(self, model_id: str) -> Model | None:
        return next((entry for entry in self.models if entry.id == model_id), None)

    @property
    def engine_root(self) -> str:
        return self.doc["engine"]["root"]

    @property
    def engine_server(self) -> str:
        return self.doc["engine"]["server"]

    @property
    def engine_tag(self) -> str:
        return self.doc["engine"]["tag"]

    @property
    def cuda_min_driver(self) -> str:
        return self.doc["engine"]["cuda"]["min_driver"]

    def engine_asset(self, arch: str) -> Asset:
        return _asset(self.doc["engine"], arch)

    def cuda_assets(self, arch: str) -> tuple[Asset, ...]:
        """The optional NVIDIA engine: the engine itself, then NVIDIA's runtime. Empty
        where there is none (aarch64)."""
        engine = self.doc["engine"]
        return tuple(Asset(entry["name"], entry["size"], entry["sha256"], engine["base_url"] + quote(entry["name"]))
                     for entry in engine["cuda"]["assets"].get(arch, ()))

    def python_asset(self, arch: str) -> Asset:
        return _asset(self.doc["python"], arch)

    def model_asset(self) -> Asset:
        return self.models[0].file

    def setup_assets(self, model_id: str | None = None, *, include_embedding: bool = True,
                     include_projector: bool = True) -> tuple[Asset, ...]:
        """The pinned files `harbor setup` downloads for `model_id` (default: the first model):
        the chat GGUF, its vision projector when present, and the embedding model."""
        entry = self.models[0] if model_id is None else self.model(model_id)
        if entry is None:
            known = ", ".join(m.id for m in self.models)
            raise LockError(f"unknown model {model_id!r} (available: {known})")
        assets: list[Asset] = [entry.file]
        if include_projector and entry.projector is not None:
            assets.append(entry.projector)
        if include_embedding:
            assets.append(self.embedding.file)
        return tuple(assets)

    def allowed_urls(self) -> frozenset[str]:
        urls = set()
        for entry in (*self.models, self.embedding, self.selftest):
            urls.add(entry.file.url)
            if entry.projector:
                urls.add(entry.projector.url)
        for arch in ARCHES:
            urls.add(self.engine_asset(arch).url)
            urls.add(self.python_asset(arch).url)
            urls.update(asset.url for asset in self.cuda_assets(arch))
        return frozenset(urls)


def _model(entry: dict) -> Model:
    base = f"https://huggingface.co/{entry['repo']}/resolve/{entry['revision']}/"

    def asset(part: dict) -> Asset:
        return Asset(part["file"], part["size"], part["sha256"], base + quote(part["file"]))
    projector = entry.get("projector")
    shape = entry.get("shape")
    return Model(entry["id"], entry["label"], entry["context"], asset(entry),
                 asset(projector) if projector else None, Shape(**shape) if shape else None)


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


def _check_entry(entry, where: str) -> None:
    _require(isinstance(entry, dict) and set(entry) == {"name", "size", "sha256"}, where)
    _require(isinstance(entry["name"], str) and _NAME.fullmatch(entry["name"]) is not None, f"{where}.name")
    _require(_size(entry["size"]), f"{where}.size")
    _require(isinstance(entry["sha256"], str) and _SHA256.fullmatch(entry["sha256"]) is not None, f"{where}.sha256")


def _check_assets(section: dict, where: str) -> None:
    assets = section.get("assets")
    _require(isinstance(assets, dict) and set(assets) == set(ARCHES), f"{where}.assets")
    for arch, entry in assets.items():
        _check_entry(entry, f"{where}.assets.{arch}")


def _check_file(part: dict, where: str) -> None:
    _require(isinstance(part["file"], str) and _NAME.fullmatch(part["file"]) is not None
             and part["file"].endswith(".gguf"), f"{where}.file")
    _require(_size(part["size"]), f"{where}.size")
    _require(isinstance(part["sha256"], str) and _SHA256.fullmatch(part["sha256"]) is not None, f"{where}.sha256")


def _check_model(model, where: str) -> None:
    _require(isinstance(model, dict) and set(model) - {"projector", "shape"} == {
        "id", "label", "license", "repo", "revision", "file", "size", "sha256", "context"}, where)
    _require(isinstance(model["id"], str) and _MODEL_ID.fullmatch(model["id"]) is not None, f"{where}.id")
    _require(isinstance(model["label"], str) and bool(model["label"].strip()), f"{where}.label")
    _require(isinstance(model["repo"], str) and _REPO.fullmatch(model["repo"]) is not None, f"{where}.repo")
    _require(isinstance(model["revision"], str) and _REVISION.fullmatch(model["revision"]) is not None,
             f"{where}.revision")
    _check_file(model, where)
    _require(type(model["context"]) is int and 128 <= model["context"] <= 262144, f"{where}.context")
    if "shape" in model:
        shape = model["shape"]
        _require(isinstance(shape, dict) and set(shape) == {"layers", "context_max", "kv_mb_per_1k", "lookup_mb"}
                 and all(type(value) is int for value in shape.values()), f"{where}.shape")
        _require(1 <= shape["layers"] <= 512 and model["context"] <= shape["context_max"] <= 1048576
                 and 1 <= shape["kv_mb_per_1k"] <= 4096 and 0 <= shape["lookup_mb"] < model["size"] // 2**20,
                 f"{where}.shape")
    if "projector" in model:
        part = model["projector"]
        _require(isinstance(part, dict) and set(part) == {"file", "size", "sha256"}, f"{where}.projector")
        _check_file(part, f"{where}.projector")


def validate(doc) -> Lock:
    _require(isinstance(doc, dict) and doc.get("schema") == 2
             and set(doc) == {"schema", "engine", "models", "embedding", "selftest", "python"}, "document")
    engine, models, python = doc["engine"], doc["models"], doc["python"]
    _require(isinstance(engine, dict)
             and set(engine) == {"name", "license", "tag", "base_url", "root", "server", "assets", "cuda"}, "engine")
    _require(isinstance(engine["tag"], str) and re.fullmatch(r"b[0-9]+", engine["tag"]) is not None, "engine.tag")
    _require(isinstance(engine["base_url"], str) and _BASE_URLS["engine"].fullmatch(engine["base_url"]) is not None
             and engine["base_url"].endswith(f"/{engine['tag']}/"), "engine.base_url")
    _require(engine["root"] == f"llama-{engine['tag']}", "engine.root")
    _require(engine["server"] == "llama-server", "engine.server")
    _check_assets(engine, "engine")

    cuda = engine["cuda"]
    _require(isinstance(cuda, dict) and set(cuda) == {"license", "min_driver", "assets"}, "engine.cuda")
    _require(isinstance(cuda["min_driver"], str)
             and re.fullmatch(r"[0-9]+(\.[0-9]+){1,2}", cuda["min_driver"]) is not None, "engine.cuda.min_driver")
    _require(isinstance(cuda["assets"], dict) and set(cuda["assets"]) <= set(ARCHES), "engine.cuda.assets")
    for arch, entries in cuda["assets"].items():
        _require(isinstance(entries, list) and len(entries) == 2, f"engine.cuda.assets.{arch}")
        for index, entry in enumerate(entries):
            _check_entry(entry, f"engine.cuda.assets.{arch}.{index}")

    _require(isinstance(models, list) and bool(models), "models")
    for index, model in enumerate(models):
        _check_model(model, f"models.{index}")
        _require("shape" in model, f"models.{index}.shape")
        # Harbor's tools need this much context.
        _require(model["context"] >= 8192, f"models.{index}.context")
    _check_model(doc["embedding"], "embedding")
    _check_model(doc["selftest"], "selftest")
    everything = [*models, doc["embedding"], doc["selftest"]]
    _require(len({model["id"] for model in everything}) == len(everything), "model ids (repeated)")
    files = [part["file"] for model in everything for part in (model, model.get("projector")) if part]
    _require(len(set(files)) == len(files), "model files (repeated)")

    _require(isinstance(python, dict)
             and set(python) == {"name", "license", "version", "release", "base_url", "assets"}, "python")
    _require(isinstance(python["version"], str) and re.fullmatch(r"3\.13\.[0-9]+", python["version"]) is not None,
             "python.version")
    _require(isinstance(python["base_url"], str) and _BASE_URLS["python"].fullmatch(python["base_url"]) is not None
             and python["base_url"].endswith(f"/{python['release']}/"), "python.base_url")
    _check_assets(python, "python")
    for arch, entry in python["assets"].items():
        _require(entry["name"].startswith(f"cpython-{python['version']}+{python['release']}-")
                 and entry["name"].endswith("-unknown-linux-gnu-install_only_stripped.tar.gz"), f"python.assets.{arch}.name")
    return Lock(doc)


def load(path: Path) -> Lock:
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise LockError(f"engine.lock.json unreadable: {error}") from None
    return validate(doc)
