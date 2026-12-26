"""Shell parser: the data tables and patterns the parser reads."""

import json
import re
from pathlib import Path

_LIMITS = json.loads(Path(__file__).with_name("data").joinpath("shell_limits.json").read_text(encoding="utf-8"))
_RUNNERS = json.loads(Path(__file__).with_name("data").joinpath("runners.json").read_text(encoding="utf-8"))
_PREFIXES = [(tuple(p.split()), topic) for topic, ps in _RUNNERS.items() for p in ps]
# the text a command a reader could not read is swapped for; the parser returns it as not read
UNREAD = "<session-verdict: not read>"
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
# environment variables that make git or rg run a program of their own (a read of the repo then may write)
_PROGRAM_ENV = re.compile("(?:" + "|".join(_UNWRAP["program_env"]) + ")$")
_PROGRAM_ENV_USERS = frozenset(_UNWRAP["program_env_users"])
# the commands that set variables for the rest of a call, or may (source, eval)
RUN_ENV = json.loads(Path(__file__).with_name("data").joinpath("run_env.json").read_text(encoding="utf-8"))
_ENV_SETTERS = frozenset(RUN_ENV["setters"])
_ENV_MAY_SET = frozenset(RUN_ENV["may_set"])


_PYTHON = re.compile(r"(?:python|pypy)(\d+)(\.\d+)*$")
_PY_FLAGS = frozenset({"-I", "-O", "-OO", "-B", "-u", "-s", "-S", "-E"})
_ASSIGN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
_SED_IN_PLACE = re.compile(r"-[A-Za-z]*i")
_OPS = ";|&<>()\n"
# the redirect targets that are no file write: the null device and the process's own output streams; every other
# path, /dev/ ones too, is a file the command may write
_NULL = "/dev/null"
_NO_WRITE = frozenset({_NULL, "/dev/stdout", "/dev/stderr", "/dev/tty"})
_GIT_VALUE_OPTS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path"}
_KEYWORDS = json.loads(Path(__file__).with_name("data").joinpath("shell_keywords.json").read_text(encoding="utf-8"))
_SHELLS = frozenset(_KEYWORDS["shells"])
_POSIX_SHELLS = frozenset(_KEYWORDS["posix_shells"])
_REDEFINERS = frozenset(_KEYWORDS["redefiners"])
_SET_COMMANDS = frozenset({"set", "shopt"})
# words that, as a command, can run what the text does not show or change the shell's options (closed world)
_HIDERS = frozenset({"trap", "eval", "source", ".", "builtin", "command", "exec", "read", "enable", "function", "alias"})
