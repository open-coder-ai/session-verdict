"""A linear-time check that compares two input sizes in one process, never a wall-clock bound in seconds.

A slow or busy runner stretches both measurements, so the ratio holds. A base run too short for the clock is no
base at all (a few milliseconds is inside timer and scheduler noise), so the small input is first grown until one run
takes at least BASE seconds. Linear work grows by FACTOR when the input does; quadratic work grows by FACTOR squared. The bound sits at FACTOR to the 1.5, the geometric middle, so noise has
to nearly triple a linear ratio before the check fails and a quadratic ratio has to fall by nearly a third to pass.
"""
import gc
import math
import time

FACTOR = 8
# A timing below this is treated as this long, so a run too short for the clock does not make the ratio huge.
FLOOR = 0.005
# The small input is grown until one run takes at least this long, so the ratio is measured well above timer noise.
BASE = 0.05
# The small input never grows past this many times the size asked for, so work that stops growing (a capped read)
# cannot ask for an enormous input; the bound is not loosened to make up for it.
MAX_GROWTH = 64


def best_of(run, arg, repeats, clock):
    """The fastest of `repeats` runs: a pause on a busy runner lengthens one run, not all of them."""
    best = float("inf")
    for _ in range(repeats):
        started = clock()
        run(arg)
        best = min(best, clock() - started)
    return best


def grown_size(run, make, size, base, clock, ceiling=None):
    """`size`, or the first larger size whose single run takes `base` seconds or more.

    It stops at `ceiling` (default MAX_GROWTH times `size`): code that refuses input past a cap does little work
    beyond it, so a caller that knows the cap passes a ceiling that keeps the large input under it.
    """
    limit = max(size, ceiling if ceiling is not None else size * MAX_GROWTH)
    while True:
        arg = make(size)
        started = clock()
        run(arg)
        took = clock() - started
        if took >= base or size >= limit:
            return size
        size = min(limit, size * max(2, min(16, math.ceil(1.2 * base / max(took, 1e-6)))))


def growth(run, make, size, factor=FACTOR, repeats=3, clock=time.perf_counter, base=BASE, ceiling=None):
    """(small seconds, large seconds): run(make(size)) and run(make(size * factor)), each the best of `repeats`.

    `size` is first grown until one run takes `base` seconds. The inputs are built before the clock starts, and the
    collector is paused so a collection does not land in one run and not the other.
    """
    was_on = gc.isenabled()
    gc.disable()
    try:
        size = grown_size(run, make, size, base, clock, ceiling)
        small_in, large_in = make(size), make(size * factor)
        return best_of(run, small_in, repeats, clock), best_of(run, large_in, repeats, clock)
    finally:
        if was_on:
            gc.enable()


def ratio_of(run, make, size, factor=FACTOR, repeats=3, clock=time.perf_counter, base=BASE, ceiling=None):
    small, large = growth(run, make, size, factor, repeats, clock, base, ceiling)
    return large / max(small, FLOOR), small, large


def assert_linear(run, make, size, factor=FACTOR, repeats=3, clock=time.perf_counter, label="", base=BASE, ceiling=None):
    """Fail when `factor` times the input costs more than factor ** 1.5 times the time."""
    ratio, small, large = ratio_of(run, make, size, factor, repeats, clock, base, ceiling)
    bound = factor ** 1.5
    assert ratio < bound, (f"{label} {factor}x the input took {ratio:.1f}x the time ({small:.4f} s then {large:.4f} s); "
                           f"linear is about {factor}, quadratic about {factor ** 2}, the bound {bound:.1f}").strip()
