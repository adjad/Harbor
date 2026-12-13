"""Passwords and the sandbox on Linux: the routes the settings screens use.

Every route needs this launch's app key, like the rest of the service (local_http.py).
A body here can hold a key or a passphrase, so it is read by hand and never echoed: the
web framework's own validation error would quote the body back.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from service.linux import sandbox, secrets

AREA = "security"
TOOLS = {"run_shell": (), "use_skill": (), "create_tool": (), "harbor_skills": ()}
# Its card names folders. Until "~/Downloads" is turned into the person's own folder in lists
# too (service/linux/dirs.py), the card could name one folder and the tool get another.
NO_NEW_TOOLS = "Harbor can't make new tools on Linux yet."
_BODY_LIMIT = 16 * 1024
_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,63}")
_BAD_REQUEST = "Harbor couldn't read that request."
_BAD_KEY = "That doesn't look like a key. Copy it again from the provider's page."

_NOT_THE_CARD = "Only Harbor's own window can do that."
# Set for the service by a launcher that opens the vault before it and closes it after. Without
# one a request to turn the vault on would wait for ever, so none is offered.
VAULT_STEP = "HARBOR_VAULT_STEP"
_NO_VAULT_STEP = "This version of Harbor can't open an encrypted folder when it starts."

router = APIRouter(prefix="/linux/secrets")
vault_router = APIRouter(prefix="/linux/vault")


def tools() -> dict[str, str]:
    """Everything that runs a program the model or somebody else chose."""
    why = sandbox.reason()
    return {**dict.fromkeys(TOOLS, why), "create_tool": why or NO_NEW_TOOLS}


PROBE_S = 15.0                          # `harbor doctor` gives every area together a minute


def probe(limit: float = PROBE_S) -> None:
    """For `harbor doctor`'s own process, where nothing is known yet: try the sandbox now, as
    the service does at its start, for `limit` seconds at most. Nothing is planned for later
    and nobody is told; a trial still running then is killed and cleaned up, and the row
    says it is still checking."""
    from service import hostplatform
    if hostplatform.IS_LINUX and sandbox.known()[0] == "checking":
        sandbox.check(within=limit)


def doctor() -> list[tuple[str, str, str]]:
    state = secrets.quick_status()
    grade = {"ready": "ok", "locked": "limited"}.get(state["state"], "missing")
    if grade == "ok" and ("lost" in state or "old" in state):
        grade = "limited"
    return [("Passwords", grade, state["detail"]), _sandbox_row()]


def _sandbox_row() -> tuple[str, str, str]:
    state, form = sandbox.known()
    if form is None:
        said = sandbox.NOT_YET if state == "checking" else sandbox.NOT_HERE
        return ("Command sandbox", "limited" if state == "checking" else "missing", said)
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
    """Prove the sandbox in the background; check() tells the tool list when it knows. Skills'
    own tools left out while it was unproven are read again once it is."""
    from service.linux import capabilities
    loop = asyncio.get_running_loop()

    async def skills_again() -> None:
        from service import skills
        skills.publish(*await asyncio.to_thread(skills.scan))

    def proven() -> None:
        from service.skills import tools as skill_tools
        if skill_tools.held_back:
            loop.call_soon_threadsafe(lambda: capabilities.background(skills_again(), "skills after the sandbox"))
    if proven not in sandbox.on_ready:
        sandbox.on_ready[:] = [proven]
    capabilities.background(asyncio.to_thread(sandbox.forget_old_work), "old reader folders")
    capabilities.background(asyncio.to_thread(sandbox.check), "sandbox check")


def forget() -> list[str]:
    """Reset Harbor: what every area saved in the password store goes, not only this one's."""
    return secrets.erase_all()


def routers() -> list:
    return [router, vault_router]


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


def _from_the_card(request: Request) -> None:
    """Proven by the kernel, on a connection the card itself opened. Not being able to tell
    is a refusal."""
    try:
        from service.harbor_reset import caller_is_shell
        proven = caller_is_shell(request) is True
    except Exception:  # noqa: BLE001 - unproven is refused
        proven = False
    if not proven or "origin" in request.headers:
        raise HTTPException(status_code=403, detail=_NOT_THE_CARD)


@router.post("/passphrase")
async def change_passphrase(request: Request) -> dict[str, str]:
    """The encrypted file's passphrase, from `old` to `new`. The old one is needed even while
    the file is open, so a window left open can't lock the person out. Only the card may ask."""
    _from_the_card(request)
    body = await _body(request)
    return await _run(secrets.change_passphrase, _text(body, "old"), _text(body, "new"))


@router.delete("/keyring")
async def forget_keyring(request: Request) -> dict[str, str]:
    """With the encrypted file in use: remove from the keyring what the file holds too.
    `agreed`: true says the person was asked in Harbor's window and said yes. `kept` is a
    sentence when something stayed, or "". Only the card may ask."""
    _from_the_card(request)
    if (await _body(request)).get("agreed") is not True:
        raise HTTPException(status_code=400, detail=_BAD_REQUEST)
    kept = await _run(secrets.forget_keyring)
    return {**await asyncio.to_thread(secrets.status, fresh=True), "kept": kept}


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


# --- the encrypted folder ---------------------------------------------------------------

def _vault_status() -> dict[str, Any]:
    from service.linux import vault
    offered, detail = vault.availability()
    if offered and os.environ.get(VAULT_STEP) != "1":
        offered, detail = False, _NO_VAULT_STEP
    try:
        now = vault.Vault.standard().status()
    except (vault.VaultError, OSError) as error:
        now = {"state": "unreadable", "open": False, "problem": vault.plain_words(error), "pending": None,
               "can_turn_on": False, "can_turn_off": False}
    shown = ("state", "open", "problem", "pending", "can_turn_on", "can_turn_off")
    return {"available": offered, "detail": detail, **{name: now[name] for name in shown}}


def _ask_vault(on: bool) -> dict[str, Any]:
    from service.linux import vault
    now = _vault_status()
    if now["pending"] != ("off" if on else "on"):          # taking a request back is always fine
        if on and not now["available"]:
            raise HTTPException(status_code=409, detail=now["detail"])
        if not now["can_turn_on" if on else "can_turn_off"] and now["pending"] is None:
            raise HTTPException(status_code=409, detail=now["problem"] or "Harbor can't do that right now.")
    try:
        vault.Vault.standard().request(on=on)
    except (vault.VaultError, OSError) as error:
        raise HTTPException(status_code=409, detail=vault.plain_words(error)) from None
    return _vault_status()


def _recovery_key() -> str:
    from service.linux import vault
    try:
        here = vault.Vault.standard()
        if here.status()["state"] != "active":
            raise HTTPException(status_code=409, detail="Harbor's vault is off, so it has no recovery key.")
        return here.recovery_key()
    except (vault.VaultError, OSError) as error:
        raise HTTPException(status_code=409, detail=vault.plain_words(error)) from None


@vault_router.get("")
async def get_vault() -> dict[str, Any]:
    return await asyncio.to_thread(_vault_status)


@vault_router.post("")
async def ask_vault(request: Request) -> dict[str, Any]:
    _from_the_card(request)
    on = (await _body(request)).get("on")
    if type(on) is not bool:
        raise HTTPException(status_code=400, detail=_BAD_REQUEST)
    return await asyncio.to_thread(_ask_vault, on)


@vault_router.post("/recovery_key")
async def show_recovery_key(request: Request) -> JSONResponse:
    _from_the_card(request)
    key = await asyncio.to_thread(_recovery_key)
    return JSONResponse({"recovery_key": key}, headers={"Cache-Control": "no-store"})
