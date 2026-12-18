"""The jest sessions of the labelled sv-ct corpus, each with its expected verdict (SV-CORPUS-CI; see test_corpus_pytest.py)."""
from __future__ import annotations

import pytest
from corpus_support import assert_expected, isolate, params


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    isolate(tmp_path, monkeypatch)


@pytest.mark.parametrize("name", params("jest"))
def test_corpus_jest(tmp_path, name):
    assert_expected(tmp_path, name)
