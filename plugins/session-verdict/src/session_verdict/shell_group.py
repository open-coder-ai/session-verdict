"""Shell parser: where the bracketed group of a substitution ends, read the way bash reads its text.

A `)` inside quotes, inside a comment, inside a here-document body or closing a `case` pattern closes nothing. The text
is only scanned. Where the scan is not sure (a group or quote left open, a form it does not follow) it says so with
None, and the caller keeps the plain bracket count it always had.
"""

from contextvars import ContextVar
from functools import lru_cache

# set while a text is read a second time with the plain bracket count only, to keep every command that count showed
PLAIN_COUNT: ContextVar[bool] = ContextVar("session_verdict_plain_count", default=False)

_BREAKS = " \t\n;&|()<>"
_LEADING = frozenset({"if", "then", "else", "elif", "while", "until", "do", "time", "!", "{"})


class _Unsure(Exception):
    """The scan cannot tell where the group ends."""


@lru_cache(maxsize=8)
def _dead(_text):
    """What a scan of this text proved: the brackets that never close, and where a closing text is no longer to come.
    A failed scan leaves this behind, so that no stretch of the text is walked again for the same end."""
    return set(), {}


class _Code:
    """The state of one run of commands inside brackets."""

    def __init__(self, opener=None):
        self.opener = opener  # the index of its `(`
        self.word = ""  # the word being read, as written; a quoted or expanded part marks it as no keyword
        self.first = True  # the next word starts a command
        self.cases = []  # "word" (before `in`), "pattern" or "body", one for each open `case`
        self.heredocs = []  # (delimiter, strip tabs, quoted)

    def end_word(self):
        word, self.word = self.word, ""
        if not word:
            return
        case = self.cases[-1] if self.cases else None
        if word == "case" and self.first and case != "pattern":
            self.cases.append("word")
        elif case == "word" and word == "in":
            self.cases[-1] = "pattern"
        elif word == "esac" and (case == "pattern" or case == "body" and self.first):
            self.cases.pop()
        self.first = word in _LEADING


def _single(s, i):
    j = s.find("'", i + 1)
    if j < 0:
        raise _Unsure
    return j + 1


def _escaped(s, i, mark, ends):
    """The index past the quote `mark` closing the text that starts after s[i], where a backslash escapes."""
    if i >= ends.get(mark, len(s)):
        raise _Unsure
    j = i + 1
    while j < len(s):
        if s[j] == "\\":
            j += 2
        elif s[j] == mark:
            return j + 1
        else:
            j += 1
    ends[mark] = i
    raise _Unsure


def _expansion(s, i, stack):
    """Open the `$(`, `$((` or `${` at s[i], if one is there; the index past what was opened, else None."""
    if s.startswith("$((", i):
        stack.append(["arith", 2, i + 1])
        return i + 3
    if s.startswith("$(", i):
        stack.append(_Code(i + 1))
        return i + 2
    if s.startswith("${", i):
        stack.append(["brace", 0])
        return i + 2
    return None


def _in_quotes(stack):
    """Whether the step is inside double quotes of the innermost run of commands."""
    for frame in reversed(stack):
        if isinstance(frame, _Code):
            return False
        if frame[0] == "dquote":
            return True
    return False


def _quoted(s, i, stack, ends):
    """One step inside double quotes, `${ }` or arithmetic."""
    kind, c = stack[-1][0], s[i]
    if c == "\\":
        return i + 2
    if c == "`":
        return _escaped(s, i, "`", ends)
    if (j := _expansion(s, i, stack)) is not None:
        return j
    if kind == "dquote":
        if c == '"':
            stack.pop()
        return i + 1
    if c == '"':
        stack.append(["dquote", 0])
    elif c == "'":
        if _in_quotes(stack):
            raise _Unsure  # inside double quotes a `'` is sometimes a quote and sometimes a letter
        return _single(s, i)
    elif kind == "brace" and c == "}":
        stack.pop()
    elif kind == "arith" and c == "(":
        stack[-1][1] += 1
    elif kind == "arith" and c == ")":
        if stack[-1][1] == 2:
            if s[i + 1 : i + 2] != ")":
                raise _Unsure  # `$((a); (b))`: two subshells, not arithmetic
            stack.pop()
            return i + 2
        stack[-1][1] -= 1
    return i + 1


def body_line(s, i, join):
    """One line of a here-document body from s[i]: (the line, the next index, whether lines were joined). join, for a
    delimiter without quotes: as in bash, a backslash that no backslash escapes joins the line to the next."""
    parts = []
    while True:
        j = s.find("\n", i)
        line = s[i:] if j < 0 else s[i:j]
        i = len(s) if j < 0 else j + 1
        if join and j >= 0 and (len(line) - len(line.rstrip("\\"))) % 2:
            parts.append(line[:-1])
            continue
        parts.append(line)
        return "".join(parts), i, len(parts) > 1


def _bodies(s, i, heredocs, ends):
    """The index past the here-document bodies that start at s[i]."""
    for delim, strip, quoted in heredocs:
        start = i
        if start >= ends.get((delim, strip, quoted), len(s) + 1):
            raise _Unsure
        while True:
            if i >= len(s):
                ends[delim, strip, quoted] = start
                raise _Unsure
            line, j, joined = body_line(s, i, not quoted)
            if strip:
                line = line.lstrip("\t")
            if line == delim:
                i = j
                break
            if line.startswith(delim + ")"):
                if joined:
                    raise _Unsure
                i = j - (s[j - 1] == "\n") - len(line) + len(delim)  # bash ends the body here and reads the `)`
                break
            i = j
    return i


def _delimiter(s, i):
    """The here-document delimiter word at s[i] with its quotes removed, the index past it, and whether it had any."""
    while s[i : i + 1] in (" ", "\t"):
        i += 1
    out, quoted = [], False
    while i < len(s) and s[i] not in _BREAKS:
        if s[i] in "'\"":
            j = s.find(s[i], i + 1)
            if j < 0:
                raise _Unsure
            out.append(s[i + 1 : j])
            quoted, i = True, j + 1
        elif s[i] == "\\":
            out.append(s[i + 1 : i + 2])
            quoted, i = quoted or s[i + 1 : i + 2] != "\n", i + 2
        else:
            out.append(s[i])
            i += 1
    if not out:
        raise _Unsure
    return "".join(out), i, quoted


def _code(s, i, stack, ends):
    """One step inside the commands of a bracket; the index to go on from."""
    top, c = stack[-1], s[i]
    if c == "\\":
        if s[i + 1 : i + 2] != "\n":
            top.word += "\0"
        return i + 2
    if c == "#" and not top.word:
        j = s.find("\n", i)
        return len(s) if j < 0 else j
    if c in "'\"`":
        top.word += "\0"
        if c == '"':
            stack.append(["dquote", 0])
            return i + 1
        return _single(s, i) if c == "'" else _escaped(s, i, "`", ends)
    if s.startswith("$'", i):
        top.word += "\0"
        return _escaped(s, i + 1, "'", ends)
    if c == "$":
        top.word += "\0"
        j = _expansion(s, i, stack)
        return j if j is not None else i + (2 if s[i + 1 : i + 2] in ("#", "$") else 1)
    if s.startswith("<<", i) and not s.startswith("<<<", i):
        top.end_word()
        strip = s[i + 2 : i + 3] == "-"
        delim, j, quoted = _delimiter(s, i + 2 + strip)
        top.heredocs.append((delim, strip, quoted))
        return j
    if c not in _BREAKS:
        top.word += c
        return i + 1
    top.end_word()
    if c == "\n":
        top.first = True
        pending, top.heredocs = top.heredocs, []
        return _bodies(s, i + 1, pending, ends)
    if s.startswith("<<<", i):
        return i + 3
    case = top.cases[-1] if top.cases else None
    if c == ";" and s[i + 1 : i + 2] in (";", "&") and case == "body":
        top.cases[-1], top.first = "pattern", True
        return i + (3 if s[i : i + 3] == ";;&" else 2)
    if c in ";&|":
        top.first = True
    elif c == "(" and case != "pattern":
        if s[i + 1 : i + 2] == "(" and top.first and s[i - 1 : i] not in ("<", ">"):
            stack.append(["arith", 2, i])
            return i + 2
        stack.append(_Code(i))
    elif c == ")":
        if case == "pattern":
            top.cases[-1], top.first = "body", True
        elif top.heredocs:
            raise _Unsure  # its body would be read after the bracket closed
        else:
            stack.pop()
    return i + 1


def group_end(s, i):
    """The index just past the `)` that closes the substitution whose `(` is at s[i], or None when not sure."""
    never, ends = _dead(s)
    if i in never:
        return None
    stack: list = [_Code(i)]
    j = i + 1
    if s[j : j + 1] == "(" and s[i - 1 : i] == "$":  # `$((`; `<((` is a subshell in a process substitution
        stack, j = [["arith", 2, i]], j + 1
    try:
        while j < len(s):
            j = _code(s, j, stack, ends) if isinstance(stack[-1], _Code) else _quoted(s, j, stack, ends)
            if not stack:
                return j
    except _Unsure:
        pass
    # a bracket still open here would fail the same way from its own start
    never.update(f.opener if isinstance(f, _Code) else f[2] for f in stack
                 if isinstance(f, _Code) or f[0] == "arith")
    return None
