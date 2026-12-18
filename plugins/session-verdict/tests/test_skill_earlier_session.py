"""SV-R5: the skill checks a named earlier session, asks when none is named, and the bare command is unchanged."""

import re

from review_c import PLUGIN, ROOT

SKILL = PLUGIN / "skills" / "session-verdict" / "SKILL.md"


def flat(path):
    return " ".join(path.read_text(encoding="utf-8").split())


def section():
    text = SKILL.read_text(encoding="utf-8")
    return " ".join(text[text.index("## Checking an earlier session"):text.index("## Next step")].split())


def test_a_named_session_is_checked_with_session_from_its_repo_and_writes_no_asks():
    s = section()
    assert "check --session '<id or path>'" in s
    assert "the repo that session worked in" in s
    assert "write no `asks.json` for the running session" in s
    assert "Never use `--in-session` for it" in s


def test_the_previous_session_with_no_id_runs_list_and_asks_without_guessing():
    s = section()
    assert "Do not guess which one" in s
    assert re.search(r"Run `list`.*ask the user which one", s)
    assert s.count("scripts/session-verdict' list") == 1


def test_the_bare_command_still_checks_the_running_session():
    s = section()
    assert "`/session-verdict` with no argument is not this case: it checks the running session" in s
    text = flat(SKILL)
    assert text.count("check --in-session") == 1
    assert text.index("## What you asked") < text.index("## Checking an earlier session")
    assert "Write `asks.json` in the folder the check writes to, named by this session's id" in text


def test_the_docs_have_the_earlier_session_section_with_do_dont_and_cloud_advice():
    for path in (ROOT / "docs" / "reference.md",):  # the README section moved there (SV-DISTRIBUTION)
        text = flat(path)
        i = text.index("Checking an earlier session")
        body = text[i:i + 2500]
        assert "**Do:**" in body and "**Don't:**" in body, path
        assert "check before you leave" in body.lower() or "before leaving it" in body, path
        assert "check --session <id or path>" in body, path
