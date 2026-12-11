"""Harbor's local engine on Linux: llama-server, started, chosen and stopped by the service.

- layout:    where the engine, its models and its private sockets are
- memory:    how much memory there is, and how short of it the computer is
- devices:   what the engine can run on, and when a driver has changed
- choose:    which model, device and context suit this computer (pure rules)
- process:   one llama-server child on a Unix socket
- selftest:  does a device give right answers, and how fast is it
- downloads: pinned model files, resumable
- cuda:      the optional NVIDIA engine
- runtime:   owns the children and ties the rest together
- api:       the routes Settings and setup use

Nothing here runs on a Mac. `managed()` says whether this service owns the engine: the
launcher says so with HARBOR_ENGINE_OWNER=service. Without it the launcher owns one
engine on a loopback port, as service/hostplatform.py describes.
"""
from __future__ import annotations

import os

OWNER_ENV = "HARBOR_ENGINE_OWNER"


def managed() -> bool:
    from service import hostplatform
    return hostplatform.IS_LINUX and os.environ.get(OWNER_ENV) == "service"


def chat_models() -> tuple[str, ...]:
    """The chat models this Linux build can run, by id; empty elsewhere."""
    from service import hostplatform
    if not hostplatform.IS_LINUX:
        return ()
    if not managed():
        return (hostplatform.LINUX_GENERAL_MODEL,)
    from . import layout
    return tuple(model.id for model in layout.lock().models)
