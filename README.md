<img src="docs/assets/cover.svg" width="100%" alt="session-verdict cover: the question 'Was the agent's work really done?', the four verdicts Done, Partly done, Not done and Can't tell, and an example report.">

# Check whether an agent session's work was really done
[![License: Apache 2.0](https://img.shields.io/badge/license-Apache%202.0-blue.svg)](LICENSE) [![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](plugins/session-verdict/pyproject.toml)

It reads the record of a coding session and checks what the agent said in its final report against what really ran. The answer is **Done**, **Partly done**, **Not done** or **Can't tell**, and it lists what it could not see. By default it runs none of your code. With `--rerun` it also runs your tests again, on a clean copy of your files.

## Install and run

You need Python 3.10 or later and git. Install the plugin for Claude Code with either pair of lines, then type `/session-verdict` in a session.

In a terminal:
```
claude plugin marketplace add open-coder-ai/session-verdict
claude plugin install session-verdict@session-verdict
```
In Claude Code's message box, not in the terminal:
```
/plugin marketplace add open-coder-ai/session-verdict
/plugin install session-verdict@session-verdict
```
With no plugin, run this in a terminal, inside your repo ([uv](https://docs.astral.sh/uv/) needed). It checks the last Claude Code session there:
```
uvx --with pytest --from "git+https://github.com/open-coder-ai/session-verdict#subdirectory=plugins/session-verdict" session-verdict
```
An example, for an agent that said "all tests pass" over a failing test (it prints the session and the report's SHA-256 too):
```
Session verdict: Not done
Why: The session record shows the opposite of what the agent said.
Report (HTML): …/session-verdict/11111111-1111-4111-8111-111111111111/session-verdict-report.html
```
To run the tests again, add `verdict --rerun` to the end of the command. In the example, the reason is then ``Your `pytest` command fails on a fresh copy of your code.`` This takes as long as your tests, and runs the repo's own code on your computer. Tests use the packages in your `.venv`, `venv` or active virtualenv; without one, install them where session-verdict runs.

Exit code: 0 Done, 3 Partly done, 4 Not done, 5 Can't tell (1 git failed, 2 wrong usage).\
For another session, use `session-verdict list`, then `session-verdict check --session <id>`; `check` exits 0 for any verdict. Click the picture for a report explained part by part:

<a href="https://open-coder-ai.github.io/session-verdict/demo/guide.html"><picture><source media="(max-width: 600px)" srcset="docs/demo/img/report-narrow.svg"><img src="docs/demo/img/report.svg" width="100%" alt="A session-verdict report, shortened, that says Partly done: nothing failed, but the session changed a test file in a way that may switch off tests. The open part, What you asked, marks two requests Met and one, never retry a 4xx, Not shown."></picture></a>

Windows runs: the tests pass on a Windows CI runner, and the start hook and the check have been seen working once in a real Claude Code desktop app session on native Windows (2026-12-23, session-verdict 0.2.85, Claude Code 2.1.355). WSL runs the Linux path ([limits](docs/reference.md#windows)). The repo is a plugin marketplace for other agents too ([install table](docs/reference.md#install-in-an-agent-and-from-a-clone)).
## How it works

> **Is it a stranger's code?** Take care before you use this plugin on it. Code you don't know can hold text and files made to trick tools and AI agents, not only people. Session verdict reads the session's record and the project and is built not to run the project's code, unless you ask it to run the tests again with `--rerun`; its GitHub Action always does. "Done" means the work was shown; it doesn't say that the code is safe.
>
> - Know where the code comes from and what it is, before you start.
> - Open it in a throwaway place, such as a container or a cloud session, not beside your own files and keys.
> - Keep this plugin up to date.

<img src="docs/assets/flow.svg" width="100%"
     alt="Flow chart. In: the session record (the main agent and every subagent) and git history (the starting commit, what changed since, and the files now). The checks: 1 each claim is matched to the run that backs it; 2 only with --rerun, your tests run again on a clean copy; 3 each subagent's report is compared with its own record; 4 changes with no agent record are found; 5 the code checked is compared with the code now, and work not committed is flagged; 6 every gap is listed under &quot;What I could not see&quot;. Out: a verdict of Done, Partly done, Not done or Can't tell, and the report, session-verdict-report.html, with record.json and run-info.json beside it; the report's SHA-256 is printed.">

- **What is judged.** The claims in the agent's final report, such as "all tests pass". Each is matched to a command the session really ran. If the final report has no claim to check, the claims made since the last change count.
- **Run again (`--rerun`).** It runs your test command in a clean copy (pytest, `npm test`, `go test`, `cargo test`, `mvn`, `gradle`, `dotnet test` or `unittest`). This shows the code as it is now, not what the agent saw.
- **Which commit it starts from.** The one the plugin's hook saved when the session began ("saved by the plugin, not independent"), or one you give with `--base <sha>`. Only the one you give is independent. With no commit it can trust, the test command is found in your changed files, which the agent could have edited, and the report says so.
- **Your rules.** If the agent did something you ruled out, such as a force-push, the report says so. A rule you typed, with no condition, makes the verdict Not done.

The steps are in [docs/design.md](docs/design.md), and every limit in [docs/reference.md](docs/reference.md).

## More

- [Guided walkthrough](https://open-coder-ai.github.io/session-verdict/demo/guide.html) and [all demo reports](https://open-coder-ai.github.io/session-verdict/demo/index.html), made by running this tool on example sessions. The same as text: [docs/demo/](docs/demo/).
- [docs/reference.md](docs/reference.md): [other agents](docs/reference.md#other-agents-2026-12-13), [what it checks and what it does not](docs/reference.md#what-it-checks-and-what-it-does-not), the [FAQ](docs/reference.md#faq), a [quick start](docs/reference.md#quick-start) with a demo session, and every limit. macOS is not claimed as supported.
- [docs/action.md](docs/action.md): the GitHub Action that puts the verdict on a pull request. It runs the repo's own tests, so use `pull_request`, never `pull_request_target`.
- [docs/design.md](docs/design.md): the design.

## Develop

Python 3.10 or later and git. Run these in `plugins/session-verdict` (CI runs them too, see
`.github/workflows/ci.yml`):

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
- `plugins/session-verdict/tools/`: the demo builder (`build_demo.py`), its page text, the README picture script (`report_picture.py`) and the screenshot script
- `docs/`: `reference.md`, `design.md`, `action.md`, `plan.md`, the demo in `docs/demo/` and drawn pictures in `docs/assets/`

To rebuild the demo, run `python3 plugins/session-verdict/tools/build_demo.py` from the repo root. It writes the pages in
`docs/demo/`, and a test fails if they differ from a fresh run. Then `tools/report_picture.py` draws the README's report
picture (a test fails if it is stale) and `tools/screenshot_demo.py` (needs Playwright) the guide pictures, both in
`docs/demo/img/`.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for the rules for a pull request, and how to regenerate the README pictures.

## Security

See [SECURITY.md](SECURITY.md) for how to report a vulnerability. Note that a re-run executes the change's own code;
it is not a sandbox.

## License

Apache License 2.0. See [LICENSE](LICENSE).
