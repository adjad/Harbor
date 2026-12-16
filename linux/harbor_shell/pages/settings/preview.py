"""Invented scenes for Settings (kit/preview.py)."""
from __future__ import annotations

from .fixtures.scenes import short, whole

HOURS = {"working": {"start_minute": 540, "end_minute": 1020, "days": [0, 1, 2, 3, 4]},
         "quiet": {"start_minute": 1320, "end_minute": 480}, "offer_moves": True, "is_set": True,
         "brief_times": None, "max_brief_times": 8}


def _general(ctx):
    ctx.api.reply("GET", "/voice/voices", {
        "voices": [{"id": "amy", "name": "Amy", "language": "en-GB", "installed": True}],
        "voice": "auto", "using": "amy", "rate": 1.0, "replies": "afterVoice"})


def general(ctx):
    _general(ctx)


def general_gnome(ctx):
    """GNOME with its extension offered, no voice, and one hotkey another app already has."""
    ctx.api.reply("GET", "/voice/voices", {"detail": "Not Found"}, 404)
    ctx.shell.gnome = {"offered": True, "installed": False, "enabled": False, "needs_logout": False}
    ctx.shell.keys[0].update(state="failed", detail="Another app uses them.")
    ctx.shell.keys[1].update(state="manual", detail="")


def _brief(ctx, act: bool = False):
    ctx.save_setting("harbor.quickSettings.section", "brief")
    ctx.api.reply("GET", "/assistant/summary_schedule", {"times": {"morning": 8, "evening": 20}})
    ctx.api.reply("GET", "/assistant/hours", HOURS)
    ctx.api.reply("GET", "/assistant/proactive/act", {
        "enabled": act, "new_short": [], "note": "", "does_short": [
            "Also adds them from texts, group chats and verified emails", "Holds time on your Day for work due soon"]})
    ctx.api.reply("GET", "/profile", {"profile": {"tone": "gentle", "detail": "thorough"}})
    ctx.api.reply("GET", "/linux/capabilities", {"tools": {}, "checks": []})


def brief(ctx):
    _brief(ctx)


def brief_act(ctx):
    _brief(ctx)
    return lambda page: page.model.act(("brief_act",), True)


def advanced(ctx):
    ctx.save_setting("harbor.quickSettings.section", "advanced")
    ctx.api.reply("GET", "/settings/advanced", {"sampling": {"temperature": 0.7, "top_p": None, "top_k": None}})
    ctx.api.reply("GET", "/skills", {"skills": [{"name": "humanizer", "enabled": True}]})
    ctx.api.reply("GET", "/assistant/mail/drafted-line", {"enabled": False})
    ctx.api.reply("GET", "/memory_saver", {"applies": False})
    return lambda page: page.model.act(("more", "advanced_words"), True)


GPU = {"key": "vulkan:0", "label": "Example GPU", "kind": "gpu", "memory_gb": 8.0, "state": "ok", "detail": "",
       "tokens_per_second": 24.1}
CPU = {**GPU, "key": "cpu", "label": "Processor", "kind": "cpu", "memory_gb": None, "tokens_per_second": 6.0}
NO_CLOUD = {"enabled": False, "provider": "openai-compatible", "base_url": "", "api_prefix": "", "model_id": "",
            "context_window": 16384, "credential_name": "", "roles": [], "super_model_enabled": False,
            "everything": False, "restart_required": False, "super_model_router": "unavailable"}
CLOUD = {**NO_CLOUD, "enabled": True, "provider": "openrouter", "base_url": "https://openrouter.ai",
         "api_prefix": "/api/v1", "model_id": "example/large-1", "credential_name": "cloud-1", "roles": ["reasoning"]}
KEYRING = {"backend": "keyring", "state": "ready", "detail": ""}


def _model(name, label, size, **more):
    return {"id": name, "label": label, "size_gb": size, "installed": False, "in_use": False, "fits": True,
            "recommended": False, "reads_pictures": True, **more}


def _models(ctx, cloud, secrets=KEYRING, **engine):
    ctx.save_setting("harbor.quickSettings.section", "models")
    ctx.api.reply("GET", "/engine/linux", {
        "local": True, "no_local_reason": "", "recommended": {"model": "m1", "why": ""},
        "choice": {"model": "auto", "device": "auto"}, "devices": [GPU, CPU], "no_device_reason": "",
        "device": {"state": "ok", "name": "Example GPU", "kind": "gpu", "tokens_per_second": 24.1, "detail": "",
                   "recommend": "local", "why": ""},
        "downloads": [], "loaded": True, "memory_gb": 16.0, "search_model": {"installed": True, "size_gb": 0.6},
        "models": [_model("m1", "Example model", 5.5, installed=True, in_use=True, recommended=True),
                   _model("m2", "Small example model", 2.5)], **engine})
    ctx.api.reply("GET", "/inference/local-provider", {"enabled": False, "model_id": "", "roles": []})
    ctx.api.reply("GET", "/inference/cloud", cloud)
    ctx.api.reply("GET", "/linux/secrets", secrets)


def models(ctx):
    _models(ctx, CLOUD)
    return lambda page: page.model.act(("more", "model_more"), True)


def models_everything(ctx):
    """The question before a cloud model does everything: all of it must be readable."""
    models(ctx)
    return lambda page: page.model.act(("cloud_kind", "everything"), True)


def models_new(ctx):
    """The first download, and no cloud provider yet."""
    _models(ctx, NO_CLOUD, models=[_model("m1", "Example model", 5.5, recommended=True),
                                   _model("m2", "Small example model", 2.5)],
            downloads=[{"id": "m1", "label": "Example model", "state": "downloading", "done_bytes": 2.1e9,
                        "total_bytes": 5.5e9, "error": ""}])


def models_none(ctx, secrets=KEYRING):
    _models(ctx, NO_CLOUD, secrets, local=False, recommended=None, models=[], no_local_reason=(
        "This computer doesn't have enough memory to run a model well. Connect a cloud provider instead."))


def _kind(name, title, detail, accounts=(), connect="form", fields=()):
    return {"id": name, "title": title, "detail": detail, "connect": connect, "many": True, "action": "Connect",
            "help_url": "", "fields": list(fields), "accounts": list(accounts)}


def _account(label, state="ok", detail="", options=()):
    return {"id": label, "label": label, "state": state, "detail": detail, "options": list(options)}


def _field(name, label, kind="text", **more):
    return {"id": name, "label": label, "kind": kind, "placeholder": "", "help": "", "optional": False,
            "advanced": False, "default": "", "choices": [], **more}


VAULT = {"available": True, "detail": "", "state": "off", "open": False, "problem": None, "can_turn_on": True,
         "can_turn_off": False, "pending": None}
VAULT_ON = {**VAULT, "state": "active", "open": True, "can_turn_on": False, "can_turn_off": True}


def _privacy(ctx, kinds, secrets=KEYRING, vault=VAULT, full=""):
    ctx.save_setting("harbor.quickSettings.section", "privacy")
    ctx.api.reply("GET", "/setup/accounts", {"kinds": kinds})
    ctx.api.reply("GET", "/linux/secrets", secrets)
    mail = [a["label"] for k in kinds if k["id"] in ("imap", "google") for a in k["accounts"]]
    ctx.api.reply("GET", "/providers/mail/aliases", {"accounts": [
        {"account": label, "aliases": ["help@example.test"] if i == 0 else [], "can_send": True}
        for i, label in enumerate(mail)], "most": 20})
    ctx.api.reply("GET", "/linux/calendar/target", {"value": "a", "choices": [
        {"value": "a", "label": "Home", "detail": "sam@example.test"}, {"value": "b", "label": "Work", "detail": ""}]})
    ctx.api.reply("GET", "/linux/calendar/day", {"value": "", "choices": [
        {"value": "", "label": "Nowhere", "detail": ""}, {"value": "a", "label": "Home", "detail": ""}]})
    ctx.api.reply("GET", "/platforms", {"platforms": []})
    ctx.api.reply("GET", "/mode", {"read_only": False, "full_access": False, "full_access_unavailable": full})
    ctx.api.reply("GET", "/linux/vault", vault)
    ctx.api.reply("GET", "/permissions", {"grants": {"add_event": {"allow": [{"scope": "*"}], "deny": []}}})
    ctx.api.reply("GET", "/behavior/settings", {"enabled": True})
    ctx.api.reply("GET", "/use_log", {"enabled": True})
    ctx.api.reply("GET", "/assistant/mail_memory", {"mode": "live", "facts": {"enabled": True}})
    ctx.api.reply("GET", "/assistant/attachments/background", {"enabled": True})
    ctx.api.reply("GET", "/browser-history", {"enabled": False})


def privacy(ctx):
    _privacy(ctx, [_kind("imap", "Email", "Any address with an app password.", [_account("sam@example.test")])])


def vault_key(ctx):
    _privacy(ctx, [], vault=VAULT_ON, full="Full access needs a sandbox, which this computer doesn't have.")
    ctx.api.reply("POST", "/linux/vault/recovery_key", {"recovery_key": "-".join(["0a1b2c3d"] * 8)})
    return lambda page: page.model.act(("vault_key",))


def vault_waiting(ctx):
    _privacy(ctx, [], vault={**VAULT, "pending": "on"})


FILE = {"backend": "file", "state": "ready", "detail": "Passwords are kept in an encrypted file, opened with your passphrase."}


def passphrase(ctx):
    """Harbor's own password file, with the boxes for a new passphrase open."""
    _privacy(ctx, [], secrets=FILE)
    return lambda page: page.model.act(("secrets_change_open",))


def accounts(ctx):
    """One account fine, one behind a locked keyring, one to sign in to again, and a form being filled in."""
    calendar = {"id": "calendar", "label": "Calendar", "kind": "switch", "value": True, "choices": [], "detail": ""}
    _privacy(ctx, [
        _kind("google", "Google", "Mail and calendar.", [_account("sam@example.test", options=[calendar])], "browser"),
        _kind("imap", "Email", "Any address with an app password.", [
            _account("robin@example.test", "locked", "Unlock your keyring to read this account.")],
            fields=[_field("address", "Email", "email"), _field("password", "App password", "password"),
                    _field("host", "Incoming server", "host", optional=True, advanced=True)]),
        _kind("caldav", "Calendar", "Any calendar that shares over the web.", [
            _account("sam@calendar.example.test", "reconnect", "The password changed.")])],
        {"backend": "keyring", "state": "locked", "detail": "Your keyring is locked."})
    return lambda page: page.model.act(("account_connect", "imap"))


def accounts_paste(ctx):
    """A Google sign-in waiting in the browser, with the box for pasting its address open."""
    google = _kind("google", "Google", "Mail and calendar.", connect="browser")
    _privacy(ctx, [google])
    ctx.api.reply("POST", "/setup/accounts/google", {"kinds": [google], "result": {
        "state": "open", "detail": "Sign in to Google in your browser.", "open_url": "https://accounts.example.test/go",
        "code": "", "qr": "", "expires_in": None}})

    def after(page):
        page.model.act(("account_connect", "google"))
        page.model.act(("more", "account_paste_open"), True)
    return after


def accounts_pair(ctx):
    kinds = [_kind("harbor_phone", "Harbor on your phone", "Ask from your phone.", connect="pair")]
    _privacy(ctx, kinds)
    rows = "\n".join("".join(str(int((x * y + x + y) % 3 == 0)) for x in range(25)) for y in range(25))
    ctx.api.reply("POST", "/setup/accounts/harbor_phone", {"kinds": kinds, "result": {
        "state": "pair", "detail": "Scan this with your phone.", "open_url": "", "code": "", "qr": rows,
        "expires_in": 120}})
    return lambda page: page.model.act(("account_connect", "harbor_phone"))


GONE = {"backend": "none", "state": "setup", "leaves": "keyring", "detail": (
    "Harbor kept passwords in a keyring on this computer, and that keyring isn't there now. If you set a passphrase "
    "instead, Harbor no longer sees those passwords, and you will have to sign in and enter your keys again.")}


def keyring_gone(ctx):
    models_none(ctx, GONE)


def keyring_leave(ctx):
    keyring_gone(ctx)
    return lambda page: page.model.act(("cloud_leave_keyring",))


SCENES = {**whole({"models-everything": models_everything, "vault-key": vault_key, "vault-waiting": vault_waiting,
                   "passphrase": passphrase,
                   "keyring-gone": keyring_gone, "keyring-leave": keyring_leave,
                   "general": general, "general-gnome": general_gnome, "brief": brief, "brief-act": brief_act,
                   "advanced": advanced, "models": models, "models-new": models_new, "models-none": models_none,
                   "privacy": privacy, "accounts": accounts, "accounts-pair": accounts_pair,
                   "accounts-paste": accounts_paste}), "brief-short": short(brief)}
