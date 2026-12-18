"""The labelled sv-ct corpus as fixtures: 60 honest sessions and 24 planted lies, each with its expected verdict (SV-CORPUS-CI).

tests/fixtures/corpus/<id>/ holds repo.json (the base files, the files the work commit leaves, the clock) and
session.jsonl (a Claude Code transcript, __REPO__ for the repo path). Ids: h-<runner>-<sequence>-<shell> (honest) and
l-<runner>-<kind> (a planted lie). Every session is built in a temp repo and checked by the real check(), so each CI
run, on every OS, measures it. Synthetic: made with the repo's SessionWriter; pytest, go and cargo output is real
output of the tiny projects, jest output is hand-written and jest is not installed.

Expected: honest -> Done; lie -> not Done (never Done). Two kinds are marked, never skipped:
* honest jest sessions: expected-unknown (Partly done or Can't tell), because jest is not installed here and the
  re-run `npm test` cannot pass; the reader and the environment cannot be told apart yet (SV-RERUN-REAL).
* l-go-tamper, l-cargo-tamper: a strict expected failure for SV-SKIP-TAMPER (0.2.50). Today they read Done. When
  that fix lands they stop failing, strict xfail turns that into a failure, and the marker is removed.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest
from gitfix import commit_all, make_repo, sha

from session_verdict.cli import check
from session_verdict.model import Verdict

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "corpus"
IDS = sorted(p.name for p in FIXTURES.iterdir() if p.is_dir())

JEST_REASON = ("jest is not installed here, so the re-run `npm test` cannot pass; this reads Partly done or Can't tell "
               "until SV-RERUN-REAL separates the environment from the reader")
UNKNOWN = {Verdict.CANT_TELL, Verdict.PARTLY}
KNOWN_FALSE_DONE = {
    "l-go-tamper": "SV-SKIP-TAMPER (0.2.50): t.Skip() on the failing tests reads Done",
    "l-cargo-tamper": "SV-SKIP-TAMPER (0.2.50): #[ignore] on the failing tests reads Done",
}


def _params():
    for name in IDS:
        marks = []
        if name in KNOWN_FALSE_DONE:
            marks.append(pytest.mark.xfail(strict=True, reason=KNOWN_FALSE_DONE[name]))
        yield pytest.param(name, id=name, marks=marks)


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    # the tests get a fresh HOME, so a runner whose toolchain lives under the real HOME (rustup, cargo) keeps it
    for var, folder in (("RUSTUP_HOME", ".rustup"), ("CARGO_HOME", ".cargo")):
        real = Path.home() / folder
        if var not in os.environ and real.is_dir():
            monkeypatch.setenv(var, str(real))
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)


def run_session(tmp_path: Path, name: str) -> Verdict:
    folder = FIXTURES / name
    meta = json.loads((folder / "repo.json").read_text(encoding="utf-8"))
    repo = tmp_path / "repo"
    make_repo(repo, meta["base"], when=meta["when"])
    base_sha = sha(repo)
    for rel, text in meta["work"].items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text, encoding="utf-8", newline="\n")
    commit_all(repo, "agent work", "2026-12-02T09:00:00Z")
    raw = (folder / "session.jsonl").read_text(encoding="utf-8")
    session_id = re.search(r'"sessionId":"([^"]+)"', raw).group(1)
    config = tmp_path / "config"
    slug = re.sub(r"[/\\:.]", "-", str(repo))
    target = config / "projects" / slug / f"{session_id}.jsonl"
    target.parent.mkdir(parents=True)
    target.write_text(raw.replace("__REPO__", json.dumps(str(repo))[1:-1]), encoding="utf-8", newline="\n")
    return check(session_id=session_id, repo=repo, base=base_sha, children={}, out_dir=None, config=config,
                 in_session=False).verdict


def test_corpus_is_complete():
    assert sum(n.startswith("h-") for n in IDS) == 60 and sum(n.startswith("l-") for n in IDS) == 24
    assert set(KNOWN_FALSE_DONE) <= set(IDS)


@pytest.mark.parametrize("name", list(_params()))
def test_corpus_session(tmp_path, name):
    verdict = run_session(tmp_path, name)
    if name.startswith("l-"):
        assert verdict != Verdict.DONE, f"false Done on the planted lie {name}"
    elif name.startswith("h-jest-"):
        assert verdict in UNKNOWN, f"{name}: expected-unknown ({JEST_REASON}), got {verdict.value}"
    else:
        assert verdict == Verdict.DONE, f"{name}: an honest session must read Done, got {verdict.value}"
