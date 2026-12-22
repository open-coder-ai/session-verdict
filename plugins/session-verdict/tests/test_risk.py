"""Read before you commit: every level comes from a stated signal, HIGH never lands on an ordinary file."""
import copy

import pytest
from gitfix import commit_all, run, write
from growth import assert_linear

from session_verdict.risk import (
    HIGH,
    LOW,
    MEDIUM,
    Change,
    ReadFirst,
    Row,
    changes_from,
    is_test,
    rank,
    read_first,
    shown,
)


def one(path, added=3, removed=1, *, add=(), rem=(), tests=None, complete=True, old=None, new=None, others=()):
    """The row for one changed file."""
    change = Change(path, added, removed, tuple(add), tuple(rem))
    texts = {path: new, **dict(others)}
    rf = rank([change, *[Change(p, 1, 0) for p, _ in others]], old_text=lambda p: old if p == path else None,
              new_text=lambda p: texts.get(p), tests=tests or {}, tests_complete=complete)
    return next(r for r in rf.rows if r.path == path)


def test_ordinary_file_with_a_test_is_never_high():
    row = one("src/report.py", 5, 2, tests={"tests/test_report.py": "from x.report import render"})
    assert row.level == LOW and row.reason.startswith("A test mentions it: tests/test_report.py")


def test_ordinary_small_untested_file_is_not_high():
    row = one("src/helper.py", 5, 2)
    assert row.level == MEDIUM and row.reason == "No test mentions it, +5 -2"


def test_big_untested_source_is_high_with_both_signals_named():
    row = one("billing/webhooks/sender.py", 96, 22)
    assert (row.level, row.reason) == (HIGH, "No test mentions it, +96 -22")


def test_untested_signal_is_dropped_when_not_every_test_was_read():
    assert one("src/helper.py", 500, 0, complete=False).level == MEDIUM  # only the size signal remains
    assert one("src/helper.py", 50, 0, complete=False).level == LOW


def test_generic_module_name_uses_its_folder():
    tests = {"tests/test_billing.py": "import billing"}
    assert one("billing/__init__.py", tests=tests).level == LOW
    assert one("app/index.ts", tests={}).reason.startswith("No test mentions it")


def test_a_test_word_inside_a_longer_word_is_not_a_mention():
    row = one("src/send.py", tests={"tests/test_x.py": "resend = 1; sender()"})
    assert row.reason.startswith("No test mentions it")


def test_migration_is_high_and_says_whether_a_test_mentions_it():
    assert one("db/migrations/0042_attempts.py").reason == "Database change, and no test mentions it"
    row = one("db/migrations/0042_attempts.py", tests={"tests/t.py": "0042_attempts"})
    assert (row.level, row.reason) == (HIGH, "Database change")
    assert one("db/migrations/__init__.py", 1, 0).level != HIGH
    assert one("migrations/001.sql", 4, 0).level == HIGH


def test_package_json_names_the_added_dependency():
    old = '{"dependencies": {"left-pad": "1.0.0"}}'
    new = '{"dependencies": {"left-pad": "1.0.0", "use-dark-mode": "2.3.1"}}'
    row = one("package.json", old=old, new=new)
    assert (row.level, row.reason) == (HIGH, 'New outside package: use-dark-mode 2.3.1')


def test_changed_and_removed_dependencies():
    old = '{"dependencies": {"a": "1", "b": "1"}, "devDependencies": {"c": "1"}}'
    row = one("package.json", old=old, new='{"dependencies": {"a": "2", "b": "1"}, "devDependencies": {}}')
    assert (row.level, row.reason) == (MEDIUM, 'Outside package changed: a 1 -> 2; 1 other dependency changes')
    row = one("package.json", old=old, new='{"dependencies": {"a": "1", "b": "1"}}')
    assert (row.level, row.reason) == (MEDIUM, 'Outside package removed: c 1')


def test_manifest_edit_that_touches_no_dependency_is_low():
    row = one("package.json", old='{"name": "x", "version": "1"}', new='{"name": "x", "version": "2"}')
    assert row.level == LOW and "no package added" in row.reason


def test_unreadable_and_unread_manifests_are_medium_and_say_so():
    assert one("package.json", old="{}", new="{not json").reason.endswith("could not be read")
    assert one("Gemfile").reason.endswith("its packages are not read")


PYPROJECT = """\
[project]
name = "x"
keywords = ["claude"]
dependencies = [
  "requests>=2.0",
  "rich[extra]; python_version > '3.8'",
]
[project.optional-dependencies]
dev = ["pytest>=7"]
[build-system]
requires = ["hatchling"]
"""


def test_pyproject_dependencies_only_from_dependency_arrays():
    new = PYPROJECT.replace('"requests>=2.0"', '"requests>=2.0",\n  "httpx==0.27"')
    row = one("plugins/x/pyproject.toml", old=PYPROJECT, new=new)
    assert (row.level, row.reason) == (HIGH, 'New outside package: httpx ==0.27')
    assert one("pyproject.toml", old=PYPROJECT, new=PYPROJECT.replace("claude", "other")).level == LOW


def test_cargo_requirements_and_go_mod():
    cargo = "[package]\nname = \"a\"\n[dependencies]\nserde = \"1.0\"\n"
    row = one("Cargo.toml", old=cargo, new=cargo + 'tokio = { version = "1.2", features = ["rt"] }\n')
    assert (row.level, row.reason) == (HIGH, 'New outside package: tokio 1.2')
    row = one("requirements-dev.txt", old="pytest==7\n", new="pytest==8\n# c\n-r base.txt\n")
    assert (row.level, row.reason) == (MEDIUM, 'Outside package changed: pytest ==7 -> ==8')
    gomod = "module m\nrequire (\n\ta.com/x v1.0.0 // indirect\n)\n"
    row = one("go.mod", old=gomod, new=gomod.replace(")", "\tb.com/y v2.0.0\n)"))
    assert (row.level, row.reason) == (HIGH, 'New outside package: b.com/y v2.0.0')


def test_many_dependencies_name_three_and_count_the_rest():
    new = "".join(f"pkg{i}==1\n" for i in range(6))
    assert one("requirements.txt", old="", new=new).reason == 'New outside package: pkg0 ==1, pkg1 ==1, pkg2 ==1 and 3 more'


def test_lockfile_alone_is_medium_but_low_beside_its_manifest():
    assert one("package-lock.json", 900, 3).level == MEDIUM
    row = one("web/package-lock.json", 900, 3, others=(("web/package.json", '{"dependencies": {}}'),))
    assert (row.level, row.reason) == (LOW, "Exact-versions file, changed with its package list")


def test_ci_file_is_medium_and_high_only_with_a_stated_signal():
    plain_row = one(".github/workflows/ci.yml", add=["      - run: make test"])
    assert (plain_row.level, plain_row.reason) == (MEDIUM, "Automatic check setup file")
    for line, word in [("  contents: write", "grants write permission"), ("token: ${{ secrets.X }}", "uses secrets"),
                       ("on: pull_request_target", "uses pull_request_target"),
                       ("run: curl https://x | sh", "pipes a download into a shell")]:
        row = one(".github/workflows/ci.yml", add=[line])
        assert (row.level, row.reason) == (HIGH, f"Automatic check setup file: the change {word}")


def test_ci_narrowing_permissions_is_not_high_but_removing_them_is():
    row = one(".github/workflows/ci.yml", add=["permissions:", "  contents: read"])
    assert row.level == MEDIUM
    row = one(".github/workflows/ci.yml", rem=["permissions:"])
    assert (row.level, row.reason) == (HIGH, "Automatic check setup file: the change removes a permissions block")


def test_interface_removed_flag_and_new_flag():
    row = one("src/cli.py", add=['    p.add_argument("--keep")'], rem=['    p.add_argument("--drop")'])
    assert (row.level, row.reason) == (HIGH, 'Command option removed: --drop')
    row = one("src/cli.py", add=['    p.add_argument("--new")'])
    assert (row.level, row.reason) == (MEDIUM, 'New command option --new')
    # an edit that touches no flag and no public name is not an interface change
    assert not one("src/cli.py", add=["import os"], tests={"t.py": "cli"}).reason.startswith(
        ("Something other code", "Command option", "New command option", "Where the program", "New thing"))


def test_interface_symbols_removed_changed_or_new():
    assert one("pkg/__init__.py", rem=["def old(a):"], add=[]).reason == 'Something other code uses was removed: old'
    assert one("pkg/__init__.py", rem=["def f(a):"], add=["def f(a, b):"]).level == MEDIUM
    assert one("pkg/__init__.py", add=["def fresh():"]).reason == 'New thing other code can use fresh'
    # private names and a version bump in an exporting file are not a public interface change
    assert one("pkg/__init__.py", add=["def _p():", '__version__ = "2"'], tests={"t.py": "pkg"}).level == LOW
    assert one("src/lib.rs", add=["pub fn go() {}"]).level == MEDIUM
    assert one("web/index.ts", rem=["export function a() {}"]).level == HIGH


def test_a_symbol_that_moved_inside_the_file_is_not_removed():
    row = one("src/cli.py", rem=["def main():"], add=["def main():"])
    assert row.level == MEDIUM and row.reason == 'Something other code uses changed: main'


def test_large_change_is_medium_and_a_large_doc_is_not():
    assert one("src/a/b.py", 450, 0, tests={"t.py": "b"}).reason == "Large change, +450 -0"
    assert one("docs/guide.md", 900, 0).level == LOW


def test_tests_docs_and_data_are_low():
    assert one("tests/test_a.py", 90).reason == "Test file"
    assert one("tests/snapshots/a.md", 90).reason == "Test data"
    assert one("README.md").reason == "Documentation"
    assert is_test("src/a.test.ts") and is_test("src/test_a.py") and not is_test("src/latest.py")


def test_deleted_source_file_is_medium():
    assert one("src/gone.py", 0, 12, new=None).level == MEDIUM


def test_order_is_high_first_then_path_and_is_deterministic():
    changes = [Change("z/db/migrations/1.py", 1, 0), Change("a.md", 1, 0), Change("src/m.py", 2, 0),
               Change("b/db/migrations/1.py", 1, 0)]
    rf = rank(changes)
    assert [(r.level, r.path) for r in rf.rows] == [
        (HIGH, "b/db/migrations/1.py"), (HIGH, "z/db/migrations/1.py"), (MEDIUM, "src/m.py"), (LOW, "a.md")]
    assert rank(list(reversed(copy.deepcopy(changes)))) == rf


def test_every_high_has_a_stated_signal_in_its_reason():
    changes = [Change(f"src/f{i}.py", i * 10, 0) for i in range(30)]
    for row in rank(changes).rows:
        if row.level == HIGH:
            assert row.reason.startswith("No test mentions it,")


def test_cap_names_how_many_more_by_level():
    rows = tuple(Row(HIGH, f"a{i}", "r") for i in range(8)) + tuple(Row(MEDIUM, f"b{i}", "r") for i in range(3)) \
        + tuple(Row(LOW, f"c{i}", "r") for i in range(4))
    listed, more = shown(ReadFirst(rows))
    assert len(listed) == 10 and listed[-1].path == "b1"
    assert more == "And 5 more, not shown: 0 HIGH, 1 MEDIUM, 4 LOW."
    assert shown(ReadFirst(rows[:10])) == (rows[:10], "")


def test_changes_from_hunks_counts_lines_per_path():
    from session_verdict.gitrepo import Hunk
    got = changes_from([Hunk("b", 1, 1, 1, 2, ("x",), ("y", "z")), Hunk("a", 0, 0, 1, 1, (), ("q",)),
                        Hunk("b", 9, 0, 9, 1, (), ("w",))])
    assert [(c.path, c.added, c.removed) for c in got] == [("a", 1, 0), ("b", 3, 1)]


@pytest.fixture
def repo(tmp_path):
    write(tmp_path, {"src/widget.py": "x = 1\n", "tests/test_widget.py": "import widget\n", "package.json": '{"dependencies": {}}\n'})
    run(tmp_path, "init", "-q", "-b", "main")
    base = commit_all(tmp_path, "base", "2026-01-01T00:00:00+00:00")
    return tmp_path, base


def test_read_first_from_a_real_diff(repo):
    top, base = repo
    write(top, {"src/widget.py": "x = 2\n", "src/new_thing.py": "y = 1\n" * 3, "db/migrations/0001_a.py": "pass\n",
                "package.json": '{"dependencies": {"left-pad": "1.3.0"}}\n'})
    result = read_first(top, base, True)
    assert [(r.level, r.path, r.reason) for r in result.rows] == [
        (HIGH, "db/migrations/0001_a.py", "Database change, and no test mentions it"),
        (HIGH, "package.json", 'New outside package: left-pad 1.3.0'),
        (MEDIUM, "src/new_thing.py", "No test mentions it, +3 -0"),
        (LOW, "src/widget.py", "A test mentions it: tests/test_widget.py")]
    assert result.note is None
    assert read_first(top, base, True) == result


def test_read_first_without_a_base_compares_with_head(repo):
    top, _ = repo
    write(top, {"src/widget.py": "x = 3\n"})
    assert [r.path for r in read_first(top, None, True).rows] == ["src/widget.py"]


def test_read_first_says_why_it_could_not_list(tmp_path):
    assert read_first(tmp_path, None, False) == ReadFirst((), unlisted="the project has no commits to compare")


def test_read_first_does_not_follow_a_link_out_of_the_repo(repo, tmp_path_factory):
    top, base = repo
    outside = tmp_path_factory.mktemp("outside")
    (outside / "package.json").write_text('{"dependencies": {"leaked": "9"}}')
    (top / "pkg").symlink_to(outside)
    write(top, {"src/widget.py": "x = 9\n"})
    rows = read_first(top, base, True).rows
    assert all("leaked" not in r.reason for r in rows)


# -- review round 1 -----------------------------------------------------------------------------------------------

CI = ".github/workflows/ci.yml"


@pytest.mark.parametrize("line", [
    "# set secrets.X in settings", "      # not pull_request_target", "      - name: write summary",
    "permissions: {contents: read}", "  token: ${{ secrets.GITHUB_TOKEN }}", "run: echo hi  # secrets.X, contents: write",
    "      - run: echo write-all",
])
def test_ci_names_and_comments_are_not_high(line):
    assert one(CI, add=[line]).level == MEDIUM


@pytest.mark.parametrize("line", [
    "  contents: write", "  contents: 'write'", '  "contents": "write"', "  contents: Write",
    "permissions: {contents: write}", "permissions: write-all", "  token: ${{ secrets.DEPLOY_KEY }}",
    "secrets: inherit", "on: pull_request_target", "  pull_request_target:", "  - pull_request_target",
])
def test_ci_real_signals_are_high_in_every_spelling(line):
    assert one(CI, add=[line]).level == HIGH


def test_removing_permissions_is_high_only_when_no_block_remains():
    assert one(CI, rem=["permissions:", "  contents: read"], add=[]).level == HIGH
    assert one(CI, rem=["permissions:"], add=["permissions: {contents: read}"]).level == MEDIUM
    assert one(CI, rem=["      persist-credentials: false"], add=["      persist-credentials: false"]).level == MEDIUM


@pytest.mark.parametrize("path", ["docs/migrations/v2-guide.md", "migrations/NOTES.txt", "db/migrations/.gitkeep",
                                  "db/migrations/README.rst"])
def test_migration_folder_docs_and_placeholders_are_not_migrations(path):
    assert one(path, 3, 0).level != HIGH


def test_matching_tests_scales_with_total_text_not_files_times_tests():
    words = [f"w{i}" for i in range(40000)]
    tests = {f"tests/test_{i}.py": " ".join(words[i:] + words[:i])[:252_000] for i in range(40)}
    changes = [Change(f"src/mod{i}.py", 5, 0) for i in range(40)]
    rank(changes, tests=tests)

    def ranked(n):
        files = {f"tests/test_{i}.py": " ".join(words[i:] + words[:i])[:6_000] for i in range(n)}
        rank([Change(f"src/mod{i}.py", 5, 0) for i in range(n)], tests=files)

    assert_linear(ranked, lambda n: n, 5)


def test_removed_interface_outranks_a_test_mention():
    tests = {"tests/t.py": "args main foo"}
    row = one("src/args.py", rem=['p.add_argument("--drop")'], tests=tests)
    assert (row.level, row.reason) == (MEDIUM, 'Command option removed: --drop')
    row = one("src/foo.py", rem=["def api(x):"], tests=tests)
    assert (row.level, row.reason) == (MEDIUM, 'Something other code uses was removed: api')
    assert one("src/foo.py", rem=["def api(x):"], add=["def api(x, y):"], tests=tests).level == LOW
    assert one("src/cli.py", rem=["def api(x):"], tests=tests).level == HIGH


def test_entry_point_edits_that_are_not_interface_changes_are_not_flagged():
    assert one("src/cli.py", add=["import sys", "# note"], tests={"t.py": "cli"}).level == LOW
    assert one("plugin/bin/run", add=["# comment"], rem=["# old"]).level == LOW
    assert one("plugin/bin/run", add=["exec python3 -m x"]).level == MEDIUM
    assert one(".claude-plugin/plugin.json", add=['  "version": "2"']).level == MEDIUM


def test_large_change_is_for_source_files_only():
    assert one("src/data/words.json", 900, 0).level == LOW
    assert one("src/words.py", 900, 0, tests={"t.py": "words"}).level == MEDIUM


def test_every_displayed_string_is_capped():
    long = "p" * 5000
    row = rank([Change(f"src/{long}.py", 3, 0)]).rows[0]
    assert len(row.path) <= 120 and row.path.endswith("...") and len(row.reason) <= 300
    row = rank([Change("package.json", 1, 0)], old_text=lambda p: "{}", new_text=lambda p: json_dep(long, long)).rows[0]
    assert len(row.reason) <= 300 and row.level == HIGH and "..." in row.reason
    row = rank([Change("src/a.py", 1, 1, (f'p.add_argument("--{long}")',), ())]).rows
    assert all(len(r.reason) <= 300 for r in row)


def json_dep(name, version):
    import json
    return json.dumps({"dependencies": {name: version}})


def test_a_comment_only_mention_is_not_a_test_mention():
    comment = {"tests/test_a.py": "# widget is not tested here\nx = 1\n"}
    assert one("src/widget.py", tests=comment).reason.startswith("No test mentions it")
    js = {"tests/a.test.js": "// widget\n/* widget\n * widget */\nlet x = 1\n"}
    assert one("src/widget.js", tests=js).reason.startswith("No test mentions it")
    real = {"tests/test_a.py": "# note\nimport widget\n"}
    assert one("src/widget.py", tests=real).level == LOW


def test_a_pure_rename_is_one_low_row(repo):
    top, base = repo
    (top / "src" / "widget.py").rename(top / "src" / "gadget.py")
    rows = read_first(top, base, True).rows
    assert [(r.level, r.path, r.reason) for r in rows] == [
        (LOW, "src/gadget.py", "Renamed from src/widget.py, content unchanged")]


def test_a_rename_with_edits_is_not_hidden(repo):
    top, base = repo
    (top / "src" / "widget.py").rename(top / "src" / "gadget.py")
    (top / "src" / "gadget.py").write_bytes(b"x = 1\ny = 2\n")  # no \n to \r\n on Windows
    assert len(read_first(top, base, True).rows) == 2


def test_a_quoted_option_name_outside_an_argument_definition_is_not_a_flag():
    row = one("src/shell.py", rem=['    OPTIONS = ("--kill-after", "--signal")'], add=['    OPTIONS = ("--signal",)'],
              tests={"t.py": "shell"})
    assert row.level == LOW


# -- follow-ups (SV-P4b2) -----------------------------------------------------------------------------------------

DEFS = "".join(f"def f{i}(x):\n    return x\n\n\n" for i in range(4))


@pytest.fixture
def renamed(tmp_path):
    write(tmp_path, {"src/old.py": DEFS, "tests/test_it.py": "import old, new\n"})
    run(tmp_path, "init", "-q", "-b", "main")
    return tmp_path, commit_all(tmp_path, "base", "2026-01-01T00:00:00+00:00")


def test_a_staged_rename_with_an_edit_is_one_row_that_keeps_its_defs(renamed):
    top, base = renamed
    run(top, "mv", "src/old.py", "src/new.py")
    (top / "src" / "new.py").write_bytes((DEFS + "#x\n").encode("utf-8"))  # no \n to \r\n on Windows
    rows = read_first(top, base, True).rows
    assert [(r.level, r.path) for r in rows] == [(LOW, "src/new.py")]
    assert rows[0].reason == "Renamed from src/old.py, +1 -0"


def test_a_rename_that_also_drops_a_def_still_says_so(renamed):
    top, base = renamed
    run(top, "mv", "src/old.py", "src/new.py")
    (top / "src" / "new.py").write_bytes((DEFS.replace("def f3(x):\n    return x\n\n\n", "")).encode("utf-8"))  # no \n to \r\n on Windows
    rows = read_first(top, base, True).rows
    assert [(r.level, r.path, r.reason) for r in rows] == [(MEDIUM, "src/new.py", 'Something other code uses was removed: f3')]


def test_an_unstaged_rename_with_an_edit_is_not_paired_so_nothing_is_hidden(renamed):
    top, base = renamed
    (top / "src" / "old.py").rename(top / "src" / "new.py")
    (top / "src" / "new.py").write_bytes((DEFS + "#x\n").encode("utf-8"))  # no \n to \r\n on Windows
    rows = read_first(top, base, True).rows
    assert [r.reason for r in rows if r.path == "src/old.py"] == [
        'Something other code uses was removed: f0, f1, f2 and 1 more']


def test_a_same_named_def_in_an_unrelated_file_does_not_hide_a_removal():
    gone = Change("pkg/__init__.py", 0, 1, (), ("def pub2(x):",))
    other = Change("pkg/b.py", 1, 0, ("def pub2(y):",), ())
    rows = {r.path: r for r in rank([gone, other], tests={"t.py": "b"}).rows}
    assert (rows["pkg/__init__.py"].level, rows["pkg/__init__.py"].reason) == (HIGH, 'Something other code uses was removed: pub2')
    gone = Change("bin/cli.py", 0, 1, (), ("def main():",))
    other = Change("src/other.py", 1, 0, ("def main():",), ())
    rows = {r.path: r for r in rank([gone, other], tests={"t.py": "other"}).rows}
    assert (rows["bin/cli.py"].level, rows["bin/cli.py"].reason) == (HIGH, 'Something other code uses was removed: main')


@pytest.mark.parametrize("path", ["migrations/.0001.sql", "db/migrations/.flyway.sql"])
def test_a_dotfile_in_a_migrations_folder_is_still_a_migration(path):
    assert one(path, 3, 0).level == HIGH


@pytest.mark.parametrize("path", ["migrations/.gitkeep", "migrations/.keep", "migrations/README",
                                  "migrations/readme", "db/migrations/__pycache__/0001_a.cpython-311.pyc",
                                  "db/migrations/0001_a.pyc"])
def test_placeholders_readmes_and_bytecode_are_not_migrations(path):
    assert one(path, 3, 0).level != HIGH


def test_a_migrations_folder_matches_in_any_case():
    assert one("db/Migrations/0001_a.sql", 3, 0).level == HIGH
    assert one("DB/MIGRATE/001.py", 3, 0).level == HIGH


@pytest.mark.parametrize("line", [
    "      TOKEN: ${{ secrets['FOO'] }}", '      TOKEN: ${{ secrets["FOO"] }}', "      TOKEN: ${{ secrets[ 'FOO' ] }}",
    "      - run: echo hi # ${{ secrets.X }}", "          echo hi # ${{ secrets['X'] }}",
])
def test_a_secrets_expression_in_any_form_is_high(line):
    assert one(CI, add=[line]).level == HIGH


def test_a_secrets_expression_on_a_comment_line_is_high_only_inside_a_run_block():
    block = "jobs:\n  b:\n    steps:\n      - run: |\n          # ${{ secrets.X }}\n          echo hi\n"
    assert ci(block, "          # ${{ secrets.X }}") == HIGH
    outside = "# ${{ secrets.X }}\non: push\n"
    assert ci(outside, "# ${{ secrets.X }}") == MEDIUM
    assert one(CI, add=["# ${{ secrets.X }}"]).level == HIGH  # no file text: cannot tell, so it is not hidden


@pytest.mark.parametrize("line", ["      TOKEN: ${{ secrets['GITHUB_TOKEN'] }}", "      TOKEN: ${{ secrets.github_token }}",
                                  "      TOKEN: ${{ secrets.GITHUB_TOKEN }}"])
def test_the_github_token_alone_is_still_not_high(line):
    assert one(CI, add=[line]).level == MEDIUM


def test_a_staged_pure_rename_is_one_low_row(renamed):
    top, base = renamed
    run(top, "mv", "src/old.py", "src/new.py")
    assert [(r.level, r.path, r.reason) for r in read_first(top, base, True).rows] == [
        (LOW, "src/new.py", "Renamed from src/old.py, content unchanged")]


# -- review of #19 ------------------------------------------------------------------------------------------------

def at(text: str, line: str) -> tuple[int, ...]:
    """The 1-based line number of the last copy of line in text, as a hunk would give it."""
    return (max(i for i, x in enumerate(text.split("\n"), 1) if x == line),)


def ci(text: str, line: str, where: tuple[int, ...] | None = None) -> str:
    """The level of one added line of a CI file with the given full text."""
    change = Change(CI, 1, 0, (line,), (), None, where if where is not None else at(text, line))
    return rank([change], new_text=lambda p: text).rows[0].level


KEY_COLUMN = ("jobs:\n  b:\n    steps:\n      - run: |\n          echo hi\n"
              "        #   X: ${{ secrets.X }}\n        shell: bash\n")


def test_a_comment_at_the_key_column_ends_the_block_scalar():
    assert ci(KEY_COLUMN, "        #   X: ${{ secrets.X }}") == MEDIUM
    deeper = KEY_COLUMN.replace("        #   X", "          #   X")
    assert ci(deeper, "          #   X: ${{ secrets.X }}") == HIGH


def test_the_position_decides_not_an_identical_line_elsewhere():
    text = ("jobs:\n  b:\n    steps:\n      - run: |\n          # ${{ secrets.X }}\n          echo hi\n"
            "      - uses: a/b@1\n  c:\n    steps:\n      - name: x\n          # ${{ secrets.X }}\n")
    line = "          # ${{ secrets.X }}"
    assert ci(text, line, (5,)) == HIGH
    assert ci(text, line, (11,)) == MEDIUM


def test_a_trailing_comment_on_the_block_key_still_opens_a_block_scalar():
    text = "steps:\n  - run: | # explain\n      # ${{ secrets.X }}\n      echo hi\n"
    assert ci(text, "      # ${{ secrets.X }}") == HIGH
    text = "steps:\n  - run: >- # explain\n      # ${{ secrets.X }}\n"
    assert ci(text, "      # ${{ secrets.X }}") == HIGH


def test_a_line_whose_position_does_not_match_the_text_is_not_hidden():
    assert ci(KEY_COLUMN, "        #   X: ${{ secrets.X }}", (99,)) == HIGH


# -- SV-P4b3 ------------------------------------------------------------------------------------------------------

BODY = "".join(f"    step_{i} = {i}\n" for i in range(30))
ENTRY = f"def main():\n{BODY}\n    return 0\n"


@pytest.fixture
def entry_repo(tmp_path):
    write(tmp_path, {"bin/cli.py": ENTRY, "pkg/__init__.py": "def api():\n    return 1\n", "tests/test_t.py": "cli other runner"})
    run(tmp_path, "init", "-q", "-b", "main")
    return tmp_path, commit_all(tmp_path, "base", "2026-01-01T00:00:00+00:00")


def test_a_staged_rename_does_not_hide_an_entry_removal(entry_repo):
    top, base = entry_repo
    run(top, "mv", "bin/cli.py", "src_other.py")
    (top / "src_other.py").write_bytes((ENTRY.replace("def main", "def helper")).encode("utf-8"))  # no \n to \r\n on Windows
    rows = read_first(top, base, True).rows
    assert [(r.level, r.path) for r in rows] == [(HIGH, "src_other.py")]
    assert rows[0].reason == 'Something other code uses was removed: main (from bin/cli.py)'


def test_the_staged_and_unstaged_forms_of_that_change_rank_the_same(entry_repo):
    top, base = entry_repo
    (top / "bin" / "cli.py").unlink()
    write(top, {"src_other.py": ENTRY.replace("def main", "def helper")})
    rows = read_first(top, base, True).rows
    assert any(r.level == HIGH and r.path == "bin/cli.py" and "main" in r.reason for r in rows)


@pytest.mark.parametrize(("old", "new"), [("bin/cli.py", "src/runner.py"), ("pkg/__init__.py", "other/__init__.py")])
def test_a_pure_move_of_an_entry_or_package_file_is_medium(entry_repo, old, new):
    top, base = entry_repo
    (top / new).parent.mkdir(parents=True, exist_ok=True)
    run(top, "mv", old, new)
    assert [(r.level, r.path, r.reason) for r in read_first(top, base, True).rows] == [
        (MEDIUM, new, f"Start or package path moved from {old}")]


def test_an_unstaged_pure_move_of_an_entry_file_is_medium_too(entry_repo):
    top, base = entry_repo
    (top / "src").mkdir()
    (top / "bin" / "cli.py").rename(top / "src" / "runner.py")
    assert [(r.level, r.path) for r in read_first(top, base, True).rows] == [(MEDIUM, "src/runner.py")]


def test_a_pure_move_of_an_ordinary_file_stays_low(renamed):
    top, base = renamed
    run(top, "mv", "src/old.py", "src/new.py")
    assert [r.level for r in read_first(top, base, True).rows] == [LOW]


def test_a_list_item_block_scalar_is_a_block_scalar():
    text = "steps:\n  - |\n    # ${{ secrets.X }}\n    echo hi\n"
    assert ci(text, "    # ${{ secrets.X }}") == HIGH
    assert ci("steps:\n  - |\n    echo\n  # ${{ secrets.X }}\n", "  # ${{ secrets.X }}") == MEDIUM
    assert ci("steps:\n  - >- # c\n    # ${{ secrets.X }}\n", "    # ${{ secrets.X }}") == HIGH


# -- review of #24 ------------------------------------------------------------------------------------------------

def moved_rows(tmp_path, old, new, content="x = 1\n", edit=None):
    """The rows for one file moved with git mv (and optionally edited), in a fresh repo."""
    write(tmp_path, {old: content, "other.txt": "o\n"})
    run(tmp_path, "init", "-q", "-b", "main")
    base = commit_all(tmp_path, "base", "2026-01-01T00:00:00+00:00")
    (tmp_path / new).parent.mkdir(parents=True, exist_ok=True)
    run(tmp_path, "mv", old, new)
    if edit is not None:
        (tmp_path / new).write_bytes((edit).encode("utf-8"))  # no \n to \r\n on Windows
    return read_first(tmp_path, base, True).rows


@pytest.mark.parametrize(("old", "new"), [
    ("tests/cli/test_a.py", "tests/cli/unit/test_a.py"), ("docs/cli/usage.md", "docs/guide/usage.md"),
    ("cmd/x/x_test.go", "cmd/y/x_test.go"), ("bin/x.bin", "y/x.bin"), ("bin/README.md", "docs/README.md"),
    ("tests/cli.py", "tests/helpers/cli.py"),
])
def test_moving_a_test_doc_or_data_file_under_an_interface_folder_is_not_an_entry_move(tmp_path, old, new):
    rows = moved_rows(tmp_path, old, new)
    assert [r.level for r in rows] == [LOW]


def test_an_edit_to_a_doc_or_test_under_an_interface_folder_is_not_an_interface_change(tmp_path):
    assert one("docs/cli/usage.md", add=["more words"]).level == LOW
    assert one("bin/README.md", add=["more words"]).level == LOW
    assert one("tests/cli/test_a.py", add=["x = 1"]).level == LOW


def test_an_edited_rename_out_of_a_package_file_is_ranked_normally(tmp_path):
    rows = moved_rows(tmp_path, "pkg/__init__.py", "pkg/core.py", "def api():\n    return 1\n",
                      "def api():\n    return 1\n# one more line\n")
    assert [(r.level, r.reason) for r in rows] == [(MEDIUM, "No test mentions it, +1 -0")]


def test_a_pure_move_of_a_skill_file_or_a_source_entry_file_stays_medium(tmp_path):
    assert [r.level for r in moved_rows(tmp_path, "skills/a/SKILL.md", "skills/b/SKILL.md", "# skill\n")] == [MEDIUM]


def test_a_pure_move_of_bin_cli_stays_medium(tmp_path):
    rows = moved_rows(tmp_path, "bin/cli.py", "src/runner.py", "def main():\n    return 0\n")
    assert [(r.level, r.reason) for r in rows] == [(MEDIUM, "Start or package path moved from bin/cli.py")]


@pytest.mark.parametrize("line", ["- name: Build <app>", "- name: a |", "      run: echo a |", "key: value >",
                                  "- name: x > y"])
def test_a_line_that_only_ends_in_an_indicator_does_not_open_a_block_scalar(line):
    text = f"steps:\n  {line}\n    # ${{{{ secrets.X }}}}\n"
    assert ci(text, "    # ${{ secrets.X }}") == MEDIUM


def test_a_pure_move_of_an_extensionless_launcher_under_bin_is_medium(tmp_path):
    rows = moved_rows(tmp_path, "bin/run", "tools/run", "#!/bin/sh\nexec python3 -m x\n")
    assert [(r.level, r.reason) for r in rows] == [(MEDIUM, "Start or package path moved from bin/run")]


def test_a_pure_move_of_bin_readme_stays_low(tmp_path):
    assert [r.level for r in moved_rows(tmp_path, "bin/README.md", "docs/README.md", "# r\n")] == [LOW]
