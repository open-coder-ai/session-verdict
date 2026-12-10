"""PR 11 review round 7: a command the scan cannot reach the end of is redacted from its start, not left in the clear."""
import pytest

from session_verdict.text import redact

PW = "hun" + "ter2" + "Zq"
LONG = PW + "x" * 1500 + "TAIL" + "z" * 5
WORDS = "w " * 20_001

CASES = {
    "long_word_before_u": f"curl {'a' * 2500} -u alice:{PW} https://x",
    "long_blob_before_u": f"curl -d {'b' * 2500} -u alice:{PW} https://x",
    "many_words_curl": f"curl {WORDS}-u alice:{PW} https://x",
    "many_words_mysql": f"mysql {WORDS}-p{PW}",
    "many_words_docker": f"docker login {WORDS}-p {PW}",
    "long_user": f"curl -u {'u' * 1200}:{PW} https://x",
    "long_password": f"curl -u alice:{LONG} https://x",
}


@pytest.mark.parametrize("name", CASES)
def test_a_secret_beyond_a_cap_is_not_left_visible(name):
    out = redact(CASES[name])
    assert PW not in out and "TAIL" not in out and "[REDACTED" in out


def test_the_rest_of_a_line_after_the_long_command_is_kept():
    out = redact(f"curl {'a' * 2500} -u alice:{PW}\nnext line stays")
    assert out.endswith("\nnext line stays") and out.startswith("curl [REDACTED: command too long to scan]")


def test_a_short_command_is_not_marked():
    assert "too long" not in redact(f"curl -u alice:{PW} https://x") and PW not in redact(f"curl -u alice:{PW} https://x")
