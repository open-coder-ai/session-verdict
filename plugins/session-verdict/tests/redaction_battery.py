"""The secret battery (25 shapes of R9c, then the follow-up shapes) of review R9c: every sample is built from parts at test time, none is stored whole."""
import random

HEX32 = "0123456789abcdef" * 2
HEX64 = "0123456789abcdef" * 4

# name, parts of the secret, command text around it ({} is the secret)
SHAPES = [
    ("aws_access_key", ["AKIA", "IOSFODNN7EXAMPLE"], "{}"),
    ("github_token", ["ghp", "_", "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"], "{}"),
    ("github_fine_grained", ["github", "_pat_", "11AB2CD3E0abcdefGHIJKL_mnopqrstuvwxyz0123456789ABCDEF"], "{}"),
    ("slack_token", ["xox", "b-123456789012-abcdefABCDEF"], "{}"),
    ("stripe_key", ["sk_", "live_", "A1b2C3d4E5f6G7h8I9j0K1l2"], "{}"),
    ("openai_key", ["sk", "-", "proj1234567890abcdefghijklmnopqrstuv"], "{}"),
    ("google_key", ["AIza", "SyA-9_cdefGHIJKLMNOPQRSTUVWXYZ01234"], "{}"),
    ("jwt", ["eyJ", "hbGciOiJIUzI1NiJ9", ".", "eyJ", "zdWIiOiIxMjM0NTY3ODkwIn0", ".", "dBjftJeZ4CVPmB92K27uhbUJU1p1r_wW1gFWFOEjXk"], "{}"),
    ("pem_private_key", ["-----BEGIN ", "PRIVATE KEY-----\n", "MIIEvQIBADANBgkqhkiG9w0BAQEFAASC", "\n-----END ", "PRIVATE KEY-----"], "{}"),
    ("url_userinfo", ["s3cr3t", "pw9"], "postgres://app:{}@db.internal:5432/x"),
    ("aws_secret_bare", ["wJalrXUtnFEMI/K7MDENG", "/bPxRfiCYEXAMPLEKEY"], "{}"),
    ("aws_secret_plus", ["wJalrXUtnFEMI+K7MDENG", "+bPxRfiCYEXAMPLEKEY"], "{}"),
    ("azure_account_key", ["Qm9vS2V5MTIzNDU2Nzg5L2FiY2RlZkdISUpLTE1OT1BRUlNUVVZXWFlaMDEyMzQ1Njc4OSs4NzY1NDMyMTBhYmNkZWZnaGlqa2xtbg", "S5t6U7w=="], "DefaultEndpointsProtocol=https;AccountName=x;AccountKey={};EndpointSuffix=core.windows.net"),
    ("azure_sas_sig", ["Zm9vYmFyYmF6", "cXV4MTIzNDU2Nzg5MCUyQmFiYw%3D"], "https://x.blob.core.windows.net/c?sv=2020-08-04&sp=r&sig={}"),
    ("sendgrid_key", ["SG", ".", "abcdefghij0123456789AB", ".", "Zy9xWv8uTs7rQp6oNm5lKj4iHg3fEd2cBa1ZYXWVUTS"], "{}"),
    ("twilio_api_key", ["S", "K", HEX32], "{}"),
    ("twilio_account_sid", ["A", "C", HEX32], "{}"),
    ("heroku_uuid", ["8a4b1c2d-3e4f-4a5b-9c6d-", "7e8f9a0b1c2d"], "heroku auth token {}"),
    ("npm_auth", ["dXNlcjpwYXNzd29yZDEyMzQ1Ng", "=="], "//registry.example.com/:_auth={}"),
    ("digitalocean_token", ["dop", "_v1_", HEX64], "{}"),
    ("pypi_token", ["pypi", "-", "AgEIcHlwaS5vcmc" + "CJGFiY2RlZjAxMjM0NTY3ODlhYmNkZWYwMTIzNDU2Nzg5YWJjZGVmMDEyMzQ1Njc4OWFiY2RlZjAx"], "{}"),
    ("mailgun_key", ["key", "-", HEX32], "{}"),
    ("shopify_token", ["shp", "at_", HEX32], "{}"),
    ("telegram_bot_token", ["123456789", ":", "AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsawX"], "{}"),
    ("base64_key_body", ["kJ8f2Qx1Zp0RtYw3uV7nBcD4eGhMiSa6", "LoXy9Tz5AbCd"], "{}"),
]
assert len(SHAPES) == 25

ALNUM = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
URL64 = ALNUM + "-_"
LOWHEX = "0123456789abcdef"
UPPER36 = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"


def body(seed: str, n: int, alphabet: str = ALNUM) -> str:
    """n characters of alphabet picked deterministically from seed."""
    rng = random.Random(seed)
    return "".join(rng.choice(alphabet) for _ in range(n))


# the R9c follow-up shapes: a bot id in a URL, a body with - and _, and well-known prefixed vendor tokens
EXTRA = [
    ("telegram_bot_in_url", ["123456789", ":", "AAHdq-Tcv_CH1vGWJxfSeofSAs0K5PALDs-"], "https://api.telegram.org/bot{}/getMe"),
    ("telegram_bare_inner_dash", ["987654321", ":", "AAFdq-Tcv_CH1vGWJxfSeofSAs0K5PALDsa"], "{}"),
    ("huggingface_token", ["hf", "_", body("hf", 34)], "{}"),
    ("databricks_token", ["dap", "i", body("db", 32, LOWHEX), "-2"], "{}"),
    ("discord_webhook", ["https://discord.com/api/web", "hooks/", "112233445566778899", "/", body("dw", 68, URL64)], "{}"),
    ("discord_bot_token", ["M", body("d1", 23, URL64), ".", body("d2", 6, URL64), ".", body("d3", 27, URL64)], "{}"),
    ("square_token", ["sq0", "atp-", body("sq", 22, URL64)], "{}"),
    ("notion_secret", ["sec", "ret_", body("n1", 43)], "{}"),
    ("notion_ntn", ["n", "tn_", body("n2", 46)], "{}"),
    ("atlassian_token", ["ATA", "TT", body("at", 60, URL64 + "=")], "{}"),
    ("docker_pat", ["dckr", "_pat_", body("dk", 27, URL64)], "{}"),
    ("vault_service", ["hv", "s.", body("v1", 24, URL64)], "{}"),
    ("vault_legacy_after_label", ["s.", body("v2", 24)], "VAULT_TOKEN {}"),
    ("terraform_token", [body("t1", 14), ".atlas", "v1.", body("t2", 64, URL64 + "=")], "{}"),
    ("age_secret_key", ["AGE-SECRET", "-KEY-1", body("ag", 58, UPPER36)], "{}"),
    ("fcm_server_key", ["AAAA", body("f1", 7, URL64), ":AP", "A91b", body("f2", 120, URL64)], "{}"),
    ("newrelic_key", ["NR", "AK-", body("nr", 27, UPPER36)], "{}"),
    ("mapbox_secret", ["s", "k.", "eyJ", body("m1", 40, URL64), ".", body("m2", 22, URL64)], "{}"),
    ("mapbox_public", ["p", "k.", "eyJ", body("m3", 40, URL64), ".", body("m4", 22, URL64)], "{}"),
    ("slack_webhook", ["https://hooks.slack.com/", "services/", "T0123ABCD", "/", "B0456EFGH", "/", body("sw", 24)], "{}"),
]
ALL = SHAPES + EXTRA



def secret_of(shape) -> str:
    """The secret itself, built from its parts."""
    return "".join(shape[1])


def text_of(shape) -> str:
    """The text a shape sits in."""
    return shape[2].replace("{}", secret_of(shape))


def leaked(shape, output: str) -> bool:
    """Whether any 24-character run of the secret (or all of a shorter one) shows in output."""
    s = secret_of(shape).replace("\n", "")
    out = output.replace("\n", "")
    if len(s) <= 24:
        return s in out
    return any(s[i:i + 24] in out for i in range(0, len(s) - 23, 8)) or s[-24:] in out
