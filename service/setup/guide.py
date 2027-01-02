"""Turns raw facts about this Mac and its inference apps into a setup checklist.

The checklist uses passed-in model facts and the selected engine profile, so
the same logic serves the first-run guide, Settings, and tests.
"""
from __future__ import annotations

import platform
import re
import shlex
from dataclasses import dataclass
from typing import Any

from service import hostplatform

from . import catalog
from .engines import BUNDLED, EXTERNAL_ENGINES, OMLX, EngineState, main_engine_profile
from . import hardware as hardware_mod
from .hardware import Hardware

# Text roles a single "use this model" choice sets, and their labels.
TEXT_ROLES = ("fast", "general", "coding", "reasoning")
ROLE_LABELS = {"fast": "Fast & routing", "general": "General & agentic",
               "coding": "Coding", "reasoning": "Reasoning"}
# oMLX 0.7.0 and later need macOS 26. The bundled engine's own (fractional)
# requirement is reported separately in bundled_engine.minimum_macos.
OMLX_MIN_MACOS = 26
# Legacy major-only wire field. The packaged engine's authoritative fractional
# requirement is reported separately in bundled_engine.minimum_macos.
# Same wording as Settings' local-provider panel. Loopback proves the app is on this
# Mac, not that it keeps prompts there, so this must never claim more than that.
EXTERNAL_ENGINE_DISCLOSURE = (
    "Reasoning prompts are sent to the app you connect. If you also let it run tools, the "
    "results of those tools — your calendar, mail, messages, notes and files — are sent to it "
    "too. Harbor does not automatically send earlier conversation summaries or remembered facts. "
    "Routing, summary generation, search and memory stay with managed models. A loopback app "
    "without an API key is not identity-verified; connect only one you trust.")


def visible_test_answer(payload: object) -> str:
    """Validate setup evidence before /chat discards completion metadata.

    Keep the complete-visible-assistant contract used by the raw engine smoke.
    This pure check never launches or queries an engine.
    """
    if isinstance(payload, dict) and payload.get("error") is not None:
        raise ValueError("The model returned an error. Try again or pick another model.")
    choices = payload.get("choices") if isinstance(payload, dict) else None
    choice = choices[0] if isinstance(choices, list) and choices else None
    if not isinstance(choice, dict) or choice.get("finish_reason") != "stop":
        raise ValueError("The model did not finish its answer. Try again or pick another model.")
    message = choice.get("message")
    if not isinstance(message, dict) or message.get("role") != "assistant":
        raise ValueError("The model returned no assistant answer. Try again or pick another model.")
    content = message.get("content")
    if not isinstance(content, str):
        raise ValueError("The model returned no visible answer. Try again or pick another model.")
    content = re.sub(r"(?is)<think>(?:(?!</?think>).)*</think>", "", content)
    if "<think" in content.lower() or "</think" in content.lower():
        raise ValueError("The model returned unfinished reasoning. Try again or pick another model.")
    content = content.strip()
    if not content:
        raise ValueError("The model gave no visible answer. It may be spending its whole budget thinking; try again or pick another model.")
    return content


def remote_model() -> dict | None:
    """The model every answer comes from when Harbor is remote-only: its id and the
    provider's host and name ("OpenRouter", "Gemini API", else the host), for the app
    to name it ("Gemini 3.8 Flash · OpenRouter"). No
    credential and no path; None when Harbor isn't remote-only."""
    try:
        from urllib.parse import urlsplit
        from service.inference.remote_policy import remote_only_profile
        profile = remote_only_profile()
        if profile is None:
            return None
        host = urlsplit(profile.base_url).hostname or ""
        from service.inference.providers import wire_provider
        wire = wire_provider(getattr(profile, "provider", "openai-compatible"), profile.base_url)
        provider = {"gemini": "Gemini API", "openrouter": "OpenRouter"}.get(wire, host)
        return {"id": profile.model_id, "host": host, "provider": provider}
    except Exception:  # noqa: BLE001 — setup status must answer regardless
        return None


def remote_only() -> bool:
    """Whether every answer comes from a remote provider. An invalid remote
    configuration is not remote-only here; inference reports that itself."""
    try:
        from service.inference.remote_policy import remote_only_profile
        return remote_only_profile() is not None
    except Exception:  # noqa: BLE001 — setup status must answer regardless
        return False


_UNSET: Any = object()


def local_provider_ready() -> dict | None:
    """Active, tool-qualified external loopback app (Ollama, LM Studio, llama.cpp)
    that can power Harbor on its own without downloading a managed model, else None."""
    try:
        from service.config import local_provider_ready_for_harbor
        return local_provider_ready_for_harbor()
    except Exception:  # noqa: BLE001 — setup status must answer regardless
        return None


def host_macos_major() -> int | None:
    """This Mac's major macOS version, or None when it can't be read."""
    from service.engine.mode import host_macos_version
    match = re.match(r"\d+", host_macos_version() or "")
    return int(match.group()) if match else None


@dataclass(frozen=True)
class OmlxState:
    installed: bool
    running: bool
    model_dir: str | None = None
    admin_url: str = "http://127.0.0.1:8000/admin"


def _entry(model_id: str, hardware: Hardware, tool_capable: list[str],
           installed: list[str] | None = None) -> dict:
    known = catalog.by_id(model_id)
    if known:
        return {"id": model_id, "label": f"{known.label} · {known.quant}",
                "size_gb": known.size_gb, "fit": catalog.fit(known, hardware.ram_gb, installed),
                "tested": known.tested, "note": known.note}
    return {"id": model_id, "label": model_id, "size_gb": None, "fit": "unknown",
            "tested": model_id in tool_capable,
            "note": "Not one of Harbor's tested models." if model_id not in tool_capable
                    else "Qualified for Harbor's tool loop."}


def _label(model_id: str) -> str:
    known = catalog.by_id(model_id)
    return f"{known.label} · {known.quant}" if known else model_id


def download_info(model_id: str | None, model_dir: str | None) -> dict | None:
    """Catalogue details, including a manual fallback for external engines."""
    known = catalog.by_id(model_id) if model_id else None
    if not known or not known.repo:
        return None
    target = f"{model_dir.rstrip('/')}/{known.repo}" if model_dir else None
    # The folder comes from oMLX's settings and the user pastes this into Terminal.
    command = (f"hf download {known.repo} --local-dir {shlex.quote(target)}" if target
               else f"hf download {known.repo}")
    return {"model": known.id, "label": f"{known.label} · {known.quant}",
            "size_gb": known.size_gb, "repo": known.repo,
            "url": f"https://huggingface.co/{known.repo}", "command": command,
            "install_hf": "python3 -m pip install -U huggingface_hub"}


def _linux_catalog() -> tuple[list[dict], dict]:
    """Linux GGUF chat models and embedding model from engine.lock.json, with a safe fallback."""
    try:
        from service.engine.linux import layout as linux_layout
        locked = linux_layout.lock()
        doc_models = {entry["id"]: entry for entry in locked.doc.get("models", [])}
        chat = []
        for model in locked.models:
            size = model.file.size + (model.projector.size if model.projector else 0)
            chat.append({
                "id": model.id,
                "label": model.label,
                "size_gb": round(size / 1e9, 1),
                "repo": (doc_models.get(model.id) or {}).get("repo"),
                "context": model.context,
            })
        emb = locked.embedding
        emb_doc = locked.doc.get("embedding") or {}
        embed = {
            "id": emb.id,
            "label": emb.label,
            "size_gb": round(emb.file.size / 1e9, 1),
            "repo": emb_doc.get("repo"),
        }
        if chat:
            return chat, embed
    except Exception:  # noqa: BLE001 — fallback keeps status responsive if lock is unavailable
        pass
    return (
        [{
            "id": hostplatform.LINUX_GENERAL_MODEL,
            "label": "Gemma 4 E2B",
            "size_gb": 3.3,
            "repo": "google/gemma-4-E2B-it-qat-q4_0-gguf",
            "context": hostplatform.LINUX_DEFAULT_CONTEXT,
        }],
        {
            "id": "Qwen3-Embedding-0.6B-Q8_0",
            "label": "Qwen3 Embedding 0.6B",
            "size_gb": 0.6,
            "repo": "Qwen/Qwen3-Embedding-0.6B-GGUF",
        },
    )


def _linux_download_info(meta: dict | None) -> dict | None:
    if not meta or not meta.get("repo"):
        return None
    return {
        "model": meta["id"],
        "label": f"{meta['label']} · GGUF",
        "size_gb": meta.get("size_gb"),
        "repo": meta["repo"],
        "url": f"https://huggingface.co/{meta['repo']}",
        "command": "Manage local models in Harbor's Settings › Models.",
    }


def _linux_external_card(profile, *, port, running: bool, models: list[str]) -> dict:
    summary = profile.summary.replace("which oMLX and Harbor use", "which Harbor reserves")
    return {
        "id": profile.id, "label": profile.label, "port": port, "runs_tools": False,
        "summary": hostplatform.say(summary), "how_to_start": hostplatform.say(profile.how_to_start),
        "url": profile.url, "running": running, "models": len(models), "model_ids": models,
    }


def _build_linux_status(*, hardware: Hardware, omlx: OmlxState, installed: list[str],
                        models_source: str, roles: dict[str, dict], externals: list[EngineState],
                        tool_capable: list[str], linux_engine: dict | None = None,
                        local_provider: dict | None = _UNSET) -> dict:
    """Setup status for Linux: llama.cpp (llama-server) and GGUF models only, no oMLX or MLX."""
    from service.engine import linux as linux_engine_mod

    ext_provider = local_provider_ready() if local_provider is _UNSET else local_provider

    managed = linux_engine is not None or linux_engine_mod.managed()
    cat_models, embedder = _linux_catalog()
    by_id = {m["id"]: m for m in cat_models}
    embed_id = embedder["id"]
    chat_models = [m for m in installed if m != embed_id
                   and "embedding" not in m.lower() and "rerank" not in m.lower()]

    if linux_engine is not None:
        view_models = {m["id"]: m for m in linux_engine.get("models") or [] if isinstance(m, dict) and m.get("id")}
        rec_info = linux_engine.get("recommended")
        recommended_id = (rec_info.get("model") if isinstance(rec_info, dict) and rec_info.get("model")
                          else cat_models[0]["id"])
        fits = bool(linux_engine.get("local"))
        warning = linux_engine.get("no_local_reason") or None
        search_installed = bool((linux_engine.get("search_model") or {}).get("installed")) or embed_id in installed
        device = linux_engine.get("device") if isinstance(linux_engine.get("device"), dict) else {}
        loaded = bool(linux_engine.get("loaded"))
        in_use = next((m["id"] for m in view_models.values() if m.get("in_use")), None)
        use_id = in_use or next((m["id"] for m in cat_models if m["id"] in chat_models),
                                chat_models[0] if chat_models else None)
    else:
        view_models = {}
        # Prefer the larger GGUF on 16+ GB systems when present in the lock, else E2B.
        if hardware.ram_gb >= 16 and len(cat_models) > 1:
            recommended_id = cat_models[-1]["id"]
        else:
            recommended_id = cat_models[0]["id"]
        if hardware.ram_gb == 0:
            fits = False
            warning = ("Harbor couldn't read how much memory this computer has, so it can't tell yet "
                       "which model will fit. It tries again in a moment.")
        elif hardware.ram_gb < catalog.LOCAL_FLOOR_GB:
            fits = False
            warning = (f"Harbor's local models need a computer with at least {catalog.LOCAL_FLOOR_GB} GB "
                       f"of memory, and this one has {hardware.ram_gb} GB. Connect a cloud provider in "
                       "Settings › Models instead.")
        else:
            fits = True
            warning = None
        search_installed = embed_id in installed
        device = {}
        loaded = omlx.running
        use_id = next((m["id"] for m in cat_models if m["id"] in chat_models),
                      chat_models[0] if chat_models else None)

    ranked_ids = [recommended_id, *[m["id"] for m in cat_models if m["id"] != recommended_id]]
    ordered = sorted(chat_models, key=lambda m: (ranked_ids.index(m) if m in ranked_ids else len(ranked_ids), m))

    entries: list[dict] = []
    for mid in ordered:
        meta = by_id.get(mid)
        vrow = view_models.get(mid) or {}
        if meta:
            model_fits = vrow.get("fits", fits)
            fit_label = ("recommended" if mid == recommended_id and model_fits
                         else ("good" if model_fits else "heavy"))
            entries.append({
                "id": mid,
                "label": f"{meta['label']} · GGUF",
                "size_gb": vrow.get("size_gb", meta.get("size_gb")),
                "fit": fit_label,
                "tested": True,
                "note": "Harbor's pinned GGUF model for llama-server.",
            })
        else:
            entries.append({
                "id": mid,
                "label": mid,
                "size_gb": None,
                "fit": "unknown",
                "tested": mid in tool_capable,
                "note": ("Qualified for Harbor's tool loop." if mid in tool_capable
                         else "Not one of Harbor's tested models."),
            })

    checks: list[dict] = []
    if linux_engine is not None:
        if device.get("state") == "failed":
            engine_running = False
            checks.append({
                "id": "engine", "state": "warn",
                "title": "Harbor's engine (llama.cpp) needs attention",
                "detail": device.get("detail") or "Check Settings › Models to configure llama-server.",
                "action": "start_engine",
            })
        elif loaded:
            engine_running = True
            checks.append({
                "id": "engine", "state": "ok",
                "title": "Harbor's engine (llama.cpp) is ready",
                "detail": "The local llama-server engine is answering on this computer.",
            })
        elif fits or chat_models:
            engine_running = True
            checks.append({
                "id": "engine", "state": "ok",
                "title": "Harbor's engine (llama.cpp) is ready",
                "detail": "Harbor starts llama-server automatically when needed.",
            })
        elif ext_provider:
            engine_running = False
            checks.append({
                "id": "engine", "state": "ok",
                "title": "External local app is ready",
                "detail": f"Harbor is answering through your local app ({ext_provider['model_id']}).",
            })
        else:
            engine_running = False
            checks.append({
                "id": "engine", "state": "todo",
                "title": "No local model fits this computer",
                "detail": warning or "Connect a cloud provider in Settings › Models.",
                "action": "no_local_fit",
            })
    else:
        engine_running = omlx.running
        if omlx.running:
            checks.append({
                "id": "engine", "state": "ok",
                "title": "Harbor's engine (llama.cpp) is ready",
                "detail": "The engine is answering on this computer.",
            })
        elif ext_provider:
            checks.append({
                "id": "engine", "state": "ok",
                "title": "External local app is ready",
                "detail": f"Harbor is answering through your local app ({ext_provider['model_id']}).",
            })
        else:
            checks.append({
                "id": "engine", "state": "warn",
                "title": "Harbor's engine (llama.cpp) isn't answering",
                "detail": "Quit Harbor and start it again; `harbor doctor` shows what is missing.",
            })

    missing = [r for r in TEXT_ROLES
               if roles.get(r, {}).get("endpoint", "local") == "local"
               and roles.get(r, {}).get("model") not in installed]
    if ext_provider and (not chat_models or missing or (linux_engine is None and not omlx.running and not installed)):
        checks.append({
            "id": "model", "state": "ok",
            "title": "External local model is set",
            "detail": f"Harbor is using {ext_provider['model_id']} through your connected local app.",
        })
    elif linux_engine is None and not omlx.running and not installed:
        checks.append({
            "id": "model", "state": "todo", "title": "Choose a model",
            "detail": "Harbor will list your models once Harbor's engine (llama.cpp) is running.",
        })
    elif not chat_models:
        if not fits:
            checks.append({
                "id": "model", "state": "todo", "title": "No model fits this computer",
                "detail": warning or "No local GGUF model fits this computer. Connect a cloud provider in Settings › Models.",
                "action": "no_local_fit",
            })
        else:
            checks.append({
                "id": "model", "state": "todo", "title": "Download a model",
                "detail": "No chat model is installed yet. Open Settings › Models to download one.",
                "action": "download_model",
            })
    elif missing:
        names = ", ".join(sorted({roles.get(r, {}).get("model") or "(none)" for r in missing}))
        checks.append({
            "id": "model", "state": "todo", "title": "Pick an installed model",
            "detail": f"Harbor is set to use {names}, which isn't installed.",
            "action": "apply_model",
        })
    else:
        checks.append({
            "id": "model", "state": "ok", "title": "Models are set",
            "detail": "Every role points at an installed model.",
        })

    checks.append({
        "id": "search",
        "state": "ok" if search_installed else "warn",
        "title": "Semantic search model" if search_installed else "Optional embedding model",
        "detail": ("Installed." if search_installed
                   else "Optional. Without it, local search falls back to keyword matching."),
    })

    rec_meta = by_id.get(recommended_id)
    rec_label = f"{rec_meta['label']} · GGUF" if rec_meta else recommended_id
    download = (None if (not fits or recommended_id in chat_models)
                else _linux_download_info(rec_meta))
    ready = all(c["state"] == "ok" for c in checks if c["id"] in ("engine", "model"))
    how_to_start = ("Harbor starts llama-server automatically when needed; manage it in Settings › Models."
                    if managed else
                    "Harbor's launcher starts llama-server automatically; manage models in Settings › Models.")
    return {
        "ready": ready,
        "remote_only": remote_only(),
        "remote_model": remote_model(),
        "local_provider": ext_provider,
        "hardware": {"chip": hardware.chip, "ram_gb": hardware.ram_gb, "tier": hardware.tier},
        "linux_engine": {
            "managed": managed,
            "running": engine_running,
            "loaded": loaded,
            "local": fits,
            "model_dir": omlx.model_dir,
            "device": device or None,
            "models": linux_engine.get("models") if linux_engine is not None else [],
        },
        "models": {
            "source": models_source,
            "installed": entries,
            "recommended": recommended_id,
            "recommended_label": rec_label,
            "use": use_id,
            "warning": warning,
            "fits": fits,
            "download": download,
            "embedding_download": None if search_installed else _linux_download_info(embedder),
        },
        "roles": [{"role": r, "label": ROLE_LABELS[r], **roles.get(r, {})} for r in TEXT_ROLES],
        "engines": [
            {
                "id": "llama-server", "label": "Harbor's local engine (llama.cpp)", "port": None,
                "runs_tools": True,
                "summary": "Runs everything in Harbor locally using llama-server (GGUF models).",
                "how_to_start": how_to_start,
                "url": "https://github.com/ggml-org/llama.cpp",
                "running": engine_running, "models": len(chat_models),
            },
            *[_linux_external_card(e.profile, port=e.port, running=True, models=e.models)
              for e in externals],
            *[_linux_external_card(p, port=p.port, running=False, models=[])
              for p in EXTERNAL_ENGINES
              if p.id not in {e.profile.id for e in externals}],
        ],
        "checks": checks,
        "disclosure": hostplatform.say(EXTERNAL_ENGINE_DISCLOSURE),
    }


def build_status(*, hardware: Hardware, omlx: OmlxState, installed: list[str],
                 models_source: str, roles: dict[str, dict], externals: list[EngineState],
                 tool_capable: list[str], linux_engine: dict | None = None,
                 local_provider: dict | None = _UNSET) -> dict:
    ext_provider = local_provider_ready() if local_provider is _UNSET else local_provider
    if hostplatform.IS_LINUX:
        return _build_linux_status(
            hardware=hardware, omlx=omlx, installed=installed, models_source=models_source,
            roles=roles, externals=externals, tool_capable=tool_capable, linux_engine=linux_engine,
            local_provider=ext_provider,
        )
    ranked = [m.id for m in catalog.in_use_order(hardware.ram_gb, installed)]
    rec = catalog.recommend(hardware.ram_gb, installed)
    chat_models = [m for m in installed if m != catalog.EMBEDDING_MODEL.id
                   and "embedding" not in m.lower() and "rerank" not in m.lower()]
    # Catalog models first in recommended order, then everything else.
    ordered = sorted(chat_models, key=lambda m: (ranked.index(m) if m in ranked else len(ranked), m))
    entries = [_entry(m, hardware, tool_capable, installed) for m in ordered]
    engine = main_engine_profile()
    built_in = engine is BUNDLED

    checks: list[dict] = []
    if built_in and omlx.running:
        checks.append({"id": "engine", "state": "ok", "title": "Harbor's built-in engine is ready",
                       "detail": "The built-in engine is answering on this Mac."})
    elif ext_provider and not omlx.running:
        checks.append({"id": "engine", "state": "ok", "title": "External local app is ready",
                       "detail": f"Harbor is answering through your local app ({ext_provider['model_id']})."})
    elif built_in:
        checks.append({"id": "engine", "state": "warn", "title": "Start Harbor's built-in engine",
                       "detail": "The engine isn't answering yet. Start it here, or retry if startup failed.",
                       "action": "start_engine"})
    elif hostplatform.IS_LINUX:
        # The Linux launcher starts llama.cpp's llama-server before this service and
        # stops both together; there is no oMLX to install or start here.
        if omlx.running:
            checks.append({"id": "engine", "state": "ok", "title": "Harbor's engine (llama.cpp) is ready",
                           "detail": "The engine is answering on this computer."})
        else:
            checks.append({"id": "engine", "state": "warn", "title": "Harbor's engine (llama.cpp) isn't answering",
                           "detail": "Quit Harbor and start it again; `harbor doctor` shows what is missing."})
    elif omlx.running:
        checks.append({"id": "engine", "state": "ok", "title": "oMLX is running",
                       "detail": "Harbor's main inference engine is ready."})
    elif omlx.installed:
        checks.append({"id": "engine", "state": "warn", "title": "oMLX isn't running",
                       "detail": "It is installed. Start it and Harbor can use it.",
                       "action": "start_engine"})
    elif hostplatform.intel_mac() and hardware_mod.translated():
        # The Intel build under Rosetta on an Apple silicon Mac: the Mac can run the engine,
        # this copy of Harbor can't. Say which download to get instead. The action is the
        # Intel one, so the setup views show the same Other options / remote-only fallback.
        checks.append({"id": "engine", "state": "todo", "title": "This is the Intel version of Harbor",
                       "detail": ("This Mac has Apple silicon. Download the Apple silicon version of Harbor "
                                  "to use the built-in engine on this Mac. This copy can still use a cloud "
                                  "model with your own key: OpenRouter or the Gemini API."),
                       "action": "unsupported_macos"})
    elif hostplatform.intel_mac():
        # An Intel Mac: the engine needs Apple silicon, whatever the macOS version.
        checks.append({"id": "engine", "state": "todo", "title": "This Mac can't run Harbor's built-in engine",
                       "detail": ("The built-in engine needs a Mac with Apple silicon. This build runs on "
                                  "a cloud model with your own key instead: OpenRouter or the Gemini API."),
                       "action": "unsupported_macos"})
    elif (host := host_macos_major()) is not None and host < OMLX_MIN_MACOS:
        # Neither the built-in engine nor a current oMLX can run here; sending the
        # user to download oMLX would only strand them.
        checks.append({"id": "engine", "state": "todo", "title": "This Mac can't run Harbor's built-in engine or oMLX",
                       "detail": (f"Both need a newer macOS than this Mac has (macOS {host}). You can instead connect "
                                  "Ollama, LM Studio or llama.cpp (Harbor tests that the model can call tools), "
                                  "or use Harbor's remote-only mode in Settings."),
                       "action": "unsupported_macos"})
    else:
        checks.append({"id": "engine", "state": "todo", "title": "Install oMLX",
                       "detail": "Install an oMLX build compatible with this Mac, then open it once.",
                       "action": "install_omlx", "url": OMLX.url})

    missing = [r for r in TEXT_ROLES
               if roles.get(r, {}).get("endpoint", "local") == "local"
               and roles.get(r, {}).get("model") not in installed]
    if ext_provider and (not chat_models or missing or (not built_in and not omlx.running and not installed)):
        checks.append({"id": "model", "state": "ok", "title": "External local model is set",
                       "detail": f"Harbor is using {ext_provider['model_id']} through your connected local app."})
    elif not built_in and not omlx.running and not installed:
        checks.append({"id": "model", "state": "todo", "title": "Choose a model",
                       "detail": "Harbor will list your models once oMLX is running."})
    elif not chat_models:
        preferred = catalog.by_id(rec["first_choice"])
        if not rec["fits"]:
            # Nothing Harbor can download would load here (or the memory can't be
            # read yet): say so, and point at another route, never a download.
            checks.append({"id": "model", "state": "todo", "title": "No model fits this Mac",
                           "detail": rec["warning"] or "No model Harbor can download fits this Mac.",
                           "action": "no_local_fit"})
        elif preferred is not None and preferred.repo is None and rec["get"] is None:
            checks.append({"id": "model", "state": "todo", "title": "Add a local model",
                           "detail": f"Add {preferred.label}'s model folder to the engine's model directory, then check again.",
                           "action": "add_local_model"})
        else:
            checks.append({"id": "model", "state": "todo", "title": "Download a model",
                           "detail": "No chat model is installed yet.", "action": "download_model"})
    elif missing:
        names = ", ".join(sorted({roles.get(r, {}).get("model") or "(none)" for r in missing}))
        checks.append({"id": "model", "state": "todo", "title": "Pick an installed model",
                       "detail": f"Harbor is set to use {names}, which isn't installed.",
                       "action": "apply_model"})
    else:
        checks.append({"id": "model", "state": "ok", "title": "Models are set",
                       "detail": "Every role points at an installed model."})

    embedder = catalog.EMBEDDING_MODEL
    checks.append({"id": "search", "state": "ok" if embedder.id in installed else "warn",
                   "title": "Semantic search model" if embedder.id in installed else "Optional embedding model",
                   "detail": "Installed." if embedder.id in installed
                             else "Optional. Without it, local search falls back to keyword matching."})

    ready = all(c["state"] == "ok" for c in checks if c["id"] in ("engine", "model"))
    from service.engine.mode import bundled_compatibility, engine_dashboard, host_macos_version
    bundled = bundled_compatibility()
    host_ver = host_macos_version() or None
    return {
        "ready": ready,
        # Harbor answers through a remote provider (HARBOR_REMOTE_ONLY, or Cloud
        # "Everything"), so a missing local model is not "not set up".
        "remote_only": remote_only(),
        "remote_model": remote_model(),
        "local_provider": ext_provider,
        "host_macos": host_ver,
        "engine_minimum_macos": bundled["minimum_macos"],
        "bundled_engine_supported": bool(bundled["available"]),
        "bundled_engine": bundled,
        "hardware": {"chip": hardware.chip, "ram_gb": hardware.ram_gb, "tier": hardware.tier},
        "omlx": {"installed": built_in or omlx.installed, "running": omlx.running, "bundled": built_in,
                 "model_dir": omlx.model_dir,
                 "min_macos": OMLX_MIN_MACOS, "url": OMLX.url,
                 # oMLX's own admin page has a Model Downloader for Hugging Face repos. The packaged
                 # built-in engine is headless (no dashboard): "" tells the app there is no page to open.
                 "admin_url": ((f"http://127.0.0.1:{engine.port}/admin" if engine_dashboard() else "")
                               if built_in else omlx.admin_url)},
        "models": {"source": models_source, "installed": entries,
                   "recommended": rec["first_choice"],
                   "recommended_label": _label(rec["first_choice"]), "use": rec["use"], "warning": rec["warning"],
                   "fits": rec["fits"],
                   "download": download_info(rec["get"], omlx.model_dir),
                   "embedding_download": None if embedder.id in installed
                                         else download_info(embedder.id, omlx.model_dir)},
        "roles": [{"role": r, "label": ROLE_LABELS[r], **roles.get(r, {})} for r in TEXT_ROLES],
        "engines": [
            {"id": engine.id, "label": engine.label, "port": engine.port, "runs_tools": True,
             "summary": engine.summary, "how_to_start": engine.how_to_start, "url": engine.url,
             "running": omlx.running, "models": len(chat_models)},
            *[{"id": e.profile.id, "label": e.profile.label, "port": e.port, "runs_tools": False,
               "summary": e.profile.summary, "how_to_start": e.profile.how_to_start,
               "url": e.profile.url, "running": True, "models": len(e.models),
               "model_ids": e.models} for e in externals],
            *[{"id": p.id, "label": p.label, "port": p.port, "runs_tools": False,
               "summary": p.summary, "how_to_start": p.how_to_start, "url": p.url,
               "running": False, "models": 0, "model_ids": []}
              for p in EXTERNAL_ENGINES
              if p.id not in {e.profile.id for e in externals}],
        ],
        "checks": checks,
        "disclosure": EXTERNAL_ENGINE_DISCLOSURE,
    }
