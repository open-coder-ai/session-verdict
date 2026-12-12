"""Shell parser: which program a command runs and which git subcommand."""

import ntpath
import os

from .shell_data import (
    _ALIASES,
    _GIT_VALUE_OPTS,
    _INERT,
    _LAUNCHER_SELECTOR,
    _LAUNCHERS,
    _MAKE,
    _PREFIXES,
    _PY_FLAGS,
    _PYTHON,
    _SUBCOMMANDS,
    MAKE_KEPT,
)
from .shell_lex import _TooBig
from .shell_paths import _on_windows, program
from .shell_tree import _unwrap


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
