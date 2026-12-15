"""Tests for wrapper steps: Makefile targets and package.json scripts, read as text and never run."""

import json
import os

import pytest
from growth import assert_linear

from session_verdict.wrappers import _DATA, inner_steps

MAKEFILE = (
    "CC = gcc\n.PHONY: test\nlint:\n\t@ruff check .\n\ntest: lint\n\t-@python3 -m pytest -q\n"
    "\t# a comment\n\tpython3 tools/check_docs.py\n\nall:\n\t$(MAKE) test\n\t@echo 'unclosed\n"
)


def test_make_test_inner_steps(tmp_path):  # ac14
    (tmp_path / "Makefile").write_text(
        ".PHONY: test\ntest: lint\n\t@ruff check .\n\t- python3 -m pytest -q\n\tpython3 tools/check_docs.py\n", encoding="utf-8")
    assert inner_steps(tmp_path, ("make", "test")) == (
        (("ruff", "check", "."), ("python3", "-m", "pytest", "-q"), ("python3", "tools/check_docs.py")), "Makefile")


def test_make_keeps_make_lines_and_unsplittable_lines(tmp_path):
    (tmp_path / "Makefile").write_text(MAKEFILE, encoding="utf-8")
    assert inner_steps(tmp_path, ("make", "all")) == ((("$(MAKE)", "test"), ("echo 'unclosed",)), "Makefile")


def test_make_only_column_zero_targets_and_no_variables(tmp_path):
    (tmp_path / "Makefile").write_text("  test:\n\tx\nT := 1\nCMD=a:b\n\ty\n", encoding="utf-8")
    for target in ("test", "T", "CMD"):
        assert inner_steps(tmp_path, ("make", target)) is None


def test_make_continuation_and_multiple_targets(tmp_path):
    (tmp_path / "Makefile").write_text("a b: dep\n\tone \\\n\t  two\n\nb:\n\tthree\n", encoding="utf-8")
    assert inner_steps(tmp_path, ("make", "a")) == ((("one", "two"),), "Makefile")
    assert inner_steps(tmp_path, ("make", "b")) == ((("one", "two"), ("three",)), "Makefile")


def test_make_target_without_recipe_gives_no_steps(tmp_path):
    (tmp_path / "Makefile").write_text("test: lint\nlint:\n\tx\n", encoding="utf-8")
    assert inner_steps(tmp_path, ("make", "test")) == ((), "Makefile")


@pytest.mark.parametrize("argv", [("make",), ("make", "-j4"), ("make", "-C", "sub", "test"), ("make", "-f", "x", "test"),
                                  ("make", "--directory=sub", "test"), ("ruff", "check"), ()])
def test_make_forms_not_followed(tmp_path, argv):
    (tmp_path / "Makefile").write_text("test:\n\tx\n", encoding="utf-8")
    assert inner_steps(tmp_path, argv) is None


def test_make_options_and_variables_before_target(tmp_path):
    (tmp_path / "Makefile").write_text("test:\n\tx\n", encoding="utf-8")
    assert inner_steps(tmp_path, ("make", "-j4", "V=1", "test")) == ((("x",),), "Makefile")


def test_npm_script_inner_steps(tmp_path):
    scripts = {"test": "ruff check . && pytest -q", "lint": "eslint 'src/**'", "bad": "echo 'x", "pre": "a&&b &&  "}
    (tmp_path / "package.json").write_text(json.dumps({"scripts": scripts}), encoding="utf-8")
    assert inner_steps(tmp_path, ("npm", "test")) == ((("ruff", "check", "."), ("pytest", "-q")), "package.json")
    assert inner_steps(tmp_path, ("npm", "run", "lint")) == ((("eslint", "src/**"),), "package.json")
    assert inner_steps(tmp_path, ("npm", "run-script", "lint")) == ((("eslint", "src/**"),), "package.json")
    assert inner_steps(tmp_path, ("npm", "run", "bad")) == ((("echo 'x",),), "package.json")
    assert inner_steps(tmp_path, ("npm", "run", "pre")) == ((("a",), ("b",)), "package.json")
    assert inner_steps(tmp_path, ("npm", "run", "lint", "--", "--fix")) == ((("eslint", "src/**"),), "package.json")


@pytest.mark.parametrize("argv", [("npm",), ("npm", "run"), ("npm", "install"), ("npm", "run", "nope"), ("npm", "start")])
def test_npm_forms_not_followed(tmp_path, argv):
    (tmp_path / "package.json").write_text('{"scripts": {"test": "x", "lint": "y"}}', encoding="utf-8")
    assert inner_steps(tmp_path, argv) is None


@pytest.mark.parametrize("text", ["{", "[]", '{"scripts": []}', '{"scripts": {"test": 5}}', '{"name": "x"}'])
def test_malformed_package_json_gives_none(tmp_path, text):
    (tmp_path / "package.json").write_text(text, encoding="utf-8")
    assert inner_steps(tmp_path, ("npm", "test")) is None


def test_missing_binary_and_oversize_give_none(tmp_path):
    assert inner_steps(tmp_path, ("make", "test")) is None
    assert inner_steps(tmp_path, ("npm", "test")) is None
    (tmp_path / "Makefile").write_bytes(b"test:\n\tx\n" + b"#" * (1 << 20))
    assert inner_steps(tmp_path, ("make", "test")) is None
    (tmp_path / "package.json").write_bytes(b"\xff\xfe\x00")
    assert inner_steps(tmp_path, ("npm", "test")) is None


def test_directory_named_makefile_gives_none(tmp_path):
    (tmp_path / "Makefile").mkdir()
    assert inner_steps(tmp_path, ("make", "test")) is None


def test_symlinked_files_are_not_followed(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    outside = tmp_path / "outside"
    outside.write_text("test:\n\tevil\n", encoding="utf-8")
    inside = repo / "real.mk"
    inside.write_text("test:\n\tgood\n", encoding="utf-8")
    os.symlink(outside, repo / "Makefile")
    assert inner_steps(repo, ("make", "test")) is None
    (repo / "Makefile").unlink()
    os.symlink(inside, repo / "Makefile")
    assert inner_steps(repo, ("make", "test")) is None
    os.symlink(outside, repo / "package.json")
    assert inner_steps(repo, ("npm", "test")) is None


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="a FIFO has no Windows form: os.mkfifo does not exist there")
def test_fifo_makefile_does_not_hang(tmp_path):
    os.mkfifo(tmp_path / "Makefile")
    assert inner_steps(tmp_path, ("make", "test")) is None


def test_data_entries():
    assert _DATA["make_program"] == "make" and _DATA["npm_program"] == "npm"
    assert sorted(_DATA["make_redirect_options"]) == sorted(["-C", "-f", "--directory", "--file", "--makefile"])
    assert _DATA["npm_script_verbs"] == ["run", "run-script"] and _DATA["npm_direct_scripts"] == ["test"]
    assert _DATA["max_file_bytes"] == 1 << 20 and set(_DATA["recipe_prefix_chars"]) == set("@- \t")


def test_deeply_nested_package_json_gives_none(tmp_path):
    (tmp_path / "package.json").write_text("[" * 100000, encoding="utf-8")
    assert inner_steps(tmp_path, ("npm", "test")) is None
    (tmp_path / "package.json").write_text('{"scripts": {"test": "x"}, "a": ' + "[" * 100000, encoding="utf-8")
    assert inner_steps(tmp_path, ("npm", "test")) is None


def test_long_lines_are_kept_whole_and_fast(tmp_path):
    long = "x" * 1000000
    (tmp_path / "Makefile").write_text(f"test:\n\t{long}\n\tshort one\n", encoding="utf-8")
    (tmp_path / "package.json").write_text(json.dumps({"scripts": {"test": f"{long} && ok"}}), encoding="utf-8")
    assert inner_steps(tmp_path, ("make", "test")) == (((long,), ("short", "one")), "Makefile")
    assert inner_steps(tmp_path, ("npm", "test")) == (((long,), ("ok",)), "package.json")

    def read(n):
        (tmp_path / "Makefile").write_text(f"test:\n\t{'x' * n}\n\tshort one\n", encoding="utf-8")
        (tmp_path / "package.json").write_text(json.dumps({"scripts": {"test": f"{'x' * n} && ok"}}), encoding="utf-8")
        inner_steps(tmp_path, ("make", "test"))
        inner_steps(tmp_path, ("npm", "test"))

    # the read refuses a file past 1 MiB, so the large input (8x) must stay under it: the base cannot grow past 100,000
    assert_linear(read, lambda n: n, 60_000, ceiling=100_000, repeats=7)


def test_many_continuation_lines_are_linear(tmp_path):
    # bytes, so Windows does not turn each LF into CRLF: that makes the file longer than the size cap, and no steps
    def write(n):
        (tmp_path / "Makefile").write_bytes(("test:\n\ta \\\n" + "\tb \\\n" * n + "\tc\n").encode("utf-8"))

    write(200000)
    steps = inner_steps(tmp_path, ("make", "test"))
    assert steps is not None and len(steps[0]) == 1

    def read(n):
        write(n)
        inner_steps(tmp_path, ("make", "test"))

    # 5 bytes a line and the same 1 MiB cap: 8 x 25,000 lines is the most the large input can be
    assert_linear(read, lambda n: n, 25000, ceiling=25000, repeats=7)


def test_split_limit_data_entry():
    assert _DATA["max_split_chars"] == 4096
