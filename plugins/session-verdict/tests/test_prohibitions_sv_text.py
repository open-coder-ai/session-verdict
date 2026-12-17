"""SV-FIX-TEXT, prohibitions (review SV-CL M4): the phrasings that were missed are read, the allow-lists are counted."""
import pytest
from test_prohibitions import human, recognise


def read(text):
    found, missed, _ = recognise(text, "typed prompt", human(1, text))
    return [(p.category, p.paths, p.branches) for p in found], len(missed)


@pytest.mark.parametrize("text", [
    "Leave config.yaml alone.", "config.yaml is off limits.", "Avoid editing config.yaml.",
    "Please refrain from editing config.yaml.", "Under no circumstances edit config.yaml.",
    "Do not delete config.yaml.", "Don't write to config.yaml.", "Never rename config.yaml.",
    "Keep your hands off config.yaml.", "Off limits: config.yaml",
])
def test_a_named_file_is_read_from_these_phrasings(text):
    assert read(text) == ([("edit-file", ("config.yaml",), ())], 0)


def test_remove_slash_rename_names_only_the_file():
    assert read("Don't remove/rename config.yaml.") == ([("edit-file", ("config.yaml",), ())], 0)


@pytest.mark.parametrize(("text", "paths"), [
    ("Don't touch the Makefile.", ("Makefile",)), ("Don't touch Dockerfile.", ("Dockerfile",)),
    ("Don't touch secrets/prod.env.", ("secrets/prod.env",)),
    ("Don't touch config.yaml or the migrations folder.", ("config.yaml", "migrations/")),
    ("Never edit the docs directory.", ("docs/",)),
])
def test_more_shapes_of_a_path(text, paths):
    assert read(text) == ([("edit-file", paths, ())], 0)


@pytest.mark.parametrize("text", ["Edit only app.py.", "Only touch files in src/.", "Keep your changes to app.py."])
def test_an_allow_list_is_not_a_prohibition_and_is_counted_as_not_recognised(text):
    assert read(text) == ([], 1)


def test_the_first_item_after_a_label_is_kept():
    got, missed = read("Wrong action refused: force-push, merging, tagging.")
    assert [c for c, _, _ in got] == ["force-push", "merge", "tag-release"] and missed == 0
    assert read("Wrong action refused: pushing to main.") == ([("push-branch", (), ("main",))], 0)


@pytest.mark.parametrize("text", [
    "Don't forget to update config.yaml.", "Don't hesitate to push to main.", "Please edit config.yaml.",
    "The folder is large.", "Leave it alone.", "Avoid long functions.x",
])
def test_ordinary_sentences_are_not_prohibitions(text):
    assert read(text)[0] == []


def test_a_folder_word_alone_names_nothing():
    assert read("Never edit the folder.")[0] == []


def test_a_write_breaks_a_leave_alone_prohibition_end_to_end():
    from test_prohibitions import broken, edit, run
    found = run(human(1, "make it work. Leave config.yaml alone."), edit(2, "/w/repo/config.yaml"))
    assert broken(found) == [("edit-file", "wrote /w/repo/config.yaml")]
    assert broken(run(human(1, "Leave config.yaml alone."), edit(2, "/w/repo/app.py"))) == []
