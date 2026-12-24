"""`session-verdict tests --since SHA`: which tests added since a commit notice none of the breaks tried.

It runs the repository's own code, in a copy, and says so first. It suggests; it changes and deletes nothing.
"""
from __future__ import annotations

import argparse
import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from .. import rerun, rerun_deps
from ..gitrepo import GitError, GitTooOld, git, repo_facts, require_git
from . import report
from .find import changes
from .judge import write_hook
from .worker import MARK, line_of

WORDS = json.loads((Path(__file__).resolve().parent.parent / "data" / "catches.json").read_text(encoding="utf-8"))
_WORKER = Path(__file__).resolve().parent / "worker.py"
STRICT_EXIT = 3


class _Refused(Exception):
    """A usage error: one line, exit 2."""


def _positive(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return value


def _parser() -> argparse.ArgumentParser:
    limits = WORDS["limits"]
    parser = argparse.ArgumentParser(
        prog="session-verdict tests",
        description="List the tests added or changed since a commit that notice none of the breaks tried. This runs "
                    "the repository's own code, in a copy. It changes and deletes nothing.")
    parser.add_argument("--since", metavar="SHA", required=True, help="the commit to compare with")
    parser.add_argument("--repo", metavar="DIR", default=".", help="the repo (default: the current folder)")
    parser.add_argument("--python", metavar="FILE", help="the Python that runs your tests (default: the repo's or "
                                                         "the active virtualenv, else python on PATH)")
    parser.add_argument("--breaks", type=_positive, default=limits["breaks"], help="most breaks a test "
                                                                                  "(default: %(default)s)")
    parser.add_argument("--seconds-per-run", type=_positive, default=limits["seconds_per_run"],
                        help="most seconds for one run of one test (default: %(default)s)")
    parser.add_argument("--time-limit", type=_positive, default=limits["time_limit"],
                        help="most seconds in all (default: %(default)s)")
    parser.add_argument("--jobs", type=_positive, default=min(limits["jobs"], os.cpu_count() or 1),
                        help="tests judged at once (default: %(default)s)")
    parser.add_argument("--json", action="store_true", help="print JSON")
    parser.add_argument("--strict", action="store_true",
                        help=f"exit {STRICT_EXIT} when a test never noticed a break or runs none of your code")
    return parser


def _commit(top: Path, rev: str) -> str:
    found = None if rev.startswith("-") else git(top, "rev-parse", "--verify", "-q", f"{rev}^{{commit}}", check=False)
    if not found or not found.strip():
        raise _Refused(f"--since is not a commit in this repository: {report._clean(rev)[:60]}")
    return found.strip()


def _environment(top: Path, pristine: Path, run_root: Path, python: str | None) -> tuple[str, list, dict]:
    """(the Python the tests run with, the repo's own package names, what the workers need of the environment)."""
    found = rerun_deps.find(top, os.environ, rerun._path_without_envs(top, run_root))
    deps = found or rerun_deps.Deps(top)
    own, roots = rerun_deps.own_names(pristine, deps)
    shims = rerun_deps.python_shims(run_root, deps.root) if deps.root is not None else None
    if python is None:
        python = str(rerun_deps._program(deps.root)) if deps.root is not None else "python"
    else:
        python = os.path.abspath(python)
        if not os.path.isfile(python):
            raise _Refused(f"--python is not a file: {report._clean(python)}")
    root = str(deps.root) if deps.root is not None else None
    return python, list(own), {"root": root, "roots": list(roots), "shims": str(shims) if shims else None}


def _not_run(test, why: str) -> dict:
    return {"file": test.path, "line": test.line, "name": test.shown, "status": "not_judged", "why": why, "tried": 0,
            "not_tried": 0, "noticed": None, "survived": [], "only_raise": False}


def _drive(job_file: Path, folder: Path, waiting: queue.Queue, rows: dict, deadline: float, procs: list) -> None:
    """Feed one worker tests until none are left; a worker that dies or overruns leaves its test not judged."""
    proc = None
    while True:
        try:
            index, test = waiting.get_nowait()
        except queue.Empty:
            break
        if time.time() >= deadline:
            rows[index] = _not_run(test, "time")
            continue
        if proc is None or proc.poll() is not None:
            proc = subprocess.Popen([sys.executable, str(_WORKER), str(job_file), tempfile.mkdtemp(dir=folder)],
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, encoding="utf-8", errors="replace")
            procs.append(proc)
        watch = threading.Timer(max(0.0, deadline - time.time()) + 60, proc.terminate)
        watch.daemon = True
        watch.start()
        try:
            proc.stdin.write(line_of(test))
            proc.stdin.flush()
            answer = next((line for line in iter(proc.stdout.readline, "") if line.startswith(MARK)), None)
        except (OSError, ValueError):
            answer = None
        finally:
            watch.cancel()
        rows[index] = json.loads(answer[len(MARK):]) if answer else _not_run(test, "error")
    if proc is not None:
        try:
            proc.stdin.close()
        except OSError:  # the worker is gone already
            pass
        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            proc.kill()


def judge(top: Path, since: str, args: argparse.Namespace) -> tuple[list, dict]:
    """(a row for every test added or changed since `since`, facts about the run)."""
    started = time.time()
    deadline = started + args.time_limit
    limits = {**WORDS["limits"], "breaks": args.breaks, "seconds_per_run": args.seconds_per_run}
    run_root = Path(tempfile.mkdtemp(prefix="session-verdict-tests-")).resolve()
    taken = rerun._catch_signals()
    procs: list = []
    try:
        info = rerun.prepare_copy(top, run_root / "pristine")
        pristine = run_root / "pristine"
        tests, changed = changes(top, pristine, since, limits["max_source_bytes"])
        rows: dict[int, dict] = {}
        facts = {"since": since[:7], "head": info.head[:7], "uncommitted_files": len(info.uncommitted)}
        if tests:
            python, own, deps = _environment(top, pristine, run_root, args.python)
            job = {"real": str(top), "pristine": str(pristine), "python": python, "own": own, "deps": deps,
                   "environment": deps["root"], "changed": sorted(changed), "limits": limits, "deadline": deadline,
                   "hook": str(write_hook(run_root / "hook"))}
            job_file = run_root / "job.json"
            job_file.write_text(json.dumps(job), encoding="utf-8")
            before = rerun.repo_state(top)
            (run_root / "work").mkdir()
            waiting: queue.Queue = queue.Queue()
            for index, test in enumerate(tests):
                if index < limits["max_tests"]:
                    waiting.put((index, test))
                else:
                    rows[index] = _not_run(test, "time")
            threads = [threading.Thread(target=_drive, daemon=True,
                                        args=(job_file, run_root / "work", waiting, rows, deadline, procs))
                       for _ in range(min(args.jobs, len(tests)))]
            for thread in threads:
                thread.start()
            for thread in threads:
                while thread.is_alive():
                    thread.join(0.2)
            moved = rerun.repo_moved(before, rerun.repo_state(top))
            facts["project_changed_while_running"] = moved
        facts["seconds"] = round(time.time() - started, 1)
        return [rows[i] for i in sorted(rows)], facts
    finally:
        for proc in procs:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=rerun._KILL_GRACE + 5)
                except subprocess.TimeoutExpired:
                    proc.kill()
        try:
            rerun._delete(run_root)
        finally:
            if taken:
                rerun._release_signals()


def run(argv: list[str]) -> int:
    """The `tests` command: 0, or with --strict 3 when something was listed; 2 usage, 1 git failed."""
    try:
        args = _parser().parse_args(argv)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 2
    try:
        repo = Path(args.repo).absolute()
        if not repo.is_dir():
            raise _Refused(f"the repo is not a folder: {report._clean(repo)}")
        require_git(repo)
        facts = repo_facts(repo)
        if not facts.has_commits:
            raise _Refused(facts.problems[0])
        top = Path(git(repo, "rev-parse", "--show-toplevel").rstrip("\n"))
        since = _commit(top, args.since)
        print(WORDS["warning"], file=sys.stderr, flush=True)
        rows, about = judge(top, since, args)
    except (_Refused, GitTooOld) as exc:
        print(f"session-verdict: {exc}", file=sys.stderr)
        return 2
    except rerun.Interrupted as exc:
        print(f"session-verdict: stopped ({exc}); the copy was deleted", file=sys.stderr)
        return 1
    except (GitError, rerun.CopyError) as exc:
        print(f"session-verdict: git failed: {report._clean(exc)}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"session-verdict: a file operation failed: {report._clean(exc.strerror or type(exc).__name__)}",
              file=sys.stderr)
        return 2
    if about.get("project_changed_while_running"):
        print(f"session-verdict: your project changed while the tests ran ({about['project_changed_while_running']}); "
              "do not trust this result", file=sys.stderr)
    if args.json:
        print(json.dumps(report.document(rows, about, WORDS), indent=1))
    else:
        print("\n".join(report.lines(rows, about["since"], WORDS)))
    listed = any(r["status"] in ("missed", "no_code") for r in rows)
    return STRICT_EXIT if args.strict and listed else 0
