"""Read-only commands: a program and every option it carries are on the lists in data/read_only.json."""
from __future__ import annotations

import fnmatch
import json
import os
import re
from pathlib import Path

_DATA = json.loads(Path(__file__).with_name("data").joinpath("read_only.json").read_text(encoding="utf-8"))
_SPECS = _DATA["commands"]
_HOOKS = tuple(_DATA["hook_settings"])
_HOOK_FILES = tuple(_DATA["hook_files"])
_SED_P = re.compile(r"(?:\d+|\$)(?:,(?:\d+|\$))?p|/[^/\\\n;{}]*/p")
_EXPANSION = re.compile(r"\$\([^)]*\)?|`[^`]*`?|[<>]\([^)]*\)?")


def expansion(text: str) -> str | None:
    """The first command or process substitution in the text, as written; None when there is none."""
    found = _EXPANSION.search(text)
    return found.group(0) if found else None


def _short(word: str, spec: dict, rest: list[str]) -> str | None:
    """The first letter of a short option word the spec does not list; a valued letter takes the rest or the next word."""
    body = word[1:]
    if spec.get("numeric") and body.isdigit():
        return None
    for k, letter in enumerate(body):
        if letter in spec.get("valued", ""):
            if k == len(body) - 1 and rest:
                rest.pop(0)
            return None
        if letter not in spec.get("flags", ""):
            return word
    return None


def _long(word: str, spec: dict, rest: list[str]) -> str | None:
    """The long option word when the spec does not list it; a valued one takes `=value` or the next word."""
    name, eq, _ = word.partition("=")
    if name in spec.get("long_eq", ()):
        return None  # `--porcelain` and `--porcelain=v1`: takes no separate value
    if name in spec.get("long_valued", ()):
        if not eq and rest:
            rest.pop(0)
        return None
    return None if name in spec.get("long", ()) and not eq else word


def _option(word: str, spec: dict, rest: list[str]) -> str | None:
    """The option word when the spec does not list it, else None."""
    if word.startswith("--"):
        return _long(word, spec, rest)
    if word.startswith("-") and len(word) > 1:
        return _short(word, spec, rest)
    if spec.get("plus") and word.startswith("+") and len(word) > 1:
        return _short("-" + word[1:], spec, rest)
    return None


def _find(args: list[str], spec: dict) -> str | None:
    """The first find word off its list: an expression or option word, not a path or a value."""
    rest = list(args)
    while rest:
        word = rest.pop(0)
        if word in spec["valued"]:
            if rest:
                rest.pop(0)
        elif (word.startswith("-") or word in ("!", "(", ")")) and word not in spec["words"]:
            return word
    return None


def _sed(args: list[str]) -> str | None:
    """The first sed word off its list: only `-n` with one `p` script, then files."""
    if args[:1] != ["-n"] or len(args) < 2 or _SED_P.fullmatch(args[1]) is None:
        return " ".join(args[:2]) or "sed"
    return next((a for a in args[2:] if a.startswith("-") and a != "-"), None)


_AWK_BAD = re.compile(r"system|getline|[|>]|close\s*\(|fflush|@|\bENVIRON\b")


def _awk(args: list[str]) -> str | None:
    """The first awk word that keeps it from being a read: any option but `-F` and `-v`, a program that runs a command
    (`system`, a pipe, `getline`) or redirects (`>`), else None. The program is the first operand."""
    rest = list(args)
    while rest:
        word = rest.pop(0)
        if word == "--":
            break
        if word.startswith(("-F", "-v")):
            if len(word) == 2 and rest:
                rest.pop(0)
        elif word.startswith("-"):
            return word
        else:
            rest.insert(0, word)
            break
    if not rest:
        return "awk"
    program = rest[0]
    return program if _AWK_BAD.search(program) else None


def _git(args: list[str], spec: dict) -> str | None:
    """The first git word off the lists: a subcommand that is not a read, or one of its options."""
    args = list(args)
    # the options that only say where git runs or how it pages: `-C <dir>` reads the repo in <dir>, as `status` does
    while args[:1] in (["--no-pager"], ["-P"], ["--no-optional-locks"]) or (args[:1] == ["-C"] and len(args) > 2):
        del args[: 2 if args[0] == "-C" else 1]
    own = spec["per_command"].get(args[0]) if args else None
    if not args or (args[0] not in spec["commands"] and own is None):
        return args[0] if args else "git"
    rest = list(args[1:])
    if own is not None and "exact" in own:
        return None if rest in own["exact"] else " ".join(args)
    while rest:
        word = rest.pop(0)
        if word == "--":
            return None if not (own or {}).get("no_operands") or not rest else rest[0]
        bad = _option(word, own or spec, rest)
        if bad is not None:
            return bad
        if (own or {}).get("no_operands") and not word.startswith("-"):
            return word  # `git branch newb` makes a branch: no operand is a read
    return None


def unlisted(argv: tuple[str, ...]) -> str | None:
    """What keeps a command from being read-only: its program, its subcommand or an option off the lists; else None."""
    if not argv:
        return None
    head, args = os.path.basename(argv[0]), list(argv[1:])
    spec = _SPECS.get(head)
    if spec is None:
        return head
    if spec.get("any"):
        return None
    if "exact" in spec:
        return None if args in spec["exact"] else " ".join(args) or head
    if "sed" in spec:
        return _sed(args)
    if "awk" in spec:
        return _awk(args)
    if head == "find":
        return _find(args, spec)
    if head == "git":
        return _git(args, spec)
    if head == "env" and any(not a.startswith("-") for a in args):
        return next(a for a in args if not a.startswith("-"))
    if head == "uniq" and len(_uniq_operands(args, spec)) > 1:
        return "uniq"
    rest = list(args)
    while rest:
        word = rest.pop(0)
        if word == "--":
            # the words after it are all operands: only `date` (a bare operand may set the clock) cares
            return next((a for a in rest if not a.startswith("+")), None) if spec.get("only_plus") else None
        bad = _option(word, spec, rest)
        if bad is not None:
            return bad
        if spec.get("only_plus") and not word.startswith(("-", "+")):
            return word
    return None


def _uniq_operands(args: list[str], spec: dict) -> list[str]:
    """The operands of a uniq call: the words that are no option and no option's value, and every word after `--`
    (an output file may start with a dash there)."""
    out, rest = [], list(args)
    while rest:
        word = rest.pop(0)
        if word == "--":
            return out + rest
        if word.startswith("--"):
            continue
        if word.startswith("-") and len(word) > 1:
            if word[-1] in spec.get("valued", "") and rest:
                rest.pop(0)
            continue
        out.append(word)
    return out


def _git_config_words(argv: tuple[str, ...]) -> list[str] | None:
    """The words after `config` of a `git config ...` command (global options skipped), else None."""
    if not argv or os.path.basename(argv[0]) != "git":
        return None
    i = 1
    while i < len(argv) and argv[i].startswith("-"):
        i += 2 if argv[i] in ("-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path") else 1
    if i < len(argv) and argv[i] == "config":
        return list(argv[i + 1 :])
    return None


def hook_setting(argv: tuple[str, ...]) -> str | None:
    """The git setting that makes git run a program (`core.fsmonitor`, `diff.external`, a textconv driver, an alias,
    a pager) which a `git config KEY VALUE` command sets, else None. Reads of config (`--get`, `--list`) and removals
    (`--unset`) set nothing."""
    words = _git_config_words(argv)
    if words is None:
        return None
    if any(w in ("--get", "--get-all", "--get-regexp", "--list", "-l", "--unset", "--unset-all", "--show-origin",
                 "--get-urlmatch", "--remove-section") for w in words):
        return None
    if any(w in ("-e", "--edit") for w in words):
        return "git config -e"
    operands, i = [], 0
    while i < len(words):
        if words[i] in ("-f", "--file", "--blob", "--type"):
            i += 2
            continue
        if not words[i].startswith("-"):
            operands.append(words[i])
        i += 1
    if operands[:1] == ["set"]:
        operands = operands[1:]
    if len(operands) >= 2 and any(fnmatch.fnmatchcase(operands[0].lower(), pat) for pat in _HOOKS):
        return operands[0]
    return None


def hook_path(path: str) -> bool:
    """Whether a file a command wrote can make git run a program: `.gitattributes` (a textconv or filter driver), the
    repo's `.git/config` and `.git/info/attributes`, a `.gitconfig`."""
    text = path.replace("\\", "/")
    return any(text == name or text.endswith("/" + name) for name in _HOOK_FILES)


class HookState:
    """Whether the record so far set a git setting or file that makes a later `git status`, `diff`, `log` or `show`
    run a program. Feed each command in order with `note`; `unlisted` then reads like `readonly.unlisted`, except that
    a git read is no longer read-only once such a setting is on the record."""

    def __init__(self) -> None:
        self.set_by: str | None = None

    def note(self, argv: tuple[str, ...], writes: tuple[str, ...] = ()) -> None:
        """Take one command (and the paths it writes) into account."""
        if self.set_by is None:
            self.set_by = hook_setting(argv) or next((w for w in writes if hook_path(w)), None)

    def unlisted(self, argv: tuple[str, ...]) -> str | None:
        """What keeps a command from being read-only: as `unlisted`, and any git command after a program-running
        setting."""
        found = unlisted(argv)
        if found is None and self.set_by and argv and os.path.basename(argv[0]) == "git":
            return f"git (`{self.set_by}` was set earlier, so git may run a program)"
        return found
