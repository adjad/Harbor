"""The local HTTP API behind the notch's Settings › Apps section.

  GET  /platforms                      every platform: setup, status, store state, counts
  POST /platforms/{id}/connect         "the token is now in the Keychain: go read it"
  POST /platforms/{id}/tokens          Linux only (linux_router): Harbor's window saves tokens
                                       in the keyring, then connects
  POST /platforms/{id}/disconnect      disconnect & erase: messages, selection, Keychain items
  GET  /platforms/{id}/channels        discovered channels + selection + not-found ids (read only)
  POST /platforms/{id}/channels        {"selected": [ids], "revision": n}
  POST /platforms/{id}/channels/refresh  ask the platform for its chats again (native only)
  POST /platforms/{id}/sync            a native reader's push (WhatsApp from Swift)

IMPORTANT rules:
- Every write is the app's own JSON request, never a browser page's (as
  /settings/advanced): no Origin header, Content-Type application/json.
- No token ever travels here, except to POST .../tokens, which only Linux has: there is
  no app there to write the keyring, and the request comes over Harbor's own socket. It
  is read by hand, so no validation error can quote it, and no reply repeats it. Any
  other body that carries anything shaped like a credential is refused before it is read
  further, and no response carries one (only whether a Keychain item exists).
- Nothing about a message's text is returned; the API reports counts.
- Every GET is read only: it changes nothing, starts no request to a platform,
  and returns no message text (anything with an effect is a native-only POST).
"""
from __future__ import annotations

import asyncio
import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request

from service import hostplatform
from service.platforms import credentials, registry, selection, store
from service.platforms.base import Channel, Discovery, words

router = APIRouter()
# Linux only, served by the "chats" area (service/linux/features/chats.py), so a Mac never has it.
linux_router = APIRouter()

MAX_SYNC_RECORDS = 20_000
_TOKENS_REFUSED = ("Tokens are saved in your Keychain from Harbor's notch. They are never "
                   "sent to Harbor's service.")
_LINUX_TOKENS_REFUSED = "Add tokens in Harbor's Settings. Nothing was changed."
_NOT_HARBORS_WINDOW = "Only Harbor's own window can save tokens. Nothing was changed."
MAX_TOKENS_BODY = 32 * 1024


async def _native_only(request: Request) -> None:
    await _native_request(request, values=True)


async def _native_push(request: Request) -> None:
    # A pushed chat may itself quote a key someone pasted; only the field names
    # are checked here, and the store never holds a token of Harbor's own.
    await _native_request(request, values=False)


async def _native_request(request: Request, *, values: bool) -> None:
    if "origin" in request.headers:
        raise HTTPException(403, words("Change this from Harbor's notch."))
    media = (request.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
    if media != "application/json":
        raise HTTPException(415, "Content-Type must be application/json.")
    raw = await request.body()
    if raw:
        from service.safety.redaction import _CREDENTIAL_FIELD, scrub
        found = scrub(raw.decode("utf-8", "replace"))[1] if values else 0
        try:
            body = json.loads(raw)
        except ValueError:
            body = None
        keys = body.keys() if isinstance(body, dict) else ()
        if found or any(isinstance(k, str) and _CREDENTIAL_FIELD.fullmatch(k) for k in keys):
            raise HTTPException(400, _LINUX_TOKENS_REFUSED if hostplatform.IS_LINUX else _TOKENS_REFUSED)


def _adapter(platform: str):
    adapter = registry.get(platform)
    if adapter is None:
        raise HTTPException(404, "No such app.")
    return adapter


def platform_state(platform: str) -> dict[str, Any]:
    adapter = _adapter(platform)
    state = registry.status(platform)
    reason, kind = store.unavailable(platform)
    chosen = selection.selected(platform)
    return {
        **adapter.describe(),
        "status": state.to_dict(),
        # Whether each token is saved; never the token.
        "credentials": {account: credentials.has_token(account)
                        for account in credentials.accounts_for(platform)},
        "store": {"state": store.sync_state(platform) if state.connected else "not_connected",
                  "reason": reason, "reason_kind": kind,
                  "stale": store.stale(platform)["stale"], "count": store.count(platform)},
        "channels": {"discovered": len(selection.discovered(platform)), "selected": len(chosen),
                     "revision": selection.revision(platform)},
    }


@router.get("/platforms")
async def list_platforms() -> dict[str, Any]:
    # has_token runs /usr/bin/security; keep it off the event loop.
    states = await asyncio.to_thread(lambda: [platform_state(pid) for pid in registry.adapters()])
    return {"platforms": states}


@router.post("/platforms/{platform}/connect", dependencies=[Depends(_native_only)])
async def connect(platform: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
    adapter = _adapter(platform)
    mode = None
    if isinstance(body, dict) and "mode" in body and body["mode"] is not None:
        mode = str(body["mode"]).strip().lower()
        if mode not in ("read_only", "read_and_send"):
            raise HTTPException(400, "mode must be 'read_only' or 'read_and_send'.")
    registry.clear_reconnect_problem(platform)
    for account in credentials.accounts_for(platform):
        credentials.forget(account)
    try:
        if mode is not None and hasattr(adapter, "set_mode"):
            result = await adapter.connect(mode=mode)
        else:
            result = await adapter.connect()
    except Exception:  # noqa: BLE001 - never echo an adapter's error text (it may hold a token)
        result = None
    registry.sync_tool_availability()
    if result is not None and result.connected:
        await registry.start_listener(platform)
    ok = bool(result and result.connected and result.state != "error")
    out = {"ok": ok, **(await asyncio.to_thread(platform_state, platform))}
    if not ok and result is not None and result.detail:
        out["error"] = result.detail
    return out


@router.post("/platforms/{platform}/mode", dependencies=[Depends(_native_only)])
async def set_mode(platform: str, body: dict[str, Any]) -> dict[str, Any]:
    """Switch a platform's capability tier (e.g. WhatsApp off | read_only | read_and_send)."""
    adapter = _adapter(platform)
    setter = getattr(adapter, "set_mode", None)
    if not callable(setter):
        raise HTTPException(409, f"{adapter.label} doesn't support switching capability modes.")
    mode = str((body or {}).get("mode") or "").strip().lower()
    if mode not in ("off", "read_only", "read_and_send"):
        raise HTTPException(400, "mode must be 'off', 'read_only', or 'read_and_send'.")
    result = await setter(mode)
    registry.sync_tool_availability()
    if result.state == "error":
        return {"ok": False, "error": result.detail,
                **(await asyncio.to_thread(platform_state, platform))}
    if result.connected:
        await registry.start_listener(platform)
    return {"ok": True, **(await asyncio.to_thread(platform_state, platform))}


async def _tokens_body(request: Request, adapter) -> dict[str, str]:
    """{"tokens": {account: value}} for this app's own accounts, checked whole before any is
    saved. An error names the field, never what was typed."""
    raw = bytearray()
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > MAX_TOKENS_BODY:
            raise HTTPException(413, "That is too long to be a token.")
    try:
        body = json.loads(bytes(raw))
    except ValueError:
        body = None
    tokens = body.get("tokens") if isinstance(body, dict) and set(body) == {"tokens"} else None
    if not isinstance(tokens, dict) or not tokens:
        raise HTTPException(422, "Nothing to save.")
    fields = {f.account: f for f in adapter.setup.fields}
    checked: dict[str, str] = {}
    for account, value in tokens.items():
        field = fields.get(account)
        if field is None or account not in credentials.accounts_for(adapter.id):
            raise HTTPException(422, f"{adapter.label} doesn't use that token.")
        token = credentials.clean(value)
        if token is None:
            raise HTTPException(422, f"The {field.label.lower()} doesn't look right. Copy it again.")
        if field.prefix and not token.startswith(field.prefix):
            raise HTTPException(422, f"The {field.label.lower()} starts with {field.prefix}. Copy it again.")
        checked[account] = token
    return checked


def _from_harbors_window(request: Request) -> bool:
    """The kernel proves the connection was opened by Harbor's own window (the card), over
    its socket. Not being able to tell counts as no: the app key alone is not enough, since
    the optional 127.0.0.1 port lets any program holding it ask."""
    try:
        from service.harbor_reset import caller_is_shell
        return caller_is_shell(request) is True
    except Exception:  # noqa: BLE001 - unproven is refused
        return False


@linux_router.post("/platforms/{platform}/tokens")
async def save_tokens(platform: str, request: Request) -> dict[str, Any]:
    """Linux only: keep the typed tokens in the keyring, then connect. The same answer as
    /connect. Only Harbor's own window may ask: a token here decides whose account the
    person's messages go to. Several tokens are saved all or none. A token the app then
    refuses stays saved, as on a Mac."""
    if not hostplatform.IS_LINUX:
        raise HTTPException(404, "Not Found")
    if "origin" in request.headers or not _from_harbors_window(request):
        raise HTTPException(403, _NOT_HARBORS_WINDOW)
    media = (request.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
    if media != "application/json":
        raise HTTPException(415, "Content-Type must be application/json.")
    tokens = await _tokens_body(request, _adapter(platform))
    from service.linux import secrets

    try:
        await asyncio.to_thread(credentials.save_all, tokens)
    except (secrets.SecretsError, credentials.CannotReadSaved) as error:
        raise HTTPException(409, str(error)) from None
    return await connect(platform)


@router.post("/platforms/{platform}/disconnect", dependencies=[Depends(_native_only)])
async def disconnect(platform: str) -> dict[str, Any]:
    """Disconnect & erase: stop listening, forget the connection, erase every
    stored message and the selection, and delete the Keychain items."""
    adapter = _adapter(platform)
    registry.clear_reconnect_problem(platform)
    await registry.stop_listener(platform)
    try:
        await adapter.disconnect()
    except Exception:  # noqa: BLE001
        pass

    def erase() -> None:
        # The selection first: a sync that takes the store's lock after the
        # erase finds nothing picked and keeps nothing.
        selection.clear(platform)
        store.erase(platform)
        for account in credentials.accounts_for(platform):
            credentials.delete(account)
    await asyncio.to_thread(erase)
    registry.sync_tool_availability()
    return {"ok": True, **(await asyncio.to_thread(platform_state, platform))}


def _channels_payload(platform: str, *, current: bool = True) -> dict[str, Any]:
    chosen = selection.selected(platform)
    return {"ok": True, "current": current, "revision": selection.revision(platform),
            "channels": [c.to_dict() for c in selection.discovered(platform)],
            "selected": sorted(chosen),
            # Picked chats the last complete listing no longer showed: kept, shown
            # as not found, until the owner removes them (selection.set_discovered).
            "missing": sorted(selection.missing(platform))}


@router.get("/platforms/{platform}/channels")
async def list_channels(platform: str) -> dict[str, Any]:
    """What Harbor holds now. Read only: rediscovering is POST .../refresh."""
    _adapter(platform)
    return await asyncio.to_thread(_channels_payload, platform)


@router.post("/platforms/{platform}/channels/refresh", dependencies=[Depends(_native_only)])
async def refresh_channels(platform: str) -> dict[str, Any]:
    """Ask the platform for its chats again (the notch's "Refresh list"). A
    discovery that says it was partial (base.Discovery) removes nothing it did
    not list in full."""
    adapter = _adapter(platform)
    if registry.status(platform).connected and not adapter.capabilities.native_reader:
        try:
            found = Discovery.of(await adapter.list_channels())
        except Exception:  # noqa: BLE001 - a failed listing changes nothing
            found = None
        if found is not None:
            await asyncio.to_thread(selection.set_discovered, platform, found)
    return await asyncio.to_thread(_channels_payload, platform)


@router.post("/platforms/{platform}/channels", dependencies=[Depends(_native_only)])
async def set_channels(platform: str, body: dict[str, Any]) -> dict[str, Any]:
    adapter = _adapter(platform)
    chosen = body.get("selected")
    if not isinstance(chosen, list) or not all(isinstance(c, str) for c in chosen):
        raise HTTPException(400, "selected must be a list of channel ids.")
    revision = body.get("revision")
    if revision is not None and (not isinstance(revision, int) or isinstance(revision, bool)
                                 or revision < 0):
        raise HTTPException(400, "revision must be a whole number.")

    def apply() -> tuple[dict, list[str]]:
        before = selection.selected(platform)
        result = selection.set_selected(platform, chosen, revision_number=revision)
        return result, [c for c in result["selected"] if c not in before]
    result, added = await asyncio.to_thread(apply)
    if result["applied"] and added:
        _picked(adapter, platform, added)
    # A revision older than the one held is a late retry: ignored, and answered
    # with what is held now ("current": false) so the app adopts it.
    return await asyncio.to_thread(_channels_payload, platform, current=result["applied"])


def _picked(adapter, platform: str, added: list[str]) -> None:
    """Tell an adapter that reads for itself which chats were just picked, so
    it reads their history afresh (now, if it is listening). Told whether or
    not it is connected: a chat picked again had its messages erased when it
    was unpicked. Advisory: a failure there changes nothing about the
    selection."""
    if adapter.capabilities.native_reader:
        return
    try:
        adapter.on_selection_changed(added)
    except Exception:  # noqa: BLE001 - reading is the adapter's; the pick stands
        pass


@router.post("/platforms/{platform}/sync", dependencies=[Depends(_native_push)])
async def native_sync(platform: str, body: dict[str, Any]) -> dict[str, Any]:
    """A native reader's push (WhatsApp, from WhatsAppReader.swift), shaped like
    MessagesReader's: {"records": [ChatMessage dicts], "channels": [Channel
    dicts] (optional, what the store can see), "channels_complete": bool
    (optional; true only when the app read the whole chat list, so a chat
    missing from it is really gone; absent or false never removes anything),
    "diagnostics": {"available", "reason", "reason_kind"}}. Kept only while
    the platform is connected and only for selected channels."""
    adapter = _adapter(platform)
    if not adapter.capabilities.native_reader:
        raise HTTPException(409, f"{adapter.label} isn't read by the Harbor app.")
    records = body.get("records") or []
    channels = body.get("channels")
    diag = body.get("diagnostics") or {}
    if (not isinstance(records, list) or len(records) > MAX_SYNC_RECORDS
            or not isinstance(diag, dict)
            or (channels is not None and not isinstance(channels, list))):
        raise HTTPException(422, "Malformed sync.")
    if not registry.status(platform).connected:
        return {"ok": True, "connected": False, "stored": 0}

    def apply() -> int:
        if channels is not None:
            selection.set_discovered(platform, [Channel.from_dict(c) for c in channels
                                                if isinstance(c, dict)],
                                     complete=body.get("channels_complete") is True)
        if diag.get("available", True) is False:
            store.mark_unavailable(platform, str(diag.get("reason") or ""),
                                   str(diag.get("reason_kind") or ""))
            return 0
        return store.replace(platform, records)
    stored = await asyncio.to_thread(apply)
    _note_diagnostics(adapter, diag)
    return {"ok": True, "connected": True, "stored": stored}


MAX_DIAGNOSTIC_KEYS = 32
MAX_DIAGNOSTIC_TEXT = 300


def _note_diagnostics(adapter, diag: dict) -> None:
    """Hand the app's diagnostics to an adapter that asks for them
    (`note_diagnostics(diag)`, e.g. WhatsApp learning that Accessibility is off so
    it can refuse a send before anything leaves Harbor). Only flat, short values
    pass: string keys with a bool, number, short string or null. They are status
    the app reports about this Mac, never a credential or an instruction, and an
    adapter must use them for status only. A failure in the adapter changes
    nothing about the sync."""
    note = getattr(adapter, "note_diagnostics", None)
    if not callable(note):
        return
    clean: dict[str, Any] = {}
    for key, value in list(diag.items())[:MAX_DIAGNOSTIC_KEYS]:
        if not isinstance(key, str) or len(key) > 64:
            continue
        if value is None or isinstance(value, (bool, int, float)):
            clean[key] = value
        elif isinstance(value, str) and len(value) <= MAX_DIAGNOSTIC_TEXT:
            clean[key] = value
    try:
        note(clean)
    except Exception:  # noqa: BLE001 - diagnostics are advisory
        pass
