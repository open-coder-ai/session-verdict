"""PR 11 review round 3, redaction leaks: continuations, bundled flags, long commands, curl -u shapes, quoted mysql -p, more options."""
import json
import multiprocessing
from pathlib import Path

import pytest
from test_review_b_redaction import _MB, _finishes

from session_verdict.text import redact

DATA = Path(__file__).parent.parent / "src" / "session_verdict" / "data"
PW = "hun" + "ter2" + "Zq"


def gone(text: str) -> None:
    """The password is not in the redacted text and something was redacted."""
    out = redact(text)
    assert PW not in out and "[REDACTED]" in out, out


# R1: a continuation, bundled flags, a long command

@pytest.mark.parametrize("command", [
    f"curl \\\n  -u alice:{PW} https://x",
    f"curl https://x \\\n  -u alice:{PW}",
    f"curl https://x \\\r\n  -u \\\n alice:{PW}",
    f"wget \\\n --user=alice \\\n --http-user=a \\\n -u alice:{PW} x",
    f"mysql -h db \\\n  -p{PW} app",
    f"mysql \\\n -u root \\\n -p'{PW}'",
    f"sshpass \\\n -p {PW} ssh host",
    f"docker login \\\n -u me \\\n -p {PW}",
    f"docker \\\n login -u me --password {PW}",
], ids=["curl_first", "curl_after_url", "curl_crlf_value", "wget", "mysql", "mysql_quoted", "sshpass", "docker", "docker_split"])
def test_a_secret_after_a_line_continuation_is_redacted(command):
    gone(command)


@pytest.mark.parametrize("command", [
    f"curl -sSu alice:{PW} https://x",
    f"curl -vu alice:{PW} https://x",
    f"curl -fsSLu alice:{PW} https://x",
    f"curl -sSualice:{PW} https://x",
    f"wget -qu alice:{PW} x",
    f"mysql -vp{PW} db",
    f"mysql -sNp{PW} db",
    f"sshpass -vp {PW} ssh host",
], ids=["curl_sSu", "curl_vu", "curl_fsSLu", "curl_attached", "wget_qu", "mysql_v", "mysql_sN", "sshpass_vp"])
def test_a_secret_after_bundled_short_flags_is_redacted(command):
    gone(command)


@pytest.mark.parametrize("tool", ["curl -u alice:{pw}", "mysql -p{pw}", "sshpass -p {pw}", "docker login -u me -p {pw}",
                                  "wget --user alice:{pw}", "redis-cli -a {pw}"])
@pytest.mark.parametrize("filler", [31, 200, 5000])
def test_a_secret_after_many_tokens_is_redacted(tool, filler):
    words = tool.split(" ")
    cut = 2 if words[0] == "docker" else 1
    fill = " ".join(f"--opt{i}" for i in range(filler))
    command = f"{' '.join(words[:cut])} {fill} {' '.join(words[cut:]).format(pw=PW)} tail"
    gone(command)


def test_a_flag_after_a_pipe_or_new_command_belongs_to_that_command():
    for text in [f"curl https://x | sort -u a:{PW}", f"curl https://x; docker run -u 1000:{PW}", "curl a && mysql -hdb",
                 "mysql db\nrun -p thing"]:
        assert redact(text) == text


# R2: curl user names that start with a digit or colon

@pytest.mark.parametrize("command", [f"curl -u 1000:{PW} x", f"curl -u 42user:{PW} x", f"curl -u :{PW} x", f"wget --user 7:{PW} x",
                                     f"http --proxy-user 9a:{PW} x"])
def test_a_curl_user_with_a_digit_or_empty_name_is_redacted(command):
    gone(command)


def test_user_flags_of_other_commands_are_untouched():
    for text in ["docker run -u 1000:1000 img", "sort -u a:b", "useradd -u 1000:100", "ps -u 1000:2 x", "git push -u origin:main"]:
        assert redact(text) == text


# R3: a quoted mysql -p value

@pytest.mark.parametrize("command", [f"mysql -u root -p'{PW}' db", f'mysql -u root -p"{PW}" db', f"mysqldump -p'{PW} x' db"])
def test_a_quoted_mysql_password_is_redacted(command):
    gone(command)


def test_mysql_options_that_are_not_passwords_are_untouched():
    for text in ["mysql -uapp -hdb -P3306 -e 'select 1'", "mysql -p db", "mysql -h db app", "mysql -sNe 'select 1'"]:
        assert redact(text) == text


# R4: cookie option, Token authorization, httpie auth, redis-cli

@pytest.mark.parametrize("command", [
    f"curl -b sid={PW} https://x",
    f"curl -sSb sid={PW} https://x",
    f"curl --cookie sid={PW} https://x",
    f"curl -b 'sid={PW}; a=b' https://x",
    f"curl -H 'Authorization: Token {PW}' https://x",
    f"Authorization: Token {PW}",
    f"http -a alice:{PW} example.org",
    f"http --auth alice:{PW} example.org",
    f"xh -a alice:{PW} example.org",
    f"redis-cli -a {PW} ping",
    f"redis-cli -h host -a '{PW}' ping",
    f"redis-cli --pass {PW} ping",
], ids=["b", "sSb", "cookie", "b_quoted", "H_token", "token", "http_a", "http_auth", "xh", "redis", "redis_quoted", "redis_pass"])
def test_more_secret_options_are_redacted(command):
    gone(command)


def test_a_cookie_jar_file_and_other_dash_a_flags_are_untouched():
    for text in ["curl -b cookies.txt https://x", "curl -a file", "http -a", "redis-cli -h host ping", "ls -a x:y", "git commit -a"]:
        assert redact(text) == text


# R5 (accepted limit, README Known limits): lower-case words after key: / pass: are not redacted

def test_a_short_lower_case_word_after_key_or_pass_is_not_redacted():
    assert redact("key: hunter") == "key: hunter" and redact("pass: letmein") == "pass: letmein"


# linear time: ten new shapes, per pattern and for redact as a whole

SHAPES = {
    "curl_run": "curl " * (_MB // 5),
    "curl_arg_run": "curl a " * (_MB // 7),
    "path_curl_run": "x/curl " * (_MB // 7),
    "subshell_curl_run": "$(curl " * (_MB // 7),
    "continuation_run": "curl \\\n" * (_MB // 7),
    "one_command_many_tokens": "curl " + "a " * (_MB // 2),
    "u_flag_run": "curl -u a:" * (_MB // 10),
    "mixed_commands_run": "http wget " * (_MB // 10),
    "one_long_token": "curl " + "a" * _MB,
    "backslash_tokens": "curl " + "\\a" * (_MB // 2),
    "quoted_curl_run": "\"curl " * (_MB // 6),
    "mysql_run": "mysql -h " * (_MB // 9),
    "docker_login_run": "docker login " * (_MB // 13),
    "redis_run": "redis-cli x " * (_MB // 11),
    "url_run": "curl http://x " * (_MB // 14),
}
COMMANDED = ["user_option", "mysql_password_attached", "sshpass_password", "login_password", "curl_cookie_option", "httpie_auth",
             "redis_password"]
PATTERNS = {p["name"]: p["pattern"] for p in json.loads((DATA / "redaction.json").read_text())["patterns"]}


@pytest.mark.parametrize("name", COMMANDED)
def test_each_command_pattern_is_linear_on_the_new_shapes(name):
    assert [s for s, text in SHAPES.items() if not _finishes(PATTERNS[name], text, 6.0)] == []


def _redact(text: str) -> None:
    """redact(text), run in a child process."""
    redact(text)


@pytest.mark.parametrize("name", list(SHAPES))
def test_redact_as_a_whole_is_linear_on_the_new_shapes(name):
    child = multiprocessing.get_context("fork").Process(target=_redact, args=(SHAPES[name],))
    child.start()
    child.join(30)
    alive = child.is_alive()
    if alive:
        child.terminate()
        child.join()
    assert not alive


def test_a_hundred_commands_each_with_its_own_secret_are_all_redacted():
    text = "\n".join(f"curl -sSu u{i}:{PW}{i} https://x/{i}" for i in range(2000))
    out = redact(text)
    assert PW not in out and out.count("[REDACTED]") == 2000
