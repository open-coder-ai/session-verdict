"""Run alone by attribution: read pairs of Python sources as JSON on stdin and print one verdict per pair as JSON."""
import ast
import io
import json
import os
import re
import signal
import sys
import threading
import time
import tokenize

_BOM = chr(0xFEFF)


_COOKIE = re.compile(r"^[ \t\f]*#.*?coding[:=][ \t]*[-\w.]+")


def _norm(text: str) -> str:
    """A comment without trailing space and with one space after its #, except the #! #: ## #' forms, kept as written."""
    text = text.rstrip()
    if text[1:2] in ("!", ":", "#", "'") or len(text) == 1:
        return text
    return "# " + text[1:].lstrip()


def _anchors(tree: ast.AST, size: int) -> tuple[list[int], list[int], list[int], int]:
    """Per line: the innermost statement, the innermost statement with no child statement, the next statement; then END."""
    stmts = [n for n in ast.walk(tree) if isinstance(n, ast.stmt)]
    inner, leaf, nxt = [-1] * (size + 2), [-1] * (size + 2), [len(stmts)] * (size + 3)
    first = {}
    for i, node in enumerate(stmts):
        end = min(node.end_lineno or node.lineno, size + 1)
        has_child = any(isinstance(c, ast.stmt) for c in ast.iter_child_nodes(node))
        for line in range(node.lineno, end + 1):
            inner[line] = i
            if not has_child:
                leaf[line] = i
        first.setdefault(node.lineno, i)
    for line in range(size + 1, -1, -1):
        nxt[line] = first.get(line + 1, nxt[line + 1])
    return inner, leaf, nxt, len(stmts)


_SKIP = frozenset({tokenize.COMMENT, tokenize.NL, tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT, tokenize.ENCODING,
                   tokenize.ENDMARKER})
_LOOSE_OPS = frozenset("(),")
_OPEN, _CLOSE = frozenset("([{"), frozenset(")]}")


def comments(text: str, tree: ast.AST) -> tuple[list[tuple], list[tuple]]:
    """Each comment as (anchor, kind, text) on a statement, and as (kind, token index, block level) on the token stream."""
    lines = text.count("\n") + 1
    inner, leaf, nxt, _ = _anchors(tree, lines)
    loose, strict = [], []
    seen, depth, stack = 0, 0, [0]
    toks = list(tokenize.generate_tokens(io.StringIO(text).readline))
    rows: dict[int, list] = {}
    for tok in toks:
        if tok.type not in _SKIP:
            rows.setdefault(tok.start[0], []).append(tok.string)
    for tok in toks:
        if tok.type == tokenize.INDENT:
            stack.append(tok.end[1])
        elif tok.type == tokenize.DEDENT:
            if len(stack) > 1:
                stack.pop()
        elif tok.type != tokenize.COMMENT:
            if tok.type not in _SKIP and not (tok.type == tokenize.OP and tok.string in _LOOSE_OPS):
                seen += 1
            if tok.type == tokenize.OP:
                depth += tok.string in _OPEN
                depth -= (tok.string in _CLOSE) and depth > 0
        else:
            row, own = tok.start[0], not tok.line[: tok.start[1]].strip()
            if (row == 1 and tok.string.startswith("#!")) or (own and row <= 2 and _COOKIE.match(tok.line)):
                loose.append(("exact", row, tok.string.rstrip()))
                strict.append(("exact",))
                continue
            at = (leaf if own else inner)[row] if row <= lines + 1 else -1
            loose.append((at if at >= 0 else nxt[min(row, lines + 1)], "own" if own else "trail", _norm(tok.string)))
            level = (len(stack) if depth else sum(c <= tok.start[1] for c in stack)) - 1
            strict.append(("own", seen, level) if own else ("trail", seen, 0, tuple(rows.get(row, ()))))
    return loose, strict


class _Late(Exception):
    """Raised by the alarm when one pair has used its time."""


def _parse(text: str) -> ast.AST | None:
    """The tree of text, or None when it does not parse."""
    try:
        return ast.parse(text)
    except (SyntaxError, ValueError):
        return None


def judge(before: str, after: str) -> str:
    """same when one ast.dump and each comment keeps its statement and token place; skip when a comment moved only among tokens or neither side parses."""
    if before.startswith(_BOM) != after.startswith(_BOM):
        return "differ"
    before, after = before.removeprefix(_BOM), after.removeprefix(_BOM)
    try:
        tree_b, tree_a = _parse(before), _parse(after)
        if tree_b is None and tree_a is None:
            return "skip"
        if tree_b is None or tree_a is None or ast.dump(tree_b) != ast.dump(tree_a):
            return "differ"
        (loose_b, strict_b), (loose_a, strict_a) = comments(before, tree_b), comments(after, tree_a)
        if loose_b != loose_a:
            return "differ"
        return "same" if strict_b == strict_a else "skip"
    except (RecursionError, MemoryError, _Late):
        return "skip"
    except (SyntaxError, ValueError, tokenize.TokenError):
        return "differ"


def _trivial(test: ast.expr) -> bool:
    """An assert (or a check) that cannot fail: a constant that is true."""
    return isinstance(test, ast.Constant) and bool(test.value)


def _checks(func: ast.AST) -> int:
    """How many checks a test function makes: its asserts that can fail, its assert* and fail() calls, and its
    `raises` and `warns` blocks."""
    count = 0
    for node in ast.walk(func):
        if isinstance(node, ast.Assert):
            count += not _trivial(node.test)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            count += node.func.attr.startswith("assert") or node.func.attr == "fail"
        elif isinstance(node, ast.withitem) and isinstance(node.context_expr, ast.Call):
            name = getattr(node.context_expr.func, "attr", getattr(node.context_expr.func, "id", ""))
            count += name in ("raises", "warns", "assertRaises", "assertWarns")
    return count


def _tests(text: str) -> dict[str, int] | None:
    """Per test function (test*, at the top or in a class), its qualified name and its number of checks; None when the
    text does not parse."""
    tree = _parse(text.removeprefix(_BOM))
    if tree is None:
        return None
    found: dict[str, int] = {}

    def visit(body, prefix: str) -> None:
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
                found[prefix + node.name] = _checks(node)
            elif isinstance(node, ast.ClassDef):
                visit(node.body, f"{prefix}{node.name}.")

    visit(tree.body, "")
    return found


def count_tests(before: str, after: str) -> str:
    """`<tests before>:<checks before>:<tests after>:<checks after>:<w>` where w is 1 when a test that is in both has
    fewer checks after; `skip` when either side does not parse or is too deep to read."""
    try:
        old, new = _tests(before), _tests(after)
    except (RecursionError, MemoryError, _Late):
        return "skip"
    except (SyntaxError, ValueError):
        return "skip"
    if old is None or new is None:
        return "skip"
    weaker = any(new[name] < n for name, n in old.items() if name in new)
    return f"{len(old)}:{sum(old.values())}:{len(new)}:{sum(new.values())}:{int(weaker)}"


def _answer(entry: list) -> str:
    """The child's answer for one request: [before, after] is a comparison of two sources, ["tests", before, after] a
    count of the tests and checks in them."""
    return count_tests(entry[1], entry[2]) if len(entry) == 3 and entry[0] == "tests" else judge(*entry)


def _alarm(_signum, _frame) -> None:
    """Stop the pair being judged."""
    raise _Late


_GRACE = 1.0  # seconds a pair that was told to stop may take before the child ends itself


class _Watch:
    """The per-pair budget where there is no SIGALRM (Windows): a thread that raises _Late in the judging thread when
    the budget is spent, and ends the whole child when that thread does not stop within the grace (it is inside one
    long C call, which no exception can reach). The parent reads a child that ends so as not compared, never as same."""

    def __init__(self, seconds: float) -> None:
        import ctypes  # the async exception is the only way to stop a Python loop from another thread
        self._raise = ctypes.pythonapi.PyThreadState_SetAsyncExc
        self._py_object = ctypes.py_object  # no argtypes: None is then a NULL, which clears
        self._target = ctypes.c_ulong(threading.get_ident())
        self._lock, self._over, self._fired = threading.Lock(), threading.Event(), False
        self._seconds = seconds
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        if self._over.wait(self._seconds):
            return
        with self._lock:
            if self._over.is_set():
                return
            self._fired = True
            self._raise(self._target, self._py_object(_Late))
        if not self._over.wait(_GRACE):
            sys.stderr.write("ast_compare: a pair did not stop in time\n")
            sys.stderr.flush()
            os._exit(70)

    def stop(self) -> None:
        """The pair is done: no more raising, and a _Late that was raised and not yet seen is taken back."""
        with self._lock:
            self._over.set()
            if self._fired:
                self._raise(self._target, None)


def _limit_memory(nbytes: int) -> None:
    """Windows: cap this process's memory with a job object, or end the child (it never runs unlimited)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("winfs_for_compare", os.path.join(os.path.dirname(__file__), "winfs.py"))
    winfs = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = winfs
    try:
        spec.loader.exec_module(winfs)
        winfs.limit_own_memory(nbytes)
    except OSError as exc:
        sys.stderr.write(f"ast_compare: could not limit memory to {nbytes} bytes: {exc}\n")
        sys.exit(71)


def _judge_timed(entry: list, seconds: float) -> str:
    """_answer() under a _Watch."""
    watch = _Watch(seconds)
    try:
        try:
            return _answer(entry)
        finally:
            watch.stop()
    except _Late:
        watch.stop()
        return "skip"


def main() -> None:
    """Print the JSON list of judge answers for the JSON list of [before, after] pairs on stdin.

    argv: seconds per pair, seconds in all, and (Windows only) the memory cap in bytes. The budget is SIGALRM where
    there is one and a timer thread where there is not; with a budget and neither, the child ends with an error."""
    pair_s, total_s = (float(x) for x in sys.argv[1:3]) if len(sys.argv) > 2 else (0.0, 0.0)
    if len(sys.argv) > 3:
        _limit_memory(int(sys.argv[3]))
    timed = pair_s > 0
    alarm = timed and hasattr(signal, "setitimer")
    if timed and not alarm and not hasattr(__import__("ctypes"), "pythonapi"):
        sys.stderr.write("ast_compare: no way to limit the time of a pair here\n")
        sys.exit(72)
    if alarm:
        signal.signal(signal.SIGALRM, _alarm)
    started, answers = time.monotonic(), []
    for entry in json.loads(sys.stdin.read()):
        left = total_s - (time.monotonic() - started) if timed else 1.0
        if left <= 0:
            answers.append("skip")
            continue
        if not alarm:
            answers.append(_judge_timed(entry, min(pair_s, left)) if timed else _answer(entry))
            continue
        signal.setitimer(signal.ITIMER_REAL, min(pair_s, left))
        try:
            answers.append(_answer(entry))
        except _Late:
            answers.append("skip")
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
    print(json.dumps(answers))


if __name__ == "__main__":
    main()
