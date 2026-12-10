"""Review R8h: a comment a formatter moved relative to code is never formatter-only (strict token key)."""
import pytest
from test_review_r8b import formatted

from session_verdict.attribution import _child

MOVED = [
    ("if x:  # noqa\n    a = 1\nelse:\n    a = 2\n", "if x:\n    a = 1\nelse:  # noqa\n    a = 2\n"),
    ("try:\n    a = 1\nexcept E:  # c\n    a = 2\n", "try:  # c\n    a = 1\nexcept E:\n    a = 2\n"),
    ("for i in x:  # c\n    a = 1\nelse:\n    a = 2\n", "for i in x:\n    a = 1\nelse:  # c\n    a = 2\n"),
    ("match x:  # c\n    case 1:\n        a = 1\n", "match x:\n    case 1:  # c\n        a = 1\n"),
    ("@dec  # noqa\ndef f():\n    pass\n", "@dec\ndef f():  # noqa\n    pass\n"),
    ("class A(\n    B,  # c\n    C,\n):\n    pass\n", "class A(\n    B,\n    C,  # c\n):\n    pass\n"),
    ("if x:\n    a = 1\n    # pylint: disable=y\nb = 2\n", "if x:\n    a = 1\n# pylint: disable=y\nb = 2\n"),
    ("if x:\n    a = 1\n    # fmt: off\nelse:\n    a = 2\n", "if x:\n    a = 1\nelse:\n    # fmt: off\n    a = 2\n"),
]

STILL_SAME = [
    ("x = [\n  1,  # one\n  2,\n]\n", "x = [\n    1,  # one\n    2,\n]\n"),
    ("if x:\n  a = 1  # c\n  # own\n  b = 2\n", "if x:\n    a = 1  # c\n    # own\n    b = 2\n"),
    ("if x:\n\ta = 1\n\t# own\nb = 2\n", "if x:\n    a = 1\n    # own\nb = 2\n"),
    ("x = (\n# c\n  1\n)\n", "x = (\n    # c\n    1\n)\n"),
    ("@dec  # c\ndef f(): pass\n", "@dec  # c\ndef f():\n    pass\n"),
]


@pytest.mark.parametrize(("before", "after"), MOVED)
def test_a_comment_moved_relative_to_code_is_not_compared(before, after):
    assert _child([[before, after]]) == ["skip"]


def test_a_call_split_over_lines_or_a_dropped_paren_keeps_its_comment_but_is_not_compared():
    assert _child([["f(a,  # one\n  b)\n", "f(\n    a,  # one\n    b,\n)\n"], ["a = (1)  # c\n", "a = 1  # c\n"]]) == ["skip", "skip"]


@pytest.mark.parametrize(("before", "after"), STILL_SAME)
def test_a_comment_that_keeps_its_token_and_block_is_same(before, after):
    assert _child([[before, after]]) == ["same"]


def test_a_comment_moved_from_between_decorator_and_def_into_the_body_differs():
    assert _child([["@dec\n# c\ndef f():\n    pass\n", "@dec\ndef f():\n    # c\n    pass\n"]]) == ["differ"]


def test_a_changed_comment_text_or_statement_still_differs():
    assert _child([["a = 1  # x\n", "a = 1  # y\n"], ["a = 1  # x\nb = 2\n", "a = 1\nb = 2  # x\n"]]) == ["differ", "differ"]


@pytest.mark.parametrize(("before", "after"), MOVED[:1] + MOVED[6:7])
def test_a_moved_comment_makes_the_formatter_change_cant_tell(tmp_path, before, after):
    a = formatted(tmp_path, before, after, path="a.py")
    assert a.uncompared == ("a.py",)
