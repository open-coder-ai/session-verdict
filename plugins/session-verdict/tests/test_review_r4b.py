"""PR 11 review round 4 S-B: a second credential in one command, and more shapes of one."""
import pytest

from session_verdict.text import redact

A = "hun" + "ter2" + "Zq"
B = "oth" + "er9" + "Xy"


def gone(text: str, *secrets: str) -> None:
    """No secret is in the redacted text and something was redacted."""
    out = redact(text)
    assert not any(s in out for s in secrets) and "[REDACTED]" in out, out


@pytest.mark.parametrize("command", [
    f"curl -u a:{A} https://x --next -u b:{B} https://y",
    f"curl --user a:{A} --user b:{B} https://x",
    f"curl -u a:{A} https://x -u b:{B} https://x",
    f"curl -sSu a:{A} https://x \\\n  -u b:{B}",
    f"wget --user a:{A} x --proxy-user b:{B} y",
    f"http -a a:{A} x -a b:{B}",
    f"curl -b s={A} x -b t={B} y",
    f"sshpass -p {A} ssh h sshpass -p {B} x",
    f"mysql -p{A} -h x -p{B}",
    f"redis-cli -a {A} ping -a {B}",
    f"docker login -u me -p {A} --password {B}",
], ids=["next", "user_user", "after_url", "continuation", "wget_proxy", "http", "cookie", "sshpass", "mysql", "redis", "docker"])
def test_every_credential_of_one_command_is_redacted(command):
    gone(command, A, B)


@pytest.mark.parametrize("command", [
    f"wget --http-password {A} https://x",
    f"wget --proxy-password {A} https://x",
    f"wget --http-password={A} https://x",
    f"curl --oauth2-bearer {A} https://x",
    f"curl --oauth2-bearer={A} https://x",
    f"curl -u alice:'{A}' https://x",
    f'curl -u alice:"{A}" https://x',
    f'curl -u alice:{A[:3]}"{A[3:]}" https://x',
    f"curl -u alice:{A[:3]}'{A[3:]}' https://x",
    f"SSHPASS={A} sshpass -e ssh host",
    f"export SSHPASS='{A}'",
    f"http -A bearer -a {A} example.org",
    f"http --auth-type bearer --auth {A} example.org",
    f"docker login -u me docker -p {A}",
    f"docker login registry.example docker -p {A}",
], ids=["http_password", "proxy_password", "http_password_eq", "oauth2", "oauth2_eq", "quoted", "dquoted", "mixed_dq", "mixed_sq",
        "sshpass_env", "sshpass_export", "http_bearer", "http_auth_type", "docker_word", "docker_word_registry"])
def test_more_credential_shapes_are_redacted(command):
    gone(command, A, A[3:])


def test_what_the_new_shapes_must_leave_alone_is_untouched():
    for text in ["http --auth-type bearer example.org", "http -A bearer example.org", "http -a", "wget --http-user alice x",
                 "docker login -u me docker", "docker run -p 8080:80 img", "curl -u", "SSHPASS_FILE=/x sshpass -f x ssh h",
                 "docker login docker run x", "curl --oauth2-bearer"]:
        assert redact(text) == text, text


def test_a_secret_after_a_hundred_thousand_flags_is_found_in_linear_time():
    import time
    text = "curl " + "-u a:" + A + " x " * 1 + "-u a:" + A + " " + "-H x " * 200_000
    start = time.perf_counter()
    out = redact(text)
    assert A not in out and time.perf_counter() - start < 10.0


def test_a_command_with_many_credential_flags_is_linear():
    import time
    text = "curl " + ("-u a:" + A + " ") * 6_000  # 18,000 words: under the scan cap, every flag redacted
    start = time.perf_counter()
    out = redact(text)
    assert A not in out and out.count("[REDACTED]") == 6_000 and time.perf_counter() - start < 10.0
    text = "curl " + ("-u a:" + A + " ") * 100_000  # over the cap: the whole command is replaced
    start = time.perf_counter()
    out = redact(text)
    assert A not in out and "[REDACTED: command too long to scan]" in out and time.perf_counter() - start < 10.0
