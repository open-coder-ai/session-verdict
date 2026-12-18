"""The re-run of `go test ./...`: Go needs a build cache, which on Windows it finds through LOCALAPPDATA.

The re-run replaces the environment, so on native Windows a step that was given no LOCALAPPDATA could not build
(first measured by the Windows corpus run: every honest go session read Not done). These tests run the real go
tool; they are skipped where it is not installed.
"""
import shutil
from pathlib import Path

import pytest

from session_verdict import rerun
from session_verdict.rerun import run_step
from session_verdict.setting import Step

needs_go = pytest.mark.skipif(shutil.which("go") is None, reason="needs the go tool")
GO = Step("go", ("go", "test", "./..."), 300)


def module(root: Path, passing: bool) -> Path:
    wd = root / "wd"
    wd.mkdir()
    (wd / "go.mod").write_text("module example.com/m\n\ngo 1.20\n", encoding="utf-8", newline="\n")
    (wd / "m.go").write_text("package m\n\nfunc Add(a, b int) int { return a + b }\n", encoding="utf-8", newline="\n")
    want = "3" if passing else "4"
    (wd / "m_test.go").write_text(
        'package m\n\nimport "testing"\n\nfunc TestAdd(t *testing.T) {\n\tif Add(1, 2) != ' + want
        + ' {\n\t\tt.Fatal("bad")\n\t}\n}\n', encoding="utf-8", newline="\n")
    (root / "run").mkdir()
    return wd


@needs_go
def test_an_honest_go_test_passes_in_the_rerun_environment(tmp_path):
    raw = run_step(GO, module(tmp_path, True), tmp_path / "run")
    assert raw.exit_code == 0, raw.output


@needs_go
def test_a_failing_go_test_still_fails_in_the_rerun_environment(tmp_path):
    raw = run_step(GO, module(tmp_path, False), tmp_path / "run")
    assert raw.exit_code == 1 and "FAIL" in raw.output, raw.output



def test_the_windows_env_gives_a_step_a_cache_location_inside_the_run_folder(tmp_path):
    env = rerun.windows_env(tmp_path, {"LOCALAPPDATA": r"D:\real\local", "APPDATA": r"D:\real\roaming"})
    assert env["LOCALAPPDATA"] == str(tmp_path / "local")
    assert env["APPDATA"] == str(tmp_path / "roaming")


def test_the_run_folders_for_the_app_data_variables_exist_on_windows(tmp_path, monkeypatch):
    monkeypatch.setattr(rerun, "_NT", True)
    monkeypatch.setattr(rerun, "absolute_path", lambda *a, **k: str(tmp_path))
    env = rerun._env(tmp_path)
    assert Path(env["LOCALAPPDATA"]).is_dir() and Path(env["APPDATA"]).is_dir()


def test_the_run_folders_for_the_app_data_variables_are_not_made_elsewhere(tmp_path, monkeypatch):
    monkeypatch.setattr(rerun, "_NT", False)
    rerun._env(tmp_path)
    assert not (tmp_path / "local").exists() and not (tmp_path / "roaming").exists()
