"""Shell: a variable a call assigns once, read where the same call uses it afterwards."""

from __future__ import annotations

import re

from .shell_parse import assigned_only

_PLAIN = re.compile(r"[^\s$`()<>;&|'\"]+")


def expanded(command: str, *, partial: bool = False) -> str:
    """The command with `$NAME` and `${NAME}` replaced by the one value the same call assigned it before that use. A
    name assigned twice, read by `for` or `read`, from `$(...)`, from the environment or from another call stays as it
    is. partial also takes a value that holds variables of its own (`build/x/$1`), of which a reader uses the start."""
    for word in assigned_only(command):
        name, _, value = word.partition("=")
        value = value.strip("\"'")
        if not re.fullmatch(r"[A-Za-z_]\w*", name) or not value or not (partial or _PLAIN.fullmatch(value)):
            continue
        if len(re.findall(rf"(?<![\w$-]){name}=", command)) != 1 \
                or re.search(rf"(?<![\w-])(?:for|read)\s[^;\n]*?(?<![\w$]){name}(?![\w=])", command):
            continue
        at = re.search(rf"(?<![\w$-]){name}=", command).end()
        rest = re.sub(rf"(?<!\\)\$(?:\{{{name}\}}|{name}(?!\w))", lambda _m, v=value: v, command[at:])
        command = command[:at] + rest
    return command


_HEREDOC = re.compile(r"(?<!<)<<(?!<)")
# (backslash, quote, delimiter): with either of the first two the body is only words
_OPENS = re.compile(r"(?<!<)<<(?!<)-?\s*(\\?)(['\"]?)([A-Za-z_]\w*)\2(?![\w-])")
_BETWEEN = re.compile(r";|&&|\|\||\{|(?<![\w$-])(?:then|else|do)(?![\w-])")
# a target written out: no variable or substitution left in it, and a name no shell or interpreter is meant to run
_TARGET = r"(?:\"[^\"$`]+\.(?:__EXT__)\"|'[^'$`]+\.(?:__EXT__)'|[^\s\"'$`<>|;&()]+\.(?:__EXT__))"
_DATA_FILE = _TARGET.replace("__EXT__", "md|txt|log|json|ya?ml|csv|xml|html")
_HERE = r"<<-?\s*\\?['\"]?\w+['\"]?"
_FED_AS_DATA = re.compile(
    rf"\s*(?:cat(?:\s*>>?\s*(?P<a>{_DATA_FILE}))?\s*{_HERE}(?:\s*>>?\s*(?P<b>{_DATA_FILE}))?"
    rf"|tee(?:\s+-a)?(?P<c>(?:\s+{_DATA_FILE})+)\s*{_HERE}(?:\s*>\s*/dev/null)?)\s*")
_RUNS = r"(?<![\w./-])(?:bash|sh|zsh|source|\.|python[\d.]*|node|perl|ruby)\s[^;|&\n]*"


def _joined(lines, i, join):
    """(one line of a body from lines[i], the next index); join, for a delimiter without quotes: as bash joins them."""
    parts = []
    while join and i + 1 < len(lines) and (len(lines[i]) - len(lines[i].rstrip("\\"))) % 2:
        parts.append(lines[i][:-1])
        i += 1
    return "".join([*parts, lines[i]]), i + 1


def data_heredocs(command: str) -> list[str] | None:
    """When every here-document of the call is only stored (`cat > notes.md <<EOF`, `tee a.log <<EOF`): the files they
    go to. None when one may be run: fed to a shell or an interpreter, piped on, sent to a file that is not plainly
    data or not known, run later in the call, or a bare delimiter lets the shell run a substitution in its body."""
    lines, outside, targets, i = command.split("\n"), [], [], 0
    while i < len(lines):
        line = lines[i]
        outside.append(line)
        i += 1
        opened = _OPENS.findall(line)
        if len(opened) != len(_HEREDOC.findall(line)):
            return None  # a delimiter that is not a plain word: where its body ends is not known
        for piece in _BETWEEN.split(line) if opened else ():
            if not _OPENS.search(piece):
                continue
            found = _FED_AS_DATA.fullmatch(piece)
            if found is None:
                return None
            targets += [w.strip("\"'") for group in found.groups() if group for w in group.split()]
        for backslash, quote, delimiter in opened:
            while i < len(lines):
                body, i = _joined(lines, i, not (backslash or quote))
                if body.strip() == delimiter:
                    break
                if not (backslash or quote) and any(c in body for c in ("$(", "`", "<(")):
                    return None
    text = "\n".join(outside)
    if any(re.search(_RUNS + re.escape(t.rsplit("/", 1)[-1]), text) for t in targets):
        return None
    return targets
