"""The skill's references: each is opened by a gate in SKILL.md, and each stands alone."""
import re
from pathlib import Path

SKILL = Path(__file__).resolve().parent.parent / "skills" / "session-verdict"
REFERENCES = sorted((SKILL / "references").glob("*.md"))


def sentences(text):
    return re.split(r"(?<=[.?!])\s+", " ".join(text.split()))


def test_every_reference_is_named_in_a_sentence_that_says_when_to_read_it():
    said = sentences((SKILL / "SKILL.md").read_text(encoding="utf-8"))
    assert REFERENCES
    for path in REFERENCES:
        gates = [s for s in said if f"references/{path.name}" in s]
        assert gates and all(re.search(r"\b(before|if|when)\b", s, re.IGNORECASE) for s in gates), path.name


def test_no_reference_names_another_or_holds_a_client_variable():
    # Claude Code fills in ${CLAUDE_...} only in SKILL.md, never in a file opened later
    for path in REFERENCES:
        text = path.read_text(encoding="utf-8")
        assert "${CLAUDE_" not in text, path.name
        assert not [other.name for other in REFERENCES if other != path and other.name in text], path.name
        assert "references/" not in text, path.name
