"""Helpers shared by the group C review tests."""
import json
import sys
import threading
from pathlib import Path

from builders import SessionWriter
from gitfix import make_repo, sha

from session_verdict.cli import main

SID = "5c1d2e3f-0000-4000-8000-0000000000c1"
WHEN = "2026-12-01T09:00:00Z"
PY = sys.executable
PASS = "3 passed in 0.10s"
SETTING = {"schema": 1, "setup": [[PY, "-c", "pass"]], "commands": {"test": [PY, "-c", f"print({PASS!r})"]}}
PLUGIN = Path(__file__).resolve().parent.parent
ROOT = PLUGIN.parent.parent


def finishes(fn, seconds=10):
    """Call fn on a daemon thread; fail when it has not returned in time, as a read of a FIFO would not."""
    box = []
    thread = threading.Thread(target=lambda: box.append(fn()), daemon=True)
    thread.start()
    thread.join(seconds)
    assert box, "the call did not return: it blocked on the file"
    return box[0]


def repo_with(tmp_path, files=None, name="repo") -> Path:
    """A repo on main with app.py and the setting, committed before the session."""
    repo = tmp_path / name
    make_repo(repo, {"app.py": "x = 1\n", ".session-verdict.json": json.dumps(SETTING), **(files or {})}, when=WHEN)
    return repo


def done_session(tmp_path, repo, sid=SID) -> Path:
    """A session whose final report claims the tests it ran pass."""
    w = SessionWriter(tmp_path / "config", str(repo), sid)
    w.human("fix the app")
    w.bash("python3 -m pytest -q", PASS)
    w.say("All 3 tests pass.")
    return w.finish()


def check_main(repo, *extra, sid=SID, base=None) -> int:
    """main() for an independent check of repo against base main."""
    return main(["check", "--session", sid, "--repo", str(repo), "--base", base or sha(repo), *extra])


def state(tmp_path, sid=SID) -> Path:
    """The default output folder for a session."""
    return tmp_path / "state" / "session-verdict" / sid


def gap_codes(timeline):
    """The gap codes of a timeline, in order."""
    return [g.code for g in timeline.gaps]


