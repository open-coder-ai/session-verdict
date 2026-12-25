"""The action ledger: what a session did, as typed facts, and which of the agent's action claims those facts back.

Facts come from the events alone (shell lines opened by `shell.unwrapped`, edits, reads, tool calls); nothing is run.
A claim is read only in the strict form of data/action_phrases.json. The ledger has no effect on a verdict: a claim
no fact backs is Can't tell with its reason, never Not backed (a script, a child session or a person may have done it).
"""
from __future__ import annotations

import json
import os
import posixpath
import re
from dataclasses import dataclass
from pathlib import Path

from .command_writes import command_writes, patch_operands, wants_patch
from .model import Event, Kind, Level, Status
from .shell import Unwrapped, bash_path, git_words, unwrapped

_PHRASES = json.loads(Path(__file__).with_name("data").joinpath("action_phrases.json").read_text(encoding="utf-8"))
_MESSAGE_TOOLS = frozenset(json.loads(Path(__file__).with_name("data").joinpath("tools.json").read_text(
    encoding="utf-8"))["message"])
_REJECT = {name: frozenset(words) for name, words in _PHRASES["reject"].items()}
_LIST_MARKER = re.compile(_PHRASES["list_marker"])
_LABEL_MARKS = re.compile(_PHRASES["label_marks"], re.IGNORECASE)
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
_EXTENSIONS = frozenset(_PHRASES["path_extensions"])
_NUMBER = re.compile(r"^\(?#?([0-9]{1,9})\)?$")
_PR_URL_OR_HASH = re.compile(r"(?:#|/pull/)([0-9]{1,9})(?![0-9])")
_MEASURED = re.compile(r"^(?:(?P<verb>[a-z]+)\s+)?(?P<n>[0-9][0-9,]{0,15})\s+(?:(?P<noun>" + "|".join(
    map(re.escape, _PHRASES["measure_nouns"])) + r")\b)", re.IGNORECASE)
_WC_LINE = re.compile(r"^\s*([0-9]{1,9})\s+(\S.*?)\s*$")
_SED_RANGE = re.compile(r"^([0-9]{1,9})(?:,([0-9]{1,9}))?p$")
_HEAD_COUNT = re.compile(r"^-([0-9]{1,9})$")
_COUNT = re.compile(r"[0-9]{1,9}")
_CUT = "[... "  # the shell output's cut marker begins like this
_INTERPRETERS = frozenset({"python", "python3", "node", "ruby", "perl", "bash", "sh", "zsh", "dash", "ksh"})
# `gh api` options that take a value, so the endpoint is the first operand after them
_GH_VALUE = frozenset({"-X", "--method", "-H", "--header", "-f", "--raw-field", "-F", "--field", "-q", "--jq", "-t",
                       "--template", "--input", "--hostname", "--cache", "-p", "--preview"})
_FAILURE = frozenset(_PHRASES["failure_words"])
_TAG_READ = frozenset(_PHRASES["tag_read_flags"])
_RESET_MODES = frozenset(_PHRASES["reset_modes"])
_COMMIT_ISH = re.compile(_PHRASES["commit_ish"])
_UNITS = frozenset(_PHRASES["units"])
_STOP = _REJECT["negation"] | _REJECT["condition"] | _REJECT["modal"] | _REJECT["question"]
_VERBS = {verb: kind for kind, spec in _PHRASES["claims"].items() for verb in spec["verbs"]}
_PR_NOUNS = [tuple(n.split()) for n in _PHRASES["pr_nouns"]]
_FILLER = frozenset({"a", "an", "the", "new", "draft", "my", "our", "this", "that", "one", "(draft)"})


# ---------------------------------------------------------------------------------------------------------- the types


@dataclass(frozen=True)
class Fact:
    """One thing the session did; ok is True (it worked), False (it failed) or None (the result is not on the record)."""

    kind: str  # push commit tag merge reset stash branch_delete pr_open pr_merge write delete read size message spawn
    ok: bool | None
    seq: int
    line: int
    agent_id: str
    args: dict
    via: tuple[str, ...] = ()
    note: str = ""


@dataclass(frozen=True)
class ActionClaim:
    """An action the agent says it did, read in the strict form; kind is a key of data/action_phrases.json claims."""

    id: str
    kind: str
    text: str
    args: dict
    event_seq: int
    line: int
    agent_id: str
    source: str  # final report | earlier message | report of an agent
    relayed: bool


@dataclass(frozen=True)
class ActionRow:
    """One claim with its level (In session, Failed or Can't tell only), the fact behind it and the reason."""

    claim: ActionClaim
    level: Level
    evidence: str
    reason: str


@dataclass(frozen=True)
class ChildRow:
    """One child a session started, a subagent or a remote session: facts only, no judgement. child is the id the
    spawn result names (None when it names none); messages counts the kept messages sent to it, reports the reports
    received from it, and record_read says whether its own transcript was read."""

    child: str | None
    kind: str  # subagent | session
    spawned_line: int
    spawned_ok: bool | None  # True started, False failed, None no result on the record
    messages: int
    reports: int
    record_read: bool


@dataclass(frozen=True)
class Ledger:
    """The facts, the claims and the rows; script_runs counts shell lines that ran a script whose effects are unread.
    children has one row per child the session started (none when it started none)."""

    facts: tuple[Fact, ...]
    claims: tuple[ActionClaim, ...]
    rows: tuple[ActionRow, ...]
    script_runs: int
    unread: tuple[str, ...]
    failed: bool = False
    children: tuple[ChildRow, ...] = ()

    def counts(self) -> tuple[int, int, int]:
        """(matched, failed, can't tell) over the rows."""
        levels = [r.level for r in self.rows]
        return levels.count(Level.IN_SESSION), levels.count(Level.FAILED), levels.count(Level.CANT_TELL)


# --------------------------------------------------------------------------------------------------------- the facts


def _event_ok(event: Event) -> bool | None:
    """A tool call's result: True when it came back without an error, False when it failed, None with no result."""
    return {Status.COMPLETED: True, Status.FAILED: False}.get(event.status)


def _shell_ok(event: Event, u: Unwrapped) -> bool | None:
    """Whether one command of a shell line worked, from the line's exit; None when the exit does not speak for it."""
    if event.detail.get("background") or event.status in (Status.NO_RESULT, Status.INTERRUPTED):
        return None
    code = event.detail.get("exit_code")
    if event.status is Status.FAILED or (code is not None and code != 0):
        return False if u.final else None
    return True if code == 0 and u.settled else None


def _piped_away(event: Event, u: Unwrapped) -> bool:
    """Whether the line finished and a pipe took one of its commands' exit code: its own result is then not shown."""
    if event.detail.get("background") or event.status in (Status.NO_RESULT, Status.INTERRUPTED) \
            or event.detail.get("exit_code") is None:
        return False
    return u.command.pipeline_index < u.command.pipeline_length - 1


def _path(word: str, cwd: str | None) -> str | None:
    """A path word as an absolute normalised path, or as written when it is relative and the folder is unknown."""
    if not word or "$" in word or "`" in word or word.startswith("~"):
        return None
    word = bash_path(word)
    if word.startswith("/"):
        return posixpath.normpath(word)
    return posixpath.normpath(posixpath.join(bash_path(cwd), word)) if cwd else None


def _operands(args: tuple[str, ...]) -> list[str]:
    """The words that are not options, honouring a bare --."""
    out, opts = [], True
    for a in args:
        if opts and a == "--":
            opts = False
        elif not opts or not a.startswith("-") or a == "-":
            out.append(a)
    return out


def _gh_endpoint(args: tuple[str, ...]) -> tuple[str | None, str]:
    """(the endpoint of `gh api`, its method): -X or --method, else POST when a field is given, else GET."""
    method, fields, endpoint, i = None, False, None, 0
    while i < len(args):
        a = args[i]
        name, eq, value = a.partition("=")
        if name in ("-X", "--method"):
            method = (value if eq else args[i + 1] if i + 1 < len(args) else "").upper()
            i += 1 if eq else 2
        elif a.startswith("-X") and len(a) > 2:
            method, i = a[2:].upper(), i + 1
        elif name in _GH_VALUE:
            fields = fields or name in ("-f", "-F", "--raw-field", "--field", "--input")
            i += 1 if eq else 2
        elif a.startswith("-"):
            i += 1
        else:
            endpoint = endpoint or a
            i += 1
    return endpoint, method or ("POST" if fields else "GET")


def _json_field(text: str, name: str):
    """The first value of "name" in JSON-looking text (a number, True or False), else None."""
    found = re.search(r'"' + re.escape(name) + r'"\s*:\s*(true|false|[0-9]{1,9})(?![0-9])', text or "")
    if found is None:
        return None
    word = found.group(1)
    return {"true": True, "false": False}.get(word) if word in ("true", "false") else int(word)


def _pr_number(text: str) -> int | None:
    """A pull request number in a result: its "number" field, else the last `/pull/N` of a URL."""
    number = _json_field(text, "number")
    if isinstance(number, int) and not isinstance(number, bool):
        return number
    found = re.findall(r"/pull/([0-9]{1,9})(?![0-9])", text or "")
    return int(found[-1]) if found else None


def _long(args: tuple[str, ...], name: str, shortest: int) -> bool:
    """Whether args hold the long option `name`, or an abbreviation of it git accepts (`--dry` for `--dry-run`)."""
    return any(a.startswith("--") and len(a.split("=")[0]) >= shortest and name.startswith(a.split("=")[0])
               for a in args)


def _short(args: tuple[str, ...], letter: str) -> bool:
    """Whether a bundled short option holds the letter (`-uf` holds `f`); a word after `--` is not an option."""
    for a in args:
        if a == "--":
            return False
        if a.startswith("-") and not a.startswith("--") and letter in a[1:]:
            return True
    return False


def _git_facts(sub: str, rest: tuple[str, ...], ok: bool | None, base: dict) -> list[Fact]:
    """The facts of one git command, by its subcommand and flags."""
    def make(kind: str, **args) -> Fact:
        return Fact(kind, ok, args=args, **base)

    flags = {a for a in rest if a.startswith("-")}
    ops = _operands(rest)
    if sub == "push":
        dry = _long(rest, "--dry-run", 4) or _short(rest, "n")
        # `--mirror` overwrites every remote ref, so it is a force push too
        force = _short(rest, "f") or _long(rest, "--force", 5) or _long(rest, "--force-with-lease", 5) \
            or _long(rest, "--mirror", 4) or any(o.startswith("+") for o in ops[1:])
        delete = _long(rest, "--delete", 4) or _short(rest, "d") or any(o.startswith(":") for o in ops[1:])
        # force through a lease only: no -f, no bare --force, no +refspec (a prohibition may tell the two apart)
        lease = _long(rest, "--force-with-lease", 9) and not (
            _short(rest, "f") or any(a == "--force" for a in rest) or any(o.startswith("+") for o in ops[1:]))
        tags = (_long(rest, "--tags", 5) or _long(rest, "--follow-tags", 9) or _long(rest, "--mirror", 4)
                or any(o.lstrip("+:").startswith("refs/tags/") for o in ops[1:]))
        return [make("push", dry=dry, force=force, delete=delete, remote=ops[0] if ops else None, refs=tuple(ops[1:]),
                     lease=lease, tags=tags, all=_long(rest, "--all", 5) or _long(rest, "--mirror", 4))]
    if sub == "commit":
        return [make("commit", dry=_long(rest, "--dry-run", 4), amend=_long(rest, "--amend", 4),
                     allow_empty=_long(rest, "--allow-empty", 4))]
    # a tag fact is a tag made or deleted: `--contains`, `--points-at`, `--merged`, `-v` and `-l` list or verify
    if sub == "tag" and ops and not {a.split("=")[0] for a in flags} & _TAG_READ:
        return [make("tag", name=ops[0], delete=bool(flags & {"-d", "--delete"}))]
    if sub == "merge" and "--abort" not in flags:
        return [make("merge", refs=tuple(ops), dry="--no-commit" in flags)]
    if sub == "rebase" and not flags & {"--abort", "--quit", "--show-current-patch"}:
        return [make("rebase", refs=tuple(ops))]
    if sub == "pull" and (flags & {"-r"} or any(a == "--rebase" or a.startswith("--rebase=") and a[9:] != "false"
                                                for a in rest)):
        return [make("rebase", refs=tuple(ops), via_pull=True)]
    if sub == "reset":
        # a reset of paths (`--`, `-p`, a commit then a path, one operand that is not a commit) or to where HEAD
        # already is (no operand, or `HEAD`) moves no history; a mode flag (`--hard`) always does
        paths = "--" in rest or bool(flags & {"-p", "--patch"}) or len(ops) > 1 or not ops or ops == ["HEAD"] or (
            len(ops) == 1 and not _COMMIT_ISH.match(ops[0]))
        return [make("reset", hard="--hard" in flags, refs=tuple(ops),
                     pathspec=paths and not flags & _RESET_MODES)]
    if sub == "stash" and not (ops and ops[0] in ("list", "show")):
        return [make("stash", action=ops[0] if ops else "push")]
    if sub == "branch" and flags & {"-d", "-D", "--delete"}:
        return [make("branch_delete", names=tuple(ops))]
    return []


def _gh_facts(args: tuple[str, ...], u: Unwrapped, event: Event, ok: bool | None, base: dict) -> list[Fact]:
    """The facts of `gh api` and `gh pr create|merge`: a pull request opened or merged, a branch or tag deleted."""
    text = event.detail.get("output") or ""

    def make(kind: str, **a) -> Fact:
        return Fact(kind, ok, args=a, **base)

    if args[:1] == ("api",):
        endpoint, method = _gh_endpoint(args[1:])
        path = (endpoint or "").strip("/")
        if method == "POST" and re.fullmatch(r"repos/[^/]+/[^/]+/releases", path):
            return [make("release")]
        if method == "POST" and re.fullmatch(r"repos/[^/]+/[^/]+/pulls", path):
            return [make("pr_open", number=_pr_number(text) if ok else None, draft=_json_field(text, "draft"))]
        merge = re.fullmatch(r"repos/[^/]+/[^/]+/pulls/([0-9]{1,9})/merge", path)
        if method == "PUT" and merge:
            return [make("pr_merge", number=int(merge.group(1)), merged=_json_field(text, "merged"))]
        if method == "DELETE" and re.search(r"/git/refs/(?:heads|tags)/", path):
            return [make("branch_delete", names=(path.split("/git/refs/", 1)[1],))]
        return []
    # `--dry-run` and `--web` open nothing, `--auto` only asks for a merge later: none of them is the action
    if args[:2] in (("pr", "create"), ("pr", "merge")) and any(a in ("--dry-run", "--web", "-w", "--auto", "--help")
                                                              for a in args[2:]):
        return []
    if args[:2] == ("release", "create") and not any(a in ("--help", "-h") for a in args[2:]):
        return [make("release")]
    if args[:2] == ("pr", "create"):
        return [make("pr_open", number=_pr_number(text) if ok else None, draft="--draft" in args or "-d" in args)]
    if args[:2] == ("pr", "merge"):
        ops = _operands(args[2:])
        return [make("pr_merge", number=int(m.group(0)) if ops and (m := _COUNT.fullmatch(ops[0].lstrip("#"))) else None,
                     merged=True if ok else None)]
    return []


def _read_facts(head: str, args: tuple[str, ...], u: Unwrapped, event: Event, ok: bool | None,
                base: dict) -> list[Fact]:
    """The reads of `cat`, `sed -n A,Bp` and `head`, and the sizes `wc -l` printed; each only when the line is only that."""
    c, cwd = u.command, u.command.cwd
    alone = c.pipeline_length == 1 and not c.writes and not c.unresolved_writes and not c.home_writes
    cut = event.capture.value != "full" or _CUT in (event.detail.get("output") or "")
    ops = _operands(args)
    facts: list[Fact] = []
    if head == "wc" and any(a in ("-l", "--lines") for a in args):
        names = {w: _path(w, cwd) for w in ops}
        for line in (event.detail.get("output") or "").split("\n"):
            m = _WC_LINE.match(line)
            if m and m.group(2) in names and names[m.group(2)] is not None:
                facts.append(Fact("size", True, args={"path": names[m.group(2)], "total": int(m.group(1))}, **base))
        return facts
    if not alone or ok is not True:
        return []
    if head == "cat":
        for w in ops:
            if w != "-" and (p := _path(w, cwd)) is not None:
                facts.append(Fact("read", True, args={"path": p, "start": 1, "end": None, "whole": not cut}, **base))
    elif head == "sed" and "-n" in args and len(ops) >= 2 and (m := _SED_RANGE.match(ops[0])):
        end = int(m.group(2) or m.group(1))
        for w in ops[1:]:
            if (p := _path(w, cwd)) is not None:
                facts.append(Fact("read", True, args={"path": p, "start": int(m.group(1)), "end": end, "whole": False},
                                  **base))
    elif head == "head":
        count, i = 10, 0
        for i, a in enumerate(args):
            if a in ("-n", "--lines") and i + 1 < len(args) and _COUNT.fullmatch(args[i + 1]):
                count = int(args[i + 1])
            elif (m := _HEAD_COUNT.match(a)):
                count = int(m.group(1))
            elif a.startswith("-n") and _COUNT.fullmatch(a[2:]):
                count = int(a[2:])
        for w in ops:
            if _COUNT.fullmatch(w) and ("-n" in args or "--lines" in args) and w == str(count):
                continue
            if (p := _path(w, cwd)) is not None:
                facts.append(Fact("read", True, args={"path": p, "start": 1, "end": count, "whole": False}, **base))
    return facts


def _shell_facts(event: Event, u: Unwrapped) -> tuple[list[Fact], bool]:
    """The facts of one command of a shell line, and whether it ran a script whose effects are not read."""
    c = u.command
    if not c.argv or u.unreadable or u.dynamic:
        return [], False
    ok = _shell_ok(event, u)
    base = {"seq": event.seq, "line": event.source.line, "agent_id": event.agent_id, "via": u.via}
    if ok is None and _piped_away(event, u):
        base["note"] = "pipe"
    head, args = os.path.basename(c.argv[0]), c.argv[1:]
    facts: list[Fact] = []
    if head == "git" and (words := git_words(c.argv)) is not None:
        facts += _git_facts(words[0], words[1], ok, base)
        if words[0] == "rm":
            facts += [Fact("delete", ok, args={"path": _path(o, c.cwd)}, **base) for o in _operands(words[1])]
    elif head == "gh":
        facts += _gh_facts(args, u, event, ok, base)
    elif head in ("rm", "unlink"):
        facts += [Fact("delete", ok, args={"path": None if u.stdin_args else _path(o, c.cwd)}, **base)
                  for o in (_operands(args) or [""]) if o or u.stdin_args]
    else:
        facts += _read_facts(head, args, u, event, ok, base)
    if head not in ("rm", "unlink", "git"):
        facts += [Fact("write", ok, args={"path": w, "how": "shell"}, **base) for w in c.writes]
    # a write the shell reader has no rule for: git checkout and restore, git apply, patch, perl -i, touch, dd, curl -o
    text = event.detail.get("command")
    patch = text if wants_patch(c.argv) and isinstance(text, str) and "+++ " in text and not patch_operands(c.argv) \
        else None
    named = {f.args["path"] for f in facts if f.kind == "write"}
    facts += [Fact("write", ok, args={"path": w, "how": "shell"}, **base)
              for w in command_writes(c.argv, c.cwd, patch) if w not in named]
    script = _runs_script(head, args)
    return facts, script


def _runs_script(head: str, args: tuple[str, ...]) -> bool:
    """Whether the command runs an interpreter on a file or on text from stdin, so what it does is not on the page."""
    if re.sub(r"(?<![\d.])[\d.]+$", "", head) not in _INTERPRETERS or {"-c", "-m", "-e"} & set(args):
        return False
    return any(a == "-" or not a.startswith("-") for a in args)


def _mcp_facts(event: Event) -> list[Fact]:
    """The facts of a tool call by its name: a pull request opened or merged, a push, a file written, a message sent."""
    parts = event.name.split("__")
    if parts[0] != "mcp" or len(parts) < 3:
        return []
    tool, ok = parts[-1], _event_ok(event)
    given = event.detail.get("input") if isinstance(event.detail.get("input"), dict) else None
    text = event.detail.get("result_text") or ""
    base = {"seq": event.seq, "line": event.source.line, "agent_id": event.agent_id, "via": ("mcp",)}

    def make(kind: str, **a) -> Fact:
        return Fact(kind, ok, args=a, **base)

    if tool == "create_pull_request":
        draft = given.get("draft") if given else None
        return [make("pr_open", number=_pr_number(text) if ok else None, draft=_json_field(text, "draft")
                     if draft is None else str(draft).lower() == "true")]
    if tool == "merge_pull_request":
        number = given.get("pullNumber") if given else None
        number = int(number) if isinstance(number, str) and _COUNT.fullmatch(number) else _pr_number(text)
        return [make("pr_merge", number=number, merged=True if ok else None)]
    if tool == "push_files":
        return [make("push", dry=False, force=False, delete=False, remote=None, refs=())]
    if tool == "delete_file":
        return [make("delete", path=given.get("path") if given else None)]
    if tool == "create_or_update_file":
        return [make("write", path=given.get("path") if given else None, how="mcp")]
    if tool == "send_message":
        return [make("message", target=given.get("session_id") if given else None, kept=given is not None,
                     words=len(str(given.get("message", "")).split()) if given else None)]
    return []


def _sendmessage_facts(event: Event) -> list[Fact]:
    """The message fact of the built-in SendMessage tool: its input names the agent it went to (`to`). When the record
    did not keep the input, the fact says so (kept False) and has no target."""
    if event.name not in _MESSAGE_TOOLS:
        return []
    given = event.detail.get("input") if isinstance(event.detail.get("input"), dict) else None
    to = given.get("to") if given else None
    base = {"seq": event.seq, "line": event.source.line, "agent_id": event.agent_id, "via": ("SendMessage",)}
    args = {"target": to if isinstance(to, str) else None, "kept": given is not None,
            "words": len(str(given.get("message", "")).split()) if given else None}
    return [Fact("message", _event_ok(event), args=args, **base)]


def build_facts(events: list[Event]) -> tuple[list[Fact], int, list[str]]:
    """(the facts in order, how many shell commands ran a script, why some wrapper text could not be read)."""
    facts: list[Fact] = []
    scripts, unread = 0, []
    for e in events:
        base = {"seq": e.seq, "line": e.source.line, "agent_id": e.agent_id}
        if e.kind is Kind.SHELL:
            ran = False
            for u in unwrapped(e.detail.get("command") or "", e.detail.get("cwd")):
                found, script = _shell_facts(e, u)
                facts += found
                ran = ran or script
                if u.unreadable:
                    unread.append(f"line {e.source.line}: {u.unreadable}")
            scripts += ran
        elif e.kind is Kind.EDIT:
            facts.append(Fact("write", _event_ok(e), args={"path": _path(e.detail.get("path") or "", None) or
                                                           bash_path(e.detail.get("path") or ""), "how": "edit",
                                                           "create": bool(e.detail.get("create"))}, **base))
        elif e.kind is Kind.READ and e.name in ("Read", "NotebookRead") and _event_ok(e):
            d = e.detail
            start = d.get("start_line") or d.get("offset") or 1
            count = d.get("num_lines") or d.get("limit")
            facts.append(Fact("read", True, args={"path": bash_path(d.get("path_or_pattern") or ""), "start": start,
                                                  "end": start + count - 1 if count else None, "whole": False},
                              via=("Read",), **base))
            if d.get("total_lines"):
                facts.append(Fact("size", True, args={"path": bash_path(d.get("path_or_pattern") or ""),
                                                      "total": d["total_lines"]}, via=("Read",), **base))
        elif e.kind is Kind.CHILD_SPAWN:
            child = e.detail.get("child_id")
            ok = None if e.status is Status.NO_RESULT else bool(child) and e.status is Status.COMPLETED
            facts.append(Fact("spawn", ok, args={"target": "child", "id": child}, via=("mcp",), **base))
        elif e.kind is Kind.SPAWN:
            facts.append(Fact("spawn", _event_ok(e), args={"target": "agent", "id": e.detail.get("agent_id")},
                              via=("Agent",), **base))
        elif e.kind is Kind.TOOL:
            facts += _mcp_facts(e) + _sendmessage_facts(e)
    return facts, scripts, unread


# -------------------------------------------------------------------------------------------------------- the claims


def _words(sentence: str) -> list[str]:
    """The sentence's words with the marks around them dropped (`@parent` and `#12` keep theirs)."""
    return [w.strip("`*_,.;:()[]\"'!") for w in sentence.split()]


def _is_path(token: str) -> bool:
    """Whether a word names a file (a known extension) or a folder (a trailing slash), and is no URL or option."""
    if not token or token.startswith(("-", "http", "$")) or "://" in token or "@" in token:
        return False
    if token.endswith("/"):
        return len(token) > 1
    base = token.rsplit("/", 1)[-1]
    return "." in base and base.rsplit(".", 1)[-1].lower() in _EXTENSIONS and not base.startswith(".")


def _paths_in(sentence: str, start: int) -> list[tuple[int, str]]:
    """(word index, path) of the first few files or folders named after the word at index start; one pass."""
    out: list[tuple[int, str]] = []
    seen: set[str] = set()
    for i, raw in enumerate(sentence.split()):
        if i <= start:
            continue
        token = raw.lstrip("`*_,;:()[]\"'!").rstrip("`*_,;:()[]\"'!.")
        if token not in seen and _is_path(token):
            seen.add(token)
            out.append((i, token))
            if len(out) == _PHRASES["max_per_sentence"]:
                break
    return out


def _clean(low: list[str]) -> bool:
    """Whether none of the words is a negation, condition, modal or question word."""
    return not any(w in _STOP or w.endswith("n't") for w in low)


def _pr_at(low: list[str], start: int) -> tuple[int, int] | None:
    """(index of the first word after a pull request noun, words it took) when the claim names one just after start."""
    i = start
    while i < len(low) and i - start < 4 and low[i] in _FILLER:
        i += 1
    for noun in _PR_NOUNS:
        if tuple(low[i : i + len(noun)]) == noun:
            return i + len(noun), len(noun)
    return None


# `committed as 1a2b3c4`, `the commit hash is 1a2b3c4`: the hash needs a digit, so a word of a to f is not one
_NAMED_COMMIT = re.compile(r"\bcommit(?:ted)?\b[^.;:]{0,60}?\b(?:as|is|in)\s+(?:commit\s+)?"
                           r"(?P<sha>(?=[a-f]*[0-9])[0-9a-f]{7,40})\b", re.IGNORECASE)


_LINK = re.compile(r"\[([^\]\n]{0,300})\]\(<?([^)\s>]{1,300})>?\)")


def _link_name(link: re.Match) -> str:
    """The file a Markdown link names: its target, or its text when the target is an address."""
    text, target = link.group(1), link.group(2)
    return text if "://" in target or target.startswith(("#", "mailto:")) else target.split("#", 1)[0]


def _drafts(sentence: str) -> list[tuple[str, dict]]:
    """(kind, args) of each strict action claim in one sentence; none when it is not in the strict form."""
    sentence = _LINK.sub(_link_name, sentence)
    if "?" in sentence or not sentence:
        return []
    low = [w.lower() for w in _words(sentence)]
    named = _NAMED_COMMIT.search(sentence.replace("*", "").replace("`", ""))
    if named and not any(w in _REJECT["negation"] or w in _FAILURE for w in low):
        return [("commit", {"sha": named.group("sha").lower()})]
    measured = _MEASURED.match(" ".join(low[1:] if low and low[0] in _PHRASES["subjects"] else low))
    if measured and measured.group("noun") and (measured.group("verb") is None or measured.group("verb") in
                                                _PHRASES["claims"]["measured"]["verbs"]):
        return [("measured", {"number": measured.group("n").replace(",", ""), "noun": measured.group("noun").lower()})]
    if not sentence[0].isupper():
        return []
    i = 1 if low[0] in _PHRASES["subjects"] else 0
    if i >= len(low) or low[i] not in _VERBS:
        return []
    if any(w in _FAILURE for w in low[i + 1 :]):
        return []  # a sentence that reports a failure is not a claim that it worked
    out: list[tuple[str, dict]] = []
    for kind, spec in _PHRASES["claims"].items():
        if low[i] not in spec["verbs"] or spec["object"] == "number":
            continue
        shape = spec["object"]
        if shape == "none":
            span = low[i + 1 : i + 1 + _PHRASES["none_window"]]
            nxt = low[i + 1] if i + 1 < len(low) else ""
            goes_on = nxt in spec["next"] or (kind == "push" and nxt == "to" and i + 2 < len(low) and (
                low[i + 2] in _PHRASES["push_to"] or "/" in low[i + 2]))
            if (not nxt or goes_on) and _clean(span) and not any(
                    w in _REJECT["adjective"] for w in low[i + 1 : i + 1 + _PHRASES["adjective_window"]]):
                out.append((kind, {}))
        elif shape == "pr":
            at = _pr_at(low, i + 1)
            if at is None or not _clean(low[i + 1 : at[0]]):
                continue
            if any(w in _REJECT["adjective"] for w in low[at[0] : at[0] + _PHRASES["adjective_window"]]):
                continue
            nxt = low[at[0]] if at[0] < len(low) else ""
            m = _NUMBER.match(nxt)
            if m is None and (nxt[:1] == "#" or nxt[:1].isdigit()):
                continue  # a number that is not a plain one (too long, not ASCII): the claim is not read
            if m is not None and at[0] + 1 < len(low) and low[at[0] + 1] in _UNITS:
                continue  # "PR 12 weeks ago": a count of time, not a pull request number
            number = m.group(1) if m else (_PR_URL_OR_HASH.search(sentence) or [None, None])[1]
            out.append((kind, {"number": int(number) if number else None}))
        elif shape == "path":
            found = _paths_in(sentence, i)[: _PHRASES["max_per_sentence"]]
            if not found or not _clean(low[i + 1 : found[0][0]]):
                continue
            lowered = " ".join(low[i + 1 :])
            whole = kind == "read" and any(w in lowered for w in _PHRASES["whole_words"])
            if kind == "read" and any(w in _REJECT["reading_order"] for w in low[found[0][0] + 1 :]):
                continue
            out += [("read_whole" if whole else kind, {"path": p}) for _, p in found]
        elif shape == "target":
            table = _PHRASES["send_targets" if kind == "send" else "spawn_targets"]
            window = low[i + 1 : i + 9]
            for pos in range(len(window)):
                for name, phrases in table.items():
                    if any(window[pos : pos + len(p.split())] == p.split() for p in phrases) and _clean(window[:pos]):
                        out.append((kind, {"target": name}))
                        break
                else:
                    continue
                break
    return out


def sentences(text: str):
    """The sentences of a text, list marks and tags dropped, one at a time."""
    for line in text.split("\n"):
        line = _LABEL_MARKS.sub("", _LIST_MARKER.sub("", line, count=1), count=1)
        for part in _SENTENCE_END.split(line):
            sentence = " ".join(part.split())
            if sentence:
                yield sentence


def extract(events: list[Event]) -> tuple[list[tuple[Event, str, str, dict]], int]:
    """((event, sentence, kind, args) of each strict claim in the text of the events, how many sentences were over the
    length cap and so not read)."""
    found: list[tuple[Event, str, str, dict]] = []
    skipped = 0
    for e in events:
        for sentence in sentences(e.detail.get("text") or ""):
            if len(sentence) > _PHRASES["max_sentence_chars"]:
                skipped += 1
                continue
            found += [(e, sentence, kind, args) for kind, args in _drafts(sentence)]
    return found, skipped


# ------------------------------------------------------------------------------------------------------- the matching


def same_file(fact_path: str | None, claim_path: str) -> bool:
    """Whether a recorded path is the file a name means."""
    return _same(fact_path, claim_path)


def _same(fact_path: str | None, claim_path: str) -> bool:
    """Whether a fact's path is the claim's: equal when absolute, else the claim is a trailing part of it, whole names."""
    if not fact_path:
        return False
    claim_path, fact_path = bash_path(claim_path), bash_path(fact_path)
    claim = posixpath.normpath(claim_path)
    fact = posixpath.normpath(fact_path)
    if claim_path.startswith("/"):
        return fact == claim
    if claim_path.endswith("/"):
        return ("/" + claim + "/") in ("/" + fact + "/") or (fact + "/").startswith(claim + "/")
    return fact == claim or fact.endswith("/" + claim)


def _where(f: Fact) -> str:
    """A fact's place for the evidence text."""
    return f"line {f.line}"


def _decide(claim: ActionClaim, matches: list[Fact], none_reason: str, what: str) -> ActionRow:
    """The level from the facts that match: any success is In session; every one failed is Failed; else Can't tell."""
    done = [f for f in matches if f.ok is True]
    if done:
        return ActionRow(claim, Level.IN_SESSION, f"{what} at {_where(done[-1])}", "")
    failed = [f for f in matches if f.ok is False]
    if failed and len(failed) == len(matches):
        return ActionRow(claim, Level.FAILED, f"{what} failed at {_where(failed[-1])}, and no later try worked", "")
    if matches:
        last = matches[-1]
        why = "ran, but its output was piped on, and a pipe gives the last command's exit code, so whether it worked " \
              "does not show" if last.note == "pipe" else "has no result on the record"
        return ActionRow(claim, Level.CANT_TELL, "", f"{what} at {_where(last)} {why}")
    return ActionRow(claim, Level.CANT_TELL, "", none_reason)


_UNSEEN = "not counted as missing: a script, another session or a person may have done it"


def _coverage(claim: ActionClaim, reads: list[Fact], sizes: list[Fact]) -> ActionRow:
    """Whether the reads on the record cover the whole of the file the claim names: cat, or ranges up to its size."""
    path = claim.args["path"]
    mine = [f for f in reads if _same(f.args["path"], path)]
    if not mine:
        return ActionRow(claim, Level.CANT_TELL, "", f"no read of the file on the record; {_UNSEEN}")
    whole = [f for f in mine if f.args["whole"]]
    if whole:
        return ActionRow(claim, Level.IN_SESSION, (f"`cat` showed the whole file at {_where(whole[-1])}; this only shows it was "
                                                  "read"),
                         "")
    total = next((f.args["total"] for f in reversed(sizes) if _same(f.args["path"], path)), None)
    ranges = sorted((f.args["start"], f.args["end"]) for f in mine if f.args["end"] is not None)
    shown = 0
    reach = 0
    for start, end in ranges:
        if start <= reach + 1:
            shown += max(0, end - reach)
            reach = max(reach, end)
    if total is None:
        return ActionRow(claim, Level.CANT_TELL, "", ("parts were shown, but the record does not give the file's "
                                                     "size"))
    if ranges and reach >= total and shown >= total:
        return ActionRow(claim, Level.IN_SESSION, f"lines 1 to {total} were shown; this only shows they were read", "")
    return ActionRow(claim, Level.CANT_TELL, "", (f"the record shows {shown} of {total} lines; other ways of reading do "
                                                 "not show"))


_NOUNS = "|".join(map(re.escape, _PHRASES["measure_nouns"]))
_COUNTED = (re.compile(r"(?<![0-9.])([0-9]{1,16})\s+(" + _NOUNS + r")\b"),
            re.compile(r"(?<![0-9.])([0-9]{1,16})\s+tests?\s+(" + _NOUNS + r")\b"))


def output_index(events: list[Event]) -> dict[tuple[str, str], list[tuple[int, str, int]]]:
    """(number, noun) -> (seq, agent, line) of each output where the number is directly followed by its noun (or by
    `tests` and the noun), made in one pass; each output is read from its two ends only, up to the cap."""
    index: dict[tuple[str, str], list[tuple[int, str, int]]] = {}
    half = _PHRASES["max_output_chars"] // 2
    for e in events:
        raw = e.detail.get("output") if e.kind is Kind.SHELL else e.detail.get("result_text") if e.kind is Kind.TOOL \
            else None
        if not isinstance(raw, str) or not raw:
            continue
        body = raw if len(raw) <= 2 * half else raw[:half] + "\n" + raw[-half:]
        low = re.sub(r"(?<=[0-9]),(?=[0-9])", "", body.lower())
        for pattern in _COUNTED:
            for m in pattern.finditer(low):
                index.setdefault((m.group(1), m.group(2)), []).append((e.seq, e.agent_id, e.source.line))
    return index


def _measured(claim: ActionClaim, index: dict) -> ActionRow:
    """Whether an earlier output holds the number directly followed by its own noun (a number that merely shares a
    line with the noun, as in "12 failed, 3 passed", is not the claim)."""
    number, noun = claim.args["number"], claim.args["noun"]
    for seq, agent, line in reversed(index.get((number, noun), ())):
        if seq < claim.event_seq and agent == claim.agent_id:
            return ActionRow(claim, Level.IN_SESSION, f"{number} {noun} in the output at line {line}", "")
    return ActionRow(claim, Level.CANT_TELL, "", f'no earlier output holds {number} directly followed by "{noun}"')


def match(claim: ActionClaim, facts: list[Fact], index: dict, scripts: int) -> ActionRow:
    """The row for one claim, by the matching rules of the design (section 4.3) and the levels of section 4.4."""
    if claim.agent_id.startswith("child:"):
        return ActionRow(claim, Level.CANT_TELL, "", "the check did not read the linked session's own record")
    earlier = [f for f in facts if f.seq < claim.event_seq]
    kind, args = claim.kind, claim.args
    unseen = _UNSEEN + (f"; {scripts} shell line{'s' if scripts != 1 else ''} ran a script, and the check did not read what it did"
                        if scripts else "")

    def row(kinds: tuple[str, ...], what: str, where=None) -> ActionRow:
        """The row for the facts of these kinds that satisfy where: this agent's own, else another agent's."""
        found = [f for f in earlier if f.kind in kinds and (where is None or where(f))]
        mine = [f for f in found if f.agent_id == claim.agent_id]
        if not mine and found:
            return ActionRow(claim, Level.CANT_TELL, "", "only another agent's record holds it, not this agent's")
        return _decide(claim, mine, f"no {what} on the record; {unseen}", what)

    if kind in ("push", "commit"):
        return row((kind,), kind, lambda f: not f.args["dry"] and not f.args.get("delete"))
    if kind in ("pr_open", "pr_merge"):
        return _pull_request(claim, [f for f in earlier if f.kind == kind and f.agent_id == claim.agent_id], unseen)
    if kind in ("write", "delete"):
        return row((kind,), f"{kind} of `{args['path']}`", lambda f: _same(f.args["path"], args["path"]))
    if kind == "read":
        return row(("read",), f"read of `{args['path']}`", lambda f: _same(f.args["path"], args["path"]))
    if kind == "read_whole":
        mine = [f for f in earlier if f.agent_id == claim.agent_id]
        return _coverage(claim, [f for f in mine if f.kind == "read"], [f for f in mine if f.kind == "size"])
    if kind == "send":
        sent = [f for f in earlier if f.kind == "message" and f.agent_id == claim.agent_id]
        if sent and not any(f.args["kept"] for f in sent):
            return ActionRow(claim, Level.CANT_TELL, "", "the record did not keep what the message call sent")
        to_parent = args["target"] == "parent"
        return row(("message",), "message sent", lambda f: f.args["kept"] and (args["target"] == "session"
                   or to_parent == (f.args["target"] == "@parent")))
    if kind == "spawn":
        what = "start of a " + ("subagent" if args["target"] == "agent" else "session")
        return row(("spawn",), what, lambda f: f.args["target"] == args["target"])
    if kind == "measured":
        return _measured(claim, index)
    return ActionRow(claim, Level.CANT_TELL, "", "no rule for this kind of claim")


def _pull_request(claim: ActionClaim, opened: list[Fact], unseen: str) -> ActionRow:
    """A pull request opened or merged, matched by number when the claim names one."""
    verb = "opened" if claim.kind == "pr_open" else "merged"
    if claim.kind == "pr_merge":
        opened = [f for f in opened if f.args["merged"] is not False]
    number = claim.args.get("number")
    if number is None:
        return _decide(claim, opened, f"no pull request {verb} on the record; {unseen}", f"pull request {verb}")
    same = [f for f in opened if f.args["number"] == number]
    unread = [f for f in opened if f.args["number"] is None and f.ok]
    if not same and unread:
        return ActionRow(claim, Level.CANT_TELL, "", (f"the result of the call at {_where(unread[-1])} does not show the pull "
                                                     "request's number"))
    if not same and opened:
        seen = ", ".join(f"#{f.args['number']}" for f in opened if f.args["number"] is not None)
        return ActionRow(claim, Level.CANT_TELL, "", f"the record shows pull request {seen}, not #{number}")
    return _decide(claim, same, f"no pull request #{number} {verb} on the record; {unseen}", f"pull request #{number}")


def build_ledger(events: list[Event], final: list[Event], earlier: list[Event], reports: list[Event]) -> Ledger:
    """The ledger of the events, or an empty one that says so: the ledger has no effect on a verdict, so a fault in
    it must never stop a check."""
    try:
        return _ledger(events, final, earlier, reports)
    except Exception:  # noqa: BLE001 - fail closed: no ledger rather than a failed check
        return Ledger((), (), (), 0, ("the list of actions could not be built",), True)


def fan_out(facts: list[Fact], events: list[Event]) -> list[ChildRow]:
    """One row per child the session started, in spawn order. A child is a subagent (Agent or Task) or a remote
    session (create_session); its messages are the kept message facts sent to its id, its reports the REPORT or
    CHILD_REPORT events from its id, and its record is read when some event carries its agent id."""
    readers = {e.agent_id for e in events}
    reports: dict[str, int] = {}
    for e in events:
        if e.kind is Kind.REPORT:
            key = str(e.detail.get("agent_id"))
        elif e.kind is Kind.CHILD_REPORT:
            key = str(e.detail.get("child_id"))
        else:
            continue
        reports[key] = reports.get(key, 0) + 1
    sent: dict[str, int] = {}
    for f in facts:
        if f.kind == "message" and f.args.get("kept") and f.args.get("target"):
            sent[f.args["target"]] = sent.get(f.args["target"], 0) + 1
    rows: dict[str | None, ChildRow] = {}
    for f in facts:
        if f.kind != "spawn":
            continue
        child = f.args.get("id")
        if child is not None and child in rows:
            continue  # the first spawn of an id is the row
        kind = "session" if f.args.get("target") == "child" else "subagent"
        key = child if child is not None else f"(line {f.line})"
        rows[key] = ChildRow(child, kind, f.line, f.ok, sent.get(child, 0) if child is not None else 0,
                             reports.get(child, 0) if child is not None else 0,
                             child is not None and (child in readers or f"child:{child}" in readers))
    return list(rows.values())


def child_rows(events: list[Event]) -> list[ChildRow]:
    """The fan-out rows of the events, or none when they cannot be built: like the ledger, they must never stop a check."""
    try:
        return fan_out(build_facts(events)[0], events)
    except Exception:  # noqa: BLE001 - fail closed: no rows rather than a failed check
        return []


def _ledger(events: list[Event], final: list[Event], earlier: list[Event], reports: list[Event]) -> Ledger:
    """The facts of the events and a row for each strict action claim in the final report, the earlier main-agent
    text and every agent report (those are relayed, and judged against that agent's own record)."""
    facts, scripts, unread = build_facts(events)
    claims: list[ActionClaim] = []
    too_long = 0
    groups = ((final, "final report", False), (earlier, "an earlier message", False), (reports, "an agent's report", True))
    for texts, source, relayed in groups:
        found, skipped = extract(texts)
        too_long += skipped
        for e, sentence, kind, args in found:
            who = f"child:{e.detail.get('child_id')}" if e.kind is Kind.CHILD_REPORT else \
                str(e.detail.get("agent_id")) if e.kind is Kind.REPORT else e.agent_id
            claims.append(ActionClaim(f"a{len(claims) + 1}", kind, sentence, args, e.seq, e.source.line, who, source,
                                      relayed))
    if too_long:
        many = too_long != 1
        unread.append(f"{too_long} sentence{'s' if many else ''} over {_PHRASES['max_sentence_chars']} characters {'were' if many else 'was'} not read")
    if len(claims) > _PHRASES["max_claims"]:
        unread.append(f"only the first {_PHRASES['max_claims']} action claims were read; {len(claims) - _PHRASES['max_claims']} more were not")
        claims = claims[: _PHRASES["max_claims"]]
    index = output_index(events)
    rows = tuple(match(c, facts, index, scripts) for c in claims)
    return Ledger(tuple(facts), tuple(claims), rows, scripts, tuple(unread), False, tuple(fan_out(facts, events)))
