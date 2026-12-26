"""Shell parser: the command record, the nesting tree and the unwrapping of a call."""

import os
from dataclasses import dataclass

from .shell_data import _ASSIGN, _LAUNCHERS, _LIMITS
from .shell_lex import _TooBig


@dataclass(frozen=True)
class SimpleCommand:
    """One simple command, its writes, its place in a pipeline, its link onward, whether it is backgrounded, its `NAME=value` env."""

    argv: tuple[str, ...]
    cwd: str | None
    writes: tuple[str, ...]
    unresolved_writes: int
    pipeline_index: int
    pipeline_length: int
    connector: str | None = None
    background: bool = False
    home_writes: tuple[str, ...] = ()
    unparsed: bool = False
    groups: tuple[str, ...] = ()
    env: tuple[str, ...] = ()
    # the texts of the `$( )`, backtick and `<( )` substitutions in the command's other words and redirect targets:
    # each runs a command of its own (`echo $(git push -f)`); the judge's reader leaves them in their words
    subs: tuple[str, ...] = ()
    # the paths a script written out in the command opens to write (also in `writes`), and whether that script is
    # read in full: it then writes nothing else
    script_writes: tuple[str, ...] = ()
    script_read: bool = False
    # write targets under a home folder, as written (`$HOME/x`, `~name/x`): for the safety section only
    said_writes: tuple[str, ...] = ()


def _tree(toks, i, closer, depth=0):
    """Build (pipeline stages, operator after them) pairs; a stage is a command or a group. Returns (chains, i).
    Groups nested past max_group_depth are left unparsed (_TooBig), so the recursion stays inside Python's limit."""
    if depth > _LIMITS["max_group_depth"]:
        raise _TooBig("groups are nested too deeply")
    chains, chain, stage = [], [], {"words": [], "redirs": [], "group": None}

    def end_stage():
        nonlocal stage
        chain.append(stage)
        stage = {"words": [], "redirs": [], "group": None}

    def end_chain(op):
        nonlocal chain
        if len(chain) > 1 or chain[0]["words"] or chain[0]["redirs"] or chain[0]["group"]:
            chains.append((chain, op))
        chain = []

    while i < len(toks):
        kind, val = toks[i][0], toks[i][1]
        i += 1
        if kind == "redir":
            stage["redirs"].append(toks[i - 1])
        elif kind == "w":
            if not stage["words"] and not stage["group"] and val[0] in ("{", "}") and not val[1]:
                if val[0] == "}":
                    if closer == "}":
                        break
                    continue
                inner, i = _tree(toks, i, "}", depth + 1)
                stage["group"] = ("{", inner)
            else:
                if stage["group"]:  # a word after a group: a `case` arm in brackets, read as its own command
                    end_stage()
                    end_chain(";")
                stage["words"].append(val)
        elif val == "(" and not stage["words"] and not stage["group"]:
            inner, i = _tree(toks, i, ")", depth + 1)
            stage["group"] = ("(", inner)
        elif val == ")" and closer == ")":
            break
        elif val == "|":
            end_stage()
        else:
            end_stage()
            end_chain(val)
    end_stage()
    end_chain(None)
    return chains, i


def _flatten(chains, outer=None, after=None, background=False):
    """Yield (words, redirs, index, length, solo, connector, background) per command and ("push"/"pop", ...) markers."""
    # the operator that ends each chain's and-or list, found once from the right
    enders = [None] * len(chains)
    for n in range(len(chains) - 1, -1, -1):
        enders[n] = enders[n + 1] if n < len(chains) - 1 and chains[n][1] in ("&&", "||") else chains[n][1]
    for n, (chain, op) in enumerate(chains):
        # an & ending the and-or list backgrounds every pipeline in it, and everything inside them
        bg = background or enders[n] == "&"
        # the last chain of a group (or of the line) links through what follows the group (None at the end)
        op = after if n == len(chains) - 1 else op
        for k, stage in enumerate(chain):
            pos = outer if outer and (outer[1] > 1 or len(chain) == 1) else (k, len(chain))
            link = "|" if k < len(chain) - 1 else op
            if stage["group"]:
                kind, inner = stage["group"]
                yield ("push", kind)
                yield from _flatten(inner, pos, link, bg)
                yield ("pop", kind, stage["redirs"])
            else:
                yield (stage["words"], stage["redirs"], pos[0], pos[1], len(chain) == 1, link, bg)


def _unwrap(words, env=None):
    """Drop leading assignments and launchers; a launcher with an option outside its list stays, a run of nothing."""
    s, n, depth = 0, len(words), 0
    while True:
        while s < n and _ASSIGN.match(words[s][0]):
            _note(env, words[s])
            s += 1
        spec = _LAUNCHERS.get(os.path.basename(words[s][0]) if s < n else "")
        if spec is None:
            return words[s:]
        depth += 1
        if depth > _LIMITS["max_wrapper_depth"]:
            raise _TooBig("too many wrappers")
        i = s + 1
        if "subcommand" in spec:
            if n - s < 2 or words[s + 1][0] != spec["subcommand"]:
                return words[s:]
            i = s + 2
        while i < n:
            word = words[i][0]
            if word == "--":
                i += 1
                break
            if spec.get("assignments") and _ASSIGN.match(word):
                _note(env, words[i])
                i += 1
                continue
            if not word.startswith("-"):
                break
            name, eq, _ = word.partition("=")
            arity = spec["options"].get(name)
            if arity is None or (eq and not arity):
                return words[s:]
            i += 1 + (arity and not eq)
        s = i + spec.get("operands", 0)


def _set_exports(args):
    """Whether `set` turns allexport on (`-a`, `-ea`, `-o allexport`), so a later assignment is exported."""
    words = [a[0] for a in args]
    return any(w.startswith("-") and not w.startswith("--") and "a" in w[1:] for w in words) \
        or any(w == "allexport" for w in words)


def _note(env, word):
    """Record a leading `NAME=value` word in env when a list is being kept."""
    if env is not None:
        env.append(word[0])
