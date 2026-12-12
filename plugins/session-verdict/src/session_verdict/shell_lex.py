"""Shell parser: the lexer."""

from .shell_data import _LIMITS, _OPS


class _TooBig(ValueError):
    """The command is over a size cap in data/shell_limits.json; it is left unparsed, never read slowly."""


def _group(s, i):
    """Return the index just past the bracketed group whose opener is at s[i]; unterminated runs to the end."""
    depth = 0
    while i < len(s):
        depth += {"(": 1, ")": -1}.get(s[i], 0)
        i += 1
        if depth == 0:
            break
    return i


def _read_word(s, i):
    """Read one shell word at s[i]; return (text, dynamic, quoted, next index). Raises ValueError on a bad quote."""
    out, dyn, quoted, n = [], False, False, len(s)
    while i < n:
        c = s[i]
        if c.isspace() or (c in _OPS and not (c in "<>" and s[i + 1 : i + 2] == "(" and not out)):
            break
        if c == "\\":
            if s[i + 1 : i + 2] not in ("", "\n"):
                out.append(s[i + 1])
                quoted = True
            i += 2
        elif c == "'":
            j = s.find("'", i + 1)
            if j < 0:
                raise ValueError("unbalanced quote")
            out.append(s[i + 1 : j])
            quoted, i = True, j + 1
        elif c == '"':
            quoted, i = True, i + 1
            while i < n and s[i] != '"':
                if s[i] == "\\" and s[i + 1 : i + 2] in ('$', '"', "\\", "`", "\n"):
                    out.append(s[i + 1] if s[i + 1] != "\n" else "")
                    i += 2
                elif s[i : i + 2] == "$(":
                    j = _group(s, i + 1)
                    out.append(s[i:j])
                    dyn, i = True, j
                elif s[i] == "`":
                    j = s.find("`", i + 1)
                    j = n if j < 0 else j + 1
                    out.append(s[i:j])
                    dyn, i = True, j
                else:
                    dyn = dyn or s[i] == "$"
                    out.append(s[i])
                    i += 1
            if i >= n:
                raise ValueError("unbalanced quote")
            i += 1
        elif c in "$<>" and s[i + 1 : i + 2] == "(":
            j = _group(s, i + 1)
            out.append(s[i:j])
            dyn, i = True, j
        elif c == "`":
            j = s.find("`", i + 1)
            j = n if j < 0 else j + 1
            out.append(s[i:j])
            dyn, i = True, j
        else:
            dyn = dyn or c == "$"
            out.append(c)
            i += 1
    return "".join(out), dyn, quoted, i


def _lex(s):
    """Split text into ('w', word), ('op', sep) and ('redir', is_write, target) tokens."""
    toks, i, n, heredocs, ops = [], 0, len(s), [], 0
    while i < n:
        c = s[i]
        if c in "\n&|;":
            ops += 1
            if ops > _LIMITS["max_segments"] * 2:
                raise _TooBig("too many segments")
        if c == "\n":
            toks.append(("op", ";"))
            i += 1
            for delim, strip in heredocs:
                while i < n:
                    j = s.find("\n", i)
                    j = n if j < 0 else j
                    line = s[i:j]
                    i = min(j + 1, n)
                    if (line.lstrip("\t") if strip else line) == delim:
                        break
            heredocs = []
        elif c.isspace():
            i += 1
        elif c == "#":
            j = s.find("\n", i)
            i = n if j < 0 else j
        elif c in "&|;()":
            two = s[i : i + 2]
            if two in ("&&", "||"):
                toks.append(("op", two))
                i += 2
            elif two == "&>":
                i = _redir(s, i + (3 if s[i : i + 3] == "&>>" else 2), toks, True)
            elif two == "|&":
                toks.append(("op", "|"))
                i += 2
            else:
                toks.append(("op", c if c in "|()&" else ";"))
                i += 1
        elif c in "<>" and s[i + 1 : i + 2] != "(":
            if s.startswith("<<<", i):
                i = _redir(s, i + 3, toks, False)
            elif s.startswith("<<", i):
                j = i + 2 + (s[i + 2 : i + 3] == "-")
                while s[j : j + 1] in (" ", "\t"):
                    j += 1
                delim, _, _, j = _read_word(s, j)
                heredocs.append((delim, s[i + 2 : i + 3] == "-"))
                i = j
            elif c == "<":
                i = _redir(s, i + 1, toks, False)
            elif s.startswith(">&", i):
                i = _redir(s, i + 2, toks, True, dup=True)
            else:
                i = _redir(s, i + 1 + (s[i + 1 : i + 2] in (">", "|")), toks, True)
        else:
            text, dyn, quoted, j = _read_word(s, i)
            if j == i:
                j = i + 1
            elif text.isdigit() and not quoted and s[j : j + 1] in ("<", ">"):
                pass
            else:
                toks.append(("w", (text, dyn)))
            i = j
    return toks


def _redir(s, i, toks, is_write, dup=False):
    """Read a redirection target at s[i] and append its token; return the next index."""
    while s[i : i + 1] in (" ", "\t"):
        i += 1
    target = None
    if i < len(s) and s[i] not in "\n;|&()<>":
        text, dyn, _, i = _read_word(s, i)
        target = (text, dyn)
        if dup and (text.isdigit() or text == "-"):
            is_write = False
    toks.append(("redir", is_write and target is not None, target))
    return i
