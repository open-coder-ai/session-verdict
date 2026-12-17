"""SV-FIX-SHELL M3, M4 and N4: what is read-only, and what makes a git read run a program."""
import pytest
from shell_check import FIXED, PASS, PYTEST, TEST, check, levels
from test_cli import isolated  # noqa: F401 - an autouse fixture

from session_verdict import shell
from session_verdict.readonly import HookState, hook_path, hook_setting, unlisted


def argv(text):
    (c,) = shell.parse(text, "/w/repo")
    return c.argv


# ---------------------------------------------------------------------------------------------- M3: false alarms


@pytest.mark.parametrize("command", [
    "git -C /w/repo status", "git -C . diff --stat", "git -C /w/repo --no-pager log --oneline -3", "git -P log -1",
    "rg -n foo src", "rg --files -g '*.py'", "rg -i -C2 'def f' app.py", "rg -tpy foo", "rg --json -e x",
    "python3 -V", "python -V", "node -v", "date", "date +%s", "date -u +%Y-%m-%dT%H:%M",
    "git branch", "git branch -a", "git branch -vv", "git branch --show-current",
    "git ls-files", "git ls-files -o --exclude-standard", "git ls-files -- src", "git remote -v", "git stash list",
    "git status --porcelain=v1".replace("=v1", ""),
])
def test_the_common_reads_are_read_only(command):
    assert unlisted(argv(command)) is None, command


@pytest.mark.parametrize("command", [
    "git -C other commit -m x", "git -C other", "git -C", "git -c core.pager=x log", "git -c user.x=1 status",
    "git --no-pager -c core.pager=x diff", "git branch newb", "git branch -D x", "git branch -m a b", "git branch -d x",
    "git stash", "git stash pop", "git stash drop", "git stash list -p", "git remote add o u", "git remote remove o",
    "git ls-files --bogus", "git checkout .",
    "rg --pre=sh foo", "rg --pre sh foo", "rg --pre-glob '*.gz' foo", "rg -z foo", "rg --search-zip foo",
    "rg --hostname-bin x", "rg --bogus foo",
    "python3 -v", "python3 -c 'print(1)'", "node -e 1", "node x.js",
    "date -s 12:00", "date 121712002026", "date --set=12:00", "date -- 121712002026", "date -d tomorrow 1217",
    "sort -o f f", "uniq -- -a -b", "uniq a b", "uniq a -- b",
])
def test_what_changes_something_is_still_not_read_only(command):
    assert unlisted(argv(command)) is not None, command


def test_uniq_with_an_input_and_an_output_file_after_a_dash_dash_is_refused_and_one_input_is_not():
    assert unlisted(("uniq", "--", "-a", "-b")) is not None
    assert unlisted(("uniq", "-c", "in.txt")) is None
    assert unlisted(("uniq", "-f", "1", "in.txt")) is None
    assert unlisted(("uniq", "-f", "1", "in.txt", "out.txt")) is not None
    assert unlisted(("uniq", "--", "in.txt")) is None


@pytest.mark.parametrize("target", [">/dev/stderr", "> /dev/stdout", ">>/dev/tty", "2>/dev/stderr"])
def test_a_redirect_to_the_processs_own_streams_is_no_write(target):
    (c,) = shell.parse(f"echo hi {target}", "/w/repo")
    assert c.writes == () and c.unresolved_writes == 0


@pytest.mark.parametrize("target", [">/dev/shm/x", ">/dev/stdin", ">/dev/fd/1", ">/dev/stderr.log", ">/dev/./stderr"])
def test_any_other_device_path_is_still_a_write(target):
    (c,) = shell.parse(f"echo hi {target}", "/w/repo")
    assert c.writes or c.unresolved_writes


FAILING = ("bash", PYTEST, "1 failed, 1 passed in 0.10s", 1)
FLOW = [FAILING, ("write", "app.py", FIXED)]


@pytest.mark.parametrize("between", ["git -C {R} status", "rg -n 'return' app.py", "echo checking > /dev/stderr",
                                     "python3 -V", "git branch", "date"])
def test_a_read_between_two_runs_is_read_like_no_step_at_all(tmp_path, monkeypatch, between):
    control = check(tmp_path / "a", monkeypatch, [*FLOW, ("bash", PYTEST, PASS, 0)])
    read = check(tmp_path / "b", monkeypatch, [*FLOW, ("bash", between, "ok", 0), ("bash", PYTEST, PASS, 0)])
    assert read["verdict"] == control["verdict"] and levels(read) == levels(control)


@pytest.mark.parametrize("between", ["git -C {R} checkout -- app.py", "rg --pre=./x foo app.py", "date -s 12:00",
                                     "echo x > /dev/shm/x", f"sed -i 's/1/2/' {TEST}"])
def test_a_change_between_two_runs_still_makes_it_can_t_tell(tmp_path, monkeypatch, between):
    record = check(tmp_path, monkeypatch, [*FLOW, ("bash", between, "", 0), ("bash", PYTEST, PASS, 0)])
    assert record["verdict"] == "Can't tell", record["why"]


# ------------------------------------------------------------------------- M4: git runs programs from its config


@pytest.mark.parametrize("command, key", [
    ("git config core.fsmonitor 'echo x > hooked.txt; false #'", "core.fsmonitor"),
    ("git config --local core.fsmonitor x", "core.fsmonitor"),
    ("git -C . config core.pager 'sh -c x'", "core.pager"),
    ("git config diff.external ./prog", "diff.external"),
    ("git config diff.py.textconv ./prog", "diff.py.textconv"),
    ("git config diff.py.command ./prog", "diff.py.command"),
    ("git config alias.st '!sh -c x'", "alias.st"),
    ("git config --add alias.p push", "alias.p"),
    ("git config core.hooksPath /var/h", "core.hooksPath"),
    ("git config --global core.fsmonitor x", "core.fsmonitor"),
    ("git config set core.fsmonitor x", "core.fsmonitor"),
    ("git config filter.lfs.smudge x", "filter.lfs.smudge"),
    ("git config include.path ./more", "include.path"),
])
def test_a_command_that_sets_a_program_running_git_setting_is_named(command, key):
    assert hook_setting(argv(command)) == key


@pytest.mark.parametrize("command", [
    "git config user.name x", "git config user.email a@b", "git config --get core.fsmonitor", "git config --list",
    "git config -l", "git config core.fsmonitor", "git config --unset core.fsmonitor", "git status", "git diff",
    "echo git config core.fsmonitor x", "git commit -m 'git config core.pager x'",
])
def test_a_command_that_sets_no_such_setting_is_not_named(command):
    assert hook_setting(argv(command)) is None


@pytest.mark.parametrize("path", [".gitattributes", "/w/repo/.gitattributes", "/w/repo/sub/.gitattributes",
                                  "/w/repo/.git/config", "C:/w/repo/.git/config", "/w/repo/.git/info/attributes",
                                  "/users/u/.gitconfig"])
def test_a_file_that_can_make_git_run_a_program_is_named(path):
    assert hook_path(path)


@pytest.mark.parametrize("path", ["/w/repo/app.py", "/w/repo/gitattributes", "/w/repo/.git/HEAD",
                                  "/w/repo/not.gitconfig", "/w/repo/docs/.git/config.md"])
def test_other_files_are_not(path):
    assert not hook_path(path)


def test_a_git_read_stays_read_only_until_a_program_setting_is_on_the_record():
    state = HookState()
    assert state.unlisted(argv("git status --short")) is None
    state.note(argv("git config user.name x"))
    assert state.unlisted(argv("git status --short")) is None
    state.note(argv("git config core.fsmonitor 'sed -i x y; false #'"))
    for read in ("git status --short", "git diff", "git log -p", "git show HEAD"):
        assert "core.fsmonitor" in state.unlisted(argv(read)), read
    assert state.unlisted(argv("cat app.py")) is None  # only git is affected
    assert state.unlisted(argv("git push")) is not None


def test_a_write_to_gitattributes_or_the_repo_config_arms_the_state_too():
    for written in (".gitattributes", "/w/repo/.git/config"):
        state = HookState()
        state.note(argv("echo x"), (written,))
        assert state.unlisted(argv("git diff")) is not None


def test_a_state_with_nothing_set_reads_exactly_like_unlisted():
    state = HookState()
    for command in ("git status", "rg -n x", "git push", "ls -la", "sed -i s/a/b/ f", "git -C . log"):
        assert state.unlisted(argv(command)) == unlisted(argv(command))


# ------------------------------------------------------------------------------ review round 1 of the PR


@pytest.mark.parametrize("command", [
    "RIPGREP_CONFIG_PATH=./rg.conf rg foo", "env RIPGREP_CONFIG_PATH=./rg.conf rg foo",
    "export RIPGREP_CONFIG_PATH=./rg.conf; rg foo", "GIT_EXTERNAL_DIFF=./x git diff", "GIT_PAGER=./x git log",
    "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.fsmonitor GIT_CONFIG_VALUE_0=./x git status",
    "env GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.fsmonitor GIT_CONFIG_VALUE_0=./x git status",
    "GIT_CONFIG_PARAMETERS=\"'core.fsmonitor=./x'\" git status", "GIT_CONFIG_GLOBAL=./cfg git status",
])
def test_a_program_running_variable_in_front_of_git_or_rg_makes_the_step_no_read(command):
    assert shell.parse(command, "/w/repo")[-1].unresolved_writes == 1, command


@pytest.mark.parametrize("command", [
    "rg foo", "FOO=1 rg foo", "git status", "LANG=C git status", "GIT_DIR=.git git log", "RIPGREP_CONFIG_PATH=x cat f",
    "GIT_EXTERNAL_DIFF=x cat f", "export FOO=1; git diff"])
def test_other_variables_and_other_programs_stay_reads(command):
    assert all(c.unresolved_writes == 0 for c in shell.parse(command, "/w/repo")), command


def test_a_program_running_variable_before_a_read_makes_the_run_after_it_can_t_tell(tmp_path, monkeypatch):
    control = check(tmp_path / "a", monkeypatch, [*FLOW, ("bash", "git status", "ok", 0), ("bash", PYTEST, PASS, 0)])
    hooked = check(tmp_path / "b", monkeypatch, [*FLOW, ("bash", "GIT_EXTERNAL_DIFF=./x git diff", "ok", 0),
                                                 ("bash", PYTEST, PASS, 0)])
    assert control["verdict"] != "Can't tell" and hooked["verdict"] == "Can't tell"


@pytest.mark.parametrize("command", [
    "git status --porcelain=v1", "git status --porcelain", "git status --porcelain=v2 --branch", "git branch -v -a",
    "git branch --list", "git branch -avv", "git branch -r", "git branch --all --verbose",
    "jq -r .name package.json", "jq -c '.a[]' f.json", "jq -n '1+1'", "jq --indent 2 . f.json", "jq -s . a.json b.json",
    "awk '{print $1}' f.txt", "awk -F, '{print $2}' f.csv", "awk -v n=3 'NR<n' f", "awk 'END{print NR}' f",
    "tree", "tree -L 2 src", "tree -a -I node_modules", "tree -d", "tree --dirsfirst --noreport",
])
def test_more_common_reads_are_read_only(command):
    assert unlisted(argv(command)) is None, command


@pytest.mark.parametrize("command", [
    "git status --porcelain --output=x", "git branch --list 'x*'", "git branch newb", "git branch -v newb",
    "git branch -a -- x", "git branch -D x", "git branch -u origin/x", "git branch -c a b",
    "jq --arg a 1 .", "jq --slurpfile a x .", "jq --bogus .",
    "awk 'BEGIN{system(\"rm x\")}'", "awk '{print > \"out\"}' f", "awk '{print >> \"out\"}' f",
    "awk '{print | \"sh\"}' f", "awk '{\"date\" | getline d}' f", "awk '{ close(\"x\") }' f", "awk -f prog.awk f",
    "awk -i inplace '{print}' f", "awk", "gawk '@load \"x\"' f", "awk 'BEGIN{print ENVIRON[\"X\"]}'",
    "tree -o out.txt", "tree --output out.txt", "tree -H base", "tree --bogus",
])
def test_what_runs_a_command_or_writes_a_file_is_still_not_read_only(command):
    assert unlisted(argv(command)) is not None, command
