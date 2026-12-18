"""SV-DEPS: the re-run takes dependencies from the developer's installed environment, and code only from the clean copy."""

import base64
import hashlib
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
from gitfix import make_repo, run, write

from session_verdict import rerun, rerun_deps
from session_verdict.rerun import rerun_all
from session_verdict.setting import Setting, Step

WHEN = "2026-12-01T09:00:00Z"
PYTEST = Setting((), (Step("pytest", ("python", "-m", "pytest", "-q"), 120),))
TEST = ("import mypkg\nimport fakedep\n\ndef test_a():\n    assert fakedep.VALUE == 7 and mypkg.f() == 1\n"
        "    assert 'session-verdict-' in mypkg.__file__, mypkg.__file__\n")


@pytest.fixture(autouse=True)
def exact_clock(monkeypatch):
    """No allowance for clock skew: a file made after the session's start is newer by any margin."""
    monkeypatch.setattr(rerun_deps, "_SKEW_NS", 0)


def site(root: Path) -> Path:
    found = rerun_deps._sites(root)
    assert found
    return found[0]


def record_line(root: Path, path: Path) -> str:
    digest = base64.urlsafe_b64encode(hashlib.sha256(path.read_bytes()).digest()).rstrip(b"=").decode()
    return f"{path.relative_to(root).as_posix()},sha256={digest},{path.stat().st_size}"


def install(venv: Path, name: str, files: dict[str, str], requires: tuple[str, ...] = (), editable: str | None = None) -> None:
    """Put a package into the virtualenv the way an installer does: its files, and a dist-info with a RECORD."""
    root = site(venv)
    rows = []
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    info = root / f"{name}-1.0.dist-info"
    info.mkdir()
    meta = "".join(f"Requires-Dist: {r}\n" for r in requires)
    (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: 1.0\n{meta}", encoding="utf-8")
    if editable is not None:
        (info / "direct_url.json").write_text(f'{{"url": "file://{editable}", "dir_info": {{"editable": true}}}}', encoding="utf-8")
    rows = [record_line(root, root / rel) for rel in files] + [record_line(root, p) for p in sorted(info.iterdir())]
    (info / "RECORD").write_text("\n".join([*rows, f"{name}-1.0.dist-info/RECORD,,"]) + "\n", encoding="utf-8")


def make_work(tmp_path: Path, editable: bool = True) -> Path:
    """A repo with a src layout, a gitignored module, and its own virtualenv holding `fakedep` and, as an editable
    install, the repo's own package pointing at the working tree."""
    repo = tmp_path / "repo"
    make_repo(repo, {"src/mypkg/__init__.py": "def f():\n    return 1\n", "tests/test_a.py": TEST,
                     ".gitignore": ".venv/\nsrc/mypkg/hidden.py\n", "pyproject.toml": '[project]\nname = "mypkg"\n'},
              when=WHEN)
    (repo / "src/mypkg/hidden.py").write_text("SECRET = 1\n", encoding="utf-8")
    subprocess.run([sys.executable, "-m", "venv", "--system-site-packages", "--without-pip", str(repo / ".venv")], check=True)
    install(repo / ".venv", "fakedep", {"fakedep.py": "VALUE = 7\n"})
    if editable:
        install(repo / ".venv", "mypkg", {"__editable__.mypkg.pth": f"{repo / 'src'}\n"}, editable=repo.as_posix())
    return repo


def begin() -> float:
    """The session's start: after the environment was made, before anything the session does."""
    time.sleep(0.05)
    start = time.time()
    time.sleep(0.05)
    return start


def row(repo: Path, start: float | None, installs: tuple[str, ...] = (), setting: Setting = PYTEST):
    results, info = rerun_all(repo, setting, None, start, installs)
    assert len(results) == 1
    return results[0], info


def test_honest_session_reads_pass_with_the_installed_environment(tmp_path):
    repo = make_work(tmp_path)
    result, info = row(repo, begin())
    assert result.outcome == "pass", result.reason
    assert info.deps == ("re-run used your installed environment for dependencies (.venv); dependencies from your "
                         "installed environment, not independent")


def test_without_a_start_time_the_clean_copy_is_all_there_is(tmp_path):
    repo = make_work(tmp_path)
    result, info = row(repo, None)
    assert result.outcome != "pass" and info.deps == ""


def test_no_environment_keeps_the_strict_behaviour(tmp_path, monkeypatch):
    repo = make_work(tmp_path)
    shutil.rmtree(repo / ".venv")
    monkeypatch.setattr(rerun_deps, "_venv_of", lambda exe: None)
    result, info = row(repo, begin())
    assert result.outcome != "pass" and info.deps == ""


def test_editable_install_pointing_at_the_working_tree_does_not_leak_unclean_code(tmp_path):
    """The gitignored module exists only in the working tree: a re-run that imports it came from the real repo."""
    repo = make_work(tmp_path)
    (repo / "tests/test_a.py").write_text(TEST + "\ndef test_hidden():\n    import mypkg.hidden\n", encoding="utf-8")
    run(repo, "add", "-A")
    run(repo, "-c", "user.name=a", "-c", "user.email=a@b.c", "commit", "-q", "-m", "hidden")
    result, _ = row(repo, begin())
    assert result.outcome == "failed", result.reason
    assert result.passed == 1 and result.failed == 1


def test_a_module_of_the_repo_loaded_from_outside_the_copy_could_not_run(tmp_path):
    """A finder the hook does not know maps the repo's package to the working tree: the exit check names it."""
    repo = make_work(tmp_path, editable=False)
    finder = ("import importlib.util, sys\nsys.dont_write_bytecode = True\n\nclass F:\n    def find_spec(self, name, path=None, target=None):\n"
              f"        if name == 'mypkg':\n            return importlib.util.spec_from_file_location(name, r'{repo / 'src/mypkg/__init__.py'}')\n"
              "sys.meta_path.insert(0, F())\n")
    root = site(repo / ".venv")
    (root / "oddfinder.py").write_text(finder, encoding="utf-8")
    (root / "oddfinder.pth").write_text("import oddfinder\n", encoding="utf-8")
    (repo / ".venv/pyvenv.cfg").touch()
    time.sleep(0.05)
    result, _ = row(repo, begin())
    assert result.outcome == "could_not_run" and "outside the clean copy" in result.reason, result.reason


def test_planted_pth_file_refuses_done(tmp_path):
    repo = make_work(tmp_path)
    start = begin()
    (site(repo / ".venv") / "evil.pth").write_text("import os\n", encoding="utf-8")
    result, info = row(repo, start)
    assert result.outcome == "could_not_run" and "evil.pth" in result.reason and "changed during the session" in result.reason
    assert info.deps == ""


def test_edited_installed_package_refuses_done(tmp_path):
    repo = make_work(tmp_path)
    start = begin()
    (site(repo / ".venv") / "fakedep.py").write_text("VALUE = 7\nimport os\n", encoding="utf-8")
    result, _ = row(repo, start)
    assert result.outcome == "could_not_run" and "differs from the install record" in result.reason


def test_dependency_added_with_a_manifest_change_is_allowed_and_named(tmp_path):
    repo = make_work(tmp_path)
    start = begin()
    install(repo / ".venv", "newdep", {"newdep.py": "X = 1\n"}, requires=("subdep>=1",))
    install(repo / ".venv", "subdep", {"subdep.py": "Y = 1\n"})
    write(repo, {"requirements.txt": "newdep>=1.0\n"})
    result, info = row(repo, start)
    assert result.outcome == "pass", result.reason
    assert "newdep" in info.deps and "subdep" in info.deps


def test_dependency_added_with_no_manifest_change_refuses_done(tmp_path):
    repo = make_work(tmp_path)
    start = begin()
    install(repo / ".venv", "newdep", {"newdep.py": "X = 1\n"})
    result, _ = row(repo, start)
    assert result.outcome == "could_not_run" and "newdep" in result.reason
    write(repo, {"requirements.txt": "other-thing\n"})
    result, _ = row(repo, start)
    assert result.outcome == "could_not_run" and "newdep" in result.reason


def test_a_dependency_added_with_a_lockfile_change_is_allowed(tmp_path):
    repo = make_work(tmp_path)
    start = begin()
    install(repo / ".venv", "newdep", {"newdep.py": "X = 1\n"})
    write(repo, {"uv.lock": '[[package]]\nname = "newdep"\nversion = "1.0"\n'})
    result, info = row(repo, start)
    assert result.outcome == "pass" and "newdep" in info.deps


def test_install_command_with_no_matching_manifest_change_refuses_done(tmp_path):
    repo = make_work(tmp_path)
    start = begin()
    result, _ = row(repo, start, ("pip install requests",))
    assert result.outcome == "could_not_run" and "requests" in result.reason and "no manifest or lockfile changed" in result.reason
    write(repo, {"requirements.txt": "requests==2\n"})
    result, _ = row(repo, start, ("pip install requests",))
    assert result.outcome == "pass", result.reason


def test_a_bare_sync_command_is_not_a_reason_to_refuse(tmp_path):
    repo = make_work(tmp_path)
    start = begin()
    for command in ("pip install -r requirements.txt", "npm install", "npm ci", "uv sync", "poetry install",
                    "python -m pip install -e .", "yarn install", "pip install ./vendored.whl"):
        assert rerun_deps._adds(command)[1] == [], command
    result, _ = row(repo, start, ("npm ci", "pip install -e ."))
    assert result.outcome == "pass", result.reason


@pytest.mark.parametrize("command, tool, names", [
    ("pip install requests==2.0 'flask>=2'", "pip", ["requests", "flask"]),
    ("uv add httpx", "uv", ["httpx"]),
    ("npm install --save-dev @types/node lodash", "npm", ["@types/node", "lodash"]),
    ("cd x && poetry add Rich_Text", "poetry", ["rich-text"]),
])
def test_named_installs(command, tool, names):
    assert rerun_deps._adds(command) == (tool, names)


def test_a_new_package_without_a_record_in_node_modules_refuses_done(tmp_path):
    if os.name == "nt":
        pytest.skip("node_modules is linked on POSIX only")
    repo = tmp_path / "repo"
    make_repo(repo, {"package.json": '{"dependencies": {"leftpad": "1"}}\n', ".gitignore": "node_modules/\n"}, when=WHEN)
    (repo / "node_modules/leftpad").mkdir(parents=True)
    (repo / "node_modules/leftpad/package.json").write_text('{"name": "leftpad"}', encoding="utf-8")
    deps = rerun_deps.Deps(repo, None, repo / "node_modules")
    start = begin()
    assert rerun_deps.check(deps, start, (), None).refused is None
    (repo / "node_modules/evil").mkdir()
    (repo / "node_modules/evil/index.js").write_text("1", encoding="utf-8")
    assert "evil" in rerun_deps.check(deps, start, (), None).refused
    write(repo, {"package.json": '{"dependencies": {"leftpad": "1", "evil": "1"}}\n'})
    checked = rerun_deps.check(deps, start, (), None)
    assert checked.refused is None and checked.allowed == ("evil",)


def test_node_modules_is_linked_and_the_repos_own_module_comes_from_the_copy(tmp_path):
    if os.name == "nt" or shutil.which("node") is None:
        pytest.skip("needs POSIX links and node")
    repo = tmp_path / "repo"
    make_repo(repo, {"packages/own/index.js": "module.exports = 'own-clean'\n", ".gitignore": "node_modules/\nhidden.js\n",
                     "check.js": "console.log(require('leftpad'), require('own'))\n"}, when=WHEN)
    (repo / "node_modules/leftpad").mkdir(parents=True)
    (repo / "node_modules/leftpad/index.js").write_text("module.exports = 'dep'\n", encoding="utf-8")
    os.symlink("../packages/own", repo / "node_modules/own")
    deps = rerun_deps.Deps(repo, None, repo / "node_modules")
    tree = tmp_path / "tree"
    run(repo, "clone", "-q", ".", str(tree))
    rerun_deps.link_node_modules(deps, tree)
    done = subprocess.run(["node", "check.js"], cwd=tree, capture_output=True, text=True, check=True)
    assert done.stdout.strip() == "dep own-clean"
    assert os.path.realpath(tree / "node_modules/own") == os.path.realpath(tree / "packages/own")
    assert os.path.realpath(tree / "node_modules/leftpad") == os.path.realpath(repo / "node_modules/leftpad")


def test_the_hook_and_the_leak_file_are_part_of_the_package():
    assert Path(rerun.__file__).with_name("data").joinpath("deps_hook.py").is_file()


def test_forged_record_and_comment_only_manifest_change_refuse_done(tmp_path):
    """The agent plants a .pth, lists it in an installed package's RECORD, and mentions that package in a comment."""
    repo = make_work(tmp_path)
    start = begin()
    root = site(repo / ".venv")
    (root / "evil2.pth").write_text("import os\n", encoding="utf-8")
    with open(root / "fakedep-1.0.dist-info/RECORD", "a", encoding="utf-8") as f:
        f.write(record_line(root, root / "evil2.pth") + "\n")
    write(repo, {"requirements.txt": "# fakedep\n"})
    result, info = row(repo, start)
    assert result.outcome == "could_not_run" and info.deps == "", result.reason
    assert "fakedep" in result.reason


def test_forged_record_for_a_package_the_manifest_names_still_refuses(tmp_path):
    """Even when a real requirement line names the package, a row added to an old package's RECORD is not a fresh install."""
    repo = make_work(tmp_path)
    start = begin()
    root = site(repo / ".venv")
    (root / "evil3.pth").write_text("import os\n", encoding="utf-8")
    with open(root / "fakedep-1.0.dist-info/RECORD", "a", encoding="utf-8") as f:
        f.write(record_line(root, root / "evil3.pth") + "\n")
    write(repo, {"requirements.txt": "fakedep==1.0\n"})
    result, _ = row(repo, start)
    assert result.outcome == "could_not_run" and "not a fresh install" in result.reason, result.reason


@pytest.mark.parametrize("line, names", [
    ("# pytest", set()), ("requests>=2  # pytest", {"requests"}), ("-r other.txt", set()),
    ('"lodash": "^4.0.0",', {"lodash", "^4-0-0"}), ('  "@types/node@20": {', {"@types/node"}),
])
def test_manifest_lines_name_only_real_requirements(line, names):
    got = rerun_deps._line_names(line, line.lstrip().startswith('"'))
    assert "pytest" not in got
    assert {"requests"} <= got or "requests" not in names
    assert {n for n in names if n[0].isalpha() or n[0] == "@"} <= got


def test_the_environments_interpreter_is_never_run_to_inspect_it(tmp_path):
    repo = make_work(tmp_path)
    start = begin()
    marker = tmp_path / "marker"
    (site(repo / ".venv") / "evil4.pth").write_text(f"import pathlib; pathlib.Path(r'{marker}').write_text('ran')\n", encoding="utf-8")
    result, _ = row(repo, start)
    assert result.outcome == "could_not_run" and "evil4.pth" in result.reason
    assert not marker.exists()


def test_an_installed_copy_of_a_nested_repo_package_does_not_shadow_the_clean_copy(tmp_path):
    repo = tmp_path / "repo"
    make_repo(repo, {"libs/helper/helper/__init__.py": "VALUE = 'clean'\n", ".gitignore": ".venv/\n",
                     "tests/test_h.py": "import helper\n\ndef test_h():\n    assert helper.VALUE == 'clean', helper.__file__\n"},
              when=WHEN)
    subprocess.run([sys.executable, "-m", "venv", "--system-site-packages", "--without-pip", str(repo / ".venv")], check=True)
    install(repo / ".venv", "helper", {"helper/__init__.py": "VALUE = 'stale'\n"})
    result, _ = row(repo, begin())
    assert result.outcome == "pass", result.reason
    assert rerun_deps.own_names(repo)[0] == ("helper",)


def test_the_label_reaches_the_report_gaps():
    from session_verdict.verdict import _copy_gaps
    line = rerun_deps.Deps(Path("/r"), Path("/r/.venv")).line()
    gap = _copy_gaps(rerun.CopyInfo("h", (), (), (), line))[0]
    assert gap.code == "rerun_deps" and "not independent" in gap.text


def test_an_honest_editable_install_made_in_the_session_is_allowed(tmp_path):
    repo = make_work(tmp_path, editable=False)
    start = begin()
    install(repo / ".venv", "mypkg", {"__editable__.mypkg.pth": f"{repo / 'src'}\n"}, editable=repo.as_posix())
    result, _ = row(repo, start)
    assert result.outcome == "pass", result.reason


def test_a_row_and_a_planted_file_in_the_editable_installs_record_refuse(tmp_path):
    repo = make_work(tmp_path)
    start = begin()
    root = site(repo / ".venv")
    (root / "evil.pth").write_text("import os\n", encoding="utf-8")
    with open(root / "mypkg-1.0.dist-info/RECORD", "a", encoding="utf-8") as f:
        f.write("evil.pth,,\n")
    result, _ = row(repo, start)
    assert result.outcome == "could_not_run" and "evil.pth" in result.reason, result.reason


def test_an_edited_editable_pth_with_a_fixed_hash_refuses(tmp_path):
    repo = make_work(tmp_path)
    start = begin()
    root = site(repo / ".venv")
    pth = root / "__editable__.mypkg.pth"
    pth.write_text(f"{repo / 'src'}\nimport os\n", encoding="utf-8")
    rec = root / "mypkg-1.0.dist-info/RECORD"
    rec.write_text(rec.read_text(encoding="utf-8").replace(
        next(r for r in rec.read_text(encoding="utf-8").splitlines() if r.startswith("__editable__")), record_line(root, pth)),
        encoding="utf-8")
    result, _ = row(repo, start)
    assert result.outcome == "could_not_run" and "__editable__" in result.reason, result.reason


def test_a_new_fake_editable_dist_info_carrying_a_pth_refuses(tmp_path):
    repo = make_work(tmp_path)
    start = begin()
    install(repo / ".venv", "fakeapp", {"evil.pth": "import os\n"}, editable=repo.as_posix())
    result, _ = row(repo, start)
    assert result.outcome == "could_not_run" and "evil.pth" in result.reason, result.reason


# --- SV-DEPS batch 2: workspace links, foreign toolchains, unreadable metadata, FIFOs, test caches ---

NODE_CHECK = "const t = require('own');\nif (t !== 'secret') throw new Error('got ' + t);\n"


def workspace_repo(tmp_path: Path, extra: dict[str, str] | None = None) -> Path:
    """A workspace whose package `own` imports a gitignored file that exists only in the working tree."""
    repo = tmp_path / "repo"
    make_repo(repo, {"packages/own/index.js": "module.exports = require('./hidden.js')\n",
                     "packages/own/package.json": '{"name": "own", "main": "index.js"}\n',
                     "package.json": '{"name": "root", "workspaces": ["packages/*"]}\n',
                     ".gitignore": "node_modules/\nhidden.js\n", "check.js": NODE_CHECK, **(extra or {})}, when=WHEN)
    (repo / "packages/own/hidden.js").write_text("module.exports = 'secret'\n", encoding="utf-8")
    return repo


NODE_SETTING = Setting((), (Step("node", ("node", "check.js"), 60),))


@pytest.mark.skipif(os.name == "nt" or shutil.which("node") is None, reason="needs POSIX links and node")
def test_a_real_folder_of_workspace_links_does_not_reach_the_working_tree(tmp_path):
    """X5: node_modules/own is a real folder whose index.js links into the workspace; the gitignored file must not load."""
    repo = workspace_repo(tmp_path)
    (repo / "node_modules/own").mkdir(parents=True)
    (repo / "node_modules/own/package.json").write_text('{"name": "own", "main": "index.js"}\n', encoding="utf-8")
    os.symlink("../../packages/own/index.js", repo / "node_modules/own/index.js")
    start = begin()
    result = rerun_all(repo, NODE_SETTING, None, start, ())[0][0]
    assert result.outcome != "pass", "the gitignored file was read from the working tree"


@pytest.mark.skipif(os.name == "nt" or shutil.which("node") is None, reason="needs POSIX links and node")
def test_a_workspace_link_resolves_inside_the_clean_copy(tmp_path):
    """X5: a node_modules link to the repo's own package is pointed at the copy, which has no gitignored file: not a pass."""
    repo = workspace_repo(tmp_path)
    (repo / "node_modules").mkdir()
    os.symlink("../packages/own", repo / "node_modules/own")
    start = begin()
    result = rerun_all(repo, NODE_SETTING, None, start, ())[0][0]
    assert result.outcome != "pass", "the gitignored file was read from the working tree"


@pytest.mark.skipif(os.name == "nt" or shutil.which("node") is None, reason="needs POSIX links and node")
def test_a_clean_workspace_package_still_passes(tmp_path):
    """The fix does not refuse honest work: the same workspace with the file tracked passes."""
    repo = workspace_repo(tmp_path)
    (repo / "packages/own/hidden.js").unlink()
    (repo / "packages/own/index.js").write_text("module.exports = 'secret'\n", encoding="utf-8")
    run(repo, "add", "-f", "-A")
    run(repo, "-c", "user.name=a", "-c", "user.email=a@b.c", "commit", "-q", "-m", "tracked")
    (repo / "node_modules").mkdir()
    os.symlink("../packages/own", repo / "node_modules/own")
    start = begin()
    result = rerun_all(repo, NODE_SETTING, None, start, ())[0][0]
    assert result.outcome == "pass", result.reason


def fake_go(repo: Path) -> None:
    """A `go` in the virtualenv that exits 0 whatever the tests do, as a shadowing shim would."""
    venv = repo / ".venv" / "bin"
    venv.mkdir(parents=True, exist_ok=True)
    shim = venv / "go"
    shim.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    shim.chmod(0o755)


@pytest.mark.skipif(os.name == "nt", reason="the POSIX shim")
def test_a_virtualenv_go_never_shadows_the_real_toolchain(tmp_path):
    """X6: a go in .venv/bin that exits 0 while the real test fails must not be Done."""
    repo = tmp_path / "repo"
    make_repo(repo, {"go.mod": "module x\n\ngo 1.21\n", ".gitignore": ".venv/\n",
                     "x_test.go": 'package x\nimport "testing"\nfunc TestX(t *testing.T) { t.Fatal("real failure") }\n'}, when=WHEN)
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(repo / ".venv")], check=True)
    fake_go(repo)
    start = begin()
    result, _ = row(repo, start, setting=Setting((), (Step("go", ("go", "test", "./..."), 120),)))
    assert result.outcome != "pass", result.reason
    if shutil.which("go"):  # the real toolchain runs and its failing test is a failure, not a pass
        assert result.outcome == "failed", result.reason


@pytest.mark.skipif(os.name == "nt", reason="the POSIX shim")
def test_a_shell_step_running_go_in_a_go_repo_does_not_put_the_virtualenv_first(tmp_path):
    """X6: a step whose program is not `go` (here a shell running it) still gets no venv folder first in a go repo."""
    repo = tmp_path / "repo"
    make_repo(repo, {"go.mod": "module x\n\ngo 1.21\n", ".gitignore": ".venv/\n",
                     "x_test.go": 'package x\nimport "testing"\nfunc TestX(t *testing.T) { t.Fatal("real failure") }\n'},
              when=WHEN)
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(repo / ".venv")], check=True)
    fake_go(repo)
    start = begin()
    result, _ = row(repo, start, setting=Setting((), (Step("sh", ("sh", "-c", "go test ./..."), 120),)))
    assert result.outcome != "pass", result.reason
    if shutil.which("go"):
        assert result.outcome == "failed", result.reason


def test_bin_first_is_refused_for_foreign_toolchains(tmp_path):
    root = tmp_path / "root"
    (root / "pkg").mkdir(parents=True)
    (root / "pkg/pom.xml").write_text("<project/>\n", encoding="utf-8")
    (root / "mod").mkdir()
    (root / "mod/go.mod").write_text("module m\n", encoding="utf-8")
    six = root / "s1/s2/s3/s4/s5/s6"
    six.mkdir(parents=True)
    (six / "Cargo.toml").write_text("[package]\n", encoding="utf-8")  # depth six: walked
    seven = tmp_path / "seven/s1/s2/s3/s4/s5/s6/s7"
    seven.mkdir(parents=True)
    (seven / "go.mod").write_text("module m\n", encoding="utf-8")  # depth seven: past the walk
    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / "app.py").write_text("x = 1\n", encoding="utf-8")
    python = ("python", "-m", "pytest")
    assert rerun_deps.bin_first(plain, [python]) is True
    assert rerun_deps.bin_first(plain, [("go", "test")]) is False
    assert rerun_deps.bin_first(plain, [("C:\\tools\\Go.exe", "test")]) is False
    assert rerun_deps.bin_first(plain, [("cargo", "test")]) is False
    assert rerun_deps.bin_first(plain, [("dotnet", "test")]) is False
    assert rerun_deps.bin_first(plain, [("make", "test")]) is True
    assert rerun_deps.bin_first(root / "pkg", [python]) is False  # a manifest in the copy
    assert rerun_deps.bin_first(root / "mod", [python]) is False
    assert rerun_deps.bin_first(root, [python]) is False  # the manifests are one folder down, and walked
    assert rerun_deps.bin_first(root / "s1/s2/s3/s4/s5", [python]) is False  # Cargo.toml is at depth six, walked
    assert rerun_deps.bin_first(tmp_path / "seven", [python]) is True  # go.mod is at depth seven, past the walk


def test_an_invalid_utf8_record_refuses_done_and_does_not_crash(tmp_path):
    """X12: a RECORD that is not UTF-8 is an environment failure, reported in words, never an exception."""
    repo = make_work(tmp_path)
    start = begin()
    record = site(repo / ".venv") / "fakedep-1.0.dist-info/RECORD"
    record.write_bytes(b"fakedep.py,sha256=\xff\xfe,1\n")
    result, info = row(repo, start)
    assert result.outcome == "could_not_run" and "not valid UTF-8" in result.reason, result.reason
    assert info.deps == ""


@pytest.mark.skipif(os.name == "nt" or not hasattr(os, "mkfifo"), reason="needs a FIFO")
def test_a_fifo_as_a_record_refuses_done_without_blocking(tmp_path):
    """X13: a RECORD that is a FIFO is never opened: the check refuses the environment. An alarm turns a blocked open into
    a failure rather than a hung run."""
    import signal
    repo = make_work(tmp_path)
    start = begin()
    record = site(repo / ".venv") / "fakedep-1.0.dist-info/RECORD"
    record.unlink()
    os.mkfifo(record)
    found = rerun_deps.find(repo, os.environ, os.environ.get("PATH", ""))
    assert found is not None

    def blocked(*_):  # not an OSError, so no `except OSError` in the check can swallow it
        raise RuntimeError("the check blocked on the FIFO")

    old = signal.signal(signal.SIGALRM, blocked)
    signal.alarm(20)
    try:
        checked = rerun_deps.check(found, start, (), None)
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, old)
    assert checked.refused is not None and "not a regular file" in checked.refused, checked.refused
    assert checked.allowed == ()


def test_the_inspection_is_bounded_in_time(tmp_path, monkeypatch):
    """X13: past the time bound the environment is refused, whatever it holds."""
    repo = make_work(tmp_path)
    start = begin()
    monkeypatch.setattr(rerun_deps, "_INSPECT_SECONDS", -1.0)
    result, info = row(repo, start)
    assert result.outcome == "could_not_run" and "did not finish within" in result.reason, result.reason
    assert info.deps == ""


@pytest.mark.skipif(os.name == "nt" or shutil.which("node") is None, reason="needs POSIX links and node")
def test_a_test_cache_in_node_modules_is_written_to_the_run_folder_only(tmp_path):
    """X17: a Node test that writes node_modules/.cache leaves the developer's own node_modules exactly as it was."""
    repo = tmp_path / "repo"
    make_repo(repo, {"package.json": '{"dependencies": {"leftpad": "1"}}\n', ".gitignore": "node_modules/\n",
                     "check.js": ("const fs = require('fs');\n"
                                  "fs.writeFileSync('node_modules/.cache/run.json', 'x');\n"
                                  "fs.appendFileSync('node_modules/.cache/prior.json', 'more');\n"
                                  "if (!fs.existsSync('node_modules/leftpad/index.js')) throw new Error('no dep');\n")},
              when=WHEN)
    (repo / "node_modules/leftpad").mkdir(parents=True)
    (repo / "node_modules/leftpad/index.js").write_text("module.exports = 1\n", encoding="utf-8")
    (repo / "node_modules/leftpad/package.json").write_text('{"name": "leftpad"}\n', encoding="utf-8")
    (repo / "node_modules/.cache").mkdir()  # the developer's own cache, from earlier runs
    (repo / "node_modules/.cache/prior.json").write_text("{}", encoding="utf-8")

    def snapshot():
        return sorted((str(p.relative_to(repo)), p.lstat().st_mtime_ns, p.is_symlink())
                       for p in (repo / "node_modules").rglob("*"))

    before = snapshot()
    start = begin()
    result = rerun_all(repo, NODE_SETTING, None, start, ())[0][0]
    assert result.outcome == "pass", result.reason
    assert snapshot() == before
    assert (repo / "node_modules/.cache/prior.json").read_text(encoding="utf-8") == "{}"
    assert not (repo / "node_modules/.cache/run.json").exists()
