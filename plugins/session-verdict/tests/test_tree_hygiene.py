"""Tree hygiene scan over `git ls-files` (skipped only without a git checkout, e.g. an sdist): private names, session links, model names, local paths."""
import hashlib
import json
import re
import subprocess
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent.parent
NAMES = json.loads((HERE / "hygiene_names.json").read_text(encoding="utf-8"))["names"]
DIGESTS = {n["sha256"] for n in NAMES}
LENGTHS = {n["length"] for n in NAMES}
RUN = re.compile(r"[a-z0-9-]+")
# patterns are built from parts so that this file does not match itself
LINK = re.compile("claude" + r"\.ai/" + "code/|session" + "_01" + "[A-Za-z0-9]{10,}")
_FAMILY = "|".join(("op" + "us", "son" + "net", "hai" + "ku", "fa" + "ble"))
MODEL = re.compile(r"\bclaude[ -]?(?:" + _FAMILY + r")\b", re.IGNORECASE)
LOCAL_PATH = re.compile("|".join((
    "/ho" + r"me/[^/\s`'\"]+/", "/Us" + r"ers/[^/\s`'\"]+/", "/ro" + "ot/", "/tm" + "p/claude-", "C:" + r"\\Us" + r"ers\\")))
_token_cache: dict[str, str | None] = {}


def private_name(token: str) -> str | None:
    """The digest prefix when a lower-case token is one of the private names, else None."""
    if token not in _token_cache:
        digest = hashlib.sha256(token.encode()).hexdigest() if len(token) in LENGTHS else ""
        _token_cache[token] = digest[:12] if digest in DIGESTS else None
    return _token_cache[token]


def name_hits(line: str) -> list[str]:
    """Digest prefixes of private names in a line, found by hashing hyphen-bounded runs of 1 to 3 parts."""
    found = []
    for run in RUN.findall(line.lower()):
        parts = run.split("-")
        for start in range(len(parts)):
            for end in range(start + 1, min(start + 3, len(parts)) + 1):
                prefix = private_name("-".join(parts[start:end]))
                if prefix:
                    found.append(prefix)
    return found


def scan_text(name: str, text: str) -> list[tuple[str, int, str]]:
    """Each hit in a text as (file, line number, kind and detail); a name is shown by digest prefix only."""
    hits = []
    for number, line in enumerate(text.splitlines(), 1):
        hits += [(name, number, f"private name sha256:{p}") for p in name_hits(line)]
        for kind, pattern in (("session link or id", LINK), ("model name", MODEL), ("local path", LOCAL_PATH)):
            if pattern.search(line):
                hits.append((name, number, kind))
    return hits


def scan_files(root: Path, names: list[str]) -> list[tuple[str, int, str]]:
    """Scan the text files among names under root; binary or unreadable files are skipped."""
    hits = []
    for name in names:
        path = root / name
        try:
            data = path.read_bytes()
            if b"\0" in data:
                continue
            text = data.decode("utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        hits += scan_text(name, text)
    return hits


def tracked(root: Path) -> list[str]:
    """The tracked file names, or skip the test when root is no git checkout."""
    try:
        done = subprocess.run(["git", "-C", str(root), "ls-files", "-z"], stdin=subprocess.DEVNULL,
                              capture_output=True, timeout=60, check=True)
    except (OSError, subprocess.SubprocessError):
        pytest.skip("no git checkout (an sdist)")
    return [n for n in done.stdout.decode("utf-8").split("\0") if n]


def test_tracked_tree_is_clean():
    hits = scan_files(REPO, tracked(REPO))
    kinds = {}
    for _, _, kind in hits:
        kinds[kind.split(" sha256")[0]] = kinds.get(kind.split(" sha256")[0], 0) + 1
    assert hits == [], f"{len(hits)} hits by kind {kinds}: " + "; ".join(f"{f}:{n}: {k}" for f, n, k in hits)


def rev(*parts: str) -> str:
    """Rebuild a string from reversed parts."""
    return "".join(p[::-1] for p in parts)


def private_samples() -> list[str]:
    """The four private names, rebuilt from reversed parts."""
    return [rev("nalp-gro"), rev("troper-txetnoc"), rev("pool-gnireenigne"), rev("golatac-kcohc")]


@pytest.mark.parametrize("index", range(4))
def test_each_private_name_is_found_in_any_form(index):
    name = private_samples()[index]
    for text in (name, name.upper(), f"x/{name}`", f"a-{name}-b", f"owner/{name} and more", f"see {name.title()}."):
        hits = scan_text("f.md", text)
        assert len(hits) == 1 and hits[0][2].startswith("private name sha256:"), text
        assert name not in hits[0][2]


def test_private_names_are_not_confused_with_their_parts():
    first, second = rev("nalp-gro").split("-")
    for text in (first, second, f"{first} {second}", f"{first}-x-{second}", "report", "context", "catalog", "the engineering loop"):
        assert scan_text("f.md", text) == [], text


def test_hits_name_file_line_and_kind():
    text = "fine\n" + rev("nalp-gro") + "\n"
    ((name, number, kind),) = scan_text("docs/x.md", text)
    assert (name, number) == ("docs/x.md", 2) and kind.startswith("private name sha256:")


def test_session_links_and_ids_are_found():
    link = "claude" + ".ai/" + "code/x"
    ident = "session" + "_01" + "A" * 10
    assert [h[2] for h in scan_text("f", link)] == ["session link or id"]
    assert [h[2] for h in scan_text("f", "id " + ident)] == ["session link or id"]
    assert scan_text("f", "session" + "_01" + "A" * 9) == []
    assert scan_text("f", "claude" + ".ai/" + "code") == []


def test_model_names_are_found_but_the_product_is_not():
    for family in ("op" + "us", "son" + "net", "hai" + "ku", "fa" + "ble"):
        for join in (" ", "-", ""):
            assert [h[2] for h in scan_text("f", f"Claude{join}{family.title()} 4")] == ["model name"]
        assert [h[2] for h in scan_text("f", f"claude-{family}-4-5")] == ["model name"]
    for text in ("Claude Code", "claude code plugin", "an opusculum", "the Claude API"):
        assert scan_text("f", text) == [], text


def test_local_paths_are_found():
    for path in ("/ho" + "me/ann/work", "/Us" + "ers/ann/work", "/ro" + "ot/.x", "/tm" + "p/claude-0/s", "C:" + "\\Us" + "ers\\ann"):
        assert [h[2] for h in scan_text("f", path)] == ["local path"], path
    for text in ("`/ho" + "me/`", "/srv/x/work", "/tm" + "p/x", "/ho" + "me"):
        assert scan_text("f", text) == [], text


def test_scan_files_skips_binary_and_reports_every_kind(tmp_path):
    (tmp_path / "bin.dat").write_bytes(b"\0" + rev("nalp-gro").encode())
    (tmp_path / "a.md").write_text(rev("nalp-gro") + "\n/ro" + "ot/x\n", encoding="utf-8")
    hits = scan_files(tmp_path, ["bin.dat", "a.md", "missing.md"])
    assert [(f, n) for f, n, _ in hits] == [("a.md", 1), ("a.md", 2)]


def test_no_git_checkout_skips(tmp_path):
    with pytest.raises(pytest.skip.Exception):
        tracked(tmp_path)
