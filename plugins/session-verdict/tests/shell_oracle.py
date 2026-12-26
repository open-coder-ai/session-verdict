"""Random command lines, and what bash itself says each stand-in program gets (a helper, not a test file).

The lines call only stand-in programs that write their words to a log, in an empty folder with a PATH of its own.
"""

import os
import random
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor

from session_verdict.shell_unwrap import unwrapped

PROGRAMS = ("p1", "p2", "p3", "p4")
REAL = ("bash", "sh", "xargs", "cat")
_STAND_IN = """#!__BASH__
trap '' PIPE
r=${0##*/}
for a; do r+=$'\\x1f'$a; done
printf '%s\\x1e' "$r" >>"$STAND_IN_LOG.$$"
echo o 2>/dev/null
exit 0
"""


def folder(root):
    """A PATH folder holding the stand-ins, a shell and xargs, and nothing else."""
    bin_ = os.path.join(root, "bin")
    os.makedirs(bin_, exist_ok=True)
    text = _STAND_IN.replace("__BASH__", shutil.which("bash"))
    for name in PROGRAMS:
        with open(os.path.join(bin_, name), "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(os.path.join(bin_, name), 0o755)
    for name in REAL:
        os.symlink(shutil.which(name), os.path.join(bin_, name))
    return bin_


def bash_says(line, bin_, work):
    """(the argv of every stand-in that ran, bash's stderr)."""
    os.makedirs(work, exist_ok=True)
    log = os.path.join(work, "log")
    env = {"PATH": bin_, "STAND_IN_LOG": log, "HOME": work, "LC_ALL": "C"}
    done = subprocess.run([os.path.join(bin_, "bash"), "--norc", "--noprofile", "-c", line], cwd=work, env=env,
                          capture_output=True, timeout=10, stdin=subprocess.DEVNULL, check=False)
    # one file for each stand-in: bash writes a record with a line break in pieces, and another could land between them
    raw = ""
    for name in sorted(n for n in os.listdir(work) if n.startswith("log.")):
        with open(os.path.join(work, name), "rb") as fh:
            raw += fh.read().decode(errors="replace")
        os.remove(os.path.join(work, name))
    return [tuple(r.split("\x1f")) for r in raw.split("\x1e") if r], done.stderr.decode(errors="replace")


class Lines:
    """A seeded maker of command lines; `seen` collects the features of the line being made."""

    def __init__(self, seed, without=()):
        self.r, self.seen, self.without = random.Random(seed), set(), frozenset(without)

    def pick(self, *pairs):
        name, make = self.r.choice([p for p in pairs if p[0] not in self.without])
        if name:
            self.seen.add(name)
        return make()

    def chars(self):
        return "".join(self.r.choice(["a", "b", " ", ")", "(", ";", "|", "&", "#", "<", ">", "}", "{", "'"])
                       for _ in range(self.r.randint(1, 4)))

    def word(self, depth, inside):
        plain = ("", lambda: self.r.choice(["a", "-n", "x.txt", "k=v", "+5p", "a,b"]))
        options = [
            plain, plain, plain,
            ("single", lambda: "'" + self.chars().replace("'", '"') + "'"),
            ("double", lambda: '"' + self.chars() + '"'),
            ("backslash", lambda: "a\\" + self.r.choice(")(;|&#'\"`<> $\\")),
            ("ansi", lambda: "$'" + self.chars().replace("'", "\\'") + "'"),
            ("hash-in-word", lambda: self.r.choice(["a#b", "a#)", "${#v}", "$#"]) if not inside else "a#b"),
            ("brace-param", lambda: self.r.choice(['"${v:-)}"', "${v:-a}", '"${v:-\'}"', "${v:-'}'}", '"${v#*)}"'])),
            ("arithmetic", lambda: self.r.choice(["$((1+(2*3)))", "$((1<<2))", "$[1+2]"])),
            ("continuation", lambda: "a\\\nb"),
        ]
        if depth < 2:
            options += [
                ("substitution", lambda: "$(" + self.script(depth + 1) + ")"),
                ("quoted-substitution", lambda: '"x $(' + self.script(depth + 1) + ') y"'),
                ("backtick", lambda: "`" + self.simple(2, True) + "`") if "`" not in inside else plain,
                ("process-substitution", lambda: "<(" + self.script(depth + 1) + ")"),
            ]
        return self.pick(*options)

    def simple(self, depth, inside=""):
        words = [self.r.choice(PROGRAMS)]
        words += [self.word(depth, inside or ("y" if depth else "")) for _ in range(self.r.randint(0, 2))]
        return " ".join(words)

    def command(self, depth):
        s = lambda: self.simple(depth)
        inner = lambda: self.script(depth + 1)
        options = [("", s)] * 6
        options += [
            ("assignment", lambda: "v=" + self.word(depth, "") + "; " + s()),
            ("list", lambda: s() + self.r.choice([" &&\n", " |\n", ";\n# )\n", " |& ", " &\\\n& "]) + s()),
            ("redirect", lambda: s() + self.r.choice([" >out", " 2>&1", " >>'o)t'", " 2>/dev/null", " <<<'a)'"])),
        ]
        if depth < 2:
            options += [
                ("subshell", lambda: "(" + inner() + ")"),
                ("group", lambda: "{ " + inner() + "; }"),
                ("if", lambda: "if " + s() + "; then " + inner() + "; fi"),
                ("for", lambda: "for i in a 'b)'; do " + inner() + "; done"),
                ("case", lambda: "case a in " + self.r.choice(["a", "(a", "'a'|b", "*"]) + ") " + inner() + " ;; esac"),
                ("function", lambda: "f() { " + inner() + "; }; f"),
                ("shell-c", lambda: self.r.choice(["bash -c ", "sh -ec "]) + quote(inner())),
                ("eval", lambda: "eval " + quote(inner())),
                ("xargs", lambda: s() + " | xargs " + self.r.choice(["", "-n1 ", "-I{} "]) + self.simple(2)),
                ("comment", lambda: s() + " # " + self.chars() + self.r.choice(["", " `", " $(", ' "']) + "\n" + s()),
                ("heredoc", lambda: self.heredoc(s(), depth)),
                ("test", lambda: "[[ a == @(a|b) ]]; " + s() if self.r.random() < .3 else "[[ a != ')' ]] && " + s()),
                ("arithmetic-command", lambda: "(( 1 + (2) )); " + s()),
                ("negation", lambda: "! " + s() + "; " + s()),
                ("loop", lambda: self.r.choice(["while " + s() + "; do " + inner() + "; break; done",
                                                "for i in $(" + s() + "); do " + inner() + "; done",
                                                "if " + s() + "\nthen\n" + inner() + "\nfi"])),
                ("array", lambda: "a=(" + self.word(depth, "") + " " + self.word(depth, "") + "); " + s()),
                ("keyword-group", lambda: "if " + s() + "; then { " + inner() + "; }; fi"),
                ("assigned-text", lambda: "v=" + self.r.choice(["a$(" + s() + ")", '"x $(' + s() + ') y"']) + "; " + s()),
            ]
        return self.pick(*options)

    def heredoc(self, head, depth):
        mark = self.r.choice(["EOF", "'EOF'", '"E"', "\\EOF", "-EOF"])
        end = mark.strip("'\"\\-")
        body = self.r.choice(["a)", "don't", "(", '"', "`", "# x", "a\\"]) if mark != "EOF" else \
            self.r.choice(["a)", "don't", "(", '"', "# x", "$(" + self.simple(2, True) + ")"])
        return head + " <<" + mark + "\n" + body + "\n" + end + "\n" + self.simple(depth)

    def script(self, depth):
        parts = [self.command(depth)]
        while self.r.random() < (.35 if depth == 0 else .2):
            join = self.r.choice(["; ", " && ", " | ", "\n", " & "])
            self.seen.add({"\n": "newline"}.get(join, ""))
            tail = self.simple(depth) if join == " | " else self.command(depth)
            parts += [join if not parts[-1].endswith("\n") else "", tail]
        return "".join(parts)

    def line(self):
        self.seen = set()
        text = self.script(0)
        return text, frozenset(self.seen - {""})


class Forms(Lines):
    """Lines of two forms only: a shell's `-c` text written with or holding `$'..'`, and a here-document whose
    delimiter is not quoted and whose body has backslashes."""

    PIECES = ("p1 a", "p2 $'b c'", "p3 'x$'", 'p4 "y$"', "p1 $'q\\'r'", "p2 \\$z", "p3 $(p4 $'s')")
    BODY = ("a", "a\\", "a\\\\", "EO\\", "F", "EOF\\", "", "\\$(p1 x)", "\\\\$(p2 y)", "$\\", "(p3 z)",
            "`p1 \\`p2\\``", "`p3 \\$h`", "$(p4 'q\\$x' \"\\$y\")", "<(p1 n)", "'$(p2 m)'", "\\`p3\\`",
            "$(p1 a\\", "b)", "$(cat <<X", "X", "p4 k", "x\\")

    def ansi_text(self, text):
        """text as one `$'..'` word, a blank now and then written as its code, rarely with a NUL in it."""
        out = text.replace("\\", "\\\\").replace("'", "\\'").replace("\n", "\\n")
        out = "".join(self.r.choice([" ", "\\x20", "\\040"]) if c == " " else c for c in out)
        if self.r.random() < .15:
            cut = self.r.randrange(len(out) + 1)
            if not out[:cut].endswith("\\"):
                out = out[:cut] + self.r.choice(["\\0", "\\x0", "\\400"]) + out[cut:]
        return "$'" + out + "'"

    def shell_c(self):
        parts = [self.r.choice(self.PIECES) for _ in range(self.r.randint(1, 3))]
        text = parts[0] + "".join(self.r.choice(["; ", " && ", "\n"]) + p for p in parts[1:])
        word = self.ansi_text(text) if self.r.random() < .5 else quote(text)
        return self.r.choice(["bash -c ", "sh -c ", "sh -ec "]) + word

    def here(self):
        dash = self.r.random() < .3
        inside = self.r.random() < .15
        # in `$( )` no body has a `)` of its own: the plain bracket count, read as well, would close there
        pool = [p for p in self.BODY if ")" not in p] if inside else self.BODY
        body = [self.r.choice(["", "\t"] if dash else [""]) + self.r.choice(pool) for _ in range(self.r.randint(1, 4))]
        line = "\n".join(["cat <<" + ("-" if dash else "") + "EOF", *body, "\tEOF" if dash else "EOF", "p4 after"])
        return "echo $(" + line + "\n)" if inside else line

    def line(self):
        name, make = self.r.choice([("shell-c", self.shell_c), ("heredoc", self.here)])
        return make(), frozenset({name})


def quote(text):
    """text as one single-quoted word."""
    return "'" + text.replace("'", "'\\''") + "'"


def _matches(said, read):
    """Whether the words read can be the words bash gave; a word holding an expansion stands for any words."""
    if not read:
        return not said
    head = read[0]
    if "$" in head or "`" in head or head.startswith(("<(", ">(")):
        return any(_matches(said[n:], read[1:]) for n in range(len(said) + 1))
    return bool(said) and said[0] == head and _matches(said[1:], read[1:])


def judge(line, said):
    """(kind, detail) of the worst difference between bash and the reader, or None."""
    got = unwrapped(line, "/w")
    cmds = [u for u in got if u.command.argv and u.command.argv[0] in PROGRAMS]
    marked = sorted({u.unreadable for u in got if u.unreadable})
    missing = []
    for argv in said:
        if not any(u.command.argv[0] == argv[0] and (u.stdin_args and argv[: len(u.command.argv)] == u.command.argv
                   or u.stdin_args or _matches(list(argv), list(u.command.argv))) for u in cmds):
            missing.append(argv)
    if missing:
        unseen = [a for a in missing if sum(u.command.argv[0] == a[0] for u in cmds) < sum(s[0] == a[0] for s in said)]
        kind = ("unread" if marked else "unseen") if unseen else "words"
        return kind, f"missing {(unseen or missing)[0]!r} {marked}"
    ran = [a[0] for a in said]
    extra = [u.command.argv for u in cmds if u.command.argv[0] not in ran and not u.unreadable]
    if extra:
        return "ghost", f"read but never ran {extra[0]!r}"
    return None


def walk(seed, count, root, workers=8, without=(), lines_of=Lines):
    """(line, features, kind, detail, number) of each difference over count made lines, and how many lines bash took."""
    bin_ = folder(root)
    maker = lines_of(seed, without)
    lines = [maker.line() for _ in range(count)]

    def one(item):
        n, (line, seen) = item
        said, err = bash_says(line, bin_, os.path.join(root, f"w{n}"))
        if "syntax error" in err or "command substitution:" in err or "unexpected" in err or "bad substitution" in err:
            return "rejected"
        found = judge(line, said)
        return None if found is None else (line, seen, *found, n)

    with ThreadPoolExecutor(workers) as pool:
        out = list(pool.map(one, enumerate(lines)))
    return [o for o in out if o and o != "rejected"], count - out.count("rejected")
