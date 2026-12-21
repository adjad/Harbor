"""Dependency-free inference failures shared by primary and mini transports."""
import sys

# What messages call the machine Harbor runs on.
THIS_COMPUTER = "computer" if sys.platform.startswith("linux") else "Mac"


class ModelLoadError(RuntimeError):
    """The configured model or its authenticated runtime is unavailable."""


class EngineGuardUnavailableError(ModelLoadError):
    reason = "engine_guard_unavailable"

    def __init__(self) -> None:
        super().__init__("The AI engine's memory guard could not be verified. Wait a moment, then try again.")


class ModelMemoryLimitError(ModelLoadError):
    """Managed model admission was refused, without retaining server data.

    The engine's memory guard refuses a load that would leave too little
    memory free, so other open apps can cause it (service/engine/manager.py:
    "balanced" refused Gemma on a 24 GB Mac with other apps open). A model
    that never fits is the case quitting apps cannot fix, hence both steps."""

    reason = "model_memory_limit"

    def __init__(self, message: str | None = None) -> None:
        from service.hostplatform import say
        super().__init__(message or say(
            "Harbor's model couldn't load in the memory this Mac has free right now. "
            "Quit some apps, then try again. If it keeps happening, choose a smaller "
            "model in Harbor's Settings → Models."
        ))


SETUP_NEEDED_MESSAGE = ("Harbor's model isn't downloaded yet. To finish setup, open Harbor's "
                        "Settings → Models and choose Setup guide…")


class ModelNotDownloadedError(ModelLoadError):
    """The engine does not have the model a role asks for (it was never
    downloaded, or the download is still running). `reason` doubles as the
    /agent error code, so the app can point the user at setup."""

    reason = "setup_needed"

    def __init__(self, progress: float | None = None) -> None:
        if progress is None:
            message = SETUP_NEEDED_MESSAGE
        else:
            message = (f"Harbor's model is still downloading ({int(progress)}% done). "
                       "Ask again when it finishes. To watch it, open Harbor's "
                       "Settings → Models and choose Setup guide…")
        super().__init__(message)
        self.progress = progress


class ModelUnavailableCooldownError(ModelLoadError):
    """The managed local engine recently answered 404 (model not yet registered
    or loaded) or refused connections, so chat calls are paused under bounded
    exponential backoff until the cooldown expires and `/v1/models` is checked."""

    reason = "model_cooldown"

    def __init__(self, message: str | None = None, *, retry_after: float = 0.0,
                 failures: int = 1, model: str = "", cause: str = "model_404") -> None:
        self.retry_after = max(0.0, float(retry_after))
        self.failures = max(1, int(failures))
        self.model = model
        self.cause = cause
        super().__init__(message or (
            "Harbor's local AI engine isn't ready for that model yet. "
            "Try again in a moment."
        ))


def is_engine_unavailable(exc: BaseException) -> bool:
    """True when `exc` means the inference engine or target model is unavailable
    (not loaded/registered yet, connection refused, or in startup cooldown) so
    background loops must stand down instead of retrying item-by-item."""
    if isinstance(exc, ModelLoadError):
        return True
    try:
        import httpx
    except ImportError:  # pragma: no cover
        return False
    if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)):
        return True
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code in (404, 502, 503)
    return False
