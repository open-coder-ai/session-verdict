"""Review R8i: a trailing comment also keeps the code tokens on its physical line."""
import subprocess
import sys

import pytest

from session_verdict.attribution import _child

MOVED = [
    ("foo(\n a\n)  # noqa\n", "foo(\n a  # noqa\n)\n"),
    ("foo(\n a,\n b,\n)  # noqa\n", "foo(\n a,\n b,  # noqa\n)\n"),
    ("foo(a)  # type: ignore\n", "foo(a  # type: ignore\n)\n"),
    ("foo(\n)  # noqa\n", "foo(  # noqa\n)\n"),
    ("f(a,  # type: ignore\n b)\n", "f(a  # type: ignore\n , b)\n"),
]

SNIPPETS = [
"x=1 # one\ny =2#two\n",
"def f(a,b): # doc\n  return a+b # sum\n",
"f(a,  # one\n  b)\n",
"x = [\n  1,  # one\n  2,\n]\n",
"if x:  # c\n  a = 1  # d\n  # own\n  b = 2\n",
"d = {'a':1, # one\n 'b':2}\n",
"foo(\n a\n)  # noqa\n",
"foo(a, b,)  # noqa\n",
"foo(a)  # type: ignore\n",
"import os # noqa\nimport sys  #noqa\n",
"class A:  # c\n  x = 1 # d\n",
"for i in x: # c\n  pass # d\n",
"try:\n  a()\nexcept E: # c\n  pass\n",
"x = (1 +  # c\n 2)\n",
"y = f(1,2)  # c\n",
"z = {  # c\n 'a': 1,\n}\n",
"def g(\n a,  # first\n b  # second\n):\n  pass\n",
"a = [1,2,3] # c\n",
"print('x' , 'y') # c\n",
"with a as b: # c\n  pass\n",
"lambda_ = lambda x: x # c\n",
"if a: # c\n  pass\nelse: # d\n  pass\n",
"x = 1\n# own\ny = 2\n",
"def f():\n  # own\n  return 1\n",
"x = call(a, b,  # c\n  d)\n",
"result = some_function(argument_one, argument_two, argument_three, argument_four)  # trailing comment here\n",
"value = {'key': 'v'}  # c\nother = [ 1 ]  # d\n",
]


@pytest.mark.parametrize(("before", "after"), MOVED)
def test_a_trailing_comment_that_changes_its_line_tokens_is_not_compared(before, after):
    assert _child([[before, after]]) == ["skip"]


def test_the_same_line_tokens_stay_same():
    assert _child([["a = (1)  # c\n", "a = (1)  # c\n"], ["f(a)  # c\n", "f(a)  # c\n"]]) == ["same", "same"]


def _ruff(*args, text=""):
    """Run ruff through this interpreter and return the finished process."""
    return subprocess.run([sys.executable, "-m", "ruff", *args], input=text, capture_output=True, text=True, check=False)


def test_ruff_format_snippet_counts_are_measured():
    if _ruff("--version").returncode:
        pytest.skip("`python -m ruff` is not installed in this interpreter, so the 15/9/3 split cannot be measured")
    counts = {}
    for text in SNIPPETS:
        out = _ruff("format", "-", text=text).stdout
        key = "unchanged" if out == text else _child([[text, out]])[0]
        counts[key] = counts.get(key, 0) + 1
    assert counts == {"same": 15, "skip": 9, "unchanged": 3}, counts  # measured with ruff 0.16.9 and 0.17.6
