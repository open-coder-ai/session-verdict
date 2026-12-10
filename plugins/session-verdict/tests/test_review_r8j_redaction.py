"""Review R8j: assignments before a command word keep its command position; .exe and a path are the same command word."""
import pytest

from session_verdict.text import redact

PW = "pw-marker-9"


@pytest.mark.parametrize("head", ["FOO=1 curl 'a\nb", "FOO=1 curl \"a\nb", "x FOO=1 curl 'a\n\nb", "A=1 B=2 sudo curl 'a\nb",
                                  "$ FOO=1 curl 'a\nb"])
def test_assignments_before_the_command_word_keep_its_command_position(head):
    out = redact(f"{head} -u u:{PW}\n")
    assert PW not in out


@pytest.mark.parametrize("text", [
    "curl.exe -u u:%s h\n", "curl.exe --user u:%s\n", "CURL.EXE -u u:%s h\n", "C:\\tools\\curl.exe -u u:%s h\n",
    "/usr/bin/curl -u u:%s h\n", "./curl -u u:%s h\n", "wget.exe --user u:%s x\n", "x; curl.exe 'a\nb -u u:%s\n",
])
def test_exe_and_a_path_are_the_same_command_word(text):
    assert PW not in redact(text % PW)


def test_prose_stays_whole_beside_assignments_rule():
    body = "".join(f"line {i}\n" for i in range(500))
    for head in ["Please don't use curl here, it's slow\n", "the curl command's output\n", "we use curl and it's `fine\n"]:
        assert redact(head + body) == head + body
