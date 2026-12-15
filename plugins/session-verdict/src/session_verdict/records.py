"""Read a JSONL transcript safely: regular files only, capped, bad bytes replaced, bad lines counted."""
from __future__ import annotations

import hashlib
import json
import os
import stat
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from . import fsops

_BOM = "\ufeff"
_LIMITS = json.loads(Path(__file__).with_name("data").joinpath("limits.json").read_text(encoding="utf-8"))
LIMITS = _LIMITS
MAX_FILE_BYTES = _LIMITS["max_file_bytes"]
MAX_META_BYTES = _LIMITS["max_meta_bytes"]
MAX_LINE_BYTES = _LIMITS["max_line_bytes"]
MAX_RECORDS = _LIMITS["max_records"]
MAX_UNREADABLE = _LIMITS["max_unreadable_lines"]
MAX_REPO_FILE_BYTES = _LIMITS["max_repo_file_bytes"]
_DRAIN = 1 << 20


class Refused(Exception):
    """A file that is not read, and why; the reason completes the sentence "not read: ..."."""


@dataclass(frozen=True)
class RawRecord:
    """One parsed JSON object and its 1-based line number in the file."""

    line: int
    data: dict


@dataclass(frozen=True)
class ReadResult:
    """Everything read from one transcript file."""

    records: list[RawRecord]
    unreadable_lines: list[int]
    held_last_line: bool
    sha256: str
    oversize_lines: list[int] = field(default_factory=list)
    refused: str | None = None
    stopped_at: int | None = None
    unreadable_stopped_at: int | None = None


def inside(path: str, root: str) -> bool:
    """True when path is root or below it."""
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


@contextmanager
def open_regular(path, root, cap: int):
    """Open path for reading only when it is a regular file under cap bytes; links must stay inside root."""
    path = os.fspath(path)
    real = os.path.realpath(path)
    if root is not None and not inside(real, os.path.realpath(root)):
        raise Refused("it is a link that leads outside the session folder" if os.path.islink(path)
                      else "it lies outside the session folder")
    # a link inside root is followed by opening what it resolves to; the file itself is opened without following one
    target = real if os.path.islink(path) else path
    try:
        with open(target, "rb", opener=_opener) as f:
            info = os.fstat(f.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise Refused("it is not a regular file")
            if info.st_size > cap:
                raise Refused(f"it is larger than {cap} bytes")
            yield f
    except OSError as exc:
        raise Refused(f"it could not be opened ({exc.strerror})") from exc


def _opener(path, flags):
    """Open without waiting on a FIFO (the type is checked on the open file) and never through a final link."""
    return fsops.open_regular(path, flags)


def read_small(path, root, cap: int) -> bytes:
    """The bytes of a small regular file; Refused when it is not one, leaves root or is over cap."""
    with open_regular(path, root, cap) as f:
        data = f.read(cap + 1)
    if len(data) > cap:
        raise Refused(f"it is larger than {cap} bytes")
    return data


def read_repo_file(path, cap: int | None = None) -> bytes | None:
    """The bytes of a regular file that is no link and no larger than cap; None when it is anything else or unreadable."""
    limit = MAX_REPO_FILE_BYTES if cap is None else cap
    try:
        if not stat.S_ISREG(os.lstat(path).st_mode):
            return None
        fd = fsops.open_regular(path, os.O_RDONLY)
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            return None
        with os.fdopen(fd, "rb", closefd=False) as f:
            data = f.read(limit + 1)
    except OSError:
        return None
    finally:
        os.close(fd)
    return None if len(data) > limit else data


def read_jsonl(path: Path, *, root=None, max_records: int | None = None, head_bytes: int | None = None) -> ReadResult:
    """Read a JSONL file once, line by line; an unterminated last line that does not parse is held, not counted.

    With head_bytes the read stops once that many bytes are read, after the line that crosses it (`stopped_at` names
    the next): a caller that needs only the start of a session does not pay for the rest."""
    limit = MAX_RECORDS if max_records is None else max_records
    try:
        with open_regular(path, root, MAX_FILE_BYTES) as f:
            return _read(f, limit, head_bytes)
    except Refused as exc:
        return ReadResult([], [], False, "", refused=str(exc))


def _read(f, limit: int, head_bytes: int | None = None) -> ReadResult:
    """Read an open transcript line by line, keeping no line over MAX_LINE_BYTES and no record that is not an object."""
    digest = hashlib.sha256()
    found: list[RawRecord] = []
    unreadable: list[int] = []
    oversize: list[int] = []
    held = False
    stopped = None
    unreadable_stopped = None
    number = 0
    total = 0
    while True:
        if head_bytes is not None and total >= head_bytes:
            stopped = number + 1
            break
        piece = f.readline(MAX_LINE_BYTES + 1)
        if not piece:
            break
        digest.update(piece)
        total += len(piece)
        if total > MAX_FILE_BYTES:
            raise Refused(f"it grew past {MAX_FILE_BYTES} bytes while it was read")
        number += 1
        terminated = piece.endswith(b"\n")
        if not terminated and len(piece) > MAX_LINE_BYTES:
            oversize.append(number)
            total += _drain(f, digest, MAX_FILE_BYTES - total)
            continue
        text = piece[:-1].decode("utf-8", "replace") if terminated else piece.decode("utf-8", "replace")
        if number == 1 and text.startswith(_BOM):
            text = text[1:]
        data = _parse(text)
        if data is None:
            if not terminated and text.strip():
                held = True
            elif text.strip():
                if len(unreadable) >= MAX_UNREADABLE:
                    unreadable_stopped = number
                    break
                unreadable.append(number)
        elif len(found) >= limit:
            stopped = number
            break
        else:
            found.append(RawRecord(number, data))
    return ReadResult(found, unreadable, held, digest.hexdigest(), oversize, None, stopped, unreadable_stopped)


def _drain(f, digest, budget: int) -> int:
    """Read and hash the rest of an over-long line without keeping it; Refused past budget bytes."""
    drained = 0
    while True:
        piece = f.readline(_DRAIN)
        digest.update(piece)
        drained += len(piece)
        if drained > budget:
            raise Refused(f"it grew past {MAX_FILE_BYTES} bytes while it was read")
        if not piece or piece.endswith(b"\n"):
            return drained


def _parse(line: str) -> dict | None:
    """Parse one line as a JSON object, or None."""
    try:
        data = json.loads(line)
    except (ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None
