"""Shell parser: commands inside shell strings, xargs and loops."""

import os
import re
from collections import Counter
from dataclasses import dataclass, replace

from .shell_closed import opaque, running_functions, shell_call
from .shell_data import _ASSIGN, _KEYWORDS, _LAUNCHERS, _LIMITS, _POSIX_SHELLS, _SHELLS, _UNWRAP, UNREAD
from .shell_group import PLAIN_COUNT
from .shell_lex import POSIX_TEXT, _lex, _NotRead, _TooBig
from .shell_parse import _parse
from .shell_sets import _definitions, all_words, function_names
from .shell_tree import SimpleCommand, _unwrap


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
    return shell_call(argv)[0]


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
    except _NotRead as exc:
        return [], exc.args[0]
    except _TooBig:
        return [], TOO_BIG
    except ValueError:
        return [], "the text has an unbalanced quote"
    except Exception:  # noqa: BLE001 - the parser's contract is to never raise
        return [], "the text could not be parsed"


def unwrapped(command: str, cwd: str | None) -> list[Unwrapped]:
    """`_unwrapped`, with no command lost that the plain bracket count showed.

    A substitution's end is found as bash finds it (`shell_group`). A text that has one is also read with every bracket
    counted: a command only that reading shows is listed after the others, proving nothing by the line's exit, and a
    text only that reading could read is read that way."""
    out = _unwrapped(command, cwd)
    if not any(mark in command for mark in _SUBSTITUTIONS):
        return out
    token = PLAIN_COUNT.set(True)
    try:
        plain = _unwrapped(command, cwd)
    finally:
        PLAIN_COUNT.reset(token)
    if len(plain) == 1 and plain[0].command.unparsed:
        return out
    if len(out) == 1 and out[0].command.unparsed:
        return plain
    shown = Counter(u.command.argv for u in out)
    for u in plain:
        if shown[u.command.argv]:
            shown[u.command.argv] -= 1
        elif u.command.argv:
            out.append(replace(u, settled=False, final=False, unreadable=None))
    return out


def _unwrapped(command: str, cwd: str | None) -> list[Unwrapped]:
    """Every command of a line, and of the text inside each `bash -c STR`, `eval ARGS` and `xargs CMD` in it.

    Nothing is run or evaluated: the inner text is split by the same parser as the line. A wrapper is listed too,
    beside what it holds. Where the inner text cannot be read (a quote left open, an option of xargs that is not
    known, too many wrappers or commands) the wrapper comes back alone, marked, never guessed; a command whose program
    word is an expansion comes back marked `dynamic`. Never raises.
    """
    out: list[Unwrapped] = []
    cmds, why = _read(command, cwd)
    if command == UNREAD:
        why = "Session verdict could not read it"
    if why is not None:
        return [Unwrapped(SimpleCommand((), cwd, (), 1, 0, 1, unparsed=True), unreadable=why)]
    _open(cmds, (), False, out, 0, True, True, "pipefail" in command, running_functions(cmds, function_names(command)))
    return out


TOO_BIG = "the text is over a size or nesting limit"
_SUBSTITUTIONS = ("$(", "<(", ">(", "`")
_IDENT = re.compile(r"[A-Za-z_][\w.-]*")
_STARTS = frozenset({";", "&&", "||", "|", "&", "(", ")"})
_WRAPPING = frozenset({*_LAUNCHERS, "builtin", "eval", "xargs", *_SHELLS})


def used_words(command: str) -> frozenset[str]:
    """The words a command line runs as a command, at any depth, and what may stand for one. A word in command
    position (after `;`, `&&`, `||`, `|`, `&`, `(`, a keyword or an assignment), every word after a launcher, `eval`,
    `xargs` or a shell, the program of each command inside `bash -c` or `eval` text, and every name inside a word that
    holds an expansion. A word that is only an argument (`echo f`) and the name a function definition gives are not
    in it. A line that cannot be lexed gives nothing, as it always did."""
    try:
        toks = _lex(command)
    except (ValueError, RecursionError):
        return frozenset()
    named = {i for i, _ in _definitions(toks)}
    found: set[str] = set()
    start, wrapped = True, False
    for i, tok in enumerate(toks):
        if tok[0] == "redir":
            continue
        if tok[0] == "op":
            start, wrapped = tok[1] in _STARTS, False
            continue
        word, dynamic = tok[1]
        if dynamic:
            found.update(_IDENT.findall(word))
        if i in named:
            continue
        if wrapped:
            found.add(word)
        elif start:
            if word in _KEYWORDS["leading"] or word in ("{", "}") or _ASSIGN.match(word):
                continue
            found.add(word)
            start, wrapped = False, dynamic or os.path.basename(word) in _WRAPPING
    for u in unwrapped(command, None):
        if u.via and u.command.argv:
            found.add(u.command.argv[0])
        if u.unreadable or u.command.unparsed:
            found |= all_words(command)
    return frozenset(found)


_NAMED_FD = re.compile(r"\{[A-Za-z_]\w*\}")


def _bare(argv: tuple[str, ...]) -> list[str]:
    """The words of a command without what only opens it: a reserved word, `{`, `function NAME`, the header of a
    `for ((;;))` loop, the `{name}` of a redirection."""
    words = list(argv)
    while words:
        if words[0] in _KEYWORDS["leading"] or words[0] == "{" or len(words) > 1 and _NAMED_FD.fullmatch(words[0]):
            del words[0]
        elif len(words) > 2 and (words[0] == "function" or words[0] == "for" and words[1].startswith("((")):
            del words[:2]
        else:
            break
    return words


def _last_stage(c: SimpleCommand) -> bool:
    """Whether c can speak for its line: not backgrounded, in no group, and the last stage of its pipeline."""
    return not c.background and not c.groups and c.pipeline_index == c.pipeline_length - 1


def _open(cmds: list[SimpleCommand], via: tuple[str, ...], stdin: bool, out: list[Unwrapped], depth: int,
          settled: bool, final: bool, pipefail: bool = False, defined: frozenset[str] = frozenset()) -> None:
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
        # a reserved word or `!` before the command is no part of it: `if ! git push -f`, `do git push -f`
        words = _bare(c.argv)
        if words and len(words) < len(c.argv):
            c = replace(c, argv=tuple(words))
        head = os.path.basename(c.argv[0]) if c.argv else ""
        dyn = bool(c.argv) and _expansion(c.argv[0])
        inner: list[tuple[str, str, bool]] = []  # (label, the text the wrapper runs, whether `sh` or `dash` reads it)
        why = None
        if head in _SHELLS:
            text, why = shell_call(c.argv)
            if text is not None:
                inner.append((f"{head} -c", text, head in _POSIX_SHELLS))
        elif head == "eval" and len(c.argv) > 1:
            inner.append(("eval", " ".join(c.argv[1:]), POSIX_TEXT.get()))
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
                        _open([sub], (*via, "xargs"), True, out, depth + 1, mine, ends, pipefail, defined)
                        continue
        if inner and depth >= _LIMITS["max_wrapper_depth"]:
            inner, why = [], "too many wrappers"
        if why is None and not inner:
            why = opaque(c, defined)
        out.append(Unwrapped(c, via, dyn, why, stdin, mine, ends))
        for text in c.subs:
            # the command inside `$( )`, backticks or `<( )` in this command's words runs ahead of it
            if depth >= _LIMITS["max_wrapper_depth"]:
                out[-1] = replace(out[-1], unreadable="too many wrappers")
                break
            found, why_not = _read(text, c.cwd)
            if why_not is not None:
                out[-1] = replace(out[-1], unreadable=out[-1].unreadable or why_not)
                continue
            more = running_functions(found, function_names(text))
            _open(found, (*via, "$( )"), stdin, out, depth + 1, False, False, pipefail, defined | more)
        for label, text, posix in inner:
            token = POSIX_TEXT.set(posix)
            try:
                found, why_not = _read(text, c.cwd)
                if why_not is not None:
                    out[-1] = replace(out[-1], unreadable=why_not)
                    continue
                more = running_functions(found, function_names(text))
                _open(found, (*via, label), stdin, out, depth + 1, mine, ends, pipefail, defined | more)
            finally:
                POSIX_TEXT.reset(token)
