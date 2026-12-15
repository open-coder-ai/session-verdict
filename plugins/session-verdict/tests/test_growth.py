"""The growth check passes linear work and fails quadratic work, so a converted timing test still catches a regression."""
import pytest
from growth import FACTOR, assert_linear, ratio_of


def linear(text):
    return sum(1 for _ in text)


def quadratic(text):
    n = len(text)
    return sum(1 for i in range(n) for _ in range(i))


def make(n):
    return "x" * n


def test_linear_work_passes():
    assert_linear(linear, make, 200_000)


def test_quadratic_work_fails():
    with pytest.raises(AssertionError, match="quadratic about 64"):
        assert_linear(quadratic, make, 600, base=0)  # no growth: real quadratic work at 50 ms would run for minutes


def test_quadratic_work_is_far_above_the_bound():
    ratio, _, _ = ratio_of(quadratic, make, 600, base=0)
    assert ratio > FACTOR ** 2 / 2, ratio


class FakeClock:
    """A clock the measured function advances itself, so a test sets exactly what each run costs."""

    def __init__(self, per_item, stall_from=None, stall=0.0, power=1):
        self.now, self.per_item, self.stall_from, self.stall, self.power = 0.0, per_item, stall_from, stall, power

    def __call__(self):
        return self.now

    def run(self, n):
        self.now += self.per_item * n ** self.power
        if self.stall_from is not None and self.now >= self.stall_from:
            self.now += self.stall


def test_a_base_too_short_for_the_clock_is_grown_before_the_ratio_is_taken():
    clock = FakeClock(1e-7)
    _, small, _ = ratio_of(clock.run, lambda n: n, 50_000, clock=clock)
    assert small >= 0.05, small


def test_a_busy_stretch_on_the_large_run_does_not_fail_linear_work():
    """The CI failure in miniature: a 5 ms base and a runner pause across the large runs made linear work read as 14x."""
    clock = FakeClock(1e-7, stall_from=0.01, stall=0.03)
    ratio, small, _ = ratio_of(clock.run, lambda n: n, 50_000, clock=clock)
    assert small >= 0.05 and ratio < FACTOR ** 1.5, (ratio, small)


def test_quadratic_work_still_fails_when_its_base_is_short():
    clock = FakeClock(1e-9, power=2)
    with pytest.raises(AssertionError, match="quadratic about 64"):
        assert_linear(clock.run, lambda n: n, 2_000, clock=clock)


def test_the_input_is_never_grown_past_the_cap():
    sizes = []
    clock = FakeClock(0.0)
    ratio_of(lambda n: sizes.append(n), lambda n: n, 100, clock=clock)
    assert max(sizes) <= 100 * 64 * FACTOR, max(sizes)


def test_the_bound_is_not_loosened():
    clock = FakeClock(1e-7, stall_from=0.0, stall=0.0)
    ratio, _, _ = ratio_of(clock.run, lambda n: n, 50_000, clock=clock)
    assert abs(ratio - FACTOR) < 0.01


def test_a_ceiling_keeps_the_large_input_under_a_cap():
    sizes = []
    clock = FakeClock(0.0)
    ratio_of(lambda n: sizes.append(n), lambda n: n, 100, clock=clock, ceiling=400)
    assert max(sizes) == 400 * FACTOR, max(sizes)
