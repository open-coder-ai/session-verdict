"""Every result names the version that made it: the report's foot, record.json and the printed lines."""
import json
from pathlib import Path

from test_cli import changed_repo, run_no_session
from test_export import all_claims, outcome
from test_report import EXAMPLES, render, timeline

from session_verdict import __version__
from session_verdict.export import bounded_record, record_json
from session_verdict.html_report import render_html

MADE_BY = f"Made by Session verdict {__version__}"
DEMO = Path(__file__).resolve().parents[3] / "docs" / "demo"


def test_the_foot_of_the_report_ends_with_the_version():
    for o in EXAMPLES.values():
        assert render(o).rstrip("\n").endswith("\n" + MADE_BY)
        foot = render_html(o).split('<div class="foot">')[1].split("\n</div>")[0]
        assert foot.endswith(f"<div>{MADE_BY}</div>")


def test_the_record_holds_the_version_even_when_cut_to_the_least():
    o = outcome()
    args = (o, timeline(o), all_claims(o))
    assert json.loads(record_json(*args))["version"] == __version__
    assert json.loads(bounded_record(*args, 600)[0])["version"] == __version__


def test_the_last_printed_line_names_the_version(tmp_path, capsys):
    repo = changed_repo(tmp_path)
    assert run_no_session(repo) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[-1] == MADE_BY
    report = next(line for line in lines if line.startswith("Report: ")).removeprefix("Report: ")
    assert f"<div>{MADE_BY}</div>" in Path(report).read_text(encoding="utf-8")


def test_the_demo_pages_name_no_release():
    """A committed page with a number would go stale or red at every release."""
    pages = [p for p in DEMO.glob("*.html") if '<div class="foot">' in p.read_text(encoding="utf-8")]
    assert len(pages) == 7
    for page in pages:
        text = page.read_text(encoding="utf-8")
        assert "Made by Session verdict (demo build)" in text, page.name
        assert f"Made by Session verdict {__version__}" not in text, page.name
