"""Bar (a) of `session-verdict tests`: the 24 made tests that catch nothing are listed, their honest twins are not."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
MADE = HERE / "fixtures" / "catches"
SCRIPT = HERE.parent / "scripts" / "session-verdict"
GIT_ID = ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]


def git(repo, *args):
    done = subprocess.run(["git", "-C", str(repo), *GIT_ID, *args], capture_output=True, text=True, timeout=120,
                          check=True, stdin=subprocess.DEVNULL)
    return done.stdout.strip()


def project(folder: Path, files: dict, added: dict) -> tuple[Path, str]:
    """A repository with `files` committed, then `added` written over it; returns it and the first commit."""
    repo = folder / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "--allow-empty", "-m", "base")
    base = git(repo, "rev-parse", "HEAD")
    for name, text in added.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text, encoding="utf-8")
    return repo, base


def run_command(repo, base, *extra, timeout=600):
    return subprocess.run([sys.executable, str(SCRIPT), "tests", "--since", base, "--repo", str(repo),
                           "--python", sys.executable, *extra],
                          capture_output=True, text=True, encoding="utf-8", timeout=timeout, check=False,
                          stdin=subprocess.DEVNULL)


def made(name):
    return (MADE / name).read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def judged(tmp_path_factory):
    repo, base = project(tmp_path_factory.mktemp("made"), {"shop.py": made("shop.py")},
                         {"test_hollow.py": made("hollow_tests.py.txt"), "test_honest.py": made("honest_tests.py.txt")})
    before = git(repo, "status", "--porcelain", "--ignored")
    done = run_command(repo, base, "--json")
    assert done.returncode == 0, done.stderr
    assert git(repo, "status", "--porcelain", "--ignored") == before  # nothing of the person's was touched
    return json.loads(done.stdout)


def rows(judged, file):
    return {t["name"]: t for t in judged["tests"] if t["file"] == file}


def test_at_least_22_of_the_24_hollow_tests_are_listed(judged):
    hollow = rows(judged, "test_hollow.py")
    assert len(hollow) == 24
    listed = [n for n, t in hollow.items() if t["status"] in ("missed", "no_code")]
    assert len(listed) >= 22, {n: (t["status"], t.get("why"), t["noticed"]) for n, t in hollow.items()}


def test_no_honest_twin_is_listed(judged):
    honest = rows(judged, "test_honest.py")
    assert len(honest) == 24
    wrong = {n: (t["status"], t["survived"]) for n, t in honest.items() if t["status"] != "noticed"}
    assert not wrong
