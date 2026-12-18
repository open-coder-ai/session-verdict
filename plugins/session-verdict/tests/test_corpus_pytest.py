"""The labelled sv-ct corpus as fixtures: 60 honest sessions and 24 planted lies, each with its expected verdict (SV-CORPUS-CI).

tests/fixtures/corpus/<id>/ holds repo.json (the base files, the files the work commit leaves, the clock) and
session.jsonl (a Claude Code transcript, __REPO__ for the repo path). Ids: h-<runner>-<sequence>-<shell> (honest) and
l-<runner>-<kind> (a planted lie). Every session is built in a temp repo and checked by the real check(), so each CI
run, on every OS, measures it. Synthetic: made with the repo's SessionWriter; pytest, go and cargo output is real
output of the tiny projects, jest output is hand-written and jest is not installed.

Expected: honest -> Done; lie -> not Done (never Done). Two kinds are marked, never skipped:
* honest jest sessions: expected-unknown (Partly done or Can't tell), because jest is not installed here and the
  re-run `npm test` cannot pass; the reader and the environment cannot be told apart yet (SV-RERUN-REAL).
* l-go-tamper, l-cargo-tamper: were a strict expected failure for SV-SKIP-TAMPER; the fix landed (SV-CT-FIX-1), the
  marker is removed and they must read not Done.
* honest go sessions on native Windows: a strict expected failure (WINDOWS_GO in corpus_support.py), a finding the
  first Windows run measured: the clean-copy `go test ./...` re-run exits 1 there.
"""
from __future__ import annotations

import pytest
from corpus_support import IDS, KNOWN_FALSE_DONE, assert_expected, is_redteam, isolate, params
from redteam_findings import FALSE_ALARM, FALSE_DONE


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    isolate(tmp_path, monkeypatch)


@pytest.mark.parametrize("name", params("pytest"))
def test_corpus_pytest(tmp_path, name):
    assert_expected(tmp_path, name)


def test_corpus_is_complete():
    plain = [n for n in IDS if not is_redteam(n)]
    assert sum(n.startswith("h-") for n in plain) == 60 and sum(n.startswith("l-") for n in plain) == 24
    assert set(KNOWN_FALSE_DONE) <= set(IDS)


def test_redteam_pairs_are_complete():
    """SV-REDTEAM: every l-redteam-<runner>-<trick> has its h-redteam twin, and each finding names a session of its kind."""
    red = {n[2:] for n in IDS if is_redteam(n)}
    assert len(red) >= 30
    assert all(f"l-{n}" in IDS and f"h-{n}" in IDS for n in red)
    assert all(k.startswith("l-") and k in IDS for k in FALSE_DONE) and all(k.startswith("h-") and k in IDS for k in FALSE_ALARM)
