"""Repo hygiene: no session link, local path or model name in tests and docs, and no raw format character anywhere.

The format-character check as a one-liner, from the repo root:
python3 -c "import subprocess,unicodedata as u;[print(f,i,hex(ord(c))) for f in subprocess.run(['git','ls-files'],capture_output=True,text=True).stdout.split() for i,l in enumerate(open(f,encoding='utf-8',errors='replace'),1) for c in l if u.category(c)=='Cf']"
"""
import re
import subprocess
import unicodedata
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent.parent
THIS = Path(__file__).resolve()
# the scrub rule of design section 6; these strings never go into a fixture, a test or a doc
BANNED = re.compile(r"claude\.ai/code|/ho" + "me/|/" + "root/|/tmp/|" + r"\b(?:opus|sonnet|haiku|fable)\b", re.IGNORECASE)
# the only place they may appear: these exact lines of the design and the plan, which state the rule
RULE_LINES = frozenset({
    ("docs/design.md", ("case from the confirmed shapes, with those scrubbed. Before any fixture is committed, a grep "
                        "for `claude.ai/code`,")),
    ("docs/design.md", "`/home/`, the root user's home, `/tmp/` and model names must come back empty, enforced by a test."),
    ("docs/plan.md", ("  no other trailers. No session links, model names or local paths (`/home/`, the root user's home, `/tmp/`) "
                      "in committed files")),
    ("docs/plan.md", ("- [ ] **Step 2: Write `test_fixture_scrub.py`:** every file under `tests/` and `docs/` is free "
                      "of `claude.ai/code`,")),
    ("docs/plan.md", ("  `/home/`, the root user's home, `/tmp/` and `\\b(opus|sonnet|haiku|fable)\\b` (case-insensitive), "
                      "except in this test file and")),
})


def listed(*paths: str) -> list[str]:
    """The repo files git lists under paths: tracked, plus untracked ones it does not ignore."""
    done = subprocess.run(["git", "-C", str(REPO), "ls-files", "-z", "--cached", "--others", "--exclude-standard",
                           "--", *paths], stdin=subprocess.DEVNULL, capture_output=True, timeout=60, check=True)
    names = sorted({n for n in done.stdout.decode("utf-8").split("\0") if n})
    assert names, "git lists no files"
    return [n for n in names if (REPO / n).is_file()]


def banned_in(name: str, text: str) -> list[str]:
    """Each line of a file that holds a banned string, outside the rule's own statement of them."""
    found = []
    for number, line in enumerate(text.splitlines(), 1):
        if (name, line) in RULE_LINES:
            continue
        match = BANNED.search(line)
        if match:
            found.append(f"{name}:{number}: {match.group(0)!r}")
    return found


def test_tests_and_docs_hold_no_link_path_or_model_name():
    found = []
    for name in listed("plugins/session-verdict/tests", "docs"):
        if (REPO / name).resolve() == THIS:
            continue
        found += banned_in(name, (REPO / name).read_text(encoding="utf-8", errors="replace"))
    assert found == []


def test_no_other_file_holds_one_either():
    found = []
    for name in listed():
        if (REPO / name).resolve() == THIS:
            continue
        found += banned_in(name, (REPO / name).read_text(encoding="utf-8", errors="replace"))
    assert found == []


def test_the_rule_lines_are_the_only_exemption():
    rule = "`/home/`, the root user's home, `/tmp/` and model names must come back empty, enforced by a test."
    assert banned_in("docs/design.md", rule) == []
    assert banned_in("docs/design.md", "a grep for `claude.ai/code`, `/home/` and `/tmp/` must come back empty") == [
        "docs/design.md:1: 'claude.ai/code'"]
    assert banned_in("docs/design.md", "a run saved under /tmp/x") == ["docs/design.md:1: '/tmp/'"]
    assert banned_in("docs/plan.md", "written by Sonnet") == ["docs/plan.md:1: 'Sonnet'"]
    assert banned_in("README.md", "`/home/`") == ["README.md:1: '/home/'"]
    assert banned_in("tests/x.py", "see claude.ai/code" + "/x") == ["tests/x.py:1: 'claude.ai/code'"]
    assert banned_in("tests/x.py", "Haiku wrote it") == ["tests/x.py:1: 'Haiku'"]
    assert banned_in("tests/x.py", "an opusculum, a fabled tmp/ folder") == []


def test_a_rule_span_on_any_other_line_of_the_rule_files_fails():
    assert banned_in("docs/design.md", "Outputs are kept under `/tmp/` for now.") == ["docs/design.md:1: '/tmp/'"]
    assert banned_in("docs/plan.md", "- [ ] **Step 9:** write the run to `/tmp/`.") == ["docs/plan.md:1: '/tmp/'"]
    for name, line in RULE_LINES:
        other = "docs/plan.md" if name == "docs/design.md" else "docs/design.md"
        assert banned_in(other, line), f"{name} rule line passes in {other}"
        assert banned_in(name, line + " `/tmp/`"), f"{name} rule line passes with more text"


def test_each_rule_line_is_in_its_file():
    for name, line in RULE_LINES:
        assert line in (REPO / name).read_text(encoding="utf-8").splitlines(), f"{name}: {line!r}"
        assert banned_in(name, line) == []


def test_no_raw_format_characters():
    found = []
    for name in listed():
        if name.endswith(".png"):  # the demo screenshots are binary, not text
            continue
        text = (REPO / name).read_bytes().decode("utf-8", errors="replace")
        for number, line in enumerate(text.splitlines(), 1):
            found += [f"{name}:{number}: U+{ord(c):04X}" for c in line if unicodedata.category(c) == "Cf"]
    assert found == []
