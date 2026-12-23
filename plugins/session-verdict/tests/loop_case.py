"""Drive one hand-made Claude Code session against a real git repo and return the check's verdict."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

from builders import SessionWriter
from gitfix import commit_all, make_repo, sha, write
from htmltext import report_text

from session_verdict.cli import check

WHEN = "2026-12-01T09:00:00Z"
LATER = "2026-12-01T10:00:00Z"
SID = "7b1e5a6f-0000-4000-8000-0000000000fb"


def shapes(repo: Path, out: Path) -> dict[str, str]:
    """The spellings a command may give the repo and the outside folder; on Windows the three shapes differ."""
    native, posix = str(repo), repo.as_posix()
    bash = f"/{posix[0].lower()}{posix[2:]}" if os.name == "nt" else posix
    return {"{repo}": posix, "{bash}": bash, "{native}": native, "{out}": out.as_posix()}


class Loop:
    """One session being recorded: the repo, the writer and the steps applied to both."""

    def __init__(self, root: Path, files: dict[str, str]):
        """Commit the starting files and open the session in the repo."""
        self.repo, self.out, self.config = root / "repo", root / "outside", root / "config"
        self.out.mkdir(parents=True)
        make_repo(self.repo, files, when=WHEN)
        self.base = sha(self.repo)
        self.main = SessionWriter(self.config, str(self.repo), SID)
        self.names = shapes(self.repo, self.out)

    def text(self, value: str) -> str:
        """The value with its path placeholders filled."""
        for mark, path in self.names.items():
            value = value.replace(mark, path)
        return value

    def apply(self, writer, step: tuple) -> None:
        """Record one step in the writer and make its effect on disk."""
        kind, *args = step
        if kind == "human":
            writer.human(args[0])
        elif kind == "say":
            writer.say(self.text(args[0]))
        elif kind in ("sh", "ps"):
            command, output = self.text(args[0]), self.text(args[1])
            code = args[2] if len(args) > 2 else 0
            if kind == "sh":
                writer.bash(command, output, code)
            else:
                failed = code != 0
                writer.tool("PowerShell", {"command": command}, f"Exit code {code}\n{output}" if failed else output,
                            is_error=failed, result=None if failed else {"stdout": output, "interrupted": False})
        elif kind == "background":
            writer.bash(self.text(args[0]), "", 0, True)
        elif kind == "write":
            path = self.repo / args[0]
            write(self.repo, {args[0]: args[1]})
            writer.write(self.spell(path, args[2:]), args[1])
        elif kind == "edit":
            path = self.repo / args[0]
            before = path.read_text(encoding="utf-8")
            assert args[1] in before, (args[0], args[1])
            path.write_text(before.replace(args[1], args[2], 1), encoding="utf-8", newline="\n")
            writer.edit(self.spell(path, args[3:]), args[1], args[2], before)
        elif kind == "disk":  # a change a shell command of the session made
            write(self.repo, {args[0]: args[1]})
        elif kind == "outside":
            write(self.out, {args[0]: args[1]})
        elif kind == "link":
            (self.repo / args[0]).parent.mkdir(parents=True, exist_ok=True)
            try:
                os.symlink(self.out / args[1], self.repo / args[0], target_is_directory=True)
            except OSError:  # Windows without the right to make links: the record is the same
                (self.repo / args[0]).mkdir(exist_ok=True)
        elif kind == "ask":
            question, options, answer = args
            asked = [{"question": question, "header": "Question", "multiSelect": False,
                      "options": [{"label": o, "description": o} for o in options]}]
            writer.tool("AskUserQuestion", {"questions": asked},
                        f'User has answered your questions: "{question}"="{answer}". You can now continue with the '
                        "user's answers in mind.", result={"questions": asked, "answers": {question: answer}})
        elif kind == "agent":
            description, steps, report = args
            helper = writer.spawn_subagent(description, description)
            for inner in steps:
                self.apply(helper, inner)
            helper.say(self.text(report))
            helper.finish()
        elif kind == "helper":  # a helper in the background that hands its report back with SubagentHandback
            description, steps, report = args
            helper = writer.spawn_subagent(description, description, background=True)
            for inner in steps:
                self.apply(helper, inner)
            helper.handback(self.text(report))
            helper.finish()
        elif kind == "compact":
            writer.compact(args[0])
        elif kind == "commit":
            writer.bash(f"git add -A && git commit -q -m '{args[0]}'", "")
            commit_all(self.repo, args[0], LATER)
        elif kind == "asks":
            self.asks = args[0]
        else:
            raise ValueError(kind)

    def spell(self, path: Path, shape) -> str:
        """An edited path as the record names it: native, or with forward slashes when the step says so."""
        return path.as_posix() if shape and shape[0] == "posix" else str(path)

    def verdict(self, steps: list[tuple], final: str) -> tuple[str, dict]:
        """Record the steps, commit what is left, say the final report and check the session."""
        self.asks = None
        for step in steps:
            self.apply(self.main, step)
        dirty = subprocess.run(["git", "status", "--porcelain"], cwd=self.repo, capture_output=True, text=True,
                               check=True).stdout.strip()
        if dirty:
            self.apply(self.main, ("commit", "work"))
        self.main.say(self.text(final))
        self.main.finish()
        if self.asks is not None:
            folder = Path(os.environ["XDG_STATE_HOME"]) / "session-verdict" / SID
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "asks.json").write_text(json.dumps({"asks": self.asks}), encoding="utf-8")
        result = check(session_id=SID, repo=self.repo, base=self.base, children={}, out_dir=None, config=self.config,
                       in_session=False, rerun=False)
        self.report = report_text(result.report_path)
        return result.verdict.value, json.loads(result.record_path.read_text(encoding="utf-8"))


def why(record: dict) -> str:
    """What the record says decided the verdict, for a failing test's message."""
    claims = {c["id"]: c["text"] for c in record["claims"]["final"]}
    rows = [f"{j['level']}: {claims[j['claim_id']]} <- {j['evidence']}" for j in record["judgements"]]
    rows += [f"mismatch: {m}" for m in record.get("mismatches", [])]
    rows += [f"gap: {g['text']}" for g in record.get("gaps", [])]
    return "\n".join([str(record.get("verdict")), *rows])
