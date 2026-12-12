"""Shell parser: commands inside shell strings, xargs and loops."""

import os
from dataclasses import dataclass, replace

from .shell_data import _LIMITS, _SHELLS, _UNWRAP
from .shell_lex import _TooBig
from .shell_parse import _parse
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
