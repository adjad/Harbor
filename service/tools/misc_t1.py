"""The remaining T1 odds and ends: alerts, definitions, calls, Harbor's own state.

Each of these replaces something the model would otherwise answer from memory or
by hand-building a URL — the failure mode the 2026-08-18 diagnosis measured when
weather went through `web_fetch` ("invented a city once, resolved 'Dublin' to
Ireland once, reported live conditions as a forecast once").

Severe-weather alerts (get_weather's include=["alerts"]) are deliberately US-only and say so. The National Weather
Service API is keyless and authoritative for the US; there is no free global
equivalent. Returning "no alerts" for a European address — when the truth is
"this service does not cover that address" — would be a fabricated all-clear,
which is the worst possible failure for a severe-weather tool.
"""
from __future__ import annotations

import re
from pathlib import Path

import httpx

from service.hostplatform import say
from service.tools.registry import register

_UA = "Harbor/1.0 (local macOS assistant; personal use)"
_TIMEOUT = 12


async def _json(url: str, *, params: dict | None = None,
                headers: dict | None = None) -> dict | list | str:
    try:
        async with httpx.AsyncClient(follow_redirects=True, timeout=_TIMEOUT) as c:
            r = await c.get(url, params=params,
                            headers={"User-Agent": _UA, **(headers or {})})
    except httpx.TimeoutException:
        return "(the service timed out — try again in a moment)"
    except httpx.HTTPError as e:
        return f"(could not reach the service: {e})"
    if r.status_code == 404:
        return "__404__"
    if r.status_code >= 400:
        return f"(service returned HTTP {r.status_code})"
    try:
        return r.json()
    except ValueError:
        return "(the service returned something unreadable)"


# --------------------------------------------------------------------------
# severe weather
# --------------------------------------------------------------------------
async def weather_alerts_at(lat: float, lon: float, name: str, country: str) -> str:
    """Active NWS alerts at coordinates get_weather already resolved and verified."""
    if country.strip().lower() not in {"united states of america", "united states", "usa", "us"}:
        return (f"(no alert source for {name}: severe-weather alerts come from the US "
                "National Weather Service, which only covers US locations.)")
    data = await _json("https://api.weather.gov/alerts/active",
                       params={"point": f"{lat:.4f},{lon:.4f}"},
                       headers={"Accept": "application/geo+json"})
    if isinstance(data, str):
        if data == "__404__":
            return f"(the NWS has no alert zone for {name} — it may be outside US coverage.)"
        return data
    features = data.get("features", []) if isinstance(data, dict) else []
    if not features:
        return "No active severe-weather alerts."

    lines = []
    for f in features[:6]:
        p = f.get("properties") or {}
        event = p.get("event", "Alert")
        severity = p.get("severity", "")
        headline = (p.get("headline") or "").strip()
        lines.append(f"  {event}" + (f" [{severity}]" if severity else "")
                     + (f" — {headline}" if headline else ""))
    more = f"\n  (+{len(features) - 6} more)" if len(features) > 6 else ""
    return "Active alerts:\n" + "\n".join(lines) + more


# --------------------------------------------------------------------------
# dictionary
# --------------------------------------------------------------------------
# --------------------------------------------------------------------------
# calling
# --------------------------------------------------------------------------
# --------------------------------------------------------------------------
# Harbor's own state
# --------------------------------------------------------------------------
def _where_inference_runs() -> str:
    """The models report's line on where answers come from. It reads the same
    cloud_detail() as Harbor's privacy and "who are you" answers, so the two can't
    disagree. A remote-only build never reaches here (harbor_status reports it
    first)."""
    from service.harbor_about import cloud_detail, until_restart
    detail = cloud_detail()
    cloud, host = detail["mode"], detail["host"]
    if cloud == "everything" and detail["pending"]:
        # Turned on but not yet active: remote_only_profile() is None until
        # Harbor restarts, so the local model above is still the one answering,
        # apart from any role still bound to the optional cloud model.
        return ("Cloud \"Everything\" is turned on and takes over when Harbor restarts. From then "
                f"on, what you ask, and the data a reply needs, is sent to {host}. "
                + until_restart(detail))
    if not detail["known"]:
        return say("I couldn't read the cloud settings, so I can't confirm that every answer comes "
                "from this Mac. Check the cloud model in **Settings**.")
    if cloud == "super":
        return say("The model above runs on this Mac. You've also turned on a cloud model: questions "
                f"it answers, and the data they need, are sent to {host}.")
    from service.harbor_about import nodes_phrase, own_nodes
    nodes = own_nodes()
    where = say("this Mac") + (" and " + nodes_phrase(nodes) if nodes else "")
    return f"Inference runs on {where}: no question or data is sent to a cloud model."


# Personal mail providers: an address anywhere else is a work or school one
# (for a Google account, a Google Workspace domain).
_PERSONAL_MAIL = frozenset({
    "gmail.com", "googlemail.com", "icloud.com", "me.com", "mac.com", "outlook.com", "hotmail.com",
    "live.com", "msn.com", "yahoo.com", "ymail.com", "aol.com", "proton.me", "protonmail.com", "pm.me",
    "gmx.com", "gmx.net", "mail.com", "zoho.com", "fastmail.com", "hey.com", "yandex.com",
    "hotmail.co.uk", "yahoo.co.uk", "outlook.co.uk", "att.net", "verizon.net", "sbcglobal.net",
    "cox.net", "comcast.net"})


def _is_work_address(email: str) -> bool:
    domain = email.rpartition("@")[2].strip().lower()
    return bool(domain) and domain not in _PERSONAL_MAIL


def _accounts_report() -> str:
    """The user's own addresses: each linked Google account by use, and the
    addresses Apple Mail sends from, each marked personal or work/school, so
    "what's my work email" is answered from what's configured (2026-10-29 Ask
    eval). Read from Harbor's saved settings and Mail's cached identity only:
    nothing is fetched."""
    from service import gmail_source, hostplatform
    place = "Settings" if hostplatform.IS_LINUX else "Settings ▸ Privacy"
    lines: list[str] = []
    try:
        accounts = gmail_source.connected_accounts()
    except Exception:  # noqa: BLE001 — a bad settings file must not fail status
        accounts = {}
    for email, item in sorted(accounts.items()):
        uses = ["Gmail"]
        try:
            if gmail_source.has_calendar(email, item):
                uses.append("Calendar")
        except Exception:  # noqa: BLE001
            pass
        if item.get("workspace"):
            if hostplatform.IS_LINUX:       # only what its sign-in asks for, and got
                granted = {scope.rpartition("/")[2] for scope in gmail_source.granted_scopes(email, item)}
                uses += [word for scope, word in (("drive.readonly", "Drive"), ("tasks", "Google Tasks"))
                         if scope in granted]
            else:
                uses.append("Drive, Docs and Sheets")
        kind = ("work or school (Google Workspace) account" if _is_work_address(email)
                else "personal Google account")
        note = f" (sign-in expired: reconnect it in {place})" if item.get("auth_expired") else ""
        lines.append(f"- {email}: {kind}; {', '.join(uses)}{note}")
    try:
        lines += [f"- {email}: linked, but Harbor can't use it right now. {why}"
                  for email, why in gmail_source.unread_accounts().items()]
    except Exception:  # noqa: BLE001
        pass
    out = (["Google accounts linked to Harbor:"] + lines) if lines else [
        f"No Google account is linked to Harbor ({place} links one)."]
    try:
        from service.tools.email_tools import get_identity_emails, native_email_accounts
        mail = sorted({row["name"] for row in native_email_accounts() if row.get("name")})
        own = [e for e in get_identity_emails() if e.lower() not in accounts]
    except Exception:  # noqa: BLE001
        mail, own = [], []
    if mail:
        out.append(say("Accounts in Apple Mail that Harbor reads: ") + ", ".join(mail) + ".")
    if hostplatform.IS_LINUX:           # the mailboxes Harbor reads over IMAP
        others = sorted(set(gmail_source.mail_accounts()) - set(accounts))
        if others:
            out.append("Other email accounts connected to Harbor: " + ", ".join(
                f"{e} ({'work or school' if _is_work_address(e) else 'personal'})" for e in others) + ".")
        own = sorted({*own, *others})
    elif own:
        out.append(say("Your addresses in Apple Mail: ") + ", ".join(
            f"{e} ({'work or school' if _is_work_address(e) else 'personal'})" for e in sorted(own)) + ".")
    addresses = sorted({*accounts, *own}, key=str.lower)
    work = [e for e in addresses if _is_work_address(e)]
    if work:
        out.append("Work or school addresses (not a personal mail provider): " + ", ".join(work) + ".")
    elif addresses:
        out.append("None of these addresses is on a work or school domain; all are personal providers.")
    return "\n".join(out)


# Headlines given from the release notes or the changelog, at most.
_WHATS_NEW_MAX = 20
_WHATS_NEW_PER_GROUP = 5
_NOTES_NAME = re.compile(r"(\d+\.\d+\.\d+)(?:-(dev|rc)(\d+))?\.md")


def _resources() -> Path:
    """Contents/Resources in the app, where this file is
    Resources/backend/service/tools/misc_t1.py; the repository root from source."""
    root = Path(__file__).resolve().parent.parent.parent
    return root.parent if root.name == "backend" else root


def _changelog_path() -> Path | None:
    """CHANGELOG.md: in the app, Contents/Resources/Documentation (build-support/
    pipeline.py copies it there); from source, the repository root."""
    service = Path(__file__).resolve().parent.parent
    for path in (service.parent.parent / "Documentation" / "CHANGELOG.md", service.parent / "CHANGELOG.md"):
        if path.is_file():
            return path
    return None


def _app_version(resources: Path) -> str:
    """The app's version: build-info.json in the app, toolchain.json from source."""
    import json
    for path in (resources / "build-info.json", resources / "build-support" / "toolchain.json"):
        try:
            version = json.loads(path.read_text()).get("version")
        except (OSError, ValueError, AttributeError):
            continue
        if isinstance(version, str) and version:
            return version
    return ""


def release_notes_path(resources: Path | None = None) -> tuple[Path, str] | None:
    """The newest release notes for this version and that build's name ("0.5.0-dev8"):
    Documentation/releases in the app (pipeline.py copies this version's notes),
    docs/releases from source. Final > rc > dev, higher number first."""
    resources = resources or _resources()
    version = _app_version(resources)
    if not version:
        return None
    best: tuple[tuple[int, int], Path, str] | None = None
    for folder in (resources / "Documentation" / "releases", resources / "docs" / "releases"):
        if not folder.is_dir():
            continue
        for path in folder.iterdir():
            m = _NOTES_NAME.fullmatch(path.name)
            if not m or m.group(1) != version:
                continue
            key = ({"dev": 0, "rc": 1}.get(m.group(2) or "", 2), int(m.group(3) or 0))
            if best is None or key > best[0]:
                best = (key, path, path.name[:-3])
        if best:
            return best[1], best[2]
    return None


def _headline(line: str) -> str:
    """A bullet's bold lead when it is a sentence of its own ("**Move to
    Applications.**"), else the bullet's first sentence ("**Open at login** moved to …")."""
    head = re.match(r"- \*\*(.+?)\*\*", line)
    if head and head.group(1).rstrip().endswith((".", "!", "?")):
        return head.group(1).strip().rstrip(".")
    text = line[2:].replace("**", "").replace("`", "")
    return re.split(r"(?<=[.!?])\s", text, maxsplit=1)[0].strip().rstrip(".")


def _headlines_out(intro: str, groups: list[tuple[str, list[str]]], source: str) -> str:
    total = sum(len(items) for _, items in groups)
    if not total:
        return f"Harbor's {source} lists no changes."
    out = [intro]
    left = _WHATS_NEW_MAX
    for name, items in groups:
        # A few from each group, so a long first group doesn't hide the fixes.
        take = items[:min(left, _WHATS_NEW_PER_GROUP)]
        if take:
            out.append(f"{name}:")
            out += [f"- {item}." for item in take]
            left -= len(take)
    shown = _WHATS_NEW_MAX - left
    if total > shown:
        out.append(f"(+{total - shown} more in the {source}.)")
    return "\n".join(out)


# The sections of a release page that are changes. Requirements, "Before you
# install" and "What was and was not tested" are not, and listed first they
# pushed the known issues out of the answer.
_CHANGE_SECTION = re.compile(r"what['’]?s\s+(?:new|in)\b|(?:bug\s+)?fix(?:es|ed)\b|known\s+issues\b"
                             r"|for\s+developers\b", re.I)


def release_notes_headlines(text: str, build: str) -> str:
    """The headlines of a docs/releases page, grouped under its own headings:
    "What's new" sub-sections, then Fixes and Known issues."""
    groups: list[tuple[str, list[str]]] = []
    section, keep = "", False
    for line in text.splitlines():
        if line.startswith("## "):
            section = line[3:].strip()
            keep = bool(_CHANGE_SECTION.match(section))
            if keep:
                # Empty for a "What's new" made of sub-sections; not shown.
                groups.append((section, []))
        elif line.startswith("### ") and keep:
            groups.append((line[4:].strip(), []))
        elif line.startswith("- ") and section and keep:
            groups[-1][1].append(_headline(line))
    intro = f"What's new in Harbor {build} (from its release notes; headlines only):"
    return _headlines_out(intro, groups, "release notes")


def changelog_headlines(text: str) -> str:
    """The newest changelog section's headlines, grouped as it groups them."""
    sections = re.split(r"(?m)^## ", text)[1:]
    if not sections:
        return "Harbor's changelog has no release sections to read."
    title, _, body = sections[0].partition("\n")
    title = title.strip()
    version = "the next release (not yet released)" if title.startswith("[Unreleased]") else title
    groups: list[tuple[str, list[str]]] = []
    for line in body.splitlines():
        if line.startswith("### "):
            groups.append((line[4:].strip(), []))
        elif line.startswith("- ") and groups:
            groups[-1][1].append(_headline(line))
    if not sum(len(items) for _, items in groups):
        return f"Harbor's changelog for {version} lists no changes."
    intro = f"What's new in Harbor, {version} (from its changelog; headlines only):"
    return _headlines_out(intro, groups, "changelog")


def whats_new() -> str:
    """What changed in this version, from the release notes the app bundles
    (the user-facing page for this build), else the changelog, so "what's new
    in Harbor" is answered from the release itself rather than made up
    (2026-10-29 Ask eval)."""
    found = release_notes_path()
    if found is not None:
        path, build = found
        try:
            return release_notes_headlines(path.read_text(errors="replace"), build)
        except OSError:
            pass
    path = _changelog_path()
    if path is None:
        return "This copy of Harbor has no release notes or changelog to read, so I can't say what changed."
    try:
        return changelog_headlines(path.read_text(errors="replace"))
    except OSError:
        return "I couldn't read Harbor's release notes or changelog, so I can't say what changed."


@register(
    "harbor_status",
    "Report Harbor's own state. topic='models' (default): which model is answering, "
    "what's loaded, and how much memory it's using — for 'what model are you "
    "running', 'why are you slow', 'are you using the cloud'. topic='sync': when "
    "mail, messages and notes last synced — for 'when did my email last sync'. "
    "topic='accounts': the user's own email addresses — each Google account linked "
    "to Harbor and what it's used for, and Apple Mail's addresses — each marked "
    "personal or work/school (Google Workspace) — for 'which Google account is "
    "connected', 'what's my work email', 'what's my workspace email'. "
    "topic='whats_new': what changed in this version of Harbor, from its own "
    "release notes — for 'what's new in Harbor', 'what changed in this update'.",
    {"type": "object", "properties": {
        "topic": {"type": "string", "enum": ["models", "sync", "accounts", "whats_new"],
                  "description": "What to report. Defaults to models."},
    }},
    category="harbor_admin",
    aliases=["what model are you running", "are you using the cloud",
             "why are you being slow today", "how much memory are you using",
             "which brain is answering me", "what version of you is this",
             "how fresh is your data right now", "when did you last sync everything",
             "how up to date is what you know", "which of my accounts is for work",
             "which google workspace account is connected", "what changed in this version of harbor"],
)
async def harbor_status(topic: str = "models") -> str:
    topic = (topic or "models").strip().lower().replace("-", "_").replace(" ", "_")
    from service import hostplatform
    if topic in ("sync", "accounts") and not hostplatform.personal_source():     # always one on a Mac
        return "Mail, messages, notes and accounts aren't available in the Linux build yet, so nothing syncs."
    if hostplatform.IS_LINUX and topic == "models":
        from service.config import role_to_model as _role
        from service.inference.remote_policy import remote_only_profile as _remote
        from service.tools.registry import searchable_tool_names as _offered
        if _remote() is None:       # a remote profile gets the remote report below
            return "\n".join([f"Answering with: {_role('agent')}",
                              "It runs on this computer through llama.cpp, on the CPU.",
                              f"Usable tools available: {len(_offered())}"])
    if topic == "sync":
        return _sync_report()
    if topic == "accounts":
        return _accounts_report()
    if topic in ("whats_new", "what's_new", "changelog"):
        return whats_new()
    if topic != "models":
        return f"(error: unknown topic {topic!r}. Use models, sync, accounts or whats_new.)"
    from service.config import models_config, role_to_model

    from service.inference.remote_policy import remote_only_profile
    profile = remote_only_profile()
    if profile is not None:
        # Remote inference must not claim on-Mac inference: every request
        # goes to the pinned remote endpoint, and there is no local engine.
        from urllib.parse import urlsplit
        lines = [f"Answering with: {profile.model_id}",
                 f"Inference runs on your remote server ({urlsplit(profile.base_url).hostname}), "
                 + say("not on this Mac: what you ask, and the data a reply needs, is sent there."),
                 "There is no local model or embedder in this build."]
        try:
            from service.inference.remote_policy import remote_tool_allowed
            from service.tools.registry import routable_tool_names
            usable = [n for n in routable_tool_names() if remote_tool_allowed(n)]
            lines.append(f"Usable tools available: {len(usable)}")
        except Exception:  # noqa: BLE001
            pass
        return "\n".join(lines)

    cfg = models_config()
    roles = cfg.get("roles", {}) or {}
    agent = role_to_model("agent")
    embed = roles.get("embedding", "—")

    lines = [f"Answering with: {agent}",
             f"Embedder (search + tool routing): {embed}",
             _where_inference_runs()]

    try:
        from service.inference.omlx_client import OMLXClient
        loaded = await OMLXClient().loaded_models()
        if loaded:
            lines.append(f"Loaded right now: {', '.join(sorted(loaded))}")
    except Exception as e:  # noqa: BLE001 — status must not fail because oMLX is down
        lines.append(f"(couldn't reach the inference server: {e})")

    try:
        from service.tools.registry import routable_tool_names
        lines.append(f"Usable tools available: {len(routable_tool_names())}")
    except Exception:  # noqa: BLE001
        pass
    return "\n".join(lines)


@register(
    "harbor_capabilities",
    "Report Harbor's actual capabilities from the live tool registry. Use for "
    "'what can you do', 'what tools can you use', 'can you send texts/create "
    "reminders/read browser history', and capability comparisons. This reports "
    "the complete registry, not merely the tools offered on the current turn. "
    "topic='identity' answers 'who are you', 'privacy' answers 'is my data "
    "private', 'howto' answers 'how do I use Harbor'.",
    {"type": "object", "properties": {
        "query": {"type": "string", "description": "optional capability question"},
        "topic": {"type": "string", "enum": ["overview", "identity", "privacy", "howto"],
                  "description": "what about Harbor to explain; defaults to capabilities"},
    }},
    category="harbor_admin",
    aliases=["what tools are available to you", "what can you do",
             "can you send texts and create reminders",
             "which assistant capabilities do you have"],
)
def harbor_capabilities(query: str = "", topic: str = "") -> str:
    """One answer set for questions about Harbor itself (service/harbor_about.py):
    a general "what can you do?" gets the short live-state welcome; who /
    privacy / how-to get their topics; a question about specific abilities
    ("can you send texts?") gets the Yes/No report, honest "No" rows included."""
    from service import harbor_about, hostplatform
    if hostplatform.IS_LINUX:
        from service.linux import wording
        # Every other answer here describes the Mac app. A question about one ability
        # ("can you send texts?") gets that ability's own sentence first.
        asked = (query or "").lower()
        # Whole words where a plain substring would hit "context", "text files",
        # "prevent", "notebook" or "history essay".
        areas = (("mail", "view_emails"),
                 (r"\btext(?:s|ing|ed)?\b(?!\s+(?:files?|documents?|editors?)\b)", "view_messages"),
                 ("message", "view_messages"), ("calendar", "get_upcoming"),
                 (r"\bevents?\b", "get_upcoming"), ("remind", "add_reminder"), ("timer", "set_timer"),
                 (r"\bnotes?\b", "search_notes"), ("contact", "lookup_contact"),
                 # Any "history" but a school subject ("history essay", "history class").
                 (r"\bhistory\b(?!\s+(?:essays?|tests?|class(?:es)?|homework|papers?|lessons?|exams?|"
                  r"quiz(?:zes)?|books?|teachers?|projects?|courses?|assignments?)\b)",
                  "search_browser_history"),
                 ("skill", "use_skill"))
        said = list(dict.fromkeys(wording.ability_answer(tool) for word, tool in areas
                                  if re.search(word, asked)))
        return "\n\n".join([*said, wording.about()])
    if topic in harbor_about.TOPICS:
        return harbor_about.answer(topic, query)
    if harbor_about.is_general_inventory(query):
        return harbor_about.overview()
    return _capability_report(query)


# Re-exported for tests/test_capability_welcome.py: the welcome's try-its.
from service.harbor_about import TRY_IT as _TRY_IT  # noqa: E402


def _capability_report(query: str) -> str:
    from service.tools.registry import routable_tool_names

    names = routable_tool_names()
    capabilities = [
        ("Send text messages", {"send_message"}, True),
        ("Draft text messages", {"draft_message"}, False),
        ("Send email", {"send_email"}, True),
        ("Reply in an existing email thread", {"reply_to_email"}, True),
        ("Schedule a new email or text for later", {"schedule_send"}, True),
        ("Create reminders", {"add_reminder"}, True),
        ("Move calendar events to a new time", {"update_event"}, True),
        ("Read calendar/reminders", {"get_upcoming"}, False),
        ("Read browser history", {"search_browser_history"}, False),
        ("Read Mail", {"view_emails", "summarize_emails"}, False),
        ("Read Messages", {"view_messages", "summarize_messages"}, False),
        ("Search Notes", {"search_notes"}, False),
        ("Read local files", {"read_file", "find_files"}, False),
        ("Organize local files into folders", {"organize_files"}, True),
        ("Change system settings", {"toggle_setting"}, True),
    ]
    rows = []
    for label, required, confirmed in capabilities:
        supported = required <= names
        suffix = " (confirmation required)" if supported and confirmed else ""
        rows.append(f"{'Yes' if supported else 'No'} — {label}{suffix}")
    rows += [
        "No — schedule a reply inside an existing email thread (only new standalone emails and texts can be scheduled)",
        "Yes — look at a picture you attach, or at the window in front (⌥⇧L) or a part of "
        "your screen you drag over, from the eye button; you see what Harbor captured first, "
        "nothing is sent until you press send, and it is read on this Mac",
        "No — watch your screen on its own, or see it without you choosing what to show",
        "No — access a bank balance unless a dedicated connected banking tool is installed",
    ]
    focused = _capability_rows_for_query(rows, query)
    if focused:
        return "Here's what Harbor can and can't do about that:\n" + "\n".join(focused)
    return "Here's what Harbor can and can't do:\n" + "\n".join(rows)


_CAPABILITY_SYNONYMS = {
    "text": "message", "texts": "message", "texting": "message", "sms": "message",
    "imessage": "message", "mail": "email", "emails": "email",
    "remind": "reminder", "reminders": "reminder",
    "event": "calendar", "events": "calendar", "meeting": "calendar",
    "history": "browser", "safari": "browser", "chrome": "browser",
    "folder": "file", "folders": "file", "files": "file", "organize": "organize",
    "organise": "organize", "settings": "system", "setting": "system",
    "screen": "screen", "picture": "picture", "bank": "bank",
}


def _capability_rows_for_query(rows: list[str], query: str) -> list[str]:
    """The rows a specific question is about, or [] to show the whole report."""
    words = {_CAPABILITY_SYNONYMS.get(w, w)
             for w in re.findall(r"[a-z]+", (query or "").lower()) if len(w) > 2}
    words -= {"can", "you", "the", "and", "what", "does", "harbor", "your", "are",
              "able", "ability", "tell", "about", "have", "for", "with", "can't", "cant"}
    if not words:
        return []
    return [row for row in rows
            if any(re.search(rf"\b{re.escape(w)}", row.lower()) for w in words)]


@register(
    "harbor_skills",
    "List installed skills — what they are and whether each is enabled. "
    "Use for 'what skills do I have', 'is X skill on'.",
    {"type": "object", "properties": {}},
    category="harbor_admin",
    aliases=["what skills do I have installed", "which of my skills are active",
             "list my installed skills"],
)
def harbor_skills() -> str:
    from service.skills import all_skills

    skills = all_skills()
    if not skills:
        return "No skills installed."
    lines = [f"  {s.name} — {'enabled' if s.enabled else 'DISABLED'}"
            + (f" (error: {s.error})" if s.error else "")
            + (f" (switched off: {s.trust_note})" if getattr(s, "trust_note", "") else "")
            for s in skills.values()]
    return f"{len(skills)} skill(s):\n" + "\n".join(lines)


@register(
    "harbor_mcp",
    "List connected MCP servers and how many tools each contributes. Use "
    "for 'what MCP servers are connected', 'is X server working'.",
    {"type": "object", "properties": {}},
    category="harbor_admin",
    aliases=["what mcp servers are connected", "is my mcp server working",
             "list connected mcp servers"],
)
def harbor_mcp() -> str:
    from service.mcp import manager

    if not manager.servers:
        return "No MCP servers configured."
    lines = []
    for name, srv in manager.servers.items():
        status = "connected" if srv.running else f"not running{f' ({srv.error})' if srv.error else ''}"
        lines.append(f"  {name} — {status}, {len(srv.tools)} tool(s)")
    return f"{len(manager.servers)} server(s):\n" + "\n".join(lines)


def _sync_report() -> str:
    import datetime

    from service.tools import email_tools, imessage_tools, notes_tools

    def _fmt(ts: float) -> str:
        if not ts:
            return "never"
        age = datetime.datetime.now() - datetime.datetime.fromtimestamp(ts)
        mins = int(age.total_seconds() // 60)
        if mins < 1:
            return "just now"
        if mins < 60:
            return f"{mins}m ago"
        return f"{mins // 60}h {mins % 60}m ago"

    # imessage_tools tracks no sync TIMESTAMP (only the raw cache content) —
    # reported as "cache present/empty" rather than guessed at as "never",
    # which would misreport a genuinely-synced cache with no tracked time as
    # unsynced.
    msgs_state = "cache present" if getattr(imessage_tools, "_lines", "") else "no data cached"
    lines = [
        f"  Mail (recent):    {_fmt(getattr(email_tools, '_headers_at', 0))}",
        f"  Mail (raw):       {_fmt(getattr(email_tools, '_raw_emails_at', 0))}",
        f"  Messages:         {msgs_state} (sync time not tracked)",
        f"  Notes:            {_fmt(getattr(notes_tools, '_notes_at', 0))}",
    ]
    return "Last synced:\n" + "\n".join(lines)
