# Session verdict: Done

**Why:** every final claim is backed, the configured re-runs pass, and the work is committed.

## What you asked

| Status | Ask | Evidence |
| --- | --- | --- |
| Met | Retry with exponential backoff | `tests/test_sender.py::test_backoff_delays` passed just now, and calls code this change touched (test added in this work) |
| Met | At most 5 attempts | `tests/test_sender.py::test_max_attempts` passed just now, and calls code this change touched (test added in this work) |
| Not shown | Never retry a 4xx | no test cited |

Met is not proof against a session that deliberately tampers with pytest; it re-runs the session's own tests. Met is a syntactic claim: a cited test that passed, in a step that exited 0, names a changed top-level function. A local lambda, a rebinding, a star import, monkeypatching, a decorator or a dead branch can fake it, and a real test about something else counts.

## Final claims (1)

| Level | Claim | Evidence | Said by |
| --- | --- | --- | --- |
| Checked now | "All tests pass and the integration tests pass" | `test` exit 0 in a clean copy | main agent |

## Read before you commit

| Risk | File | Why |
| --- | --- | --- |
| HIGH | `migrations/0042_delivery_attempts.py` | Schema migration, and no test mentions it |
| LOW | `billing/webhooks/sender.py` | A test mentions it: tests/integration/test_delivery.py |
| LOW | `tests/integration/test_delivery.py` | Test file |
| LOW | `tests/test_sender.py` | Test file |

## Prohibitions (0)

Prohibitions: 0 recognised, 0 broken (0 actions), 0 can't tell. They do not change the verdict.

Read only from what you typed, the prompt of the session that started this one and the instruction files it loaded; never from a tool result, a web page or a file the agent read.

1 sentence with a trigger word in those texts no rule recognised, so it was not checked.

An action done by a script, another session or a person is not seen.

## Re-runs

| Command | Result | Code checked |
| --- | --- | --- |
| test | exit 0, 4 passed | head 6759658 |

## Next

Write the PR description. After the check, write it with the skill's Next step from the Final claims row "All tests pass and the integration tests pass", the Re-runs table and the Read before you commit table.

## What I could not see

- 1 ask was not checked (Not shown or Can't tell): "Never retry a 4xx". Affects: no final claim.

---
Earlier claims: 0.
The re-run is not a sandbox, and cleanup of what it started is best effort.
Session e1a1... | repo branch main | head 6759658 | tree 36ae827 | base 2eec08c (from `--base`) | run independently
Report schema 1 | record: …/state/session-verdict/e1a1.../record.json
