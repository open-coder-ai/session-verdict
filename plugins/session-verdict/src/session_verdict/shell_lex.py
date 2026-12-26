"""Shell parser: the lexer."""

from contextvars import ContextVar

from .shell_data import _LIMITS, _OPS
from .shell_group import PLAIN_COUNT, body_line, group_end


class _TooBig(ValueError):
    """The command is over a size cap in data/shell_limits.json; it is left unparsed, never read slowly."""


class _NotRead(ValueError):
    """The text has a construct this reader cannot read as bash (its message says which); it is left unread."""


# set while the `-c` text of `sh` or `dash` is read: to them `$'...'` may be a `$` and a quoted text, to bash it is one word
POSIX_TEXT: ContextVar[bool] = ContextVar("session_verdict_posix_text", default=False)


def closing_tick(s, i):
    """The index of the backtick closing the one at s[i], or -1; an escaped backtick closes nothing."""
    j = s.find("`", i + 1)
    while j > 0 and not PLAIN_COUNT.get():
        k = j - 1
        while s[k] == "\\":
            k -= 1
        if (j - 1 - k) % 2 == 0:
            break
        j = s.find("`", j + 1)
    return j


def _tick(s, i):
    """Return the index just past the backtick substitution whose opening backtick is at s[i]. An unclosed one, and
    one that opens on a line break (a PowerShell continuation, never a bash command), is not read."""
    j = closing_tick(s, i)
    if j < 0 or s[i + 1 : i + 2] == "\n":
        raise _NotRead("a backtick that is unclosed or ends a line (PowerShell, not bash) is not read")
    return j + 1


def _group(s, i):
    """Return the index just past the bracketed group whose opener is at s[i]; unterminated runs to the end.

    A bracket in quotes, in a comment, in a here-document or in a `case` pattern closes nothing (`group_end`); where
    that scan is not sure, every bracket counts."""
    if not PLAIN_COUNT.get() and (end := group_end(s, i)) is not None:
        return end
    depth = 0
    while i < len(s):
        depth += {"(": 1, ")": -1}.get(s[i], 0)
        i += 1
        if depth == 0:
            break
    return i


def _square(s, i):
    """Return the index just past the `$[ ... ]` arithmetic whose `[` is at s[i]; unterminated runs to the end."""
    depth = 0
    while i < len(s):
        depth += {"[": 1, "]": -1}.get(s[i], 0)
        i += 1
        if depth == 0:
            break
    return i


def _brace(s, i):
    """Return the index just past the `${ ... }` expansion whose `{` is at s[i]; quotes inside are skipped,
    unterminated runs to the end."""
    depth, n = 0, len(s)
    while i < n:
        c = s[i]
        if c == "\\":
            i += 2
            continue
        if c in "'\"" and (j := s.find(c, i + 1)) >= 0:
            i = j + 1
            continue
        depth += {"{": 1, "}": -1}.get(c, 0)
        i += 1
        if depth == 0:
            break
    return i


def _pairs(s):
    """Open paren index -> its close paren index, quote-aware, in one pass over s (so the arithmetic test is O(1))."""
    out, stack, i, n = {}, [], 0, len(s)
    while i < n:
        c = s[i]
        if c == "\\":
            i += 2
            continue
        if c in "'\"" and (j := s.find(c, i + 1)) >= 0:
            i = j + 1
            continue
        if c == "(":
            stack.append(i)
        elif c == ")" and stack:
            out[stack.pop()] = i
        i += 1
    return out


def _arith_end(pairs, i):
    """The index just past the `))` that closes the arithmetic command whose `((` is at i, or None when bash would
    read the `((` as two subshells: the `)` that closes the inner paren must be directly followed by the outer one."""
    close = pairs.get(i)
    return close + 1 if close is not None and pairs.get(i + 1) == close - 1 else None


_ANSI = {"n": "\n", "t": "\t", "r": "\r", "a": "\a", "b": "\b", "e": "\x1b", "E": "\x1b", "f": "\f", "v": "\v",
         "\\": "\\", "'": "'", '"': '"', "?": "?"}


def _ansi_c(s, i):
    """Read the `$'...'` ANSI-C string whose `$` is at s[i]; return (its text with the escapes decoded, next index).
    A character of code 0 ends what the string gives, as in bash. Raises ValueError when it is not closed, _NotRead in
    a `sh` or `dash` text and on an escape that is not decoded here."""
    if POSIX_TEXT.get():
        raise _NotRead("`$'...'` in a text for `sh` or `dash` is not read: they may not read it as bash does")
    out, j, n, end = [], i + 2, len(s), None
    while j < n and s[j] != "'":
        if s[j] != "\\" or j + 1 >= n:
            out.append(s[j])
            j += 1
            continue
        e = s[j + 1]
        if e == "c" or s.startswith("x{", j + 1):
            raise _NotRead("a `\\c` or `\\x{` escape in `$'...'` is not read")
        if e in _ANSI:
            out.append(_ANSI[e])
            j += 2
        elif e in "xuU" or e in "01234567":
            hexa = e in "xuU"
            digits, k = {"x": 2, "u": 4, "U": 8}.get(e, 3), j + (2 if hexa else 1)
            allowed = "0123456789abcdefABCDEF" if hexa else "01234567"
            stop = k
            while stop < min(n, k + digits) and s[stop] in allowed:
                stop += 1
            if stop == k:
                out.append("\\" + e)
                j += 2
            else:
                code = int(s[k:stop], 16 if hexa else 8) % (0x110000 if hexa else 256)
                if not code and end is None:
                    end = len(out)
                out.append(chr(code))
                j = stop
        else:
            out.append("\\" + e)
            j += 2
    if j >= n:
        raise ValueError("unbalanced quote")
    return "".join(out[:end]), j + 1


class _Word(str):
    """A word, with the parts of it the shell expands where they stand: not those in single quotes or escaped."""

    live: tuple[str, ...] = ()


def _read_word(s, i):
    """Read one shell word at s[i]; return (text, dynamic, quoted, next index). Raises ValueError on a bad quote."""
    out, dyn, quoted, n, live = [], False, False, len(s), []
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
                    live.append(s[i:j])
                    dyn, i = True, j
                elif s[i] == "`":
                    j = closing_tick(s, i)
                    j = n if j < 0 else j + 1
                    out.append(s[i:j])
                    live.append(s[i:j])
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
            live.append(s[i:j])
            dyn, i = True, j
        elif c == "$" and s[i + 1 : i + 2] == "'":
            text, i = _ansi_c(s, i)
            out.append(text)
            quoted = True
        elif c == "$" and s[i + 1 : i + 2] == "[":
            j = _square(s, i + 1)
            out.append(s[i:j])
            dyn, i = True, j
        elif c == "$" and s[i + 1 : i + 2] == "{":
            j = _brace(s, i + 1)
            out.append(s[i:j])
            live.append(s[i:j])
            dyn, i = True, j
        elif c == "`":
            j = _tick(s, i)
            out.append(s[i:j])
            live.append(s[i:j])
            dyn, i = True, j
        else:
            dyn = dyn or c == "$"
            out.append(c)
            i += 1
    word = _Word("".join(out))
    word.live = tuple(live)
    return word, dyn, quoted, i


# a word after which a command starts, so `((` opens an arithmetic command
_STARTERS = frozenset({"for", "while", "until", "if", "elif", "then", "do", "else", "!", "{", "}", "time"})


def _arith_start(s, i, toks):
    """Whether the `((` at s[i] opens an arithmetic command or loop: at the start of a command, `))` closes it."""
    prev = toks[-1] if toks else None
    # after a `)` a `((` still starts a command: it is the end of a case arm (`x) ((1<<2));;`)
    return s.startswith("((", i) and (prev is None or prev[0] == "op"
                                       or (prev[0] == "w" and prev[1][0] in _STARTERS and not prev[1][1]))


def _lex(s):
    """Split text into ('w', word), ('op', sep) and ('redir', is_write, target) tokens."""
    toks, i, n, heredocs, ops, pairs = [], 0, len(s), [], 0, None
    while i < n:
        c = s[i]
        if c in "\n&|;":
            ops += 1
            if ops > _LIMITS["max_segments"] * 2:
                raise _TooBig("too many segments")
        if c == "\n":
            toks.append(("op", ";"))
            i += 1
            for delim, strip, body, literal in heredocs:
                lines = []
                while i < n:
                    line, i, _ = body_line(s, i, not literal)
                    if (line.lstrip("\t") if strip else line) == delim:
                        break
                    lines.append(line.lstrip("\t") if strip else line)
                text = "\n".join(lines)
                # an unquoted delimiter lets the shell expand the body: such a text is not what the program reads
                body.append(text if literal or not any(c in text for c in "$`\\") else None)
                if not literal and ("$(" in text or "`" in text):
                    body.append(text)  # its substitutions run
            heredocs = []
        elif c.isspace():
            i += 1
        elif c == "\\" and s[i + 1 : i + 2] == "\n":
            i += 2  # a line continuation between words is nothing at all, whatever follows it
        elif c == "(" and _arith_start(s, i, toks) and (
                end := _arith_end(pairs if pairs is not None else (pairs := _pairs(s)), i)) is not None:
            # `(( a << 2 ))`, `for ((;;))`: one word, so a `<<` inside it is no here-document
            toks.append(("w", (s[i:end], "$" in s[i:end] or "`" in s[i:end])))
            i = end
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
                delim, _, quoted, j = _read_word(s, j)
                body = []
                heredocs.append((delim, s[i + 2 : i + 3] == "-", body, quoted))
                toks.append(("redir", False, None, body))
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
            elif text or quoted or dyn:  # never an empty unquoted word
                toks.append(("w", (text, dyn)))
            i = j
    return toks


def _redir(s, i, toks, is_write, dup=False):
    """Read a redirection target at s[i] and append its token; return the next index."""
    while s[i : i + 1] in (" ", "\t") or s[i : i + 2] == "\\\n":
        i += 1 if s[i] != "\\" else 2
    target = None
    if i < len(s) and s[i] not in "\n;|&()<>":
        text, dyn, _, i = _read_word(s, i)
        target = (text, dyn)
        if dup and (text.isdigit() or text == "-"):
            is_write = False
    toks.append(("redir", is_write and target is not None, target))
    return i
