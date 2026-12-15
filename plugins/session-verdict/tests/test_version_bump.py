"""A pull request that changes shipped plugin files must raise the plugin version above its base's.

Shipped files are the ones that change what an installed copy runs: src/, skills/, hooks/, scripts/, every manifest
and pyproject.toml, all under plugins/session-verdict/. Tests, tools/ (CI helpers) and docs do not count.

Why: a desktop client caches an installed plugin under its version folder, so changed code with an unchanged version
can leave clients running stale code. A version bump is not a tag or a release.

On a pull request the check compares HEAD (the merge commit the checkout holds) with that commit's first parent, read
from the commit object. Elsewhere it compares HEAD with the merge base with origin/main. With no base available it
skips outside a pull request, and says why.
"""
import json
import os
import re
import subprocess
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parent.parent
SUBDIR = "plugins/session-verdict"
MANIFEST = ".claude-plugin/plugin.json"
SHIPPED = ("src/", "skills/", "hooks/", "scripts/", ".claude-plugin/", ".codex-plugin/", ".cursor-plugin/",
           ".devin-plugin/", ".factory-plugin/", "kimi.plugin.json", "pyproject.toml")
GIT_ID = ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]


def git(repo, *args, check=True):
    out = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=120, check=False,
                         stdin=subprocess.DEVNULL)
    if check and out.returncode:
        raise RuntimeError(f"git {' '.join(args)}: {out.stderr.strip()}")
    return out


def parse_version(text):
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", text.strip())
    assert match, f"not a MAJOR.MINOR.PATCH version: {text!r}"
    return tuple(int(part) for part in match.groups())


def version_at(repo, rev):
    shown = git(repo, "show", f"{rev}:{SUBDIR}/{MANIFEST}")
    return json.loads(shown.stdout)["version"]


def check_bump(repo, base):
    """None when fine, else the reason. `base` is the merge base commit; HEAD is compared with it."""
    changed = git(repo, "diff", "--name-only", base, "HEAD", "--", *[f"{SUBDIR}/{p}" for p in SHIPPED]).stdout.split()
    if not changed:
        return None
    old, new = version_at(repo, base), version_at(repo, "HEAD")
    if parse_version(new) > parse_version(old):
        return None
    shown = ", ".join(changed[:5]) + (f" and {len(changed) - 5} more" if len(changed) > 5 else "")
    return (f"{len(changed)} shipped file(s) under {SUBDIR}/ changed ({shown}) but the version is {new}, "
            f"not higher than the base's {old}: raise it in every manifest")


# ---- the rule, on throwaway repositories ----

def commit_all(repo, message):
    git(repo, "add", "-A")
    git(repo, *GIT_ID, "commit", "-q", "-m", message)


def make_repo(tmp_path, version="0.1.0"):
    repo = tmp_path / "repo"
    (repo / SUBDIR / ".claude-plugin").mkdir(parents=True)
    (repo / SUBDIR / MANIFEST).write_text(json.dumps({"name": "session-verdict", "version": version}), "utf-8")
    (repo / SUBDIR / "src").mkdir()
    (repo / SUBDIR / "src" / "code.py").write_text("x = 1\n", "utf-8")
    (repo / "README.md").write_text("readme\n", "utf-8")
    git(repo, "init", "-q")
    commit_all(repo, "base")
    return repo, git(repo, "rev-parse", "HEAD").stdout.strip()


def set_version(repo, version):
    path = repo / SUBDIR / MANIFEST
    path.write_text(json.dumps({"name": "session-verdict", "version": version}), "utf-8")


def test_changed_files_with_the_same_version_are_refused(tmp_path):
    repo, base = make_repo(tmp_path)
    (repo / SUBDIR / "src" / "code.py").write_text("x = 2\n", "utf-8")
    commit_all(repo, "change")
    reason = check_bump(repo, base)
    assert reason and "code.py" in reason and "0.1.0" in reason


def test_changed_files_with_a_lower_version_are_refused(tmp_path):
    repo, base = make_repo(tmp_path, "0.2.0")
    (repo / SUBDIR / "src" / "code.py").write_text("x = 2\n", "utf-8")
    set_version(repo, "0.1.9")
    commit_all(repo, "change")
    assert check_bump(repo, base)


def test_changed_files_with_a_higher_version_pass(tmp_path):
    repo, base = make_repo(tmp_path)
    (repo / SUBDIR / "src" / "code.py").write_text("x = 2\n", "utf-8")
    set_version(repo, "0.2.0")
    commit_all(repo, "change and bump")
    assert check_bump(repo, base) is None


def test_versions_compare_as_numbers_not_text(tmp_path):
    repo, base = make_repo(tmp_path, "0.9.0")
    (repo / SUBDIR / "src" / "code.py").write_text("x = 2\n", "utf-8")
    set_version(repo, "0.10.0")
    commit_all(repo, "change and bump")
    assert check_bump(repo, base) is None


@pytest.mark.parametrize("path", ["tests/test_x.py", "tools/test_times.json", "tools/build.py", "docs/note.md"])
def test_a_change_to_tests_tools_or_docs_needs_no_bump(tmp_path, path):
    repo, base = make_repo(tmp_path)
    target = repo / SUBDIR / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("y = 1\n", "utf-8")
    commit_all(repo, "not shipped")
    assert check_bump(repo, base) is None


@pytest.mark.parametrize("path", ["src/session_verdict/mod.py", "skills/session-verdict/SKILL.md", "hooks/hooks.json",
                                  "scripts/session-verdict", "pyproject.toml", "kimi.plugin.json",
                                  ".codex-plugin/plugin.json", ".cursor-plugin/plugin.json",
                                  ".devin-plugin/plugin.json", ".factory-plugin/plugin.json"])
def test_a_change_to_a_shipped_file_needs_a_bump(tmp_path, path):
    repo, base = make_repo(tmp_path)
    target = repo / SUBDIR / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("y = 1\n", "utf-8")
    commit_all(repo, "shipped")
    reason = check_bump(repo, base)
    assert reason and Path(path).name in reason
    set_version(repo, "0.1.1")
    commit_all(repo, "bump")
    assert check_bump(repo, base) is None


def test_no_change_under_the_plugin_needs_no_bump(tmp_path):
    repo, base = make_repo(tmp_path)
    (repo / "README.md").write_text("other\n", "utf-8")
    commit_all(repo, "docs only")
    assert check_bump(repo, base) is None


def test_a_bump_alone_passes_and_an_unchanged_head_needs_none(tmp_path):
    repo, base = make_repo(tmp_path)
    assert check_bump(repo, base) is None
    set_version(repo, "0.1.1")
    commit_all(repo, "bump")
    assert check_bump(repo, base) is None


# ---- the check on this repository ----

def fetch(repo, *refspec):
    return git(repo, "fetch", "--no-tags", "--depth=1", "origin", *refspec, check=False).returncode == 0


def commit_parents(repo, rev="HEAD"):
    """The parent shas named in the commit object. Read from the object, so a shallow checkout still shows them."""
    shown = git(repo, "cat-file", "-p", rev, check=False)
    parents = []
    for line in shown.stdout.splitlines():
        if not line:
            break  # end of the header
        if line.startswith("parent "):
            parents.append(line.split()[1])
    return parents


def find_base(repo):
    """(base commit, None), or (None, the reason there is no base to compare with).

    On a pull request the checkout IS the merge commit: its first parent is the base branch tip it was merged
    with. That parent is read from the commit object and fetched by sha; no moving ref (refs/pull/N/merge, the
    base branch) is fetched, so a push while the jobs run cannot change what is compared.
    """
    event = os.environ.get("GITHUB_EVENT_NAME", "")
    if event and event != "pull_request":
        return None, f"not a pull request (event {event})"
    if event == "pull_request":
        parents = commit_parents(repo)
        if len(parents) < 2:
            return None, "pull request checkout is not a merge commit (expected the pull request merge commit)"
        base = parents[0]
        if git(repo, "cat-file", "-e", f"{base}^{{commit}}", check=False).returncode and not fetch(repo, base):
            return None, f"could not fetch the base commit {base} from origin"
        return base, None
    tip = git(repo, "rev-parse", "--verify", "-q", "origin/main", check=False).stdout.strip()
    if not tip:
        return None, "no origin/main to compare with"
    merged = git(repo, "merge-base", "HEAD", tip, check=False)
    if merged.returncode or not merged.stdout.strip():
        return None, "no merge base found with the base branch (shallow or unrelated history)"
    return merged.stdout.strip(), None


def must_run():
    """On a pull request in GitHub Actions the check may not skip: a gap there would let a stale version through."""
    return os.environ.get("GITHUB_ACTIONS") == "true" and (
        os.environ.get("GITHUB_EVENT_NAME") == "pull_request" or bool(os.environ.get("GITHUB_BASE_REF")))


def test_changed_plugin_files_come_with_a_higher_version(capsys):
    def unavailable(why):
        if must_run():
            pytest.fail(f"version bump check cannot run on a pull request: {why}")
        pytest.skip(f"no base to compare with: {why}")

    top = git(PLUGIN, "rev-parse", "--show-toplevel", check=False)
    if top.returncode:
        unavailable("not inside a git checkout")
    repo = Path(top.stdout.strip())
    if not (repo / SUBDIR / MANIFEST).is_file():
        unavailable(f"{SUBDIR} is not at the top of this checkout")
    base, why = find_base(repo)
    if base is None:
        unavailable(why)
    reason = check_bump(repo, base)
    with capsys.disabled():  # one line in the log of a -q run, so a run is visible
        print(f"\nversion-bump check ran: base {base}, head {git(repo, 'rev-parse', 'HEAD').stdout.strip()}, "
              f"{'ok' if reason is None else 'REFUSED'}")
    assert reason is None, reason


# ---- a push during CI must not change the base ----

def test_a_pull_request_merge_commit_is_compared_with_its_first_parent_after_the_ref_moved(tmp_path, monkeypatch):
    origin = tmp_path / "origin"
    origin.mkdir()
    git(origin, "init", "-q", "-b", "main")
    git(origin, "config", "uploadpack.allowAnySHA1InWant", "true")
    (origin / SUBDIR / ".claude-plugin").mkdir(parents=True)
    (origin / SUBDIR / MANIFEST).write_text(json.dumps({"version": "0.1.0"}), "utf-8")
    (origin / SUBDIR / "src").mkdir()
    (origin / SUBDIR / "src" / "code.py").write_text("x = 1\n", "utf-8")
    commit_all(origin, "base")
    base = git(origin, "rev-parse", "HEAD").stdout.strip()
    git(origin, "checkout", "-q", "-b", "pr")
    (origin / SUBDIR / "src" / "code.py").write_text("x = 2\n", "utf-8")
    commit_all(origin, "pr change without a bump")
    git(origin, "checkout", "-q", "main")
    git(origin, *GIT_ID, "merge", "-q", "--no-ff", "-m", "merge", "pr")
    merge = git(origin, "rev-parse", "HEAD").stdout.strip()
    git(origin, "update-ref", "refs/pull/7/merge", merge)

    work = tmp_path / "work"
    git(tmp_path, "clone", "-q", "--depth=1", f"file://{origin.as_posix()}", "work")
    assert git(work, "rev-parse", "HEAD").stdout.strip() == merge

    # The author pushes while the job runs: the ref now names a different merge commit with other history.
    git(origin, "checkout", "-q", "pr")
    (origin / SUBDIR / "src" / "code.py").write_text("x = 3\n", "utf-8")
    set_version(origin, "0.1.1")
    commit_all(origin, "pr push during CI")
    git(origin, "checkout", "-q", "main")
    (origin / "README.md").write_text("main moved\n", "utf-8")
    commit_all(origin, "main moved")
    git(origin, *GIT_ID, "merge", "-q", "--no-ff", "-m", "merge 2", "pr")
    git(origin, "update-ref", "refs/pull/7/merge", git(origin, "rev-parse", "HEAD").stdout.strip())

    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    monkeypatch.setenv("GITHUB_BASE_REF", "main")
    monkeypatch.setenv("GITHUB_REF", "refs/pull/7/merge")
    found, why = find_base(work)
    assert why is None and found == base
    reason = check_bump(work, found)
    assert reason and "code.py" in reason and "0.1.0" in reason  # the job's own merge commit is what is judged


def test_a_pull_request_checkout_that_is_not_a_merge_commit_has_no_base(tmp_path, monkeypatch):
    repo, _ = make_repo(tmp_path)
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    base, why = find_base(repo)
    assert base is None and "merge commit" in why
