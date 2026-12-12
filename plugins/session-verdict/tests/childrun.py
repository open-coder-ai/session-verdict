"""Run a function in a child process with a time limit, on fork (POSIX) or spawn (Windows has no fork).

The limit counts from when the child starts running the function, not from when the process is started: a spawned
child first imports the test module, which can take longer than the limit itself.
"""
from __future__ import annotations

import multiprocessing
from collections.abc import Callable


def _run(started, target: Callable, args: tuple) -> None:
    """In the child: say the function is starting, then run it."""
    started.set()
    target(*args)


def finishes(target: Callable, args: tuple, seconds: float, startup: float = 120.0) -> tuple[bool, int | None]:
    """(whether target(*args) returned within seconds, the child's exit code); an overrunning child is terminated."""
    methods = multiprocessing.get_all_start_methods()
    ctx = multiprocessing.get_context("fork" if "fork" in methods else "spawn")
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
