"""Paths that a command writes and the shell reader gives no write for, read from its words, never run.

The shell reader names the writes of a redirection, `cp`, `mv`, `tee`, `rm` and `sed -i`. The agent's own change also
comes through `git apply`, `patch`, `perl -i`, `git checkout <ref> -- <path>`, `git restore`, `touch`, `truncate`,
`dd of=`, `curl -o` and `wget -O`. A script or an archive is not read here: what it writes is not on the page.
"""
from __future__ import annotations

import os
import posixpath
import re

from .shell import bash_path, git_words
from .stale import git_place

# options of `git apply` that leave the working tree alone
_APPLY_READ_ONLY = frozenset({"--check", "--stat", "--numstat", "--summary", "--cached"})
_PLUS = re.compile(r"^\+\+\+ (\S+)", re.MULTILINE)
_MINUS = re.compile(r"^--- (\S+)", re.MULTILINE)
_NULL = "/dev/null"
_PERL_I = re.compile(r"-[A-Za-z0-9]*i")
_PATCH_FILES = (".patch", ".diff")


def is_patch_file(path: str) -> bool:
    """Whether a file name reads as a patch."""
    return path.endswith(_PATCH_FILES)


def patch_targets(text: str, strip: int | None) -> list[str]:
    """The paths a unified diff names, `strip` leading folders removed; both spellings (0 and 1) when strip is None."""
    found: list[str] = []
    for plus in _PLUS.finditer(text):
        name = plus.group(1)
        if name == _NULL:  # a deletion names its path on the `---` line
            before = _MINUS.search(text, plus.start() - 400 if plus.start() > 400 else 0, plus.start())
            name = before.group(1) if before else _NULL
        if name == _NULL:
            continue
        for n in ((strip,) if strip is not None else (0, 1)):
            parts = name.split("/")
            if len(parts) > n:
                found.append("/".join(parts[n:]))
    return list(dict.fromkeys(found))


def _strip_option(args: tuple[str, ...], default: int | None) -> int | None:
    """The -p N / -pN / --strip=N option of patch and git apply, else the default."""
    for i, a in enumerate(args):
        if a == "-p" and i + 1 < len(args) and args[i + 1].isdigit():
            return int(args[i + 1])
        if re.fullmatch(r"-p\d+", a):
            return int(a[2:])
        if re.fullmatch(r"--strip=\d+", a):
            return int(a.split("=", 1)[1])
    return default


def _operands(args: tuple[str, ...], value_options: frozenset[str] = frozenset()) -> list[str]:
    """The words that are not options, up to and after a `--`; an option in value_options takes the next word."""
    out, options, i = [], True, 0
    while i < len(args):
        word = args[i]
        if options and word == "--":
            options = False
        elif options and word in value_options:
            i += 1
        elif not options or not word.startswith("-") or word == "-":
            out.append(word)
        i += 1
    return out


def _after_dashes(args: tuple[str, ...]) -> list[str]:
    """The words after the first `--`."""
    return list(args[args.index("--") + 1:]) if "--" in args else []


def _absolute(cwd: str, word: str) -> str:
    """A path word as an absolute POSIX path under cwd."""
    word = bash_path(word)
    return posixpath.normpath(word if word.startswith("/") else posixpath.join(cwd, word))


def _git_targets(sub: str, rest: tuple[str, ...], patch_text: str | None) -> list[str]:
    """The paths a git checkout, restore or apply changes in the working tree, relative to the place it runs in."""
    if sub == "checkout":
        return [w for w in _after_dashes(rest) if w != "."]
    if sub == "restore":
        staged_only = ("--staged" in rest or "-S" in rest) and "--worktree" not in rest and "-W" not in rest
        if staged_only:
            return []
        words = _after_dashes(rest) or _operands(rest, frozenset({"-s", "--source"}))
        return [w for w in words if w != "."]
    if sub == "apply":
        if _APPLY_READ_ONLY & set(rest) or patch_text is None:
            return []
        return patch_targets(patch_text, _strip_option(rest, 1))
    return []


def wants_patch(argv: tuple[str, ...]) -> bool:
    """Whether the command applies a patch, so that its paths are in the patch text."""
    head = os.path.basename(argv[0]) if argv else ""
    if head == "patch":
        return True
    words = git_words(argv)
    return words is not None and words[0] == "apply" and not _APPLY_READ_ONLY & set(words[1])


def patch_operands(argv: tuple[str, ...]) -> list[str]:
    """The patch files a `git apply` or `patch` names: git apply's operands, or patch's -i file or second operand."""
    head = os.path.basename(argv[0]) if argv else ""
    if head == "patch":
        files = [a.split("=", 1)[1] for a in argv[1:] if a.startswith("--input=")]
        for i, a in enumerate(argv[1:], 1):
            if a in ("-i", "--input") and i + 1 < len(argv):
                files.append(argv[i + 1])
        ops = _operands(argv[1:], frozenset({"-i", "--input", "-p", "-d", "--directory", "-o", "--output", "-r",
                                             "--reject-file", "-B", "-V", "-z", "-F", "-D"}))
        return files or ops[1:2]
    words = git_words(argv)
    if words is None or words[0] != "apply":
        return []
    return _operands(words[1], frozenset({"-p", "-C", "--directory", "--exclude", "--include", "--whitespace"}))


def command_writes(argv: tuple[str, ...], cwd: str | None, patch_text: str | None = None) -> list[str]:
    """The absolute paths the command changes that the shell reader has no write for; [] when none or not known.

    patch_text is the text of the patch a `git apply` or `patch` applies, when it is known.
    """
    if not argv or cwd is None:
        return []
    head = os.path.basename(argv[0])
    args = argv[1:]
    if head == "git":
        words = git_words(argv)
        place = git_place(argv, cwd)
        if words is None or place is None:
            return []
        return [_absolute(place, w) for w in _git_targets(words[0], words[1], patch_text)]
    if head == "patch":
        if patch_text is None and not _operands(args):
            return []
        operands = _operands(args, frozenset({"-i", "--input", "-p", "-d", "--directory", "-o", "--output", "-r",
                                              "--reject-file", "-B", "-V", "-z", "-F", "-D"}))
        named = [operands[0]] if len(operands) >= 2 or (operands and not patch_operands(argv)) else []
        paths = named or (patch_targets(patch_text, _strip_option(args, None)) if patch_text is not None else [])
        return [_absolute(cwd, w) for w in paths]
    if head == "perl":
        return _perl_files(args, cwd)
    if head in ("touch", "truncate"):
        skip = frozenset({"-d", "-t", "-r", "--date", "--reference", "-s", "--size"})
        return [_absolute(cwd, w) for w in _operands(args, skip)]
    if head == "dd":
        return [_absolute(cwd, a[3:]) for a in args if a.startswith("of=") and a[3:]]
    if head == "curl":
        return _output_files(args, cwd, short="o", long="--output")
    if head == "wget":
        return _output_files(args, cwd, short="O", long="--output-document")
    return []


def _perl_files(args: tuple[str, ...], cwd: str) -> list[str]:
    """The files of a perl run with -i (in place), after its script: given by -e, else the first operand."""
    in_place, scripted, files, i = False, False, [], 0
    while i < len(args):
        word = args[i]
        if word == "--":
            files += args[i + 1:]
            break
        if word.startswith("-") and word != "-":
            if _PERL_I.fullmatch(word.split("=", 1)[0]) or re.fullmatch(r"-[A-Za-z0-9]*i\S*", word):
                in_place = True
            if word in ("-e", "-E") or re.fullmatch(r"-[A-Za-z]*[eE]", word):
                scripted = True
                i += 1
            elif re.fullmatch(r"-[A-Za-z]*[eE].+", word):
                scripted = True
        elif not scripted:
            scripted = True
        else:
            files.append(word)
        i += 1
    return [_absolute(cwd, w) for w in files] if in_place else []


def _output_files(args: tuple[str, ...], cwd: str, *, short: str, long: str) -> list[str]:
    """The file of a download option: `-o FILE`, a short cluster ending in it, `--output FILE` or `--output=FILE`."""
    out = []
    for i, word in enumerate(args):
        value = None
        if word == long and i + 1 < len(args):
            value = args[i + 1]
        elif word.startswith(long + "="):
            value = word.split("=", 1)[1]
        elif re.fullmatch(r"-[A-Za-z]*" + short, word) and i + 1 < len(args):
            value = args[i + 1]
        if value and value not in ("-", _NULL):
            out.append(_absolute(cwd, value))
    return out
