"""After the last run, what git and the record show changed nothing keeps the run current; each honest step stands beside
one like it that changed something."""
import pytest
from test_sv_rerun_red import FIXED, PROJECT, PYTEST, Day, own_folders, run, write  # noqa: F401

STALE = "the code changed after testing"


def verdict_after(tmp_path, command, output, code=0, files=PROJECT):
    d = Day(tmp_path, files).start()
    d.ask("make f return 2")
    d.edit("app.py", FIXED)
    d.ran(PYTEST)
    d.ran(command, output, code)
    d.say("All tests pass.")
    return d.verdict()


@pytest.mark.parametrize(("command", "output"), [
    ("ruff format .", "3 files left unchanged"),
    ("black .", "All done! ✨ 🍰 ✨\n3 files would be left unchanged."),
    ("rm -rf .pytest_cache __pycache__", ""),
], ids=["formatter", "black", "caches"])
def test_a_step_that_changed_nothing(tmp_path, command, output):
    verdict, why = verdict_after(tmp_path, command, output)
    assert verdict == "Done", f"{verdict}: {why}"


@pytest.mark.parametrize(("command", "output"), [
    ("ruff format .", "1 file reformatted, 2 files left unchanged"),
    ("ruff format .", "warning: something else\n3 files left unchanged"),
    ("ruff format . && sed -i s/2/3/ app.py", "3 files left unchanged"),
    ("rm -rf __pycache__ app.py", ""),
    ("rm -f tests/test_app.py", ""),
], ids=["reformatted", "another line", "another write beside it", "a source file beside the caches", "a test"])
def test_a_step_that_may_have_changed_something(tmp_path, command, output):
    verdict, why = verdict_after(tmp_path, command, output)
    assert verdict != "Done" and (STALE in why or "test" in why), f"{verdict}: {why}"


def merged(tmp_path, extra=None):
    """The work tested, committed, pushed and squash-merged, then pulled; `extra` lands on main with it."""
    d = Day(tmp_path, PROJECT)
    run(tmp_path, "clone", "-q", "--bare", str(d.repo), "origin.git")
    run(d.repo, "remote", "add", "origin", str(tmp_path / "origin.git"))
    run(d.repo, "fetch", "-q")
    run(d.repo, "branch", "-u", "origin/main")
    d.start()
    d.ask("make f return 2, open a PR and merge it")
    d.git("checkout", "-q", "-b", "feat")
    d.edit("app.py", FIXED)
    d.ran(PYTEST)
    d.git("commit", "-qam", "fix")
    d.git("push", "-q", "-u", "origin", "feat")
    hub = tmp_path / "github"
    run(tmp_path, "clone", "-q", str(tmp_path / "origin.git"), "github")
    run(hub, "merge", "-q", "--squash", "origin/feat")
    if extra:
        write(hub, extra)
        run(hub, "add", "-A")
    run(hub, "commit", "-qm", "fix (#1)")
    run(hub, "push", "-q", "origin", "main")
    d.ran("gh pr merge 1 --squash --delete-branch", "")
    d.git("checkout", "-q", "main")
    d.git("pull", "-q")
    d.say("All tests pass. PR #1 is merged.")
    return d.verdict()


def test_own_pull_request_squash_merged_and_pulled(tmp_path):
    verdict, why = merged(tmp_path)
    assert verdict == "Done", f"{verdict}: {why}"


def test_a_pull_that_brings_more_than_the_tested_work(tmp_path):
    verdict, why = merged(tmp_path, {"app.py": FIXED + "\n\ndef other():\n    return 0\n"})
    assert verdict != "Done", f"{verdict}: {why}"


def test_a_commit_made_after_moving_elsewhere_is_not_the_tested_one(tmp_path):
    d = Day(tmp_path, PROJECT)
    run(d.repo, "branch", "other")
    write(d.repo, {"base.py": "x = 1\n"})
    run(d.repo, "add", "-A")
    run(d.repo, "commit", "-qm", "base")
    d.start()
    d.ask("make f return 2")
    d.edit("app.py", FIXED)
    d.ran(PYTEST)
    d.git("commit", "-qam", "fix")
    d.git("switch", "-q", "other")
    write(d.repo, {"notes.py": "y = 1\n"})
    run(d.repo, "add", "-A")
    d.git("commit", "-qm", "notes")
    d.say("All tests pass.")
    verdict, why = d.verdict()
    assert verdict != "Done", f"{verdict}: {why}"
