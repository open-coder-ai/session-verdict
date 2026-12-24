"""Notes which lines of the copy's own code a test runs; loaded by path in the test process, standard library only."""
from __future__ import annotations

import os
import sys
import threading

_TEST_DIRS = frozenset({"test", "tests", "testing"})
_NOT_OURS = frozenset({"site-packages", "dist-packages", "node_modules", ".venv", "venv", ".git"})


def is_test_file(name: str) -> bool:
    """Whether a file name is one pytest or unittest collects."""
    return name.endswith(".py") and (name.startswith("test") or name.endswith("_test.py") or name == "conftest.py")


def is_source(rel: str) -> bool:
    """Whether a path relative to the copy is the repository's own code, not a test and not an installed package."""
    parts = rel.replace("\\", "/").split("/")
    if not parts[-1].endswith(".py") or is_test_file(parts[-1]):
        return False
    return not any(p in _NOT_OURS or p in _TEST_DIRS for p in parts[:-1])


class Tracer:
    """Appends "phase, line, file" for each line of the repository's code, once per phase, as soon as it first runs."""

    def __init__(self, tree: str, out_path: str):
        self.tree = os.path.normcase(os.path.realpath(tree)) + os.sep
        self.fd = os.open(out_path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        self.phase, self.on, self._seen, self._known = "c", False, set(), {}
        self._tool = None

    def rel(self, filename: str) -> str | None:
        """The file's path in the copy with "/", or None when it is not the repository's code."""
        if filename not in self._known:
            found = None
            if not filename.startswith("<"):
                real = os.path.normcase(os.path.realpath(filename))
                if real.startswith(self.tree):
                    rel = os.path.realpath(filename)[len(self.tree):].replace(os.sep, "/")
                    found = rel if is_source(rel) else None
            self._known[filename] = found
        return self._known[filename]

    def _note(self, rel: str, line: int) -> None:
        key = (self.phase, rel, line)
        if key not in self._seen:
            self._seen.add(key)
            try:
                os.write(self.fd, f"{self.phase}\t{line}\t{rel}\n".encode("utf-8", errors="replace"))
            except OSError:
                pass

    def mark(self, text: str) -> None:
        """A line of its own in the record, such as that another process was not followed."""
        try:
            os.write(self.fd, (text + "\n").encode("utf-8"))
        except OSError:
            pass

    def set_phase(self, phase: str) -> None:
        """Start counting under a new phase: a line already noted is noted again."""
        self.phase = phase
        if self._tool is not None:
            sys.monitoring.restart_events()

    def start(self) -> None:
        """Begin to note lines, with sys.monitoring where there is one, else sys.settrace."""
        if self.on:
            return
        self.on = True
        monitoring = getattr(sys, "monitoring", None)
        if monitoring is not None:
            for tool in (4, 3, 2):
                try:
                    monitoring.use_tool_id(tool, "session-verdict-catches")
                except ValueError:
                    continue
                self._tool = tool
                monitoring.register_callback(tool, monitoring.events.LINE, self._line)
                monitoring.set_events(tool, monitoring.events.LINE)
                monitoring.restart_events()
                return
        threading.settrace(self._call)
        sys.settrace(self._call)

    def stop(self) -> None:
        """Stop noting lines."""
        if not self.on:
            return
        self.on = False
        if self._tool is not None:
            sys.monitoring.set_events(self._tool, 0)
            sys.monitoring.free_tool_id(self._tool)
            self._tool = None
            return
        sys.settrace(None)
        threading.settrace(None)

    def _line(self, code, line: int):
        rel = self.rel(code.co_filename)
        if rel is not None:
            self._note(rel, line)
        return sys.monitoring.DISABLE

    def _call(self, frame, event, arg):
        rel = self.rel(frame.f_code.co_filename)
        if rel is None:
            return None

        def local(frame, event, arg):
            if event == "line" and self.on:
                self._note(rel, frame.f_lineno)
            return local

        return local
