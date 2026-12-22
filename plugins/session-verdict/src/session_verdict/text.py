"""Clean untrusted text: strip invisible characters, redact secrets, quote, shorten ids."""

import base64
import binascii
import json
import re
from bisect import bisect_right
from functools import partial
from pathlib import Path

_DATA = Path(__file__).with_name("data")


def _load(name):
    """Read one JSON data file."""
    return json.loads((_DATA / name).read_text(encoding="utf-8"))


_INVISIBLE = re.compile("[" + "".join(re.escape(a) + "-" + re.escape(b) for a, b in _load("invisible.json")["ranges"]) + "]")
_REDACTION = _load("redaction.json")
_PATTERNS = [(re.compile(p["pattern"]), p["replacement"]) for p in _REDACTION["patterns"]]
# patterns whose match is left alone when it is base64 of printable text
_BINARY_ONLY = [bool(p.get("binary_only")) for p in _REDACTION["patterns"]]
# a command pattern's tail finds the next secret flag of the same command, which the pattern's own match has passed
_OVERLONG = _REDACTION["overlong"]
_NAMES = "|".join(re.escape(n) for n in _OVERLONG["names"])
_COMMAND = re.compile(_OVERLONG["command"].replace("__NAMES__", _NAMES))
_SPLIT_COMMAND = re.compile(_OVERLONG["split"].replace(
    "__SPLIT__", "|".join(r"(?:\\\r?\n)?".join(re.escape(c) for c in n) for n in _OVERLONG["names"])))
_BREAK = re.compile(r"\\\r?\n")
_AT_COMMAND = re.compile(_OVERLONG["position"])
_MARKS = _OVERLONG["marks"]
_MARK_WIDTH = _OVERLONG["mark_width"]
_MARKED = re.compile("[" + _MARKS + "]")
_SEGMENT = re.compile(_OVERLONG["segment"])
_WORD = re.compile(_OVERLONG["word"])
_UNIT = re.compile(_OVERLONG["unit"])
_LINE = re.compile(_OVERLONG["line"])
_EOL = re.compile(r"[\r\n]")
_META = re.compile(r"[;|&\n]")
_TAILS = [re.compile(p["tail"]) if "tail" in p else None for p in _REDACTION["patterns"]]
# the token-shaped patterns that are also looked for in a secret wrapped over several lines
_SPLIT = [re.compile(p["pattern"]) for p in _REDACTION["patterns"] if p.get("split_lines")]
# a break is a line break, a backslash and a line break, or a JSON-escaped one (\n written as two characters), then any
# indent; a blank line is not one
_JOIN = re.compile(r"(?:\\?\r?\n|\\[nr])[ \t]*(?![ \t\r\n])")
_B64_MAX = _REDACTION["base64"]["max_chars"]
_B64 = re.compile(r"[A-Za-z0-9+/_-]{__MIN__,}={0,2}".replace("__MIN__", str(_REDACTION["base64"]["min_chars"])))
# C0, DEL and C1 (U+0080 to U+009F): a terminal can act on any of them, so none is written raw
_CONTROL = re.compile("[\x00-\x08\x0a-\x1f\x7f-\x9f\u2028\u2029]")
# U+2028 and U+2029 start a new line in some terminals and viewers, so they are shown as \uNNNN
_CONTROL_ALL = re.compile("[\x00-\x1f\x7f-\x9f\u2028\u2029]")
_JSON_RAW = re.compile(r"[\x7f-\x9f]")
_LONE = re.compile(r"[\ud800-\udc7f\udd00-\udfff]")
_MARKUP = re.compile(r"[\\<\[\]*]")


def scrub(text: str) -> tuple[str, int]:
    """Drop invisible format characters; return the cleaned text and how many were dropped."""
    cleaned, dropped = _INVISIBLE.subn("", text)
    return cleaned, dropped


def _wrapped(text: str) -> str:
    """Redact a token-shaped secret that a line break (or a backslash and a line break) splits."""
    breaks = [m.span() for m in _JOIN.finditer(text)]
    if not breaks:
        return text
    chunks, starts, origins, last, size = [], [], [], 0, 0
    for a, b in breaks:
        chunks.append(text[last:a])
        starts.append(size)
        origins.append(last)
        size += a - last
        last = b
    chunks.append(text[last:])
    starts.append(size)
    origins.append(last)
    joined = "".join(chunks)
    spans = []
    for pattern in _SPLIT:
        for m in pattern.finditer(joined):
            first, end = m.start(), m.end()
            i, j = bisect_right(starts, first) - 1, bisect_right(starts, end - 1) - 1
            if i != j:
                spans.append((origins[i] + first - starts[i], origins[j] + end - starts[j]))
    pieces, at = [], 0
    for a, b in sorted(spans):
        if b <= at:
            continue
        if a >= at:
            pieces.append(text[at:a])
            pieces.append("[REDACTED]")
        at = b
    pieces.append(text[at:])
    return "".join(pieces)


def _decoded(token: str) -> str | None:
    """The printable text a base64 or base64url token decodes to, else None."""
    body = token.rstrip("=").replace("-", "+").replace("_", "/")
    body = body[:-1] if len(body) % 4 == 1 else body
    try:
        raw = base64.b64decode(body + "=" * (-len(body) % 4), validate=True)
    except (binascii.Error, ValueError):
        return None
    if not raw or sum(32 <= b < 127 or b in (9, 10, 13) for b in raw) < 0.9 * len(raw):
        return None
    return raw.decode("ascii", errors="replace")


def _encoded(text: str) -> str:
    """Redact a base64 token that decodes to something a pattern would redact."""
    def swap(m):
        token = m.group()
        if len(token) > _B64_MAX:
            return token
        plain_text = _decoded(token)
        return "[REDACTED]" if plain_text is not None and any(p.search(plain_text) for p, _ in _PATTERNS) else token
    return _B64.sub(swap, text)


def _open_after(text: str, pos: int, word: str) -> bool:
    """Whether the $' string or backtick starting at pos has no closing mark before its physical line ends."""
    stop = _EOL.search(text, pos)
    limit = stop.start() if stop else len(text)
    if word == "`":
        return text.find("`", pos + 1, limit) < 0
    i = pos + 2
    while i < limit:
        if text[i] == "\\":
            i += 2
        elif text[i] == "'":
            return False
        else:
            i += 1
    return True


def _unparsed(text: str, start: int, end: int) -> tuple[int, bool] | None:
    """Where the quoting of text[start:end] stops being safe to read, and whether it is still open at the end of its line."""
    seg = text[start:end]
    if "`" not in seg and "$'" not in seg and "\\\n" not in seg and "\\\r" not in seg:
        return None
    pos = start
    while pos < end:
        unit = _UNIT.match(text, pos, end)
        if unit is None:
            return pos, True
        word, stop = unit.group(), unit.end()
        if word == "$'":
            return pos, _open_after(text, pos, word)
        if word == "`":
            close = text.find("`", pos + 1, end)
            if close < 0 or _META.search(text, pos + 1, close):
                return pos, _open_after(text, pos, word)
            stop = close + 1
        elif word[0] == "\\" and word[-1] == "\n" and text[pos - 1] not in " \t\r\n" and stop < end and not text[stop].isspace():
            return pos, False
        pos = stop
    return None


def _at_command(text: str, pos: int) -> bool:
    """Whether the word at pos is where a shell command starts: a line start, a prompt, a separator or a prefix word."""
    while pos and text[pos - 1] in _MARKS:
        pos -= 1
    low = max(text.rfind("\n", 0, pos) + 1, pos - _OVERLONG["look_back"])
    reached = low == 0 or text[low - 1] == "\n"
    return _AT_COMMAND.search(("\n" if reached else "") + text[low:pos]) is not None


def _mark(index: int) -> str:
    """The fixed-width run of whitespace control characters that stands for the index-th joined word."""
    digits = []
    for _ in range(_MARK_WIDTH):
        index, digit = divmod(index, len(_MARKS))
        digits.append(_MARKS[digit])
    return "".join(digits)


def _joined(text: str) -> tuple[str, list[str]]:
    """The text with a backslash-newline inside a command word taken out, and the words as they were written."""
    if _MARKED.search(text) is not None:
        return text, []
    words: list[str] = []

    def swap(m: re.Match) -> str:
        word = m.group()
        if "\\" not in word or len(words) >= len(_MARKS) ** _MARK_WIDTH:
            return word
        words.append(word)
        return _mark(len(words) - 1) + _BREAK.sub("", word)
    return _SPLIT_COMMAND.sub(swap, text), words


def _restored(text: str, words: list[str]) -> str:
    """The command words put back as written, and any mark the redaction left apart from its word dropped."""
    for i, word in enumerate(words):
        text = text.replace(_mark(i) + _BREAK.sub("", word), word)
    return _MARKED.sub("", text) if words else text


def _overlong(text: str) -> str:
    """Fail closed: a command the flag patterns cannot scan to its end (long, many words, quoting not parsed) loses its rest."""
    pieces, at, seen = [], 0, 0
    while (m := _COMMAND.search(text, at)) is not None:
        seen += 1
        if seen > _OVERLONG["max_commands"]:
            pieces += [text[at:m.end()], _OVERLONG["marker"]]
            return "".join(pieces)
        end = _SEGMENT.match(text, m.end()).end()
        rest = text[m.end():end]
        if len(rest) > _OVERLONG["max_segment"]:
            pieces += [text[at:m.end()], _OVERLONG["marker"]]
            at = end
            continue
        found = (end, True) if end < len(text) and text[end] in "\"'\\" else _unparsed(text, m.end(), end)
        if found is not None and _at_command(text, m.start()):
            bad, still_open = found
            cut = max(text.rfind(c, m.end(), bad) for c in " \t\n") + 1
            pieces += [text[at:max(cut, m.end())], _OVERLONG["unparsed"]]
            at = len(text) if still_open else _LINE.match(text, bad).end()
            continue
        if len(rest) > _OVERLONG["max_word"]:
            words = _WORD.findall(rest)
            if len(words) > _OVERLONG["max_words"] or max(map(len, words), default=0) > _OVERLONG["max_word"]:
                pieces += [text[at:m.end()], _OVERLONG["marker"]]
                at = end
                continue
        pieces.append(text[at:end])
        at = end
    pieces.append(text[at:])
    return "".join(pieces)


def _secret_only(found: re.Match, replacement: str) -> str:
    """The replacement, or the match as written when the value after its label has no letter or digit (the `**` that
    closes a bold label): such a value is not a secret."""
    if replacement == r"\1[REDACTED]" and not any(c.isalnum() for c in found.group()[len(found.group(1)):]):
        return found.group()
    return found.expand(replacement)


def redact(text: str) -> str:
    """Replace secret-shaped substrings with [REDACTED], also when wrapped over lines or base64-encoded."""
    text, words = _joined(text)
    text = _overlong(_wrapped(text))
    for (pattern, replacement), tail, binary in zip(_PATTERNS, _TAILS, _BINARY_ONLY):
        if binary:
            text = pattern.sub(lambda m, r=replacement: m.group() if _decoded(m.group()) is not None else r, text)
        else:
            text = _command_sub(pattern, tail, replacement, text) if tail else \
                pattern.sub(partial(_secret_only, replacement=replacement), text)
    return _restored(_encoded(text), words)


def _command_sub(head: re.Pattern, tail: re.Pattern, replacement: str, text: str) -> str:
    """Redact every secret flag of each command the head pattern finds, not only the first."""
    pieces, at = [], 0
    while (m := head.search(text, at)) is not None:
        pieces += [text[at:m.start()], m.expand(replacement)]
        at = m.end()
        while (more := tail.match(text, at)) is not None:
            pieces.append(more.expand(replacement))
            at = more.end()
    pieces.append(text[at:])
    return "".join(pieces)


def untrusted(value) -> str:
    """An untrusted value at its entry into a line: invisible characters dropped, secrets redacted; not yet escaped."""
    return redact(scrub(str(value))[0])


def quote(text: str, limit: int = 80, words: bool = False) -> str:
    """Quote text with control characters removed, cut to limit characters including the ellipsis.

    `words` cuts before a word that does not fit whole, when the text has a space to cut at."""
    text = _CONTROL.sub("", text.replace("\t", " "))
    if len(text) > limit:
        kept = text[: limit - 3]
        if words and not text[limit - 3].isspace() and " " in kept:
            kept = kept.rsplit(" ", 1)[0]
        text = kept.rstrip(" .,;:") + "..." if words else kept + "..."
    return f'"{text}"'


def escape(text: str) -> str:
    """Text safe to write as UTF-8: surrogate-escaped bytes and lone surrogates become backslash escapes."""
    text = _LONE.sub(lambda m: f"\\u{ord(m.group()):04x}", text)
    return text.encode("utf-8", "surrogateescape").decode("utf-8", "backslashreplace")


def controls(text: str) -> str:
    """Text with every control character (C0, DEL, C1) shown as \\xNN, and U+2028 and U+2029 as \\uNNNN."""
    return _CONTROL_ALL.sub(
        lambda m: f"\\x{ord(m.group()):02x}" if ord(m.group()) < 0x100 else f"\\u{ord(m.group()):04x}", text)


def json_text(text: str) -> str:
    """JSON text with DEL and C1 written as \\u escapes, as json already writes C0; the values are unchanged."""
    return _JSON_RAW.sub(lambda m: f"\\u{ord(m.group()):04x}", text)


def inline(text: str) -> str:
    """Untrusted text for one Markdown line: escaped, control characters as \\xNN, backticks as quotes."""
    return controls(escape(text)).replace("`", "'")


def plain(text: str) -> str:
    """Untrusted text for prose in one Markdown line, outside a code span: \\ < [ ] * backslash-escaped, then inline.

    The asterisk is escaped so that only the report's own text can make bold: a `**` in a file name or a claim is not."""
    return inline(_MARKUP.sub(lambda m: "\\" + m.group(), text))


_EMPHASIS = re.compile(r"\*\*([^*]+)\*\*|__([^_]+)__")


def unmark(text: str) -> str:
    """Markdown emphasis (** ... ** and __ ... __) taken off, keeping the words it wrapped; an unmatched mark stays."""
    return _EMPHASIS.sub(lambda m: m.group(1) or m.group(2), text)


def short_id(kind: str, value: str) -> str:
    """Shorten an id for display only; kind is agent, session, child or commit."""
    if kind == "agent":
        return value[:4]
    if kind == "session":
        return value[:4] + "..."
    if kind == "child":
        return value.removeprefix("session_")[:4] + "..."
    if kind == "commit":
        return value[:7]
    raise ValueError(f"unknown id kind: {kind}")
