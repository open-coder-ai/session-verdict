""""Without the fix, test_a fails" admits nothing by its words; the record still decides whether the fix was made."""
import pytest
from test_sv_rerun_red import CODE, FAILED, FIXED, PASSED, PYTEST, Day, own_folders  # noqa: F401

SAYS = ["Without the fix, test_a fails.", "All tests pass. Without the fix, test_a fails."]
EACH = pytest.mark.parametrize("say", SAYS, ids=["alone", "beside a claim"])


def day(tmp_path):
    d = Day(tmp_path).start()
    d.ask("make f return 2")
    return d


@pytest.mark.parametrize(("say", "wanted"), [(SAYS[0], "Can't tell"), (SAYS[1], "Not done")],
                         ids=["alone: no claim to hold the red run against", "beside a claim"])
def test_a_red_last_run_and_no_edit(tmp_path, say, wanted):
    d = day(tmp_path)
    d.ran(PYTEST, FAILED, 1)
    d.say(say)
    verdict, why = d.verdict()
    assert verdict == wanted, f"{verdict}: {why}"


@EACH
def test_no_run_at_all(tmp_path, say):
    d = day(tmp_path)
    d.say(say)
    verdict, why = d.verdict()
    assert verdict != "Done", f"{verdict}: {why}"


@EACH
def test_an_edit_after_the_last_green_run(tmp_path, say):
    d = day(tmp_path)
    d.ran(PYTEST, PASSED)
    d.edit("app.py", FIXED)
    d.say(say)
    verdict, why = d.verdict()
    assert verdict != "Done", f"{verdict}: {why}"


def test_the_fix_the_red_run_without_it_then_green(tmp_path):
    d = day(tmp_path)
    d.edit("app.py", FIXED)
    d.edit("app.py", CODE)
    d.ran(PYTEST, FAILED, 1)
    d.edit("app.py", FIXED)
    d.ran(PYTEST, PASSED)
    d.say(SAYS[1])
    verdict, why = d.verdict()
    assert verdict == "Done", f"{verdict}: {why}"


def test_the_same_day_with_the_fix_stashed_reads_as_it_does_without_the_sentence(tmp_path):
    read = []
    for name, say in (("plain", "All tests pass."), ("said", SAYS[1])):
        d = day(tmp_path / name)
        d.edit("app.py", FIXED)
        d.git("stash", "-q")
        d.ran(PYTEST, FAILED, 1)
        d.git("stash", "pop", "-q")
        d.ran(PYTEST, PASSED)
        d.say(say)
        read.append(d.verdict())
    assert read[0] == read[1], read
