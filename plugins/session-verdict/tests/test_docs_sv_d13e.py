"""SV-D13e: the in-session way leads, the terminal way is marked as an audit of another session, and the docs agree."""

import re

import pytest
from review_c import PLUGIN, ROOT

from session_verdict.cli import main

SKILL = PLUGIN / "skills" / "session-verdict" / "SKILL.md"
DOCS = [ROOT / "README.md", ROOT / "SECURITY.md", ROOT / "docs" / "reference.md", SKILL]
AUDIT = "for auditing another session"


def flat(path):
    return " ".join(path.read_text(encoding="utf-8").split())


def help_of(capsys, *argv):
    assert main([*argv, "--help"]) == 0
    return re.sub(r"\s+", " ", capsys.readouterr().out)


@pytest.mark.parametrize("flag", ["--session", "--repo", "--base", "--child", "--out", "--config-dir"])
def test_every_audit_flag_stays_in_check_help_marked_as_an_audit(capsys, flag):
    text = help_of(capsys, "check").split(" options: ", 1)[1]
    entry = re.search(rf"{re.escape(flag)} \S+ (.*?)(?= --[a-z-]+ |$)", text)
    assert entry is not None and AUDIT in entry.group(1)


def test_list_stays_and_is_marked_as_an_audit(capsys):
    assert f"list {AUDIT}" in help_of(capsys)


def test_in_session_is_not_marked_as_an_audit(capsys):
    text = help_of(capsys, "check").split(" options: ", 1)[1]
    entry = re.search(r"--in-session (.*)$", text)
    assert entry is not None and AUDIT not in entry.group(1) and "the way to run it" in entry.group(1)


def test_the_skill_no_longer_sends_the_user_to_a_terminal_and_names_the_recorded_base():
    text = flat(SKILL)
    tail = text[text.index("Then say, in a few sentences"):]
    assert "terminal" not in tail and "--session" not in tail
    assert "saved by the plugin, not independent" in tail and "can fake these four lines" in tail
    assert "no starting commit was recorded" in tail


def test_the_readme_install_leads_with_plugin_install():
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    install = text[text.index("## Install"):text.index("## How it works")]
    terminal, box = "claude plugin install session-verdict@", "/plugin install session-verdict@"
    assert install.index(terminal) < install.index(box) < install.index("uvx ")  # the plugin before no plugin
    assert "/session-verdict" in install


def test_the_reference_headings_are_the_two_named_ways():
    text = (ROOT / "docs" / "reference.md").read_text(encoding="utf-8")
    assert "### In session (the way to run it)" in text
    assert "### After the fact (audit of another session)" in text
    assert "Independent (recommended)" not in text


def test_no_doc_calls_a_terminal_run_recommended_or_the_stronger_one_without_the_typed_base():
    for path in DOCS:
        text = flat(path)
        for sentence in re.split(r"(?<=[.!?:])\s+", text):
            low = sentence.lower()
            if "recommended" in low and ("terminal" in low or "independent" in low):
                raise AssertionError((path.name, sentence))
            if "stronger" in low and "typed" not in low and "--base" not in low:
                raise AssertionError((path.name, sentence))


def test_no_doc_calls_the_recorded_base_independent():
    for path in [*DOCS, ROOT / "docs" / "design.md"]:
        for sentence in re.split(r"(?<=[.!?])\s+", flat(path)):
            if re.search(r"recorded (base|by the hook)", sentence) and re.search(r"\bindependent", sentence):
                assert re.search(r"not independent|never (called |calling )?independent|is not independent|"
                                 r"the only independent|only a typed|never call|not called independent",
                                 sentence, re.IGNORECASE), (path.name, sentence)


def test_security_says_the_recorded_base_is_forgeable_and_a_typed_base_is_the_only_independent_one():
    text = flat(ROOT / "SECURITY.md")
    assert "can rewrite" in text and "forge" in text and "not independent" in text
    assert "the only independent base" in text


def test_the_wordings_the_docs_quote_are_the_ones_the_code_prints():
    src = PLUGIN / "src" / "session_verdict"
    report = (src / "report.py").read_text(encoding="utf-8")
    verdict = (src / "verdict.py").read_text(encoding="utf-8")
    assert "saved by the plugin" in report and "not independent" in report and "run {_run(f)}" in report
    assert "No starting commit was recorded for this session" in verdict
    for path in [ROOT / "docs" / "reference.md", ROOT / "docs" / "design.md", SKILL, ROOT / "README.md"]:
        assert "saved by the plugin, not independent" in flat(path), path
    assert "No starting commit was recorded for this session" in flat(ROOT / "docs" / "design.md")


def test_the_no_record_line_does_not_repeat_that_nothing_was_re_run():
    verdict = (PLUGIN / "src" / "session_verdict" / "verdict.py").read_text(encoding="utf-8")
    start = verdict.index('Gap("base_not_recorded"')
    block = re.sub(r'"\s*"', "", verdict[start:verdict.index("elif base.record_state", start)])
    assert "nothing was re-run" not in block and "The check cannot tell why" in block
