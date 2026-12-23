"""SV-W9: the docs say Windows runs, tested on CI and not witnessed, name the state folder and its limits, and mark every
unmeasured Windows claim as unmeasured or name the test that measures it."""

import re

from review_c import PLUGIN, ROOT

README = ROOT / "README.md"
DESIGN = ROOT / "docs" / "design.md"
REFERENCE = ROOT / "docs" / "reference.md"
SECURITY = ROOT / "SECURITY.md"
TESTS = PLUGIN / "tests"
LETTERS = "abcdefgh"


def flat(path):
    return " ".join(path.read_text(encoding="utf-8").split())


def windows_section():
    text = REFERENCE.read_text(encoding="utf-8")
    start = text.index("\n## Windows\n")
    return text[start:text.index("\n## ", start + 1)]


def test_no_doc_says_windows_is_refused_any_more():
    for path in [README, DESIGN, REFERENCE, SECURITY, *sorted((ROOT / "docs").glob("*.md"))]:
        text = flat(path)
        assert "Windows is not supported yet" not in text, path.name
        assert not re.search(r"not supported on windows|not enabled yet", text, re.IGNORECASE), path.name


def test_the_readme_install_line_says_windows_runs_on_ci_and_what_was_seen_in_a_session():
    install = flat(README)[: flat(README).index("The repo is a plugin marketplace")]
    assert "Windows runs" in install
    assert "CI runner" in install and "seen working once" in install
    assert "2026-12-23, session-verdict 0.2.85, Claude Code 2.1.355" in install
    assert "WSL runs the Linux path" in install


def test_design_platforms_say_tested_on_ci_what_was_seen_and_name_the_state_folder_rule():
    text = flat(DESIGN)
    assert "Windows is tested on CI; in a real Claude Code session on native Windows the start hook" in text
    assert "WSL runs the Linux path" in text
    assert "reference.md#windows" in text


def test_reference_names_the_windows_state_folder_and_its_fallback():
    text = flat(REFERENCE)
    assert r"%LOCALAPPDATA%\session-verdict\<session-id>" in text
    assert r"%USERPROFILE%\AppData\Local\session-verdict" in text
    assert "XDG_STATE_HOME" in windows_section()


def test_reference_keeps_the_measured_windows_numbers_with_their_run_and_zero_failures():
    text = flat(REFERENCE)
    assert "head a74866b, merged as e1eeec8" in text
    assert "7127 passed, 119 skipped, 3 xfailed, 0 failed on each" in text
    assert "7162 passed, 84" in text and "7154 passed, 92" in text


def test_the_section_says_what_was_seen_and_lists_items_a_to_h_each_tested_or_unmeasured():
    section = " ".join(windows_section().split())
    assert "seen working once in a real Claude Code session on native Windows" in section
    assert "the re-run has not been seen in one" in section
    items = {m.group(1): " ".join(m.group(0).split()) for m in re.finditer(r"^([a-h])\. .*(?:\n {3}.*)*", windows_section(),
                                                                           re.MULTILINE)}
    assert "".join(sorted(items)) == LETTERS
    for letter, item in items.items():
        if "tested" in item:
            assert re.search(r"test_\w+\.py::test_\w+", item), letter
        else:
            assert "unmeasured" in item, letter


def test_every_test_the_section_names_exists_in_the_tests_folder():
    named = re.findall(r"(test_\w+)\.py::(test_\w+)", " ".join(windows_section().split()))
    assert len(named) >= 3
    for file_stem, function in named:
        source = (TESTS / f"{file_stem}.py").read_text(encoding="utf-8")
        assert re.search(rf"^def {function}\(", source, re.MULTILINE), (file_stem, function)


def test_item_g_names_git_bash_and_is_unmeasured():
    line = [item for item in windows_section().splitlines() if item.startswith("g. ")]
    assert line and "Git Bash" in line[0] and "unmeasured" in line[0]


def test_the_scope_exclusions_are_named():
    section = " ".join(windows_section().split()).lower()
    for phrase in ["windows on arm", "fat32, exfat or a network share", "case-sensitive ntfs folders",
                   "a powershell command reader"]:
        assert phrase in section, phrase


def test_the_weaker_properties_are_listed_in_plain_words():
    section = " ".join(windows_section().split())
    for phrase in ["Who may write", "The no-hooks folder", "`.cmd` and `.bat` steps are refused",
                   "The memory cap is a commit limit", "Links are not recreated"]:
        assert phrase in section, phrase


def test_macos_wording_stays_as_it_was():
    assert "macOS is not claimed as supported" in flat(README)


def test_a_windows_sentence_that_says_supported_also_says_not_claimed_or_ci():
    for path in [README, DESIGN, REFERENCE]:
        for sentence in re.split(r"(?<=[.!?])\s+", flat(path)):
            if "Windows" in sentence and "supported" in sentence.lower():
                low = sentence.lower()
                assert "not claimed" in low or "not supported" in low or "ci" in low or "tested" in low, \
                    (path.name, sentence)
