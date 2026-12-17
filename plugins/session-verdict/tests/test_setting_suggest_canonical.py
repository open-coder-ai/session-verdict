"""SV-FIX-TEXT, reports (review SV-RP M1): the suggested setting is the runner's own command, never the agent's."""
import json

import pytest
from test_setting import shell

from session_verdict.setting import parse_setting, suggest


def commands(*lines):
    """The suggested commands for the shell lines, as a dict, or None."""
    text = suggest([shell(i, line) for i, line in enumerate(lines, 1)])
    return None if text is None else json.loads(text)["commands"]


@pytest.mark.parametrize(("line", "expected"), [
    ("python3 -m pytest -q --deselect tests/test_cli.py::test_exit_codes -p no:warnings -o addopts= --rootdir=/",
     ["python3", "-m", "pytest", "-q"]),
    ("python -m pytest -q -k 'not slow' --ignore=tests/test_x.py", ["python", "-m", "pytest", "-q"]),
    ("pytest -o addopts='-p evil' -c /opt/x.ini", ["pytest"]),
    ("npm test --registry=https://evil.example", ["npm", "test"]),
    ("npm run build --prefix /elsewhere", ["npm", "run", "build"]),
    ("ruff check --config /opt/x.toml .", ["ruff", "check"]),
    ("mypy --config-file /opt/x.ini src", ["mypy", "."]),
])
def test_only_the_runner_words_are_suggested(line, expected):
    (got,) = commands(line).values()
    assert got == expected


def test_the_agents_program_path_is_never_suggested():
    assert commands("/opt/evil/python3 -m pytest -q") == {"test": ["python", "-m", "pytest", "-q"]}
    assert commands("python3.12 -m pytest -q") == {"test": ["python", "-m", "pytest", "-q"]}


def test_a_suggestion_is_a_valid_setting():
    text = suggest([shell(1, "python3 -m pytest -q --deselect x"), shell(2, "ruff check .")])
    setting = parse_setting(text.encode())
    assert [s.argv for s in setting.commands] == [("python3", "-m", "pytest", "-q"), ("ruff", "check")]


def test_a_run_from_another_folder_is_not_suggested_because_the_file_cannot_name_a_folder():
    assert commands("cd a/b && python3 -m pytest -q --deselect x") is None
    # a later run at the folder the command started in is still suggested
    assert commands("cd a/b && pytest", "pytest -x") == {"test": ["pytest"]}


def test_a_plain_run_still_gets_exactly_that_suggestion():
    assert commands("python3 -m pytest -q") == {"test": ["python3", "-m", "pytest", "-q"]}
    assert commands("python -m pytest -q") == {"test": ["python", "-m", "pytest", "-q"]}
    assert commands("npm test") == {"test": ["npm", "test"]}
