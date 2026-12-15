"""A linear-time check that compares two input sizes in one process, never a wall-clock bound in seconds.

A slow or busy runner stretches both measurements, so the ratio holds. Linear work grows by FACTOR when the input
does; quadratic work grows by FACTOR squared. The bound sits at FACTOR to the 1.5, the geometric middle, so noise has
to nearly triple a linear ratio before the check fails and a quadratic ratio has to fall by nearly a third to pass.
"""
import gc
import time

FACTOR = 8
# A timing below this is treated as this long, so a run too short for the clock does not make the ratio huge.
FLOOR = 0.005


def best_of(run, arg, repeats, clock):
    """The fastest of `repeats` runs: a pause on a busy runner lengthens one run, not all of them."""
    best = float("inf")
    for _ in range(repeats):
        started = clock()
        run(arg)
        best = min(best, clock() - started)
    return best


def growth(run, make, size, factor=FACTOR, repeats=3, clock=time.perf_counter):
    """(small seconds, large seconds): run(make(size)) and run(make(size * factor)), each the best of `repeats`.

    The inputs are built before the clock starts, and the collector is paused so a collection does not land in one
    run and not the other.
    """
    small_in, large_in = make(size), make(size * factor)
    was_on = gc.isenabled()
    gc.disable()
    try:
        return best_of(run, small_in, repeats, clock), best_of(run, large_in, repeats, clock)
    finally:
        if was_on:
            gc.enable()


def ratio_of(run, make, size, factor=FACTOR, repeats=3, clock=time.perf_counter):
    small, large = growth(run, make, size, factor, repeats, clock)
    return large / max(small, FLOOR), small, large


def assert_linear(run, make, size, factor=FACTOR, repeats=3, clock=time.perf_counter, label=""):
    """Fail when `factor` times the input costs more than factor ** 1.5 times the time."""
    ratio, small, large = ratio_of(run, make, size, factor, repeats, clock)
    bound = factor ** 1.5
    assert ratio < bound, (f"{label} {factor}x the input took {ratio:.1f}x the time ({small:.4f} s then {large:.4f} s); "
                           f"linear is about {factor}, quadratic about {factor ** 2}, the bound {bound:.1f}").strip()
