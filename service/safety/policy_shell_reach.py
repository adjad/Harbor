"""Quote-aware shell text reading used by the safety floor (the _nr_* helpers).

Moved verbatim from service/safety/policy.py in 5C.2 (no behaviour change); policy.py re-exports every name here.
"""
from __future__ import annotations

import fnmatch
import os
import re
import shlex
from pathlib import Path
from service.safety.policy_linux import (
    _LINUX_HOME_NAMES,
    _LINUX_LATER_SHELLS,
    _LINUX_PLAIN_ORDINARY,
    _LINUX_ROOTS,
    _LINUX_WRAPPERS,
    _NR_BRACES,
    _NR_BRACE_LIST,
    _NR_DEPTH,
    _NR_FETCH,
    _NR_FIND_END,
    _NR_GNU,
    _NR_HEREDOC,
    _NR_HEREDOC_BODY,
    _NR_HEREDOC_MARK,
    _NR_HEREDOC_MARK_RE,
    _NR_HOME_NAMES,
    _NR_INTERPRETERS,
    _NR_ROOTS,
    _NR_SHELLS,
    _NR_SUBST,
    _NR_SUBST_RE,
    _NR_SYSTEM,
    _NR_TOP_NAMES,
    _NrContext,
    _linux_named_folders,
    _linux_system_write,
    _nr_home,
)
from service.safety.policy_rules import (
    _computer,
    _exact,
    _on_linux,
)


def _linux_plain_delete_problem(full: str) -> bool:
    """_plain_delete_problem's last part. Finding a match here is what earns the card instead of
    the refusal, so every comparison is in exact case."""
    for home in dict.fromkeys((_nr_home(), os.path.realpath(_nr_home()))):
        if full == home:
            return True
        if full.startswith(home + "/"):
            return _nr_rel_problem(full[len(home) + 1:]) is not None
    for root, depth in _LINUX_PLAIN_ORDINARY:
        if full.startswith(root + "/"):
            return len(full[len(root) + 1:].split("/")) < depth
    return True


def _linux_command_starts(words: list[str]):
    """Where, in a wrapper's words, the command it starts may begin. A word after an option may
    be that option's value or the command, so both readings are given: a wrong one only
    judges words that are not a command."""
    own = _LINUX_WRAPPERS.get(_nr_prog(words[0]), 0)
    after_option = False
    for k in range(1, len(words)):
        word = words[k]
        if word.startswith("-") and word != "-":
            after_option = "=" not in word
            continue
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", word, re.DOTALL):
            after_option = False
            continue
        yield k
        if after_option or re.fullmatch(r"[0-9.,:+-]+[smhd%]?|0x[0-9a-fA-F]+", word):
            after_option = False
        elif own > 0:
            own -= 1
        else:
            return


def _nr_close(text: str, start: int) -> int:
    """Index of the `)` closing the `(` just before `start` (quote-aware)."""
    depth, quote, i = 1, None, start
    while i < len(text):
        c = text[i]
        if quote == "'":
            quote = None if c == "'" else quote
        elif c == "\\":
            i += 1
        elif quote == '"':
            quote = None if c == '"' else quote
        elif c in "'\"":
            quote = c
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return len(text)


def _nr_lift(text: str, inner: list[str]) -> str:
    """Replace $(...), `...`, <(...) and >(...) with a placeholder word whose
    number indexes `inner`, where the body is kept for its own check."""
    out, quote, i, n = [], None, 0, len(text)
    while i < n:
        c = text[i]
        if quote == "'":
            out.append(c)
            quote = None if c == "'" else quote
            i += 1
            continue
        if c == "\\" and i + 1 < n:
            out.append(text[i:i + 2])
            i += 2
            continue
        if c == "`":
            j = i + 1
            while j < n and text[j] != "`":
                j += 2 if text[j] == "\\" else 1
            inner.append(text[i + 1:j])
            out.append(_NR_SUBST.format(len(inner) - 1))
            i = j + 1
            continue
        if c in "$<>" and text[i + 1:i + 2] == "(" and (c == "$" or quote is None):
            j = _nr_close(text, i + 2)
            inner.append(text[i + 2:j])
            out.append(_NR_SUBST.format(len(inner) - 1))
            i = j + 1
            continue
        if c == '"':
            quote = None if quote == '"' else '"'
        elif c == "'" and quote is None:
            quote = "'"
        out.append(c)
        i += 1
    return "".join(out)


def _nr_mask(text: str) -> str:
    """`text` with every character inside quotes (not the quotes) replaced by
    "_", same length, so a check can look only at unquoted text. Text whose
    quotes do not balance comes back unchanged."""
    if "'" not in text and '"' not in text:
        return text
    out, quote, i, n = list(text), None, 0, len(text)
    while i < n:
        c = text[i]
        if quote == "'":
            if c == "'":
                quote = None
            else:
                out[i] = "_"
        elif c == "\\" and i + 1 < n:
            if quote:
                out[i] = out[i + 1] = "_"
            i += 1
        elif quote == '"':
            if c == '"':
                quote = None
            else:
                out[i] = "_"
        elif c in "'\"":
            quote = c
        i += 1
    return text if quote else "".join(out)      # unbalanced quotes: nothing is masked


def _nr_at_command_start(out: list[str]) -> bool:
    """Whether what has been copied so far ends where a command starts."""
    tail = "".join(out[-64:]).rstrip(" \t")
    return not tail or tail[-1] in ";&|(\n" or tail.endswith(("then", "do", "else", "{", "!"))


def _nr_arith_end(text: str, i: int) -> int:
    """The index just past the arithmetic starting at text[i] ($[...] or
    ((...)), counting nested brackets; the end of the text if it never closes."""
    opener, closer = ("[", "]") if text.startswith("$[", i) else ("(", ")")
    depth, j, n = 0, i, len(text)
    while j < n:
        if text[j] == opener:
            depth += 1
        elif text[j] == closer:
            depth -= 1
            if depth == 0:
                return j + 1
        elif text[j] == "\n" and opener == "(" and depth <= 1:
            return j                    # `( (a) )` subshells, not arithmetic: stop at the line
        j += 1
    return n


def _nr_drop_fd(out: list[str]) -> None:
    """Remove a file-descriptor number just copied before a redirect (`0<<EOF`)."""
    k = len(out)
    while k and out[k - 1].isdigit() and len(out[k - 1]) == 1:
        k -= 1
    if k < len(out) and (k == 0 or out[k - 1] in (" ", "\t", "\n", ";", "&", "|", "(")):
        del out[k:]


def _nr_expansions(body: str) -> list[str]:
    """The $(...) and `...` commands in an unquoted heredoc body, which the
    shell runs while writing the body out (quotes are literal text there)."""
    found, i, n = [], 0, len(body)
    while i < n:
        if body[i] == "`":
            j = body.find("`", i + 1)
            j = n if j < 0 else j
            found.append(body[i + 1:j])
            i = j + 1
        elif body.startswith("$(", i):
            depth, j = 1, i + 2
            while j < n and depth:
                depth += {"(": 1, ")": -1}.get(body[j], 0)
                j += 1
            found.append(body[i + 2:j - 1 if depth == 0 else j])
            i = j
        else:
            i += 1
    return found


def _nr_stdin_program(words: list[str]) -> str | None:
    """'shell', 'applescript' or 'code' when a simple command runs a program it
    reads from stdin (sh, bash -s, python3 -, osascript ...), else None."""
    unwrapped, _, via = _nr_unwrap(list(words), _NrContext(("rel", "."), deadline=0.0))
    if via is not None or not unwrapped:
        return None
    name = _nr_prog(unwrapped[0])
    if name == "osascript":
        return "applescript" if not [a for a in unwrapped[1:] if not a.startswith("-")] else None
    if _on_linux() and name in _LINUX_LATER_SHELLS:
        return "shell"
    if not (name in _NR_INTERPRETERS or re.fullmatch(r"python[\d.]*", name)):
        return None
    if not _nr_reads_stdin(name, unwrapped[1:]):
        return None
    return "shell" if name in _NR_SHELLS else "code"


def _nr_heredoc_feeds(line: str, marks: list[str]) -> dict[str, str]:
    """For each heredoc mark on one command line, what reads its body when
    that is a program (see _nr_stdin_program): the command the heredoc is on,
    or a later stage of the same pipeline (`cat <<EOF | sh`)."""
    segments = _nr_segments(line)
    if segments is None:                       # cannot tell: judge every body
        return {mark: "shell" for mark in marks}
    feeds: dict[str, str] = {}
    for k, seg in enumerate(segments):
        here = [w for w in seg["words"] if w in marks]
        if not here:
            continue
        stages = [seg]
        for later in segments[k + 1:]:
            if later["op"] not in ("|", "|&"):
                break
            stages.append(later)
        for stage in stages:
            words = [w for w in stage["words"] if not _NR_HEREDOC_MARK_RE.fullmatch(w)]
            if words and (kind := _nr_stdin_program(words)):
                feeds.update(dict.fromkeys(here, kind))
                break
    for mark in marks:
        if not any(mark in seg["words"] for seg in segments):
            feeds[mark] = "shell"
    return feeds


def _nr_heredocs(text: str, ctx: "_NrContext",
                 force: bool = False) -> tuple[str, list[str], list[tuple[str, str]]]:
    """Take comments and heredoc bodies out of a command line: a body is text
    handed to a command, not commands (a commit message saying "halt the
    timer", a Makefile with `rm -rf $(BUILD)`), unless what reads it is a
    shell, which runs it: then it stays in the line and is judged where it
    runs. Returns (the line, commands an unquoted body runs while it is
    written, (program text, 'code' or 'applescript') read by an interpreter).
    With `force` every body is treated as read by a shell: for a $(...) whose
    output is itself run (sh -c "$(cat <<'EOF' ... EOF)")."""
    if "<<" not in text and "#" not in text:
        return text, [], []
    out: list[str] = []
    shell: list[str] = []
    code: list[tuple[str, str]] = []
    pending: list[tuple[str, str, bool, bool]] = []
    frames: list[tuple] = []
    quote, depth, start, arith, marks = None, 0, 0, False, 0
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if quote == "'":
            out.append(c)
            quote = None if c == "'" else quote
            i += 1
            continue
        if c == "\\" and i + 1 < n:
            out.append(text[i:i + 2])
            i += 2
            continue
        if c == '"':
            quote = None if quote == '"' else '"'
            out.append(c)
            i += 1
            continue
        if text.startswith("$[", i) or (quote is None and text.startswith("((", i)
                                         and _nr_at_command_start(out)):
            # Arithmetic ($[...], ((...)) as a command): `1 << 2` is a shift, not a heredoc.
            j = _nr_arith_end(text, i)
            out.append(text[i:j])
            i = j
            continue
        if text.startswith("$(", i):
            frames.append((quote, depth, start, arith))
            quote, depth, arith = None, 0, text.startswith("$((", i)
            out.append("$(")
            i += 2
            start = len(out)
            continue
        if quote == '"':
            out.append(c)
            i += 1
            continue
        if c == "'":
            quote = "'"
        elif c == "(":
            depth += 1
        elif c == ")":
            if depth == 0 and frames:
                quote, depth, start, arith = frames.pop()
                out.append(c)
                i += 1
                continue
            depth = max(depth - 1, 0)
        elif c == "#" and (i == 0 or text[i - 1] in " \t\n;&|("):
            j = text.find("\n", i)
            i = n if j < 0 else j               # a comment never runs: dropped
            continue
        elif text.startswith("<<<", i):
            out.append("<<<")
            i += 3
            continue
        elif text.startswith("<<", i) and not arith and (m := _NR_HEREDOC.match(text, i)):
            delim = next(g for g in (m.group(2), m.group(3), m.group(5)) if g is not None)
            mark = _NR_HEREDOC_MARK.format(marks)
            marks += 1
            _nr_drop_fd(out)
            pending.append((mark, delim, m.group(1) == "-", m.group(5) is None or bool(m.group(4))))
            out.append(f" {mark} ")
            i = m.end()
            continue
        elif c == "\n" and pending:
            ctx.tick()
            out.append("\n")
            i += 1
            since = "".join(out[start:])
            feeds = _nr_heredoc_feeds(since[since.rfind("\n", 0, len(since) - 1) + 1:],
                                      [p[0] for p in pending])
            for mark, delim, strip, quoted in pending:
                rows = []
                while i < n:
                    j = text.find("\n", i)
                    j = n if j < 0 else j
                    row, i = text[i:j], j + 1
                    if (row.lstrip("\t") if strip else row).rstrip("\r") == delim:
                        break
                    rows.append(row)
                i = min(i, n)
                body = "\n".join(rows)
                kind = "shell" if force else feeds.get(mark)
                if kind == "shell":
                    inner, more_shell, more_code = _nr_heredocs(body, ctx, force)
                    out.append(inner + "\n")
                    shell += more_shell
                    code += more_code
                elif kind:
                    code.append((body, kind))
                elif not quoted:
                    shell += _nr_expansions(body)
                if frames and kind != "shell":
                    # Inside $(...) the body may be printed and run by whatever
                    # runs the output (sh -c "$(cat <<'EOF' ...)"): kept, encoded
                    # so its quotes cannot upset the parse, for _nr_run_output_hit.
                    out.append(f" {_NR_HEREDOC_BODY.format(body.encode('utf-8', 'replace').hex())} ")
            pending = []
            continue
        out.append(c)
        i += 1
    return _NR_HEREDOC_MARK_RE.sub(" ", "".join(out)), shell, code


# An operator character that is quoted or backslash-escaped is part of a word.
# The lexer would hand a wholly quoted `'('`, `")"`, `'|'` or `'&'` back as a
# bare token that reads as the operator, which ended the command there and hid
# the words after it from the check. Each one is carried through the lexer as a
# private-use character and put back in the word it belongs to.
_NR_OPERATOR_CHARS = "();<>|&"

_NR_OPERATOR_HOLD = {c: chr(0xF2A0 + k) for k, c in enumerate(_NR_OPERATOR_CHARS)}

_NR_OPERATOR_GONE = chr(0xF2AF)                 # stands where the escaping backslash was

_NR_OPERATOR_BACK = {ord(v): k for k, v in _NR_OPERATOR_HOLD.items()} | {ord(_NR_OPERATOR_GONE): None}

# A stand-in already in the text is an ordinary character to the shell. Left
# in, it would come back as an operator character inside a word, and a word
# that is itself a program (sh -c, eval) would then be split on it.
_NR_OPERATOR_STRAY = re.compile("[\uf2a0-\uf2af]")


def _nr_keep_quoted_operators(text: str, mask: str) -> str:
    """`text`, same length, with each quoted or escaped operator character
    swapped for its stand-in (`mask` is _nr_mask(text))."""
    if not any(c in text for c in _NR_OPERATOR_CHARS):
        return text
    chars, n, i = list(text), len(text), 0
    while i < n:
        c = text[i]
        if c == "\\" and mask[i] == "\\" and i + 1 < n and text[i + 1] in _NR_OPERATOR_HOLD:
            chars[i], chars[i + 1] = _NR_OPERATOR_GONE, _NR_OPERATOR_HOLD[text[i + 1]]
            i += 2
            continue
        if c in _NR_OPERATOR_HOLD and mask[i] != c:
            chars[i] = _NR_OPERATOR_HOLD[c]
        i += 1
    return "".join(chars)


def _nr_segments(text: str) -> list[dict] | None:
    """Simple commands: the operator before each, its words and its output
    redirect targets. None when the quoting does not parse."""
    text = _NR_OPERATOR_STRAY.sub("_", text)
    # find's `-exec ... ;` terminator: an escaped or quoted `;` that is a word
    # of its own. Inside a longer word (`'a';'b'`) the `;` is a real separator.
    text = re.sub(r"(?<!\S)(?:\\;|';'|\";\")(?!\S)", f" {_NR_FIND_END} ", text).replace("\r", "\n")
    mask = _nr_mask(text)
    text = _nr_keep_quoted_operators(text, mask)
    # A file-descriptor number on a redirect (`2>/dev/null`, `0<<<`) is not a word.
    fds = [m.span() for m in re.finditer(r"(?<![^\s;&|()])\d+(?=[<>])", mask)]
    if fds or "\n" in text:
        chars = list(text)
        for a, b in fds:
            chars[a:b] = " " * (b - a)
        # A newline ends a command; inside quotes it is part of a word.
        text = "".join(" ; " if c == "\n" and m == "\n" else c for c, m in zip(chars, mask))
    lexer = shlex.shlex(text, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    lexer.commenters = ""
    segments, current, redirect = [], {"op": "", "words": [], "out": [], "here": []}, None
    try:
        for token in lexer:
            if token and set(token) <= set("();<>|&"):
                if ">" in token:
                    redirect = "append" if ">>" in token else "out"
                elif "<<<" in token:
                    redirect = "here"
                elif "<" in token:
                    redirect = "in"
                else:
                    if current["words"] or current["out"]:
                        segments.append(current)
                    current = {"op": token, "words": [], "out": [], "here": []}
                continue
            token = token.translate(_NR_OPERATOR_BACK)
            if redirect == "here":
                current["here"].append(token)
            elif redirect is not None and redirect != "in":
                current["out"].append((token, redirect == "append"))
            elif redirect is None:
                current["words"].append(token)
            redirect = None
    except ValueError:
        return None
    if current["words"] or current["out"]:
        segments.append(current)
    return segments


def _nr_prog(word: str) -> str:
    name = word.rsplit("/", 1)[-1].lower()
    return name[1:] if name.startswith("g") and name[1:] in _NR_GNU else name   # Homebrew's grm


def _nr_skip_opts(words: list[str], with_arg: str = "", duration: bool = False) -> list[str]:
    """Drop leading options; single letters in `with_arg` take the next word."""
    while words and words[0].startswith("-") and words[0] != "-":
        flag = words.pop(0)
        if flag == "--":
            break
        if len(flag) == 2 and flag[1] in with_arg and words:
            words.pop(0)
    if duration and words and re.fullmatch(r"[\d.]+[smhd]?", words[0]):
        words.pop(0)
    return words


def _nr_unwrap(words: list[str], ctx: _NrContext) -> tuple[list[str], bool, str | None]:
    """(the command inside its wrappers, whether it runs as administrator,
    a command string a wrapper hands to a shell instead)."""
    admin = False
    while words:
        w = words[0]
        name = _nr_prog(w)
        if w in ("{", "}", "!", "then", "do", "else", "elif", "if", "while", "until", "function",
                 "time", "builtin", "nohup", "noglob"):
            words = words[1:]
        elif re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", w):
            words = words[1:]
        elif name == "env":
            rest = words[1:]
            while rest and rest[0].startswith("-") and rest[0] != "-":
                flag = rest.pop(0)
                if flag == "--":
                    break
                if flag in ("-S", "--split-string"):
                    return [], admin, " ".join(rest)
                if flag.startswith("-S"):
                    return [], admin, " ".join([flag[2:], *rest])
                if flag in ("-u", "-P", "-C", "--unset", "--chdir") and rest:
                    rest.pop(0)
            while rest and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", rest[0]):
                rest.pop(0)
            words = rest
        elif name in ("sudo", "doas", "pkexec"):
            admin = True
            words = _nr_skip_opts(words[1:], "ugphCDrtTUR")
        elif name == "su":
            rest = words[1:]
            if "-c" in rest and rest.index("-c") + 1 < len(rest):
                return [], True, rest[rest.index("-c") + 1]
            return [], True, None
        elif name == "nice":
            words = _nr_skip_opts(words[1:], "n")
        elif name in ("command", "exec"):
            if words[1:2] in (["-v"], ["-V"]):
                return [], admin, None              # only looks the name up
            words = _nr_skip_opts(words[1:], "a")
        elif name == "caffeinate":
            words = _nr_skip_opts(words[1:], "tw")
        elif name == "timeout":
            words = _nr_skip_opts(words[1:], "sk", duration=True)
        elif name in ("stdbuf", "arch", "busybox", "unbuffer", "chronic"):
            words = _nr_skip_opts(words[1:])
        elif name == "watch":
            return [], admin, " ".join(_nr_skip_opts(words[1:], "n"))
        elif name == "script":
            # script [-aeFkqr] [-t time] [file [command ...]]; util-linux: -c CMD.
            rest = words[1:]
            while rest and rest[0].startswith("-") and rest[0] != "-":
                flag = rest.pop(0)
                if flag == "--":
                    break
                if flag in ("-c", "--command") and rest:
                    return [], admin, rest[0]
                if flag in ("-t", "-T", "-I", "-O", "-B", "-E", "-m") and rest:
                    rest.pop(0)
            words = rest[1:]
        elif name == "xargs":
            rest, replace = words[1:], None
            while rest and rest[0].startswith("-") and rest[0] != "-":
                flag = rest.pop(0)
                if flag == "--":
                    break
                if flag[:2] in ("-I", "-J"):
                    replace = flag[2:] or (rest.pop(0) if rest else None)
                elif len(flag) == 2 and flag[1] in "LnPsERSda" and rest:
                    rest.pop(0)
            ctx.fed = True
            words = [("$__harbor_stdin__" if replace and replace in r else r) for r in rest] or ["echo"]
        else:
            break
    return words, admin, None


def _nr_target(word: str, cwd) -> tuple[str, str | None]:
    """How a path operand resolves: ("dynamic", None), ("glob", the folder the
    wildcard is in, as below), ("abs", path), ("rel", path below home) or
    ("unknown", the relative path) in a folder only known at run time."""
    w = re.sub(r"^\$(?:HOME|\{HOME\})(?=/|$)", "~", word)
    if "$" in w or "`" in w or "\0" in w:          # a NUL cannot name a real path
        return "dynamic", None
    if re.search(r"[*?\[]", w) or any("," in b or ".." in b for b in _NR_BRACES.findall(w)):
        base = re.split(r"[*?\[{]", w, maxsplit=1)[0]
        head = base[:base.rfind("/") + 1] if "/" in base else ""
        _, folder = _nr_target(head.rstrip("/") or ("/" if head else "."), cwd)
        return "glob", folder
    if w == "~" or w.startswith("~/"):
        return "abs", os.path.normpath(_nr_home() + w[1:])
    if w.startswith("~"):
        return "abs", os.path.normpath(os.path.expanduser(w))
    if w.startswith("/"):
        return "abs", os.path.normpath(w).replace("//", "/") or "/"
    if cwd is None:
        return "unknown", os.path.normpath(w)
    if cwd[0] == "rel":
        return "rel", os.path.normpath(os.path.join(cwd[1], w))
    return "abs", os.path.normpath(os.path.join(cwd[1], w))


def _nr_full(kind: str, path: str | None) -> str | None:
    """An absolute spelling of a resolved operand, for the protected-tree check."""
    if kind == "abs":
        return path
    if kind == "rel" and path and not path.startswith(".."):
        return _nr_home() if path == "." else f"{_nr_home()}/{path}"
    return None


def _nr_home_names() -> frozenset[str]:
    if not _on_linux():
        return _NR_HOME_NAMES
    # The person's own names for them too ("Téléchargements"). More names only refuse more.
    home = Path.home()
    return _NR_HOME_NAMES | _LINUX_HOME_NAMES | {
        folder.name.casefold() for folder in _linux_named_folders() if folder.parent == home}


def _nr_root_like(path: str | None) -> bool:
    if not path:
        return False
    home = _nr_home().casefold()
    p = path.rstrip("/").casefold() or "/"
    if _on_linux() and (p in _LINUX_ROOTS or re.fullmatch(r"/(?:var/)?home/[^/]+", p)):
        return True
    return (p in _NR_ROOTS or p == home or p == f"{home}/library"
            or (p.startswith(home + "/") and p[len(home) + 1:] in _nr_home_names()))


def _nr_rel_problem(rel: str) -> str | None:
    """Why a recursive change to a path below home is too broad, or None.
    A main folder (Documents, Desktop, Library ...) and what sits directly in
    it are refused; a folder deeper down (Desktop/Harbor_Project/build) is not."""
    if rel == ".":
        return "the whole working folder, which is your home folder"
    if rel == ".." or rel.startswith("../"):
        return "a path outside the working folder"
    parts = rel.split("/")
    if parts[0].casefold() in _nr_home_names():
        if len(parts) == 1:
            return "one of your main folders"
        if len(parts) == 2:
            return "a folder directly inside one of your main folders"
    return None


def _nr_expand_braces(words: list[str], limit: int = 64) -> list[str]:
    """Words with {a,b} lists expanded (a list past `limit` words becomes a
    wildcard) and {1..9} ranges spelled as a wildcard."""
    out, todo = [], list(reversed(words))
    while todo:
        w = todo.pop()
        m = _NR_BRACE_LIST.search(w)
        if m is None:
            out.append(re.sub(r"\{[^{}]*\.\.[^{}]*\}", "*", w))
        elif len(out) + len(todo) >= limit:
            out.append(re.sub(r"[{},]", "*", w))      # too many words: judged as a wildcard
        else:
            todo += reversed([w[:m.start()] + alt + w[m.end():] for alt in m.group(1).split(",")])
    return out


def _nr_place(path: str) -> tuple[str, str]:
    """An absolute folder as a working-folder state: below home it is
    ("rel", path below home), so the relative-folder rules apply to it."""
    home = _nr_home()
    p, h = _exact(path.rstrip("/")) or "/", _exact(home)
    if p == h:
        return "rel", "."
    if p.startswith(h + "/"):
        return "rel", path.rstrip("/")[len(home) + 1:]
    return "abs", path


def _nr_show(cwd, rel: str) -> str:
    """How a reason names the folder a relative path resolves to."""
    if cwd is None:
        return rel
    if cwd[0] == "rel":
        path = os.path.normpath(os.path.join(cwd[1], rel))
        return "~" if path == "." else f"~/{path}"
    return os.path.normpath(os.path.join(cwd[1], rel))


def _nr_system_like(path: str | None) -> bool:
    """Root-like, or inside one of macOS's own folders (/usr/local aside)."""
    if not path or _nr_root_like(path):
        return bool(path)
    p = path.rstrip("/").casefold() or "/"
    local = _exact(path.rstrip("/"))            # an exemption: /usr/LOCAL is not it on Linux
    if local == "/usr/local" or local.startswith("/usr/local/"):
        return False
    if _on_linux() and _linux_system_write(path):
        return True
    return any(p == s or p.startswith(s + "/") for s in _NR_SYSTEM)


def _nr_rel_delete(word: str, cwd) -> str | None:
    """Why a recursive delete of a relative `word` (wildcards allowed), run in
    the working folder `cwd`, is too broad, or None for a card. The reason
    names the folder the delete resolves to."""
    wild = re.search(r"[*?\[]", word)
    if wild:
        head = word[:word.rfind("/", 0, wild.start()) + 1]
        pattern = word[len(head):].split("/", 1)[0]
        folder = head.rstrip("/") or "."
        bare = not re.sub(r"\[[^\]]*\]|[*?.]", "", pattern)
        homeish = bare or any(fnmatch.fnmatchcase(name, pattern.casefold()[:200])
                              for name in _nr_home_names())
    else:
        folder, bare, homeish = word, False, False
    parts = [p for p in folder.split("/") if p not in ("", ".")]
    up = ".." in parts
    if cwd is None:
        where = "a folder that is only known while it runs"
        if up or (not wild and not parts):
            return f"the working folder or a folder above it, which is only known while it runs ({word})"
        if parts and parts[0].casefold() in (_nr_home_names() | _NR_TOP_NAMES
                                             | {_nr_home().rsplit("/", 1)[-1].casefold()}):
            return f"a folder named like one of your main folders, in {where} ({word})"
        if wild and not parts and homeish:
            return f"everything in {where} ({word})"
        return None
    shown = _nr_show(cwd, folder)
    if cwd[0] == "rel":
        target = os.path.normpath(os.path.join(cwd[1], folder))
        if target == ".." or target.startswith("../"):
            return f"a path outside your home folder ({word})"
        # `cd build && rm -rf *` is judged as `rm -rf build/*`; in home itself
        # a bare `*`, `.*` or `./*`, or a pattern that can match a main folder
        # (`D*`), is refused.
        if wild and target == ".":
            return f"everything in your home folder ({word})" if homeish else None
        if (problem := _nr_rel_problem(target)):
            if target == ".":
                problem = "your whole home folder"
            return f"{'everything in ' if wild else ''}{problem} ({shown})"
        return None
    base = cwd[1]
    if _nr_system_like(base):
        return f"{'everything in ' if wild else ''}{shown}, inside {base}, one of the {_computer()}'s top or system folders"
    if up:
        return f"{shown}, a path above the working folder {base}"
    if not parts and not wild:
        return f"the whole working folder ({base})"
    if wild and not parts and bare:
        return f"everything in {base}"
    if _nr_system_like(shown):
        return f"{shown}, one of the {_computer()}'s top or system folders"
    return None


def _nr_mode_narrows(mode: str) -> bool:
    """Whether a chmod mode only takes permissions from group and others
    (go-rwx, 700, 600, u+rw,go-rwx), so it can only tighten a folder."""
    if re.fullmatch(r"0?[0-7]00", mode):
        return True
    for clause in mode.split(","):
        m = re.fullmatch(r"([ugoa]*)([-+=])([rwxXst]*)", clause)
        if not m:
            return False
        who, op, perms = m.groups()
        if op == "-" or (who and set(who) == {"u"}) or (op == "=" and not perms and "u" not in who and who):
            continue
        return False
    return True


_NR_FIND_FILTERS = frozenset({"-name", "-iname", "-path", "-ipath", "-wholename", "-iwholename",
                              "-regex", "-iregex", "-mtime", "-mmin", "-atime", "-amin", "-ctime",
                              "-cmin", "-size", "-empty", "-user", "-group", "-perm", "-links",
                              "-inum", "-samefile"})

# find tests and actions that take no operand; every other one is read as
# taking the next word, so `! -fstype -name ...` is not mistaken for a filter.
_NR_FIND_PARENS = re.compile(r"\\[()]|'[()]'|\"[()]\"")

_NR_FIND_NO_OPERAND = frozenset({"-empty", "-delete", "-print", "-print0", "-prune", "-true",
                                 "-false", "-nouser", "-nogroup", "-xdev", "-mount", "-ls",
                                 "-quit", "-follow", "-and", "-a", "-d"})


def _nr_find_named(expr: list[str], parens: bool = True) -> bool:
    """Whether a find expression only matches files a filter picks by name,
    age, size or owner (-type or -mindepth alone still matches everything of
    that kind). With -o / -or / `,` every alternative needs a filter of its
    own, and a negated filter (`-not -name x`, `! -name x`) picks everything
    else, so it is no filter: `-name '*.pyc' -not -path './keep/*'` is
    filtered, `-not -name x` alone is not.

    Escaped or quoted parentheses arrive as plain words and are not worked
    out, so when the text had any (`parens`) the grouping is unknown: then
    only a filter that comes before every
    negation of its alternative counts (`! \\( -name a -name b \\)` has none).
    Without parentheses a negation covers the one test right after it."""
    branch: list[str] = []
    branches = [branch]
    skip = False
    for w in expr:
        if skip:                                # a -exec body: not a filter
            skip = w not in (_NR_FIND_END, "+")
            continue
        if w in ("-exec", "-execdir", "-ok", "-okdir"):
            skip = True
            continue
        if w in ("-o", "-or", ","):
            branch = []
            branches.append(branch)
            continue
        branch.append(w)

    def filtered(words: list[str]) -> bool:
        negated, k = False, 0
        while k < len(words):
            w = words[k]
            k += 1
            if w in ("!", "-not"):
                if parens:
                    return False                # nothing after it counts
                negated = True
                continue
            if not w.startswith("-"):
                continue                        # a stray word: no test
            if not negated and (w in _NR_FIND_FILTERS or w.startswith("-newer")):
                return True
            negated = False                     # the negation covered this test
            if w == "-depth":                   # BSD's `-depth n`, or GNU's bare -depth
                k += 1 if k < len(words) and re.fullmatch(r"[+-]?\d+", words[k]) else 0
            elif w not in _NR_FIND_NO_OPERAND:
                k += 1                          # its operand, even one spelled `-name`
        return False

    return all(filtered(b) for b in branches)


def _nr_fetches(word: str, inner: list[str]) -> bool:
    """Whether a word is a $(...) / <(...) whose body downloads or decodes."""
    return any(int(n) < len(inner) and _NR_FETCH.search(inner[int(n)])
               for n in _NR_SUBST_RE.findall(word))


def _nr_code(args: list[str], flags: tuple[str, ...], cluster: str = "") -> str | None:
    """The program text an interpreter is given (sh -c BODY, perl -e CODE)."""
    for k, a in enumerate(args):
        if a in flags or (cluster and a.startswith("-") and not a.startswith("--") and cluster in a[1:]):
            return next((b for b in args[k + 1:] if not b.startswith("-")), "")
    return None


_UNRESOLVED_PROGRAM = "runs a program it only learns while running, from a command's output"

# A $(...) whose body only prints a heredoc (sh -c "$(cat <<'EOF' ... EOF)"):
# that body was already judged as the program (see _nr_run_output_hit).
_NR_PRINTS_HEREDOC = re.compile(r"\s*cat\s+(?:__harbor_hdb_[0-9a-f]*__\s*)+")


# A $(...) whose output is known from its text: `echo` of plain words.
_NR_LITERAL_ECHO = re.compile(r"[ \tA-Za-z0-9._+@/=:,%-]*")

# A $(...) whose output no text in the command can choose (`$(date)`,
# `$(whoami)`, `$(uname -s)`); not `date +FORMAT`, `pwd` or `hostname`.
_NR_FIXED_OUTPUT = re.compile(r"\s*(?:date|whoami|uname(?:\s+-[amnoprsv]+)*)\s*")

# A $(...) that prints a path or a count the machine picks, not the command's
# own text: the only unknown output a shell program may hold and still get a
# card. Its output is pasted into the program before the shell reads it, like
# any other, so the card says Harbor cannot see what runs.
_NR_PLACE_OUTPUT = re.compile(
    r"\s*(?:pwd(?:\s+-[LP])?|git\s+rev-parse(?:\s+--(?:show-toplevel|show-cdup|git-dir))+|mktemp(?:\s+-d)?"
    r"|brew\s+--prefix(?:\s+[A-Za-z0-9@._+-]+)?|xcode-select\s+(?:-p|--print-path)"
    r"|nproc|sysctl\s+-n\s+hw\.[a-z_.]+|id\s+-u[n]?)\s*")


_NR_KNOWN_NAMES = r"(?:echo|date|whoami|uname|pwd|git|mktemp|brew|xcode-select|nproc|sysctl|id)"

_NR_SHADOWS = re.compile(
    rf"\b{_NR_KNOWN_NAMES}\s*\(\s*\)|\bfunction\s+{_NR_KNOWN_NAMES}\b"
    rf"|\balias\b[^;|&\n]*\b{_NR_KNOWN_NAMES}=|\benable\s+-[a-z]*n|\bunset\s+-f\b")


def _nr_literal_output(body: str) -> str | None:
    """What a $(...) body prints when it is `echo <plain words>`, else None.

    A first word starting with `-` may be an option (`-e` makes echo read
    escapes, and /bin/sh prints `-n` where bash drops it) and zsh expands a
    leading `=word` to a path, so an echo with either prints something this
    text does not show: its output is unknown."""
    if not _NR_LITERAL_ECHO.fullmatch(body):
        return None
    words = body.split()
    if (words[:1] != ["echo"] or words[1:2] and words[1][0] == "-"
            or any(w[0] == "=" for w in words[1:])):
        return None
    return " ".join(words[1:])


def _nr_command_word_from(text: str, marks: list[str], depth: int = 0) -> bool:
    """Whether one of the placeholders `marks` (outer $(...) whose output is
    unknown) can become a command in shell program `text`: it is or is in a
    command word, eval/source's text, a nested shell's or an interpreter's
    program or script, or `echo ... | sh`'s text. A program with a mark and
    a command word only known while it runs (`p=$(x); $p`) counts too. Text
    that does not parse, or holds a heredoc, counts."""
    if not any(m in text for m in marks):
        return False
    if depth > _NR_DEPTH or "<<" in text:
        return True
    segments = _nr_segments(text)
    if segments is None:
        return True
    scratch = _NrContext(None, deadline=0.0)
    pipeline: list[list[str]] = []
    for seg in [*segments, None]:
        if seg is None or seg["op"] not in ("|", "|&"):
            if len(pipeline) > 1 and pipeline[0] and _nr_prog(pipeline[0][0]) in ("echo", "printf"):
                last, _, _ = _nr_unwrap(list(pipeline[-1]), scratch)
                if (last and _nr_prog(last[0]) in _NR_SHELLS
                        and _nr_reads_stdin(_nr_prog(last[0]), last[1:])
                        and _nr_command_word_from(" ".join(pipeline[0][1:]), marks, depth + 1)):
                    return True
            if seg is None:
                break
            pipeline = [seg["words"]]
        else:
            pipeline.append(seg["words"])
        words, _, via = _nr_unwrap(list(seg["words"]), scratch)
        if via is not None:
            if _nr_command_word_from(via, marks, depth + 1):
                return True
            continue
        if not words:
            continue
        first, args = words[0], words[1:]
        if "$" in first or "`" in first:
            return True
        name = _nr_prog(first)
        marked = any(m in a for a in args for m in marks)
        if name in ("eval", "source", ".") and (marked or any("$" in a for a in args)):
            return True
        if name in _NR_SHELLS:
            code = _nr_code(args, ("-c", "--command"), cluster="c")
            if code is not None:
                if _nr_command_word_from(code, marks, depth + 1):
                    return True
            elif _nr_reads_stdin(name, args):
                if any(_nr_command_word_from(h, marks, depth + 1) for h in seg["here"]):
                    return True
            elif marked:
                return True                     # `sh $(x)`: the script's path is output
        elif (name in _NR_INTERPRETERS or re.fullmatch(r"python[\d.]*", name)) and (
                marked or any(m in h for h in seg["here"] for m in marks)):
            return True
    return False


def _nr_reads_stdin(name: str, args: list[str]) -> bool:
    """True when an interpreter takes its program from stdin."""
    for a in args:
        if a in ("-c", "-e", "-E", "-m", "-p", "--command", "--eval"):
            return False
        if name in _NR_SHELLS and a.startswith("-") and not a.startswith("--") and "c" in a[1:]:
            return False
    operands = [a for a in args if not a.startswith("-")]
    return not operands or operands[0] == "-" or "-s" in args


def _nr_writes_nothing(words: list[str]) -> bool:
    """Whether a command's output is empty, so redirecting it empties the file."""
    if not words:
        return True
    name, args = _nr_prog(words[0]), words[1:]
    return (name in (":", "true", "false") or (name == "cat" and args == ["/dev/null"])
            or (name == "echo" and args in (["-n"], ["-n", ""]))
            or (name == "printf" and args in ([""], ["%s", ""])))
