"""Run a function in a child process with a time limit, on fork (POSIX) or spawn (Windows has no fork).

The limit counts from when the child starts running the function, not from when the process is started: a spawned
child first imports the test module, which can take longer than the limit itself.
"""
from __future__ import annotations

import multiprocessing
from collections.abc import Callable, Iterable


def _run(started, target: Callable, args: tuple) -> None:
    """In the child: say the function is starting, then run it."""
    started.set()
    target(*args)


def _context():
    methods = multiprocessing.get_all_start_methods()
    return multiprocessing.get_context("fork" if "fork" in methods else "spawn")


def _serve(conn, target: Callable) -> None:
    """In the child: run target over each argument tuple sent, saying when each starts and that it returned. A call that
    raises or exits ends the child, which the parent reads as that call not finishing."""
    while (args := conn.recv()) is not None:
        conn.send("started")
        target(*args)
        conn.send(True)


def finishes_each(target: Callable, calls: Iterable[tuple], seconds: float, startup: float = 120.0) -> list[bool]:
    """For each argument tuple of calls, whether target(*args) returned within seconds. One child runs them in turn, so
    a process is not started for each; a child that overruns or dies is terminated and the next call gets a new one."""
    ctx = _context()
    results, child, conn = [], None, None
    for args in calls:
        if child is None:
            conn, theirs = ctx.Pipe()
            child = ctx.Process(target=_serve, args=(theirs, target), daemon=True)
            child.start()
            theirs.close()
        done = None
        try:
            conn.send(args)
            if conn.poll(startup):
                conn.recv()  # "started": the limit counts from here
                if conn.poll(seconds):
                    done = conn.recv()
        except (EOFError, OSError):
            pass  # the child died
        results.append(bool(done))
        if done is None:
            child.terminate()
            child.join()
            conn.close()
            child = None
    if child is not None:
        conn.send(None)
        child.join(startup)
        if child.is_alive():
            child.terminate()
            child.join()
        conn.close()
    return results


def finishes(target: Callable, args: tuple, seconds: float, startup: float = 120.0) -> tuple[bool, int | None]:
    """(whether target(*args) returned within seconds, the child's exit code); an overrunning child is terminated."""
    ctx = _context()
    started = ctx.Event()
    child = ctx.Process(target=_run, args=(started, target, args))
    child.start()
    started.wait(startup)
    child.join(seconds)
    alive = child.is_alive()
    if alive:
        child.terminate()
        child.join()
    return not alive, child.exitcode
