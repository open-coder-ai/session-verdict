"""SV-FIX-TEXT, redaction (review SV-CL M6): the secret shapes that were left in the clear, and what must stay."""
import random
import string
import time

import pytest

from session_verdict.text import redact

HEX64 = "0123456789abcdef" * 4
BODY = "MIIEowIBAAKCAQEAabcdefgh"

LEAKS = [
    ("url_password_with_slash", "postgresql://admin:s3cr/et99@db.example.com:5432/app", "s3cr/et99"),
    ("url_password_with_two_slashes", "https://u:a/b/c@host/x", "a/b/c"),
    ("pem_spaced", f"----- BEGIN RSA PRIVATE KEY -----\n{BODY}\n----- END RSA PRIVATE KEY -----", BODY),
    ("pem_lower_case", f"-----begin private key-----\n{BODY}\n-----end private key-----", BODY),
    ("pgp_block", "-----BEGIN PGP PRIVATE KEY BLOCK-----\nVersion: x\n\nlQdGBF9wXyz\n=abcd\n-----END PGP PRIVATE KEY BLOCK-----",
     "lQdGBF9wXyz"),
    ("pgp_block_no_end", "-----BEGIN PGP PRIVATE KEY BLOCK-----\n\nlQdGBF9wXyz", "lQdGBF9wXyz"),
    ("goog_signature", "https://storage.googleapis.com/b/o?X-Goog-Signature=" + HEX64, HEX64),
    ("amz_signature", "https://b.s3.amazonaws.com/o?X-Amz-Algorithm=a&X-Amz-Signature=" + HEX64 + "&X-Amz-Expires=9", HEX64),
    ("v2_signature", "https://b.s3.amazonaws.com/o?Expires=1&Signature=AbCdEf%2Bgh12345678", "AbCdEf%2Bgh12345678"),
    ("json_credential", '{"credential": "Zq9xL2mN8pR4tV6w"}', "Zq9xL2mN8pR4tV6w"),
    ("credentials_assignment", "credentials = Zq9xL2mN8pR4tV6w", "Zq9xL2mN8pR4tV6w"),
    ("env_password_then_space", "DB_PASSWORD hunter2secret", "hunter2secret"),
    ("env_secret_then_space", "export APP_SECRET hunter2secret", "hunter2secret"),
    ("env_token_then_space", "GH_TOKEN hunter2secret", "hunter2secret"),
    ("env_token_then_quoted", 'GH_TOKEN "hunter 2 secret"', "hunter 2 secret"),
    ("fullwidth_colon", "password：hunter2secret", "hunter2secret"),
    ("fullwidth_equals", "api_key＝hunter2secret", "hunter2secret"),
    ("with_token", "gh auth login --with-token abcdefghij0123456789", "abcdefghij0123456789"),
    ("with_token_equals", "tool --with-token=abcdefghij0123456789", "abcdefghij0123456789"),
    ("gitlab_runner", "glrt-abcdefghijklmnopqrst", "glrt-abcdefghijklmnopqrst"),
    ("wrapped_with_indent", "ghp_" + "a" * 20 + "\n    " + "b" * 20, "b" * 20),
    ("wrapped_with_tab", "ghp_" + "a" * 20 + "\n\t" + "b" * 20, "b" * 20),
    ("wrapped_json_escaped_newline", "ghp_" + "a" * 20 + "\\n" + "b" * 20, "b" * 20),
    ("wrapped_json_escaped_crlf", "ghp_" + "a" * 20 + "\\r\\n" + "b" * 20, "b" * 20),
    ("wrapped_backslash_indent", "ghp_" + "a" * 20 + "\\\n   " + "b" * 20, "b" * 20),
]


@pytest.mark.parametrize(("name", "text", "secret"), LEAKS, ids=[x[0] for x in LEAKS])
def test_the_secret_is_redacted(name, text, secret):
    out = redact(f"before {text} after")
    assert secret not in out
    assert "[REDACTED]" in out


def test_a_url_password_keeps_the_user_and_host():
    assert redact("postgresql://admin:s3cr/et99@db.example.com:5432/app") == "postgresql://admin:[REDACTED]@db.example.com:5432/app"


@pytest.mark.parametrize("text", [
    "https://example.com/a:b/c@d",
    "see https://example.com/docs and then email a@b.example",
    "the credential store is empty",
    "credentials are stored in the keychain",
    "DB_PASSWORD is required",
    "set GH_TOKEN to your token",
    "GH_TOKEN",
    "GH_TOKEN=[REDACTED]",
    "gh auth login --with-token < token.txt",
    "gh auth login --with-token",
    "the signature of the function is f(x)",
    "?Signature",
    "-----BEGIN CERTIFICATE-----\nabc\n-----END CERTIFICATE-----",
    "ghp_" + "a" * 20 + "\n\n" + "b" * 20 + " ok",
    "a path C:\\new\\folder and a note",
])
def test_ordinary_text_is_left_alone(text):
    assert redact(text) == text


def test_a_public_key_block_is_not_a_private_key():
    text = "-----BEGIN PGP PUBLIC KEY BLOCK-----\nmQENBF9w\n-----END PGP PUBLIC KEY BLOCK-----"
    assert redact(text) == text


def test_fifty_pgp_blocks_leave_no_body_line():
    rng = random.Random(7)
    alphabet = string.ascii_letters + string.digits + "+/"
    lines_all, blocks = [], []
    for _ in range(50):
        lines = ["".join(rng.choice(alphabet) for _ in range(64)) for _ in range(20)]
        lines_all += lines
        blocks.append("-----BEGIN PGP PRIVATE KEY BLOCK-----\n\n" + "\n".join(lines) + "\n=ab12\n-----END PGP PRIVATE KEY BLOCK-----")
    out = redact("\n".join(blocks))
    assert [line for line in lines_all if line in out] == []


@pytest.mark.parametrize("shape", [
    "-----" * 200_000, "----- BEGIN " * 80_000, "-----" + " " * 999_990, "-----begin " * 90_000,
    "://a:" * 200_000, "://a:b/" * 140_000, "X-Amz-Signature=" * 62_000, "&Signature=" * 90_000,
    "A_TOKEN " * 125_000, "A_PASSWORD " * 90_000, "--with-token " * 77_000, "credentials:" * 83_000,
    "echo " * 200_000, "echo a | " * 110_000, "echo -n " * 125_000, "echo a | gh auth login " * 40_000, "a_token " * 125_000,
    "\\n" * 500_000, "\\n    " * 160_000, "\n  " * 330_000, ("ghp_" + "a" * 40 + "\n ") * 21_000, "password: a " * 83_000,
])
def test_the_new_patterns_stay_bounded_on_a_megabyte(shape):
    start = time.perf_counter()
    redact(shape)
    assert time.perf_counter() - start < 10, shape[:12]


# ------------------------------------------------------------------------------------ review round 1

@pytest.mark.parametrize("text", [
    "http://localhost:5173/@vite/client", "https://registry.npmjs.org:443/@types/node",
    "registry.npmjs.org:443/@types/node", "https://x.example/p?email=a@b.com", "http://host:80/p?email=a@b.com",
    "the AUTH_TOKEN header is set", "the GITHUB_TOKEN variable", "GITHUB_TOKEN is required",
])
def test_a_port_a_path_or_an_email_is_not_userinfo_and_a_prose_word_is_not_a_value(text):
    assert redact(text) == text


def test_an_env_assignment_with_spaces_is_redacted_once():
    assert redact("GITHUB_TOKEN = x1234567") == "GITHUB_TOKEN = [REDACTED]"
    assert redact("GITHUB_TOKEN: x1234567") == "GITHUB_TOKEN: [REDACTED]"


@pytest.mark.parametrize(("text", "secret"), [
    ('{"X-Amz-Signature":"' + HEX64 + '"}', HEX64),
    ('{"X-Goog-Signature": "' + HEX64 + '"}', HEX64),
    ("X-Amz-Signature: " + HEX64, HEX64),
    ('postgres://u:se"cret@host/db', 'se"cret'),
    ("postgres://u:se'cret@host/db", "se'cret"),
])
def test_a_signature_in_json_or_a_header_and_a_quote_in_a_url_password_are_redacted(text, secret):
    assert secret not in redact(text)


@pytest.mark.parametrize(("text", "secret"), [
    ("db_password hunter2secret", "hunter2secret"),
    ("app_secret hunter2secret", "hunter2secret"),
    ("echo hunter2secret | gh auth login --with-token", "hunter2secret"),
    ("printf '%s' hunter2secret | gh auth login --hostname h --with-token", "hunter2secret"),
    ("echo -n abcdefghij0123456789 | gh auth login --with-token", "abcdefghij0123456789"),
])
def test_a_lowercase_env_name_and_a_piped_token_are_redacted(text, secret):
    assert secret not in redact(text)


@pytest.mark.parametrize("text", ["the db_password is set", "echo hello | gh auth status", "password reset flow",
                                  "echo hi | cat", "gh auth login --with-token < token.txt"])
def test_prose_and_other_pipes_stay(text):
    assert redact(text) == text
