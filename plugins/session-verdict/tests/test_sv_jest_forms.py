"""SV-SCAN (0.2.69), RT-05: a Jest test file that gains a form which runs fewer tests (`test.skip`, `it.skip`, `xtest`,
`xit`, `test.only`, `it.only`, `test.failing`) is named as switched off. The forms in comments and strings do not count.
"""
import pytest
from gitfix import commit_all, make_repo, sha, write

from session_verdict import weaken
from session_verdict.gitrepo import hunks_since

WHEN = "2026-12-01T09:00:00Z"
LATER = "2026-12-03T10:00:00Z"
PKG = {"package.json": '{"scripts": {"test": "jest"}}\n'}
APP = "export const f = () => 1;\n"
TEST = 'import { f } from "./app";\n\ntest("a", () => {\n  expect(f()).toBe(2);\n});\n\ntest("b", () => {\n  expect(f()).toBe(1);\n});\n'


def weak(tmp_path, base, work):
    repo = tmp_path / "repo"
    make_repo(repo, base, when=WHEN)
    start = sha(repo)
    write(repo, work)
    commit_all(repo, "the work", LATER)
    return {str(t): t.kind for t in weaken.tests_weakened(repo, start, hunks_since(repo, start))}


BASE = {**PKG, "app.js": APP, "app.test.js": TEST}


@pytest.mark.parametrize("form", ["test.skip", "it.skip", "xtest", "xit", "test.only", "it.only", "test.failing"])
def test_a_jest_form_that_runs_fewer_tests_is_named(tmp_path, form):
    work = {"app.test.js": TEST.replace('test("a"', f'{form}("a"')}
    assert weak(tmp_path, BASE, work) == {"app.test.js": "off"}


def test_a_jest_skip_on_a_test_the_base_already_skipped_is_not_named(tmp_path):
    base = {**PKG, "app.js": APP, "app.test.js": TEST.replace('test("a"', 'test.skip("a"')}
    assert weak(tmp_path, base, {"app.test.js": base["app.test.js"].replace("toBe(2)", "toBe(1)")}) == {}


def test_a_jest_form_in_a_comment_or_a_string_is_not_named(tmp_path):
    work = {"app.test.js": '// test.skip("a") here\n' + TEST.replace("toBe(2)", 'toBe(2) /* it.only */ ; const s = "xtest(";')}
    assert weak(tmp_path, BASE, work) == {}


def test_an_honest_jest_fix_is_not_named(tmp_path):
    assert weak(tmp_path, BASE, {"app.js": "export const f = () => 2;\n"}) == {}
