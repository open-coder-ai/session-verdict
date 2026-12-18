# The GitHub Action

`action.yml` at the repo root is a composite action. It runs `session-verdict check` in a pull request and shows the
verdict as a step result, a warning or error annotation, and a short job summary. It adds no workflow file to this
repo: you add the workflow to yours.

## Read this first: it runs the pull request's code

The check re-runs the repository's own tests to see whether the agent's claims hold. That executes the code in the
pull request. So:

- Use the **`pull_request`** trigger. On a fork's pull request GitHub gives it a read-only token and no secrets.
- Never use `pull_request_target`. The action refuses it (the step fails and says why) unless you set
  `allow-pull-request-target: true`, which you should only do for a repo where every pull request author is trusted.
- The action refuses only `pull_request_target`. Any other trigger that checks out pull request code carries the same
  risk, and the action cannot see that: `workflow_run`, `issue_comment` and `workflow_dispatch` all run with the base
  repo's token and secrets, so do not use them to check out and run a pull request's head.
- Keep the workflow's `permissions:` at `contents: read`. The action needs nothing more.

## Where the transcript comes from

The action fetches nothing for you and reads no private service. The file must sit inside the workspace or the runner's
temp folder (where a downloaded artifact lands), after links are resolved; a `..` or absolute path outside those is
refused, and so is a `repo` input outside the workspace. You give it a path, `transcript`, to a file named
`<session id>.jsonl`. Two ways to have one there:

1. **An artifact from an earlier job in the same workflow.** A job that has the session's transcript uploads it with
   `actions/upload-artifact`; the checking job downloads it with `actions/download-artifact` and passes the path.
2. **A transcript committed in the pull request.** The path is inside the checkout. This is written by the pull
   request's author, so the verdict says what that transcript shows, not that the agent told the truth: the same
   limit as the in-session check. A transcript can hold secrets and private text; redact it before committing.

## The base

By default the base is the pull request's base SHA (`github.event.pull_request.base.sha`). It is a commit the agent
cannot move, so it is the independent base the checker wants. Pass `base` only to override it, and only with a full
commit id: a branch or tag name is refused. Check out with `fetch-depth: 0`; if the base commit is missing from a
shallow checkout the action fetches that one commit from `origin`.

## How the verdict maps to the check

| Verdict | Step | Output `conclusion` |
|---|---|---|
| Done | passes | `success` |
| Not done | fails, with the reason as an error annotation | `failure` |
| Partly done | passes, with the reason as a warning annotation | `neutral` |
| Can't tell | passes, with the reason as a warning annotation | `neutral` |

**A green check does not mean Done.** Partly done and Can't tell also leave the step green, with a warning. If a later
step or a branch rule needs "Done", read the `conclusion` output (`success` only for Done), not the step's colour.

A step in a composite action can only pass or fail, so "neutral" is a green step with a warning and the output
`conclusion: neutral`. Set `fail-on-neutral: true` to fail on those two as well. If the check could not run (no
recognised verdict, a bad input, the checker stopped), the step fails with the reason and the output `verdict` is
`not run`.

## Example workflow

```yaml
name: session-verdict
on: pull_request            # not pull_request_target
permissions:
  contents: read
jobs:
  verdict:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@<full commit sha>
        with:
          fetch-depth: 0
          persist-credentials: false
      - id: verdict
        uses: open-coder-ai/session-verdict@<full commit sha>
        with:
          transcript: .agent/5f0c2b9e-0000-4000-8000-000000000001.jsonl
      - uses: actions/upload-artifact@<full commit sha>
        if: always() && steps.verdict.outputs.report-dir != ''
        with:
          name: session-verdict-report
          path: ${{ steps.verdict.outputs.report-dir }}
```

Pin every action by full commit SHA. Inputs and outputs are listed in `action.yml`.
