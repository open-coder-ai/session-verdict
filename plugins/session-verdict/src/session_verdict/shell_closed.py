"""Shell parser: the commands and shells whose inner commands this reader does not open, each with the reason.

A command is read from its words. Where the words say a program will run something the text does not show (a shell
fed from standard input, a command runner such as `stdbuf` or `find -exec`, a git alias, a function that runs its
arguments, PowerShell), the command comes back with a reason instead of being read as harmless.
"""

import ntpath
import re

from .shell_data import _LAUNCHERS, _SHELLS, _UNWRAP
from .shell_paths import program
from .shell_tree import SimpleCommand

_RUNNERS = frozenset(_UNWRAP["command_runners"])
_FIND_RUNNERS = frozenset(_UNWRAP["find_runners"])
_OPTION_RUNNERS = {k: frozenset(v) for k, v in _UNWRAP["option_runners"].items()}
_QUIET = {k: frozenset(v) for k, v in _UNWRAP["launcher_quiet"].items()}
_VERB_NOUN = re.compile(r"(?:" + "|".join(_UNWRAP["powershell_verbs"]) + r")-[A-Za-z]+", re.IGNORECASE)
_POSITIONAL = re.compile(r"\$(?:[@*]|\d+|\{[@*]\}|\{\d+\})")
_RUNS_WORDS = frozenset({"eval", "xargs", "builtin", *_SHELLS})


def shell_call(argv: tuple[str, ...]) -> tuple[str | None, str | None]:
    """(the text a shell runs with `-c`, why it cannot be read). `bash -c STR`, `sh -lc STR`, `bash -O extglob -c STR`
    give the text. A shell with no `-c` and no script operand (or with `-s`) reads its commands from standard input:
    that is no text here, and the reason says so. A script operand is a script, counted elsewhere: (None, None)."""
    i, stdin, name = 1, False, program(argv[0])
    while i < len(argv):
        a = argv[i]
        if a == "--":
            if i + 1 < len(argv) and not stdin:
                return None, None
            return None, f"`{name}` reads its commands from standard input"
        if not a.startswith(("-", "+")) or len(a) < 2:
            break
        if a.startswith("--"):
            if a in _UNWRAP["shell_info_options"]:
                return None, None
            i += 2 if a in _UNWRAP["shell_value_options"] else 1
        elif a[0] == "-" and "c" in a[1:]:
            return (argv[i + 1], None) if i + 1 < len(argv) else (None, None)
        else:
            stdin = stdin or (a[0] == "-" and "s" in a[1:])
            i += 2 if a in _UNWRAP["shell_value_options"] else 1
    if i >= len(argv) or stdin:
        return None, f"`{name}` reads its commands from standard input"
    return None, None


def _stuck(argv: tuple[str, ...]) -> str | None:
    """The first option of a launcher (`sudo -u me`, `env -S`) that the launcher table does not list, so what it runs
    was not unwrapped; None when argv does not start with such a launcher."""
    name = program(argv[0])
    spec = _LAUNCHERS.get(name)
    if spec is None:
        return None
    i = 1
    if "subcommand" in spec:
        if argv[1:2] != (spec["subcommand"],):
            return None
        i = 2
    for word in argv[i:]:
        if word == "--" or not word.startswith("-") or word == "-":
            return None
        if word not in _QUIET.get(name, ()):
            return word
    return None


def _positional(argv: tuple[str, ...]) -> bool:
    """Whether a command runs one of its own arguments: `"$@"` as the program, or after eval, xargs or a shell."""
    if not argv:
        return False
    if _POSITIONAL.fullmatch(argv[0]):
        return True
    return program(argv[0]) in _RUNS_WORDS and any(_POSITIONAL.search(w) for w in argv[1:])


def running_functions(cmds: list[SimpleCommand], names: tuple[str, ...]) -> frozenset[str]:
    """The functions the text defines, when it also runs an argument of its own somewhere: calling one with
    arguments may run them (`r() { "$@"; }; r git push`)."""
    return frozenset(names) if names and any(_positional(c.argv) for c in cmds) else frozenset()


def _git_alias(argv: tuple[str, ...]) -> str | None:
    """The `alias.*` setting a git command carries before its subcommand (`git -c alias.p=push p`), else None."""
    i = 1
    while i < len(argv) and argv[i].startswith("-"):
        a = argv[i]
        value = argv[i + 1] if a == "-c" and i + 1 < len(argv) else a.partition("=")[2] if a.startswith(
            "--config-env=") else ""
        if value.lower().startswith(tuple(_UNWRAP["git_alias_prefixes"])):
            return value.partition("=")[0]
        i += 2 if a in ("-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--config-env") else 1
    return None


def opaque(c: SimpleCommand, defined: frozenset[str]) -> str | None:
    """Why the command runs something this reader does not open, or None when it is read as written."""
    argv = c.argv
    if not argv:
        return None
    name = ntpath.basename(argv[0]).lower().removesuffix(".exe")
    if name in _RUNNERS:
        return f"`{name}` runs a command that is not read"
    if name == "find" and any(w in _FIND_RUNNERS for w in argv[1:]):
        return "`find -exec` runs a command that is not read"
    if name in _OPTION_RUNNERS and any(w in _OPTION_RUNNERS[name] for w in argv[1:]):
        return f"`{name} -c` runs a command that is not read"
    if _VERB_NOUN.fullmatch(argv[0]):
        return f"PowerShell `{argv[0]}` is not read"
    if (stuck := _stuck(argv)) is not None:
        return f"the option {stuck} of `{program(argv[0])}` is not known, so the command it runs is not read"
    if name == "git" and (alias := _git_alias(argv)) is not None:
        return f"the git alias {alias} may run any command, and is not read"
    if argv[0] in defined and len(argv) > 1:
        return f"`{argv[0]}` is a shell function this text defines that runs its arguments, and is not read"
    return None
