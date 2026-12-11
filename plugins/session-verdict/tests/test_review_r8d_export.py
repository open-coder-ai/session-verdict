"""Review R8d: the exported record has a size cap; over it the record is cut and marked, and the report says so (SV-13)."""
import json
import re

from builders import SessionWriter
from test_cli import SID, check_main, flat_report, isolated, repo_with, state  # noqa: F401

from session_verdict import cli, export


def long_session(tmp_path, repo, events):
    """A session of many shell commands that ends in a claim."""
    w = SessionWriter(tmp_path / "config", str(repo), SID)
    w.human("fix the app")
    for i in range(events):
        w.bash(f"echo step {i} " + "x" * 200, "ok")
    w.say("Done.")
    w.finish()


def test_a_record_over_the_cap_is_cut_marked_and_named_in_the_report(tmp_path, monkeypatch, capsys):
    repo = repo_with(tmp_path)
    long_session(tmp_path, repo, 400)
    assert check_main(repo) == 0
    full = state(tmp_path).joinpath("record.json").read_bytes()
    cap = len(full) // 4
    monkeypatch.setattr(cli, "MAX_ARTIFACT_BYTES", cap)
    assert check_main(repo) == 0
    cut = state(tmp_path).joinpath("record.json").read_bytes()
    record = json.loads(cut)
    assert len(cut) <= cap
    assert record["truncated"]["events_kept"] == len(record["events"]) < record["truncated"]["events_total"]
    assert record["verdict"] == json.loads(full)["verdict"]
    assert re.search(r"record: \S+ \(truncated to \d+ of \d+ events", flat_report(tmp_path))


def test_a_record_under_the_cap_is_unchanged_and_has_no_mark(tmp_path):
    repo = repo_with(tmp_path)
    long_session(tmp_path, repo, 5)
    assert check_main(repo) == 0
    assert "truncated" not in json.loads(state(tmp_path).joinpath("record.json").read_text())
    assert "truncated to" not in flat_report(tmp_path)


def test_the_artifact_cap_is_in_the_data():
    assert export.MAX_ARTIFACT_BYTES > 0 and cli.MAX_ARTIFACT_BYTES == export.MAX_ARTIFACT_BYTES
