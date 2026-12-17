"""SV-PROHIB-MOVE: a move, a find that deletes, and a copy followed by a delete break the bans they should."""
import os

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
    assert len(found) == 1 and found[0][1].startswith(f"moved {os.path.normpath('/w/repo/app.py')} (") and "mv" in found[0][1], command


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
@pytest.mark.parametrize("command", ["bash -c 'mv app.py b.py'", "bash -c 'find . -delete'",
                                     "ls | xargs rm"])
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
