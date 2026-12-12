"""SV-W7: the compare child has a per-pair time budget and a memory cap on every OS.

POSIX: SIGALRM and RLIMIT_AS (unchanged). Windows: a timer thread and a job object with a process memory limit.
The thread path is also run on POSIX, with SIGALRM taken away from the child, so Linux CI measures the code Windows runs.
Tests marked windows_only run on windows-latest and are skipped elsewhere.
"""
import json
import os
import subprocess
import sys
import time
import warnings

import pytest

from session_verdict import attribution as rule


def _report(text):
    """A measurement, shown in the CI log (a warning summary prints for passing tests; stdout does not)."""
    print(text)
    warnings.warn(text, UserWarning, stacklevel=2)


windows_only = pytest.mark.skipif(os.name != "nt", reason="needs Windows: a job object")

SAME = [["a = (1)\n", "a = 1\n"], ["s = 'a'\n", 's = "a"\n'], ["f(a,)\n", "f(a)\n"]]
DIFFER = [["a = 1\n", "a = 2\n"], ["x = f(a)\n", "x = g(a)\n"]]
LOOP = "".join(f"x{i} = foo(a, [1, 2, 3], {{'k': b}})\n" for i in range(7000))  # a Python loop of seconds in the child
HUGE = "x=[" + ",".join(["1"] * 800000) + "]\n"  # its tree needs far more than CAP
CAP = 200 * 1024 * 1024
BUDGET = 0.5


def _no_alarm_script(tmp_path):
    """The compare script run as the child runs on Windows: with no SIGALRM and no setitimer."""
    wrapper = tmp_path / "no_alarm.py"
    wrapper.write_text(
        "import runpy, signal, sys\n"
        "if hasattr(signal, 'setitimer'):\n    del signal.setitimer\n"
        f"runpy.run_path({str(rule._COMPARE_SCRIPT)!r}, run_name='__main__')\n", encoding="utf-8")
    return wrapper


@pytest.fixture(params=["default", "timer_thread"])
def child(request, monkeypatch, tmp_path):
    """The real child, by the path the OS uses ('default') and, off Windows, by the Windows path ('timer_thread')."""
    if request.param == "timer_thread":
        if os.name == "nt":
            pytest.skip("the default path on Windows is the timer thread")
        monkeypatch.setattr(rule, "_COMPARE_SCRIPT", _no_alarm_script(tmp_path))
    monkeypatch.setattr(rule, "COMPARE_PAIR_SECONDS", BUDGET)
    return request.param


def test_a_looping_pair_is_skipped_within_its_budget_and_the_next_pairs_are_answered(child):
    pairs = [*SAME, [LOOP, LOOP + "\n"], *DIFFER]
    started = time.monotonic()
    answers = rule._run_child(pairs, 10.0)
    wall = time.monotonic() - started
    assert answers == ["same", "same", "same", "skip", "differ", "differ"]
    # the loop alone took the budget; the other five pairs take milliseconds; the child start-up is interpreter start
    _report(f"SV-W7 [{child}] looping pair + 5 others: {wall:.2f} s wall for the child, per-pair budget {BUDGET} s")
    assert wall < BUDGET + 3.0, f"{wall:.2f} s"


def test_the_looping_pair_alone_ends_at_its_budget_not_at_the_parent_timeout(child):
    started = time.monotonic()
    assert rule._child([[LOOP, LOOP + "\n"]]) == ["skip"]
    wall = time.monotonic() - started
    _report(f"SV-W7 [{child}] one looping pair: {wall:.2f} s wall, per-pair budget {BUDGET} s, parent timeout {rule.COMPARE_SECONDS} s")
    assert wall < rule.COMPARE_SECONDS


def test_a_source_that_needs_more_than_the_cap_fails_in_the_child_and_the_checker_goes_on(child, monkeypatch):
    monkeypatch.setattr(rule, "COMPARE_MEMORY_BYTES", CAP)
    monkeypatch.setattr(rule, "COMPARE_PAIR_SECONDS", 4.0)
    started = time.monotonic()
    done = subprocess.run(
        [sys.executable, "-I", "-S", str(rule._COMPARE_SCRIPT), "4", "8", *([str(CAP)] if os.name == "nt" else [])],
        input=json.dumps([[HUGE, HUGE]]), capture_output=True, text=True, check=False,
        preexec_fn=rule._limit_memory if hasattr(os, "fork") else None)
    wall = time.monotonic() - started
    # the child itself met the cap: its answer is skip (MemoryError caught in judge) or it exited non-zero
    failed = done.returncode != 0 or json.loads(done.stdout) == ["skip"]
    _report(f"SV-W7 [{child}] over-cap source: child exit {done.returncode}, stdout {done.stdout.strip()[:40]!r}, "
          f"stderr {done.stderr.strip()[-120:]!r}, {wall:.2f} s")
    assert failed
    # this process is alive and the next ask is answered, with the same cap
    assert rule._child([*SAME]) == ["same", "same", "same"]
    assert rule._child([[HUGE, HUGE]]) == ["skip"]
    assert rule._child([*DIFFER]) == ["differ", "differ"]


def test_a_child_with_a_budget_and_no_way_to_keep_it_ends_with_an_error(tmp_path):
    wrapper = tmp_path / "bare.py"
    wrapper.write_text(
        "import ctypes, runpy, signal\n"
        "if hasattr(signal, 'setitimer'):\n    del signal.setitimer\n"
        "del ctypes.pythonapi\n"
        f"runpy.run_path({str(rule._COMPARE_SCRIPT)!r}, run_name='__main__')\n", encoding="utf-8")
    done = subprocess.run([sys.executable, "-I", "-S", str(wrapper), "1", "2"], input=json.dumps(SAME),
                          capture_output=True, text=True, check=False)
    assert done.returncode == 72 and done.stdout == ""
    assert "no way to limit the time" in done.stderr


def test_the_parent_call_keeps_its_timeout_and_the_windows_child_gets_the_cap(monkeypatch):
    seen = {}

    def fake(argv, **kw):
        seen["argv"], seen["kw"] = argv, kw
        return subprocess.CompletedProcess(argv, 0, stdout="[\"same\"]", stderr="")

    monkeypatch.setattr(rule.subprocess, "run", fake)
    monkeypatch.setattr(rule.os, "name", "nt")
    assert rule._run_child([SAME[0]], 7.0) == ["same"]
    assert seen["kw"]["timeout"] == 7.0
    assert seen["argv"][-1] == str(rule.COMPARE_MEMORY_BYTES) and len(seen["argv"]) == 7
    monkeypatch.setattr(rule.os, "name", "posix")
    rule._run_child([SAME[0]], 7.0)
    assert seen["kw"]["timeout"] == 7.0 and len(seen["argv"]) == 6


@windows_only
def test_the_job_memory_limit_is_set_on_the_child_process():
    """On the runner: a process put in a job with a memory limit cannot commit more than the limit."""
    code = ("import sys\nsys.path.insert(0, sys.argv[1])\nfrom session_verdict import winfs\n"
            "winfs.limit_own_memory(int(sys.argv[2]))\n"
            "try:\n    bytearray(int(sys.argv[2]) * 2)\nexcept MemoryError:\n    print('MemoryError')\n")
    src = os.path.join(os.path.dirname(__file__), "..", "src")
    done = subprocess.run([sys.executable, "-c", code, src, str(CAP)], capture_output=True, text=True, check=False)
    _report(f"SV-W7 job memory limit: exit {done.returncode}, stdout {done.stdout.strip()!r}, stderr {done.stderr.strip()[-120:]!r}")
    assert done.stdout.strip() == "MemoryError"
