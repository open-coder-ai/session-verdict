"""The live record of a re-run's tests: the lines launch.py writes to a pipe as each result happens.

The code under test shares the process that writes the pipe, so this is best-effort evidence, not proof: it can append
lines but cannot take back one that was written, so a failure the runner reported stays in the record even when the
code later rewrites the results file, prints a summary and exits 0.
"""
from __future__ import annotations

import json
import os
import select
import threading
from dataclasses import dataclass

_MAX_TESTS = 500_000
_MAX_LINE = 1 << 20
_WAIT = 5.0
_RANK = {"ok": 0, "skip": 1, "fail": 2}


@dataclass(frozen=True)
class Facts:
    """What the record shows: the tests by outcome, whether the runner finished, and the exit status it reported."""

    passed: int
    failed: int
    skipped: int
    ended: bool
    exit: int | None
    complete: bool  # False when the record was cut off (too many tests, or a line too long to read)


class Record:
    """A pipe the step writes to and a thread that reads it; POSIX only (`None` from `open_record` elsewhere)."""

    def __init__(self, read_fd: int, write_fd: int):
        """Start reading read_fd; write_fd is the end the step inherits."""
        self.read_fd, self.write_fd = read_fd, write_fd
        self._tests: dict[str, str] = {}
        self._ended, self._exit, self._complete = False, None, True
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._read, daemon=True)
        self._thread.start()

    def close_writer(self) -> None:
        """Close this process's copy of the write end, so the reader sees the pipe end when the step has ended."""
        if self.write_fd >= 0:
            os.close(self.write_fd)
            self.write_fd = -1

    def _take(self, line: bytes) -> None:
        """Read one record line; a line that is not a record is left out."""
        try:
            entry = json.loads(line)
        except ValueError:
            return
        if not isinstance(entry, dict):
            return
        if entry.get("k") == "end":
            self._ended, self._exit = True, entry.get("s") if isinstance(entry.get("s"), int) else None
        elif entry.get("k") == "t" and isinstance(entry.get("id"), str) and isinstance(entry.get("o"), str):
            self._add(entry["id"], entry["o"])

    def _add(self, name: str, outcome: str) -> None:
        """A failure sticks: a later line for the same test cannot turn it back into a pass."""
        if name not in self._tests and len(self._tests) >= _MAX_TESTS:
            self._complete = False
            return
        status = "fail" if outcome == "failed" else "skip" if outcome == "skipped" else "ok"
        # the way pytest's results file counts a test: any failure, else any skip, else a pass
        old = self._tests.get(name)
        if old is None or _RANK[status] > _RANK[old]:
            self._tests[name] = status

    def _read(self) -> None:
        """Read until the end of the pipe or until stopped; keep whole lines only."""
        buf = b""
        while not self._stop.is_set():
            try:
                ready, _, _ = select.select([self.read_fd], [], [], 0.2)
                if not ready:
                    continue
                chunk = os.read(self.read_fd, 1 << 16)
            except (OSError, ValueError):
                return
            if not chunk:
                break
            buf += chunk
            *lines, buf = buf.split(b"\n")
            for line in lines:
                self._take(line)
            if len(buf) > _MAX_LINE:
                buf, self._complete = b"", False
        if buf.strip():
            self._take(buf)

    def finish(self) -> Facts:
        """Wait a short time for the end of the pipe, stop the reader and return what it read."""
        self.close_writer()
        self._thread.join(_WAIT)
        self._stop.set()
        self._thread.join(1.0)
        if self.read_fd >= 0:
            os.close(self.read_fd)
            self.read_fd = -1
        counts = {"ok": 0, "fail": 0, "skip": 0}
        for status in self._tests.values():
            counts[status] += 1
        return Facts(counts["ok"], counts["fail"], counts["skip"], self._ended, self._exit, self._complete)


def open_record() -> Record | None:
    """A new record, or None where an inherited pipe is not available (Windows)."""
    if os.name == "nt":
        return None
    read_fd, write_fd = os.pipe()
    return Record(read_fd, write_fd)


def contradiction(facts: Facts | None, exit_code: int | None,
                  junit: tuple[int, int, int] | None) -> tuple[str, str] | None:
    """For a step that exited 0: None when the live record agrees, else the outcome and reason that replace the pass.

    A failure in the record is a failure whatever the output and the results file say. A record that does not end, ends
    with another status, or counts differently from the results file is not a pass that can be confirmed. `junit` is
    (failed, passed, skipped) from the results file, or None when no file is compared.
    """
    if facts is None:
        return None
    if facts.failed:
        return "failed", (f"exit 0, but the runner's live record shows {facts.failed} failed (the record comes from the "
                          "same process as the code under test, and can be forged too)")
    if not facts.ended or facts.exit != exit_code or not facts.complete:
        return "could_not_run", ("the runner's live record does not end with the exit the step reported, so the pass "
                                 "cannot be confirmed")
    if junit is not None and (junit[0], junit[1]) != (facts.failed, facts.passed):
        return "could_not_run", ("the results file and the runner's live record count the tests differently, so the "
                                 "pass cannot be confirmed")
    return None
