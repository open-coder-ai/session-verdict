"""PR 11 review round 5 S2: more credential shapes (escaped space, docker global flags, bundled -up, long secret flags)."""
import time

import pytest

from session_verdict.text import redact

PW = "hun" + "ter2" + "Zq"


@pytest.mark.parametrize("command", [
    f"curl -u a:b\\ {PW} https://x",
    f"curl -u a\\ b:c\\ {PW} https://x",
    f"docker --config d login -u me -p {PW}",
    f"docker -D login -u me -p {PW}",
    f"docker -H tcp://h --tlsverify login --username me --password {PW}",
    f"docker login -up {PW}",
    f"docker login -u me -sp {PW}",
    f"podman -D login -up {PW}",
    f"app --client-secret {PW} run",
    f"app --access-token {PW} run",
    f"app --refresh-token {PW}",
    f"gh --private-token {PW}",
], ids=["escaped_space", "escaped_name", "config", "global_flag", "global_flags_long", "bundled", "bundled_two", "podman",
        "client_secret", "access_token", "refresh_token", "private_token"])
def test_the_new_credential_shapes_are_redacted(command):
    out = redact(command)
    assert PW not in out and PW[3:] not in out and "[REDACTED]" in out, out


@pytest.mark.parametrize("text", [
    "docker run --name login -p 8080:80 img", "docker -D run -p 80:80 login", "docker login -u me --password-stdin",
    "psql --no-password db", "docker ps -p 80", "curl -u", "docker -D", "app --client-id abc run"])
def test_what_the_new_shapes_must_leave_alone_is_untouched(text):
    assert redact(text) == text


@pytest.mark.parametrize("unit", ["docker -D ", "docker -D x ", "docker login -u ", "docker -", "curl -u a:\\ ", "curl -u \\", "--client-"])
def test_the_new_patterns_are_linear_on_a_megabyte(unit):
    text = unit * (1_000_000 // len(unit))
    start = time.perf_counter()
    redact(text)
    assert time.perf_counter() - start < 10
