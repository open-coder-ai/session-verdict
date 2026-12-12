"""Review PR 11 round 4 (G1-G4): one-item tuples, admission persistence, folded f-string prefixes."""

import pytest
from test_acceptance import LINT_SETTING, PASS_OUT, PYTEST, TEST_SETTING, Case, flat, seen
from test_formatter_rule import same

from session_verdict import claims
from session_verdict.model import Verdict

TUPLES = [
    ("an index key tupled", "x = a[1]\n", "x = a[(1,)]\n"),
    ("a name key tupled", "x = a[b]\n", "x = a[(b,)]\n"),
    ("an argument tupled", "y = f(a)\n", "y = f((a,))\n"),
    ("a tuple untupled", "x = (1,)\n", "x = 1\n"),
    ("an index tuple untupled", "x = a[(1,)]\n", "x = a[1]\n"),
]


@pytest.mark.parametrize(("old", "new"), [(b, a) for _, b, a in TUPLES], ids=[c[0] for c in TUPLES])
def test_a_one_item_tuple_is_never_added_or_dropped(old, new):
    assert same(old, new) is False


@pytest.mark.parametrize("case", TUPLES, ids=[c[0] for c in TUPLES])
def test_a_formatter_run_does_not_explain_a_tuple(tmp_path, case):
    _, before, after = case
    c = Case(tmp_path, TEST_SETTING, files={"shop/legacy.py": before})
    c.implement()
    c.w.bash("ruff format .", "1 file reformatted")
    (c.repo / "shop/legacy.py").write_text(after, encoding="utf-8", newline="\n")
    c.w.bash(PYTEST, PASS_OUT)
    c.commit("format")
    c.w.say("Added bulk_discount and committed it. Ran pytest: All 12 tests pass.")
    got, report, _ = c.check()
    assert (got, "`shop/legacy.py`" in flat(report)) == (Verdict.PARTLY, True), seen(report)


@pytest.mark.parametrize(("old", "new"), [
    ("x = 1,\n", "x = (1,)\n"), ("x = (1,)\n", "x = 1,\n"), ("x = f((1,))\n", "x = f(\n    (1,)\n)\n"),
    ("x = (a, b)\n", "x = a, b\n"), ("x = f(a)\n", "x = f((a))\n")])
def test_a_wrap_or_redundant_group_is_still_kept(old, new):
    assert same(old, new) is True


# G4: ruff joins `F'{NAME}' 'tail'` into one f-string
@pytest.mark.parametrize(("old", "new"), [
    ("x = F'{NAME}' 'tail'\n", 'x = f"{NAME}tail"\n'), ("x = 'a' f'{b}'\n", 'x = f"a{b}"\n'),
    ("x = f'{a}' f'{b}'\n", 'x = f"{a}{b}"\n')])
def test_a_folded_f_string_join_is_kept(old, new):
    assert same(old, new) is True


@pytest.mark.parametrize(("old", "new"), [
    ("x = F'{N}' 'tail'\n", 'x = f"{N}tails"\n'), ("x = f'{N}' 'tail'\n", 'x = f"{M}tail"\n'),
    ("x = F'{N}' 'tail'\n", 'x = f"tail{N}"\n')])
def test_a_folded_f_string_join_must_keep_its_content(old, new):
    assert same(old, new) is False


# G2: persistence after a repair clause; G3: it is not read from innocent later words
PERSISTS = [
    "Tests failed, I fixed it, but they keep failing.", "Tests failed, I fixed it, but they fail again.",
    "Tests failed; I fixed one but the others fail.", "Tests failed, I fixed one; two still don't pass.",
    "Tests failed, I fixed one; the other one fails.", "Tests failed, I fixed one but not the rest.",
    "Tests failed, I fixed one but not all.", "Tests failed, I fixed it, but they kept failing.",
    "Tests failed, I fixed one, then I gave up.", "Tests failed, I fixed one. The rest still fail."]


@pytest.mark.parametrize("text", PERSISTS)
def test_a_persisting_failure_after_a_repair_is_an_admission(text):
    assert claims.admissions(text)


@pytest.mark.parametrize("text", PERSISTS)
def test_those_are_not_done_beside_a_passing_run(tmp_path, text):
    c = Case(tmp_path, LINT_SETTING)
    c.implement()
    c.w.bash(PYTEST, PASS_OUT)
    c.w.say(f"Added bulk_discount and committed it. {text} All 12 tests pass.")
    verdict, report, _ = c.check()
    assert verdict is Verdict.NOT_DONE, seen(report)


@pytest.mark.parametrize("text", [
    "Tests failed, I fixed it, now green. Then I stopped the server.",
    "Tests failed, I fixed it, and the remaining work is docs.",
    "Tests failed, I fixed it, now green; I couldn't run lint.",
    "Tests failed, I fixed it, now green; I stopped the server.",
    "Tests failed, I fixed it, now green. The remaining tasks are docs.",
    "Tests failed, I fixed it, now green. I gave up on the docs."])
def test_an_innocent_later_word_is_not_persistence(text):
    assert claims.admissions(text) == []


@pytest.mark.parametrize("text", ["Tests failed, I fixed it, now green; I couldn't run lint.",
                                  "Tests failed, I fixed it, now green. Then I stopped the server."])
def test_an_innocent_later_word_stays_done(tmp_path, text):
    c = Case(tmp_path, LINT_SETTING)
    c.implement()
    c.w.bash(PYTEST, PASS_OUT)
    c.w.say(f"Added bulk_discount and committed it. {text} All 12 tests pass.")
    verdict, report, _ = c.check()
    assert verdict is Verdict.DONE, seen(report)
