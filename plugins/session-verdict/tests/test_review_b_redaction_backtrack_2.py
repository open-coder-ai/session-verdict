"""Review group B, item 6: the backtracking check, slice 2 of 3 (patterns[2::3]); the body is in _redaction_backtrack."""
import pytest
from _redaction_backtrack import PATTERNS, SLICES, check_no_backtracking

assert SLICES == 3


@pytest.mark.parametrize("entry", PATTERNS[2::3], ids=lambda e: e["name"])
def test_no_redaction_pattern_backtracks_on_a_one_megabyte_string(entry):
    check_no_backtracking(entry)
