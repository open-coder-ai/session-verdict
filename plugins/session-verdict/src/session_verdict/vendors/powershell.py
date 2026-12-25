"""Whether a shell command holds PowerShell syntax, which the checker's shell reader does not read.

The reader takes a command as a plain one. Text only PowerShell gives a meaning to (a backtick line continuation, a
sub-expression, an array or hash, a variable, a cmdlet named Verb-Noun, a comparison operator, the call operator) can
hide the rest of a command from it, so an event that holds any of these is marked "not read" by the reader that
gives it.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

# the guard Copilot's agent adds after each command, which is PowerShell and means only "stop at the first failure"
GUARD = "if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }"
_POWERSHELL = re.compile(
    r"`|\$[\w{(?]|@[({]|(?<![\w.-])[A-Z][a-z]+-[A-Z][A-Za-z]+\b"
    r"|\s-(?:eq|ne|gt|ge|lt|le|like|notlike|match|notmatch|contains|and|or|not)\b"
    r"|(?:^|[;|(\s])&(?!&)\s*[\"'(\w$]")
LAUNCHERS = frozenset({"powershell", "powershell.exe", "pwsh", "pwsh.exe"})

_READS_FILE = Path(__file__).resolve().parents[1] / "data" / "powershell_reads.json"
_TABLE = json.loads(_READS_FILE.read_text(encoding="utf-8"))
_READS = frozenset(name.lower() for name in _TABLE["cmdlets"])
_PLAIN_TEST = re.compile(_TABLE["plain_test"])
TEST_WORDS = re.compile(_TABLE["test_words"])
# one plain argument: a switch, a bare word, or a quoted string with nothing in it that PowerShell expands
_ARGUMENT = r"""(?:[\w./\\:*?,=~-]+|'[^']*'|"[^"]*")"""  # no two branches start alike: no backtracking
_STAGE = re.compile(r"\s*(?P<name>[A-Za-z]+-[A-Za-z]+)(?:\s+" + _ARGUMENT + r")*\s*")
_NOT_PLAIN = frozenset("$()[]{}`&<>@#\r\n")
# PowerShell closes a quoted string at a typographic quote too, which the splitter does not follow
_ODD_QUOTES = frozenset("\u2018\u2019\u201a\u201b\u201c\u201d\u201e")


def uses_powershell_syntax(command: str) -> bool:
    """Whether a command holds PowerShell syntax, apart from the exit guard."""
    return _POWERSHELL.search(command.replace(GUARD, "")) is not None


def _split(command: str) -> list[list[str]] | None:
    """The command's `;` statements, each as its `|` stages, split outside quotes; None when a quote is left open."""
    statements, stages, start, quote = [], [], 0, ""
    for i, char in enumerate(command):
        if quote:
            quote = "" if char == quote else quote
        elif char in "'\"":
            quote = char
        elif char in ";|":
            stages.append(command[start:i])
            start = i + 1
            if char == ";":
                statements.append(stages)
                stages = []
    if quote:
        return None
    statements.append([*stages, command[start:]])
    return statements


def _reads_only(stage: str) -> bool:
    """Whether one pipeline stage is a listed read-only cmdlet with plain arguments."""
    found = _STAGE.fullmatch(stage)
    return found is not None and found.group("name").lower() in _READS and not _NOT_PLAIN.intersection(stage)


def without_reads(command: str) -> str | None:
    """The command with each statement made only of listed read-only cmdlets replaced by `:` (no effect), for the
    checker's shell reader. None when no statement is one, or when what is left still holds PowerShell syntax. A
    statement that pipes into anything else is kept."""
    if "\n" in command or "\r" in command or _ODD_QUOTES.intersection(command):
        return None
    statements = _split(command)
    if statements is None:
        return None
    kept = [s for s in statements if "".join(s).strip()]
    quiet = [all(_reads_only(stage) for stage in s) for s in kept]
    if not any(quiet):
        return None
    rest = "; ".join(":" if q else "|".join(s).strip() for s, q in zip(kept, quiet))
    return None if uses_powershell_syntax(rest) else rest


def plain_test(command: str) -> str | None:
    """A call that is one test command with plain words, with `/` for its separators; None for anything else."""
    text = command.strip()
    return text.replace("\\", "/") if _PLAIN_TEST.fullmatch(text) else None


def changes_nothing(command: str) -> bool:
    """Whether a call only holds listed read-only cmdlets, so it left the shell as it was."""
    rest = without_reads(command.strip())
    return rest is not None and not rest.replace(":", "").replace(";", "").strip()


def is_powershell_launcher(program) -> bool:
    """Whether a program path names PowerShell, whatever its folder, its case or its separators."""
    if not isinstance(program, str):
        return False
    return program.replace("\\", "/").rsplit("/", 1)[-1].lower() in LAUNCHERS


# one strict form of a file write, the only one read: Set-Content or Add-Content, one path with no variable or
# wildcard, and the value as one single-quoted string or an @( ) list of them; -Encoding and -NoNewline may follow.
# A double-quoted value, a pipe, a second command or any other word is not this form and is not read.
_QUOTED = r"'(?:[^']|'')*'"
_NAME = r"(?:-Value\s+)?(?P<value>@\(\s*" + _QUOTED + r"(?:\s*,\s*" + _QUOTED + r")*\s*\)|" + _QUOTED + r")"
_WRITE = re.compile(
    r"\s*(?P<cmdlet>Set-Content|Add-Content)\s+(?:-(?:LiteralPath|Path)\s+)?"
    r"(?P<path>[\w][\w./\\:-]*|'[^'$`*?\[\]]+'|\"[^\"$`*?\[\]]+\")\s+" + _NAME +
    r"(?:\s+-Encoding\s+\w+|\s+-NoNewline)*\s*;?\s*", re.IGNORECASE)
_STRING = re.compile(_QUOTED)


# the other form read, the one Copilot's real sample uses: a single-quoted here-string piped to Set-Content, whose text
# is literal (a single-quoted here-string expands nothing); it ends at the first line that is only '@
_HERE = re.compile(r"@'\r?\n(?P<text>(?:(?!'@)[^\n]*\n)*?)'@\s*\|\s*(?P<cmdlet>Set-Content|Add-Content)"
                   r"(?:\s+-Encoding\s+\w+|\s+-NoNewline)*\s+(?:-(?:LiteralPath|Path)\s+)?"
                   r"(?P<path>[\w][\w./\\:-]*)\s*;?\s*", re.IGNORECASE)


def file_write(command: str):
    """(path, appends, lines) for a command that is exactly one strict Set-Content or Add-Content write, else None."""
    text = command.replace(GUARD, "").strip()
    here = _HERE.fullmatch(text)
    if here is not None:
        path = here.group("path")
        if path.startswith("-") or ".." in path.replace("\\", "/").split("/"):
            return None
        return path, here.group("cmdlet").lower() == "add-content", here.group("text").replace("\r", "").splitlines()
    match = _WRITE.fullmatch(text)
    if match is None:
        return None
    path = match.group("path")
    if path[:1] in "'\"":
        path = path[1:-1].replace("''", "'") if path[0] == "'" else path[1:-1]
    if not path or path.startswith("-") or ".." in path.replace("\\", "/").split("/"):
        return None
    lines = [s[1:-1].replace("''", "'") for s in _STRING.findall(match.group("value"))]
    return path, match.group("cmdlet").lower() == "add-content", lines


def edit_detail(path: str, appends: bool, lines: list[str]) -> dict:
    """The detail of an EDIT event for a write the agent made through PowerShell."""
    return {"path": path, "tool": "Set-Content" if not appends else "Add-Content", "old": None, "new": None,
            "create": not appends, "hunks": [{"old_start": None, "old_lines": None, "new_start": None,
                                              "new_lines": None, "lines": ["+" + line for line in lines]}],
            "replace_all": False, "old_starts": [], "new_starts": []}
