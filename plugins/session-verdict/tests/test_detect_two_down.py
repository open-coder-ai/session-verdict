"""A package two folders down is found; more packages than can all run, or an unlisted folder, find nothing."""
import pytest
from gitfix import make_repo

from session_verdict.detect import WorkTree, detect

PACKAGE = {"pytest.ini": "[pytest]\n", "tests/test_app.py": "def test_a():\n    pass\n"}


def found(tmp_path, *folders):
    files = {f"{folder}/{name}": text for folder in folders for name, text in PACKAGE.items()}
    make_repo(tmp_path / "r", files, when="2026-12-01T09:00:00Z")
    return [step.name for step in detect(WorkTree(tmp_path / "r"))]


def test_a_package_two_folders_down_is_found(tmp_path):
    assert found(tmp_path, "packages/a", "apps/web") == ["pytest (apps/web)", "pytest (packages/a)"]


@pytest.mark.parametrize("folders", [[f"packages/p{i}" for i in range(6)], ["examples/a"], ["packages/group/a"]],
                         ids=["more than can all run", "a folder that holds no packages", "three folders down"])
def test_nothing_is_found(tmp_path, folders):
    assert found(tmp_path, *folders) == []
