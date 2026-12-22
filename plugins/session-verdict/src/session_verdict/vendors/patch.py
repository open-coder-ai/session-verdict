"""The `*** Begin Patch` text an apply_patch tool takes, read by the Codex and the Copilot readers. Nothing is run."""
from __future__ import annotations

import re
from dataclasses import dataclass

PATCH_TOOL = "apply_patch"
_PATCH_FILE = re.compile(r"\*\*\* (Add|Update|Delete) File: (\S.*)")
_MAX_PATCH_LINES = 5000


@dataclass(frozen=True)
class PatchFile:
    """One file a patch names: its action (Add, Update or Delete), its path, and the patch's own lines for it."""

    action: str
    path: str
    lines: tuple[str, ...]
    moved_to: str | None = None


def parse_patch(text) -> list[PatchFile] | None:
    """The files a plain `*** Begin Patch` ... `*** End Patch` text names, or None for any other text. Nothing is run.

    A line between the markers is a file header, a `*** Move to:` line, `@@` or a line of the hunk (a space, `+` or
    `-` first); anything else makes the whole text not a plain patch.
    """
    if not isinstance(text, str):
        return None
    lines = text.strip().split("\n")
    if len(lines) < 2 or lines[0].strip() != "*** Begin Patch" or lines[-1].strip() != "*** End Patch":
        return None
    files: list[PatchFile] = []
    current: tuple[str, str, list[str], str | None] | None = None

    def close() -> None:
        if current is not None:
            files.append(PatchFile(current[0], current[1], tuple(current[2]), current[3]))

    for line in lines[1:-1]:
        line = line.rstrip("\r")
        header = _PATCH_FILE.fullmatch(line)
        if header is not None:
            close()
            current = (header.group(1), header.group(2).strip(), [], None)
        elif current is None:
            return None
        elif line.startswith("*** Move to: ") and current[0] == "Update" and current[3] is None:
            current = (current[0], current[1], current[2], line[len("*** Move to: "):].strip())
        elif line == "*** End of File" or line.startswith("@@") or line == "" or line[0] in " +-":
            if len(current[2]) < _MAX_PATCH_LINES:
                current[2].append(line)
        else:
            return None
    close()
    return files or None


def patch_edits(files: list[PatchFile]) -> list[dict]:
    """The detail of one EDIT event per path the patch names, with the patch's own lines as its evidence."""
    out = []
    for file in files:
        for path in [file.path] + ([file.moved_to] if file.moved_to else []):
            made = file.action == "Add" or path == file.moved_to
            out.append({"path": path, "tool": PATCH_TOOL, "old": None, "new": None, "create": made,
                        "hunks": [{"old_start": None, "old_lines": None, "new_start": None, "new_lines": None,
                                   "lines": [x for x in file.lines if x[:1] in ("+", "-")]}],
                        "replace_all": False, "old_starts": [], "new_starts": []})
    return out
