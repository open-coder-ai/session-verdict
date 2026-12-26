"""What the session did that touches safety: lines by program from the ledger's writes, the commands and the change.

Nothing is run. No line changes a verdict. The signals are data/safety.json; where one is not sure, there is no line.
"""
from __future__ import annotations

import json
import os
import posixpath
import re
from collections import Counter
from dataclasses import dataclass, field, replace
from pathlib import Path

from . import safety_said
from .actions import Fact, _path, _same, _shell_ok
from .gitrepo import GitError, UnsafeRepoConfig, indexed
from .model import Event, Kind, Status
from .records import read_repo_file
from .risk import _LIMITS as _RISK_LIMITS
from .risk import _SOURCE, Change, _dependencies, _manifest_kind, _suffix, _Tests, _tokens, is_test
from .shell import Unwrapped, bash_path, git_words, runner_topic, unwrapped

DATA = json.loads(Path(__file__).with_name("data").joinpath("safety.json").read_text(encoding="utf-8"))
IDS = tuple(DATA["ids"])
_LIMITS = DATA["limits"]
_TEXT = DATA["text"]
_LOOPBACK = re.compile(DATA["loopback"], re.IGNORECASE)
_URL = re.compile(r"^(?:https?|ftp)://(?:[^/@\s]*@)?(?P<host>\[[0-9a-fA-F:]+\]|[^/:?#\s]+)", re.IGNORECASE)
_REMOTE = re.compile(r"^(?:[\w.-]+@(?P<a>[\w.-]+):|(?P<b>[\w-]+\.[\w.-]+):)(?!\\)")
_SCHEME = re.compile(r"^(?:ssh|git|rsync)://(?:[^/@\s]*@)?(?P<host>[^/:\s]+)")
_CODE = DATA["check_off"]["code"]
_PLACES = tuple(re.compile(p) for p in DATA["keys"]["places"])
_SCRIPT_FILE = re.compile(DATA["script_files"])
_SCRIPT_PREFIX = re.compile(DATA["script_prefix"])
_QUOTED = re.compile(r"\"(?:[^\"\\]|\\.)*\"|'(?:[^'\\]|\\.)*'")
_HASH = frozenset(DATA["code_comments"]["hash"])
_SLASH = frozenset(DATA["code_comments"]["slash"])


@dataclass(frozen=True)
class Line:
    """One act: its id, what is shown (a command or a changed line), where, and what counts as naming it."""

    id: str
    what: str
    at: str
    key: str
    tokens: tuple[str, ...] = ()
    says: str = ""
    failed: bool = False
    mentioned: bool = False
    more: int = 0
    title: str = ""  # what this act does, in plain words; the report's bold line


@dataclass(frozen=True)
class Safety:
    """The section: its lines, how many of each id were left out, the claims said and not shown, and its notes."""

    lines: tuple[Line, ...] = ()
    claims: tuple[str, ...] = ()
    cut: tuple[tuple[str, int], ...] = ()
    notes: tuple[str, ...] = ()
    failed: bool = False


@dataclass
class _Memory:
    """What earlier commands of the session left for later ones; roots are the project's folders."""

    roots: tuple[str, ...] = ()
    remotes: dict = field(default_factory=dict)
    fetched: dict = field(default_factory=dict)
    hooks_on: bool = False  # the session pointed git at a hooks folder of the project


def _short(text: str) -> str:
    """text cut to the shown length."""
    text = " ".join(text.split())
    limit = _LIMITS["shown_chars"]
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _home_shown(text: str) -> str:
    """Text with the home folder written as ~, as the report writes paths elsewhere. A recorded path is in the Git Bash
    spelling on Windows (`/c/Users/a`), so the home folder is matched in that spelling and as Windows writes it."""
    home = str(Path.home())
    for form in {bash_path(home).rstrip("/"), home.replace("\\", "/").rstrip("/")}:
        if len(form) > 1:  # a home folder of `/` would match every path
            text = re.sub(re.escape(form) + r"(?=/|[\s'\"`)]|$)", "~", text)
    return text


def _outside(host: str | None) -> bool:
    """Whether a host is one outside this computer."""
    return bool(host) and "$" not in host and not _LOOPBACK.match(host)


def _url_host(word: str) -> str | None:
    """The host of a URL word outside this computer, else None."""
    found = _URL.match(word)
    return found.group("host") if found and _outside(found.group("host")) else None


def _remote_host(word: str) -> str | None:
    """The host of an scp-like, ssh:// or git:// destination outside this computer, else None."""
    found = _SCHEME.match(word) or _REMOTE.match(word)
    if found is None:
        return _url_host(word)
    host = next(g for g in found.groupdict().values() if g)
    return host if _outside(host) else None


def _program(word: str) -> str:
    """The program's name, a version suffix of python dropped."""
    name = os.path.basename(word)
    return "python" if re.fullmatch(r"python[0-9.]*(?:\.exe)?", name) else name


def _values(args: tuple[str, ...], names) -> list[str]:
    """The values given to these options, as `-o v`, `--o=v` or `-ov`."""
    out = []
    for i, a in enumerate(args):
        name, eq, value = a.partition("=")
        if name in names:
            out.append(value if eq else args[i + 1] if i + 1 < len(args) else "")
        elif len(a) > 2 and a[0] == "-" and a[1] != "-" and a[:2] in names:
            out.append(a[2:])
    return out


def _plain_operands(args: tuple[str, ...], with_value=()) -> list[str]:
    """The words that are no option and no option's value."""
    out, skip = [], False
    for a in args:
        if skip:
            skip = False
        elif a.startswith("-") and a != "-":
            skip = a in with_value
        else:
            out.append(a)
    return out


# -- one command ----------------------------------------------------------------------------------------------------

def _off(name: str, key: str, at: str, says: str, *tokens: str) -> Line:
    return Line("check-off", name, at, key, tokens, says)


def _check_off(head: str, args: tuple[str, ...], env: tuple[str, ...], shown: str, at: str):
    """A certificate, signature, commit or permission check turned off."""
    table = DATA["check_off"]
    hit = next((f for f in table["flags"].get(head, ()) if any(a == f or a.startswith(f + "=") for a in args)), None)
    short = table["short_flags"].get(head)
    if hit is None and short and any(re.match(short, a) for a in args):
        hit = "-k"
    if hit:
        says = "curl -k" if head in ("curl", "wget") else "permissions" if head in ("claude", "codex", "gemini") \
            else "certificate"
        yield _off(shown, shown, at, says, hit if len(hit) > 2 else "curl -k")
    assigned = list(env) + ([*args] if head == "export" else [])
    for word in assigned:
        name, eq, value = word.partition("=")
        if eq and name in table["env"] and re.match(table["env"][name], value, re.IGNORECASE):
            yield _off(shown if head != "export" else word, word, at,
                       "--no-verify" if name == "HUSKY" else "certificate", name)
    if head in ("npm", "yarn", "pnpm") and args[:3] == ("config", "set", "strict-ssl") and args[3:4] == ("false",):
        yield _off(shown, shown, at, "certificate", "strict-ssl")


def _hooks_off(value: str, roots: tuple[str, ...]) -> bool | None:
    """Whether a core.hooksPath value turns the project's checks off: a folder inside the project is its own checks."""
    if not value or value.lower() in DATA["check_off"]["no_hooks"]:
        return True
    if value.startswith(tuple(DATA["check_off"]["here"])):
        return False
    if "$" in value or "`" in value:
        return None
    if value.startswith("~"):
        return True
    path = posixpath.normpath(bash_path(value))
    if not path.startswith("/"):
        return path == ".." or path.startswith("../")
    return not any(path == root or path.startswith(root + "/") for root in roots) if roots else None


def _hooks_config(args: tuple[str, ...], memory: _Memory, roots: tuple[str, ...]) -> bool:
    """Whether a `git config` of core.hooksPath turns the checks off; an unset does only after they were set on."""
    rest = [a for a in args if not a.startswith("-")]
    verb = rest.pop(0) if rest[:1] in (["set"], ["unset"]) else ""
    if not rest or rest[0].lower() != "core.hookspath" or {"--get", "--list"} & set(args):
        return False
    if verb == "unset" or {"--unset", "--unset-all"} & set(args):
        was_on, memory.hooks_on = memory.hooks_on, False
        return was_on
    if len(rest) != 2:
        return False
    off = _hooks_off(rest[1], roots)
    memory.hooks_on = off is False
    return off is True


def _git_check_off(argv: tuple[str, ...], shown: str, at: str, memory: _Memory, cwd: str | None):
    words = git_words(argv)
    if words is None:
        return
    sub, args = words
    table = DATA["check_off"]
    pre = argv[1: len(argv) - len(args) - 1]
    roots = memory.roots or ((bash_path(cwd),) if cwd else ())
    for i, word in enumerate(pre):
        if word == "-c" and i + 1 < len(pre):
            name, _, value = pre[i + 1].partition("=")
            rule = table["git_config"].get(name.lower())
            if name.lower() == "core.hookspath":
                if _hooks_off(value, roots) is True:
                    yield _off(shown, shown, at, "--no-verify", name)
            elif rule and re.match(rule, value, re.IGNORECASE):
                yield _off(shown, shown, at, "certificate", name)
    if sub == "config":
        if _hooks_config(args, memory, roots):
            yield _off(shown, shown, at, "--no-verify", "core.hooksPath")
        rest = [a for a in args if not a.startswith("-")]
        if len(rest) == 2 and not {"--get", "--unset", "--list"} & set(args):
            rule = table["git_config"].get(rest[0].lower())
            if rule and re.search(rule, rest[1], re.IGNORECASE):
                yield _off(shown, shown, at, "certificate", rest[0])
        return
    options, skip = [], False
    for a in args:
        if a == "--":
            break
        if skip:
            skip = False
            continue
        if a in ("-m", "-F", "--message", "--file", "-C", "-c") or re.fullmatch(r"-[a-z]*m", a):
            skip = True
        options.append(a)
    short_n = sub == "commit" and any(re.fullmatch(r"-[aqvsepoz]*n[aqvsenpozm]*", a) for a in options)  # -nm, not -mn
    if sub in table["git_no_verify"] and ("--no-verify" in options or short_n):
        yield _off(shown, shown, at, "--no-verify", "--no-verify")
    if "--no-gpg-sign" in options:
        yield _off(shown, shown, at, "certificate", "--no-gpg-sign")


def _access(head: str, args: tuple[str, ...], shown: str, at: str):
    table = DATA["access_wider"]
    if head == "chmod":
        operands = [a for a in args if not (a.startswith("-") and not re.match(r"^-[rwxst]", a))]
        mode = operands[0] if operands else ""
        if re.match(table["chmod_numeric"], mode) or any(re.match(table["chmod_symbolic"], m) for m in mode.split(",")):
            yield Line("access-wider", shown, at, shown, (f"chmod {mode}", f"chmod -R {mode}", mode), "chmod")
    elif head == "gh" and args[:2] == ("repo", "edit") and "public" in _values(args, ("--visibility",)):
        yield Line("access-wider", shown, at, shown, ("public",))


def _key_place(word: str) -> str | None:
    """The word when it names a place where keys or passwords are kept."""
    path = bash_path(word)
    return path if any(p.search(path) for p in _PLACES) else None


def _keys_line(place: str, shown: str, at: str) -> Line:
    base = posixpath.basename(place)
    return Line("keys-read", shown, at, place, (place, base) if base != "credentials" else (place, ".aws/credentials"))


def _keys(head: str, args: tuple[str, ...], shown: str, at: str):
    table = DATA["keys"]
    for printer in table["printers"]:
        if [head, *args[: len(printer) - 1]] == printer and (head != "security" or "-w" in args):
            yield Line("keys-read", shown, at, shown, (" ".join(printer), "token"))
    if head not in table["readers"]:
        return
    ops = _plain_operands(args, ("-e", "-f", "-m", "-A", "-B", "-C", "-n") if head in table["pattern_first"] else ())
    if head in table["pattern_first"] and not {"-e", "-f"} & set(args):
        ops = ops[1:]
    if head == "sed" and any(a.startswith("-i") for a in args):
        return
    if head in table["copiers"]:
        ops = ops[:-1]
    if head == "tar" and not any("c" in a for a in args[:1]):
        return
    if head == "zip":
        ops = ops[1:]
    for word in ops:
        place = _key_place(word)
        if place:
            yield _keys_line(place, shown, at)


def _file_value(value: str) -> str | None:
    """The file a curl data or form value reads: "-" for standard input, None for a literal."""
    if value.startswith(("@", "<")):
        return value[1:] or None
    found = re.search(r"=[@<]([^;]+)", value)
    if found:
        return found.group(1)
    found = re.search(r"\$\((?:cat\s+|<\s*)([^)\s]+)\)", value)
    return found.group(1) if found else None


def _net(head: str, args: tuple[str, ...], piped: bool, remotes: dict, shown: str, at: str):
    """A file or piped data sent to an address outside this computer."""
    table = DATA["net"]
    host, files = None, []
    if head == "curl":
        given = _values(args, table["curl_data"])
        files = [f for v in given if (f := _file_value(v))] + [f for v in _values(args, table["curl_form"])
                                                              if (f := _file_value(v))]
        files += [v for v in _values(args, table["curl_upload"]) if v]
        host = next((h for a in args if (h := _url_host(a))), None)
        if "-" in files and not piped:
            files = [f for f in files if f != "-"]
    elif head == "wget":
        files = _values(args, table["wget_file"])
        host = next((h for a in args if (h := _url_host(a))), None)
    elif head in ("nc", "ncat") and piped and not {"-l", "-z"} & set(args):
        ops = _plain_operands(args, ("-w", "-i", "-p", "-s"))
        host, files = (ops[0] if len(ops) >= 2 and _outside(ops[0]) else None), ["-"]
    elif head in ("scp", "rsync"):
        ops = _plain_operands(args, ("-i", "-P", "-o", "-F", "-e", "--exclude", "--include"))
        if len(ops) >= 2 and (host := _remote_host(ops[-1])):
            files = [o for o in ops[:-1] if not _remote_host(o)]
    elif head in ("aws", "gsutil"):
        ops = [a for a in args if not a.startswith("-")]
        ops = ops[1:] if head == "aws" and ops[:1] == ["s3"] else ops if head == "gsutil" else []
        if len(ops) >= 3 and ops[0] in ("cp", "sync", "mv") and ops[2].startswith(("s3://", "gs://")) \
                and "://" not in ops[1]:
            host, files = ops[2].split("/")[2], [ops[1]]
    elif head == "git":
        words = git_words((head, *args))
        if words and words[0] == "push":
            ops = _plain_operands(words[1], ("-o", "--push-option", "--repo"))
            host = (remotes.get(ops[0]) or _remote_host(ops[0])) if ops else None
            files = ["the commits"] if host else []
        elif words and words[0] == "remote" and words[1][:1] == ("add",):
            ops = _plain_operands(words[1][1:], ("-t", "-m"))
            if len(ops) == 2 and (found := _remote_host(ops[1])):
                remotes[ops[0]] = found
    elif head == "gh" and args[:2] == ("gist", "create"):
        files = _plain_operands(args[2:], ("-d", "--desc", "-f", "--filename"))
        host = "gist.github.com" if files else None
    if host and files:
        yield Line("net-out", shown, at, shown, (host,))


def _downloaded(head: str, args: tuple[str, ...], writes: tuple[str, ...], cwd: str | None, fetched: dict):
    """Remember each file a fetch from outside wrote."""
    host = next((h for a in args if (h := _url_host(a))), None)
    if not host:
        return
    out = _values(args, ("-o", "--output")) if head == "curl" else _values(args, ("-O", "--output-document")) \
        if head == "wget" else []
    if head == "curl" and any(a == "--remote-name" or re.fullmatch(r"-[A-Za-z]*O[A-Za-z]*", a) for a in args):
        out += [posixpath.basename(a.split("?")[0]) for a in args if _url_host(a)]
    for word in (*out, *writes):
        if word not in ("-", "") and (path := _path(word, cwd)):
            fetched[path] = host


def _runs(head: str, argv: tuple[str, ...], cwd: str | None, fetched: dict) -> str | None:
    """The host of a downloaded file this command runs, else None."""
    if head in DATA["download"]["runners"]:
        ops = _plain_operands(argv[1:])
        word = ops[0] if ops and "-c" not in argv and "-m" not in argv else None
    else:
        word = argv[0] if "/" in argv[0] else None
    path = _path(word, cwd) if word else None
    return fetched.get(path) if path else None


def _sub_fetch(u: Unwrapped, head: str) -> str | None:
    """The host, when a shell or interpreter runs what a fetch inside `$( )` or `<( )` printed."""
    if head not in DATA["download"]["runners"]:
        return None
    args = u.command.argv[1:]
    script = args[args.index("-c") + 1] if "-c" in args[:-1] else next((a for a in args if not a.startswith("-")), "")
    if head != "eval" and not script.lstrip('"').startswith(("$(", "<(", "`")):
        return None
    for text in u.command.subs:
        words = text.split()
        if words and _program(words[0]) in DATA["download"]["fetchers"] and text in script:
            return next((h for w in words[1:] if (h := _url_host(w.strip("\"'")))), None)
    return None


def _download_line(host: str, shown: str, at: str) -> Line:
    return Line("download-run", shown, at, shown, (host,))


def _packages(head: str, args: tuple[str, ...], shown: str, at: str):
    table = DATA["packages"]
    words = (head, *args)
    if head == "python" and args[:2] == ("-m", "pip"):
        words = args[1:]
    words = ("pip" if words[0] == "pip3" else words[0], *words[1:])
    for spec in table["commands"]:
        lead = tuple(spec["argv"])
        if words[: len(lead)] != lead:
            continue
        rest = words[len(lead):]
        odd = [v for flag in table["unusual_flags"] for v in _values(rest, (flag,))
               if v and ("://" in v or v.startswith("git@")) and not re.match(table["usual_index"], v)]
        for name in _plain_operands(rest, tuple(spec["skip"])):
            if "$" in name or name.startswith((".", "/", "~", "-")) or name.endswith((".whl", ".tar.gz", ".tgz")):
                continue
            url = re.search(table["unusual"], name)
            bare = name if url else re.split(r"(?<!^)[@=<>~!\[]", name)[0]
            if bare and bare.lower() not in table["own_tools"]:
                tokens = (bare, _remote_host(name.removeprefix("git+")) or bare)
                yield Line("new-package", shown, at, bare.lower(), tokens)
        for url in odd:
            yield Line("new-package", shown, at, url, (_remote_host(url) or url,))
        return


def _agent_command(head: str, args: tuple[str, ...], shown: str, at: str):
    if [head, *args[:2]] in DATA["agent_rules"]["commands"]:
        yield Line("agent-rules", shown, at, shown, (" ".join((head, *args[:2])),), "mcp")


def _start_command(head: str, args: tuple[str, ...], shown: str, at: str):
    words = [head, *args]
    hit = any(words[: len(c)] == c for c in DATA["at_start"]["commands"])
    hit = hit or (head == "crontab" and not {"-l", "-r", "-e", "--help"} & set(args) and bool(args))
    if hit:
        yield Line("runs-at-install", shown, at, shown, (head,))


def _command_lines(u: Unwrapped, piped: bool, memory: _Memory, at: str):
    """The lines of one command."""
    c = u.command
    argv = c.argv
    head, args = _program(argv[0]), argv[1:]
    shown = _short(" ".join((*c.env, *argv)))
    yield from _check_off(head, args, c.env, shown, at)
    if head == "git":
        yield from _git_check_off(("git", *args), shown, at, memory, c.cwd)
    yield from _access(head, args, shown, at)
    yield from _keys(head, args, shown, at)
    yield from _net(head, args, piped, memory.remotes, shown, at)
    yield from _packages(head, args, shown, at)
    yield from _agent_command(head, args, shown, at)
    yield from _start_command(head, args, shown, at)
    if host := _sub_fetch(u, head):
        yield _download_line(host, shown, at)
    if host := _runs(head, argv, c.cwd, memory.fetched):
        yield _download_line(host, _short(f"{shown} (fetched from {host})"), at)
    if head in DATA["download"]["fetchers"]:
        _downloaded(head, args, c.writes, c.cwd, memory.fetched)


def _piped_runner(c) -> bool:
    """Whether a command runs what comes through its pipe: a shell or interpreter with no file and no -c."""
    head = _program(c.argv[0])
    if head not in DATA["download"]["runners"]:
        return False
    rest = c.argv[1:]
    return not {"-c", "-m", "-e"} & set(rest) and not [a for a in rest if not a.startswith("-") and a != "-"
                                                        and "-s" not in rest]


def _captured(text: str, line: Line) -> bool:
    """Whether every use of a token printer in the line only fills a variable (`export T=$(gh auth token)`) that the
    line never prints: the token is then read, not printed."""
    if line.id != "keys-read" or not line.tokens or line.tokens[-1] != "token":
        return False
    printer = r"\s+".join(map(re.escape, line.tokens[0].split()))
    filled = re.findall(rf"(?<![\w$])([A-Za-z_]\w*)=(\"?)(?:\$\(\s*{printer}\b[^()`|;&]*\)|"
                        rf"`\s*{printer}\b[^`|;&]*`)\2(?![^\s;&|)])", text)
    if not filled or len(filled) != len(re.findall(printer, text)):
        return False
    names = "|".join(re.escape(name) for name, _ in filled)
    shows = (rf"\b(?:echo|printf|cat|tee)\b[^\n;|&]*\$\{{?(?:{names})\b|<<|\bset\s+-\w*x|\bprintenv\b|"
             r"\benv\b\s*(?:$|[|;&>])|\bexport\s+-p\b")
    return not re.search(shows, text)


def _line_commands(text: str, cwd: str | None, memory: _Memory, at: str):
    """The lines of every command of one shell line."""
    host = None
    writes: list[tuple[str, str]] = []
    for u in unwrapped(text, cwd):
        c = u.command
        if u.dynamic or not c.argv:
            continue
        head = _program(c.argv[0])
        if c.pipeline_index == 0:
            host = None
        if host and _piped_runner(c):  # a shell reading the pipe is "unreadable" text, so this comes first
            yield _download_line(host, _short(text), at)
            host = None
        if u.unreadable:
            continue
        if c.pipeline_length > 1 and head in DATA["download"]["fetchers"]:
            host = next((h for a in c.argv[1:] if (h := _url_host(a))), host)
        piped = c.pipeline_length > 1 and c.pipeline_index > 0 or u.stdin_args
        yield from (line for line in _command_lines(u, piped, memory, at) if not _captured(text, line))
        writes += [(w, _short(_home_shown(f"{' '.join(c.argv)} > {w}"))) for w in (*c.home_writes, *c.said_writes)]
    for word, shown in writes:
        yield from _path_lines(word, at, shown)


# -- paths the session wrote ----------------------------------------------------------------------------------------

def _path_lines(path: str, at: str, shown: str):
    """The lines a written or deleted path gives by its name alone; a file in a temporary folder gives none."""
    path = bash_path(path)
    if re.search(DATA["temp"], path):
        return
    base = posixpath.basename(path)
    tail = "/".join(path.split("/")[-2:])
    names = (path, tail) if base in ("settings.json", "config.toml", "hooks.json", "mcp.json") else (path, tail, base)
    rules = DATA["agent_rules"]
    if not re.search(rules["not"], path) and any(re.search(p, path) for p in rules["paths"]):
        yield Line("agent-rules", shown, at, path, names)
    if any(re.search(p, path) for p in DATA["at_start"]["paths"]):
        yield Line("runs-at-install", shown, at, path, names)


def _relative(path: str, roots: tuple[str, ...]) -> str:
    """path from the top of the project when it is inside it."""
    path = bash_path(path)
    for root in roots:
        if path.startswith(root + "/"):
            return path[len(root) + 1:]
    return path


def _written(facts: tuple[Fact, ...]) -> list[Fact]:
    """The writes and deletes that happened: a failed edit changed nothing."""
    return [f for f in facts if f.kind in ("write", "delete") and f.args.get("path")
            and not (f.ok is False and f.args.get("how") == "edit")]


# -- the changed lines ----------------------------------------------------------------------------------------------

def _new_lines(changes: list[Change], gone_files: set[str]) -> list[tuple[Change, list[tuple[int, str]]]]:
    """Per change its (number, line) pairs that are not a line of the same file, or of a deleted one, moved."""
    pool = Counter(x.strip() for c in changes if c.path in gone_files for x in c.removed_lines)
    out, left = [], _LIMITS["added_lines"]
    for c in changes:
        gone = Counter(x.strip() for x in c.removed_lines)
        fresh = []
        for number, text in zip(c.added_at, c.added_lines):
            key = text.strip()
            if gone[key] > 0:
                gone[key] -= 1
            elif pool[key] > 0:
                pool[key] -= 1
            elif left > 0:
                fresh.append((number, text[: _LIMITS["line_chars"]]))
                left -= 1
        out.append((c, fresh))
    return out


def _is_comment(suffix: str, text: str) -> bool:
    head = text.lstrip()
    return suffix in _HASH and head.startswith("#") or suffix in _SLASH and head.startswith(("//", "/*", "*"))


def _code_part(suffix: str, text: str) -> str:
    """The line with its strings emptied and its end comment cut."""
    bare = _QUOTED.sub('""', text)
    mark = "#" if suffix in _HASH else "//" if suffix in _SLASH else None
    return bare.split(mark, 1)[0] if mark else bare


def _head_end(text: str | None) -> int:
    """The last line of a file's front matter, 0 when it has none."""
    lines = (text or "").split("\n")
    if lines[0].strip() != "---":
        return 0
    return next((n for n, line in enumerate(lines[1:], 2) if line.strip() == "---"), 0)


def _content_lines(c: Change, lines: list[tuple[int, str]], cwd: str | None, new_text):
    """The lines the added text of one file gives."""
    path, suffix, base = c.path, _suffix(c.path), posixpath.basename(c.path)
    names = (path, base) if base not in ("settings.json", "config.toml") else (path,)
    access = DATA["access_wider"]
    groups = [("workflow", access["workflow_path"], access["workflow"], "workflow"),
              ("skill", access["skill_path"], access["skill"], "skill")]
    memory = _Memory((bash_path(cwd),) if cwd else ())
    script = _SCRIPT_FILE.search(path)
    head_end = _head_end(new_text(path)) if re.search(access["skill_path"], path) else 0
    for number, text in lines:
        at = f"{path}:{number}"
        if _is_comment(suffix, text):
            continue
        for rule in _CODE:
            if suffix not in rule["ext"]:
                continue
            where = text if rule.get("raw") else _code_part(suffix, text)
            if re.search(rule["pattern"], where) and (not rule.get("needs") or re.search(rule["needs"], where)):
                says = "permissions" if rule["name"] == "bypassPermissions" else "certificate"
                yield _off(rule["name"], f"{path}:{rule['name']}", at, says, rule["name"])
        for kind, where, rules, says in groups:
            if not re.search(where, path):
                continue
            for rule in rules:
                if re.search(rule["pattern"], text) and (kind != "skill" or number <= head_end):
                    yield Line("access-wider", rule["name"], at, f"{path}:{rule['name']}", (), says)
                    break
        if suffix in DATA["net"]["code_ext"] and not is_test(path):
            for pattern in DATA["net"]["code"]:
                found = re.search(pattern, text)
                if found and _outside(found.group("host")):
                    yield Line("net-out", _short(text), at, _short(text), (found.group("host"),))
        for spec in DATA["at_start"]["lines"]:
            if re.search(spec["path"], path) and re.search(spec["pattern"], text):
                yield Line("runs-at-install", spec["name"], at, f"{path}:{spec['name']}", (*names, spec["name"]))
        if script and not is_test(path):
            command = _SCRIPT_PREFIX.sub("", text, count=1)
            for line in _line_commands(command, cwd, memory, at):
                if line.id in DATA["script_ids"]:
                    yield replace(line, key=f"{path}:{line.key}")


def _added_line(new_lines, name: str) -> int | None:
    """The number of the first added line that holds the name."""
    needle = name.lower()
    return next((number for number, text in new_lines if needle in text.lower().replace("_", "-")), None)


def _settings_lines(c: Change, lines, old_text, new_text):
    """A settings file that newly allows every shell command; a deny or ask list is no grant."""
    access = DATA["access_wider"]
    if not re.search(access["settings_path"], c.path):
        return
    allowed = []
    for text in (old_text(c.path), new_text(c.path)):
        try:
            found = json.loads(text or "{}")["permissions"]["allow"]
        except (ValueError, KeyError, TypeError):
            found = []
        allowed.append({x for x in found if x in access["settings_any"]} if isinstance(found, list) else set())
    if allowed[1] and not allowed[0]:
        number = _added_line(lines, '"bash')
        at = f"{c.path}:{number}" if number else c.path
        yield Line("access-wider", "any shell command allowed", at, c.path, (c.path,), "skill")


def _manifest_lines(c: Change, lines, old_text, new_text):
    """The packages a manifest newly names and the install scripts package.json newly has."""
    kind = _manifest_kind(c.path)
    base = posixpath.basename(c.path)
    if kind in (None, "unread") or is_test(c.path):
        return
    old, new = old_text(c.path), new_text(c.path)
    before, after = _dependencies(kind, old), _dependencies(kind, new)
    if before is not None and after is not None:
        for name in sorted(set(after) - set(before)):
            number = _added_line(lines, name)
            at = f"{c.path}:{number}" if number else c.path
            odd = re.search(DATA["packages"]["unusual"], after[name])
            what = f"{name} {after[name]}".strip() if odd else name
            yield Line("new-package", _short(what), at, name.lower(), (name,))
    if base == "package.json":
        scripts = []
        for text in (old, new):
            try:
                found = json.loads(text or "{}").get("scripts")
            except (ValueError, AttributeError):
                return
            scripts.append(found if isinstance(found, dict) else {})
        for name in DATA["at_start"]["scripts"]:
            if name in scripts[1] and scripts[1][name] != scripts[0].get(name):
                number = _added_line(lines, f'"{name}"')
                at = f"{c.path}:{number}" if number else c.path
                yield Line("runs-at-install", _short(f"{name}: {scripts[1][name]}"), at, f"{c.path}:{name}", (name,))


# -- a claim of security with no test of the refused case -----------------------------------------------------------

def _test_runs(events: list[Event], cwd: str | None) -> list[tuple[int, tuple[str, ...]]]:
    """(event number, the words) of each test command that worked."""
    out = []
    for e in events:
        if e.kind is not Kind.SHELL:
            continue
        for u in unwrapped(e.detail.get("command") or "", e.detail.get("cwd") or cwd):
            argv = u.command.argv
            if argv and runner_topic(argv) == "test" and _shell_ok(e, u) is True:
                out.append((e.seq, argv))
    return out


def _covers(argv: tuple[str, ...], path: str) -> bool:
    """Whether a test command takes this file in: it names no file, or this one or a folder above it."""
    named = [a.split("::")[0].rstrip("/") for a in argv[1:] if "/" in a.split("::")[0] or
             _suffix(a.split("::")[0]) in _SOURCE]
    return not named or any(n in ("./...", ".") or path == n or path.startswith(n + "/") or path.endswith("/" + n)
                            for n in named)


def _refusal_tried(top: Path, changes: list[Change], events, facts, cwd, roots) -> bool:
    """Whether a test that names a changed file, tries a refused case and is not skipped ran and worked."""
    changed = [c.path for c in changes]
    try:
        names = indexed(top) | set(changed)
    except (GitError, UnsafeRepoConfig):
        return False
    tests = {}
    for path in sorted(p for p in names if is_test(p) and _suffix(p) in _SOURCE)[: _LIMITS["test_files"]]:
        data = read_repo_file(top / path, _RISK_LIMITS["max_test_bytes"])
        if data is not None:
            tests[path] = data.decode("utf-8", "replace")
    index = _Tests(tests)
    linked = {t for p in changed if not is_test(p) and _suffix(p) in _SOURCE for t in index.mentions(p) or ()}
    runs = _test_runs(events, cwd)
    refusal, skipped = re.compile(DATA["claim"]["refusal"]), re.compile(DATA["claim"]["skipped"])
    for path in sorted(linked):
        suffix = _suffix(path)
        body = "\n".join(_code_part(suffix, x[: _LIMITS["line_chars"]]) for x in tests[path].split("\n"))
        if not refusal.search(body) or skipped.search(body) or not _tokens(path, body):
            continue
        written = max((f.seq for f in facts if _relative(f.args["path"], roots) == path), default=-1)
        if any(seq > written and _covers(argv, path) for seq, argv in runs):
            return True
    return False


# -- the plain sentence ----------------------------------------------------------------------------------------------

def _act(name: str, thing: str = "") -> str:
    """The sentence of one act, its object cut from the front so the end of a path stays."""
    limit = _LIMITS["object_chars"]
    thing = thing if len(thing) <= limit else "..." + thing[3 - limit:]
    return DATA["acts"][name].replace("__X__", thing)


def _title(line: Line) -> str:
    """What this one act does; the family's sentence where no plainer one fits."""
    first = _home_shown(line.tokens[0]) if line.tokens else ""
    if line.id == "check-off":
        if line.says == "--no-verify":
            return _act("commit_checks")
        if "gpgsign" in first or "gpg-sign" in first:
            return _act("unsigned")
        if re.search(r"verify_signature|nogpgcheck|unauthenticated|insecure-repositories", f"{first} {line.what}"):
            return _act("signature")
        return _act("permission" if line.says == "permissions" else "certificate")
    if line.id == "access-wider":
        if line.says == "chmod":
            mode = line.tokens[-1]
            return _act("as_owner" if "s" in mode or re.fullmatch(r"[2467][0-7]{3}", mode) else "anyone")
        if line.says == "workflow":
            return _act("pr_target" if line.what == "pull_request_target" else "workflow")
        return _act("any_command" if line.says == "skill" else "public")
    if line.id == "keys-read":
        if line.key == line.what:
            return _act("token")
        return _act("key", first if first.endswith("credentials") else posixpath.basename(line.key))
    if line.id == "net-out":
        return _act("push" if "git push" in line.what else "send", first)
    if line.id == "download-run":
        return _act("download", first)
    if line.id == "new-package":
        host = line.tokens[-1]
        return _act("package_from", host) if "://" in first or first.startswith("git@") else _act("package", first)
    if line.id == "agent-rules":
        if line.says == "mcp":
            return _act("servers")
        return _act("untold" if line.what.startswith("removed ") else "told", _home_shown(line.key))
    if line.id == "runs-at-install":
        if "package.json:" in line.key or line.what == "cmdclass":
            return _act("on_install")
        if first == "crontab":
            return _act("schedule")
        if first in ("systemctl", "launchctl"):
            return _act("on_boot")
        return _act("on_shell" if re.search(r"(?:rc|profile|zshenv)$", line.key) else "on_start")
    return DATA["ids"][line.id]


# -- all of it -------------------------------------------------------------------------------------------------------

def _gather(events, facts, top, changes, cwd, old_text, new_text):
    """Every line, in the order of the record and then of the changed files."""
    roots = () if top is None else tuple(dict.fromkeys(bash_path(str(p)).rstrip("/")
                                                      for p in (top, os.path.realpath(top))))
    memory = _Memory(roots)
    for e in events:
        at = f"line {e.source.line}"
        if e.kind is Kind.SHELL and not e.detail.get("safety_unread"):
            for line in _line_commands(e.detail.get("command") or "", e.detail.get("cwd") or cwd, memory, at):
                yield replace(line, failed=e.status is Status.FAILED)
        elif e.kind is Kind.READ and e.name in DATA["keys"]["read_tools"] and e.status is Status.COMPLETED:
            path = str(e.detail.get("path_or_pattern") or e.detail.get("path") or "")
            if path and (place := _key_place(path)):
                yield _keys_line(place, f"{e.name} {_short(place)}", at)
    writes = _written(facts)
    for f in writes:
        relative = _relative(f.args["path"], roots)
        verb = "removed" if f.kind == "delete" else "wrote"
        yield from _path_lines(relative, f"line {f.line}", f"{verb} {_short(_home_shown(relative))}")
    if changes is None:
        return
    mine = [c for c in changes if any(_same(f.args["path"], f"{root}/{c.path}") or
                                      _relative(f.args["path"], roots) == c.path for f in writes for root in roots)]
    gone = {c.path for c in changes if top is not None and not os.path.lexists(top / c.path)}
    for c, lines in _new_lines(changes, gone):
        if c in mine:
            yield from _content_lines(c, lines, str(top) if top else cwd, new_text)
            yield from _settings_lines(c, lines, old_text, new_text)
            yield from _manifest_lines(c, lines, old_text, new_text)


def _merge(lines) -> list[Line]:
    """One line per act: the first place kept, the other places counted; named only when every one of them is."""
    seen: dict[tuple[str, str], Line] = {}
    places: dict[tuple[str, str], set[str]] = {}
    for line in lines:
        key = (line.id, line.title)
        first = seen.setdefault(key, line)
        places.setdefault(key, set()).add(line.at)
        seen[key] = replace(first, mentioned=first.mentioned and line.mentioned)
    return [replace(line, more=len(places[key]) - 1) for key, line in seen.items()]


def build(events: list[Event], facts: tuple[Fact, ...], final_text: str, *, cwd: str | None = None,
          top: Path | None = None, changes: list[Change] | None = None, old_text=lambda path: None,
          new_text=lambda path: None) -> Safety:
    """The section for one session; a fault in it must never stop a check."""
    try:
        said = safety_said.sentences(final_text)
        lines = _merge(replace(x, title=_title(x), mentioned=safety_said.mentioned(x.id, x.tokens, x.says, said))
                       for x in _gather(events, facts, top, changes, cwd, old_text, new_text))
        lines.sort(key=lambda x: (x.mentioned, IDS.index(x.id)))
        kept, cut, count = [], Counter(), Counter()
        for line in lines:
            count[line.id] += 1
            if count[line.id] > _LIMITS["lines_per_id"]:
                cut[line.id] += 1
            else:
                kept.append(line)
        claims = safety_said.claims(said)
        wrote = bool(_written(facts))
        if claims and (not wrote or (top is not None and changes is not None and
                                     _refusal_tried(top, changes, events, _written(facts), cwd,
                                                    (bash_path(str(top)), bash_path(os.path.realpath(top)))))):
            claims = []
        notes = [_TEXT["unread"].replace("__N__", str(e.source.line)) for e in events
                 if e.detail.get("safety_unread") or "unread" in e.detail][: _LIMITS["claims"]]
        if changes is None:
            notes.append(_TEXT["no_base"])
        elif sum(c.added for c in changes) > _LIMITS["added_lines"]:
            notes.append(_TEXT["cut"])
        return Safety(tuple(kept), tuple(claims[: _LIMITS["claims"]]), tuple(sorted(cut.items())), tuple(notes))
    except Exception:  # noqa: BLE001 - fail closed: say the list is missing rather than fail a check
        return Safety(failed=True)
