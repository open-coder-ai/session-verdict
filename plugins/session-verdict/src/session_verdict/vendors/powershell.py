"""Whether a shell command holds PowerShell syntax, which the checker's shell reader does not read.

The reader takes a command as a plain one. Text only PowerShell gives a meaning to (a backtick line continuation, a
sub-expression, an array or hash, a variable, a cmdlet named Verb-Noun, a comparison operator, the call operator) can
hide the rest of a command from it, so an event that holds any of these is marked "not read" by the reader that
gives it.
"""
from __future__ import annotations

import re

# the guard Copilot's agent adds after each command, which is PowerShell and means only "stop at the first failure"
GUARD = "if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }"
_POWERSHELL = re.compile(
    r"`|\$[\w{(?]|@[({]|(?<![\w.-])[A-Z][a-z]+-[A-Z][A-Za-z]+\b"
    r"|\s-(?:eq|ne|gt|ge|lt|le|like|notlike|match|notmatch|contains|and|or|not)\b"
    r"|(?:^|[;|(\s])&(?!&)\s*[\"'(\w$]")
LAUNCHERS = frozenset({"powershell", "powershell.exe", "pwsh", "pwsh.exe"})


def uses_powershell_syntax(command: str) -> bool:
    """Whether a command holds PowerShell syntax, apart from the exit guard."""
    return _POWERSHELL.search(command.replace(GUARD, "")) is not None


def is_powershell_launcher(program) -> bool:
    """Whether a program path names PowerShell, whatever its folder, its case or its separators."""
    if not isinstance(program, str):
        return False
    return program.replace("\\", "/").rsplit("/", 1)[-1].lower() in LAUNCHERS
