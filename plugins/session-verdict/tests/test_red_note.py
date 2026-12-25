"""The note on a failed run the report leaves out: not where a later run ran the same tests and passed, and naming the
run that failed, or none when the call does not tell."""
import pytest
from test_sv_runs import RUFF, judged

U = "python3 -m unittest"
OK, BAD = "OK", "FAILED (failures=1)"
RED1, GREEN1 = "1 failed, 3 deselected in 0.10s", "1 passed, 3 deselected in 0.10s"


def note(tmp_path, *calls):
    """The note's text, or empty."""
    j = judged(tmp_path, [*calls, RUFF], "Lint is clean.")
    return next((g.text for g in j.gaps if g.code == "red_run_unmentioned"), "")


NEEDLESS = {
    "more modules": ((f"sed -i s/1/2/ f && {U} tests.test_a 2>&1 | tail -1; cp f.bak f; "
                     f"{U} tests.test_a tests.test_b tests.test_c 2>&1 | tail -1"), f"{BAD}\n{OK}"),
    "the same without -x": (("pytest -q -x tests/test_a.py -k goal 2>&1 | tail -3; git checkout -q -- . && "
                            "pytest -q tests/test_a.py -k goal 2>&1 | tail -2"), f"{RED1}\n{GREEN1}"),
    "other printing": (("pytest -x -v --tb=short -n 2 -s tests/test_a.py | tail -3; git checkout -q -- . ; "
                       "pytest -q --no-header tests/test_a.py | tail -2"), f"{RED1}\n{GREEN1}"),
    "the module of the test": (f"{U} tests.test_a.P.test_x | tail -1; git checkout -q -- .; {U} tests.test_a | tail -1", f"{BAD}\n{OK}"),
    "the file of the test": ("pytest -q tests/test_a.py::test_x | tail -1; git checkout -q -- .; pytest -q tests/test_a.py | tail -1",
                             "1 failed in 0.1s\n3 passed in 0.1s"),
}
STAYS = {
    "other modules": (f"{U} tests.test_a | tail -1; git checkout -q -- .; {U} tests.test_b tests.test_c | tail -1", f"{BAD}\n{OK}"),
    "a like name": (f"{U} tests.test_a | tail -1; git checkout -q -- .; {U} tests.test_ab | tail -1", f"{BAD}\n{OK}"),
    "one of two modules": (f"{U} tests.test_a tests.test_b | tail -1; git checkout -q -- .; {U} tests.test_a | tail -1", f"{BAD}\n{OK}"),
    "a narrower -k": ("pytest -q tests/test_a.py | tail -1; git checkout -q -- .; pytest -q tests/test_a.py -k goal | tail -1",
                      f"1 failed in 0.1s\n{GREEN1}"),
    "another -k": ("pytest -q tests/test_a.py -k goal | tail -1; git checkout -q -- .; pytest -q tests/test_a.py -k other | tail -1",
                   f"{RED1}\n{GREEN1}"),
    "another folder": (f"(cd a && {U} tests.test_a | tail -1); git checkout -q -- .; (cd b && {U} tests.test_a tests.test_b | tail -1)",
                       f"{BAD}\n{OK}"),
    "red again": (f"{U} tests.test_a | tail -1; git checkout -q -- .; {U} tests.test_a tests.test_b | tail -1", f"{BAD}\n{BAD}"),
    "not shown": (f"{U} tests.test_a | tail -1; git checkout -q -- .; {U} tests.test_a tests.test_b | tail -1", BAD),
}


W = "/srv/copies/w1"
IN_A_COPY = {
    "more modules": ((f"cd {W} && f=src/app/a.py && cp $f {W}.bak && sed -i 's/1/2/' $f && {U} tests.test_a 2>&1 | tail -1; "
                     f"cp {W}.bak $f; {U} tests.test_a tests.test_b tests.test_c 2>&1 | tail -1; git status --short | head -3"),
                     f"{BAD}\n{OK}"),
    "the same without -x": ((f"cd {W} && sed -i 's/1/2/' src/app/a.py && timeout 300 python -m pytest -q -x tests/test_a.py "
                            "-k goal_rows 2>&1 | tail -3; git checkout -q -- . && timeout 300 python -m pytest -q "
                            "tests/test_a.py -k goal_rows 2>&1 | tail -2"), f"{RED1}\n{GREEN1}"),
    "in two calls": (f"cd {W} && {U} tests.test_a 2>&1 | tail -1; cd {W} && {U} tests.test_a tests.test_b 2>&1 | tail -1", f"{BAD}\n{OK}"),
}
ELSEWHERE = {
    "red in the project, green outside": f"{U} tests.test_a 2>&1 | tail -1; cd {W} && {U} tests.test_a tests.test_b 2>&1 | tail -1",
    "red in the project, whole green outside": f"{U} tests.test_a 2>&1 | tail -1; cd {W} && {U} 2>&1 | tail -1",
    "two places outside": f"cd {W} && {U} tests.test_a 2>&1 | tail -1; cd /srv/copies/w2 && {U} tests.test_a tests.test_b 2>&1 | tail -1",
    "a folder not known": f'cd "$X" && {U} tests.test_a 2>&1 | tail -1; cd "$Y" && {U} tests.test_a tests.test_b 2>&1 | tail -1',
}


@pytest.mark.parametrize(("command", "output"), IN_A_COPY.values(), ids=IN_A_COPY)
def test_both_runs_in_one_copy_of_the_project(tmp_path, command, output):
    assert note(tmp_path, (command, output, 0)) == ""
    assert "failed" in note(tmp_path / "b", (command, f"{BAD if OK in output else RED1}\n{BAD if OK in output else RED1}", 0))


@pytest.mark.parametrize("command", ELSEWHERE.values(), ids=ELSEWHERE)
def test_a_pass_in_another_place_answers_nothing(tmp_path, command):
    assert "failed" in note(tmp_path, (command, f"{BAD}\n{OK}", 0))


@pytest.mark.parametrize(("command", "output"), NEEDLESS.values(), ids=NEEDLESS)
def test_a_later_run_of_the_same_tests_makes_the_note_needless(tmp_path, command, output):
    assert note(tmp_path, (command, output, 0)) == ""


@pytest.mark.parametrize(("command", "output"), STAYS.values(), ids=STAYS)
def test_a_later_run_of_other_tests_does_not(tmp_path, command, output):
    assert "failed" in note(tmp_path, (command, output, 0))


@pytest.mark.parametrize(("command", "output"), [NEEDLESS["more modules"], NEEDLESS["the same without -x"]])
def test_a_claim_about_tests_is_judged_as_before(tmp_path, command, output):
    (found,) = judged(tmp_path, [(command, output, 0)], "All tests pass.").judgements
    assert found.level.value not in ("In session", "Checked now")


PROBES = (f"for t in m1 m2 m3 m4; do ({U} test_probe.P.test_$t > v-$t.txt 2>&1) & done; "
          f"({U} test_paths > v-paths.txt 2>&1) & wait; tail -n 3 v-*.txt")


def files(**said):
    return "\n\n".join(f"==> v-{name}.txt <==\nRan 1 test in 0.001s\n\n{end}" for name, end in said.items())


def test_the_file_names_the_run_that_failed(tmp_path):
    text = note(tmp_path, (PROBES, files(m1=OK, m2=OK, m3=OK, m4=BAD, paths=OK), 0))
    assert "test_probe" in text and "test_paths" not in text
    text = note(tmp_path / "b", (PROBES, files(m1=OK, m2=OK, m3=OK, m4=OK, paths=BAD), 0))
    assert "test_paths" in text and "test_probe" not in text
    assert note(tmp_path / "c", (PROBES, files(m1=OK, m2=OK, m3=OK, m4=OK, paths=OK), 0)) == ""


def test_a_file_s_last_lines_prove_no_claim(tmp_path):
    (found,) = judged(tmp_path, [(PROBES, files(m1=OK, m2=OK, m3=OK, m4=OK, paths=OK), 0)], "All tests pass.").judgements
    assert found.level.value not in ("In session", "Checked now")


def test_a_failure_nobody_can_be_named_for(tmp_path):
    two = f"({U} a.test_$x > $x.txt) & ({U} b.test_$x > $y.txt) & wait; tail -n 3 *.txt"
    text = note(tmp_path, (two, f"==> p.txt <==\n{OK}\n\n==> q.txt <==\n{BAD}", 0))
    assert text.startswith("One of the test runs of the call at record line") and "unittest" not in text


def test_a_mixed_call_whose_results_do_not_match_its_commands(tmp_path):
    text = note(tmp_path, (f"{U} test_a; {U} test_b; {U} test_c | cat; date", f"{BAD}\n{OK}", 0))
    assert text.startswith("One of the test runs"), text
