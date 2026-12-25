"""Shell parser: shell option changes and function definitions."""

import os
import re

from .shell_data import _ASSIGN, _HIDERS, _KEYWORDS, _LAUNCHERS, _LIMITS, _REDEFINERS, _SET_COMMANDS, _SHELLS
from .shell_group import PLAIN_COUNT
from .shell_lex import _group, _lex, _pairs, closing_tick
from .shell_tree import _flatten, _tree

_TICKED = re.compile(r"\\([\\`$])")


def _inner(text):
    """The texts inside the `$( )`, backtick and `<( )` substitutions of a word. An arithmetic `$(( ))` comes with its
    inner brackets; any other text that starts with a bracket is a subshell, and is given a blank before it."""
    i = 0
    while i < len(text):
        if text[i] == "`":
            j = closing_tick(text, i)
            j = len(text) if j < 0 else j
            yield text[i + 1 : j] if PLAIN_COUNT.get() else _TICKED.sub(r"\1", text[i + 1 : j])
            i = j + 1
        elif text[i : i + 2] in ("$(", "<(", ">("):
            j = _group(text, i + 1)
            inner = text[i + 2 : j - (text[j - 1 : j] == ")")]
            if inner.startswith("(") and not PLAIN_COUNT.get() and not (text[i] == "$" and _one_group(inner)):
                inner = " " + inner
            yield inner
            i = j
        else:
            i += 1


def _one_group(text):
    """Whether the bracket that opens the text is closed by its last character."""
    return text.endswith(")") and _pairs(text).get(0) == len(text) - 1


def command_sets(command: str, depth: int = 0) -> list[str] | None:
    """What in the text can change the shell's options or hide a command from a reader, in order; None if unreadable.

    The `set` and `shopt` commands at any depth (through `command`, `env`, eval and `bash -c` strings, `$( )`,
    backticks, `<( )`), and the hiders: a command word that holds an expansion, `trap`, `eval`, `source`, `.`,
    `builtin`, `command`, `exec`, `read`, `alias`, `enable`, `function`, a function definition, any shell. A word that
    is only an argument, a quoted string, a comment or a heredoc body counts for nothing.
    """
    if len(command) > _LIMITS["max_command_chars"] or depth > _LIMITS["max_wrapper_depth"]:
        return None
    try:
        toks = _lex(command)
        segs = list(_flatten(_tree(toks, 0, "")[0]))
    except (ValueError, RecursionError):
        return None
    found: list[str] = []
    for seg in segs:
        if seg[0] in ("push", "pop"):
            continue
        words = seg[0]
        for text, dyn in [*words, *(r[2] for r in seg[1] if r[2] is not None)]:
            for inner in _inner(text) if dyn else ():
                sub = command_sets(inner, depth + 1)
                if sub is None:
                    return None
                found += sub
        k = 0
        while k < len(words) and (_ASSIGN.match(words[k][0]) or words[k][0] in _KEYWORDS["leading"]):
            k += 1
        rest = words[k:]
        if not rest:
            continue
        head = os.path.basename(rest[0][0])
        launching = head in _LAUNCHERS or head == "builtin"
        for i in range(len(rest)) if launching else (0,):
            name, shown = os.path.basename(rest[i][0]), " ".join(w[0] for w in rest[i:])[:80]
            if rest[i][1]:
                found.append(shown)  # a command word that is or holds an expansion
            elif name == "eval":
                sub = command_sets(" ".join(w[0] for w in rest[i + 1 :]), depth + 1)
                if sub is None:
                    return None
                found += [*sub, shown]
            elif name in _SHELLS:
                after = rest[i + 1 :]
                c = next((j for j, w in enumerate(after) if w[0].startswith("-") and not w[0].startswith("--")
                          and "c" in w[0][1:]), None)
                if c is not None and c + 1 < len(after):
                    sub = command_sets(after[c + 1][0], depth + 1)
                    if sub is None:
                        return None
                    found += sub
                found.append(shown)
            elif name in _SET_COMMANDS | _REDEFINERS | _HIDERS:
                found.append(shown)
            else:
                continue
            break
    found += [f"{a[1][0]}()" for a, b, c in zip(toks, toks[1:], toks[2:], strict=False)
              if a[0] == "w" and b == ("op", "(") and c == ("op", ")")]
    return found


_FN_DECLARERS = frozenset({"declare", "typeset", "export"})
_FN_OPENERS = frozenset({"then", "do", "else", "{", "!"})


def _definitions(toks: list) -> list[tuple[int, str]]:
    """(token index, name) of each shell function a token list defines or exports."""
    found: list[tuple[int, str]] = []
    for i, tok in enumerate(toks):
        if tok[0] != "w":
            continue
        first = i == 0 or toks[i - 1][0] == "op" or (toks[i - 1][0] == "w" and toks[i - 1][1][0] in _FN_OPENERS)
        if toks[i + 1 : i + 3] == [("op", "("), ("op", ")")]:
            found.append((i, tok[1][0]))
        elif first and tok[1][0] == "function" and toks[i + 1 : i + 2] and toks[i + 1][0] == "w":
            found.append((i + 1, toks[i + 1][1][0]))
        elif first and tok[1][0] in _FN_DECLARERS:
            k = i + 1
            while k < len(toks) and toks[k][0] == "w":
                k += 1
            words = toks[i + 1 : k]
            if any(w[1][0].startswith("-") and not w[1][0].startswith("--") and "f" in w[1][0][1:] for w in words):
                found += [(i + 1 + n, w[1][0]) for n, w in enumerate(words) if not w[1][0].startswith("-")]
    return found


def function_names(command: str) -> tuple[str, ...]:
    """The names a command line defines or exports as shell functions (`f()`, `function f`, `declare -f f`); never raises."""
    try:
        return tuple(dict.fromkeys(n for _, n in _definitions(_lex(command))))
    except (ValueError, RecursionError):
        return ()


def all_words(command: str) -> frozenset[str]:
    """Every word of a command line as written, launchers and prefixes included, except the names a function
    definition gives; empty when the text cannot be lexed."""
    try:
        toks = _lex(command)
    except (ValueError, RecursionError):
        return frozenset()
    named = {i for i, _ in _definitions(toks)}
    return frozenset(t[1][0] for i, t in enumerate(toks) if t[0] == "w" and i not in named)
