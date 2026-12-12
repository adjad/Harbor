"""Passwords and the sandbox on Linux: the routes the settings screens use.

Every route needs this launch's app key, like the rest of the service (local_http.py).
A body here can hold a key or a passphrase, so it is read by hand and never echoed: the
web framework's own validation error would quote the body back.
"""
from __future__ import annotations

import asyncio
import json
import re
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from service.linux import sandbox, secrets

AREA = "security"
TOOLS = {"run_shell": (), "use_skill": (), "create_tool": (), "harbor_skills": ()}
_BODY_LIMIT = 16 * 1024
_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,63}")
_BAD_REQUEST = "Harbor couldn't read that request."
_BAD_KEY = "That doesn't look like a key. Copy it again from the provider's page."

router = APIRouter(prefix="/linux/secrets")


def tools() -> dict[str, str]:
    """Everything that runs a program the model or somebody else chose."""
    return dict.fromkeys(TOOLS, sandbox.COMMANDS_OFF or sandbox.reason())


PROBE_S = 15.0                          # `harbor doctor` gives every area together a minute


def probe(limit: float = PROBE_S) -> None:
    """For `harbor doctor`'s own process, where nothing is known yet: try the sandbox now, as
    the service does at its start, and wait `limit` seconds at most. A check still running
    then is left to finish on its own, and the row says it is still checking."""
    from service import hostplatform
    if not hostplatform.IS_LINUX or sandbox.known()[0] != "checking":
        return
    import threading
    looking = threading.Thread(target=sandbox.check, name="harbor-doctor-sandbox", daemon=True)
    looking.start()
    looking.join(limit)


def doctor() -> list[tuple[str, str, str]]:
    state = secrets.quick_status()
    grade = {"ready": "ok", "locked": "limited"}.get(state["state"], "missing")
    return [("Passwords", grade, state["detail"]), _sandbox_row()]


def _sandbox_row() -> tuple[str, str, str]:
    state, form = sandbox.known()
    if form is None:
        said = sandbox.NOT_YET if state == "checking" else sandbox.NOT_HERE
        return ("Command sandbox", "limited" if state == "checking" else "missing", said)
    if sandbox.COMMANDS_OFF:            # the limits below are about commands and skills
        return ("Command sandbox", "limited", f"Document readers run in a sandbox. {sandbox.COMMANDS_OFF}")
    limits = []
    if not form.ports:
        limits.append("this system is too old to let commands and skills use the internet safely, so they can't")
    if form.name == "landlock":
        limits.append("commands can't make new files directly in your home folder, only in the folders inside it; "
                      "installing bubblewrap lifts that where the system allows it")
    if not form.scope:
        limits.append("a command's total memory isn't limited")
    if not limits:
        return ("Command sandbox", "ok", "Commands, skills and document readers run in a sandbox.")
    return ("Command sandbox", "limited", "Commands, skills and document readers run in a sandbox, but "
            + "; ".join(limits) + ".")


def start(app) -> None:
    """Prove the sandbox in the background; check() tells the tool list when it knows."""
    from service.linux import capabilities
    capabilities.background(asyncio.to_thread(sandbox.check), "sandbox check")


def routers() -> list:
    return [router]


async def _body(request: Request) -> dict[str, Any]:
    raw = b""
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > _BODY_LIMIT:
            raise HTTPException(status_code=413, detail=_BAD_REQUEST)
    try:
        data = json.loads(raw or b"{}")
    except (ValueError, RecursionError):
        raise HTTPException(status_code=400, detail=_BAD_REQUEST) from None
    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail=_BAD_REQUEST)
    return data


async def _run(work, *args, **kwargs):
    try:
        return await asyncio.to_thread(work, *args, **kwargs)
    except secrets.SecretsError as error:
        code = 423 if isinstance(error, secrets.SecretsLocked) else 409
        raise HTTPException(status_code=code, detail=str(error)) from None


def _text(body: dict[str, Any], field: str) -> str:
    value = body.get(field)
    if not isinstance(value, str) or not value:
        raise HTTPException(status_code=400, detail=_BAD_REQUEST)
    return value


@router.get("")
async def get_status() -> dict[str, str]:
    return await asyncio.to_thread(secrets.status)


@router.post("/unlock")
async def unlock(request: Request) -> dict[str, str]:
    passphrase = (await _body(request)).get("passphrase")
    if passphrase is not None and not isinstance(passphrase, str):
        raise HTTPException(status_code=400, detail=_BAD_REQUEST)
    return await _run(secrets.unlock, passphrase)


@router.post("/file")
async def create_file(request: Request) -> dict[str, str]:
    """`leave_keyring`: true says the person read the status route's `detail` (its `leaves`
    is "keyring") and agreed to lose sight of what the keyring holds."""
    body = await _body(request)
    return await _run(secrets.create_file, _text(body, "passphrase"),
                      leave_keyring=body.get("leave_keyring") is True)


def _key_place(body: dict[str, Any]) -> tuple[str, str, str]:
    """(service, account, label) of the one item a request may write or remove. Only a
    cloud provider's key, tied to its exact https address, and a Study key: never a name
    the caller makes up, so this route can't reach mail passwords or the vault's key."""
    kind = body.get("kind")
    if kind == "study":
        from service.study.connector import PROVIDERS, SERVICE
        provider = body.get("provider")
        if not isinstance(provider, str) or provider not in PROVIDERS:
            raise HTTPException(status_code=400, detail=_BAD_REQUEST)
        return SERVICE, provider, "Harbor: Study key"
    if kind != "cloud":
        raise HTTPException(status_code=400, detail=_BAD_REQUEST)
    from urllib.parse import urlsplit

    from service.config.provider_credentials import SERVICE, keychain_account
    name, base_url = _text(body, "name"), _text(body, "base_url").rstrip("/")
    try:
        base_url.encode("utf-8")          # JSON can carry half a character
        parts = urlsplit(base_url)
        sound = (parts.scheme == "https" and bool(parts.hostname) and not parts.username
                 and not parts.password and not parts.path and not parts.query and not parts.fragment)
    except ValueError:
        sound = False
    if not sound or not _NAME.fullmatch(name):
        raise HTTPException(status_code=400, detail=_BAD_REQUEST)
    return SERVICE, keychain_account(name, base_url), "Harbor: cloud model key"


def _forget(body: dict[str, Any], account: str) -> None:
    """The readers remember a key, or that there was none, for a while."""
    if body["kind"] == "study":
        from service.study import connector
        connector.forget_key(body["provider"])
    else:
        from service.config import provider_credentials
        provider_credentials.forget_failure(account)


@router.post("/key")
async def save_key(request: Request) -> dict[str, str]:
    body = await _body(request)
    service, account, label = _key_place(body)
    key = _text(body, "key").strip()
    # The readers accept only this, so anything else would save and then never work.
    if not key or len(key) > 4096 or any(ord(c) < 33 or ord(c) > 126 for c in key):
        raise HTTPException(status_code=400, detail=_BAD_KEY)
    # The person just pressed Save, so the keyring may ask to be unlocked.
    await _run(secrets.set, service, account, key, label, prompt=True)
    _forget(body, account)
    return await asyncio.to_thread(secrets.status, fresh=True)


@router.delete("/key", status_code=204)
async def remove_key(request: Request) -> None:
    body = await _body(request)
    service, account, _ = _key_place(body)
    await _run(secrets.delete, service, account, prompt=True)
    _forget(body, account)
