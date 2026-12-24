"""The README keeps its note on a stranger's code, with its three points, directly after the install part."""
from pathlib import Path

README = Path(__file__).resolve().parents[3] / "README.md"
# the meaning each line must carry; the rest of the wording may change
NOTE = (("stranger's code", "take care"), ("know where the code comes from",), ("throwaway place", "keys"),
        ("up to date",))


def test_the_note_on_a_strangers_code_is_there_with_its_three_points():
    after_install = README.read_text(encoding="utf-8").split("## Install and run", 1)[1].split("\n## ", 1)[1]
    first = after_install.split("\n", 1)[1].lstrip("\n").split("\n\n", 1)[0]  # the first block under the next heading
    quoted = [line.lower() for line in first.splitlines() if line.startswith(">")]
    missing = [words for words in NOTE if not any(all(w in line for w in words) for line in quoted)]
    assert not missing, missing
