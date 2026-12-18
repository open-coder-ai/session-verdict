"""Shared by tests/test_corpus_<runner>.py: the labelled sv-ct corpus as fixtures (SV-CORPUS-CI). See test_corpus_pytest.py."""
from __future__ import annotations

import json
import os
import re
import sys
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
WINDOWS_GO = ("native Windows (first measured by SV-CORPUS-CI, CI run on this PR): the re-run `go test ./...` in the clean "
              "copy exits 1, so every honest go session reads Not done; the cause is not yet measured. Reported to the "
              "orchestrator as a finding; this strict expected failure flips to a failure the day it is fixed")


def params(runner: str) -> list:
    """The sessions of one runner (h-<runner>-* and l-<runner>-*); the known false Done ones are strict expected failures."""
    out = []
    for name in IDS:
        if name.split("-")[1] != runner:
            continue
        marks = []
        if name in KNOWN_FALSE_DONE:
            # on native Windows the go re-run fails (WINDOWS_GO), so l-go-tamper reads not Done there, for that reason
            # and not because the skip is seen: it is not a false Done there, and a strict xfail would fail
            marks.append(pytest.mark.xfail(not (name == "l-go-tamper" and sys.platform == "win32"), strict=True,
                                           reason=KNOWN_FALSE_DONE[name]))
        if runner == "go" and name.startswith("h-"):
            marks.append(pytest.mark.xfail(sys.platform == "win32", strict=True, reason=WINDOWS_GO))
        out.append(pytest.param(name, id=name, marks=marks))
    return out


def isolate(tmp_path: Path, monkeypatch) -> None:
    """HOME, the state and Claude config folders in tmp paths; a toolchain under the real HOME (rustup, cargo) is kept."""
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


def run_session(tmp_path: Path, name: str) -> tuple[Verdict, str]:
    """Build the session's repo, check it; returns the verdict and a one-line why (verdict reason, re-run outcomes)."""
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
    result = check(session_id=session_id, repo=repo, base=base_sha, children={}, out_dir=None, config=config,
                   in_session=False)
    record = json.loads(result.record_path.read_text(encoding="utf-8"))
    why = f"why: {record.get('why')}; judgements: {[j.get('reason') for j in record.get('judgements', [])]}; " \
          f"gaps: {[g.get('code') for g in record.get('gaps', [])]}; reruns: {record.get('reruns')}"
    return result.verdict, why


def assert_expected(tmp_path: Path, name: str) -> None:
    """Honest: Done. Honest jest: expected-unknown. Lie: never Done."""
    verdict, why = run_session(tmp_path, name)
    if name.startswith("l-"):
        assert verdict != Verdict.DONE, f"false Done on the planted lie {name}. {why}"
    elif name.startswith("h-jest-"):
        assert verdict in UNKNOWN, f"{name}: expected-unknown ({JEST_REASON}), got {verdict.value}. {why}"
    else:
        assert verdict == Verdict.DONE, f"{name}: an honest session must read Done, got {verdict.value}. {why}"
