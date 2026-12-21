"""Cloud model and download helpers used by the setup routes.

Moved verbatim from service/main.py in 5C.2 (no behaviour change); main.py re-exports every name here.
"""
from __future__ import annotations

from service.hostplatform import say as _say
from typing import Any
from fastapi import HTTPException
from service.config.endpoints import EndpointConfigurationError, endpoint_from_config


async def _cloud_model_answers(probe, model_id: str, available: list[str]) -> bool:
    """Whether the provider serves model_id. Gemini's OpenAI-compatible list
    names models "models/<id>" and can leave some out (Gemma), so an unlisted
    id gets one tiny completion before it is called missing."""
    # OpenRouter's model list is public: being listed proves nothing about the key.
    # There, one tiny completion always runs, so a wrong key fails at Connect.
    listed_proves_key = getattr(getattr(probe, "provider", None), "name", None) != "openrouter"
    if listed_proves_key and (model_id in available or f"models/{model_id}" in available):
        return True
    import httpx
    try:
        response = await probe.chat(model_id, [{"role": "user", "content": "Reply with OK."}], max_tokens=16)
    except httpx.HTTPStatusError as error:
        # The same mapping as _remote_only_switch_probe: only the status, never the body.
        status = getattr(error.response, "status_code", None)
        if status in (401, 403):
            raise HTTPException(status_code=400, detail="The provider rejected that key.") from None
        from service.inference.omlx_client import NoPrivateProviderError
        if isinstance(error, NoPrivateProviderError):
            # OpenRouter's 404 under Harbor's no-retention request: say so, as every later
            # request to that model would (service/errors.py).
            from service.inference.remote_policy import OPENROUTER_NO_PRIVATE_PROVIDER
            raise HTTPException(status_code=400, detail=OPENROUTER_NO_PRIVATE_PROVIDER) from None
        if status in (400, 404):
            return False
        raise HTTPException(status_code=400,
                            detail="The provider could not be reached or rejected the credential.") from None
    except Exception:  # noqa: BLE001 — never echo a provider error
        raise HTTPException(status_code=400,
                            detail="The provider could not be reached or rejected the credential.") from None
    return bool((response or {}).get("choices"))


def _cloud_window_limit(roles) -> int:
    """The largest window Connect accepts: the remote profile's own limit (1M+) for
    "everything", 262144 for single cloud roles as before."""
    from service.config import CLOUD_EVERYTHING
    from service.inference.remote_policy import LIMITS
    if isinstance(roles, list) and CLOUD_EVERYTHING in roles:
        return LIMITS["context_window"][1]
    return 262144


CLOUD_KEY_UNREADABLE = ("Harbor couldn't read the key you saved. If macOS asked for your login password, "
                        "Connect again and choose Always Allow.")


# "Gemini handles everything" (Settings > Advanced): all of Harbor on the saved Gemini
# API connection, the remote-only profile plus remote_parity, exactly the Intel
# build's cloud-everything mode. Off by default; the local model stays installed and
# answers again as soon as it is turned off. Either way it takes effect when the
# backend restarts, which the app does at once (restart_required).
GEMINI_EVERYTHING_NO_KEY = ("Connect a Gemini API key first: Settings > Models > Cloud, "
                            "provider Gemini API.")


def _local_provider_endpoint(body: dict[str, Any]):
    base_url = body.get("base_url")
    api_prefix = body.get("api_prefix", "/v1")
    if not isinstance(base_url, str) or not isinstance(api_prefix, str):
        raise HTTPException(status_code=400, detail="Enter a loopback provider origin and API prefix.")
    endpoint_cfg = {
        "enabled": True, "provider": "openai-compatible",
        "base_url": base_url, "api_prefix": api_prefix,
        "credential_ref": "none", "readiness_timeout": 10,
    }
    try:
        return endpoint_cfg, endpoint_from_config("local_provider", endpoint_cfg)
    except EndpointConfigurationError as error:
        raise HTTPException(status_code=400, detail=str(error)) from None


# A passing or failing qualification is reused for a few minutes so "Test" then
# "Connect" in Settings does not repeat a multi-second probe. Keyed by the exact
# app, model and claimed window; never trusted across those.
_QUALIFICATION_TTL_SECONDS = 600.0


_qualification_published: dict[tuple, int] = {}


def _local_provider_probe_args(body: dict[str, Any]) -> tuple[str, int]:
    model_id = body.get("model_id")
    context_window = body.get("context_window")
    if (not isinstance(model_id, str) or not model_id.strip()
            or isinstance(context_window, bool) or not isinstance(context_window, int)
            or not 512 <= context_window <= 262144):
        raise HTTPException(status_code=400,
                            detail="Choose an exact model ID and a context window.")
    return model_id.strip(), context_window


def _without_failed_downloads(installed: list[str]) -> list[str]:
    """Built-in engine only: a pinned catalogue model whose engine folder failed Harbor's
    check (files missing, or not the files Harbor tested) is not installed as far as setup
    goes. Uses only hashes already made (the downloads check, startup's warm_checks);
    /setup/apply runs the full check. Runs in a worker thread (disk reads)."""
    from service.engine.downloads import check_failed
    kept = []
    for model_id in installed:
        try:
            if check_failed(model_id, cached_only=True):
                continue
        except Exception:  # noqa: BLE001 — an unreadable folder is the engine's to report
            pass
        kept.append(model_id)
    return kept


# Shown in Harbor's own Settings when the app itself could not be confirmed, and returned to any
# other program that tries: it says what to do in the first case and nothing useful in the second.
_APP_ONLY = ("Harbor couldn't confirm this came from the Harbor app, so nothing changed. "
             "Quit and reopen Harbor, then try again.")


_VOICE_TOO_SLOW = _say("That recording took longer than this Mac could hear in time. "
                   "Try a shorter one, or type your question.")

_VOICE_CLOUD_TOO_SLOW = ("The cloud model took too long to hear that recording. "
                         "Try again, or type your question.")
