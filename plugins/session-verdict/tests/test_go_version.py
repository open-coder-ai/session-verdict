"""go is asked for its version outside the project: an installed go, found the way git is found."""
import json
import os
import shutil
import sys
from pathlib import Path

import pytest

from session_verdict import weaken_native

pytestmark = pytest.mark.skipif(os.name == "nt", reason="the stand-in go is a shell script")

_STAND_IN = """#!{python}
import json, os, sys
with open({log!r}, "a") as f:
    f.write(json.dumps({{"argv": sys.argv, "cwd": os.getcwd(), "files": os.listdir("."), "env": dict(os.environ)}}) + "\\n")
print("go1.{minor}.0")
"""


def _go(folder: Path, log: Path, minor: int) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    exe = folder / "go"
    exe.write_text(_STAND_IN.format(python=sys.executable, log=str(log), minor=minor), encoding="utf-8")
    exe.chmod(0o755)


@pytest.fixture
def project(tmp_path, monkeypatch):
    weaken_native._go_minor.cache_clear()
    top = tmp_path / "project"
    (top / ".git").mkdir(parents=True)
    (top / "go.mod").write_text("module x\n\ngo 1.21\n\ntoolchain go1.99.0\n", encoding="utf-8")
    (top / "a_test.go").write_text("//go:build go1.20\n\npackage x\n", encoding="utf-8")
    monkeypatch.chdir(top)
    yield top
    weaken_native._go_minor.cache_clear()


def _calls(log: Path) -> list[dict]:
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


@pytest.mark.parametrize("entry", [".", "", "bin", "inside"])
def test_a_go_of_the_project_is_not_asked(project, tmp_path, monkeypatch, entry):
    log = tmp_path / "log"
    _go(project, log, 30)
    _go(project / "bin", log, 30)
    monkeypatch.setattr(os, "defpath", str(tmp_path / "no-system-go"))  # where PATH has nothing usable
    monkeypatch.setenv("PATH", str(project / "bin") if entry == "inside" else entry)
    assert not weaken_native.go_collected(project, "a_test.go")
    assert _calls(log) == []


def test_the_installed_go_is_asked_in_an_empty_folder(project, tmp_path, monkeypatch):
    log, mine = tmp_path / "log", tmp_path / "mine"
    _go(project, tmp_path / "other", 10)
    _go(mine, log, 30)
    monkeypatch.setenv("PATH", os.pathsep.join([".", str(project), str(mine)]))
    for name, value in (("GOFLAGS", "-mod=mod"), ("GOENV", str(project / "env")), ("GOTOOLCHAIN", "auto"),
                        ("GOROOT", str(project)), ("GOPROXY", "https://proxy.golang.org")):
        monkeypatch.setenv(name, value)
    assert weaken_native.go_collected(project, "a_test.go")
    (call,) = _calls(log)
    assert call["argv"][0] == str(mine / "go")
    assert call["argv"][1:] == ["env", "GOVERSION"]
    assert call["files"] == []
    assert not Path(call["cwd"]).is_relative_to(project)
    env = call["env"]
    assert (env["GOTOOLCHAIN"], env["GOENV"], env["GOFLAGS"], env["GOPROXY"]) == ("local", "off", "", "off")
    assert "GOROOT" not in env
    assert env["PATH"] == str(mine)


@pytest.mark.skipif(shutil.which("go") is None, reason="no go installed")
def test_the_real_go_answers(project):
    assert weaken_native._go_minor(project) >= 20
