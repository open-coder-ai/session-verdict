"""Shell parser: the data tables and patterns the parser reads."""

import json
import re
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
