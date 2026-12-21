"""Policy engine — decides allow / confirm / deny for every tool action.

Deterministic and rule-based on purpose. Reads optional overrides from
service/config/policy.yaml but ships with safe defaults so it works standalone.
"""
from __future__ import annotations

import asyncio
import fnmatch
import importlib
import json
import os
import re
import shlex
import stat
import sys
import threading
import time
import unicodedata
import weakref
from contextlib import contextmanager
from contextvars import ContextVar
from itertools import chain
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from urllib.parse import unquote

import yaml

from service import hostplatform
from service.paths import MOE_DIR
from service.publication_authority import Authority, Witness, revocation

# Moved out in 5C.2 (move-only split); re-exported so every old import and patch target still resolves.
from service.safety.policy_rules import (  # noqa: F401
    ALWAYS_CONFIRM_CATEGORIES,
    ALWAYS_CONFIRM_DELETE_TOOLS,
    ALWAYS_CONFIRM_FILE_TOOLS,
    ALWAYS_CONFIRM_TOOLS,
    CARD_TEXT_LIMIT,
    Decision,
    SHELL_TEXT_LIMIT,
    Tier,
    _ACTING_APPS,
    _ACTIVE_FILE,
    _ALWAYS_CONFIRM,
    _ALWAYS_CONFIRM_CALENDAR,
    _ALWAYS_CONFIRM_CONTACTS,
    _ALWAYS_CONFIRM_EXTENSION,
    _ALWAYS_CONFIRM_OUTBOUND,
    _ALWAYS_CONFIRM_TOOL_AUTHORING,
    _BUNDLED_CONTROLS,
    _BUNDLED_CONTROLS_SKILL,
    _BadModeFile,
    _CMD_POS,
    _CURL_UPLOAD,
    _DESTRUCTIVE_SHELL,
    _DISKUTIL_LOSES_DATA,
    _DO_SHELL_SCRIPT,
    _DRAFT_CATEGORIES,
    _EDITOR_STARTUP,
    _GIT_CODE,
    _GLOB_ANY,
    _GLOB_BARE_WORDS,
    _GLOB_BRACE,
    _GLOB_BUDGET,
    _GLOB_EXPANSIONS,
    _GLOB_GROUP,
    _GLOB_SEGMENT_CHARS,
    _GLOB_SEQUENCE,
    _GLOB_WORD_CHARS,
    _GRANTABLE_SHELL_FOLDERS,
    _GRANTABLE_SHELL_PROGRAMS,
    _HARBOR_AUDIT,
    _HARBOR_DB,
    _HARBOR_PROTECTED_TAIL,
    _HOME_CODE_RUN_GLOBS,
    _HOME_SECRET_GLOBS,
    _HOME_WORD,
    _HTTP_CLIENT,
    _INERT_DQ,
    _INERT_FOLDER,
    _INERT_GIT_READS,
    _INERT_HEREDOC,
    _INERT_LIT,
    _INERT_NEVER_INTO,
    _INERT_TARGET,
    _INERT_WORD,
    _LIBRARY_DOCUMENTS,
    _LINUX_POLICY_LISTS,
    _LINUX_SESSION_STARTUP,
    _LISTING_ONLY,
    _LOCAL_SEND_DENY,
    _LOCAL_SERVICE_DENY,
    _LOOPBACK_ANYWHERE,
    _LOOPBACK_NAME,
    _LOOPBACK_NUMBER,
    _LOOPBACK_V4,
    _MCP_EFFECT_STEMS,
    _MCP_EFFECT_WORDS,
    _MCP_READ_VERBS,
    _MEDIA_ACTIONS,
    _MEDIA_APPS,
    _MODE_KEYS,
    _MOE_PROTECTED_NAMES,
    _NOT_YET_FULL_ACCESS,
    _NO_FULL_ACCESS,
    _OPEN_COMMAND,
    _PATH_ARG_KEYS,
    _PATH_DENY,
    _PLAIN_READS,
    _PLAIN_SCHEMES,
    _PLAIN_SEARCH_PROGRAMS,
    _PORT,
    _PYTHON_STARTUP,
    _QUOTED_SEMICOLON,
    _READ_ONLY_SHELL_FLAGS,
    _READ_ONLY_SHELL_PROGRAMS,
    _SAVE_BUNDLE_SUFFIXES,
    _SHELL_BROAD_RM,
    _SHELL_CODE_RUN,
    _SHELL_COMPOUND,
    _SHELL_DENY,
    _SHELL_DOTGLOB,
    _SHELL_EGRESS,
    _SHELL_GLOB_WORD,
    _SHELL_MOE_FOLDER,
    _SHELL_MUTATE,
    _SHELL_SECRET,
    _SHELL_STARTUP_FILES,
    _SHELL_WORD_BREAK,
    _TOGGLE_OFF_CUTS,
    _TOGGLE_OFF_HARMLESS,
    _TRIAGE_CATEGORIES,
    _UNGRANTABLE_SHELL_PROGRAMS,
    _URL_SCHEME,
    _any,
    _app_base_name,
    _brace_options,
    _command_forms,
    _computer,
    _exact,
    _first_match,
    _glob_brackets,
    _glob_keeps_a_name,
    _glob_segment_matches,
    _glob_unbalanced,
    _grep_file_operands,
    _inert_git_commit,
    _inert_lead_ok,
    _inert_plain_folder,
    _inert_target,
    _inert_tokens,
    _known_config,
    _linux_password_folders,
    _mcp_tool_part,
    _mode_file_lock,
    _moe_folder_hit,
    _on_linux,
    _only_lists,
    _open_hit,
    _password_folder_in_shell,
    _password_folder_spellings,
    _path_operands,
    _private_home_parts,
    _quote_forms,
    _read_only_shell_path,
    _sandbox_undecided,
    _save_folder_problem,
    _speech_save_problem,
    _volume_level,
    _within,
    bundled_control,
    local_send_endpoint_hit,
    local_service_hit,
    mcp_effect_word,
    office_output_path,
    screenshot_saves_file,
    shell_forms,
    shell_text,
    speech_output_path,
    speech_saves_file,
)
from service.safety.policy_linux import (  # noqa: F401
    NEVER_RUN_TAIL,
    _DISK_ERASE,
    _FETCHED_CODE,
    _FORK_BOMB,
    _LINUX_ACTED_ON_KEYS,
    _LINUX_ACTING_APPS,
    _LINUX_ACTIVE_FILE,
    _LINUX_AWKS,
    _LINUX_CMD_POS,
    _LINUX_CRITICAL_PROCESSES,
    _LINUX_END,
    _LINUX_FOLDER_COMMANDS,
    _LINUX_HEAD_BYTES,
    _LINUX_HOME_CODE_RUN_GLOBS,
    _LINUX_HOME_NAMES,
    _LINUX_HOME_SECRET_GLOBS,
    _LINUX_KEYRINGS,
    _LINUX_LATER_SHELLS,
    _LINUX_LAUNCHER_HEADINGS,
    _LINUX_LOADER,
    _LINUX_ODD_READS,
    _LINUX_PASSWORD_FILES,
    _LINUX_PLAIN_DEVICE,
    _LINUX_PLAIN_ORDINARY,
    _LINUX_PLAIN_READS,
    _LINUX_PROC_ROOT,
    _LINUX_ROOTS,
    _LINUX_RUN_OPTION,
    _LINUX_RUN_PLACES,
    _LINUX_SAVES,
    _LINUX_SECRET_PLACES,
    _LINUX_SHELL_CODE_RUN,
    _LINUX_SHELL_EGRESS,
    _LINUX_SHELL_SECRET,
    _LINUX_START,
    _LINUX_SYSTEM,
    _LINUX_TOGGLE_OFF_CUTS,
    _LINUX_TRASHERS,
    _LINUX_USER_DIR,
    _LINUX_WRAPPERS,
    _LINUX_WRAPPER_WORDS,
    _LINUX_XDG_HOMES,
    _LOCK_ASKED,
    _LOWEST_UNASKED_BRIGHTNESS,
    _NOT_LINUX_GRANTABLE,
    _NR_BRACES,
    _NR_BRACE_LIST,
    _NR_BUDGET,
    _NR_CRITICAL_PROCESSES,
    _NR_DEPTH,
    _NR_DISKUTIL,
    _NR_DISKUTIL_GROUPS,
    _NR_DISKUTIL_SUB,
    _NR_EXEC_HINT,
    _NR_FETCH,
    _NR_FIND_END,
    _NR_FORK_CODE,
    _NR_FUNC,
    _NR_GNU,
    _NR_HEREDOC,
    _NR_HEREDOC_BODY,
    _NR_HEREDOC_BODY_RE,
    _NR_HEREDOC_MARK,
    _NR_HEREDOC_MARK_RE,
    _NR_HOME_NAMES,
    _NR_INTERPRETERS,
    _NR_LITERAL,
    _NR_READERS,
    _NR_ROOTS,
    _NR_SHELLS,
    _NR_SUBST,
    _NR_SUBST_RE,
    _NR_SYSTEM,
    _NR_TMUTIL,
    _NR_TOP_NAMES,
    _NrContext,
    _NrTooSlow,
    _REMOVES_USER,
    _SUDOERS,
    _TOO_DEEP,
    _TOO_SLOW,
    _home_glob_hit,
    _linux_active_path,
    _linux_after_cd,
    _linux_also_moved,
    _linux_app_open_hit,
    _linux_base,
    _linux_code_exec_roots,
    _linux_copy_into,
    _linux_credential_roots,
    _linux_glob_reaches_passwords,
    _linux_launcher_heading,
    _linux_named_folders,
    _linux_names_a,
    _linux_option_values,
    _linux_path_dirs,
    _linux_pattern_names,
    _linux_plain_forms,
    _linux_runs_what_it_is_given,
    _linux_runtime_dirs,
    _linux_small_text,
    _linux_system_write,
    _lock_not_asked,
    _never_run_tail,
    _nr_home,
    _this_request,
    _unavailable_tool,
    app_open_hit,
    forget_lock_asked,
    linux_always_asks,
    linux_harbor_dirs,
    linux_lock_action,
    note_lock_asked,
    toggle_off_hit,
)
from service.safety.policy_shell_reach import (  # noqa: F401
    _NR_FIND_FILTERS,
    _NR_FIND_NO_OPERAND,
    _NR_FIND_PARENS,
    _NR_FIXED_OUTPUT,
    _NR_KNOWN_NAMES,
    _NR_LITERAL_ECHO,
    _NR_OPERATOR_BACK,
    _NR_OPERATOR_CHARS,
    _NR_OPERATOR_GONE,
    _NR_OPERATOR_HOLD,
    _NR_OPERATOR_STRAY,
    _NR_PLACE_OUTPUT,
    _NR_PRINTS_HEREDOC,
    _NR_SHADOWS,
    _UNRESOLVED_PROGRAM,
    _linux_command_starts,
    _linux_plain_delete_problem,
    _nr_arith_end,
    _nr_at_command_start,
    _nr_close,
    _nr_code,
    _nr_command_word_from,
    _nr_drop_fd,
    _nr_expand_braces,
    _nr_expansions,
    _nr_fetches,
    _nr_find_named,
    _nr_full,
    _nr_heredoc_feeds,
    _nr_heredocs,
    _nr_home_names,
    _nr_keep_quoted_operators,
    _nr_lift,
    _nr_literal_output,
    _nr_mask,
    _nr_mode_narrows,
    _nr_place,
    _nr_prog,
    _nr_reads_stdin,
    _nr_rel_delete,
    _nr_rel_problem,
    _nr_root_like,
    _nr_segments,
    _nr_show,
    _nr_skip_opts,
    _nr_stdin_program,
    _nr_system_like,
    _nr_target,
    _nr_unwrap,
    _nr_writes_nothing,
)
from service.safety.policy_plain_delete import (  # noqa: F401
    UNKNOWN_OUTPUT_CARD,
    _PLAIN_CHAR,
    _PLAIN_FLAG,
    _PLAIN_KNOWN_NAMES,
    _PLAIN_MAX_PATHS,
    _PLAIN_NEVER_NAMES,
    _PLAIN_ORDINARY,
    _PLAIN_QUOTED,
    _PLAIN_SYSTEM_DISKS,
    _plain_delete_card,
    _plain_delete_words,
    _plain_look_alike,
    _plain_system_spelling,
)
from service.safety.policy_review import (  # noqa: F401
    OPAQUE_ACTION_CATEGORIES,
    OWN_DATA_READ_TOOLS,
    PICTURE_TURN_REASON,
    UNTRUSTED_CONTENT_CATEGORIES,
    UNTRUSTED_CONTENT_TOOLS,
    UNTRUSTED_GATED_CATEGORIES,
    UNTRUSTED_GATED_TOOLS,
    _COMMAND_PREFIXES,
    _INLINE_CODE_FLAGS,
    _LINUX_UNTRUSTED_CONTENT_TOOLS,
    _NON_CONTENT_READS,
    _PICTURE,
    _PICTURE_CONFIRMED_READS,
    _PICTURE_UNCONFIRMED_CATEGORIES,
    _REVIEW,
    _REVIEW_ALLOWED_CATEGORIES,
    _REVIEW_UNTRUSTED_READS,
    _RUN_SCRIPT_FILE,
    _SCRIPT_RUNNERS,
    _SIMULATED_MODE,
    _STOPWATCH_CHANGES,
    _SYSTEM_PROGRAM_DIRS,
    _TIMER_READ_ACTIONS,
    _card_text,
    _contact_change,
    _files_run_by,
    _fs_change,
    _matched_words,
    _picture_unconfirmed,
    _shell_segments,
    _timer_change,
    _timer_read,
    _too_long_for_card,
    after_untrusted_read_decision,
    executed_script_files,
    mark_picture_turn,
    picture_turn,
    read_script_file,
    review_only,
    review_scope,
    script_file_problem,
)

POLICY_YAML = Path(__file__).parent.parent / "config" / "policy.yaml"
# Read instead of policy.yaml on Linux, never as well as it.
POLICY_LINUX_YAML = POLICY_YAML.with_name("policy.linux.yaml")


# --- built-in defaults (used if policy.yaml is absent) ---------------------


def read_only_shell_argv(cmd: str) -> tuple[str, ...] | None:
    """Return a fully validated command, or require explicit shell authority.

    This is not a shell parser: quotes/backslashes group literal arguments,
    while composition, comments, expansions and control characters are refused
    even inside quotes. File operands are anchored to the user's home and must
    canonically remain in its non-private paths; in particular a dash-prefixed
    filename after -- cannot become an option.
    """
    if (not isinstance(cmd, str) or len(cmd) > SHELL_TEXT_LIMIT
            or re.search(r"[\x00-\x1f\x7f$`|&;<>(){}\[\]*?~#]", cmd)):
        return None
    try:
        words = shlex.split(cmd)
    except ValueError:
        return None
    if not words:
        return None
    name = words[0].rsplit("/", 1)[-1]
    executable = _READ_ONLY_SHELL_PROGRAMS.get(name)
    if executable is None or words[0] not in (name, executable):
        return None
    args = words[1:]
    if name == "echo":
        return (executable, *args)  # Only prints literal arguments to stdout.
    if name == "whoami":
        return (executable,) if not args else None
    if name in ("pwd", "uname"):
        flags = _READ_ONLY_SHELL_FLAGS[name]
        return ((executable, *args) if all(re.fullmatch(f"-[{flags}]+", arg) for arg in args)
                else None)

    validated, paths = [executable], []
    options = True
    index = 0
    while index < len(args):
        arg = args[index]
        index += 1
        if options and arg == "--":
            options = False
            continue
        if options and arg.startswith("-") and arg != "-":
            if name in ("head", "tail"):
                if arg in ("-n", "-c") and index < len(args):
                    count = args[index]
                    index += 1
                    if not re.fullmatch(r"[0-9]{1,6}", count):
                        return None
                    validated.extend((arg, count))
                elif re.fullmatch(r"-[nc][0-9]{1,6}", arg):
                    validated.append(arg)
                else:
                    return None
            elif re.fullmatch(f"-[{_READ_ONLY_SHELL_FLAGS[name]}]+", arg):
                validated.append(arg)
            else:
                return None
        else:
            if not arg:
                return None  # An empty filename must not become the home directory.
            if arg == "-" and name in ("head", "tail"):
                return None  # BSD/GNU disagree: use ./- for the literal filename.
            if arg == "-" and name in ("cat", "wc"):
                validated.append(arg)
                continue
            path = _read_only_shell_path(arg)
            if path is None:
                return None
            validated.append(path)
            paths.append(path)
    # Private state can also sit in folders that are not hidden (a custom HARBOR_HOME,
    # or on Linux ~/snap/<browser> or an XDG folder), so the file tools' credential
    # check always applies, and on Linux private_read_path_hit applies too.
    if paths and (credential_path_hit({"paths": paths}) is not None
                  or (_on_linux() and private_read_path_hit({"paths": paths}) is not None)):
        return None
    return tuple(validated)


def _cannot_reach_network(args: dict) -> bool:
    """True only for a run_shell command that provably opens no connection:
    a validated read-only argv, or a plain grep with no shell syntax."""
    cmd = args.get("cmd")
    if (args.get("script") or not isinstance(cmd, str) or not cmd.strip()
            or len(cmd) > SHELL_TEXT_LIMIT):
        return False
    if read_only_shell_argv(cmd) is not None:
        return True
    if re.search(r"[\x00-\x1f\x7f$`|&;<>(){}\\]", cmd):
        return False
    try:
        words = shlex.split(cmd)
    except ValueError:
        return False
    name = words[0].rsplit("/", 1)[-1] if words else ""
    return name in _PLAIN_SEARCH_PROGRAMS and words[0] in (name, f"/usr/bin/{name}")


def shell_egress_hit(args: dict) -> str | None:
    """Why a shell-category call could send something off this Mac, or None.

    Read-only commands and plain greps are never hits: they cannot open a
    connection whatever their text mentions."""
    text = shell_text(args)
    if len(text) > SHELL_TEXT_LIMIT:
        return "a command too long to check"
    if not text or _cannot_reach_network(args):
        return None
    forms = dict.fromkeys((text, re.sub(r"[\"'\\]", "", text)))
    for form in forms:
        if (hit := _first_match(_SHELL_EGRESS, form) or _open_hit(form)):
            return hit
        if _HTTP_CLIENT.search(form) and (m := _CURL_UPLOAD.search(form)):
            return f"curl/wget {m.group(0).strip()}"
        if _on_linux() and (hit := _first_match(_LINUX_SHELL_EGRESS, form)):
            return hit
    for form in _command_forms(text):     # percent-encoded loopback hosts
        if (hit := _first_match(_LOOPBACK_ANYWHERE, form)):
            return hit
    return None


def _path_forms(raw: str) -> list[str]:
    """Every spelling of a location the floor must judge, not just the one typed.

    The caller's own spelling, the `~`-expanded form, and the CANONICAL target
    (symlinks resolved, relative paths anchored both at home and at the working
    directory because tools resolve them against the latter). macOS's /etc, /var
    and /tmp are links into /private, so a resolved path also gets its /private
    prefix removed, which is the spelling the rules are written in.
    /System/Volumes/Data/... is a firmlink to the same file as /..., in any
    letter case, and resolving keeps it as written, so it is also judged
    without that prefix.
    """
    forms = {raw}
    expanded = os.path.expanduser(raw)
    forms.add(expanded)
    anchors = [Path(expanded)] if os.path.isabs(expanded) else [Path.home() / expanded, Path.cwd() / expanded]
    for anchor in anchors:
        forms.add(str(anchor))
        # Admission catches resolution failures and denies; raw spelling alone
        # cannot certify an unresolved symlink or inaccessible derived target.
        resolved = str(anchor.resolve())
        forms.add(resolved)
        if resolved.startswith("/private/"):
            forms.add(resolved[len("/private"):])
    for form in list(forms):
        if form.casefold().startswith("/system/volumes/data/"):
            bare = form[len("/System/Volumes/Data"):]
            forms.add(bare)
            if bare.casefold().startswith("/private/"):
                forms.add(bare[len("/private"):])
    if _on_linux():
        for form in list(forms):
            forms.update(_linux_plain_forms(form))
    return sorted(forms)


def _derived_path_operands(tool: str | None, args: dict):
    """Mirror deterministic output naming, without importing/executing tools.

    Only organize_files enumerates immediate matching source files, just as
    its preview does. This is admission-time checking, not recursive scanning
    or a binding of paths against changes between confirmation and execution.
    """
    # archive_files, convert_file and encrypt_file had branches here too; all
    # three were retired in the 182 -> 100 tool consolidation, so nothing could
    # reach them (test_every_tool_name_policy_names_is_registered keeps it so).
    if tool == "text_to_speech":
        # The audio's own suffix replaces any other one ("~/.zshrc" stays
        # ".zshrc.aiff" beside it).
        if not isinstance(args.get("save_to"), str) or not args["save_to"].strip():
            return
        yield "derived output", str(speech_output_path(args["save_to"]))
    elif tool in {"write_document", "spreadsheet_ops"}:
        if not isinstance(args.get("path"), str):
            return
        target = Path(args["path"]).expanduser()
        suffix = ".docx" if tool == "write_document" else ".xlsx"
        yield "derived output", str(office_output_path(target, suffix))
    elif tool == "move_path":
        if not isinstance(args.get("source"), str) or not isinstance(args.get("destination"), str):
            return
        source = Path(args["source"]).expanduser()
        target = Path(args["destination"]).expanduser()
        if args["destination"].endswith(("/", os.sep)) or target.is_dir():
            yield "destination child", str(target / source.name)
    elif tool == "organize_files":
        if not all(isinstance(args.get(key), str) for key in ("folder", "destination", "pattern")):
            return
        source = Path(args["folder"]).expanduser().resolve()
        if not source.is_dir():
            return
        target = Path(args["destination"]).expanduser()
        if not target.is_absolute():
            target = source / target
        target = target.resolve()
        group_by = args.get("group_by", "")
        if source == target and not group_by:
            return
        from service.file_organization import group_for_filename
        pattern = args["pattern"]
        if "/" in pattern:
            glob = Path(pattern).expanduser()
            if glob.parent.resolve() != source:
                return
            pattern = glob.name
        for item in source.iterdir():
            if item.is_file() and fnmatch.fnmatch(item.name, pattern):
                # Retain the conservative source floor even for a matched
                # entry excluded from grouping or execution.
                yield "source child", str(item)
                group = group_for_filename(item.name, group_by)
                if group is None:
                    continue
                # Preserve the existing floor for protected symlink sources,
                # even though execution excludes them from the move plan.
                if not item.is_symlink():
                    yield "destination child", str(target / group / item.name) if group else str(target / item.name)


def _load_linux_snapshot() -> tuple[dict, bool]:
    """policy.linux.yaml, which must be there and whole. The built-in lists are the Mac's and
    name no Linux folder, so falling back to them would quietly drop protections: a missing
    or damaged file stops the service instead. `shell_allow` is refused because its mere
    presence changes what runs without asking."""
    try:
        raw = yaml.safe_load(POLICY_LINUX_YAML.read_text(encoding="utf-8"))
    except (OSError, ValueError, yaml.YAMLError) as e:
        raise RuntimeError(f"Harbor's safety rules ({POLICY_LINUX_YAML.name}) can't be read") from e
    if (not _known_config(raw) or "shell_allow" in raw
            or not all(raw.get(key) for key in _LINUX_POLICY_LISTS)):
        raise RuntimeError(f"Harbor's safety rules ({POLICY_LINUX_YAML.name}) are damaged")
    return raw, True


def _load_snapshot() -> tuple[dict, bool]:
    if _on_linux():
        return _load_linux_snapshot()
    if POLICY_YAML.exists():
        with POLICY_YAML.open() as f:
            raw = yaml.safe_load(f)
            return raw or {}, raw is None or _known_config(raw)
    return {}, True


def _load_yaml() -> dict:
    """Read a snapshot only; this does not replace live policy or grant proof."""
    return _load_snapshot()[0]


_CFG, _proof_known = _load_snapshot()
_publication = Authority("action-policy")


def publication_witness() -> Witness | None:
    """Issue the current memory epoch; never load policy or rearm authority.

    Capture before full action checks and validate these SAME tokens afterwards.
    Direct file/environment/global edits outside the setters are not attested.
    """
    token = _publication.token() if _proof_known else None
    return Witness((token,)) if token is not None else None


# The user's own access choice (POST /mode -> choose_mode), kept across restarts
# so "Ask before acting" stays chosen. policy.yaml is only the fresh-install
# default: a key saved here wins over it at startup. The bare setters below stay
# in-memory only (tests and scripts flip them freely); only choose_mode saves.
MODE_PATH = MOE_DIR / "access_mode.json"


def _read_mode() -> dict[str, bool]:
    """The saved choice; {} when there is none. A file that is there but can't be
    trusted (a symlink, a FIFO or directory, another owner, an extra hard link,
    unreadable, malformed or with unknown keys) raises _BadModeFile."""
    try:
        # O_NONBLOCK: a FIFO planted here must not hang the service's start.
        fd = os.open(MODE_PATH, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except (FileNotFoundError, NotADirectoryError):
        return {}
    except OSError as e:
        raise _BadModeFile(str(e)) from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid():
            raise _BadModeFile("not a regular file of this user's")
        with os.fdopen(fd, encoding="utf-8") as f:
            fd = -1
            data = json.load(f)
    except _BadModeFile:
        raise
    except Exception as e:  # noqa: BLE001 — unreadable or not JSON
        raise _BadModeFile(str(e)) from None
    finally:
        if fd >= 0:
            os.close(fd)
    if (type(data) is not dict or not data.keys() <= _MODE_KEYS
            or any(type(value) is not bool for value in data.values())):
        raise _BadModeFile("not a saved access choice")
    return data


def _startup_mode() -> dict[str, bool]:
    """The saved choice laid over policy.yaml at import. A file that is there but
    bad fails closed: Full access off, whatever policy.yaml says, since it may
    have been the user's "off" that got damaged or replaced (0.5.0 #409 audit)."""
    try:
        return _read_mode()
    except _BadModeFile as e:
        import logging
        logging.getLogger("harbor.policy").warning(
            "access_mode.json can't be read (%s); Full access stays off until it is chosen again", e)
        return {"full_access": False}


def _save_mode(data: dict[str, bool]) -> None:
    MODE_PATH.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = MODE_PATH.with_name(MODE_PATH.name + ".tmp")
    try:
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW
        with os.fdopen(os.open(tmp, flags, 0o600), "w", encoding="utf-8") as f:
            os.fchmod(f.fileno(), 0o600)   # O_CREAT's mode skips a leftover tmp
            json.dump(data, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, MODE_PATH)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


_STARTUP_MODE = _startup_mode()

# View-only mode: the app may READ/inspect anything but never modify the machine.
# Default ON — a local assistant shouldn't be able to change things unless you opt in.
_READ_ONLY = _STARTUP_MODE.get("read_only", bool(_CFG.get("read_only", True)))


def read_only() -> bool:
    simulated = _SIMULATED_MODE.get()
    return _READ_ONLY if simulated is None else simulated[0]


def set_read_only(value: bool) -> None:
    global _READ_ONLY
    with revocation():
        _publication.withdraw()
        _READ_ONLY = bool(value)
        if _proof_known:
            _publication.publish()


# Full-access mode: every action auto-runs with NO confirmation. Overrides
# read_only. The catastrophic-command floor (_SHELL_DENY) is still enforced
# unless `disable_safety_floor: true` is also set — that floor guards against the
# model being prompt-injected into something irreversible, not against you.
_FULL_ACCESS = _STARTUP_MODE.get("full_access", bool(_CFG.get("full_access", False)))
_KEEP_FLOOR = not bool(_CFG.get("disable_safety_floor", False))
if _proof_known:
    _publication.publish()


def full_access_offer() -> tuple[bool, str]:
    """(whether Full access may be offered and may take effect, a whole sentence saying why
    not or ""). Always (True, "") on a Mac. On Linux it needs a working sandbox
    (service/linux/sandbox.py), and anything but a plain True from it, an error or a missing
    module included, is a no. Asked again at each use, so a sandbox that stops working ends
    Full access at the next action."""
    if not _on_linux():
        return True, ""
    try:
        from service.linux.sandbox import full_access_allowed
        allowed = full_access_allowed() is True
    except Exception:  # noqa: BLE001 - not known to work is not working
        allowed = False
    return (True, "") if allowed else (False, _NOT_YET_FULL_ACCESS if _sandbox_undecided() else _NO_FULL_ACCESS)


def full_access() -> bool:
    """Whether Full access is in force. Whatever a saved file says, it is not on a Linux
    computer whose sandbox does not work (full_access_offer). A simulated mode is a question
    about the mode itself, whose verdict nothing acts on, so it is answered as asked."""
    simulated = _SIMULATED_MODE.get()
    if simulated is not None:
        return simulated[1]
    if not _FULL_ACCESS:
        return False
    if full_access_offer()[0]:
        return True
    if not _sandbox_undecided():
        _lapse_full_access()
    return False


def _lapse_full_access() -> None:
    """The sandbox Full access rests on is not working (Linux only): forget the choice, in
    memory and in the saved file, so that Full access does not switch itself back on when the
    sandbox returns. It stays off until the person chooses it again.

    decide() gets here from anywhere, a publication included, so this takes only the lock on
    the saved file, never revocation(). It can only turn Full access off."""
    global _FULL_ACCESS
    _FULL_ACCESS = False
    import logging
    log = logging.getLogger("harbor.policy")
    log.warning("Full access was turned off: commands can't be kept in a sandbox")
    try:
        _save_mode_in_force()
    except OSError as e:
        log.warning("access_mode.json couldn't be updated (%s)", e)


def _save_mode_in_force() -> None:
    """Both keys, as they are in force at this moment."""
    with _mode_file_lock:
        _save_mode({"read_only": bool(_READ_ONLY), "full_access": bool(_FULL_ACCESS)})


def set_full_access(value: bool) -> None:
    global _FULL_ACCESS
    with revocation():
        _publication.withdraw()
        # Not stored when it could not take effect: it would switch itself on later.
        _FULL_ACCESS = bool(value) and full_access_offer()[0]
        if _proof_known:
            _publication.publish()


def choose_mode(chosen: dict[str, bool]) -> None:
    """The user's choice (POST /mode): apply it now and save it for the next start.

    Each key goes through set_read_only / set_full_access, so it revokes and
    republishes exactly as they do; the save happens under the same lease, so
    two choices can't leave memory and the file disagreeing. The change stands
    even if saving fails (turning Full access off must take effect now) and the
    OSError is raised, so the caller can say it won't survive a restart.
    """
    if not chosen.keys() <= _MODE_KEYS:
        raise ValueError(f"unknown access mode keys: {sorted(chosen.keys() - _MODE_KEYS)}")
    chosen = {key: bool(value) for key, value in chosen.items()}
    if not chosen:
        return
    if not full_access_offer()[0] and ("full_access" in chosen or not _sandbox_undecided()):
        # An older saved "on" must not be written back by a choice about view-only.
        chosen["full_access"] = False
    with revocation():
        if "read_only" in chosen:
            set_read_only(chosen["read_only"])
        if "full_access" in chosen:
            set_full_access(chosen["full_access"])
        # Both keys, as they are in force now, every time. Saving only the key that was chosen
        # left the other to policy.yaml's default at the next start: after a damaged file had
        # forced Full access off, choosing view-only alone would have brought Full access back.
        _save_mode_in_force()


def _rules(key: str, default: list[str]) -> list[str]:
    return _CFG.get(key, default)


def is_destructive_shell(cmd: str) -> str | None:
    """The destructive pattern `cmd` matches, or None. Public so the agent
    loop's confirmation card can explain WHICH rule fired."""
    rules = _rules("destructive_shell", _DESTRUCTIVE_SHELL)
    if (hit := _any(rules, cmd)):
        return hit
    # The patterns stop at a `;`. One that is quoted or escaped is a word, not
    # the end of the command (`find ';' build -delete`), so it is read through.
    plain = _QUOTED_SEMICOLON.sub(" _ ", cmd) if isinstance(cmd, str) else cmd
    return _any(rules, plain) if plain != cmd else None


# Set once _credential_roots has warned that service/vault.py couldn't be asked.
_vault_roots_warned = False


# Where keys, tokens and Harbor's own grants live. Reading one puts a secret in
# the model's context; writing one can rewrite who Harbor trusts (access_mode.json
# would turn Full access on at the next start). Either asks first in every mode
# (view-only refuses), and a grant cannot lift it.
def _credential_roots() -> list[Path]:
    from service.paths import MOE_DIR
    home = Path.home()
    roots = [home / ".ssh", home / ".aws", home / ".gnupg", home / ".netrc",
             home / ".config" / "gh", home / ".config" / "gcloud", home / "Library" / "Keychains",
             # Package-registry, git, container and cluster tokens, other agents' sign-ins,
             # shell history (commands typed with keys in them) and the engine's API key
             # (the same places service/safety/read_denials.py lists).
             home / ".npmrc", home / ".pypirc", home / ".git-credentials",
             home / ".config" / "git" / "credentials", home / ".docker", home / ".kube",
             home / ".claude", home / ".claude.json", home / ".bash_history", home / ".zsh_history",
             home / ".omlx" / "settings.json",
             # Where a Linux desktop keeps secrets: the GNOME and KDE keyrings, the pass
             # store, and browser and mail profiles (saved logins and cookies), including
             # their snap and flatpak copies. Listed on every platform; a Mac that has
             # none of them loses nothing.
             home / ".local" / "share" / "keyrings", home / ".local" / "share" / "kwalletd",
             # Harbor's own encrypted password file (service/linux/secrets.py).
             home / ".local" / "share" / "harbor", *_linux_password_folders()[:1],
             home / ".password-store", home / ".mozilla", home / ".thunderbird",
             home / ".config" / "google-chrome", home / ".config" / "chromium",
             home / ".config" / "BraveSoftware", home / ".config" / "microsoft-edge",
             home / "snap" / "firefox", home / "snap" / "chromium",
             *(home / ".var" / "app" / app for app in (
                 "org.mozilla.firefox", "org.mozilla.Thunderbird", "com.google.Chrome",
                 "org.chromium.Chromium", "com.brave.Browser", "com.microsoft.Edge"))]
    # With the vault on, the engine's key is inside it. On a Mac whose vault an older Harbor
    # turned on, it stays in the engine folder outside the vault until it has moved in. The
    # vault's record (service/vault.py): rewriting it could point the engine elsewhere or mark
    # a locked vault as open. Should service/vault.py fail to say where they are, the app's
    # own places stand in (vault.support_dir, and the folder outside that outside_engine_dir
    # means for a record naming none), never a raise: the document readers build their
    # sandbox from these roots (service/documents.child_profile).
    global _vault_roots_warned
    vault_dir = home / "Library" / "Application Support" / "Harbor" / "Vault"
    failed = None
    try:
        # On its own, before service/vault.py is asked: the engine folder found at start is
        # cached, and stays a root even if that module can no longer be imported.
        from service.engine.mode import engine_data_dir
        roots.append(engine_data_dir() / "base" / "settings.json")
    except Exception as exc:  # noqa: BLE001 - every root is kept, never lost to a raise
        failed = exc
    try:
        from service.vault import outside_engine_dir, support_dir
        vault_dir = support_dir(home)
        outside = outside_engine_dir(home)
        if outside is not None:
            roots.append(outside / "base" / "settings.json")
            # What an older Harbor wrote outside after a move, kept instead of erased
            # (service/vault.KEPT): it can hold that build's engine settings and key.
            roots.append(outside / "kept-from-an-older-harbor")
    except Exception as exc:  # noqa: BLE001 - every root is kept, never lost to a raise
        failed = exc
    if failed is not None and not _vault_roots_warned:
        _vault_roots_warned = True
        import logging
        logging.getLogger("harbor.policy").warning(
            "service/vault.py couldn't say where the engine's key and the vault's record are "
            "(%s); their default places are guarded instead", type(failed).__name__)
    roots.append(vault_dir)
    # The app's own engine folder outside the vault, with or without a record: the engine's
    # settings and key, its home (where a turn-off moves the engine's state back to), and what
    # was kept from an older Harbor. Covered whether the vault is on, off, or was never on.
    own = vault_dir.parent / "engine"
    roots += [own / "base" / "settings.json", own / "home", own / "kept-from-an-older-harbor"]
    # The plain copies of ~/.moe that turning the vault on and off make beside it
    # (service/vault.PLAIN_COPY, PLAIN_COPY_RETURNING): each holds all of ~/.moe, its keys too.
    roots += [home / ".moe-vault-migrating", home / ".moe-vault-returning"]
    for moe in dict.fromkeys((MOE_DIR, home / ".moe")):
        roots += [moe / "engine" / "base" / "settings.json",
                  # An older layout's engine state on its way into the vault, its key included
                  # (service/vault.MOVING_IN); a start cut short can leave it for a later one.
                  moe / ".engine-moving-in",
                  # The move's note and its lasting mark (service/vault.MOVED_IN, MOVED_MARK):
                  # either one, written by hand, has the next start erase the engine's settings
                  # and key in the folder outside the vault.
                  moe / "engine" / ".moved-in.json", moe / "engine" / ".state-moved-in",
                  moe / "gmail.json", moe / "mcp.json", moe / "google_workspace",
                  moe / "grants.json", moe / "access_mode.json",
                  # "Let Harbor act for me" (service/proactive/acting.py): writing it would give, or
                  # backdate, the person's consent for Harbor to act without asking.
                  moe / "act_for_me.json",
                  # "Not now" for the same question: it can turn nothing on, only stop the
                  # question being shown, and is kept with the gate for one rule.
                  moe / "act_for_me_asked.json",
                  # /resetharbor's commit marker: its presence erases Harbor's data at the next start.
                  moe / ".reset-pending",
                  # The phone gateway's link key and paired-device secrets (pentest #20).
                  moe / "phone_gateway",
                  # Harbor's internal databases, synced caches, attention/workspace state,
                  # use-log and audit log: reading them silently puts personal mail,
                  # messages, memories and audit history into context.
                  moe / "sessions.db", moe / "facts.db", moe / "assistant.db",
                  # The consolidated stores (service/storage/consolidate.py) and the
                  # folder the older files are moved into before they are removed.
                  # A store's recovery backup (service/assistant/recovery.py) is a full copy.
                  *(moe / (name + backup + sidecar)
                    for name in ("harbor_core.db", "harbor_memory.db", "harbor_cache.db",
                                 "assistant.db")
                    for backup in ("", ".recovery-backup")
                    for sidecar in ("", "-wal", "-shm", "-journal")),
                  moe / ".migrated-legacy",
                  # A pending archive erase (service/storage/consolidate.py) can name a
                  # disconnected account's address; its temp copy and lock beside it.
                  *(moe / name for name in (".migrated-legacy-erase-pending", ".migrated-legacy-erase-pending.tmp", ".migrated-legacy-erase-pending.lock")),
                  moe / "mail_memory", moe / "cache", moe / "attention",
                  moe / "daily-workspace", moe / "use-log", moe / "audit.jsonl"]
    return _linux_credential_roots(roots) if _on_linux() else roots


def _harbor_folders() -> list[str]:
    """Harbor's data folder itself, in _within's spelling. (The folders above it
    are home and /Users: a move into ~ is ordinary, and moving those is not.)"""
    from service.paths import MOE_DIR
    found: list[str] = []
    for folder in dict.fromkeys((MOE_DIR, Path.home() / ".moe")):
        found.append(str(folder).rstrip("/").casefold())
        try:
            found.append(str(folder.resolve()).rstrip("/").casefold())
        except (OSError, RuntimeError):
            pass
    if _on_linux():
        for folder in linux_harbor_dirs():
            found.append(str(folder).rstrip("/").casefold())
            try:
                found.append(str(folder.resolve()).rstrip("/").casefold())
            except (OSError, RuntimeError):
                pass
    return list(dict.fromkeys(found)) if _on_linux() else found


def credential_path_hit(args: dict, tool: str | None = None, *, mutating: bool = False) -> str | None:
    """The credential location a file tool's arguments name, or None. A change
    (`mutating`) aimed at Harbor's data folder itself counts too:
    moving ~/.moe aside and another folder into its place replaces grants.json
    and access_mode.json without naming either (#409 audit)."""
    operands = _path_operands(args, tool)
    if not operands:
        return None
    folders = _harbor_folders()
    if mutating:
        above = _password_folder_spellings()
        for _, operand in operands:
            try:
                forms = _path_forms(operand)
            except (ValueError, OSError, RuntimeError):
                return operand
            if any(f.rstrip("/").casefold() in (*folders, *above) for f in forms):
                return operand
    roots: list[str] = []
    for root in _credential_roots():
        roots.append(str(root).rstrip("/").casefold())
        try:
            roots.append(str(root.resolve()).rstrip("/").casefold())
        except (OSError, RuntimeError):
            pass
    for _, operand in operands:
        try:
            forms = _path_forms(operand)
        except (ValueError, OSError, RuntimeError):
            return operand            # cannot tell where it points: ask
        if any(_within(form, roots) for form in forms):
            return operand
        if _on_linux() and any(_LINUX_ODD_READS.search(form) for form in forms):
            return operand
        # Harbor's databases (mail memory, sessions, facts), SQLite sidecars, and rotated audit logs.
        if any(_within(form, folders) and (_HARBOR_DB.search(form) or _HARBOR_AUDIT.search(form)) for form in forms):
            return operand
    return None


def private_read_path_hit(args: dict, tool: str | None = None) -> str | None:
    """The location a file read names in a hidden part of the home folder or in
    ~/Library, or None: the places a read-only `cat`/`ls` needs shell authority
    for (_read_only_shell_path), because sign-ins, app databases and other
    private state live there. Judged on every spelling (_path_forms), so a
    visible symlink to a hidden file counts."""
    operands = _path_operands(args, tool)
    if not operands:
        return None
    homes = [str(Path.home())]
    try:
        homes.append(str(Path.home().resolve()))
    except (OSError, RuntimeError):
        pass
    homes = [home.rstrip("/").casefold() for home in dict.fromkeys(homes)]
    linux_places = _linux_private_dirs() if _on_linux() else []
    for _, operand in operands:
        try:
            forms = _path_forms(operand)
        except (ValueError, OSError, RuntimeError):
            return operand            # cannot tell where it points: ask
        for form in forms:
            if not os.path.isabs(form):
                continue
            folded = form.rstrip("/").casefold()
            if linux_places and _within(form, linux_places):
                return operand
            for home in homes:
                if folded.startswith(home + "/") and _private_home_parts(
                        Path(folded[len(home) + 1:]).parts):
                    return operand
    return None


def _code_exec_roots() -> list[Path]:
    from service.safety import shell_sandbox
    home = Path.home()
    roots = [home / "Library" / "LaunchAgents", Path("/Library/LaunchAgents"),
             home / "Library" / "LaunchDaemons", Path("/Library/LaunchDaemons"),
             home / ".config" / "fish", home / ".config" / "git", home / ".gitconfig",
             home / "Library" / "Application Support" / "com.apple.backgroundtaskmanagementagent"]
    roots += [home / name for name in _SHELL_STARTUP_FILES]
    # Folders on PATH a user (or Homebrew) can write: a file there runs whenever
    # its name is typed. Services and Folder Action Scripts run from Finder and
    # the Services menu; editor startup files run when the editor opens
    # (candidate review #2).
    roots += [home / ".local" / "bin", home / "bin", Path("/opt/homebrew/bin"), Path("/usr/local/bin"),
              home / "Library" / "Services", home / "Library" / "Scripts" / "Folder Action Scripts",
              Path("/Library/Scripts/Folder Action Scripts")]
    roots += [home / name for name in _EDITOR_STARTUP]
    # Linux: what a desktop session runs at login or when something starts. XDG
    # autostart, systemd --user units, session environment (LD_PRELOAD) and X
    # session scripts, launcher entries and D-Bus services (they name the program
    # to run), desktop-shell plugins and compositor configs that start programs.
    # Listed on every platform; a Mac that has none of them loses nothing.
    roots += [home / name for name in _LINUX_SESSION_STARTUP] + [Path("/etc/profile.d")]
    try:
        roots += shell_sandbox.protected_roots()
    except Exception:  # noqa: BLE001 — the fixed list still applies
        pass
    if _on_linux():
        roots = _linux_code_exec_roots(roots)
    return list(dict.fromkeys(roots))


def code_exec_path_hit(args: dict, tool: str | None = None) -> str | None:
    """The location a file tool's arguments (or the paths it derives, such as a
    move's destination child) put inside a place whose files run as code, or None."""
    roots: list[str] = []
    for root in _code_exec_roots():
        roots.append(str(root).rstrip("/").casefold())
        try:
            roots.append(str(root.resolve()).rstrip("/").casefold())
        except (OSError, RuntimeError):
            pass
    operands = list(_path_operands(args, tool))
    try:
        operands += list(_derived_path_operands(tool, args))
    except (ValueError, OSError, RuntimeError):
        pass
    # Home and the folders above it hold every root; a move into ~ is ordinary.
    home = Path.home()
    above_home = set()
    for base in dict.fromkeys((home, home.resolve())):
        above_home.update(str(p).rstrip("/").casefold() or "/" for p in (base, *base.parents))
    for key, operand in operands:
        try:
            forms = _path_forms(operand)
        except (ValueError, OSError, RuntimeError):
            return operand            # cannot tell where it points: ask
        if any(_within(form, roots) for form in forms):
            return operand
        for form in forms:
            p = form.rstrip("/").casefold() or "/"
            # Home itself, or a folder above it, as the thing moved or deleted takes every one
            # of the places with it. As a destination it is ordinary.
            if _on_linux() and p in above_home and key in _LINUX_ACTED_ON_KEYS:
                return operand
            # A folder that holds one of the places: moving ~/.config aside, writing
            # into the moved copy and moving it back plants git config with no card
            # unless the folder itself counts (Auditor finding on #1).
            if p not in above_home and any(r.startswith(p + "/") for r in roots):
                return operand
            # A repository's own hooks and config run on the next git command.
            if _GIT_CODE.search(p) or _PYTHON_STARTUP.search(p):
                return operand
    return None


def _moe_glob_hit(form: str) -> str | None:
    """A wildcard that can expand to a protected file in Harbor's folder.

    - a wildcard in the file name: `~/.moe/act_for*.json`, `~/.moe/*.json`, `~/.moe/a[c]t*`;
    - a wildcard in the FOLDER name too: `~/.m?e/act*`, `~/.*/gra*`;
    - braces, anywhere in the word: `~/.moe/{grants,act_for_me}.json`, `~/.{moe,x}/act*`,
      also when quoting cut the group in pieces (`act_for_me.{json,"a b"}`);
    - through `..`: `~/.moe/cache/../act_for_me.js?n` (each spelling is normalized);
    - a relative wildcard after the folder was named elsewhere in the command, on ANY of its
      segments: `cd ~/.moe && cat act*`, `cd ~/.moe/cache && cp f ../act_for_m?.json`,
      `cd ~/.moe/cache && cp f ../goog*/token.json`. `~+/…` and `~-/…` (the current and the
      previous folder) are relative too;
    - a parenthesised group glued into a word, which zsh reads as alternatives with no option
      set: `~/.moe/(act_for_me|x).json`, `act_for_me.js(o)n`. What it holds is not read: it
      counts as any text. (bash's extglob `@(a|b)` and zsh's extendedglob operators need an
      option turned on first; they are covered only as far as this same rule reaches.)
    Case does not matter (APFS is case-insensitive by default: `~/.MOE/act*` is the same
    folder). Every `[...]` is read as "any one character". As in the shell, `*` and `?` do
    not match a leading dot unless the command turns on dotglob/GLOB_DOTS, so `cat */*.json`
    and `rm -rf ~/.cache/*/*` cannot reach ~/.moe and are untouched; a custom Harbor folder
    (HARBOR_HOME) whose name has no dot can be matched by any wildcard. A word too large to
    expand asks whenever the folder is named. Errs toward a hit: a hit means "ask first",
    never "refuse".

    This reads the command's TEXT. It cannot see a name built at run time (a variable, an
    interpreter, `$'\\x2e'`, find's own matching): it is not what keeps the files safe by
    itself, only what makes the plain spellings ask."""
    dotglob = bool(_SHELL_DOTGLOB.search(form))           # before casefolding: zsh's (D) is upper case
    form = form.casefold()
    # Two readings, and either one asks. First the text as it stands, where parentheses break
    # words: a subshell or `$(…)` is then read through, `(cat>~/.moe/act*)`. Then with every
    # group in parentheses taken as "any text" glued into its word, which is how zsh reads
    # `~/.moe/(act_for_me| x).json` (alternatives; spaces and quotes allowed inside). The
    # second reading alone would hide what is inside a subshell, so it never replaces the first.
    if (hit := _moe_glob_pass(form, dotglob)) is not None:
        return hit
    grouped = form
    for _ in range(8):                                    # nested groups, innermost first
        grouped, found = _GLOB_GROUP.subn(_GLOB_ANY, grouped)
        if not found:
            break
    return _moe_glob_pass(grouped, dotglob) if grouped != form else None


def _moe_glob_pass(form: str, dotglob: bool) -> str | None:
    """One reading of a casefolded command for _moe_glob_hit (see there)."""
    import posixpath
    from service.paths import MOE_DIR
    hit = "a protected Harbor file (wildcard)"
    folders = tuple(dict.fromkeys((".moe", str(MOE_DIR).rstrip("/").rsplit("/", 1)[-1].casefold())))
    names = tuple(name.casefold() for name in _MOE_PROTECTED_NAMES)

    def is_folder(segment: str) -> bool:
        return any(_glob_segment_matches(folder, segment, dotglob) for folder in folders)

    def is_protected(segment: str) -> bool:
        return any(_glob_segment_matches(name, segment, dotglob) for name in names)

    budget, names_folder, skipped, tails = _GLOB_BUDGET, False, False, set()
    for word in _SHELL_WORD_BREAK.split(form):
        if not any(mark in word for mark in "*?[{}" + _GLOB_ANY):
            # A word with no wildcard can still name the folder for a later relative wildcard.
            names_folder = names_folder or any(part in folders for part in word.split("/"))
            continue
        word = _glob_unbalanced(word)
        expanded = _brace_options(word, budget) if budget > 0 and len(word) <= _GLOB_WORD_CHARS else None
        if expanded is None:
            # Too big to expand. It asks if it could itself be the folder, or (at the end) if
            # the folder is named anywhere in the command.
            # (A `..` is a brace range, `{0..300}`, which can never produce a dot.)
            if dotglob or "." in word.replace("..", "") or _GLOB_ANY in word or any(not f.startswith(".") for f in folders):
                return hit
            skipped = True
            budget -= len(word)
            continue
        options, spent = expanded
        budget -= spent
        for option in options:
            # As written, and with `..` resolved: either spelling may be the one that lands.
            for spelling in dict.fromkeys((option, posixpath.normpath(option))):
                parts = [part for part in spelling.split("/") if part not in ("", ".")]
                for index, part in enumerate(parts):
                    if part != ".." and is_folder(part):
                        # A segment that is ALL unread text (`{print` in an awk program) does not
                        # by itself name the folder; right before a protected name it still asks.
                        names_folder = names_folder or part.strip(_GLOB_ANY) != ""
                        if index + 1 < len(parts) and is_protected(parts[index + 1]):
                            return hit
                # A relative path lands wherever the command stands, which may be the folder or
                # a folder inside it: any of its segments may be the protected name. `~/…` and
                # `/…` are absolute; `~+/…`, `~-/…` and anything else are not.
                if parts and not spelling.startswith(("/", "~/")) and spelling != "~":
                    for part in parts:
                        if part == "..":
                            continue
                        if len(tails) < _GLOB_BARE_WORDS:
                            tails.add(part)
                        else:
                            skipped = True
    if names_folder and (skipped or any(is_protected(part) for part in tails)):
        return hit                                         # a relative wildcard, the folder named elsewhere
    return None


def _harbor_home_in_shell(form: str, *, include_folder: bool) -> str | None:
    """Catch shell commands targeting protected DBs, caches, audit logs, or the
    folder itself under HARBOR_HOME / MOE_DIR (including custom non-~/.moe paths)."""
    folders = list(dict.fromkeys(_harbor_folders()))
    if not folders:
        return None
    home = str(Path.home()).casefold()
    folded = form.casefold()
    folded = folded.replace("${home}", home).replace("$home", home)
    folded = re.sub(r"(?<![^\s'\"=:(`])~(?=/|[\s'\";|&)]|$)", lambda _: home, folded)
    for folder in folders:
        prefix = folder + "/"
        pos = 0
        while (idx := folded.find(prefix, pos)) != -1:
            pos = idx + len(prefix)
            rest = folded[pos:]
            if (m := _HARBOR_PROTECTED_TAIL.match(rest)):
                return (prefix + m.group(0))[-60:]
        if include_folder:
            if re.search(r"(?<![\w./-])" + re.escape(folder) + r"(?:/\.?)*(?=$|[\s'\";|&()<>])", folded):
                return folder[-60:]
    return None


def shell_secret_hit(args: dict) -> str | None:
    """The credential location a shell-category call names, or None."""
    cmd = str(args.get("cmd") or "")
    folder = not (not args.get("script") and _only_lists(cmd))
    # Before the validated reads below: XDG_DATA_HOME may name a folder that isn't hidden.
    if folder and (hit := next((hit for form in shell_forms(args) if (hit := _password_folder_in_shell(form))), None)):
        return hit

    def hit_in(form: str) -> str | None:
        return (_first_match(_SHELL_SECRET, form) or _moe_glob_hit(form)
                or _harbor_home_in_shell(form, include_folder=folder)
                or (_linux_secret_hit(form) if _on_linux() else None)
                or (_linux_glob_reaches_passwords(form) if folder and _on_linux() else None)
                or ((_moe_folder_hit(form) or _home_glob_hit(form, _HOME_SECRET_GLOBS)) if folder else None))

    if not args.get("script") and len(cmd) <= SHELL_TEXT_LIMIT:
        if read_only_shell_argv(cmd) is not None:
            return None               # validated reads never reach hidden paths or ~/Library
        if _on_linux() and folder and (hit := _linux_link_hit(cmd)):
            return hit
        if _cannot_reach_network(args):
            cmd = _grep_file_operands(cmd)
            return next((hit for form in _quote_forms(cmd) if (hit := hit_in(form))), None)
    return next((hit for form in shell_forms(args) if (hit := hit_in(form))), None)


def shell_code_exec_hit(args: dict) -> str | None:
    """The code-run-later place a shell-category call writes, or None."""
    cmd = str(args.get("cmd") or "")
    if not args.get("script") and len(cmd) <= SHELL_TEXT_LIMIT:
        if read_only_shell_argv(cmd) is not None:
            return None
        # One plain read of these files (no redirection, pipe, chaining or
        # substitution) writes nothing.
        if not _SHELL_COMPOUND.search(cmd):
            try:
                first = shlex.split(cmd)[:1]
            except ValueError:
                first = []
            reads = _LINUX_PLAIN_READS if _on_linux() else _PLAIN_READS
            if first and first[0].rsplit("/", 1)[-1] in reads:
                return None
    for form in shell_forms(args):
        for pattern in _SHELL_CODE_RUN:
            if (m := pattern.search(form)):
                return m.group(0).strip(" >\"'")
        if (hit := _home_glob_hit(form, _HOME_CODE_RUN_GLOBS)):
            return hit
        if _on_linux() and (hit := _linux_code_run_hit(form)):
            return hit
    return None


def shell_grant_problem(args: dict) -> str | None:
    """Why a standing "always allow" may not cover this shell-category call.

    A run_shell grant is scoped to the command's first word, so it is only
    honest for a single plain program: not a pipeline or compound command
    (`ls && anything`), not an interpreter or launcher, and never anything
    that is confirmed on every call anyway."""
    if args.get("script"):
        return "AppleScript is confirmed every time"
    cmd = str(args.get("cmd") or "")
    words = cmd.split()
    if not words:
        return "empty command"
    # The words above are Python's: it also splits on a no-break space, an em
    # space or \x85, which the shell keeps inside a word, so `ls<NBSP>/x` would
    # be judged as ls while the shell runs ./ls<NBSP>/x. Only a plain space
    # separates words in a command that can hold a grant.
    if not re.fullmatch(r"[\x20-\x7e]*", cmd):
        return "unusual spaces or characters are confirmed every time"
    if re.search(r"[\x00-\x1f\x7f$`|&;<>(){}\\]", cmd):
        return "compound commands are confirmed every time"
    # `LS` is ls on a Mac and some other program on Linux.
    first = _exact(words[0].rsplit("/", 1)[-1])
    if "=" in words[0]:
        return "commands that set variables are confirmed every time"
    if first in _UNGRANTABLE_SHELL_PROGRAMS or re.fullmatch(r"python[\d.]*|pip[\d.]*", first):
        return f"{first} runs other programs, so it is confirmed every time"
    # A quoted or escaped first word, or one in another folder, is not the
    # listed program it spells.
    folder = _exact(words[0]).rpartition("/")[0]
    programs, folders = _GRANTABLE_SHELL_PROGRAMS, _GRANTABLE_SHELL_FOLDERS
    if _on_linux():
        programs, folders = programs - _NOT_LINUX_GRANTABLE, folders - {"/opt/homebrew/bin"}
    if first not in programs or ("/" in words[0] and folder not in folders):
        return f"{words[0]} may run other programs, so it is confirmed every time"
    if is_destructive_shell(cmd):
        return "permanent deletes are confirmed every time"
    if (hit := shell_egress_hit(args) or shell_secret_hit(args)):
        return f"commands that can send data or read secrets are confirmed every time ({hit})"
    return None


def _inert_target_safe(rel: str) -> bool:
    """Whether the notes file `rel` (relative to home, where run_shell runs) is
    an ordinary file or not there yet, reached through real folders only, and
    stays inside home away from the folders _INERT_NEVER_INTO names."""
    home = _nr_home()
    parts = rel.split("/")
    if any(p.casefold() in _INERT_NEVER_INTO for p in parts):
        return False
    try:
        path = home
        for k, part in enumerate(parts):
            path = os.path.join(path, part)
            try:
                st = os.lstat(path)
            except FileNotFoundError:
                break                           # the rest is not there yet
            if stat.S_ISLNK(st.st_mode):
                return False
            if k < len(parts) - 1:
                if not stat.S_ISDIR(st.st_mode):
                    return False
            elif not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                return False                    # a hard link writes another file too
        real_home = os.path.realpath(home)
        real = os.path.realpath(os.path.join(home, rel))
    except (OSError, ValueError, RuntimeError):
        return False
    if not real.startswith(real_home.rstrip("/") + "/"):
        return False
    return not (_nr_protected_hit(os.path.join(home, rel)) or _nr_protected_hit(real))


def _inert_shape(tokens: list[tuple[str, str]], heredoc: bool) -> bool:
    """Whether the last step of a line is one of the shapes above (with a
    'here' token when `heredoc`), every earlier step is one _inert_lead_ok
    allows, and a notes file it writes passes _inert_target_safe."""
    steps, current = [], []
    for tok in tokens:
        if tok == ("op", "&&"):
            steps.append(current)
            current = []
        else:
            current.append(tok)
    steps.append(current)
    if any(not step or any(kind != "word" for kind, _ in step) for step in steps[:-1]):
        return False
    last = steps[-1]
    here = [tok for tok in last if tok[0] == "here"]
    if len(here) != (1 if heredoc else 0):
        return False
    body = [tok for tok in last if tok[0] != "here"]
    commit = bool(body) and body[0] == ("word", "git")
    if not all(_inert_lead_ok(step, commit) for step in steps[:-1]):
        return False
    if commit:
        return _inert_git_commit(body, heredoc)
    if heredoc:
        if not (len(body) == 3 and body[0] == ("word", "cat") and body[1][0] == "op"
                and body[1][1] in (">", ">>") and body[2][0] == "word" and _inert_target(body[2][1])):
            return False
        return _inert_target_safe(body[2][1])
    if not body or body[0] != ("word", "echo") or len(body) not in (4, 5):
        return False
    if len(body) == 5 and body[1] not in (("word", "-n"), ("word", "-e")):
        return False
    lit, op, target = body[-3], body[-2], body[-1]
    return (lit[0] == "lit" and op[0] == "op" and op[1] in (">", ">>")
            and target[0] == "word" and _inert_target(target[1]) and _inert_target_safe(target[1]))


def inert_text_form(cmd) -> str | None:
    """The command with its data-only quoted text blanked, when the whole
    command is one of the shapes above, else None."""
    if not isinstance(cmd, str) or len(cmd) > SHELL_TEXT_LIMIT:
        return None
    # The whole text as one line (a newline is allowed only inside quotes).
    tokens = _inert_tokens(cmd)
    if tokens is not None:
        if any(kind == "here" for kind, _ in tokens) or not _inert_shape(tokens, heredoc=False):
            return None
        return " ".join(_INERT_LIT if kind == "lit" else text for kind, text in tokens)
    # A heredoc: its first line is the command, then the body and the delimiter.
    first, newline, rest = cmd.partition("\n")
    tokens = _inert_tokens(first)
    if not newline or tokens is None:
        return None
    here = [text for kind, text in tokens if kind == "here"]
    if len(here) != 1 or any(kind == "lit" for kind, _ in tokens) or not _inert_shape(tokens, True):
        return None
    lines = rest.split("\n")
    try:
        end = lines.index(here[0])
    except ValueError:
        return None
    if any(line for line in lines[end + 1:]):
        return None                         # nothing may follow the heredoc
    shown = " ".join(f"<<'{text}'" if kind == "here" else text for kind, text in tokens)
    return f"{shown}\n_\n{here[0]}"


def _floor_forms(args: dict) -> tuple[str, ...]:
    """What the floor reads: shell_forms, with a data-only shape's quoted
    text blanked (see inert_text_form)."""
    if not args.get("script") and (inert := inert_text_form(args.get("cmd"))) is not None:
        return shell_forms({"cmd": inert})
    return shell_forms(args)


def _hard_deny(category: str, args: dict, tool: str | None = None) -> Decision | None:
    """The unconditional safety floor: rules nothing can override — not
    full_access, not a standing grant, not the user clicking "always allow".

    Split out of decide() so grants have something to be checked *after*. A
    grant that could lift one of these wouldn't be a permission model, it would
    be a bypass.
    """
    if category == "shell":
        # run_applescript's `do shell script` bodies and quote-stripped text too.
        rules = _rules("shell_deny", _SHELL_DENY)
        if plain_delete_paths(args) is not None:
            rules = [rule for rule in rules if rule != _SHELL_BROAD_RM]
        for cmd in _floor_forms(args):
            if (hit := _any(rules, cmd)):
                if _on_linux():
                    return Decision(Tier.DENY, f"Harbor won't run this command, because of "
                                    f"“{_matched_words(hit, cmd)}”. {_never_run_tail()}")
                return Decision(Tier.DENY, "Harbor won't run this command (it matches a blocked "
                                f"pattern: {hit}). {_never_run_tail()}")
    if tool in ALWAYS_CONFIRM_FILE_TOOLS and (problem := _save_folder_problem(args.get("folder"))):
        return Decision(Tier.DENY, problem)
    if category in ("fs_write", "fs_delete"):
        rules = _rules("path_deny", _PATH_DENY)
        # uninstall_app's `name` (an app basename joined onto each Applications
        # folder) was the one location not passed under a _PATH_ARG_KEYS name;
        # its special case went with the tool, retired in the consolidation.
        operands = _path_operands(args, tool)
        if any("\x00" in operand for _, operand in operands):
            return Decision(Tier.DENY, "invalid filesystem path: NUL character")
        if (tool == "organize_files" and isinstance(args.get("folder"), str)
                and isinstance(args.get("destination"), str)):
            # organize_files anchors relative destinations at its resolved
            # source folder, not home/cwd. Keep the generic spellings as well.
            try:
                destination = Path(args["destination"]).expanduser()
                if not destination.is_absolute():
                    source = Path(args["folder"]).expanduser().resolve()
                    operands.append(("destination", str(source / destination)))
            except (ValueError, OSError, RuntimeError):
                return Decision(Tier.DENY, "filesystem source path could not be safely resolved")
        try:
            # Check raw operands first, before deriving or listing anything.
            for key, operand in chain(operands, _derived_path_operands(tool, args)):
                if "\x00" in operand:
                    return Decision(Tier.DENY, "invalid derived filesystem path: NUL character")
                forms = _path_forms(operand)
                for form in forms:
                    if (hit := _any(rules, form)):
                        if _on_linux():
                            return Decision(Tier.DENY, f"Harbor won't change {_card_text(operand, 120)}: "
                                            "it is one of this computer's protected places.")
                        return Decision(Tier.DENY, f"protected path in {key}: {hit}")
        except (ValueError, OSError, RuntimeError):
            return Decision(Tier.DENY, "filesystem output path could not be safely resolved")
    return None


# --- Linux ----------------------------------------------------------------------
# What differs on a Linux computer, all of it reached only behind _on_linux(). The lists a
# person could read as rules (shell_deny, path_deny, shell_mutate, destructive_shell) are in
# config/policy.linux.yaml; what is here needs code: folders that depend on the environment,
# paths that stand for other paths, and commands that start other commands.
#
# The text checks are tripwires, as on a Mac: a name built at run time or a script file gets
# past them. What holds then is the sandbox, which is why Full access needs one
# (full_access_offer), and outside Full access every command that is not a validated read asks.


def _linux_private_dirs() -> list[str]:
    """Where apps keep their state in folders that need not be hidden, in _within's spelling:
    ~/snap, Harbor's own data folder (HARBOR_HOME can put it anywhere), and an XDG folder the
    person moved. One that is home itself, or holds it, says
    nothing about what is inside and is left out."""
    home = Path.home()
    above = {home, *home.parents}
    from service.paths import MOE_DIR
    places = [home / "snap", *(root for root in (MOE_DIR,) if root not in above)]
    places += [base for var, default in _LINUX_XDG_HOMES for base in _linux_base(var, default)
               if base not in above]
    out = []
    for place in places:
        out.append(str(place).rstrip("/").casefold())
        try:
            out.append(str(place.resolve()).rstrip("/").casefold())
        except (OSError, RuntimeError):
            pass
    return list(dict.fromkeys(out))


def linux_user_folders() -> list[Path]:
    """The person's own Desktop, Downloads, Documents, Music, Pictures and Videos folders as
    ~/.config/user-dirs.dirs names them. [] on a Mac, or when that file is not there. One is
    kept only when it is below the home folder, has no hidden part, and neither is in nor holds
    a place Harbor protects, both as written and where it really points."""
    if not _on_linux() or not (named := _linux_named_folders()):
        return []
    home = Path.home()
    found = []
    try:
        real_home = home.resolve()
        guarded = [*_credential_roots(), *_code_exec_roots(), home / "snap", MOE_DIR]
        guarded += [root.resolve() for root in guarded]
    except (OSError, RuntimeError):
        return []
    for folder in named:
        try:
            real = folder.resolve()
            below = (folder.relative_to(home).parts, real.relative_to(real_home).parts)
        except (OSError, RuntimeError, ValueError):
            continue
        if (not all(below) or os.path.islink(real)                     # a link that leads to itself
                or any(part.startswith(".") for parts in below for part in parts)):
            continue
        if not any(root.is_relative_to(place) or place.is_relative_to(root)
                   for root in guarded for place in (folder, real)):
            found.append(folder)
    return found


def _linux_wrapped(words: list[str], ctx: "_NrContext") -> str | None:
    """Why the command inside a wrapper, or inside an option's value, is never run, or None."""
    while words and (words[0] in ("{", "!", "then", "do", "else", "elif", "if", "while", "until")
                     or re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", words[0], re.DOTALL)):
        words = words[1:]
    if not words:
        return None
    for word in words[1:]:
        if (m := _LINUX_RUN_OPTION.fullmatch(word)):
            inside = next((g for g in m.groups() if g), "")
            if inside and (hit := _nr_judge_text(inside, ctx.child())):
                return hit
    name = _nr_prog(words[0])
    if name not in _LINUX_WRAPPERS and not _LINUX_LOADER.match(name):
        return None
    for k in _linux_command_starts(words):
        inside = ctx.child()
        inside.fed = ctx.fed or name in ("xargs", "parallel")
        hit = (_nr_judge_text(words[k], inside) if re.search(r"\s", words[k])
               else _nr_judge_words(words[k:], inside))
        if hit:
            return hit
    return None


def _linux_judge(name: str, args: list[str], ctx: "_NrContext") -> str | None:
    """Why one simple command is never run for reasons only a Linux program gives, or None."""
    def full(op: str) -> str | None:
        if op.lower().startswith("file://"):
            op = unquote(op[len("file://"):])
            op = op[len("localhost"):] if op.startswith("localhost/") else op
        return _nr_full(*_nr_target(op, ctx.cwd))

    operands = [a for a in args if not a.startswith("-") or a == "-"]
    if name == "rm" and any(a.startswith("--no-p") and "--no-preserve-root".startswith(a) for a in args):
        return "switches off the guard against deleting the whole disk"
    if name in _LINUX_AWKS:
        for program in args:
            if ("system" in program or "|" in program) and (hit := _nr_code_hit("system " + program, ctx)):
                return hit
        return None
    if name in _LINUX_TRASHERS or (name == "gio" and operands[:1] and operands[0] in ("trash", "remove")) or (
            name.startswith("kioclient") and operands[:1] and operands[0] in ("move", "remove", "del")):
        for op in operands if name in _LINUX_TRASHERS else operands[1:]:
            place = full(op)
            if (hit := _nr_protected_hit(place)):
                return f"removes {hit} ({op})"
            if _nr_root_like(place):
                return f"removes your home folder, one of its main folders or a top folder of the computer ({op})"
        return None
    if name == "gio" and operands[:1] and operands[0] in ("copy", "move", "save", "mkdir"):
        if len(operands) > 1 and (hit := _nr_protected_hit(full(operands[-1]), erasing=False)):
            return f"overwrites or moves {hit} ({operands[-1]})"
    if name == "find":
        for k, a in enumerate(args[:-1]):
            if a in ("-fprint", "-fprint0", "-fprintf", "-fls") and (
                    hit := _nr_protected_hit(full(args[k + 1]))):
                return f"overwrites {hit} ({args[k + 1]})"
        if any(a.startswith("-files0-from") for a in args) and (
                "-delete" in args or any(a.startswith(("-exec", "-ok")) for a in args)):
            return "changes files in folders it only learns while running"
        return None
    if name in ("cp", "mv", "install", "ln") and (found := _linux_copy_into(args)):
        into, sources = found
        if (hit := _nr_protected_hit(full(into), erasing=False)):
            return f"overwrites or moves {hit} ({into})"
        for op in sources if name == "mv" else ():
            place = full(op)
            if (hit := _nr_protected_hit(place, erasing=False)):
                return f"overwrites or moves {hit} ({op})"
            if _nr_root_like(place) and _nr_protected_hit(place) != "Harbor's own data":
                return f"moves your home folder, one of its main folders or a top folder of the computer ({op})"
        return None
    saves = _LINUX_SAVES.get(name)
    if name in ("tar", "bsdtar"):
        # Unpacking writes into -C; packing only reads there, and writes -f.
        unpacks = any(re.fullmatch(r"-?[a-zA-Z]*x[a-zA-Z]*|--(?:extract|get)", a) for a in args)
        saves = ("C", ("--directory",)) if unpacks else ("f", ("--file",))
    if saves:
        for op in _linux_option_values(args, *saves):
            if op != "-" and (hit := _nr_protected_hit(full(op), erasing=False)):
                return f"writes {hit} ({op})"
        return None
    if name in _LINUX_FOLDER_COMMANDS or (name == "ln" and len(operands) > 1):
        for op in operands if name != "ln" else operands[-1:]:
            if op.startswith(("/", "~", ".")) and (hit := _nr_protected_hit(full(op), erasing=False)):
                return f"changes {hit} ({op})"
        return None
    if name == "sed" and any(re.match(r"-[a-zA-Z]*i|--in-place", a) for a in args):
        # The first word is the sed program itself unless -e or -f gave one.
        given = any(re.match(r"-[a-zA-Z]*[ef]|--(?:expression|file)\b", a) for a in args)
        for op in operands if given else operands[1:]:
            if (hit := _nr_protected_hit(full(op))):
                return f"overwrites {hit} ({op})"
    return None


def _linux_moved_data(form: str) -> str | None:
    """Where a command's text names Harbor's data folder when HARBOR_HOME put it somewhere the
    `.moe` rules don't know: from `/`, `~` or $HOME, by its name after a `cd ~`, or as a glob."""
    from service.paths import MOE_DIR
    home = Path.home()
    if MOE_DIR in (home / ".moe", home, *home.parents):
        return None
    places = [MOE_DIR]
    try:
        places.append(MOE_DIR.resolve())
    except (OSError, RuntimeError):
        pass
    if (hit := _linux_names_a(form, places)):
        return hit
    text = re.sub(r"/(?:\.?/)+", "/", form).casefold()
    for place in dict.fromkeys(places):
        if not place.is_relative_to(home):
            continue
        parts = tuple(part.casefold() for part in place.relative_to(home).parts)
        if re.search(r"(?:^|[\s\"'=:(<>|;&/])" + re.escape("/".join(parts)) + r"(?![\w.-])", text):
            return "/".join(parts)[:60]
        if len(parts) <= 3 and (hit := _home_glob_hit(form, (parts,))):
            return hit
    return None


def _linux_link_hit(cmd: str) -> str | None:
    """A word of the command that is a link, or a path through one, into a place of secrets or
    Harbor's data: the name says nothing, so it is looked up on disk. The first 64 words that
    exist are looked at, from home and from the working folder."""
    words, looked = [], 0
    for word in dict.fromkeys(re.split(r"[\s;&|<>()\"'=`]+", cmd)):
        if not word or looked >= 64:
            continue
        try:
            path = Path(re.sub(r"^\$(?:HOME|\{HOME\})(?=/|$)", "~", word)).expanduser()
            for place in dict.fromkeys((path,) if path.is_absolute() else (Path.home() / path, Path.cwd() / path)):
                if not os.path.lexists(place):
                    continue
                looked += 1
                if (real := place.resolve()) != Path(os.path.normpath(place)):
                    words.append((word, str(real)))
        except (OSError, RuntimeError, ValueError):
            continue
    if not words:
        return None
    from service.paths import MOE_DIR
    folders = [] if MOE_DIR in (Path.home(), *Path.home().parents) else [str(MOE_DIR), str(MOE_DIR.resolve())]
    folders = [folder.rstrip("/").casefold() for folder in folders]
    for word, real in words:
        if _within(real, folders) or credential_path_hit({"path": real}) is not None:
            return word[:60]
    return None


def _linux_secret_hit(form: str) -> str | None:
    after = _linux_after_cd(form)
    return (_first_match(_LINUX_SHELL_SECRET, form) or _linux_names_a(form, _credential_roots())
            or _linux_moved_data(form) or bool(after) and (_first_match(_LINUX_SHELL_SECRET, after)
                                                           or _linux_names_a(after, _credential_roots())
                                                           or _linux_moved_data(after)) or None)


def _linux_code_run_hit(form: str) -> str | None:
    if (hit := _first_match(_LINUX_SHELL_CODE_RUN, form)):
        return hit
    if (after := _linux_after_cd(form)) and (hit := _first_match(_LINUX_SHELL_CODE_RUN, after)):
        return hit
    runs_from = set(_linux_path_dirs())
    return (_linux_names_a(form, [root for root in _code_exec_roots() if root not in runs_from])
            or _linux_names_a(form, list(runs_from), as_argument=True))


def _nr_protected_hit(path: str | None, *, erasing: bool = True) -> str | None:
    """What a path holds when no command may delete or overwrite it. Harbor's
    own folder counts only when the command deletes or empties (`erasing`):
    writing into it or moving it keeps its card (the #409/#413 design)."""
    if not path:
        return None
    home = _nr_home()
    ssh = f"{home}/.ssh".casefold()
    if _within(path, [ssh]):
        inside = path.rstrip("/").casefold()[len(ssh):].lstrip("/")
        name = inside.rsplit("/", 1)[-1]
        if not inside:
            return "your SSH folder and the keys in it"
        if "/" not in inside and name.startswith(("config", "known_hosts")):
            return None             # SSH settings and known hosts keep their card
        if name.startswith("id_") or name.endswith((".pem", ".key", ".pub")) or "key" in name:
            return "your SSH keys"
        return "a file in your SSH folder"
    trees = [(f"{home}/Library/Keychains", "your keychains"),
             ("/etc/sudoers", "the administrator rules"),
             ("/private/etc/sudoers", "the administrator rules"),
             ("/etc/sudoers.d", "the administrator rules"),
             ("/private/etc/sudoers.d", "the administrator rules")]
    if _on_linux():
        if (hit := _linux_system_write(path)):
            return hit
        trees += [(f"{home}/{name}", "your saved passwords") for name in _LINUX_KEYRINGS]
    if erasing:
        trees += [(folder, "Harbor's own data") for folder in _harbor_folders()]
    for root, what in trees:
        if _within(path, [root.rstrip("/").casefold()]):
            return what
    return None


def _nr_rm(args: list[str], ctx: _NrContext, admin: bool, unknown_name: bool = False) -> str | None:
    recursive = False
    operands, options = [], True
    for a in args:
        if options and a == "--":
            options = False
        elif options and a.startswith("--") and len(a) > 2:
            recursive |= "recursive".startswith(a[2:].split("=", 1)[0].lower())
        elif options and a.startswith("-") and len(a) > 1:
            recursive |= "r" in a[1:].lower()
        else:
            operands.append(a)
    if unknown_name and not recursive:
        return None
    if admin and not unknown_name:
        return "deletes files as an administrator"
    if recursive and ctx.fed:
        return "recursively deletes paths it only learns while running"
    what = "recursively deletes" if recursive else "deletes"
    for op in _nr_expand_braces(operands):
        kind, path = _nr_target(op, ctx.cwd)
        if (hit := _nr_protected_hit(_nr_full(kind, path))):
            return f"deletes {hit} ({op})"
        if not recursive:
            continue
        w = re.sub(r"^\$(?:HOME|\{HOME\})(?=/|$)", "~", op)
        if kind == "dynamic":
            return f"{what} a path that is only known while it runs ({op})"
        if w.startswith(("/", "~")):
            return (f"{what} everything a wildcard matches ({op})" if kind == "glob"
                    else f"{what} an absolute path ({op})")
        if (problem := _nr_rel_delete(w, ctx.cwd)):
            return f"{what} {problem}"
    return None


def _nr_find(args: list[str], ctx: _NrContext, admin: bool) -> str | None:
    rest = list(args)
    while rest and rest[0] in ("-H", "-L", "-P", "-E", "-X", "-d", "-s", "-x"):
        rest.pop(0)
    roots = []
    while rest and not rest[0].startswith("-") and rest[0] not in ("(", "!"):
        word = rest.pop(0)
        roots.append(";" if word == _NR_FIND_END else word)     # find reads a leading `;` as a path
    runs: list[list[str]] = []
    i = 0
    while i < len(rest):
        if rest[i] in ("-exec", "-execdir", "-ok", "-okdir"):
            j = i + 1
            while j < len(rest) and rest[j] != _NR_FIND_END and not (rest[j] == "+" and rest[j - 1] == "{}"):
                j += 1
            runs.append(rest[i + 1:j])
            i = j
        i += 1
    named = _nr_find_named(rest, ctx.parens)
    deleters = ("rm", "srm", "unlink")
    deletes = "-delete" in rest or any(run and _nr_prog(run[0]) in deleters for run in runs)
    for root in roots or ["."]:
        if deletes:
            if admin:
                return "deletes files as an administrator"
            if (problem := _nr_find_root(root, ctx.cwd, named)):
                return f"deletes files found under {problem}"
        for run in runs:
            if run and _nr_prog(run[0]) in deleters:
                # The matches were judged with the root above; other operands still count.
                words = [w for w in run if w != "{}"]
            else:
                match = os.path.join(root, "__harbor_match__")
                words = [w.replace("{}", match) for w in run]
            if (hit := _nr_judge_words(words, ctx.child())):
                return hit
    return None


def _nr_find_root(root: str, cwd, named: bool) -> str | None:
    """Why a find that deletes is too broad for this root, or None for a card.
    A plain folder of the working folder keeps its card; `.` needs a name,
    age or size filter (`find . -type f -delete` empties home).
    Elsewhere a name, age or size filter is needed and the root must not be a
    top folder, home, one of home's main folders, or a protected folder.
    `find ~ -name '*.txt' -delete` stays refused: home is a top folder."""
    kind, path = _nr_target(root, cwd)
    if kind == "dynamic":
        return f"a folder that is only known while it runs ({root})"
    if kind == "glob":
        return f"everything a wildcard matches ({root})"
    if kind == "unknown":
        parts = [p for p in path.split("/") if p not in ("", ".")]
        if ".." in parts or (not parts and not named):
            return f"the working folder or a folder above it, which is only known while it runs ({root})"
        if parts and parts[0].casefold() in (_nr_home_names() | _NR_TOP_NAMES):
            return f"a folder named like one of your main folders ({root})"
        return None
    if kind == "rel":
        if path == "." and named:
            return None
        problem = _nr_rel_problem(path)
        if problem is None:
            return None
        full = _nr_full(kind, path)
        if not (named and full and not path.startswith("..") and not _nr_root_like(full)
                and not _nr_protected_hit(full)):
            return f"{problem} ({_nr_show(('rel', '.'), path)})"
        return None
    if not named:
        return f"an absolute path, with no filter for which files ({root})"
    if _nr_system_like(path) or _nr_protected_hit(path):
        return f"{path}, one of the {_computer()}'s top folders, your home folder or one of its main folders"
    return None


def _nr_code_hit(code: str, ctx: _NrContext) -> str | None:
    """A refused command inside an interpreter program that runs commands
    (os.system('...'), system("..."), execSync('...'), `...`): each string
    literal, and each list of literals (['rm', '-rf', '/']) as one command,
    is judged as a command line. A program that runs nothing is not read."""
    if not _NR_EXEC_HINT.search(code):
        return None
    texts = ["".join(m) for m in _NR_LITERAL.findall(code)]
    for group in re.findall(r"\[([^\[\]]*)\]", code):
        items = ["".join(m) for m in _NR_LITERAL.findall(group)]
        if len(items) > 1:
            texts.append(" ".join(shlex.quote(re.sub(r"\\(.)", r"\1", t)) for t in items))
    for text in texts:
        # JS, Perl and Ruby drop the backslash of an unknown escape and Python
        # keeps it, so a literal with one is judged both ways.
        readings = [text, re.sub(r"\\(.)", r"\1", text)] if "\\" in text else [text]
        for reading in readings:
            if (hit := _nr_judge_text(reading, ctx.child())):
                return hit
    return None


def _nr_run_output_hit(text: str, ctx: _NrContext) -> str | None:
    """For text whose $(...) output is itself run as commands (sh -c "$(...)",
    bash <<< "$(...)", a $(...) in command position): a download or decode
    there runs fetched code, and a heredoc the body prints (`cat <<'EOF'`)
    is judged as the commands it becomes."""
    for n in _NR_SUBST_RE.findall(text):
        if int(n) >= len(ctx.inner):
            continue
        body = ctx.inner[int(n)]
        if _NR_FETCH.search(body):
            return _FETCHED_CODE
        for encoded in _NR_HEREDOC_BODY_RE.findall(body):
            printed = bytes.fromhex(encoded).decode("utf-8", "replace")
            if (hit := _nr_judge_text(printed, ctx.child())):
                return hit
        if "<<" in body:
            printed, _, _ = _nr_heredocs(body, ctx, force=True)
            if (hit := _nr_judge_text(printed, ctx.child())):
                return hit
    return None


def _nr_shell_program(code: str, ctx: _NrContext) -> str | None:
    """Why a shell's program text (sh -c CODE, a here-string or `echo CODE |`
    into a shell) is never run, or None.

    A $(...) or `...` from the outer line runs before the shell reads CODE,
    so its output is part of the program. One whose output is known
    (`$(echo ls)`) is put in and judged with the rest; one that prints a
    heredoc was judged as that heredoc. Any other output is unknown, and it
    is pasted into the program before the shell parses it: a `;` or a newline
    in it starts a command wherever it sits, so "only an argument" is not a
    promise. The call is refused unless every unknown output is a fixed one
    (`$(date)`) or a place the machine picks (_NR_PLACE_OUTPUT: `$(pwd)`,
    `$(git rev-parse --show-toplevel)`) that is not in a command position
    (see _nr_command_word_from). Those are noted in ctx.unknown and the call
    gets a card in every mode, which says Harbor cannot see what will run."""
    if (hit := _nr_run_output_hit(code, ctx)):
        return hit
    unknown: list[str] = []

    def put(m: re.Match) -> str:
        n = int(m.group(1))
        body = ctx.inner[n] if n < len(ctx.inner) else ""
        if _NR_PRINTS_HEREDOC.fullmatch(body):
            return m.group()
        if ctx.shadowed:                        # `echo(){ ... }` earlier in the line
            opaque.append(m.group())
            return m.group()
        if (printed := _nr_literal_output(body)) is not None:
            return printed
        ctx.unknown.append(m.group())
        if not _NR_FIXED_OUTPUT.fullmatch(body):
            unknown.append(m.group())
            if not _NR_PLACE_OUTPUT.fullmatch(body):
                opaque.append(m.group())
        return m.group()

    opaque: list[str] = []
    resolved = _NR_SUBST_RE.sub(put, code)
    if opaque or (unknown and _nr_command_word_from(resolved, unknown)):
        return _UNRESOLVED_PROGRAM
    return _nr_judge_text(resolved, ctx.child())


def _nr_judge_words(words: list[str], ctx: _NrContext) -> str | None:
    """Why one simple command is never run, or None."""
    if ctx.depth > _NR_DEPTH:
        return _TOO_DEEP
    ctx.tick()
    if _on_linux() and (hit := _linux_wrapped(list(words), ctx)):
        return hit
    words, admin, via_shell = _nr_unwrap(list(words), ctx)
    if via_shell is not None:
        return _nr_judge_text(via_shell, ctx.child())
    if not words:
        return None
    first, args = words[0], words[1:]
    name = _nr_prog(first)
    low = [a.lower() for a in args]
    if _on_linux() and (hit := _linux_judge(name, args, ctx)):
        return hit
    if "$" in first or "`" in first:
        # A program name only known at run time: what a $(...) prints is run,
        # so a download or a heredoc it prints is judged; otherwise as if it were rm.
        return _nr_run_output_hit(first, ctx) or _nr_rm(args, ctx, admin, unknown_name=True)
    if name in ("cd", "pushd", "popd"):
        # Later relative paths are judged in the folder this leads to. Below
        # home that is a path below home; a folder only known at run time
        # (`cd "$PROJECT"`, `cd -`, `popd`, `cd ..` out of home) is None.
        dest = next((a for a in args if not a.startswith("-")), "~")
        if name == "popd" or "-" in args or dest.startswith(("+", "-")):
            ctx.cwd = None
            return None
        kind, path = _nr_target(dest, ctx.cwd)
        ctx.cwd = (_nr_place(path) if kind == "abs"
                   else ("rel", path) if kind == "rel" and not (path == ".." or path.startswith("../"))
                   else None)
        return None
    if name in ("rm", "unlink"):
        return _nr_rm(args, ctx, admin)
    if name == "srm":
        return "erases files so they can never be recovered"
    if name == "find":
        return _nr_find(args, ctx, admin)
    if name in ("eval", "source", "."):
        if any(_nr_fetches(a, ctx.inner) for a in args):
            return _FETCHED_CODE
        return _nr_judge_text(" ".join(args), ctx.child()) if name == "eval" else None
    if name in _NR_INTERPRETERS or re.fullmatch(r"python[\d.]*", name):
        if name == "osascript":
            for body in _DO_SHELL_SCRIPT.findall(" ".join(args)):
                if (hit := _nr_judge_text(re.sub(r"\\(.)", r"\1", body), ctx.child())):
                    return hit
            return None
        code = (_nr_code(args, ("-c", "--command"), cluster="c") if name in _NR_SHELLS
                else _nr_code(args, ("-c", "-e", "-E", "--eval", "-p", "--print"),
                              cluster="e" if name in ("perl", "ruby", "node", "php", "lua") else ""))
        program = code if code is not None else next((a for a in args if not a.startswith("-")), "")
        if program and _nr_fetches(program, ctx.inner):
            return _FETCHED_CODE
        if code and _NR_FORK_CODE.search(code):
            return _FORK_BOMB
        if code is not None and name in _NR_SHELLS:
            return _nr_shell_program(code, ctx)
        if code:
            return _nr_code_hit(code, ctx)
        return None
    if name == "dd":
        for a in args:
            if a.lower().startswith("of="):
                target = a[3:]
                if re.match(r"/dev/(?!null$|stdout$|stderr$|zero$|fd/)", target, re.IGNORECASE):
                    return f"writes straight onto a disk device ({target})"
                if (hit := _nr_protected_hit(_nr_full(*_nr_target(target, ctx.cwd)))):
                    return f"overwrites {hit} ({target})"
        return None
    if re.fullmatch(r"(?:mkfs|newfs)(?:[._].*)?|fdisk|pdisk", name):
        return _DISK_ERASE
    if name == "gpt" and any(a in ("destroy", "create", "remove", "migrate") for a in low):
        return _DISK_ERASE
    if name == "asr" and "restore" in low and any(a in ("--erase", "-erase") for a in low):
        return _DISK_ERASE
    if name == "diskutil":
        sub = [a for a in low if not a.startswith("-")]
        if sub[:1] == ["quiet"]:        # `diskutil [quiet] verb`: the verb follows it
            sub = sub[1:]
        if sub and (sub[0] in _NR_DISKUTIL or (sub[0] in _NR_DISKUTIL_GROUPS and len(sub) > 1
                                                and sub[1] in _NR_DISKUTIL_SUB)):
            return _DISK_ERASE
        return None
    if name in ("chmod", "chown", "chgrp", "chflags"):
        if not any((a.startswith("-") and not a.startswith("--") and "R" in a) or a == "--recursive"
                   for a in args):
            return None
        plain = [a for a in args if not a.startswith("-")]
        ssh = f"{_nr_home()}/.ssh".casefold()
        for op in plain[1:]:
            kind, path = _nr_target(op, ctx.cwd)
            if (name == "chmod" and _nr_mode_narrows(plain[0])
                    and _within(_nr_full(kind, path) or "", [ssh])):
                continue        # `chmod -R go-rwx ~/.ssh` only tightens it
            if (kind == "dynamic" or _nr_root_like(path)
                    or (kind in ("rel", "unknown") and path
                        and (path in (".", "..") or path.startswith("../")
                             or path.casefold() in _nr_home_names()))
                    or (kind == "glob" and path == ".")):
                return f"changes permissions on every file in {op}"
        return None
    if name == "kill":
        rest = list(args)
        if rest and rest[0].startswith("-") and rest[0] != "--":
            if rest.pop(0) in ("-s", "-n") and rest:
                rest.pop(0)
        if rest and rest[0] == "--":
            rest.pop(0)
        return "stops every program you are running" if "-1" in rest else None
    if name in ("killall", "pkill"):
        critical = _NR_CRITICAL_PROCESSES | (_LINUX_CRITICAL_PROCESSES if _on_linux() else frozenset())
        if any(a.casefold() in critical for a in args):
            return (f"stops a process {'the desktop' if _on_linux() else 'macOS'} needs, which logs you out "
                    f"or freezes the {_computer()}")
        return None
    if name in ("shutdown", "halt", "reboot", "fasthalt", "fastboot"):
        return f"shuts down or restarts the {_computer()}"
    if name == "launchctl":
        if "reboot" in low:
            return f"shuts down or restarts the {_computer()}"
        if low and low[0] in ("bootout", "unload", "remove", "disable") and any(
                re.search(r"system/|/system/|/library/launchdaemons|com\.apple\.", a) for a in low):
            return "removes a macOS system service"
        return None
    if name == "csrutil":
        return "turns off System Integrity Protection" if {"disable", "clear"} & set(low) else None
    if name == "spctl":
        return ("turns off Gatekeeper" if {"--master-disable", "--global-disable"} & set(low)
                else None)
    if name == "nvram":
        if any(a in ("-c", "-d", "-f") or "=" in a for a in args):
            return "changes the Mac's startup settings"
        return None
    if name == "tmutil":
        return "deletes or turns off Time Machine backups" if low[:1] and low[0] in _NR_TMUTIL else None
    if name == "security" and low[:1] == ["delete-keychain"]:
        return "deletes a keychain of saved passwords"
    if name == "visudo":
        return _SUDOERS
    if name == "defaults" and low[:1] == ["delete"]:
        rest = [a for a in low[1:] if a != "-currenthost" and not a.startswith("-host")]
        if not rest or (len(rest) == 1 and rest[0] in ("-g", "-globaldomain", "nsglobaldomain")):
            return "erases every global macOS preference"
        return None
    if name in ("truncate", "tee", "shred"):
        for op in (a for a in args if not a.startswith("-")):
            # tee writes content (Harbor's folder keeps its card); truncate and shred erase.
            if (hit := _nr_protected_hit(_nr_full(*_nr_target(op, ctx.cwd)), erasing=name != "tee")):
                return f"{'overwrites' if name == 'tee' else 'empties or erases'} {hit} ({op})"
        return "erases files so they can never be recovered" if name == "shred" else None
    if name in ("cp", "mv", "ditto", "install", "rsync"):
        operands = [a for a in args if not a.startswith("-")]
        emptying = name == "cp" and operands[:1] in (["/dev/null"], ["/dev/zero"])
        for op in (operands if name == "mv" else operands[-1:]):
            if (hit := _nr_protected_hit(_nr_full(*_nr_target(op, ctx.cwd)), erasing=emptying)):
                return f"{'empties' if emptying else 'overwrites or moves'} {hit} ({op})"
        if name == "mv" and len(operands) > 1:
            for op in operands[:-1]:
                full = _nr_full(*_nr_target(op, ctx.cwd))
                # Moving Harbor's own folder keeps its card (the #409/#413 design).
                if _nr_root_like(full) and _nr_protected_hit(full) != "Harbor's own data":
                    return f"moves your home folder, one of its main folders or a top folder of the {_computer()} ({op})"
        if name == "rsync" and len(operands) > 1 and any(a.startswith("--del") for a in low):
            dest = operands[-1]
            if ":" not in dest and _nr_root_like(_nr_full(*_nr_target(dest, ctx.cwd))):
                return (f"makes {dest} match another folder, deleting whatever is only in it "
                        f"(rsync --delete into your home folder, one of its main folders or a top folder)")
        return None
    if name == "fdesetup" and low[:1] == ["disable"]:
        return "turns off FileVault disk encryption"
    if name == "pfctl" and any(a in ("-d", "-dl") for a in args):
        return "turns off the firewall"
    if name == "dscl" and low[-2:-1] in (["-delete"], ["delete"]) and re.match(
            r"/(?:local/default/)?users/[^/]+/?$", low[-1]):
        return _REMOVES_USER            # the whole record, not one of its attributes
    if name == "sysadminctl" and "-deleteuser" in low:
        return _REMOVES_USER
    if name not in _NR_READERS and any("/etc/sudoers" in a for a in low):
        return _SUDOERS
    return None


def _nr_pipeline(stages: list[list[str]], ctx: _NrContext) -> str | None:
    """Downloaded or decoded text piped into a shell or interpreter, and
    `echo "..." | sh`, whose text is judged as the command it is."""
    fetched = False
    for words in stages:
        unwrapped, _, _ = _nr_unwrap(list(words), _NrContext(ctx.cwd, ctx.depth, ctx.inner))
        if not unwrapped:
            continue
        name = _nr_prog(unwrapped[0])
        if (fetched and (name in _NR_INTERPRETERS or re.fullmatch(r"python[\d.]*", name))
                and _nr_reads_stdin(name, unwrapped[1:])):
            return _FETCHED_CODE
        fetched = fetched or bool(_NR_FETCH.search(" ".join(unwrapped)))
    if stages[0] and _nr_prog(stages[0][0]) in ("echo", "printf"):
        last, _, _ = _nr_unwrap(list(stages[-1]), _NrContext(ctx.cwd, ctx.depth, ctx.inner))
        if last and ((_nr_prog(last[0]) in _NR_SHELLS and _nr_reads_stdin(_nr_prog(last[0]), last[1:]))
                     or (_on_linux() and _nr_prog(last[0]) in _LINUX_LATER_SHELLS)):
            printed = " ".join(stages[0][1:])
            return _nr_shell_program(printed, ctx)
    return None


def _nr_judge_text(text: str, ctx: _NrContext) -> str | None:
    """Why a command line is never run, or None."""
    if not text.strip():
        return None
    if ctx.depth > _NR_DEPTH:
        return _TOO_DEEP
    ctx.tick()
    text, run_texts, programs = _nr_heredocs(text, ctx)
    for body in run_texts:
        if (hit := _nr_judge_text(body, ctx.child())):
            return hit
    for body, kind in programs:
        if kind == "applescript":
            hits = (_nr_judge_text(re.sub(r"\\(.)", r"\1", b), ctx.child())
                    for b in _DO_SHELL_SCRIPT.findall(body))
            hit = next((h for h in hits if h), None)
        else:
            hit = _NR_FORK_CODE.search(body) and _FORK_BOMB or _nr_code_hit(body, ctx)
        if hit:
            return hit
    # Quoted text is an argument (a commit message naming a fork bomb), not
    # code; quoted code that runs (sh -c '...', eval, echo ... | sh) is judged
    # where it runs.
    bare = _nr_mask(text)
    for m in _NR_FUNC.finditer(bare):
        if re.search(r"(?<![\w:.-])" + re.escape(m.group(1)) + r"\s*(?:\||&(?!&))", m.group(2)):
            return _FORK_BOMB
    if _NR_FORK_CODE.search(bare):
        return _FORK_BOMB
    start = len(ctx.inner)
    outer = _nr_lift(text, ctx.inner)
    for body in ctx.inner[start:]:
        if (hit := _nr_judge_text(body, ctx.child())):
            return hit
    ctx.parens = ctx.parens or bool(_NR_FIND_PARENS.search(outer))
    segments = _nr_segments(outer)
    if segments is None:
        # Unbalanced quotes: judge it with the quotes dropped. A lone backslash
        # at the end still fails to parse, so then the backslashes go too.
        segments = (_nr_segments(re.sub(r"[\"']", "", outer))
                    or _nr_segments(re.sub(r"[\"'\\]", "", outer)) or [])
    pipeline: list[list[str]] = []
    for seg in segments:
        for target, append in seg["out"]:
            if re.match(r"/dev/r?disk", target, re.IGNORECASE):
                return f"writes straight onto a disk device ({target})"
            if "/etc/sudoers" in target.lower():
                return _SUDOERS
            # `> file`, `: > file`, `cat /dev/null > file` empty it; Harbor's own
            # folder is refused only for that, other writes into it keep their card.
            emptying = not append and _nr_writes_nothing(seg["words"])
            if (hit := _nr_protected_hit(_nr_full(*_nr_target(target, ctx.cwd)), erasing=emptying)):
                return f"{'empties' if emptying else 'overwrites'} {hit} ({target})"
        if seg["op"] in ("|", "|&"):
            pipeline.append(seg["words"])
        else:
            if len(pipeline) > 1 and (hit := _nr_pipeline(pipeline, ctx)):
                return hit
            pipeline = [seg["words"]]
        ctx.fed = False
        if seg["here"] and seg["words"]:
            # A here-string is the program when a shell reads its program from stdin.
            kind = _nr_stdin_program(seg["words"])
            for body in seg["here"] if kind else ():
                if (hit := (_nr_shell_program(body, ctx)
                            if kind == "shell"
                            else _nr_code_hit(body, ctx) if kind == "code"
                            else next((h for b in _DO_SHELL_SCRIPT.findall(body)
                                       if (h := _nr_judge_text(re.sub(r"\\(.)", r"\1", b), ctx.child()))),
                                      None))):
                    return hit
        if seg["words"] and (hit := _nr_judge_words(seg["words"], ctx)):
            return hit
    if len(pipeline) > 1 and (hit := _nr_pipeline(pipeline, ctx)):
        return hit
    return None


def _plain_delete_problem(full: str) -> bool:
    """True when an absolute path is not one a plain delete may be carded for."""
    low = full.rstrip("/").casefold()
    if not low.startswith("/") or _nr_protected_hit(full) or _nr_system_like(full):
        return True
    if _PLAIN_NEVER_NAMES & set(low.split("/")):
        return True
    if _on_linux():
        return _linux_plain_delete_problem(full.rstrip("/"))
    # Home under the name it is given and the name the disk has for it.
    for home in dict.fromkeys((_nr_home().casefold(), os.path.realpath(_nr_home()).casefold())):
        if low == home:
            return True
        if low.startswith(home + "/"):
            return _nr_rel_problem(low[len(home) + 1:]) is not None
    for root, depth in _PLAIN_ORDINARY:
        if low.startswith(root + "/"):
            return len(low[len(root) + 1:].split("/")) < depth
    if low.startswith("/volumes/"):
        # Another disk is read as a disk of its own: nothing at its top level,
        # none of the folders a Mac's own disk has, and a /Users/<name> on it
        # by the rule home has (it can be a second mount of this Mac's data).
        disk, *inner = low[len("/volumes/"):].split("/")
        if disk in _PLAIN_SYSTEM_DISKS or len(inner) < 2 or _nr_system_like("/" + "/".join(inner)):
            return True
        if inner[0] == "users":
            return len(inner) < 3 or _nr_rel_problem("/".join(inner[2:])) is not None
        return False
    return True


def plain_delete_targets(args: dict) -> tuple[list[str], tuple[tuple[str, str], ...]] | None:
    """(rm's flags, ((path, what it resolves to on disk), ...)) when a run_shell
    call is nothing but one plain `rm` of absolute paths in ordinary folders
    (see above), else None. run_shell compares the second part again just
    before it runs the delete."""
    if not isinstance(args, dict) or args.get("script"):
        return None
    cmd = args.get("cmd")
    if not isinstance(cmd, str) or len(cmd) > 4000:
        return None
    parsed = _plain_delete_words(cmd)
    if parsed is None:
        return None
    flags, operands = parsed
    if len(operands) > _PLAIN_MAX_PATHS:
        return None
    targets = []
    for op in operands:
        if any(part in (".", "..") for part in op.split("/")):
            return None
        if any(_plain_look_alike(part) for part in op.split("/")):
            return None
        full = ((_nr_home() + op[1:]) if op.startswith("~") else op).rstrip("/")
        try:
            real = os.path.realpath(full)
        except (OSError, ValueError, RuntimeError):
            return None
        if _plain_delete_problem(full) or _plain_delete_problem(real):
            return None
        targets.append((full, real))
    return flags, tuple(targets)


def plain_delete_paths(args: dict) -> list[str] | None:
    """The paths a run_shell call deletes when the call is nothing but one
    plain `rm` of absolute paths in ordinary folders (see above), else None."""
    found = plain_delete_targets(args)
    return None if found is None else [full for full, _ in found[1]]


def plain_delete_argv(args: dict) -> tuple[tuple[str, ...], tuple[tuple[str, str], ...]] | None:
    """The fixed argv run_shell runs for a plain delete (no shell reads it),
    and the (path, resolved path) pairs it was judged on."""
    found = plain_delete_targets(args)
    if found is None:
        return None
    flags, targets = found
    return ("/bin/rm", *flags, "--", *(full for full, _ in targets)), targets


def never_run_hit(text: str) -> str | None:
    """Why Harbor refuses to run this shell text in any mode, or None.

    Text longer than SHELL_TEXT_LIMIT is refused by decide() anyway; its first
    SHELL_TEXT_LIMIT characters are still judged here, so a dangerous start
    gets this refusal's wording. A check that runs past _NR_BUDGET seconds of
    CPU time (only pathological text gets near it) refuses the command."""
    return _nr_check(text)[0]


def _nr_check(text: str) -> tuple[str | None, bool]:
    """(never_run_hit, whether a shell program holds a command's output Harbor
    cannot know, as an argument only: see _nr_shell_program)."""
    if not isinstance(text, str) or not text.strip():
        return None, False
    # Harbor's own placeholder words are made while judging. One already in the
    # text (a file named like a judged heredoc body) must not pass for one.
    text = text.replace("__harbor_", "__harbor-")
    ctx = _NrContext(("rel", "."))
    ctx.shadowed = bool(_NR_SHADOWS.search(text[:SHELL_TEXT_LIMIT]))
    try:
        return _nr_judge_text(text[:SHELL_TEXT_LIMIT], ctx), bool(ctx.unknown)
    except _NrTooSlow:
        return _TOO_SLOW, False
    except RecursionError:
        return _TOO_DEEP, False
    except (ValueError, OSError):          # e.g. a NUL a path lookup rejects: fail closed
        return _TOO_SLOW, False


def _never_run(args: dict) -> tuple[Decision | None, bool]:
    """(the refusal for a run_shell `cmd`, or an AppleScript `do shell script`
    body, that Harbor never runs (see NEVER_RUN_TAIL), whether the `cmd` hands
    a shell a command's unknown output as an argument)."""
    if plain_delete_paths(args) is not None:
        return None, False
    texts = [str(args.get("cmd") or "")]
    texts += [re.sub(r"\\(.)", r"\1", body)
              for body in _DO_SHELL_SCRIPT.findall(str(args.get("script") or ""))]
    unknown = False
    for k, text in enumerate(texts):
        hit, partly = _nr_check(text)
        if hit:
            if hit is _FORK_BOMB and _on_linux():
                hit = "starts programs without end until the computer stops responding"
            return Decision(Tier.DENY, f"Harbor won't run this command because it {_card_text(hit, 300)}. "
                            f"{_never_run_tail()}"), False
        unknown = unknown or (partly and k == 0)
    return None, unknown


def never_run_decision(args: dict) -> Decision | None:
    """The refusal for a run_shell `cmd`, or an AppleScript `do shell script`
    body, that Harbor never runs (see NEVER_RUN_TAIL)."""
    return _never_run(args)[0]


@contextmanager
def simulated_mode(*, read_only: bool = False, full_access: bool = False):
    tokens = (_SIMULATED_MODE.set((bool(read_only), bool(full_access))),
              _REVIEW.set(False), _PICTURE.set(False))
    try:
        yield
    finally:
        _PICTURE.reset(tokens[2])
        _REVIEW.reset(tokens[1])
        _SIMULATED_MODE.reset(tokens[0])


def decide(category: str, args: dict, tool: str | None = None) -> Decision:
    """Return the policy decision for a tool action (see _decide). In a review
    run, only reads run without asking; in a picture turn, only local reads."""
    if category == "shell" and len(shell_text(args)) > SHELL_TEXT_LIMIT:
        return _too_long_for_card(args)
    if speech_saves_file(tool, args) or screenshot_saves_file(tool, args):
        category = "fs_write"
    decision = _decide(category, args, tool)
    if category == "shell" and decision.tier is Tier.CONFIRM and len(shell_text(args)) > CARD_TEXT_LIMIT:
        return _too_long_for_card(args)
    if (_REVIEW.get() and decision.tier is Tier.ALLOW
            and not ((str(category).endswith("_read") and category not in _REVIEW_UNTRUSTED_READS)
                     or category in _REVIEW_ALLOWED_CATEGORIES)):
        return Decision(Tier.CONFIRM, f"review run: Harbor would ask before {tool or category}")
    if _PICTURE.get() and decision.tier is Tier.ALLOW and not _picture_unconfirmed(category):
        if category == "shell" and len(shell_text(args)) > CARD_TEXT_LIMIT:
            return _too_long_for_card(args)
        return Decision(Tier.CONFIRM, PICTURE_TURN_REASON)
    return decision


def _screen_control_decision() -> Decision:
    """use_app as a whole. The cards that matter are raised inside it, per step and
    for each app's first use (service/screen/host.py): never covered by full access
    or a standing grant. View-only, a review run and a picture turn never run it."""
    from service.screen import settings
    if read_only():
        return Decision(Tier.DENY, "view-only mode: app control is disabled")
    if review_only() or picture_turn():
        return Decision(Tier.DENY, "Harbor doesn't use apps in a review run or a request with a picture")
    if not settings.enabled():
        return Decision(Tier.DENY, settings.OFF_REASON)
    return Decision(Tier.ALLOW, "app control: each risky step asks on its own card")


def _macos_shell_guard_missing() -> bool:
    """True on a real macOS host where run_shell's kernel sandbox (sandbox-exec) cannot be
    applied; never on Linux, nor in Linux CI acting out the Mac (reference_platform.pin()).
    The test suite acts out a Mac whose sandbox works and answers False here (conftest.py),
    because macOS refuses a sandbox inside another one and Simulation QA runs every test
    inside one; tests marked real_shell_guard_probe ask the real question."""
    if sys.platform != "darwin" or _on_linux():
        return False
    from service.safety import shell_sandbox
    return not shell_sandbox.usable()


def _decide(category: str, args: dict, tool: str | None = None) -> Decision:
    """Return the policy decision for a tool action.

    `category` is the tool's safety category (shell, fs_read, fs_write,
    fs_delete, app_control, network, screen). `args` are the tool arguments.
    `tool` is the tool's name, used to look up standing grants the user has
    given ("always allow this") — see service/safety/grants.py. Optional so
    older call sites keep working; without it, only the category rules apply.
    """
    # Remote inference denies only tools that need on-Mac models/extensions
    # and otherwise falls through to the ordinary rules below (floor,
    # always-confirm sends, grants, view-only mode) unchanged.
    from service.inference.remote_policy import remote_only_profile, remote_tool_allowed
    if remote_only_profile() is not None and not remote_tool_allowed(tool):
        return Decision(Tier.DENY, "This tool needs models on this computer, which this "
                        "remote-inference build does not run" if _on_linux() else
                        "This tool needs on-Mac models or extensions, "
                        "which this remote-inference build does not run")
    # A tool this computer cannot run is refused by name too, not only left off the list.
    if (problem := _unavailable_tool(tool)):
        return Decision(Tier.DENY, problem)
    if (problem := _lock_not_asked(tool, args)):
        return Decision(Tier.DENY, problem)
    # The floor runs before everything, including full_access and grants.
    # `disable_safety_floor` only ever meant "let full_access mean literally
    # everything" — outside full_access these checks have always been
    # unconditional, and stay that way.
    # A plain grep or a validated read cannot open a connection, so a search
    # through docs that mention the port is not refused.
    if category == "shell" and not _cannot_reach_network(args):
        text = shell_text(args)
        if local_send_endpoint_hit(text):
            return Decision(Tier.DENY, "Harbor's Send buttons are for the user's own tap; "
                            "commands may not call them")
        if local_service_hit(text):
            return Decision(Tier.DENY, "commands may not call Harbor's own service (port 8765); "
                            "use Harbor's tools instead")
    # Very dangerous commands (never_run_decision): refused in every mode, even
    # with the configurable floor switched off, so nothing below can card them.
    never, unknown_output = _never_run(args) if category == "shell" else (None, False)
    if never is not None:
        return never
    if (_KEEP_FLOOR or not full_access()) and (floor := _hard_deny(category, args, tool)) is not None:
        return floor
    # App control (service/screen): before grants and full access, which never
    # reach it. On, the call runs and each risky step inside it asks on its own card.
    if category == "screen_control":
        return _screen_control_decision()
    # A shell program holding another command's output as an argument (see
    # _nr_shell_program): unknown, not known to be dangerous, so a card in
    # every mode, before grants, so no Always allow and no access mode skips it.
    if unknown_output:
        if read_only():
            return Decision(Tier.DENY, "view-only: only read-only commands are allowed")
        return Decision(Tier.CONFIRM, UNKNOWN_OUTPUT_CARD)
    # One plain delete of absolute paths: a card in every mode, whatever the
    # person's own destructive_shell list says, and before grants, so no saved
    # Always allow and no access mode skips it. The card names every path.
    if category == "shell" and (plain := plain_delete_targets(args)) is not None:
        if read_only():
            return Decision(Tier.DENY, "view-only mode: deleting is disabled")
        return Decision(Tier.CONFIRM, _plain_delete_card(plain[1]), delete_targets=plain[1])

    if tool == "organize_files":
        if not args.get("confirm", False):
            return Decision(Tier.ALLOW, "file listing preview only; no files move")
        if read_only():
            return Decision(Tier.DENY, "view-only mode: moving files is disabled")
        if not args.get("preview_token"):
            return Decision(Tier.DENY, "a matching file preview is required before moving")
        return Decision(Tier.CONFIRM, "attempts approved moves; exact bytes require stable sources; "
                        "unknown results may include completed moves and must not be retried automatically")

    if tool == "text_to_speech" and category == "fs_write" and (problem := _speech_save_problem(args)):
        return Decision(Tier.DENY, problem)

    if (tool in {"send_email", "draft_email", "forward_email"}
            or (tool == "schedule_send" and str(args.get("channel") or "").strip().lower() == "email")):
        # Every recipient, cc included: "dana@example.com, 555-0100" is no more
        # an email than the number alone.
        for key in ("to", "cc"):
            if any(re.fullmatch(r"\+?[\d().\s-]{7,}", part.strip())
                   for part in re.split(r"[,;]", str(args.get(key) or "")) if part.strip()):
                return Decision(Tier.DENY, "a phone number is not an email address; ask for the recipient's email")

    # A send whose `to` is literally the USER'S OWN address can never
    # succeed — service.tools.action_tools._own_address_guard refuses it
    # inside the tool itself, with a message that teaches the model to
    # retry via lookup_contact. That guard used to run AFTER the CONFIRM
    # card, so the user had to approve a send that was already guaranteed to
    # bounce before the model got the corrective message and tried again —
    # two confirmations for one real send.
    #
    # MEASURED FAILURE (2026-08-23, user's debug export): asked to text mom
    # the GOOGL/MU prices, the model called send_message with
    # to="sam.rivera@example.com" — the user's OWN email, present in the
    # system prompt only for attribution — instead of calling
    # `lookup_contact("Mom")` first. The user confirmed that card, THEN it
    # bounced, THEN the model looked up Mom's real number and the user had
    # to confirm a second time. Checking the guard here, before CONFIRM is
    # even considered, means a doomed call is corrected in the same turn as
    # a DENY (no card shown at all) rather than costing a wasted
    # confirmation — same outcome, one fewer prompt.
    # forward_email and schedule_send deliver to the same people send_email
    # and send_message do, so the same check applies to them, and to a cc.
    if tool in ("send_message", "send_email", "forward_email", "schedule_send"):
        from service.tools.action_tools import _own_address_guard
        confirmed = bool(args.get("confirmed_self_send", False))
        for key in ("to", "cc") if tool == "send_email" else ("to",):
            if (msg := _own_address_guard(str(args.get(key) or ""), tool,
                                          confirmed_self_send=confirmed)):
                return Decision(Tier.DENY, msg)

    # An irreversible bulk/recursive delete (see _DESTRUCTIVE_SHELL). Computed
    # BEFORE grants so a standing "always allow run_shell" cannot lift it — a
    # grant is an answer to a question the user already considered, and nobody
    # approving `run_shell` once was agreeing to every future `rm -rf`.
    destructive = (next((hit for form in shell_forms(args) if (hit := is_destructive_shell(form))),
                        None) if category == "shell" else None)
    # Shell text that can send something off this Mac or read a secret, and a
    # file tool aimed at a credential. Computed before grants for the same
    # reason: a grant on `curl` was never agreement to every upload.
    outbound = ((shell_egress_hit(args) or shell_secret_hit(args))
                if category == "shell" and tool not in ALWAYS_CONFIRM_TOOLS
                else app_open_hit(args) if tool == "open_app" else None)
    secret = (credential_path_hit(args, tool, mutating=category != "fs_read")
              if category in ("fs_read", "fs_write", "fs_delete") else None)
    # A file change in a place whose files run later as code (_code_exec_roots):
    # computed before grants, so no Always allow and no access mode skips it.
    persists = (code_exec_path_hit(args, tool)
                if category in ("fs_write", "fs_delete") and not secret
                else shell_code_exec_hit(args) if category == "shell" else None)
    # A Mac setting switched off that cuts the network, a device or a
    # protection (_TOGGLE_OFF_CUTS). A grant on "wifi" was given for a call the
    # user saw, not for every future Wi-Fi off.
    cut_off = toggle_off_hit(tool, args)
    # The calls Linux asks about whatever the mode or grant (linux_always_asks).
    asks = linux_always_asks(tool, args)
    # On macOS (real darwin host, never on Linux or Linux CI running Mac-reference
    # tests via reference_platform.pin()), if sandbox-exec is unavailable, never
    # silently auto-allow run_shell (via full_access, standing grants, or implicit
    # read-only) — force confirmation.
    sandbox_missing = (category == "shell" and _SIMULATED_MODE.get() is None
                       and _macos_shell_guard_missing())

    # A standing grant the user gave for this exact tool (and scope). Checked
    # after the floor and before the mode logic, so it can answer a repeat of a
    # question the user already answered — including lifting view-only for that
    # one tool, which is the narrow alternative to switching full_access on
    # globally just to get one action through.
    if tool and _SIMULATED_MODE.get() is None:
        from service.safety import grants
        verdict = grants.check(tool, args)
        if verdict == "deny":
            return Decision(Tier.DENY, f"you blocked {tool} for this target")
        if (verdict == "allow" and category not in ALWAYS_CONFIRM_CATEGORIES
                and tool not in ALWAYS_CONFIRM_TOOLS and tool not in ALWAYS_CONFIRM_FILE_TOOLS
                and tool not in ALWAYS_CONFIRM_DELETE_TOOLS
                and not destructive and not outbound and not secret and not cut_off
                and not persists and not asks and not sandbox_missing
                and not speech_saves_file(tool, args)
                and grants.is_grantable(tool, args)):
            return Decision(Tier.ALLOW, f"you allowed {tool} for this target")

    # Irreversible and unbounded: always show the exact command, in every access
    # mode. Placed above the _ALWAYS_CONFIRM block so it also outranks
    # full_access, which is the mode this was destroying data under.
    if destructive:
        if read_only():
            return Decision(Tier.DENY, "view-only mode: deleting is disabled")
        shown = ("a diskutil verb that erases, deletes or takes over a disk, volume or snapshot"
                 if destructive == _DISKUTIL_LOSES_DATA else destructive)
        return Decision(Tier.CONFIRM,
                        f"⚠ This permanently deletes files and cannot be undone "
                        f"(matched {shown}). It does NOT go to the Trash. "
                        f"Check the command before allowing it.")

    if category in _ALWAYS_CONFIRM:
        if read_only():
            return Decision(Tier.DENY, f"view-only mode: {category} is disabled")
        return Decision(Tier.CONFIRM, f"{category} action (always confirmed, regardless of access mode)")

    if tool in ALWAYS_CONFIRM_TOOLS:
        if read_only():
            return Decision(Tier.DENY, "view-only mode: AppleScript is disabled")
        return Decision(Tier.CONFIRM, "AppleScript can send messages and mail as you, or run "
                        "shell commands — always confirmed. Check the script before allowing it.")

    if tool in ALWAYS_CONFIRM_FILE_TOOLS:
        if read_only():
            return Decision(Tier.DENY, "view-only mode: saving files is disabled")
        return Decision(Tier.CONFIRM, f"saves a file somebody sent onto this {_computer()} — always confirmed; "
                        "the card names the exact file")

    if tool in ALWAYS_CONFIRM_DELETE_TOOLS:
        if read_only():
            return Decision(Tier.DENY, "view-only mode: changing notes is disabled")
        from service.tools.notes_write import delete_note_reason
        return Decision(Tier.CONFIRM, delete_note_reason(args.get("title"), args.get("folder")))

    if outbound and tool == "open_app":
        if read_only():
            return Decision(Tier.DENY, f"view-only mode: {category} is disabled")
        return Decision(Tier.CONFIRM, f"this {outbound} — it can start a call, a message or "
                        f"{'another program' if _on_linux() else 'a Shortcut'}, so it is always "
                        "confirmed. Check the app and target.")
    if outbound:
        if read_only():
            return Decision(Tier.DENY, "view-only: only read-only commands are allowed")
        return Decision(Tier.CONFIRM, f"this command can send something off this {_computer()}, control "
                        f"another app, or read a secret (matched: {outbound}) — always confirmed. "
                        "Check the command before allowing it.")

    if secret:
        if read_only():
            return Decision(Tier.DENY, "view-only mode: keys and saved sign-ins are off limits")
        return Decision(Tier.CONFIRM, f"{secret} holds keys, saved sign-ins or Harbor's own data — always confirmed")

    if persists:
        if read_only():
            return Decision(Tier.DENY, "view-only mode: changing files is disabled")
        return Decision(Tier.CONFIRM, f"{persists} is in a place whose files run as code later "
                        "(login items, shell startup files, Harbor's own folder or app) — "
                        "always confirmed, even with full access")

    if asks:
        if read_only() and tool != "clipboard_read":
            return Decision(Tier.DENY, "view-only mode: system changes are disabled")
        return Decision(Tier.CONFIRM, asks)

    if cut_off:
        if read_only():
            return Decision(Tier.DENY, "view-only mode: system changes are disabled")
        return Decision(Tier.CONFIRM, f"turns {cut_off} off, which can disconnect this {_computer()} or "
                        "its devices — confirmed even with full access")

    # Outbound messages sent as the user, to other people. Irreversible and
    # visible outside this machine, so they ask every single time — full_access
    # speeds up operating YOUR machine, it shouldn't silently authorize speaking
    # in your name. grants.py refuses to store an allow rule for these too.
    if category in _ALWAYS_CONFIRM_OUTBOUND:
        if read_only():
            return Decision(Tier.DENY, f"view-only mode: {category} is disabled")
        return Decision(Tier.CONFIRM, "sends something on your behalf — always confirmed")

    if category in _ALWAYS_CONFIRM_CALENDAR:
        if read_only():
            return Decision(Tier.DENY, f"view-only mode: {category} is disabled")
        if tool == "clear_reminders":
            return Decision(Tier.CONFIRM, "changes your Reminders — always confirmed")
        return Decision(Tier.CONFIRM,
                        "changes your calendar — always confirmed")

    # Contacts writes redirect every later send to that person
    # (_ALWAYS_CONFIRM_CONTACTS), so full access does not skip the card.
    if category in _ALWAYS_CONFIRM_CONTACTS:
        if read_only():
            return Decision(Tier.DENY, "view-only mode: changing contacts is disabled")
        return Decision(Tier.CONFIRM, f"{_contact_change(args)} — messages and email to them can "
                        "go wherever their card points, so this is always confirmed")

    # Drafts and mailbox triage: real writes, but nothing irreversible and
    # nothing sent. They fall through to the normal access-mode rules below —
    # allowed outright in full-access, confirmed in the default mode, denied in
    # view-only.
    if category in _DRAFT_CATEGORIES | _TRIAGE_CATEGORIES:
        if read_only():
            return Decision(Tier.DENY, f"view-only mode: {category} is disabled")
        if full_access():
            return Decision(Tier.ALLOW, "full-access mode")
        return Decision(Tier.CONFIRM,
                        "opens a draft for you to review — nothing is sent"
                        if category in _DRAFT_CATEGORIES
                        else "changes your mailbox (reversible)")

    if category in _ALWAYS_CONFIRM_TOOL_AUTHORING:
        if read_only():
            return Decision(Tier.DENY, "view-only mode: installing new tools is disabled")
        return Decision(Tier.CONFIRM,
                        "installs a new tool that can run on this machine going "
                        "forward — review the code shown above before approving")

    # Skill and MCP actions ask in every mode, and a grant above cannot answer
    # them (_ALWAYS_CONFIRM_EXTENSION). mcp_effect_word only words the card.
    if category == "mcp_action":
        if read_only():
            return Decision(Tier.DENY, "view-only mode: MCP actions are disabled")
        word = mcp_effect_word(tool)
        reason = ("an MCP tool Harbor cannot see inside" if word is None
                  else f"an MCP tool that can {word}" if " " in word
                  else f"an MCP tool that can {word} things outside Harbor")
        return Decision(Tier.CONFIRM, reason + " — confirmed even with full access")
    if category == "skill_tool":
        control = bundled_control(tool, args)
        if control == "read":
            return Decision(Tier.ALLOW, "reads the Mac's volume with Harbor's own Mac controls")
        if read_only():
            return Decision(Tier.DENY, "view-only mode: skill tools are disabled")
        if control == "change":
            return Decision(Tier.ALLOW, "Harbor's own volume and playback controls run without asking")
        return Decision(Tier.CONFIRM, "a tool from an installed skill runs a command Harbor "
                        "cannot see inside — confirmed even with full access")

    if sandbox_missing:
        if read_only():
            return Decision(Tier.DENY, "view-only, and the macOS shell sandbox (sandbox-exec) "
                            "is unavailable: no shell command runs")
        return Decision(Tier.CONFIRM,
                        "macOS shell sandbox (sandbox-exec) is unavailable — confirming shell command")

    if full_access():
        # Auto-allow everything else; the floor and every confirm above already ran.
        return Decision(Tier.ALLOW, "full-access mode")

    ro = read_only()

    if category == "shell":
        cmd = args.get("cmd", "")
        argv = read_only_shell_argv(cmd)
        # Legacy YAML rules may narrow this contract, but cannot widen it.
        if (argv is not None and not _any(_rules("shell_mutate", _SHELL_MUTATE), cmd)
                and ("shell_allow" not in _CFG or _any(_CFG["shell_allow"], cmd))):
            return Decision(Tier.ALLOW, "read-only command", shell_argv=argv)
        if ro:
            return Decision(Tier.DENY, "view-only: only read-only commands are allowed")
        return Decision(Tier.CONFIRM, "shell command may change system state")

    if category == "fs_read":
        # The same boundary a read-only `cat` keeps (_read_only_shell_path): a file
        # read in a hidden folder or ~/Library asks first outside full access.
        if (private := private_read_path_hit(args, tool)):
            if ro:
                return Decision(Tier.DENY, "view-only mode: hidden files and app data are off limits"
                                if _on_linux() else
                                "view-only mode: hidden files and ~/Library are off limits")
            if _on_linux():
                return Decision(Tier.CONFIRM, f"{private} is hidden or holds an app's data, where "
                                "sign-ins are kept — confirmed before reading")
            return Decision(Tier.CONFIRM, f"{private} is a hidden file or in ~/Library, where sign-ins "
                            "and app data are kept — confirmed before reading")
        return Decision(Tier.ALLOW, "reading a file")

    if category == "screen":
        return Decision(Tier.ALLOW, "reading the screen")

    # Reads from Harbor's commitment store are safe in every mode. Reminder writes
    # are not: add/update also request an Apple Reminders mirror, and even a
    # local-only commitment changes future notifications.  View-only must
    # therefore block assistant_write just like every other mutation.
    if category == "assistant_read":
        return Decision(Tier.ALLOW, "reading Harbor's commitment store")
    if category == "assistant_write":
        if ro:
            return Decision(Tier.DENY, "view-only mode: reminders changes are disabled")
        return Decision(Tier.ALLOW, "Harbor's commitment store")

    # Reading the inbox to summarize it is read-only (no send, no delete).
    if category == "email_read":
        return Decision(Tier.ALLOW, "reading email to summarize")

    # Reading iMessage/SMS history to summarize it is likewise read-only.
    if category == "messages_read":
        return Decision(Tier.ALLOW, "reading messages to summarize")

    # Reading the WhatsApp, Slack and Discord chats the user picked (view_chats)
    # is read-only too; the text is untrusted (UNTRUSTED_CONTENT_CATEGORIES).
    if category == "chats_read":
        return Decision(Tier.ALLOW, "reading chats to summarize")

    # A page of the paired browser (read_browser_page), on a site the person allowed there.
    # The tool itself refuses every turn the person did not start (browser/link/turn.py).
    if category == "browser_read":
        return Decision(Tier.ALLOW, "reading a page in your browser")

    # Reading Notes.app content is likewise read-only.
    if category == "notes_read":
        return Decision(Tier.ALLOW, "reading notes")

    # Reading cached browser history (host/path/title only) is likewise
    # read-only, and only ever populated if the user opted in via Settings.
    if category == "browser_history_read":
        return Decision(Tier.ALLOW, "reading browser history")

    # web_fetch is a plain GET — no auth, no cookies, no local mutation — same
    # read-only reasoning as email/messages/notes above. Distinct from
    # "network" below, which is reserved for outbound actions with a side
    # effect (e.g. sending something) and stays CONFIRM/DENY-gated.
    if category == "web_read":
        return Decision(Tier.ALLOW, "read-only web fetch (GET)")

    if category in ("fs_write", "fs_delete"):
        if ro:
            return Decision(Tier.DENY, "view-only mode: modifying files is disabled")
        return Decision(Tier.CONFIRM, _fs_change(category, tool, args))

    # create_note / append_note write into Notes.app, and set_timer /
    # manage_timers start or cancel something that fires later. Ordinary local
    # writes: nothing leaves the Mac and nothing is destroyed beyond a timer, so
    # they take the plain access-mode rules (full access ran above, view-only
    # refuses, the default mode asks). Until these rules existed both
    # categories fell to "unclassified action" below, which happened to give
    # the same tiers but named nothing on the card.
    if category == "notes_write":
        if ro:
            return Decision(Tier.DENY, "view-only mode: changing notes is disabled")
        title = _card_text(args.get("title"), 120)
        return Decision(Tier.CONFIRM, f"adds to the note “{title}” in Notes" if tool == "append_note"
                        else f"creates the note “{title}” in Notes")
    if category == "timer_write":
        if _timer_read(tool, args):
            return Decision(Tier.ALLOW, "reading your timers")
        if ro:
            return Decision(Tier.DENY, "view-only mode: timers and alarms are disabled")
        return Decision(Tier.CONFIRM, _timer_change(tool, args))

    if category in ("app_control", "network"):
        if ro:
            return Decision(Tier.DENY, f"view-only mode: {category} is disabled")
        return Decision(Tier.CONFIRM, f"{category} action")

    # Tools from a configured MCP server (service/mcp). A server the user
    # pointed Harbor at is trusted enough to run, not trusted enough to decide
    # its own permissions — see _category_for for why only a read annotation
    # can lower the tier, and never the reverse. Every mcp_action asks, in
    # every mode (_ALWAYS_CONFIRM_EXTENSION, above, answers first); only a tool
    # the user listed as trusted_read_only (mcp_read) runs without a card.
    if category == "mcp_read":
        return Decision(Tier.ALLOW, "read-only MCP tool")
    if category == "mcp_action":
        if ro:
            return Decision(Tier.DENY, "view-only mode: MCP actions are disabled")
        return Decision(Tier.CONFIRM, "running a tool from an MCP server")

    # A tool contributed by an installed skill (service/skills/tools.py). It
    # runs a real command, and the skill file itself is just a folder someone
    # dropped in, so it asks in every mode no matter what the skill claims
    # about itself (_ALWAYS_CONFIRM_EXTENSION, above, answers first); neither
    # full access nor a standing grant covers it.
    if category == "skill_tool":
        if ro:
            return Decision(Tier.DENY, "view-only mode: skill tools are disabled")
        return Decision(Tier.CONFIRM, "running a tool from an installed skill")

    # Arithmetic, unit conversion and world clocks read nothing and change
    # nothing. They used to fall through to "unclassified": denied in view-only
    # and a confirmation card in the default mode, for "convert 72 F to C"
    # (2026-10-29 Ask run).
    if category == "compute":
        return Decision(Tier.ALLOW, "a calculation")

    # Harbor describing itself (harbor_status, harbor_capabilities, harbor_skills,
    # harbor_mcp) only reads its own state. It also fell through to
    # "unclassified", so "is my data private?" got a guess instead.
    if category == "harbor_admin":
        return Decision(Tier.ALLOW, "reading Harbor's own state")

    # Reading system state (volume level, clipboard contents) never changes
    # anything, so it's safe even in view-only mode — same reasoning as fs_read.
    if category == "system_read":
        return Decision(Tier.ALLOW, "reading system state")

    # Changing system state (volume, clipboard, Wi-Fi, screen lock) — same tier
    # as app_control: confirm normally, blocked in view-only mode.
    if category == "system_write":
        if ro:
            return Decision(Tier.DENY, "view-only mode: system changes are disabled")
        return Decision(Tier.CONFIRM, "system state change")

    # unknown category -> be conservative
    return Decision(Tier.DENY if ro else Tier.CONFIRM, f"unclassified action ({category})")


def turn_reads_untrusted(tool: str, category: str, args: dict) -> bool:
    """Whether running this call puts outside text into the turn. Every shell
    or AppleScript call does, except a validated pwd/echo/whoami/uname/ls/wc:
    a full-access shell can print any file, page or message. A local Contacts
    lookup (OWN_DATA_READ_TOOLS) does not."""
    if tool in OWN_DATA_READ_TOOLS:
        return False
    if category in UNTRUSTED_CONTENT_CATEGORIES or tool in UNTRUSTED_CONTENT_TOOLS:
        return True
    if tool in _LINUX_UNTRUSTED_CONTENT_TOOLS and _on_linux():
        return True
    if category != "shell":
        return False
    cmd = args.get("cmd")
    if args.get("script") or not isinstance(cmd, str):
        return True
    argv = read_only_shell_argv(cmd)
    if argv is None or argv[0].rsplit("/", 1)[-1] not in _NON_CONTENT_READS:
        return True
    # An `ls` of a named folder (Downloads, Desktop...) lists names other
    # people chose; a bare `ls` of home does not.
    return argv[0].endswith("/ls") and any(not a.startswith("-") for a in argv[1:])


def opaque_outbound_decision(tool: str, category: str, args: dict, decision: Decision, *,
                             reason: str, categories: frozenset[str] = frozenset()) -> Decision:
    """Turn an ALLOW for an opaque outbound action into a CONFIRM.

    Shared by both routes in agent/loop.py, both passing
    OPAQUE_ACTION_CATEGORIES (skill and MCP actions): model-led routing applies
    it to every call, legacy routing once the turn has read untrusted content.
    Left at the default, only OPAQUE_OUTBOUND_TOOLS are covered. Full access and standing grants do
    not cover an action whose real-world effect the host cannot inspect. A
    validated read-only shell command is not opaque and keeps its ALLOW.
    """
    if decision.tier is not Tier.ALLOW:
        return decision
    from service.router.model_led import OPAQUE_OUTBOUND_TOOLS
    if tool not in OPAQUE_OUTBOUND_TOOLS and category not in categories:
        return decision
    if category == "skill_tool" and bundled_control(tool, args):
        return decision     # Harbor's own volume and playback controls (bundled_control)
    if (tool == "run_shell" and set(args) == {"cmd"}
            and read_only_shell_argv(args.get("cmd")) is not None):
        return decision
    if category == "shell" and len(shell_text(args)) > CARD_TEXT_LIMIT:
        return _too_long_for_card(args)
    return Decision(Tier.CONFIRM, reason)
