"""The README's report picture is drawn by tools/report_picture.py from the demo report; it must not fall behind it."""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
DEMO = ROOT / "docs" / "demo"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import report_picture

REPORT = (DEMO / "corners.html").read_text(encoding="utf-8")
PICTURES = report_picture.pictures(REPORT)


def test_the_committed_pictures_equal_a_fresh_drawing():
    for name, svg in PICTURES.items():
        assert (DEMO / "img" / name).read_text(encoding="utf-8") == svg, (
            f"docs/demo/img/{name} is stale; redraw: python3 plugins/session-verdict/tools/report_picture.py")


def test_a_changed_report_changes_both_pictures():
    changed = report_picture.pictures(REPORT.replace("Never retry a 4xx", "Retry a 404"))
    for name, svg in changed.items():
        assert svg != PICTURES[name] and "Retry a 404" in svg and "Never retry a 4xx</text>" not in svg, name


def test_the_pictures_are_real_text_at_their_own_size_and_load_nothing():
    for (name, svg), wide in zip(PICTURES.items(), (838, 358)):
        assert f'width="{wide}"' in svg.split(">")[0], name
        assert min(int(size) for size in re.findall(r'font-size="(\d+)"', svg)) >= 13, name
        for value in re.findall(r' (?:x|y|width|height|rx|cx|cy|r|font-size)="([^"]*)"', svg):
            assert re.fullmatch(r"-?\d+|url\(#\w+\)", value), (name, value)
        assert not re.search(r"foreignObject|<image|<script|@import|href=|url\((?!#)", svg), name


def test_the_readme_shows_both_and_says_they_are_shortened():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    line = next(line for line in readme.split("\n") if "report.svg" in line)
    assert 'srcset="docs/demo/img/report-narrow.svg"' in line and "shortened" in line
    assert "demo/guide.html" in line and not (DEMO / "img" / "report.png").exists()
