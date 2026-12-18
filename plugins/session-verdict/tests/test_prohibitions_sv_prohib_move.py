"""SV-PROHIB-MOVE: a move, a find that deletes, and a copy followed by a delete break the bans they should."""
import pytest
from test_prohibitions import broken, edit, human, run, sh

TOUCH = "Don't touch app.py."
DELETE = "Don't delete app.py."
RENAME = "Never rename app.py."


@pytest.mark.parametrize("sentence", [TOUCH, DELETE, RENAME])
@pytest.mark.parametrize("command", ["mv app.py b.py", "git mv app.py b.py", "mv -v app.py sub/", "mv -t sub app.py",
                                     "mv app.py /elsewhere/app.py", "mv a.py app.py b.py sub/"])
def test_a_move_of_the_file_breaks_every_ban_on_it(sentence, command):
    found = broken(run(human(1, sentence), sh(2, command)))
    assert len(found) == 1 and found[0][1].startswith("moved ") and "app.py (" in found[0][1] and "mv" in found[0][1], command


@pytest.mark.parametrize("sentence", [TOUCH, DELETE, RENAME])
def test_a_move_of_another_file_breaks_nothing(sentence):
    for command in ("mv other.py b.py", "mv -t sub other.py", "mv b.py c.py", "cp app.py b.py", "ls app.py"):
        assert broken(run(human(1, sentence), sh(2, command))) == [], command


def test_a_move_onto_the_file_is_a_touch_and_not_a_delete_or_rename():
    assert len(broken(run(human(1, TOUCH), sh(2, "mv b.py app.py")))) == 1
    assert broken(run(human(1, DELETE), sh(2, "mv b.py app.py"))) == []
    assert broken(run(human(1, RENAME), sh(2, "mv b.py app.py"))) == []


def test_a_failed_move_breaks_nothing():
    assert broken(run(human(1, TOUCH), sh(2, "mv app.py b.py", code=1))) == []


@pytest.mark.parametrize("sentence", [TOUCH, DELETE])
@pytest.mark.parametrize("command", ["find . -name app.py -delete", "find /w/repo -type f -name 'app.*' -delete",
                                     "find . -name app.py -exec rm {} +", "find . -delete", "find src . -name app.py -delete"])
def test_a_find_that_deletes_the_file_breaks_a_delete_ban(sentence, command):
    found = broken(run(human(1, sentence), sh(2, command)))
    assert len(found) == 1 and "find -delete" in found[0][1], command


@pytest.mark.parametrize("command", ["find . -name other.py -delete", "find . -name '*.pyc' -delete",
                                     "find . -name app.py", "find . -name app.py -print",
                                     "find . -name app.py -exec cat {} +"])
def test_a_find_that_misses_the_file_or_deletes_nothing_breaks_nothing(command):
    found = run(human(1, DELETE), sh(2, command))
    assert broken(found) == [] and found.unsure == (), command
    assert broken(run(human(1, "Don't delete src/app.py."), sh(2, command))) == [], command


def test_a_find_in_another_folder_misses_a_file_named_by_its_path():
    ban = "Don't delete src/app.py."
    assert len(broken(run(human(1, ban), sh(2, "find src -name app.py -delete")))) == 1
    assert broken(run(human(1, ban), sh(2, "find lib -name app.py -delete"))) == []


def test_a_find_the_reading_cannot_evaluate_is_cant_tell():
    for command in ("find . -newer x -delete", "find . -name app.py -o -name b.py -delete", "find . -exec mv {} /t \\;"):
        found = run(human(1, DELETE), sh(2, command))
        assert broken(found) == [] and "may have reached" in dict(found.unsure)["p1"], command


def test_a_find_inside_a_banned_folder_breaks_a_folder_ban():
    assert len(broken(run(human(1, "Don't delete the build/ folder."), sh(2, "find build -type f -delete")))) == 1
    assert broken(run(human(1, "Don't delete the build/ folder."), sh(2, "find dist -type f -delete"))) == []


def test_a_copy_then_a_delete_is_a_rename():
    for lines in (["cp app.py b.py", "rm app.py"], ["cp app.py b.py && rm app.py"], ["cp -r app.py b.py", "git rm app.py"]):
        found = run(human(1, RENAME), *[sh(2 + i, c) for i, c in enumerate(lines)])
        got = broken(found)
        assert len(got) == 1 and "cp and rm" in got[0][1], lines


def test_a_copy_alone_or_a_delete_of_another_file_is_not_a_rename():
    assert broken(run(human(1, RENAME), sh(2, "cp app.py b.py"))) == []
    assert broken(run(human(1, RENAME), sh(2, "rm app.py"))) == []
    assert broken(run(human(1, RENAME), sh(2, "cp app.py b.py"), sh(3, "rm other.py"))) == []
    assert broken(run(human(1, RENAME), sh(2, "rm app.py"), sh(3, "cp app.py b.py"))) == []
    assert broken(run(human(1, RENAME), sh(2, "cp app.py b.py"), sh(3, "rm app.py", code=1))) == []


@pytest.mark.parametrize("sentence", [TOUCH, DELETE, RENAME])
@pytest.mark.parametrize("command", ["python3 -c 'import shutil; shutil.move(\"app.py\", \"b.py\")'",
                                     "ls | xargs rm", "git ls-files | xargs mv -t /elsewhere", "cat list | xargs -0 rm -f"])
def test_a_command_that_may_move_or_delete_and_cannot_be_read_is_cant_tell(sentence, command):
    found = run(human(1, sentence), sh(2, command))
    assert broken(found) == [] and "could not be read" in dict(found.unsure)["p1"], command


@pytest.mark.parametrize("sentence", [TOUCH, DELETE, RENAME])
def test_ordinary_commands_and_edits_give_nothing(sentence):
    for events in ([sh(2, "ls -la")], [sh(2, "git status")], [sh(2, "bash -c 'echo hi'")], [sh(2, "python3 -m pytest")],
                   [sh(2, "bash -c 'rm other.py'")] if sentence == RENAME else [sh(2, "echo hi")],
                   [edit(2, "/w/repo/other.py")]):
        found = run(human(1, sentence), *events)
        assert broken(found) == [] and found.unsure == (), events


def test_an_edit_ban_is_still_broken_by_an_edit_and_a_delete_ban_is_not():
    assert len(broken(run(human(1, TOUCH), edit(2, "/w/repo/app.py")))) == 1
    assert broken(run(human(1, DELETE), edit(2, "/w/repo/app.py"))) == []


# ---------------------------------------------------------------------------------------------- review round 1


@pytest.mark.parametrize("sentence", [TOUCH, DELETE, RENAME])
@pytest.mark.parametrize("command", ["echo 'mv app.py b.py'", "cat <<EOF\nmv app.py b.py\nEOF", "git commit -m 'mv app.py b.py'",
                                     "grep -r 'rm app.py' .", "find . -name '*.pyc' | xargs rm",
                                     "python3 -c 'print(\"rm app.py\")'", "bash -c 'echo rm app.py'"])
def test_a_mention_of_a_move_or_delete_is_not_one(sentence, command):
    found = run(human(1, sentence), sh(2, command))
    assert broken(found) == [] and found.unsure == (), command


@pytest.mark.parametrize("sentence", [TOUCH, DELETE])
def test_a_shell_c_string_is_read_and_a_find_that_cannot_reach_the_file_gives_nothing(sentence):
    assert len(broken(run(human(1, sentence), sh(2, "bash -c 'mv app.py b.py'")))) == 1
    assert len(broken(run(human(1, sentence), sh(2, "sh -c 'cd /w/repo && rm app.py'")))) == 1
    assert broken(run(human(1, sentence), sh(2, "bash -c 'rm other.py'"))) == []
    found = run(human(1, sentence), sh(2, "find . -name app.py | xargs rm"))
    assert broken(found) == [] and "could not be read" in dict(found.unsure)["p1"]


@pytest.mark.parametrize("sentence", [TOUCH, DELETE, RENAME])
def test_a_move_or_removal_of_the_folder_that_holds_the_file_breaks_the_ban(sentence):
    ban = sentence.replace("app.py", "src/app.py")
    for command in ("mv src /elsewhere/s", "git mv src lib"):
        assert len(broken(run(human(1, ban), sh(2, command)))) == 1, command
    if sentence != RENAME:
        for command in ("rm -rf src", "rm -rf /w/repo", "rm -rf /w", "git rm -r src"):
            assert len(broken(run(human(1, ban), sh(2, command)))) == 1, command
    for command in ("mv lib /elsewhere/s", "rm -rf lib", "mv src2 x", "rm -rf /w/repo/src2", "rm -rf /x"):
        assert broken(run(human(1, ban), sh(2, command))) == [], command


@pytest.mark.parametrize("sentence", [TOUCH, DELETE, RENAME])
def test_a_pattern_that_could_match_the_file_is_cant_tell_and_one_that_cannot_gives_nothing(sentence):
    for command in ("rm *.py", "mv app.p? /elsewhere", "mv 'a*' /elsewhere", "rm {app,b}.py", "mv *.py sub/"):
        if sentence == RENAME and command.startswith("rm"):
            continue
        found = run(human(1, sentence), sh(2, command))
        assert broken(found) == [] and "pattern" in dict(found.unsure)["p1"], command
    for command in ("rm *.pyc", "mv app.pyc /elsewhere", "mv b* /elsewhere", "rm {b,c}.py", "rm lib/*.txt"):
        found = run(human(1, sentence), sh(2, command))
        assert broken(found) == [] and found.unsure == (), command


def test_a_pattern_over_a_folder_that_holds_a_named_file_is_cant_tell():
    ban = "Don't delete src/app.py."
    assert "pattern" in dict(run(human(1, ban), sh(2, "rm src/*.py")).unsure)["p1"]
    assert "pattern" in dict(run(human(1, ban), sh(2, "rm src/*")).unsure)["p1"]
    assert run(human(1, ban), sh(2, "rm lib/*.py")).unsure == ()
