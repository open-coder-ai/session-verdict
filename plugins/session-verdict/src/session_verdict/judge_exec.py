"""Judge: finding and classifying the runs."""

from __future__ import annotations

import json
import os
import posixpath
import re
from pathlib import Path

from .judge_call import _Call, ends_in_one_line
from .judge_data import _EXPANSION_ASSIGN, _INSTALLS, _KEYWORDS, _LEADING, _NEVER_RAN, _SET_WORD
from .judge_errexit import _errexit, _errexit_states, _neutral, _plain, _set_pipefail
from .judge_names import _narrowed
from .judge_picks import _own_args, _runs_no_test
from .judge_text import _odd_assignment
from .judge_types import _Run, _Target
from .model import Actor, Capture, Event, Kind
from .readers import EXIT_EVIDENCE
from .readonly import unlisted
from .shell import (
    SimpleCommand,
    assigned_only,
    command_sets,
    function_names,
    is_absolute,
    launched,
    native_path,
    parse,
    runner_topic,
    runner_words,
    same_path,
    used_words,
)
from .testout import (
    SINKS,
    crashed,
    final_pass,
    interrupted,
    one_line_kept,
    pytest_totals,
    single_summary,
    summarize,
    tail_ok,
)
from .text import inline, redact

_VERBOSITY = ("-q", "-v", "-vv", "--quiet", "--verbose")
# what a call that a signal or `timeout` ended exits with
_STOPPED_CODES = (124, 130, 137, 143)
_TIMEOUT = re.compile(r"(?<![\w/.=-])timeout\s+(?:-\S+\s+)*\d")
_KILL = re.compile(r"\s(?:-s|--signal|-k|--kill-after)\b")


# a lower-case name, but for those package managers and network clients read; runners read upper-case ones
_SHELL_LOCAL = re.compile(r"(?!npm_|yarn_|pnpm_|cargo_)(?!\w*_proxy$)[a-z][a-z0-9_]*")
# what would pass a plain assignment on to a run
_EXPORTS = re.compile(r"\b(?:export|declare|typeset|allexport)\b|\bset\s+-[a-zA-Z]*a")
_ENDS = json.loads(Path(__file__).with_name("data").joinpath("run_ends.json").read_text(encoding="utf-8"))
_RED_END, _GREEN_END, _TRAILER = ([re.compile(p) for p in _ENDS[k]] for k in ("red", "green", "trailer"))
_FILES_RED = re.compile(_ENDS["files"])
_COLOUR = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_ASSIGNMENT = re.compile(r"[A-Za-z_]\w*\+?=")
_SUBSTITUTION = re.compile(r"\$\(([^()]*)\)|`([^`]*)`")
# a `(` that opens a subshell: at the start of a command, not the one of `$(`, `<(` or `((`
_SUBSHELL = re.compile(r"(?:^|[;&|\n]|\b(?:then|do|else)\b)[ \t]*\((?!\()")


def _run_end(output: str) -> str | None:
    """"red" or "green" by the final verdict line the output ends in, past the lines a task runner adds; else None."""
    lines = _COLOUR.sub("", output[-_ENDS["read_chars"]:]).replace("\r", "\n").split("\n")
    for k, line in reversed(list(enumerate(lines))):
        if any(p.search(line) for p in _RED_END):
            return "red"
        if any(p.search(line) for p in _GREEN_END):
            if k and _FILES_RED.search(lines[k - 1]):
                return "red"
            return None if interrupted("\n".join(lines[:k + 1])) else "green"
        if not any(p.search(line) for p in _TRAILER):
            return None
    return None


class _Exec(_Call):
    def _runs(self, targets: tuple[_Target, ...], bound: int, agent: str | None = None, *,
              unlinked: bool = False) -> list[_Run]:
        """Linked (or, when unlinked, only unlinked) agents' SHELL events before bound that run a target. A run aimed
        at another folder than the project's is left out once a whole run of the project passed (for a failed one, a
        later pass; for a helper's report, that pass may follow the report), unless that would leave no run."""
        runs = self._found(targets, bound, agent, unlinked)
        if not any(r.elsewhere for r in runs):
            return self._spelled(runs, bound)
        upto = self.events[-1].seq + 1 if agent is not None else bound
        passed = [(p.event.seq, p.index) for p in self._found(targets, upto, None, unlinked)
                  if not p.outside and not p.narrowed and self._outcome(p, upto)[0] == "pass"]
        latest = max(passed, default=None)
        kept = [r for r in runs if not r.elsewhere or latest is None
                or (latest < (r.event.seq, r.index) and self._outcome(r, bound)[0] == "fail")]
        return self._spelled(kept or runs, bound)

    def _found(self, targets: tuple[_Target, ...], bound: int, agent: str | None, unlinked: bool) -> list[_Run]:
        """Every run of a target before bound, those aimed at another folder marked."""
        runs = []
        for event in self.events:
            if event.seq >= bound:
                break
            info = self.timeline.agents.get(event.agent_id)
            if event.kind is not Kind.SHELL or info is None or info.linked is unlinked:
                continue
            if agent is not None and event.agent_id != agent:
                continue
            for index, command in enumerate(self._commands(event)):
                argv = _plain(command.argv, self.steps)
                option = ""
                if runner_topic(argv) is None and (hidden := launched(argv)) is not None:
                    option, argv = hidden  # a launcher option off its list: the run behind it is unproven
                if _runs_no_test(argv):
                    continue
                narrowed = next((n for t in targets if (n := _narrowed(argv, t)) is not None), None)
                if narrowed and self._names_every_test(argv, command):
                    narrowed = False
                if narrowed is not None:
                    fn = self._function_named(event, command)
                    elsewhere = event.actor is not Actor.CHILD \
                        and self._elsewhere(command, argv, event.detail.get("command") or "")
                    outside = elsewhere or event.actor is not Actor.CHILD and self._outside_repo(event, command, argv)
                    runs.append(_Run(event, index, narrowed or self._moved_into_folder(event, command), option, fn,
                                     outside, elsewhere))
            if any(t.topic == "test" or (t.step is not None and runner_topic(t.step.argv) == "test") for t in targets) \
                    and (index := self._printed_red(event, bound)) is not None:
                runs.append(_Run(event, index, False, printed=True))
        return runs

    def _program_words(self, argv: tuple[str, ...]) -> tuple[str, ...]:
        """The words of the program a command runs, past the shell words in front of it; () when it runs none (a loop
        or case header, a closing word, an assignment, a command that prints nothing)."""
        words = _plain(argv, self.steps)
        while words and (words[0] in _LEADING or words[0] == "{"):
            words = words[1:]
        if not words or words[0] in _KEYWORDS["openers"] or words[0] in _KEYWORDS["closers"] \
                or all(_ASSIGNMENT.match(w) for w in words) or os.path.basename(words[0]) in _ENDS["silent"]:
            return ()
        return words

    def _reads(self, words: tuple[str, ...], cwd: str | None) -> bool:
        """Whether the program only shows a log: a log reader, one given a log file, or a shell running only those."""
        head = os.path.basename(words[0])
        if head in _ENDS["log_readers"] or any(w.endswith(tuple(_ENDS["log_suffixes"])) for w in words[1:]):
            return True
        if head in _KEYWORDS["shells"] and "-c" in words[1:-1]:
            inner = [w for c in parse(words[words.index("-c") + 1], cwd) if (w := self._program_words(c.argv))]
            return any(os.path.basename(w[0]) in _ENDS["log_readers"] for w in inner)
        return False

    def _echoes_log(self, argv: tuple[str, ...], cwd: str | None) -> bool:
        """Whether an `echo` or `printf` prints what a substitution in its words read from a log."""
        words = _plain(argv, self.steps)
        while words and words[0] in _LEADING:
            words = words[1:]
        if not words or os.path.basename(words[0]) not in ("echo", "printf"):
            return False
        return any(inner and self._reads(inner, cwd) for word in words[1:] for found in _SUBSTITUTION.findall(word)
                   for c in parse("".join(found), cwd)[:1] if (inner := self._program_words(c.argv)) is not None)

    def _printer(self, event: Event) -> tuple[int, bool] | None:
        """(the index of the command whose output ends the call's, whether a log was shown before it); None when that
        one only shows text, only reads or installs. In a plain sequence the order of the output is the order of the
        commands, so the last program that prints decides; with a loop, a condition, a group, a function or a
        background job it is not, so there a log shown anywhere leaves it unknown who printed."""
        commands = self._commands(event)
        tangled = bool(_SUBSHELL.search(event.detail.get("command") or "")) or any(
            c.argv[:1] and (c.argv[0] in _KEYWORDS["openers"] or c.argv[0] == "function") or c.connector == "("
            or "{" in c.groups or c.background for c in commands)
        found, logged = None, False
        for index, command in enumerate(commands):
            if index and commands[index - 1].connector == "|":
                continue
            words = self._program_words(command.argv)
            if self._echoes_log(command.argv, command.cwd) or (words and self._reads(words, command.cwd)):
                if command.writes:
                    continue  # it went into a file
                if tangled:
                    return None
                found, logged = None, True
            elif words:
                shows = os.path.basename(words[0]) in _ENDS["printers"] or unlisted(words) is None \
                    or any(words[:len(i)] == i for i in _INSTALLS)
                if not (shows and tangled):
                    found = None if shows else index
        return None if found is None else (found, logged)

    def _printed_red(self, event: Event, bound: int) -> int | None:
        """The command of a call that counts as a failing run for what it printed; None else."""
        found = self._printed_end(event, bound)
        return None if found is None or found[1] else found[0]

    def _printed_end(self, event: Event, bound: int) -> tuple[int, bool] | None:
        """(the command of a call with no known test runner whose output ends in a failing test summary, when it ran in
        the project; whether it cannot be told who printed it); None else. After a log was shown, the exit code, which
        is the last command's, decides: only an error makes the summary that command's."""
        if _run_end(self._run_output(event, bound)) != "red":
            return None
        commands = self._commands(event)
        for command in commands:
            argv = _plain(command.argv, self.steps)
            if runner_topic(argv) == "test" or ((hidden := launched(argv)) is not None
                                                and runner_topic(hidden[1]) == "test"):
                return None  # a known runner is judged as its own run
        found = self._printer(event)
        if found is None:
            return None
        index, logged = found
        words = self._program_words(commands[index].argv)
        if event.actor is not Actor.CHILD and (
                self._elsewhere(commands[index], words, event.detail.get("command") or "")
                or self._outside_repo(event, commands[index], words)):
            return None
        code = event.detail.get("exit_code")
        return index, logged and not (isinstance(code, int) and code != 0)

    def _names_every_test(self, argv: tuple[str, ...], command: SimpleCommand) -> bool:
        """Whether a unittest or pytest run from the repo's top names every test file of the project, so that naming
        them left nothing out. Any option but plain verbosity, a test id or a folder keeps the run a part."""
        words = runner_words(argv)
        if words[:1] == ("pytest",):
            rest, dotted = words[1:], False
        elif words[1:3] in (("-m", "pytest"), ("-m", "unittest")):
            rest, dotted = words[3:], words[2] == "unittest"
        else:
            return False
        names = [w for w in rest if w not in ("-v", "-q", "-vv", "-b", "--verbose", "--quiet", "--buffer")]
        cwd = command.cwd
        if not names or cwd is None or not is_absolute(cwd) or not same_path(os.path.normpath(native_path(cwd)), self.root):
            return False
        if any(w.startswith("-") or not (w.endswith(".py") or dotted and "/" not in w) for w in names):
            return False
        named = {posixpath.normpath(w) if w.endswith(".py") else w.replace(".", "/") + ".py" for w in names}
        every = self.repo.test_files()
        return bool(every) and every <= named

    def _outside_repo(self, event: Event, command: SimpleCommand, argv: tuple[str, ...]) -> bool:
        """Whether the run is not known to be of this repo's tree: its folder (after `cd` or `pushd`) is outside the repo or
        is not known although the session's own folder was (`cd ~`, `cd "$X"`, `cd -`), or every path it names is outside
        or not known (`~/proj`, `$DIR/src`). A call with no recorded folder at all stays inside, as before."""
        cwd = command.cwd
        if cwd is None and event.detail.get("cwd"):
            return True  # a `cd` the record cannot resolve: the run's folder is unknown
        if cwd is not None and is_absolute(cwd) and "\x00" not in cwd and not self._inside_repo(cwd):
            return True
        base = native_path(cwd) if cwd is not None and is_absolute(cwd) else self.root
        paths = []
        args = _own_args(argv)
        for k, arg in enumerate(args):
            if arg.startswith("-") or "\x00" in arg or (k and args[k - 1].startswith("-") and "=" not in args[k - 1]):
                continue
            if arg.startswith("~") or ("/" in arg and ("$" in arg or "`" in arg)):
                paths.append(None)  # a home folder or a variable: not known to be inside
            elif "/" in arg or arg.startswith(".."):
                paths.append(arg.partition("::")[0])
        return bool(paths) and all(
            p is None or self._under(os.path.join(base, native_path(p))) is None for p in paths)

    def _function_named(self, event: Event, command: SimpleCommand) -> str:
        """The first word of the command that the session defined as a shell function in this or an earlier call, or its
        command word when the session made an alias of that name; else empty."""
        defined: set[str] = set()
        aliases: set[str] = set()
        for other in self.events:
            if other.seq > event.seq:
                break
            if other.kind is Kind.SHELL:
                defined.update(self._functions(other))
                aliases.update(a.partition("=")[0] for c in self._commands(other) if c.argv[:1] == ("alias",)
                               for a in c.argv[1:] if "=" in a)
        written = used_words(event.detail.get("command") or "")
        named = next((w for w in (*command.argv, *sorted(written)) if w in defined), "")
        return named or next((w for w in command.argv[:1] if w in aliases), "")

    def _functions(self, event: Event) -> tuple[str, ...]:
        """The shell function names the event's command line defines, parsed once."""
        if event.seq not in self.defined:
            self.defined[event.seq] = function_names(event.detail.get("command") or "")
        return self.defined[event.seq]

    def _moved_into_folder(self, event: Event, command: SimpleCommand) -> bool:
        """Whether a `cd` put a test run in a repo subfolder other than where the session was."""
        cwd, start = command.cwd, event.detail.get("cwd")
        if runner_topic(command.argv) != "test" or cwd is None or not self._inside_repo(cwd):
            return False
        here = os.path.normpath(native_path(cwd))
        if same_path(here, self.root) or (start is not None and same_path(here, start)):
            return False
        return not same_path(os.path.realpath(here), self.real_root)

    def _pipefail(self, run: _Run) -> bool:
        """Whether `set -o pipefail` is a plain foreground top-level command of the call, before the run's pipeline."""
        on, depth = False, 0
        commands = self._commands(run.event)
        # one set or shopt command anywhere in the call, at any depth, is the plain one or nothing is proven
        sets = command_sets(run.event.detail.get("command") or "")
        if sets is None or len(sets) != 1:
            return False
        for k, c in enumerate(commands[:run.index]):
            head = c.argv[0] if c.argv else ""
            depth = max(depth - (head in _KEYWORDS["closers"]), 0)
            reached = k == 0 or commands[k - 1].connector == ";"
            if head == "set":
                if reached and not c.groups and not depth and c.pipeline_length == 1 and not c.background \
                        and c.connector in (";", "&&"):
                    on = _set_pipefail(c.argv[1:], on)
            elif head in ("eval", "source", "."):
                on = False  # it may run a `set +o pipefail`
            depth += head in _KEYWORDS["openers"]
        return on

    def _second_set(self, run: _Run) -> str | None:
        """What in the call besides its one plain `set` can change the shell's options or hide a command, as a reason."""
        raw = run.event.detail.get("command") or ""
        found = command_sets(raw)
        if found is None:
            found = [m.group(0).strip() for m in _SET_WORD.finditer(raw)]
        first = next((k for k, e in enumerate(found) if e.split()[0] in ("set", "shopt")), 0)
        other = next((e for k, e in enumerate(found) if k != first), None)
        if other is None:
            return None
        text = f"`{inline(redact(other))}`"
        if other.split()[0] in ("set", "shopt"):
            return f"the call holds a second {text}, so `set -o pipefail` is not proven"
        return f"the call holds {text}, which may change the shell, so `set -o pipefail` is not proven"

    def _outcome(self, run: _Run, bound: int) -> tuple[str, int | None]:
        """pass, fail, never_ran, unproven or no_result as known before bound, with the exit code that decided it."""
        found = self._decided(run, bound)
        # a pass through a launcher option off its list proves nothing; its failure is still a failure
        return ("unproven", None) if found[0] == "pass" and (run.launcher_option or run.function or self._odd_env(run)) else found

    def _odd_env(self, run: _Run) -> list[str]:
        """What may differ in the run's environment: a name or a command run_env.json does not list, a value it does not allow."""
        odd = []
        if _EXPANSION_ASSIGN.search(self.by_seq[run.event.seq].detail.get("command") or ""):
            odd.append("${NAME:=...}")
        command = self.by_seq[run.event.seq].detail.get("command") or ""
        kept = () if _EXPORTS.search(command) else assigned_only(command)
        for text in self._commands(run.event)[run.index].env:
            if _odd_assignment(text) and not (text in kept and _SHELL_LOCAL.fullmatch(text.partition("=")[0])):
                odd.append(text.partition("=")[0])
        return list(dict.fromkeys(odd))

    def _cut_to_one_line(self, run: _Run) -> bool:
        """Whether only the last line of this pytest run's output was kept, and its exit code was not."""
        commands, i, stages = self._commands(run.event), run.index, []
        while commands[i].connector == "|" and i + 1 < len(commands):
            i += 1
            stages.append(commands[i].argv)
        return self._piped(run) and one_line_kept(runner_words(self._argv(run)), stages)

    def _against_one_line(self, run: _Run, output: str, bound: int) -> str:
        """What in the record speaks against a run of which only the last line was kept; empty when nothing does. A run
        stopped early counts fewer tests than the same command did before."""
        code = run.event.detail.get("exit_code")
        if code in _STOPPED_CODES:
            return f"the call ended with exit code {code}, as a stopped one does"
        counted = pytest_totals(output)
        if counted is None:
            return ""
        words = [w for w in runner_words(self._argv(run)) if w not in _VERBOSITY]
        for other in self._found(self._targets("test"), bound, None, False):
            if (other.event.seq, other.index) >= (run.event.seq, run.index) or self._cwd(other) != self._cwd(run) \
                    or [w for w in runner_words(self._argv(other)) if w not in _VERBOSITY] != words:
                continue
            found = pytest_totals(self._said(other, bound))
            if found is not None and sum(found) > sum(counted):
                return f"an earlier run of the same command counted {sum(found)} tests, this one {sum(counted)}"
        return ""

    def _final_pass(self, run: _Run, output: str) -> bool:
        """Whether a run that feeds a pipe printed its runner's whole passing summary and only a tee, a cat or, behind a
        runner with one whole-run summary, a line-count tail follows."""
        commands, i = self._commands(run.event), run.index
        words = runner_words(self._argv(run))
        line = ends_in_one_line(self._argv(run))
        while commands[i].connector == "|" and i + 1 < len(commands):
            i += 1
            argv = commands[i].argv
            head, args = (os.path.basename(argv[0]) if argv else ""), argv[1:]
            if head == "tail" and (line or single_summary(words)) and tail_ok(args):
                continue
            sink = SINKS.get(head)
            if sink is None or any(a.startswith("-") and a not in sink["options"] for a in args) \
                    or (any(not a.startswith("-") for a in args) and not sink["operands"]):
                return False
        return (line or final_pass(output, words)) and not crashed(self._run_output(run.event, self.events[-1].seq + 1))

    def _decided(self, run: _Run, bound: int) -> tuple[str, int | None]:
        """_outcome before the run's environment is looked at."""
        if run.printed:
            return "fail", None
        event, commands = run.event, self._commands(run.event)
        # the line's last command owns the exit code; through "&&" links (never "|") only an exit 0 proves a pass;
        # a backgrounded runner owns none, nor does a last command something unparsed follows
        # a command led by `!` or a compound keyword has an exit code that is not its own
        own = not commands[run.index].argv or commands[run.index].argv[0] not in _LEADING
        # with pipefail a pipe's status is no stage's alone but a zero is every stage's; without it the last stage's
        links = ("&&", "|") if self._pipefail(run) else ("&&",)
        chained = all(c.connector in links for c in commands[run.index:-1]) and commands[-1].connector is None \
            and not commands[run.index].background and own
        last = run.index == len(commands) - 1
        # while errexit is on at a plain command `;` leaves unconditionally, an exit 0 proves it passed
        stops = chained or (not commands[run.index].background and commands[-1].connector is None
                            and all(c.connector == ";" for c in commands[run.index:-1])
                            and _errexit_states(commands, self.steps)[run.index])
        code = event.detail.get("exit_code")
        if self._stopped_by_timeout(event, code):
            return "unproven", None
        background = bool(event.detail.get("background"))
        done_missing = False
        if background:
            done = next((m for m in self.events if m.seq < bound and m.kind is Kind.MARKER
                         and m.detail.get("subtype") == "background_done" and event.tool_use_id is not None
                         and m.tool_use_id == event.tool_use_id and m.agent_id == event.agent_id), None)
            if done is None:
                done_missing, code = True, None
            else:
                code = done.detail.get("exit_code")
        # a failing final summary beats exit 0, unless a later command of the call may have printed it
        if code == 0 and runner_topic(self._argv(run)) == "test" \
                and all(_neutral(c.argv) for c in commands[run.index + 1:]) \
                and _run_end(self._run_output(event, bound)) == "red":
            return "fail", None
        if isinstance(code, int) and stops and (code == 0 or (last and not self._shares_status(run))):
            return ("pass" if code == 0 else "never_ran" if code in _NEVER_RAN else "fail"), code
        output = event.detail.get("output") or ""
        if background:
            # the start result carries no output; what decides the run is the output that reached the agent later
            output = self._linked_output(event, bound) or ""
            if not output:
                return ("no_result", None) if done_missing else ("unproven", None)
        elif event.capture is Capture.TRUNCATED:
            return "unproven", None
        own = self._own(run, output)
        if own is None:
            summary = summarize(output)
            red = summary.failed or summary.errors or summary.collection_error or summary.bad
            green = summary.passed or summary.ok
        else:
            # several checkers in one call: a result counts only for the command that printed it
            red, green, output = own.outcome == "fail", own.outcome == "pass", own.text
        if red:
            return "fail", None
        echoed = None if background else self._echoed(run, event.detail.get("output") or "")
        if echoed is not None:
            return ("pass" if echoed == 0 else "never_ran" if echoed in _NEVER_RAN else "fail"), echoed
        if green and interrupted(output):
            return "unproven", None  # the summary counts only what ran until the run was stopped
        if green and self._cut_to_one_line(run) and self._against_one_line(run, output, bound):
            return "unproven", None  # the one line kept may be a stopped run's, and the record says so
        if green and (not self._piped(run) or self._final_pass(run, output)):
            # a vendor shell event that carries no exit code (exit_evidence none) never passes on its output text alone
            if event.detail.get("exit_evidence") == EXIT_EVIDENCE[2]:
                return "unproven", None
            return "pass", None
        if background:
            return ("no_result", None) if done_missing else ("unproven", None)
        return "unproven", None

    def _linked_output(self, event: Event, bound: int) -> str | None:
        """The latest output a later event before bound linked to this background run: a monitor or task-output
        result, or a Read of the run's output file, matched by background task id or output file path."""
        task_id = event.detail.get("background_task_id")
        path = event.detail.get("background_output_path")
        if task_id is None and path is None:
            return None
        found = None
        for e in self.events:
            if e.seq <= event.seq:
                continue
            if e.seq >= bound:
                break
            if e.kind not in (Kind.READ, Kind.TOOL) or not e.detail.get("output_text"):
                continue
            linked = task_id is not None and e.detail.get("background_task_id") == task_id
            linked = linked or (path is not None and e.detail.get("background_output_path") == path)
            if linked:
                found = e.detail["output_text"]
        return found

    def _run_output(self, event: Event, bound: int) -> str:
        """The run's output as known before bound: a background run's linked later output when there is one, else the
        output the call itself recorded."""
        output = event.detail.get("output") or ""
        if not event.detail.get("background"):
            return output
        return self._linked_output(event, bound) or output

    def _said(self, run: _Run, bound: int) -> str:
        """The part of _run_output the run itself printed: all of it, unless the call holds another checker."""
        output = self._run_output(run.event, bound)
        own = self._own(run, output)
        return output if own is None else own.text

    def _said_or_all(self, run: _Run, bound: int) -> str:
        """The run's own part of the output, else all of it: a runner that ran no test prints none of its result lines."""
        return self._said(run, bound) or self._run_output(run.event, bound)

    @staticmethod
    def _stopped_by_timeout(event: Event, code) -> bool:
        """Whether the call's exit code is `timeout`'s own (124, or 137 with a kill signal named): the run did not finish."""
        text = event.detail.get("command") or ""
        if not isinstance(code, int) or code not in (124, 137) or not _TIMEOUT.search(text):
            return False
        return code == 124 or _KILL.search(text) is not None

    def _shares_status(self, run: _Run) -> bool:
        """Whether an earlier command of the call (joined by `&&`, or under `set -e`) may be the one that failed."""
        commands = self._commands(run.event)
        start = run.index
        if any(_errexit(c.argv) for c in commands[:run.index]):
            start = 0  # errexit was on at some point, so an earlier command may have ended the call
        else:
            while start > 0 and commands[start - 1].connector == "&&":
                start -= 1
        return any(not _neutral(c.argv) for c in commands[start:run.index])

    def _piped(self, run: _Run) -> bool:
        """Whether the runner feeds a pipe, so the call's exit code is a later stage's."""
        commands = self._commands(run.event)
        return commands[run.index].connector == "|" and not self._pipefail(run)

    def _argv(self, run: _Run) -> tuple[str, ...]:
        """The run's command as the tables read it."""
        if run.whole:
            return run.whole
        argv = self._commands(run.event)[run.index].argv
        return self._program_words(argv) if run.printed else _plain(argv, self.steps)

    def _cwd(self, run: _Run) -> str | None:
        """The folder the run's command ran in, after the `cd`s of its call."""
        cwd = self._commands(run.event)[run.index].cwd
        return None if cwd is None else posixpath.normpath(cwd)
