<img src="docs/assets/cover.svg" width="100%" alt="session-verdict cover: the question 'Was the agent's work really done?', the four verdicts Done, Partly done, Not done and Can't tell, and an example report.">

# Check whether an agent session's work was really done

[![License: Apache 2.0](https://img.shields.io/badge/license-Apache%202.0-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](plugins/session-verdict/pyproject.toml)

It reads a session's own record, matches each claim in the agent's final report to the run that backs it, and answers **Done**, **Partly done**, **Not done** or **Can't tell**, listing what it could not see. By default it runs nothing itself; with `--rerun` it also re-runs your checks on a clean copy of the tree.

## Install and run

You need Python 3.10 or later and git; it uses the Python standard library only. In Claude Code, install the plugin, then run `/session-verdict` in a session to check it from inside:

```
/plugin marketplace add open-coder-ai/session-verdict
/plugin install session-verdict@session-verdict
```

From a terminal, with no plugin, one command with [uv](https://docs.astral.sh/uv/) checks the repo's last Claude Code session; it finds that session itself:

```
uvx --with pytest --from "git+https://github.com/open-coder-ai/session-verdict#subdirectory=plugins/session-verdict" session-verdict
```

```
Session: 11111111-1111-4111-8111-111111111111, started 2026-12-02T09:00:00.000Z, first asked "make add() work"
Session verdict: Not done
Why: a final claim is contradicted by the record.
Report (HTML): …/session-verdict/11111111-1111-4111-8111-111111111111/report.html
SHA-256: d7b7910b7eb4eee80b15e13a5e38977c88fe0358e2e01567c6046243efa78448
```

That session said "all tests pass" over a failing test, and its own record shows the failure, so no re-run is needed to contradict it: the default check reads the record and runs nothing. The re-run is opt-in: pass `--rerun` and the configured commands run once in a clean copy of the tree, with dependencies from the installed environment (the repo's own `.venv` or `venv` when there is one) but never its code.

```
uvx --with pytest --from "git+https://github.com/open-coder-ai/session-verdict#subdirectory=plugins/session-verdict" session-verdict --rerun
```

```
Session verdict: Not done
Why: the configured `pytest` command fails in a clean copy.
```

The re-run costs the time the tests take and the environment they need, and the clean copy executes the repository's own code. A repo whose tests need its own packages cannot be re-run from an isolated uv or pipx environment unless they are put there (`pipx install` the same address and `pipx inject` them, or install session-verdict into that environment with `pip`); `--with pytest` puts pytest there for `python -m pytest`, and without pytest the report says "pytest could not run". The exit code is the verdict: 0 Done, 3 Partly done, 4 Not done, 5 Can't tell (1 git failed, 2 a usage error); only Done is 0. Another session: `session-verdict list`, then `session-verdict check --session <id>`. `report.html` is the full report:

[![A session-verdict report: the verdict, what you asked, each claim and its level, and what the check could not see](docs/demo/img/guide-light.png)](https://open-coder-ai.github.io/session-verdict/demo/guide.html)

Windows runs: its test suite passes on a Windows CI runner, but it has not yet been seen running in a real Claude Code session on Windows; WSL runs the Linux path, and the limits are in [docs/reference.md](docs/reference.md#windows). The repo is a plugin marketplace for the other agents too ([install table](docs/reference.md#install-in-an-agent-and-from-a-clone)). The base the plugin's hook records is labelled "recorded by the hook, not independent": only a `--base <sha>` you type is independent. Other agents' readers, what is checked and what is not, the FAQ and every limit are in [docs/reference.md](docs/reference.md).

## How it works

<img src="docs/assets/flow.svg" width="100%"
     alt="Flow chart. In: the session transcript (the main agent and every subagent) and git history (the base
         commit, the commits since, the working tree and the setting file read from the base commit). The
         checks: 1 claims are matched to the run that backs them; 2 the configured commands are re-run on a
         clean copy; 3 each subagent's report is compared with its own record; 4 files that changed with no
         agent record are found; 5 the checked code is compared with the code now, and uncommitted work is
         flagged; 6 every gap is listed under &quot;What I could not see&quot;. Out: a verdict of Done, Partly done,
         Not done or Can't tell, and one report, the page report.html, with record.json and run-info.json beside
         it, and the report's SHA-256.">

Only the agent's final report is judged. Each claim in it, such as "all tests pass", is matched to a command the
session really ran. `--rerun` adds a re-run of your own test command in a clean copy, found from the repo's own files (pytest, `npm test`, `go test`, `cargo test`, `mvn`, `gradle`, `dotnet test`, or `unittest` for a repo whose tests use only the standard library): what it shows is on the current code, independent of what the agent saw. The files are read at the base commit when one is known: the one the plugin's hook recorded when the session began (labelled "recorded
by the hook, not independent") or one you name with `--base <sha>`. With no base the report says "detected from the changed tree", because the agent could have edited those files. The
A forbidden action found in a session (a force-push, say, that the person ruled out) is reported in the prohibition row and in one line under the verdict, and it does not change the verdict. steps are described in [docs/design.md](docs/design.md), and every limit in [docs/reference.md](docs/reference.md).

## More

- [Guided walkthrough](https://open-coder-ai.github.io/session-verdict/demo/guide.html) and [all demo reports](https://open-coder-ai.github.io/session-verdict/demo/index.html), made by running this tool on fixture sessions; the same as Markdown in [docs/demo/](docs/demo/).
- [docs/reference.md](docs/reference.md): the agent matrix ([Other agents](docs/reference.md#other-agents-2026-12-13)), [what it checks and what it does not](docs/reference.md#what-it-checks-and-what-it-does-not) (the threat notes and the Met rules), the [FAQ](docs/reference.md#faq), the [quick start](docs/reference.md#quick-start) that builds a demo session, and every named limit. macOS is not claimed as supported.
- [docs/action.md](docs/action.md): the GitHub Action that reports the verdict on a pull request. It runs the repo's own tests, so use `pull_request`, never `pull_request_target`.
- [docs/design.md](docs/design.md): the design.

## Develop

Python 3.10 or later and git. Run these from `plugins/session-verdict`; they are the commands CI runs
(`.github/workflows/ci.yml`):

```
python -m pip install pytest ruff
python -m ruff check .
python -m pytest -q
```

Layout:

- `.claude-plugin/marketplace.json`: the plugin marketplace entry
- `plugins/session-verdict/src/session_verdict/`: the checker (standard library only); its rules and word lists are in `data/`
- `plugins/session-verdict/scripts/session-verdict`: the command-line launcher
- `plugins/session-verdict/skills/session-verdict/SKILL.md`: the `/session-verdict` skill
- `plugins/session-verdict/tests/`: the tests, helpers and fixture sessions
- `plugins/session-verdict/tools/`: the demo builder (`build_demo.py`) and its page text
- `docs/`: `reference.md`, `design.md`, `plan.md`, the demo in `docs/demo/` and the README pictures in `docs/assets/`

To rebuild the demo, run `python3 plugins/session-verdict/tools/build_demo.py` from the repo root. It writes
`docs/demo/`, and a test fails if the committed files differ from a fresh run.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for the rules for a pull request, and how to regenerate the README pictures.

## Security

See [SECURITY.md](SECURITY.md) for how to report a vulnerability. Note that a re-run executes the change's own code;
it is not a sandbox.

## License

Apache License 2.0. See [LICENSE](LICENSE).
