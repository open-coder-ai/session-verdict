"""Static shell-command parser: runners, writes and git subcommands from text, never run."""

import json
import ntpath
import os
import posixpath
import re
from dataclasses import dataclass, replace
from pathlib import Path

_LIMITS = json.loads(Path(__file__).with_name("data").joinpath("shell_limits.json").read_text(encoding="utf-8"))
_RUNNERS = json.loads(Path(__file__).with_name("data").joinpath("runners.json").read_text(encoding="utf-8"))
_PREFIXES = [(tuple(p.split()), topic) for topic, ps in _RUNNERS.items() for p in ps]
# every kind of run the runner table knows
TOPICS = tuple(_RUNNERS)
# make options after which the named target's recipe still runs and a failure still exits non-zero;
# -k and -B can run more recipes than plain make would, but never skip the target's
_MAKE = json.loads(Path(__file__).with_name("data").joinpath("make_options.json").read_text(encoding="utf-8"))
MAKE_KEPT = frozenset(_MAKE["kept"])
# options of mvn and gradle that change nothing about which tests run, so `mvn -B -o clean test` is `mvn clean test`
_ALIASES = _MAKE["aliases"]
_SUBCOMMANDS = _MAKE["subcommand_aliases"]
_INERT = {prog: frozenset(opts) for prog, opts in _MAKE["inert"].items()}
_LAUNCHERS = json.loads(Path(__file__).with_name("data").joinpath("launchers.json").read_text(encoding="utf-8"))
_UNWRAP = json.loads(Path(__file__).with_name("data").joinpath("unwrap.json").read_text(encoding="utf-8"))
# the commands that set variables for the rest of a call, or may (source, eval)
RUN_ENV = json.loads(Path(__file__).with_name("data").joinpath("run_env.json").read_text(encoding="utf-8"))
_ENV_SETTERS = frozenset(RUN_ENV["setters"])
_ENV_MAY_SET = frozenset(RUN_ENV["may_set"])
# the spellings a Windows command may use for a program (`py -3`, `pytest.exe`), as data
_WINDOWS = json.loads(Path(__file__).with_name("data").joinpath("windows_programs.json").read_text(encoding="utf-8"))
_PROGRAM_SUFFIXES = tuple(_WINDOWS["suffixes"])
_PROGRAM_ALIASES = _WINDOWS["aliases"]
_LAUNCHER_SELECTOR = re.compile(_WINDOWS["launcher_selector"] + "$")
_PYTHON = re.compile(r"(?:python|pypy)(\d+)(\.\d+)*$")
_PY_FLAGS = frozenset({"-I", "-O", "-OO", "-B", "-u", "-s", "-S", "-E"})
_ASSIGN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
_SED_IN_PLACE = re.compile(r"-[A-Za-z]*i")
_OPS = ";|&<>()\n"
# the one redirect target that is no write; every other path, /dev/ ones too, is a file the command may write
_NULL = "/dev/null"
_GIT_VALUE_OPTS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path"}
_KEYWORDS = json.loads(Path(__file__).with_name("data").joinpath("shell_keywords.json").read_text(encoding="utf-8"))
_SHELLS = frozenset(_KEYWORDS["shells"])
_REDEFINERS = frozenset(_KEYWORDS["redefiners"])
_SET_COMMANDS = frozenset({"set", "shopt"})
# words that, as a command, can run what the text does not show or change the shell's options (closed world)
_HIDERS = frozenset({"trap", "eval", "source", ".", "builtin", "command", "exec", "read", "enable", "function", "alias"})


def _on_windows(windows: bool | None) -> bool:
    return os.name == "nt" if windows is None else windows


_DRIVE_PATH = re.compile(r"[A-Za-z]:(?:[\\/]|$)")
_BASH_DRIVE = re.compile(r"/([A-Za-z])(?:/|$)")


def bash_path(path: str, windows: bool | None = None) -> str:
    """The Git Bash spelling of a Windows drive path: `C:\\a\\b` and `C:/a/b` become `/c/a/b`. Anything else, and
    every path off Windows, is returned as given: a POSIX shell reads `C:/a` as a relative name."""
    if not isinstance(path, str) or not _on_windows(windows) or not _DRIVE_PATH.match(path):
        return path
    return posixpath.normpath("/" + path[0].lower() + "/" + path[2:].replace("\\", "/").lstrip("/"))


def native_path(path: str, windows: bool | None = None) -> str:
    """The path as Windows names it: `/c/a/b` (Git Bash) and `C:/a/b` become `C:\\a\\b`. Unchanged off Windows."""
    if not isinstance(path, str) or not _on_windows(windows):
        return path
    m = _BASH_DRIVE.match(path)
    if m:
        return ntpath.normpath(m.group(1).upper() + ":\\" + path[m.end():].replace("/", "\\"))
    return ntpath.normpath(path) if _DRIVE_PATH.match(path) else path


def is_absolute(path: str, windows: bool | None = None) -> bool:
    """Whether a path from a transcript or a command names one place: rooted, or a drive path on Windows. A name with
    a drive and no root (`C:a`) and a bare `\\a` are not absolute (3.13 changed what os.path.isabs says of the latter)."""
    if path.startswith("/"):
        return True
    return _on_windows(windows) and (bool(_DRIVE_PATH.match(path)) or path.startswith("\\\\"))


def path_key(path: str, windows: bool | None = None) -> str:
    """The path in the one form two spellings of a place share: normalised, and on Windows in its native spelling and
    case (`os.path.normcase`, which folds case and slashes). Off Windows, `os.path.normpath`."""
    if not _on_windows(windows):
        return os.path.normpath(path)
    return ntpath.normcase(ntpath.normpath(native_path(path, True)))


def _names(path: str) -> list[str]:
    """A Windows path's drive and folder names, as written, from its native spelling."""
    drive, rest = ntpath.splitdrive(ntpath.normpath(native_path(path, True)))
    return [drive, *(n for n in rest.split("\\") if n)]


def under(path: str, root: str, windows: bool | None = None) -> str | None:
    """The `/`-separated path below root when path is strictly below it, else None. A sibling that shares root's name as
    a prefix is outside. On Windows the names compare as `os.path.normcase` folds them, in any spelling of the place."""
    if not _on_windows(windows):
        prefix = root.rstrip("/") + "/"
        return path[len(prefix):] if path.startswith(prefix) else None
    names, base = _names(path), _names(root)
    n = len(base)
    if len(names) <= n or [ntpath.normcase(x) for x in names[:n]] != [ntpath.normcase(x) for x in base]:
        return None
    return "/".join(names[n:])


def same_path(a: str, b: str, windows: bool | None = None) -> bool:
    """Whether two spellings name one place: equal off Windows; equal as `path_key` folds them on it."""
    return a == b if not _on_windows(windows) else path_key(a, True) == path_key(b, True)


def inside(path: str, root: str, windows: bool | None = None) -> bool:
    """Whether path is root or lies below it (see `under`)."""
    if not _on_windows(windows):
        return path == root or under(path, root, False) is not None
    return path_key(path, True) == path_key(root, True) or under(path, root, True) is not None


def program(word: str, windows: bool | None = None) -> str:
    """The program a command word names: its last component; on Windows also in lower case without `.exe`, so
    `C:/Python/python.exe` is `python`, and the `py` launcher is `python` (names are data/windows_programs.json)."""
    if not _on_windows(windows):
        return os.path.basename(word)
    name = ntpath.basename(word)
    lower = name.lower()
    for suffix in _PROGRAM_SUFFIXES:
        if lower.endswith(suffix) and len(lower) > len(suffix):
            lower = lower[: -len(suffix)]
            break
    return _PROGRAM_ALIASES.get(lower, lower)


@dataclass(frozen=True)
class SimpleCommand:
    """One simple command, its writes, its place in a pipeline, its link onward, whether it is backgrounded, its `NAME=value` env."""

    argv: tuple[str, ...]
    cwd: str | None
    writes: tuple[str, ...]
    unresolved_writes: int
    pipeline_index: int
    pipeline_length: int
    connector: str | None = None
    background: bool = False
    home_writes: tuple[str, ...] = ()
    unparsed: bool = False
    groups: tuple[str, ...] = ()
    env: tuple[str, ...] = ()


class _TooBig(ValueError):
    """The command is over a size cap in data/shell_limits.json; it is left unparsed, never read slowly."""


def _group(s, i):
    """Return the index just past the bracketed group whose opener is at s[i]; unterminated runs to the end."""
    depth = 0
    while i < len(s):
        depth += {"(": 1, ")": -1}.get(s[i], 0)
        i += 1
        if depth == 0:
            break
    return i


def _read_word(s, i):
    """Read one shell word at s[i]; return (text, dynamic, quoted, next index). Raises ValueError on a bad quote."""
    out, dyn, quoted, n = [], False, False, len(s)
    while i < n:
        c = s[i]
        if c.isspace() or (c in _OPS and not (c in "<>" and s[i + 1 : i + 2] == "(" and not out)):
            break
        if c == "\\":
            if s[i + 1 : i + 2] not in ("", "\n"):
                out.append(s[i + 1])
                quoted = True
            i += 2
        elif c == "'":
            j = s.find("'", i + 1)
            if j < 0:
                raise ValueError("unbalanced quote")
            out.append(s[i + 1 : j])
            quoted, i = True, j + 1
        elif c == '"':
            quoted, i = True, i + 1
            while i < n and s[i] != '"':
                if s[i] == "\\" and s[i + 1 : i + 2] in ('$', '"', "\\", "`", "\n"):
                    out.append(s[i + 1] if s[i + 1] != "\n" else "")
                    i += 2
                elif s[i : i + 2] == "$(":
                    j = _group(s, i + 1)
                    out.append(s[i:j])
                    dyn, i = True, j
                elif s[i] == "`":
                    j = s.find("`", i + 1)
                    j = n if j < 0 else j + 1
                    out.append(s[i:j])
                    dyn, i = True, j
                else:
                    dyn = dyn or s[i] == "$"
                    out.append(s[i])
                    i += 1
            if i >= n:
                raise ValueError("unbalanced quote")
            i += 1
        elif c in "$<>" and s[i + 1 : i + 2] == "(":
            j = _group(s, i + 1)
            out.append(s[i:j])
            dyn, i = True, j
        elif c == "`":
            j = s.find("`", i + 1)
            j = n if j < 0 else j + 1
            out.append(s[i:j])
            dyn, i = True, j
        else:
            dyn = dyn or c == "$"
            out.append(c)
            i += 1
    return "".join(out), dyn, quoted, i


def _lex(s):
    """Split text into ('w', word), ('op', sep) and ('redir', is_write, target) tokens."""
    toks, i, n, heredocs, ops = [], 0, len(s), [], 0
    while i < n:
        c = s[i]
        if c in "\n&|;":
            ops += 1
            if ops > _LIMITS["max_segments"] * 2:
                raise _TooBig("too many segments")
        if c == "\n":
            toks.append(("op", ";"))
            i += 1
            for delim, strip in heredocs:
                while i < n:
                    j = s.find("\n", i)
                    j = n if j < 0 else j
                    line = s[i:j]
                    i = min(j + 1, n)
                    if (line.lstrip("\t") if strip else line) == delim:
                        break
            heredocs = []
        elif c.isspace():
            i += 1
        elif c == "#":
            j = s.find("\n", i)
            i = n if j < 0 else j
        elif c in "&|;()":
            two = s[i : i + 2]
            if two in ("&&", "||"):
                toks.append(("op", two))
                i += 2
            elif two == "&>":
                i = _redir(s, i + (3 if s[i : i + 3] == "&>>" else 2), toks, True)
            elif two == "|&":
                toks.append(("op", "|"))
                i += 2
            else:
                toks.append(("op", c if c in "|()&" else ";"))
                i += 1
        elif c in "<>" and s[i + 1 : i + 2] != "(":
            if s.startswith("<<<", i):
                i = _redir(s, i + 3, toks, False)
            elif s.startswith("<<", i):
                j = i + 2 + (s[i + 2 : i + 3] == "-")
                while s[j : j + 1] in (" ", "\t"):
                    j += 1
                delim, _, _, j = _read_word(s, j)
                heredocs.append((delim, s[i + 2 : i + 3] == "-"))
                i = j
            elif c == "<":
                i = _redir(s, i + 1, toks, False)
            elif s.startswith(">&", i):
                i = _redir(s, i + 2, toks, True, dup=True)
            else:
                i = _redir(s, i + 1 + (s[i + 1 : i + 2] in (">", "|")), toks, True)
        else:
            text, dyn, quoted, j = _read_word(s, i)
            if j == i:
                j = i + 1
            elif text.isdigit() and not quoted and s[j : j + 1] in ("<", ">"):
                pass
            else:
                toks.append(("w", (text, dyn)))
            i = j
    return toks


def _redir(s, i, toks, is_write, dup=False):
    """Read a redirection target at s[i] and append its token; return the next index."""
    while s[i : i + 1] in (" ", "\t"):
        i += 1
    target = None
    if i < len(s) and s[i] not in "\n;|&()<>":
        text, dyn, _, i = _read_word(s, i)
        target = (text, dyn)
        if dup and (text.isdigit() or text == "-"):
            is_write = False
    toks.append(("redir", is_write and target is not None, target))
    return i


def _tree(toks, i, closer):
    """Build (pipeline stages, operator after them) pairs; a stage is a command or a group. Returns (chains, i)."""
    chains, chain, stage = [], [], {"words": [], "redirs": [], "group": None}

    def end_stage():
        nonlocal stage
        chain.append(stage)
        stage = {"words": [], "redirs": [], "group": None}

    def end_chain(op):
        nonlocal chain
        if len(chain) > 1 or chain[0]["words"] or chain[0]["redirs"] or chain[0]["group"]:
            chains.append((chain, op))
        chain = []

    while i < len(toks):
        kind, val = toks[i][0], toks[i][1]
        i += 1
        if kind == "redir":
            stage["redirs"].append(toks[i - 1])
        elif kind == "w":
            if not stage["words"] and not stage["group"] and val[0] in ("{", "}") and not val[1]:
                if val[0] == "}":
                    if closer == "}":
                        break
                    continue
                inner, i = _tree(toks, i, "}")
                stage["group"] = ("{", inner)
            elif not stage["group"]:
                stage["words"].append(val)
        elif val == "(" and not stage["words"] and not stage["group"]:
            inner, i = _tree(toks, i, ")")
            stage["group"] = ("(", inner)
        elif val == ")" and closer == ")":
            break
        elif val == "|":
            end_stage()
        else:
            end_stage()
            end_chain(val)
    end_stage()
    end_chain(None)
    return chains, i


def _flatten(chains, outer=None, after=None, background=False):
    """Yield (words, redirs, index, length, solo, connector, background) per command and ("push"/"pop", ...) markers."""
    # the operator that ends each chain's and-or list, found once from the right
    enders = [None] * len(chains)
    for n in range(len(chains) - 1, -1, -1):
        enders[n] = enders[n + 1] if n < len(chains) - 1 and chains[n][1] in ("&&", "||") else chains[n][1]
    for n, (chain, op) in enumerate(chains):
        # an & ending the and-or list backgrounds every pipeline in it, and everything inside them
        bg = background or enders[n] == "&"
        # the last chain of a group (or of the line) links through what follows the group (None at the end)
        op = after if n == len(chains) - 1 else op
        for k, stage in enumerate(chain):
            pos = outer if outer and (outer[1] > 1 or len(chain) == 1) else (k, len(chain))
            link = "|" if k < len(chain) - 1 else op
            if stage["group"]:
                kind, inner = stage["group"]
                yield ("push", kind)
                yield from _flatten(inner, pos, link, bg)
                yield ("pop", kind, stage["redirs"])
            else:
                yield (stage["words"], stage["redirs"], pos[0], pos[1], len(chain) == 1, link, bg)


def _unwrap(words, env=None):
    """Drop leading assignments and launchers; a launcher with an option outside its list stays, a run of nothing."""
    s, n, depth = 0, len(words), 0
    while True:
        while s < n and _ASSIGN.match(words[s][0]):
            _note(env, words[s])
            s += 1
        spec = _LAUNCHERS.get(os.path.basename(words[s][0]) if s < n else "")
        if spec is None:
            return words[s:]
        depth += 1
        if depth > _LIMITS["max_wrapper_depth"]:
            raise _TooBig("too many wrappers")
        i = s + 1
        if "subcommand" in spec:
            if n - s < 2 or words[s + 1][0] != spec["subcommand"]:
                return words[s:]
            i = s + 2
        while i < n:
            word = words[i][0]
            if word == "--":
                i += 1
                break
            if spec.get("assignments") and _ASSIGN.match(word):
                _note(env, words[i])
                i += 1
                continue
            if not word.startswith("-"):
                break
            name, eq, _ = word.partition("=")
            arity = spec["options"].get(name)
            if arity is None or (eq and not arity):
                return words[s:]
            i += 1 + (arity and not eq)
        s = i + spec.get("operands", 0)


def _set_exports(args):
    """Whether `set` turns allexport on (`-a`, `-ea`, `-o allexport`), so a later assignment is exported."""
    words = [a[0] for a in args]
    return any(w.startswith("-") and not w.startswith("--") and "a" in w[1:] for w in words) \
        or any(w == "allexport" for w in words)


def _note(env, word):
    """Record a leading `NAME=value` word in env when a list is being kept."""
    if env is not None:
        env.append(word[0])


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
    """The texts of the $(...) and backtick substitutions in the values of the leading assignments."""
    out = []
    for text, dyn in words:
        if not _ASSIGN.match(text):
            break
        value = text.partition("=")[2]
        if dyn and value.startswith("$(") and value.endswith(")"):
            out.append(value[2:-1])
        elif dyn and len(value) > 1 and value[0] == value[-1] == "`":
            out.append(value[1:-1])
    return out


def _parse(command, cwd, groups=(), depth=0):
    """Parse text into simple commands; raises ValueError when it cannot be tokenised."""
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
            targets = [r[2] for r in seg[2] if r[1] and r[2][0] != _NULL]
            paths = [_resolve(t, cur) for t in targets]
            if len(result) > start and targets:
                last = result[-1]
                ok = tuple(p for p in paths if p is not None)
                lost = last.unresolved_writes + len(paths) - len(ok)
                result[-1] = replace(last, writes=last.writes + ok, unresolved_writes=lost)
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
        targets = [r[2] for r in redirs if r[1] and r[2][0] != _NULL] + _write_targets(words)
        paths = [_resolve(t, cur) for t in targets]
        writes = tuple(p for p in paths if p is not None)
        # a ~ target is not resolved here (the session's home may not be this one), but kept as written
        home = tuple(t[0] for t in targets if not t[1] and (t[0] == "~" or t[0].startswith("~/")))
        if words or writes or paths:
            if len(result) >= _LIMITS["max_segments"]:
                raise _TooBig("too many commands")
            result.append(
                SimpleCommand(
                    tuple(w[0] for w in words), cur, writes, len(paths) - len(writes), index, length, link, bg, home,
                    groups=here, env=here_env,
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
    except (ValueError, _TooBig):
        return []


def _inner(text):
    """The texts inside the `$( )`, backtick and `<( )` substitutions of a word."""
    i = 0
    while i < len(text):
        if text[i] == "`":
            j = text.find("`", i + 1)
            j = len(text) if j < 0 else j
            yield text[i + 1 : j]
            i = j + 1
        elif text[i : i + 2] in ("$(", "<(", ">("):
            j = _group(text, i + 1)
            yield text[i + 2 : j - (text[j - 1 : j] == ")")]
            i = j
        else:
            i += 1


def command_sets(command: str, depth: int = 0) -> list[str] | None:
    """What in the text can change the shell's options or hide a command from a reader, in order; None if unreadable.

    The `set` and `shopt` commands at any depth (through `command`, `env`, eval and `bash -c` strings, `$( )`,
    backticks, `<( )`), and the hiders: a command word that holds an expansion, `trap`, `eval`, `source`, `.`,
    `builtin`, `command`, `exec`, `read`, `alias`, `enable`, `function`, a function definition, any shell. A word that
    is only an argument, a quoted string, a comment or a heredoc body counts for nothing.
    """
    if len(command) > _LIMITS["max_command_chars"] or depth > _LIMITS["max_wrapper_depth"]:
        return None
    try:
        toks = _lex(command)
        segs = list(_flatten(_tree(toks, 0, "")[0]))
    except (ValueError, _TooBig):
        return None
    found: list[str] = []
    for seg in segs:
        if seg[0] in ("push", "pop"):
            continue
        words = seg[0]
        for text, dyn in [*words, *(r[2] for r in seg[1] if r[2] is not None)]:
            for inner in _inner(text) if dyn else ():
                sub = command_sets(inner, depth + 1)
                if sub is None:
                    return None
                found += sub
        k = 0
        while k < len(words) and (_ASSIGN.match(words[k][0]) or words[k][0] in _KEYWORDS["leading"]):
            k += 1
        rest = words[k:]
        if not rest:
            continue
        head = os.path.basename(rest[0][0])
        launching = head in _LAUNCHERS or head == "builtin"
        for i in range(len(rest)) if launching else (0,):
            name, shown = os.path.basename(rest[i][0]), " ".join(w[0] for w in rest[i:])[:80]
            if rest[i][1]:
                found.append(shown)  # a command word that is or holds an expansion
            elif name == "eval":
                sub = command_sets(" ".join(w[0] for w in rest[i + 1 :]), depth + 1)
                if sub is None:
                    return None
                found += [*sub, shown]
            elif name in _SHELLS:
                after = rest[i + 1 :]
                c = next((j for j, w in enumerate(after) if w[0].startswith("-") and not w[0].startswith("--")
                          and "c" in w[0][1:]), None)
                if c is not None and c + 1 < len(after):
                    sub = command_sets(after[c + 1][0], depth + 1)
                    if sub is None:
                        return None
                    found += sub
                found.append(shown)
            elif name in _SET_COMMANDS | _REDEFINERS | _HIDERS:
                found.append(shown)
            else:
                continue
            break
    found += [f"{a[1][0]}()" for a, b, c in zip(toks, toks[1:], toks[2:], strict=False)
              if a[0] == "w" and b == ("op", "(") and c == ("op", ")")]
    return found


_FN_DECLARERS = frozenset({"declare", "typeset", "export"})
_FN_OPENERS = frozenset({"then", "do", "else", "{", "!"})


def _definitions(toks: list) -> list[tuple[int, str]]:
    """(token index, name) of each shell function a token list defines or exports."""
    found: list[tuple[int, str]] = []
    for i, tok in enumerate(toks):
        if tok[0] != "w":
            continue
        first = i == 0 or toks[i - 1][0] == "op" or toks[i - 1][1][0] in _FN_OPENERS
        if toks[i + 1 : i + 3] == [("op", "("), ("op", ")")]:
            found.append((i, tok[1][0]))
        elif first and tok[1][0] == "function" and toks[i + 1 : i + 2] and toks[i + 1][0] == "w":
            found.append((i + 1, toks[i + 1][1][0]))
        elif first and tok[1][0] in _FN_DECLARERS:
            k = i + 1
            while k < len(toks) and toks[k][0] == "w":
                k += 1
            words = toks[i + 1 : k]
            if any(w[1][0].startswith("-") and not w[1][0].startswith("--") and "f" in w[1][0][1:] for w in words):
                found += [(i + 1 + n, w[1][0]) for n, w in enumerate(words) if not w[1][0].startswith("-")]
    return found


def function_names(command: str) -> tuple[str, ...]:
    """The names a command line defines or exports as shell functions (`f()`, `function f`, `declare -f f`); never raises."""
    try:
        return tuple(dict.fromkeys(n for _, n in _definitions(_lex(command))))
    except (ValueError, _TooBig):
        return ()


def used_words(command: str) -> frozenset[str]:
    """Every word of a command line as written, launchers and prefixes included, except the names a function definition gives."""
    try:
        toks = _lex(command)
    except (ValueError, _TooBig):
        return frozenset()
    named = {i for i, _ in _definitions(toks)}
    return frozenset(t[1][0] for i, t in enumerate(toks) if t[0] == "w" and i not in named)


def parse(command: str, cwd: str) -> list[SimpleCommand]:
    """Split a shell command line into simple commands; never raises. On Windows a drive `cwd` is read as Git Bash
    names it (`C:\\a` is `/c/a`), and every path of the result is in that spelling: see `native_path`."""
    try:
        return _parse(command, bash_path(cwd))
    except _TooBig:
        return [SimpleCommand((), None, (), 1, 0, 1, unparsed=True)]
    except Exception:  # noqa: BLE001 - the parser's contract is to never raise
        return [SimpleCommand(tuple(str(command).split()), cwd, (), 0, 0, 1)]


def _known(words):
    """Whether the runner table has a prefix of words."""
    return any(words[: len(prefix)] == prefix for prefix, _ in _PREFIXES)


def _interpreter(words: tuple[str, ...]) -> tuple[str, ...]:
    """`python -I -O -W x -X y -mpytest` as `python -m pytest`; the words unchanged when no `-m` follows only such options."""
    rest, i = words[1:], 0
    while i < len(rest):
        w = rest[i]
        if w in _PY_FLAGS:
            i += 1
        elif w in ("-W", "-X"):
            i += 2
        elif w[:2] in ("-W", "-X") and len(w) > 2:
            i += 1
        elif w == "-m":
            return (words[0], *rest[i:])
        elif w.startswith("-m"):
            return (words[0], "-m", w[2:], *rest[i + 1 :])
        else:
            break
    return words


def runner_words(argv: tuple[str, ...]) -> tuple[str, ...]:
    """argv as the runner tables read it: launchers dropped, the program by base name, pythonX.Y as pythonX."""
    try:
        argv = tuple(w for w, _ in _unwrap([(a, False) for a in argv]))
    except _TooBig:
        return ()
    if not argv:
        return ()
    prog = program(argv[0])
    m = _PYTHON.match(prog)
    prog = _ALIASES.get(prog, prog)
    rest = argv[1:]
    # the `py` launcher takes a version selector (`py -3 -m pytest`) that is no interpreter option
    if _on_windows(None) and ntpath.splitext(ntpath.basename(argv[0]).lower())[0] == "py" and rest \
            and _LAUNCHER_SELECTOR.match(rest[0]):
        rest = rest[1:]
    words = ("python" + m.group(1) if m else "python" if prog == "pypy" else prog, *rest)
    if len(words) > 1 and words[1] in _SUBCOMMANDS.get(words[0], {}):
        words = (words[0], _SUBCOMMANDS[words[0]][words[1]], *words[2:])
    if words[0] in ("python", "python2", "python3"):
        words = _interpreter(words)
    # `npm run-script test` is `npm run test`
    if words[0] == "npm" and words[1:2] == ("run-script",):
        words = ("npm", "run", *words[2:])
    if words[0] in _INERT:
        words = (words[0], *(a for a in words[1:] if a not in _INERT[words[0]]))
    # `cargo +nightly test` is `cargo test +nightly`: the toolchain is an option of the run, read as one
    if words[0] == "cargo" and len(words) > 2 and words[1].startswith("+") and len(words[1]) > 1:
        words = (words[0], words[2], words[1], *words[3:])
    # `python -m mypy` is the program `mypy` when only the bare program is in the runner table
    if words[0].startswith("python") and len(words) > 2 and words[1] == "-m" and not _known(words) and _known(words[2:]):
        return words[2:]
    return words


def launched(argv: tuple[str, ...]) -> tuple[str, tuple[str, ...]] | None:
    """(the first launcher option off its list, the runner argv behind it) when a launcher's option hides a run; else None."""
    spec = _LAUNCHERS.get(program(argv[0])) if argv else None
    if spec is None:
        return None
    for k in range(1, len(argv)):
        if runner_topic(argv[k:]) is not None:
            for word in argv[1:k]:
                name, eq, _ = word.partition("=")
                if word.startswith("-") and (name not in spec["options"] or (eq and not spec["options"][name])):
                    return word, argv[k:]
            return None
    return None


def runner_name(argv: tuple[str, ...]) -> tuple[str, ...] | None:
    """The runner-table words argv starts with (`make` options dropped), else None."""
    argv = runner_words(argv)
    if not argv:
        return None
    prog = argv[0]
    args = tuple(argv[1:])
    if prog == _MAKE["program"]:
        args = tuple(a for a in args if a not in MAKE_KEPT)
    norm = (prog,) + args
    return next((prefix for prefix, _ in _PREFIXES if norm[: len(prefix)] == prefix), None)


def runner_topic(argv: tuple[str, ...]) -> str | None:
    """Return test, lint, typecheck or build when argv starts with a known runner, else None."""
    prefix = runner_name(argv)
    return None if prefix is None else next(topic for p, topic in _PREFIXES if p == prefix)


def git_subcommand(argv: tuple[str, ...]) -> str | None:
    """Return the git subcommand of argv, skipping global options, else None."""
    if not argv or os.path.basename(argv[0]) != "git":
        return None
    i = 1
    while i < len(argv):
        a = argv[i]
        if not a.startswith("-"):
            return a
        i += 2 if a in _GIT_VALUE_OPTS else 1
    return None


@dataclass(frozen=True)
class Unwrapped:
    """One command of a line with the shells, `eval` and `xargs` around it opened.

    via names the wrappers it sits inside, outermost first (`bash -c`, `eval`, `xargs`); dynamic: a word that names the
    program is or holds an expansion, so the program is not known; unreadable: why a wrapper's inner text could not be
    read (the command is then the wrapper itself); stdin_args: the command's last arguments come from standard input;
    settled: the line exiting 0 shows this command succeeded; final: the line's exit status is this command's own.
    """

    command: SimpleCommand
    via: tuple[str, ...] = ()
    dynamic: bool = False
    unreadable: str | None = None
    stdin_args: bool = False
    settled: bool = False
    final: bool = False


def _expansion(word: str) -> bool:
    """Whether a word holds a `$`, a backtick or a process substitution, so its value is not the text."""
    return "$" in word or "`" in word or word.startswith(("<(", ">("))


def _shell_text(argv: tuple[str, ...]) -> str | None:
    """The text a shell runs with `-c` (`bash -c STR`, `sh -lc STR`, `bash -o pipefail -c STR`), else None."""
    i = 1
    while i < len(argv):
        a = argv[i]
        if a == "--" or not a.startswith(("-", "+")) or len(a) < 2:
            return None
        if a.startswith("--"):
            i += 2 if a in _UNWRAP["shell_value_options"] else 1
        elif a[0] == "-" and "c" in a[1:]:
            return argv[i + 1] if i + 1 < len(argv) else None
        else:
            i += 2 if a in _UNWRAP["shell_value_options"] else 1
    return None


def _xargs_command(argv: tuple[str, ...]) -> tuple[str, ...] | str:
    """The command words after `xargs` and its options; a text naming the option when one is not known."""
    i = 1
    while i < len(argv):
        a = argv[i]
        if a == "--":
            return argv[i + 1 :]
        if not a.startswith("-") or a == "-":
            return argv[i:]
        if a.startswith("--"):
            name, eq, _ = a.partition("=")
            if name in _UNWRAP["xargs_long_value"]:
                i += 1 if eq else 2
            elif name in _UNWRAP["xargs_long_flags"]:
                i += 1
            else:
                return f"xargs option {name} is not known"
            continue
        j, step = 1, 1
        while j < len(a):
            opt = "-" + a[j]
            if opt in _UNWRAP["xargs_value_options"]:
                step = 1 if a[j + 1 :] else 2
                break
            if opt in _UNWRAP["xargs_attached_options"]:
                break
            if opt not in _UNWRAP["xargs_flags"]:
                return f"xargs option {opt} is not known"
            j += 1
        i += step
    return ()


def _read(text: str, cwd: str | None) -> tuple[list[SimpleCommand], str | None]:
    """The simple commands of text and None, or [] and why it could not be read; the text is only parsed."""
    try:
        return _parse(text, cwd), None
    except _TooBig:
        return [], "the text is over a size limit"
    except ValueError:
        return [], "the text has an unbalanced quote"
    except Exception:  # noqa: BLE001 - the parser's contract is to never raise
        return [], "the text could not be parsed"


def unwrapped(command: str, cwd: str | None) -> list[Unwrapped]:
    """Every command of a line, and of the text inside each `bash -c STR`, `eval ARGS` and `xargs CMD` in it.

    Nothing is run or evaluated: the inner text is split by the same parser as the line. A wrapper is listed too,
    beside what it holds. Where the inner text cannot be read (a quote left open, an option of xargs that is not
    known, too many wrappers or commands) the wrapper comes back alone, marked, never guessed; a command whose program
    word is an expansion comes back marked `dynamic`. Never raises.
    """
    out: list[Unwrapped] = []
    cmds, why = _read(command, cwd)
    if why is not None:
        return [Unwrapped(SimpleCommand((), cwd, (), 1, 0, 1, unparsed=True), unreadable=why)]
    _open(cmds, (), False, out, 0, True, True, "pipefail" in command)
    return out


def _last_stage(c: SimpleCommand) -> bool:
    """Whether c can speak for its line: not backgrounded, in no group, and the last stage of its pipeline."""
    return not c.background and not c.groups and c.pipeline_index == c.pipeline_length - 1


def _open(cmds: list[SimpleCommand], via: tuple[str, ...], stdin: bool, out: list[Unwrapped], depth: int,
          settled: bool, final: bool, pipefail: bool = False) -> None:
    """Append each command, then what the wrapper commands among them hold.

    A command's success shows in the exit when it is a last stage, nothing before it is an `||` that may have skipped
    it, and every link from it to the end is `&&` (or a pipe). Its failure shows only when it is certain to have run
    (every link before it is `;` or a pipe) and is the last command. A `;`, `||`, `&`, group or earlier pipe stage
    hides the rest: `true || git push` never ran the push, and `false && git push` never ran it either. Where the
    text names `pipefail`, a piped command's exit is the first failing stage's, so none of its stages speaks for itself.
    """
    n = len(cmds)
    # linear: whether links from k to the end are all `&&` or pipes (and nothing is backgrounded), and what precedes k
    tail_ok = [False] * (n + 1)
    tail_ok[max(n - 1, 0)] = bool(n) and cmds[-1].connector is None and not cmds[-1].background
    for k in range(n - 2, -1, -1):
        tail_ok[k] = tail_ok[k + 1] and cmds[k].connector in ("&&", "|") and not cmds[k].background
    skipped = certain = True  # no `||` so far; every link so far is `;` or a pipe
    for k, c in enumerate(cmds):
        mine = settled and skipped and _last_stage(c) and tail_ok[k]
        ends = final and certain and k == n - 1 and _last_stage(c) and c.connector is None
        if pipefail and c.pipeline_length > 1:
            mine = ends = False  # with pipefail the exit is the first failing stage's: which one is not shown
        skipped = skipped and c.connector != "||"
        certain = certain and c.connector in (";", "|")
        if len(out) >= _LIMITS["max_segments"]:
            out.append(Unwrapped(c, via, unreadable="too many commands", stdin_args=stdin))
            return
        head = os.path.basename(c.argv[0]) if c.argv else ""
        dyn = bool(c.argv) and _expansion(c.argv[0])
        inner: list[tuple[str, str]] = []  # (label, the text the wrapper runs)
        why = None
        if head in _SHELLS and (text := _shell_text(c.argv)) is not None:
            inner.append((f"{head} -c", text))
        elif head == "eval" and len(c.argv) > 1:
            inner.append(("eval", " ".join(c.argv[1:])))
        elif head == "xargs":
            rest = _xargs_command(c.argv)
            if isinstance(rest, str):
                why = rest
            elif rest:
                try:
                    words = tuple(w for w, _ in _unwrap([(a, False) for a in rest]))
                except _TooBig:
                    words = ()
                    why = "too many wrappers"
                if words:
                    sub = replace(c, argv=words, writes=(), unresolved_writes=0, pipeline_index=0, pipeline_length=1)
                    if depth >= _LIMITS["max_wrapper_depth"]:
                        why = "too many wrappers"
                    else:
                        out.append(Unwrapped(c, via, dyn, stdin_args=stdin, settled=mine, final=ends))
                        _open([sub], (*via, "xargs"), True, out, depth + 1, mine, ends, pipefail)
                        continue
        if inner and depth >= _LIMITS["max_wrapper_depth"]:
            inner, why = [], "too many wrappers"
        out.append(Unwrapped(c, via, dyn, why, stdin, mine, ends))
        for label, text in inner:
            found, why_not = _read(text, c.cwd)
            if why_not is not None:
                out[-1] = replace(out[-1], unreadable=why_not)
                continue
            _open(found, (*via, label), stdin, out, depth + 1, mine, ends, pipefail)


def git_words(argv: tuple[str, ...]) -> tuple[str, tuple[str, ...]] | None:
    """(the git subcommand, the words after it) of argv, global options skipped, else None."""
    if not argv or os.path.basename(argv[0]) != "git":
        return None
    i = 1
    while i < len(argv):
        if not argv[i].startswith("-"):
            return argv[i], argv[i + 1 :]
        i += 2 if argv[i] in _GIT_VALUE_OPTS else 1
    return None
