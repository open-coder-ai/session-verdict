"""Review R9c point 3: what the README's cost list says a formatter run costs, pinned against the child."""
from session_verdict.attribution import _child

WRAPPED = "f(a, b)  # c\n"
BROKEN = "f(\n    a,\n    b,\n)  # c\n"


def test_a_number_respelled_by_value_is_the_same_tree_and_costs_nothing():
    assert _child([["x = 0x10\n", "x = 16\n"], ["x = 1_000\n", "x = 1000\n"]]) == ["same", "same"]


def test_a_trailing_comment_on_a_call_the_formatter_wraps_is_not_compared():
    assert _child([[WRAPPED, BROKEN], [BROKEN, WRAPPED]]) == ["skip", "skip"]


def test_nesting_the_parser_refuses_is_not_compared_on_both_sides_and_a_real_edit_on_one():
    deep = "x = " + "(" * 100000 + "\n"
    assert _child([[deep, deep + "\n"], ["x = 1\n", deep], [deep, "x = 1\n"]]) == ["skip", "differ", "differ"]


def test_nesting_that_overflows_the_recursion_limit_on_either_side_is_not_compared():
    deep = "x = " + "-" * 200000 + "1\n"
    assert _child([["x = 1\n", deep], [deep, "x = 1\n"], [deep, deep + "\n"]]) == ["skip", "skip", "skip"]
