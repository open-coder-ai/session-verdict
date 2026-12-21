"""An end-to-end helper: a scratch repo, a transcript written by SessionWriter, the real check, the record read back."""
import json
from pathlib import Path

from builders import SessionWriter
from gitfix import commit_all, make_repo, sha, write

from session_verdict.cli import main

WHEN = "2026-12-01T09:00:00Z"
LATER = "2026-12-01T10:00:00Z"
SID = "7b1e5a6f-0000-4000-8000-0000000000fa"
BASE = {
    "pytest.ini": "[pytest]\n",
    "app.py": "def f():\n    return 1\n",
    "tests/test_app.py": "from app import f\n\n\ndef test_a():\n    assert f() == 1\n\n\ndef test_b():\n    assert f() == 2\n",
}
FIXED = {
    "app.py": "def f():\n    return 2\n",
    "tests/test_app.py": "from app import f\n\n\ndef test_a():\n    assert f() == 2\n\n\ndef test_b():\n    assert f() == 2\n",
}
NEW_TEST = {
    "g.py": "def g():\n    return 3\n",
    "tests/test_g.py": "from g import g\n\n\ndef test_g():\n    assert g() == 3\n",
}
PROMPT = "make f return 2 so test_b passes"


def scenario(tmp_path, work, steps, text, *, base=None, prompt=PROMPT):
    """Run one check. work: files the session writes and commits; steps: ("bash", cmd, output[, code[, background]]),
    ("bgdone", index of the bash step) or ("disk", path, text); returns the record. `{repo}` in a command is the repo."""
    repo = tmp_path / "repo"
    make_repo(repo, base or BASE, when=WHEN)
    before = sha(repo)
    w = SessionWriter(tmp_path / "config", str(repo), SID)
    w.human(prompt)
    for rel, content in work.items():
        w.write(str(repo / rel), content)
    write(repo, work)
    ids = []
    for step in steps:
        if step[0] == "bash":
            code = step[3] if len(step) > 3 else 0
            ids.append(w.bash(step[1].replace("{repo}", str(repo)), step[2], code, len(step) > 4 and step[4]))
        elif step[0] == "bgdone":
            w.background_done(ids[step[1]])
        elif step[0] == "disk":
            write(repo, {step[1]: step[2]})
    w.say(text)
    w.finish()
    commit_all(repo, "work", LATER)
    main(["check", "--session", SID, "--repo", str(repo), "--base", before, "--rerun"])
    state = tmp_path / "state" / "session-verdict" / SID
    return json.loads(Path(state, "record.json").read_text(encoding="utf-8"))
