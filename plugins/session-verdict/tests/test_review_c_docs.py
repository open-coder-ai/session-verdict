"""Review group C items 13 and 14: what the docs say, and the CI workflow."""

from review_c import (
    PLUGIN,
    ROOT,
)

# item 13: the docs say the agent can fake the four printed lines, and how to check the hash of session-verdict-report.html

def test_readme_and_skill_say_the_lines_can_be_faked_and_give_the_hash_command():
    for path in (ROOT / "docs" / "reference.md", PLUGIN / "skills" / "session-verdict" / "SKILL.md"):
        text = " ".join(path.read_text(encoding="utf-8").split())
        assert "sha256sum <path to session-verdict-report.html>" in text and "shasum -a 256 <path to session-verdict-report.html>" in text, path
        assert "can fake" in text and "four lines" in text, path


def test_readme_states_the_git_minimum_as_enforced():
    text = " ".join((ROOT / "docs" / "reference.md").read_text(encoding="utf-8").split())
    assert "refuses to run on git older than 2.32" in text


# item 14: the workflow's token and checkout

def test_ci_has_read_only_permissions_and_does_not_persist_credentials():
    text = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    lines = text.splitlines()
    assert "permissions:" in lines and lines[lines.index("permissions:") + 1] == "  contents: read"
    top = [i for i, line in enumerate(lines) if line and not line.startswith(" ")]
    assert lines.index("permissions:") in top
    assert "persist-credentials: false" in text
