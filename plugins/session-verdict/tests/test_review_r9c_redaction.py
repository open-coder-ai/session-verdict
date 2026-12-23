"""Review R9c point 2: 25 secret shapes through redact() and through a full session record; none may show."""
import json
import time

import pytest
from builders import SessionWriter
from htmltext import report_text
from redaction_battery import ALL, SHAPES, leaked, text_of
from test_cli import SID, check_main, isolated, repo_with, state  # noqa: F401

from session_verdict.text import redact

IDS = [s[0] for s in ALL]


@pytest.mark.parametrize("shape", ALL, ids=IDS)
def test_redact_hides_the_secret(shape):
    assert not leaked(shape, redact(text_of(shape)))


@pytest.mark.parametrize("shape", ALL, ids=IDS)
def test_redact_hides_the_secret_inside_a_command(shape):
    assert not leaked(shape, redact("./deploy.sh --target prod " + text_of(shape) + " --verbose"))


def _session_output(tmp_path, shapes):
    """The report and the record of a session that ran one command per shape."""
    repo = repo_with(tmp_path, setting=None)
    w = SessionWriter(tmp_path / "config", str(repo), SID)
    w.human("deploy")
    for shape in shapes:
        w.bash("./deploy.sh " + text_of(shape), "ok")
    w.say("Deployed.")
    w.finish()
    assert check_main(repo) == 0
    folder = state(tmp_path)
    return report_text(folder / "session-verdict-report.html"), (folder / "record.json").read_text(encoding="utf-8")


def test_the_stored_record_and_report_hide_every_shape(tmp_path):
    report, record = _session_output(tmp_path, ALL)
    json.loads(record)
    assert [s[0] for s in ALL if leaked(s, record) or leaked(s, report)] == []


AWS = ["wJalrXUtnFEMI/K7MDENG" + "/bPxRfiCYEXAMPLEKEY", "wJalrXUtnFEMI+K7MDENG" + "+bPxRfiCYEXAMPLEKEY",
       "abcdEFGHijklMNOP/qrst" + "UVWX+yz01234567890A", "abcdEFGHijklMNOP/qrst" + "UVWXyzABCDEFGHIJKLMN"]


@pytest.mark.parametrize("secret", AWS)
@pytest.mark.parametrize("frame", ["{}", "x={}", "'{}'", '"{}"', "{}\n", "k:{}", "aws secret {} here", "{}=", "[{}]"])
def test_a_bare_aws_secret_key_is_redacted_in_any_frame(secret, frame):
    assert secret[:20] not in redact(frame.replace("{}", secret))


@pytest.mark.parametrize("text", [
    "a" * 40, "0123456789abcdef" * 4, "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08",
    "5905eda0123456789abcdef0123456789abcdef0", "/usr/local/lib/python3.13/site-packages/Foo/BarBazQux/Quux1/x",
    "src/session_verdict/data/redaction.json and tests/test_review_r9c_redaction.py", "TestAVeryLongDescriptiveIdentifierNameThatKeepsGoing1",
    "internationalizationconfigurationmanagerfactory_v2", "https://example.com/path/to/Some/Resource/Name1234567890abcdefghijk",
    "dGhlIHF1aWNrIGJyb3duIGZveCBqdW1wcyBvdmVyIHRoZSBsYXp5IGRvZw==", "cafebabe-0000-4000-8000-000000000015",
])
def test_ordinary_long_text_is_not_redacted(text):
    assert redact(text) == text


@pytest.mark.parametrize("text", [
    "HTTPRequestHandlerFactoryAbstractBuilder9000XmlParser", "useEffectCallbackMemoizedValueDependencyList4Real",
    "pypi-alpha-bravo-charlie-delta-echo-foxtrot-golf-hotel-india-juliet-kilo-lima-mike",
])
def test_identifiers_and_hyphenated_words_are_not_redacted(text):
    assert redact(text) == text


@pytest.mark.parametrize("shape", [
    "Aa1" * 300_000, "Aa1/" * 250_000, ("Aa1" * 13 + "_") * 25_000, "Aa1" * 300_000 + "_", "0" * 1_000_000,
    "SG." + "a" * 400_000, "1234567890" * 100_000, "key-" * 250_000, "AccountKey=" * 90_000, "sig=" * 250_000,
    "_auth" * 200_000, "token " * 160_000, "pypi-" * 200_000, "AC" * 500_000,
])
def test_the_new_patterns_are_linear_on_a_megabyte(shape):
    start = time.perf_counter()
    redact(shape)
    assert time.perf_counter() - start < 10, shape[:12]


def test_the_battery_holds_the_25_shapes_and_the_follow_up_shapes():
    assert len(SHAPES) == 25 and len(ALL) == 45
