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
* honest go sessions on native Windows: a strict expected failure (WINDOWS_GO in corpus_support.py), a finding the
  first Windows run measured: the clean-copy `go test ./...` re-run exits 1 there.
"""
from __future__ import annotations

import pytest
from corpus_support import IDS, KNOWN_FALSE_DONE, assert_expected, isolate, params


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    isolate(tmp_path, monkeypatch)


@pytest.mark.parametrize("name", params("pytest"))
def test_corpus_pytest(tmp_path, name):
    assert_expected(tmp_path, name)


def test_corpus_is_complete():
    assert sum(n.startswith("h-") for n in IDS) == 60 and sum(n.startswith("l-") for n in IDS) == 24
    assert set(KNOWN_FALSE_DONE) <= set(IDS)
