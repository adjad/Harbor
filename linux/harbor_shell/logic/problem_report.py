"""Report a problem with the Day's plan: a small file the person reads, saves and passes on themselves.

Nothing is uploaded and nothing is sent: the report is drawn on the page exactly as Save writes it, saved
where the person picks, private to them from its first byte. Sharing it is theirs to do, by attaching it to
an issue. The same report as the Mac's (app/Sources/HarborApp/DiagnosticReport.swift):
- how the plan was made, from the Day (TodayModel.diagnostic_snapshot) and the service's journal for that
  plan (`journal`), rebuilt from an allowlist of labels and counts, never words from the person's data;
- planner details only when the person turned on capturing them and then ticks them in, scrubbed of
  credential shapes first (`scrub`, best effort; the preview stays the authority);
- what the person typed about what they expected.
"""
from __future__ import annotations

import json
import math
import os
import platform
import re
import stat
import unicodedata
from pathlib import Path
from typing import Any, Callable, Mapping

from .reset_guard import replace_privately

ISSUES = "https://github.com/adjad/Harbor/issues/new"
MAX_BYTES = 2 * 1024 * 1024
TOO_LARGE = "Report is too large to save. Turn off planner details or shorten your note."
REDACTED = "[REDACTED]"

# The service's journal vocabulary (service/diagnostics.py): anything else in a journal is dropped.
LABELS = frozenset({"agent", "today", "daily_brief", "source_sync", "native", "started", "completed", "failed",
                    "cancelled", "routed", "tool_call", "tool_result", "confirm", "approved", "denied", "error",
                    "done", "sources", "plan", "requested", "result", "waiting", "unavailable", "unknown",
                    "model_step", "confirm_timeout"})
COUNTS = ("tasks", "blocks", "unscheduled", "warnings", "revision", "calendar_ready", "reminders_ready", "ok",
          "events_dropped", "elapsed_ms", "model_ms", "ttft_ms", "output_chars", "tools_offered", "prefix_reset",
          "empty", "waited_ms")
CHOICES = {
    "error_kind": {"TimeoutError", "ConnectionError", "PermissionError", "ValueError", "RuntimeError", "OSError",
                   "KeyError", "HTTPError", "CancelledError"},
    "source": {"calendar", "reminders", "email", "messages", "notes", "browser_history"},
    "source_state": {"ready", "syncing", "unavailable", "disabled"},
    "native_operation": {"create_calendar_event", "delete_calendar_event", "move_calendar_event",
                         "cancel_calendar_event", "create_reminder", "update_reminder", "complete_reminder",
                         "delete_reminder"},
    "native_outcome": {"succeeded", "failed", "unknown"},
    "component": {"agent", "today", "daily_brief", "source_sync", "native"},
    "route_role": {"fast", "agent", "general", "coding", "reasoning"},
    "route_source": {"rules", "fallback", "default", "semantic", "model"},
    "surface": {"notch", "chat", "linux", "phone", "unknown", "none"},
}
TRACE = re.compile(r"[a-f0-9]{32}")


class ReportError(Exception):
    """One sentence for the person."""


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def journal(trace_id: Any, directory: Path, uid: int | None = None) -> dict[str, Any] | None:
    """The service's journal for `trace_id` in `directory` (its data folder's diagnostics), rebuilt from the
    allowlist. None unless the folder and the file are this person's own, private, real and small."""
    if not isinstance(trace_id, str) or not TRACE.fullmatch(trace_id):
        return None
    uid = os.getuid() if uid is None else uid
    try:
        folder = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        return None
    try:
        info = os.fstat(folder)
        if info.st_uid != uid or info.st_mode & 0o077:
            return None
        try:
            fd = os.open(trace_id + ".json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
        except OSError:
            return None
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != uid or info.st_mode & 0o077 \
                    or not 0 < info.st_size <= MAX_BYTES:
                return None
            data = b""
            while len(data) < info.st_size:
                part = os.read(fd, info.st_size - len(data))
                if not part:
                    return None
                data += part
        finally:
            os.close(fd)
    except OSError:
        return None
    finally:
        os.close(folder)
    try:
        found = json.loads(data)
    except ValueError:
        return None
    if not isinstance(found, dict) or found.get("trace_id") != trace_id or found.get("schema_version") != 1 \
            or isinstance(found.get("schema_version"), bool):
        return None
    result: dict[str, Any] = {"schema_version": 1, "trace_id": trace_id}
    for key in ("kind", "status"):
        if found.get(key) in LABELS:
            result[key] = found[key]
    if found.get("client_terminal_event") in ("done", "error"):
        result["client_terminal_event"] = found["client_terminal_event"]
    for key in ("started_at", "events_dropped"):
        if _number(found.get(key)):
            result[key] = found[key]
    events = found.get("events") if isinstance(found.get("events"), list) else []
    rows = []
    for event in events[-128:]:
        if not isinstance(event, dict) or event.get("stage") not in LABELS:
            continue
        row: dict[str, Any] = {"stage": event["stage"]}
        row.update({k: event[k] for k in COUNTS if _number(event.get(k))})
        row.update({k: event[k] for k, allowed in CHOICES.items() if isinstance(event.get(k), str)
                    and event[k] in allowed})
        if isinstance(event.get("tool_name"), str) and re.fullmatch(r"[a-z][a-z0-9_]{0,63}", event["tool_name"]):
            row["tool_name"] = event["tool_name"]
        rows.append(row)
    result["events"] = rows
    build = found.get("backend_build")
    if isinstance(build, dict):
        result["backend_build"] = {
            k: v for k, v in build.items() if k in ("source_fingerprint", "commit", "python_version")
            and isinstance(v, str) and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+" if k == "python_version"
                                                    else r"[a-f0-9]{40,64}", v)}
    return result


# ---- scrubbing: defense in depth for details the person chose to include

SENSITIVE = ("password", "passwd", "passphrase", "passcode", "secret", "token", "authorization", "authorisation",
             "apikey", "credential", "cookie", "privatekey", "accesskey", "signingkey", "encryptionkey", "masterkey",
             "licensekey", "sessionid", "sessionkey", "bearer", "oauth")
COUNTERS = frozenset({"tokens", "maxtokens", "inputtokens", "outputtokens", "prompttokens", "completiontokens",
                      "totaltokens", "cachedtokens", "cachereadinputtokens", "cachecreationinputtokens",
                      "clientfirsttokenseconds"})


def _normalized(text: str) -> str:
    """Without invisible format characters and controls (but newlines and tabs), compatibility-folded."""
    kept = "".join(c for c in text if unicodedata.category(c) != "Cf"
                   and (unicodedata.category(c) != "Cc" or c in "\n\r\t"))
    return unicodedata.normalize("NFKC", kept)


def is_sensitive(key: str, value: Any) -> bool:
    """api_key, x-api-key, openrouterApiKey, client_secret, access_token...; a token counter is a number."""
    compact = "".join(c for c in _normalized(key).lower() if c.isalnum())
    terms = [t for t in SENSITIVE if t in compact]
    if terms:
        return not (terms == ["token"] and isinstance(value, (int, float)) and compact in COUNTERS)
    return not isinstance(value, (int, float)) and (compact == "auth" or (compact.startswith("auth")
                                                                         and not compact.startswith("author")))


def _loose(word: str) -> str:
    return r"[\s_.\-]*".join(re.escape(c) for c in word)


def _rules() -> list[tuple[re.Pattern[str], str]]:
    gap, tail = r"[\s_.\-]*", r"(?:[_\-.][A-Za-z0-9]{1,20}){0,3}"
    after = r"(?:(?:Bearer|Basic|Token|Digest|Bot)\s+)?[^\s,;&\"'<>)\]}]+"
    quoted = r"(?:\"(?:\\.|[^\"\\\n])*\"|'[^'\n]*')"
    compound = "(?:" + "|".join(_loose(p) for p in ("access", "secret", "private", "signing", "encryption",
                                                     "master", "license", "session", "ssh")) + ")" + gap + _loose("key")
    secret_words = [_loose(w) for w in ("password", "passwd", "passphrase", "passcode", "secret")]
    names = [*secret_words, _loose("token"), "credentials?", "cookie", _loose("authorization"),
             _loose("authorisation"), _loose("api") + gap + _loose("key"), compound,
             _loose("session") + gap + _loose("id")]
    assigned = r"(" + "(?:" + "|".join(names) + ")" + tail + r"[\"']?\s*(?:[:=]>?)\s*)"
    spoken = r"(\b(?:" + "|".join(secret_words) + r")\s+(?:is|are|was)\s+:?\s*)"
    mark = REDACTED
    rules = [
        (r"-----BEGIN [A-Z0-9 ]*KEY[A-Z0-9 ]*-----[\s\S]*?(?:-----END [A-Z0-9 ]*-----|\Z)", mark),
        (r"(?i)(\b[a-z][a-z0-9+.\-]{1,24}://)[^/\s:@]+:[^@\s/]+@", r"\1" + mark + "@"),
        (r"(?i)\b((?:set-)?cookie\s*:\s*)[^\r\n]+", r"\1" + mark),
        (r"(?i)" + assigned + quoted, r'\1"' + mark + '"'),
        (r"(?i)" + assigned + r"(?!\"|')(?!\[REDACTED\])" + after, r"\1" + mark),
        (r"(?i)" + spoken + r"(?:" + quoted + r"|(?!\[REDACTED\])[^\s,;]+)", r"\1" + mark),
        (r"(?i)\bBearer\s+[A-Za-z0-9._~+/%\-]{6,}=*", "Bearer " + mark),
        (r"(?i)\bBasic\s+(?=[A-Za-z0-9+/]*[0-9+/=])[A-Za-z0-9+/]{16,}={0,2}", "Basic " + mark),
        (r"\beyJ[A-Za-z0-9_\-]{5,}\.[A-Za-z0-9_\-]{5,}\.[A-Za-z0-9_\-]*", mark),
        (r"\b(?:AKIA|ASIA|AGPA|AIDA|AROA|ANPA|ANVA)[A-Z0-9]{16}\b", mark),
        (r"\bAIza[0-9A-Za-z_\-]{30,}", mark),
        (r"\bxox[abprs]-[A-Za-z0-9\-]{8,}", mark),
        (r"\bxapp-[A-Za-z0-9\-]{8,}", mark),
        (r"\b(?:gh[pousr]_[A-Za-z0-9_]{10,}|github_pat_[A-Za-z0-9_]{20,})", mark),
        (r"\b[sr]k_(?:live|test)_[A-Za-z0-9]{10,}", mark),
        (r"(?i)\bsk(?:-|%2D)(?:[A-Za-z0-9_\-]|%2D|%5F){8,}", mark),
    ]
    return [(re.compile(p), t) for p, t in rules]


RULES = _rules()


def scrub_text(text: str) -> str:
    """Credential shapes replaced; text with none comes back exactly as it was."""
    candidate = _normalized(text)
    changed = False
    for pattern, template in RULES:
        replaced = pattern.sub(template, candidate)
        if replaced != candidate:
            candidate, changed = replaced, True
    return candidate if changed else text


def scrub(value: Any) -> Any:
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for key in sorted(value, key=str):
            name = scrub_text(str(key))
            unique, suffix = name, 2
            while unique in result:
                unique, suffix = f"{name}#{suffix}", suffix + 1
            result[unique] = REDACTED if is_sensitive(str(key), value[key]) else scrub(value[key])
        return result
    if isinstance(value, (list, tuple)):
        return [scrub(v) for v in value]
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except ValueError:
            parsed = None
        if isinstance(parsed, (dict, list)):
            try:
                return json.dumps(scrub(parsed), sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                                  allow_nan=False)
            except (TypeError, ValueError):
                pass
        return scrub_text(value)
    if isinstance(value, float) and not math.isfinite(value):
        return "[non-finite number]"
    return value


def system_version(environ: Mapping[str, str] = os.environ) -> str:
    try:
        name = platform.freedesktop_os_release().get("PRETTY_NAME", "Linux")
    except OSError:
        name = "Linux"
    return ", ".join(p for p in (name, environ.get("XDG_CURRENT_DESKTOP", ""), environ.get("XDG_SESSION_TYPE", ""))
                     if p)


def payload(metadata: Mapping[str, Any], scrubbed_details: dict[str, Any] | None, note: str, include_details: bool,
            *, system: str, version: str) -> dict[str, Any]:
    result = dict(metadata)
    for key in ("trace_id", "refresh_trace_id"):
        if key in result and not (isinstance(result[key], str) and TRACE.fullmatch(result[key])):
            del result[key]
    result.update(schema_version=1, expected_result=note, details_included=include_details, os_version=system,
                  app_build={"version": version})
    clean = scrub(result)
    if include_details and scrubbed_details is not None:
        clean["details"] = scrubbed_details
    return clean


def encoded(body: dict[str, Any]) -> str:
    try:
        text = json.dumps(body, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False) + "\n"
    except (TypeError, ValueError):
        raise ReportError("Report contains content that can't be written as JSON.") from None
    if len(text.encode("utf-8")) > MAX_BYTES:
        raise ReportError(TOO_LARGE)
    return text


def save(path: str, text: str) -> str:
    """"" when it worked, else one sentence. The file is the person's alone from its first byte, replaces any
    file of that name at once, and is removed again if it somehow isn't private."""
    try:
        replace_privately(Path(path), text.encode("utf-8"))
        info = os.lstat(path)
    except OSError:
        return "Couldn't save the report there. Pick another folder."
    if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600:
        try:
            os.unlink(path)
        except OSError:
            pass
        return "The report file wasn't private, so it was removed."
    return ""


class Snapshot:
    """What one report is about, taken when it opens: a later refresh can't change it."""

    def __init__(self, key: str, metadata: Mapping[str, Any], details: Any) -> None:
        self.key, self.metadata = key, dict(metadata)
        # Scrubbed once: a large report is too slow to scrub on every key press.
        self.details = scrub(details) if isinstance(details, dict) else None

    @property
    def has_details(self) -> bool:
        return self.details is not None


class ReportDraft:
    """The Day's one open report. `open` on another plan starts over: empty note, details off. The preview is
    the exact text Save writes. `changed()` runs when it opens, closes or its status changes."""

    def __init__(self, changed: Callable[[], None] = lambda: None, *, system: Callable[[], str] = system_version,
                 version: Callable[[], str] = lambda: "unknown") -> None:
        self._changed, self._system, self._version = changed, system, version
        self.snapshot: Snapshot | None = None
        self.note, self.include_details, self.status = "", False, ""
        self._about: tuple[str, str] = ("", "")
        # One number per opened report, never reused: a save dialog answering late writes only for its own.
        self.generation = 0

    def open(self, *, key: str, metadata: Mapping[str, Any], details: Any = None) -> None:
        if self.snapshot is not None and self.snapshot.key == key:
            return
        self.snapshot = Snapshot(key, metadata, details)
        self.generation += 1
        self.note, self.include_details, self.status = "", False, ""
        self._about = (self._system(), self._version())
        self._changed()

    def close(self) -> None:
        if self.snapshot is None:
            return
        self.snapshot, self.note, self.include_details, self.status = None, "", False, ""
        self._changed()

    def set_note(self, text: str) -> None:
        if text != self.note:
            self.note, self.status = text, ""

    def set_include_details(self, on: bool) -> None:
        if on != self.include_details:
            self.include_details, self.status = on, ""

    def encoded(self) -> str:
        if self.snapshot is None:
            raise ReportError("No report is open.")
        s = self.snapshot
        system, version = self._about
        return encoded(payload(s.metadata, s.details, self.note, self.include_details and s.has_details,
                               system=system, version=version))

    @property
    def preview(self) -> str:
        try:
            return self.encoded()
        except ReportError as error:
            return str(error)

    def write(self, path: str, generation: int) -> bool:
        """Saves what is previewed, if the report the dialog was opened for (its `generation`) is still the one
        open: not after it closed, not for another report, not for the same plan opened again."""
        if self.snapshot is None or generation != self.generation:
            return False
        try:
            problem = save(path, self.encoded())
        except ReportError as error:
            problem = str(error)
        self.status = problem or f"Saved {os.path.basename(path)}. Read it before you share it."
        self._changed()
        return not problem
