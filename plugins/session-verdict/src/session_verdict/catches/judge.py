"""Judges one test in one copy: unbroken twice, then one break at a time until it notices one."""
from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path

from .. import rerun
from ..setting import Step
from .breaks import Break, candidates
from .find import Test, parse
from .reason import calls_test_code, imported_values, looks_at_files, names_in, read_by_checks, reason, test_node

_HERE = Path(__file__).resolve().parent
_LAUNCH = _HERE.parent / "launch.py"
_PROJECT_FILES = ("pytest.ini", "pyproject.toml", "setup.cfg", "tox.ini", "setup.py")
_HOOK = """import os, runpy, sys
try:
    if os.environ.get("SVC_TRACE"):
        _t = runpy.run_path(os.environ["SVC_TRACER"])["Tracer"](os.environ["SVC_TREE"], os.environ["SVC_TRACE"])
        _t.start()
except Exception:
    pass
try:
    if os.environ.get("SV_DEPS_HOOK"):
        runpy.run_path(os.environ["SV_DEPS_HOOK"], run_name="sv_deps_hook")
except Exception:
    pass
"""


def write_hook(folder: Path) -> Path:
    """The sitecustomize that has child Pythons note their lines too; returns its folder."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "sitecustomize.py").write_text(_HOOK, encoding="utf-8")
    return folder


def _snapshot(root: Path) -> dict[str, tuple]:
    """Every entry of a tree: folders, links by target, files by size and time."""
    found = {}
    for dirpath, dirnames, filenames in os.walk(root):
        for name in dirnames + filenames:
            path = os.path.join(dirpath, name)
            rel = os.path.relpath(path, root)
            try:
                if os.path.islink(path):
                    found[rel] = ("link", os.readlink(path))
                elif os.path.isdir(path):
                    found[rel] = ("dir",)
                else:
                    info = os.lstat(path)
                    found[rel] = ("file", info.st_size, info.st_mtime_ns)
            except OSError:
                found[rel] = ("gone",)
    return found


class Copy:
    """A test's own copy of the tree, put back as it was after every run."""

    def __init__(self, pristine: Path, run_root: Path):
        self.pristine, self.run_root, self.tree = pristine, run_root, run_root / "tree"
        run_root.mkdir(parents=True, exist_ok=True)
        shutil.copytree(pristine, self.tree, symlinks=True)
        self.clean = _snapshot(self.tree)

    def restore(self) -> None:
        """Undo whatever the run wrote, added or removed."""
        try:
            now = _snapshot(self.tree)
            for rel in sorted(set(now) - set(self.clean), key=len):
                self._remove(self.tree / rel)
            for rel in sorted(self.clean, key=len):
                if now.get(rel) == self.clean[rel]:
                    continue
                path, source = self.tree / rel, self.pristine / rel
                if self.clean[rel][0] == "dir":
                    if now.get(rel, ("",))[0] != "dir":
                        self._remove(path)
                        path.mkdir()
                    continue
                self._remove(path)
                shutil.copy2(source, path, follow_symlinks=False)
        except OSError:
            rerun._delete(self.tree)
            shutil.copytree(self.pristine, self.tree, symlinks=True)
        self.clean = _snapshot(self.tree)

    @staticmethod
    def _remove(path: Path) -> None:
        if os.path.islink(path) or os.path.isfile(path):
            os.unlink(path)
        elif os.path.isdir(path):
            rerun._delete(path)


def _cwd(tree: Path, rel: str) -> Path:
    """The nearest folder above the test file that holds a project file, else the tree's top."""
    folder = (tree / rel).parent
    while folder != tree:
        if any((folder / name).is_file() for name in _PROJECT_FILES):
            return folder
        folder = folder.parent
    return tree


class Judge:
    """Runs and judges tests in one copy; `job` holds what the whole run shares."""

    def __init__(self, job: dict, copy: Copy):
        self.job, self.copy, self.limits = job, copy, job["limits"]
        self.repo = Path(job["real"])

    def _run(self, test: Test, timeout: int) -> tuple[str, dict, list, bool]:
        """(outcome, the probe's result, lines run, whether a child could not be followed) of one run."""
        root, tree = self.copy.run_root, self.copy.tree
        result, trace, job = root / "result.json", root / "trace.tsv", root / "job.json"
        for path in (result, trace):
            path.unlink(missing_ok=True)
        cwd = _cwd(tree, test.path)
        inside = (tree / test.path).relative_to(cwd).as_posix()
        nodeid = "::".join(p for p in (inside, test.cls, test.name) if p)
        dotted = ".".join(p for p in (*inside[:-3].split("/"), test.cls, test.name) if p) if test.unit else None
        job.write_text(json.dumps({
            "tree": str(tree), "real": self.job["real"], "own": self.job["own"], "environment": self.job["environment"],
            "nodeid": nodeid, "dotted": dotted, "trace": str(trace), "result": str(result), "launch": str(_LAUNCH),
            "tracer": str(_HERE / "trace.py")}), encoding="utf-8")
        step = Step("test", (self.job["python"], "-I", str(_HERE / "probe.py"), str(job)), timeout)
        extra = {"PYTHONPATH": self.job["hook"], "PYTHONDONTWRITEBYTECODE": "1", "SVC_TRACE": str(trace),
                 "SVC_TREE": str(tree), "SVC_TRACER": str(_HERE / "trace.py")}
        try:
            raw = rerun.run_step(step, cwd, root, self.repo, extra)
            found = self._outcome(raw, result)
        finally:
            self.copy.restore()
        ran, unseen, spawned = [], False, False
        try:
            for line in trace.read_bytes().decode("utf-8", errors="replace").splitlines():
                parts = line.split("\t", 2)
                if len(parts) == 3 and parts[1].isdigit():
                    ran.append((parts[0], parts[2], int(parts[1])))
                elif line == "U":
                    unseen = True
                elif line == "P":
                    spawned = True
        except OSError:
            pass
        return found[0], {**found[1], "spawned": spawned}, ran, unseen

    @staticmethod
    def _outcome(raw, result: Path) -> tuple[str, dict]:
        if raw.timed_out:
            return "timeout", {}
        if raw.error is not None or raw.exit_code in (126, 127):
            return "error", {}
        try:
            data = json.loads(result.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return "crash", {}  # the process ended under the test
        if not data["runner"]:
            return "no_runner", data
        if data["collect_error"]:
            return "broke_on_load", data
        if data["failed"]:
            return ("fail" if data["by_check"] else "crash"), data
        if data["exit"] not in (0, 5):
            return "fail", data
        if data["passed"]:
            return "pass", data
        return ("skipped" if data["skipped"] else "not_found"), data

    def _left(self) -> float:
        return self.job["deadline"] - time.time()

    def _timeout(self, slowest: float) -> int:
        return int(min(self.limits["seconds_per_run"], max(self.limits["least_seconds_per_run"],
                                                           slowest * self.limits["slower_than_unbroken"])) + 0.999)

    def _emptied(self, test: Test, row: dict, stored: list, slowest: float) -> dict | None:
        """For a test that runs none of the functions: empty the files it reads, one at a time.

        It can only show that the test notices; a test that does not is not listed for it.
        """
        for path in stored[: self.limits["max_functions"]]:
            target = self.copy.tree / path
            if self._left() <= 0 or target.is_symlink() or not target.is_file() or not target.stat().st_size:
                continue
            made = Break("file", f"`{path}` is emptied", path, b"")
            target.write_bytes(made.source)
            row["tried"] += 1
            if self._run(test, max(1, int(min(self._timeout(slowest), self._left()) + 0.999)))[0] == "fail":
                row["status"], row["noticed"] = "noticed", made.what
                return row
        return None

    def judge(self, test: Test) -> dict:
        """The row for one test."""
        row = {"file": test.path, "line": test.line, "name": test.shown, "status": "not_judged", "why": None,
               "tried": 0, "not_tried": 0, "noticed": None, "survived": [], "only_raise": False}

        def give_up(why):
            row["why"] = why
            return row

        most = self.limits["seconds_per_run"]
        ran, unseen, facts, slowest = [], False, {}, 0.0
        for attempt in (1, 2):
            if self._left() <= 0:
                return give_up("time")
            started = time.monotonic()
            outcome, data, lines, lost = self._run(test, max(1, int(min(most, self._left()) + 0.999)))
            slowest = max(slowest, time.monotonic() - started)
            if outcome != "pass":
                if outcome == "timeout" and self._left() <= 0:
                    return give_up("time")
                if attempt == 2:
                    return give_up("unstable")
                why = {"skipped": "skipped", "not_found": "not_found", "no_runner": "no_runner", "error": "error",
                       "timeout": "slow"}
                return give_up(why.get(outcome, "fails"))
            ran, unseen, facts = ran + lines, unseen or lost, data
        if facts["leaked"]:
            return give_up("leaked")

        source = (self.copy.tree / test.path).read_bytes()
        module = parse(source)
        node = test_node(module, test.cls, test.name) if module else None
        if node is None:
            return give_up("not_found")

        def read(path):
            try:
                file = self.copy.tree / path
                return file.read_bytes() if file.stat().st_size <= self.limits["max_source_bytes"] else None
            except OSError:
                return None

        stored = [p for p in facts["opened"] if p != test.path and not p.endswith(".py")]
        changed = {tuple(c) for c in self.job["changed"]}
        todo, ran_code = candidates(ran, facts["modules"], read, changed, names_in(module, node),
                                    imported_values(module, node), read_by_checks(module, node), self.limits)
        if not ran_code and not any(b.kind == "value" for b in todo):
            if unseen:
                return give_up("unseen")
            if looks_at_files(node) or any(p != test.path for p in facts["opened"]):
                return self._emptied(test, row, stored, slowest) or give_up("reads_files")
            if facts["spawned"]:
                return give_up("programs")
            if calls_test_code(module, node, set(facts["test_modules"])):
                return give_up("test_code")
            row["status"], row["reason"] = "no_code", reason(module, node)
            return row
        if not todo:
            return give_up("unseen" if unseen else "nothing_to_break")

        timeout = self._timeout(slowest)
        limit, runs, out_of_time = self.limits["breaks"], 0, False
        for made in todo:
            if row["tried"] >= limit or runs >= limit + 4:
                break
            if self._left() <= 0:
                out_of_time = True
                break
            target = self.copy.tree / made.path
            target.write_bytes(made.source)
            runs += 1
            outcome = self._run(test, max(1, int(min(timeout, self._left()) + 0.999)))[0]
            if outcome in ("broke_on_load", "error", "no_runner", "not_found"):
                continue  # broke before the test could run: says nothing about the test
            if outcome == "timeout" and self._left() <= 0:
                out_of_time = True
                break
            row["tried"] += 1
            if outcome == "pass":
                row["survived"].append(made.what)
            elif outcome == "crash" or made.kind == "raise" and outcome != "fail":
                row["only_raise"] = True  # the code blew up under the test: no check of the test saw a wrong value
            else:
                row["status"], row["noticed"] = "noticed", made.what
                return row
        row["not_tried"] = max(0, len(todo) - runs)
        if out_of_time and row["tried"] < min(limit, len(todo)):
            return give_up("time")
        if unseen:
            return give_up("unseen")
        if not row["survived"]:
            if row["only_raise"] and reason(module, node) == "other":
                row["status"], row["noticed"] = "noticed", "the code crashing"
                return row
            return give_up("only_crashes" if row["only_raise"] else "nothing_to_break")
        why = reason(module, node)
        if row["only_raise"] and why == "other":
            # it has checks that can fail, and it did fail under a break
            row["status"], row["noticed"] = "noticed", "the code crashing"
            return row
        if (stored or looks_at_files(node)) and len(row["survived"]) < 2:
            return give_up("one_break")
        row["status"], row["reason"] = "missed", why
        return row
