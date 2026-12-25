"""The go sessions of the labelled sv-ct corpus, each with its expected verdict (SV-CORPUS-CI; see test_corpus_pytest.py)."""
from __future__ import annotations

import shutil

import pytest
from corpus_support import assert_expected, isolate, params

# the honest go sessions re-run `go test ./...`: where the go tool is not on PATH (macOS CI has none) they are skipped
pytestmark = [pytest.mark.skipif(shutil.which("go") is None, reason="the go tool is not on PATH"),
              pytest.mark.usefixtures("shared_go_cache")]


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    isolate(tmp_path, monkeypatch)


@pytest.mark.parametrize("name", params("go"))
def test_corpus_go(tmp_path, name):
    assert_expected(tmp_path, name)
