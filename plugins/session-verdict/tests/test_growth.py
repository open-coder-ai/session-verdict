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
        assert_linear(quadratic, make, 600)


def test_quadratic_work_is_far_above_the_bound():
    ratio, _, _ = ratio_of(quadratic, make, 600)
    assert ratio > FACTOR ** 2 / 2, ratio
