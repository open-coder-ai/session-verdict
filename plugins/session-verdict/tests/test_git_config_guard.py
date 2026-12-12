"""Tests for the repo-config guard: a repo whose config can run programs gets no git process at all."""

import json
import os
from pathlib import Path

import pytest
from gitfix import make_repo, run

from session_verdict import gitrepo
from session_verdict.gitrepo import UnsafeRepoConfig, config_guard, git

WHEN = "2026-12-01T09:00:00Z"
DATA = Path(__file__).parent.parent / "src" / "session_verdict" / "data" / "unsafe_git_config.json"
PATTERNS = [p["key"] for p in json.loads(DATA.read_text(encoding="utf-8"))["patterns"]]

# (pattern, section header, key, value, the key config_guard names); __M__ becomes a marker-file path.
UNSAFE_CASES = [
    ("core.fsmonitor", "core", "fsmonitor", "touch __M__", "core.fsmonitor"),
    ("core.sshCommand", "core", "sshCommand", "touch __M__", "core.sshcommand"),
    ("core.pager", "core", "pager", "touch __M__", "core.pager"),
    ("core.editor", "core", "editor", "touch __M__", "core.editor"),
    ("core.askPass", "core", "askPass", "touch __M__", "core.askpass"),
    ("core.gitProxy", "core", "gitProxy", "touch __M__", "core.gitproxy"),
    ("core.alternateRefsCommand", "core", "alternateRefsCommand", "touch __M__", "core.alternaterefscommand"),
    ("sequence.editor", "sequence", "editor", "touch __M__", "sequence.editor"),
    ("diff.external", "diff", "external", "touch __M__", "diff.external"),
    ("diff.*.textconv", 'diff "x"', "textconv", "touch __M__", "diff.x.textconv"),
    ("diff.*.command", 'diff "x"', "command", "touch __M__", "diff.x.command"),
    ("difftool.*.cmd", 'difftool "x"', "cmd", "touch __M__", "difftool.x.cmd"),
    ("difftool.*.path", 'difftool "x"', "path", "/bin/x", "difftool.x.path"),
    ("filter.*", 'filter "x"', "clean", "touch __M__", "filter.x.clean"),
    ("merge.*.driver", 'merge "x"', "driver", "touch __M__", "merge.x.driver"),
    ("mergetool.*.cmd", 'mergetool "x"', "cmd", "touch __M__", "mergetool.x.cmd"),
    ("mergetool.*.path", 'mergetool "x"', "path", "/bin/x", "mergetool.x.path"),
    ("credential.helper", "credential", "helper", "!touch __M__", "credential.helper"),
    ("credential.*.helper", 'credential "https://example.invalid"', "helper", "!touch __M__",
     "credential.https://example.invalid.helper"),
    ("gpg.program", "gpg", "program", "touch __M__", "gpg.program"),
    ("gpg.*.program", 'gpg "ssh"', "program", "touch __M__", "gpg.ssh.program"),
    ("gpg.ssh.defaultKeyCommand", 'gpg "ssh"', "defaultKeyCommand", "touch __M__", "gpg.ssh.defaultkeycommand"),
    ("gc.recentObjectsHook", "gc", "recentObjectsHook", "touch __M__", "gc.recentobjectshook"),
    ("uploadpack.packObjectsHook", "uploadpack", "packObjectsHook", "touch __M__", "uploadpack.packobjectshook"),
    ("remote.*.uploadpack", 'remote "origin"', "uploadpack", "touch __M__", "remote.origin.uploadpack"),
    ("remote.*.receivepack", 'remote "origin"', "receivepack", "touch __M__", "remote.origin.receivepack"),
    ("submodule.*.update", 'submodule "x"', "update", "!touch __M__", "submodule.x.update"),
    ("pager.*", "pager", "log", "touch __M__", "pager.log"),
    ("trailer.*.command", 'trailer "x"', "command", "touch __M__", "trailer.x.command"),
    ("trailer.*.cmd", 'trailer "x"', "cmd", "touch __M__", "trailer.x.cmd"),
    ("browser.*.cmd", 'browser "x"', "cmd", "touch __M__", "browser.x.cmd"),
    ("browser.*.path", 'browser "x"', "path", "/bin/x", "browser.x.path"),
    ("man.*.cmd", 'man "x"', "cmd", "touch __M__", "man.x.cmd"),
    ("man.*.path", 'man "x"', "path", "/bin/x", "man.x.path"),
    ("guitool.*.cmd", 'guitool "x"', "cmd", "touch __M__", "guitool.x.cmd"),
    ("imap.tunnel", "imap", "tunnel", "touch __M__", "imap.tunnel"),
    ("instaweb.httpd", "instaweb", "httpd", "touch __M__", "instaweb.httpd"),
    ("sendemail.toCmd", "sendemail", "toCmd", "touch __M__", "sendemail.tocmd"),
    ("sendemail.*.toCmd", 'sendemail "work"', "toCmd", "touch __M__", "sendemail.work.tocmd"),
    ("sendemail.ccCmd", "sendemail", "ccCmd", "touch __M__", "sendemail.cccmd"),
    ("sendemail.*.ccCmd", 'sendemail "work"', "ccCmd", "touch __M__", "sendemail.work.cccmd"),
    ("sendemail.headerCmd", "sendemail", "headerCmd", "touch __M__", "sendemail.headercmd"),
    ("sendemail.*.headerCmd", 'sendemail "work"', "headerCmd", "touch __M__", "sendemail.work.headercmd"),
    ("sendemail.smtpServer", "sendemail", "smtpServer", "/bin/x", "sendemail.smtpserver"),
    ("sendemail.*.smtpServer", 'sendemail "work"', "smtpServer", "/bin/x", "sendemail.work.smtpserver"),
    ("include.*", "include", "path", "other.cfg", "include.path"),
    ("includeIf.*", 'includeIf "gitdir:/"', "path", "other.cfg", 'includeif.gitdir:/.path'),
    ("alias.*", "alias", "status", "!touch __M__", "alias.status"),
]


def repo_with_config(tmp_path, section, key, value):
    """A committed repo whose .git/config ends with one extra section and key."""
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"}, when=WHEN)
    value = value.replace("__M__", (tmp_path / "marker").as_posix())
    with (repo / ".git" / "config").open("a", encoding="utf-8") as f:
        f.write(f"[{section}]\n\t{key} = {value}\n")
    return repo


def append_config(repo, text):
    """Append raw text to a repo's .git/config."""
    with (repo / ".git" / "config").open("a", encoding="utf-8") as f:
        f.write(text)


@pytest.fixture
def spawned(monkeypatch):
    """Record every argv git() hands to the process runner."""
    calls = []
    real = gitrepo._run

    def spy(argv, *args, **kwargs):
        calls.append(list(argv))
        return real(argv, *args, **kwargs)

    monkeypatch.setattr(gitrepo, "_run", spy)
    return calls


def test_every_pattern_has_exactly_one_case():
    assert sorted(c[0] for c in UNSAFE_CASES) == sorted(PATTERNS)


@pytest.mark.parametrize("pattern,section,key,value,named", UNSAFE_CASES, ids=[c[0] for c in UNSAFE_CASES])
def test_each_unsafe_key_is_refused(tmp_path, spawned, pattern, section, key, value, named):
    repo = repo_with_config(tmp_path, section, key, value)
    assert config_guard(repo) == named
    with pytest.raises(UnsafeRepoConfig) as err:
        git(repo, "status")
    assert err.value.key == named
    with pytest.raises(UnsafeRepoConfig):
        git(repo, "log")
    assert spawned == []
    assert not (tmp_path / "marker").exists()


def test_safe_alias_and_plain_config_allowed(tmp_path, spawned):
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"}, when=WHEN)
    append_config(
        repo,
        "[user]\n\tname = \"[filter \\\"x\\\"] pager = !no\"\n"
        "# [core] pager = commented out\n"
        "; include.path = commented out\n"
        "[alias]\n\tst = status\n\tlg = log --oneline ; !not a shell alias, a comment\n"
        '[remote "origin"]\n\turl = /nowhere\n\tfetch = +refs/heads/*:refs/remotes/origin/*\n'
        "[core]\n\tbare = false\n\tautocrlf\n"
        '[branch "main"]\n\tremote = origin\n'
        '[submodule "lib"]\n\tupdate = rebase\n\tpath = lib\n'
        "[sendemail]\n\tsmtpServer = smtp.example.invalid\n"
        '[gpg "x509"]\n\tdefaultKeyCommand = not a real key for x509\n'
        "[gc]\n\tauto = 0\n",
    )
    assert config_guard(repo) is None
    assert git(repo, "rev-parse", "--is-inside-work-tree").strip() == "true"
    assert spawned and spawned[0][0] == gitrepo.git_exe()


@pytest.mark.parametrize(
    "text,named",
    [
        ("[CORE]\n\tPAGER = x\n", "core.pager"),
        ("[Core] sshcommand = x\n", "core.sshcommand"),
        ('[INCLUDEIF "onbranch:main"]\n\tPath = x\n', "includeif.onbranch:main.path"),
        ("[diff.Legacy]\n\ttextconv = x\n", "diff.legacy.textconv"),
        ('[Filter "LFS"]\n\tsmudge = x\n', "filter.LFS.smudge"),
        ("[alias]\n\tx = \"!touch m\"\n", "alias.x"),
        ("[alias]\n\tx = \\\n!touch m\n", "alias.x"),
        ("[alias]\n\tx = \"\" \t!touch m\n", "alias.x"),
        ('[alias "sub"]\n\tcommand = !touch m\n', "alias.sub.command"),
        ("[core]\r\n\tpager = x\r\n", "core.pager"),
        ("[core]\n\teditor\n", "core.editor"),
    ],
)
def test_names_compare_case_insensitively_and_values_are_decoded(tmp_path, text, named):
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"}, when=WHEN)
    append_config(repo, text)
    assert config_guard(repo) == named


@pytest.mark.parametrize(
    "value", ["true", "false", "yes", "no", "on", "off", "1", "0", "TRUE", " Off ", None]
)
def test_boolean_fsmonitor_is_allowed(tmp_path, value):
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"}, when=WHEN)
    append_config(repo, "[core]\n\tfsmonitor\n" if value is None else f'[core]\n\tfsmonitor = "{value}"\n')
    assert config_guard(repo) is None


@pytest.mark.parametrize("value", ["/usr/bin/watchman-hook", ".git/hooks/fsmonitor-watchman", "2", ""])
def test_fsmonitor_naming_a_program_is_refused(tmp_path, value):
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"}, when=WHEN)
    append_config(repo, f"[core]\n\tfsmonitor = {value}\n")
    assert config_guard(repo) == "core.fsmonitor"


@pytest.mark.parametrize(
    "text",
    [
        "[core\n",
        '[core "x\n',
        '[core "x"x]\n',
        "[core]\n\tpager = \"unterminated\n",
        "[core]\n\tname = bad \\q escape\n",
        "[core]\n\t9key = x\n",
        "[core]\n\tkey # comment\n",
        "[]\n\tkey = x\n",
    ],
)
def test_unparseable_config_counts_as_unsafe(tmp_path, spawned, text):
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"}, when=WHEN)
    append_config(repo, text)
    assert config_guard(repo) == "<unreadable config>"
    with pytest.raises(UnsafeRepoConfig):
        git(repo, "status")
    assert spawned == []


def test_key_before_any_section_is_unsafe(tmp_path):
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"}, when=WHEN)
    config = repo / ".git" / "config"
    config.write_text("key = x\n" + config.read_text(encoding="utf-8"), encoding="utf-8")
    assert config_guard(repo) == "<unreadable config>"


def test_unreadable_config_file_is_unsafe(tmp_path):
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"}, when=WHEN)
    (repo / ".git" / "config").unlink()
    (repo / ".git" / "config").mkdir()
    assert config_guard(repo) == "<unreadable config>"


@pytest.mark.parametrize("name", ["config", "commondir"])
@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no FIFO on Windows (os.mkfifo does not exist; the property is POSIX-only)")
def test_a_fifo_in_the_git_dir_is_unsafe_not_a_hang(tmp_path, name):
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"}, when=WHEN)
    (repo / ".git" / name).unlink(missing_ok=True)
    os.mkfifo(repo / ".git" / name)
    assert config_guard(repo) == "<unreadable config>"


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no FIFO on Windows (os.mkfifo does not exist; the property is POSIX-only)")
def test_a_fifo_as_the_git_file_is_unsafe_not_a_hang(tmp_path):
    os.mkfifo(tmp_path / ".git")
    assert config_guard(tmp_path) == "<unreadable config>"


def test_byte_order_mark_and_non_utf8_bytes_are_read(tmp_path):
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"}, when=WHEN)
    config = repo / ".git" / "config"
    config.write_bytes(b"\xef\xbb\xbf" + config.read_bytes() + b"[user]\n\tname = caf\xe9\n")
    assert config_guard(repo) is None
    config.write_bytes(config.read_bytes() + b"[core]\n\tpager = x\n")
    assert config_guard(repo) == "core.pager"


def test_worktree_git_file_followed_without_includes(tmp_path):
    main = tmp_path / "main"
    make_repo(main, {"a.txt": "a\n"}, when=WHEN)
    run(main, "worktree", "add", "-q", str(tmp_path / "wt"))
    wt = tmp_path / "wt"
    assert (wt / ".git").is_file()
    assert config_guard(wt) is None
    (tmp_path / "other.cfg").write_text("[core]\n\tpager = touch marker\n", encoding="utf-8")
    append_config(main, f"[include]\n\tpath = {(tmp_path / 'other.cfg').as_posix()}\n")
    assert config_guard(wt) == "include.path"


def test_worktree_config_files_are_read(tmp_path):
    main = tmp_path / "main"
    make_repo(main, {"a.txt": "a\n"}, when=WHEN)
    run(main, "worktree", "add", "-q", str(tmp_path / "wt"))
    wt_gitdir = main / ".git" / "worktrees" / "wt"
    (wt_gitdir / "config.worktree").write_text("[core]\n\teditor = x\n", encoding="utf-8")
    assert config_guard(tmp_path / "wt") == "core.editor"
    (wt_gitdir / "config.worktree").unlink()
    (main / ".git" / "config.worktree").write_text("[gpg]\n\tprogram = x\n", encoding="utf-8")
    assert config_guard(tmp_path / "wt") == "gpg.program"


def test_git_file_naming_a_missing_dir_is_unsafe(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".git").write_text("gitdir: nowhere\n", encoding="utf-8")
    assert config_guard(repo) == "<unreadable config>"


def test_subdirectory_uses_the_enclosing_repo_config(tmp_path):
    repo = tmp_path / "repo"
    make_repo(repo, {"sub/a.txt": "a\n"}, when=WHEN)
    append_config(repo, "[core]\n\tpager = x\n")
    assert config_guard(repo / "sub") == "core.pager"


def test_no_repo_means_no_config(tmp_path):
    assert config_guard(tmp_path) is None


def test_git_env_is_cleared(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"}, when=WHEN)
    (repo / "a.txt").write_text("b\n", encoding="utf-8")
    marker = tmp_path / "marker"
    monkeypatch.setenv("GIT_PAGER", f"touch {marker}")
    monkeypatch.setenv("GIT_EXTERNAL_DIFF", f"touch {marker}")
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "alias.st")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", f"!touch {marker}")
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "elsewhere"))
    git(repo, "st", check=False)
    assert "a.txt" in git(repo, "diff")
    assert not marker.exists()


def test_git_adds_safety_flags_and_env(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"}, when=WHEN)
    seen = []
    real = gitrepo._run

    def spy(argv, cwd, env):
        seen.append((list(argv), dict(env)))
        return real(argv, cwd, env)

    monkeypatch.setattr(gitrepo, "_run", spy)
    monkeypatch.setenv("GIT_SSH_COMMAND", "x")
    monkeypatch.setenv("GIT_EDITOR", "x")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    for sub in ("diff", "log", "show", "format-patch"):
        git(repo, sub, "-1", check=False)
    git(repo, "status")
    # the user's global ignore file is the one global setting passed on; here git's default place for it
    excludes = str(tmp_path / "home" / ".config" / "git" / "ignore")
    assert [argv for argv, _ in seen[:4]] == [
        [gitrepo.git_exe(), "--no-replace-objects", sub, "--no-ext-diff", "--no-textconv", "-1"]
        for sub in ("diff", "log", "show", "format-patch")
    ]
    assert seen[4][0] == [gitrepo.git_exe(), "--no-replace-objects", "status"]
    for _, env in seen:
        fixed = {env[f"GIT_CONFIG_KEY_{i}"]: env[f"GIT_CONFIG_VALUE_{i}"] for i in range(int(env["GIT_CONFIG_COUNT"]))}
        assert fixed["core.fsmonitor"] == "false" and fixed["core.hooksPath"] == gitrepo.no_hooks_dir()
        assert fixed["core.excludesFile"] == excludes
    for _, env in seen:
        assert env["GIT_TERMINAL_PROMPT"] == "0" and env["LC_ALL"] == "C"
        assert not {"GIT_SSH_COMMAND", "GIT_EDITOR"} & set(env)


@pytest.mark.parametrize(
    "raw",
    [
        b'[core "pager\x00x"]\n\ty = touch __M__\n',
        b'[gpg "program\x00"]\n\tz = touch __M__\n',
        b'[diff "x.textconv\x00"]\n\tz = touch __M__\n',
        b"[user]\n\tname = a\x00b\n",
    ],
)
def test_a_nul_byte_in_config_is_unsafe(tmp_path, spawned, raw):
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"}, when=WHEN)
    config = repo / ".git" / "config"
    config.write_bytes(config.read_bytes() + raw.replace(b"__M__", str(tmp_path / "marker").encode()))
    assert config_guard(repo) == "<unreadable config>"
    with pytest.raises(UnsafeRepoConfig):
        git(repo, "log", "-1")
    assert spawned == [] and not (tmp_path / "marker").exists()


@pytest.mark.skipif(os.name == "nt", reason="Windows removes a trailing space from a folder name, so the case cannot be made (the property is POSIX-only)")
def test_git_file_path_keeps_trailing_spaces_as_git_does(tmp_path):
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"}, when=WHEN)
    (repo / ".git").rename(repo / "gd ")
    (repo / "gd").mkdir()
    (repo / ".git").write_text("gitdir: gd \r\n", encoding="utf-8")
    with (repo / "gd " / "config").open("a", encoding="utf-8") as f:
        f.write("[gpg]\n\tprogram = x\n")
    assert run(repo, "config", "--get", "gpg.program").strip() == "x"
    assert config_guard(repo) == "gpg.program"


@pytest.mark.skipif(os.name == "nt", reason="Windows removes a trailing space from a folder name, so the case cannot be made (the property is POSIX-only)")
def test_commondir_path_keeps_trailing_spaces_as_git_does(tmp_path):
    repo = tmp_path / "repo"
    make_repo(repo, {"a.txt": "a\n"}, when=WHEN)
    evil = tmp_path / "evil "
    run(tmp_path, "init", "-q", "--bare", str(evil))
    (evil / "config").write_text("[core]\n\trepositoryformatversion = 0\n[gpg]\n\tprogram = x\n", encoding="utf-8")
    (tmp_path / "evil").mkdir()
    (repo / ".git" / "commondir").write_text("../../evil \n", encoding="utf-8")
    assert run(repo, "config", "--get", "gpg.program").strip() == "x"
    assert config_guard(repo) == "gpg.program"


def test_an_invalid_git_dir_is_walked_past_as_git_does(tmp_path):
    repo = tmp_path / "repo"
    make_repo(repo, {"sub/a.txt": "a\n"}, when=WHEN)
    append_config(repo, "[gpg]\n\tprogram = x\n")
    (repo / "sub" / ".git").mkdir()
    assert run(repo / "sub", "config", "--get", "gpg.program").strip() == "x"
    assert config_guard(repo / "sub") == "gpg.program"


@pytest.mark.parametrize("content", ["", "gitdir: ", "gitdir: a\x00b", "nogitdir: x"])
def test_a_git_file_git_cannot_resolve_is_unsafe(tmp_path, content):
    (tmp_path / "gd").mkdir()
    (tmp_path / ".git").write_text(content, encoding="utf-8")
    assert config_guard(tmp_path) == "<unreadable config>"


def test_user_and_system_config_are_not_read(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    start = make_repo(repo, {".gitattributes": "* filter=x\n", "a.txt": "a\n"}, when=WHEN)
    (repo / "a.txt").write_text("b\n", encoding="utf-8")
    marker = tmp_path / "marker"
    home = tmp_path / "home"
    (home / "xdg" / "git").mkdir(parents=True)
    m = marker.as_posix()  # a backslash in a config value would be read as an escape
    planted = f'[filter "x"]\n\tclean = touch {m}\n\tsmudge = touch {m}\n[alias]\n\tst = !touch {m}\n'
    (home / ".gitconfig").write_text(planted, encoding="utf-8")
    (home / "xdg" / "git" / "config").write_text(planted, encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / "xdg"))
    assert config_guard(repo) is None
    git(repo, "status")
    git(repo, "st", check=False)
    gitrepo.uncommitted(repo)
    gitrepo.hunks_since(repo, start)
    assert not marker.exists()
