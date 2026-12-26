"""Shell parser: simple commands, their writes and their environment."""

import os
import posixpath
import re
from dataclasses import replace

from .script_writes import script_writes
from .shell_data import (
    _ASSIGN,
    _ENV_MAY_SET,
    _ENV_SETTERS,
    _LIMITS,
    _NO_WRITE,
    _PROGRAM_ENV,
    _PROGRAM_ENV_USERS,
    _SED_IN_PLACE,
    UNREAD,
)
from .shell_group import PLAIN_COUNT
from .shell_lex import _group, _lex, _TooBig, closing_tick
from .shell_paths import bash_path
from .shell_sets import _inner
from .shell_tree import SimpleCommand, _flatten, _set_exports, _tree, _unwrap

# a path under a home folder that is not resolved: `$HOME/x`, `${HOME}/x`, `~name/x`, with nothing else to expand
_UNDER_HOME = re.compile(r"(?:\$HOME|\$\{HOME\}|~[\w.-]+)/[^$`]*")


def _under_home(targets):
    """(the `~` targets, the other home folder targets as written). A `$HOME` in single quotes is only letters."""
    home = tuple(t for t, dyn in targets if not dyn and (t == "~" or t.startswith("~/")))
    return home, tuple(t for t, dyn in targets if _UNDER_HOME.fullmatch(t) and dyn == t.startswith("$"))


def _operands(args):
    """Return the non-option arguments, honouring a bare --."""
    out, opts = [], True
    for a in args:
        if opts and a[0] == "--":
            opts = False
        elif not opts or not a[0].startswith("-") or a[0] == "-":
            out.append(a)
    return out


def _write_targets(words):
    """Return the words that the command writes to, by the command's own semantics."""
    if not words:
        return []
    name, args = os.path.basename(words[0][0]), words[1:]
    if name in ("tee", "rm"):
        return _operands(args)
    if name in ("cp", "mv"):
        for k, a in enumerate(args):
            if a[0] == "-t" and k + 1 < len(args):
                return [args[k + 1]]
            if a[0].startswith("--target-directory="):
                return [(a[0].split("=", 1)[1], a[1])]
        ops = _operands(args)
        return ops[-1:] if len(ops) >= 2 else []
    if name == "sed":
        in_place, script, files, k = False, False, [], 0
        while k < len(args):
            a = args[k][0]
            if a == "--in-place" or a.startswith("--in-place="):
                in_place = True
            elif a in ("-e", "-f", "--expression", "--file"):
                script, k = True, k + 1
            elif a.startswith("-") and not a.startswith("--") and len(a) > 1:
                in_place = in_place or bool(_SED_IN_PLACE.match(a))
                script = script or a[1:2] in ("e", "f") and len(a) > 2
            elif a.startswith("--"):
                script = script or a.startswith(("--expression=", "--file="))
            elif script:
                files.append(args[k])
            else:
                script = True
            k += 1
        return files if in_place else []
    return []


def _resolve(target, cwd):
    """Return the absolute path for a write target, or None when it cannot be resolved."""
    text, dyn = target
    if dyn or text.startswith("~") or not text:
        return None
    text = bash_path(text)
    if text.startswith("/"):
        return posixpath.normpath(text)
    if cwd is None:
        return None
    return posixpath.normpath(posixpath.join(cwd, text))


def _substituted(words):
    """The texts of the `$(...)` and backtick substitutions in the values of the leading assignments, and inside an
    arithmetic word (`(( ))`, a `for ((;;))` header, `$[ ]`). Each runs in a subshell, ahead of the command it sits
    in. A substitution in an ordinary argument stays in its word (`echo $(rm x)`), as it always did."""
    out, leading = [], True
    for text, dyn in words:
        if leading and not _ASSIGN.match(text):
            leading = False
        if not dyn:
            continue
        value = text.partition("=")[2] if _ASSIGN.match(text) else text
        if leading and value.startswith("$(") and value.endswith(")") and _group(value, 1) == len(value):
            out.append(value[2:-1])
        elif leading and len(value) > 1 and value[0] == value[-1] == "`" and value.count("`") == 2:
            out.append(value[1:-1])
        elif text.startswith("((") or "$[" in text:
            out.extend(_inner(text))
        elif leading and not PLAIN_COUNT.get():
            # `x="at $(cmd) ago"`: each substitution in a longer value runs too
            out.extend(t for part in getattr(text, "live", ()) for t in _subs(part))
    return out


def _subs(text):
    """The command texts inside the substitutions of one word; an arithmetic `$(( ))` is no command, so only the
    substitutions nested in it are taken."""
    out = []
    for inner in _inner(text):
        if inner.startswith("(") and inner.endswith(")"):
            out.extend(_subs(inner[1:-1]))
        else:
            out.append(inner)
    return out


def _here_subs(body):
    """The command texts of the substitutions in a here-document body whose delimiter is not quoted. Only `$( )` and
    backticks start one there; an escaped `$` or backtick is a letter; inside one, every backslash is still its own."""
    i = 0
    while i < len(body):
        if body[i] == "\\" or body.startswith("$$", i):  # `$$(` is the process id, then a bracket
            i += 2
            continue
        if body[i] == "`":
            end = closing_tick(body, i) + 1
            if not end:
                return
        elif body.startswith("$(", i):
            end = _group(body, i + 1)
        else:
            i += 1
            continue
        yield from _subs(body[i:end])
        i = end


def _parse(command, cwd, groups=(), depth=0):
    """Parse text into simple commands; raises ValueError when it cannot be tokenised."""
    if command == UNREAD:
        raise _TooBig("not read")
    if len(command) > _LIMITS["max_command_chars"] or depth > _LIMITS["max_wrapper_depth"]:
        raise _TooBig("command too long")
    result, cur = [], cwd
    saved, shell_env = [], []
    for seg in _flatten(_tree(_lex(command), 0, "")[0]):
        if seg[0] == "push":
            saved.append((cur, len(result), seg[1]))
            continue
        if seg[0] == "pop":
            outer, start, _ = saved.pop()
            cur = outer if seg[1] == "(" else cur
            targets = [r[2] for r in seg[2] if r[1] and r[2][0] not in _NO_WRITE]
            paths = [_resolve(t, cur) for t in targets]
            if len(result) > start and targets:
                last = result[-1]
                ok = tuple(p for p in paths if p is not None)
                lost = last.unresolved_writes + len(paths) - len(ok)
                home, said = _under_home(targets)
                result[-1] = replace(last, writes=last.writes + ok, unresolved_writes=lost,
                                     home_writes=last.home_writes + home, said_writes=last.said_writes + said)
            continue
        words, redirs, index, length, solo, link, bg = seg
        here = (*groups, *(g[2] for g in saved))
        for inner in _substituted(words):
            # a substitution runs in a subshell, ahead of the command it sits in
            for found in _parse(inner, cur, (*here, "("), depth + 1):
                if len(result) >= _LIMITS["max_segments"]:
                    raise _TooBig("too many commands")
                result.append(replace(found, connector=link if found.connector is None else found.connector,
                                      background=found.background or bg))
        own = []
        words = _unwrap(words, own)
        head = os.path.basename(words[0][0]) if words else ""
        here_env = (*shell_env, *own)
        # an assignment or export sets the variable for every later command of the call, wherever it sits in it
        if not words:
            shell_env += own
        elif head in _ENV_SETTERS:
            shell_env += [w[0] for w in words[1:] if _ASSIGN.match(w[0])]
            # `export -n` unexports: the run may not see what an earlier call exported
            if head == "export" and any(w[0].startswith("-") and "n" in w[0] for w in words[1:]):
                shell_env.append("export=?")
        elif head in _ENV_MAY_SET or (head == "set" and _set_exports(words[1:])):
            shell_env.append(f"{head}=?")
        targets = [r[2] for r in redirs if r[1] and r[2][0] not in _NO_WRITE] + _write_targets(words)
        paths = [_resolve(t, cur) for t in targets]
        writes = tuple(p for p in paths if p is not None)
        stdin = next((r[3][0] for r in reversed(redirs) if len(r) > 3 and r[3]), None)
        named, script_read = script_writes(tuple(w for w, _ in words), stdin)
        scripted = tuple(p for p in (_resolve((n, False), cur) for n in named) if p is not None and p not in writes)
        script_read = script_read and len(scripted) == len(named) and not any(d for _, d in words)
        writes += scripted
        # a program-running variable (RIPGREP_CONFIG_PATH, GIT_EXTERNAL_DIFF, GIT_CONFIG_COUNT, ...) in front of git or
        # rg makes even a read run a program: counted as a write that cannot be resolved, so it is no read-only step
        runs_program = head in _PROGRAM_ENV_USERS and any(_PROGRAM_ENV.match(e.partition("=")[0]) for e in here_env)
        # a ~ target is not resolved here (the session's home may not be this one), but kept as written
        home, said = _under_home(targets)
        # an arithmetic word's substitutions are already opened above, as commands of their own
        subs = tuple(t for text, dyn in (*words, *(r[2] for r in redirs if r[2] is not None))
                     if dyn and not text.startswith("((") and "$[" not in text for t in _subs(text))
        if not PLAIN_COUNT.get():
            subs += tuple(t for r in redirs if len(r) > 3 and len(r[3]) > 1 for t in _here_subs(r[3][1]))
        if words or writes or paths:
            if len(result) >= _LIMITS["max_segments"]:
                raise _TooBig("too many commands")
            result.append(
                SimpleCommand(
                    tuple(w[0] for w in words), cur, writes, len(paths) - len(writes) + runs_program, index, length,
                    link, bg, home, said_writes=said, groups=here, env=here_env, subs=subs[: _LIMITS["max_subs"]],
                    script_writes=scripted, script_read=script_read,
                )
            )
        if words and words[0][0] in ("cd", "pushd", "popd") and solo:
            args = _operands(words[1:])
            tgt = args[0] if args else ("~", False)
            if words[0][0] == "popd" or tgt[1] or tgt[0] in ("-", "") or tgt[0].startswith(("~", "+")):
                cur = None
            elif bash_path(tgt[0]).startswith("/"):
                cur = posixpath.normpath(bash_path(tgt[0]))
            elif cur is not None:
                cur = posixpath.normpath(posixpath.join(cur, tgt[0]))
        if cur is not None and len(cur) > _LIMITS["max_cwd_chars"]:
            cur = None
    return result


def assigned_only(command: str) -> list[str]:
    """The `NAME=value` words of every statement of the text that is nothing but assignments, at any depth."""
    try:
        return [w for seg in _flatten(_tree(_lex(command), 0, "")[0]) if seg[0] not in ("push", "pop")
                and seg[0] and all(_ASSIGN.match(t) for t, _ in seg[0]) for w, _ in seg[0]]
    except (ValueError, RecursionError):
        return []


def parse(command: str, cwd: str) -> list[SimpleCommand]:
    """Split a shell command line into simple commands; never raises. On Windows a drive `cwd` is read as Git Bash
    names it (`C:\\a` is `/c/a`), and every path of the result is in that spelling: see `native_path`."""
    try:
        return _parse(command, bash_path(cwd))
    except Exception:  # noqa: BLE001, S110 - read again below
        pass
    token = PLAIN_COUNT.set(True)  # a text the bash-like scan of its brackets leaves unread may read by plain count
    try:
        return _parse(command, bash_path(cwd))
    except (_TooBig, RecursionError):
        return [SimpleCommand((), None, (), 1, 0, 1, unparsed=True)]
    except Exception:  # noqa: BLE001 - the parser's contract is to never raise
        # the words are a guess from a whitespace split, so the line is marked as not read
        return [SimpleCommand(tuple(str(command).split()), cwd, (), 0, 0, 1, unparsed=True)]
    finally:
        PLAIN_COUNT.reset(token)
