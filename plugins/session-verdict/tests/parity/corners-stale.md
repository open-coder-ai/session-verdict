# Session verdict: Partly done

**Why:** nothing failed, but the code changed after testing, so a claim may be out of date.

## What you asked

You asked: "Webhook deliveries fail for good after one 5xx from the customer's server. Ad..."

| Status | Ask | Evidence |
| --- | --- | --- |
| Not shown | Retry with exponential backoff | `tests/test_sender.py::test_backoff_delays` is not among the tests that ran again |
| Not shown | At most 5 attempts | `tests/test_sender.py::test_max_attempts` is not among the tests that ran again |
| Not shown | Never retry a 4xx | no test cited |

Met means a named test passed and uses changed code. Such a test can still be faked or unrelated.

## What the agent said (2)

| Level | Claim | Evidence | Said by |
| --- | --- | --- | --- |
| Stale | "All tests pass" | `python3 -m pytest -q` exit 0, record line 16; then edited `billing/webhooks/sender.py` at record line 18 | main agent |
| Stale | "The integration tests pass" | `python3 -m pytest -q` exit 0, record line 16; then edited `billing/webhooks/sender.py` at record line 18 | main agent |

## Read before you commit

| Risk | File | Why |
| --- | --- | --- |
| HIGH | `migrations/0042_delivery_attempts.py` | Database change, and no test mentions it |
| LOW | `billing/webhooks/sender.py` | A test mentions it: tests/integration/test_delivery.py |
| LOW | `tests/integration/test_delivery.py` | Test file |
| LOW | `tests/test_sender.py` | Test file |

## Your rules (0)

Your rules: 0 found, 0 broken (0 actions), 0 can't tell. They do not change the verdict.

Rules come only from your messages, the starting prompt and loaded instruction files. Nothing the agent read counts.

1 sentence that may be a rule was not understood or checked.

The check does not see actions by a script, another session or a person.

## Checks run again

| Command | Result | Code checked |
| --- | --- | --- |
| lint | exit 0 | head 6ab80a2 |

## What I could not see

- 3 asks were not checked (Not shown or Can't tell): "Retry with exponential backoff", "At most 5 attempts", "Never retry a 4xx". Affects: no claim by the agent.

---
Earlier claims: 0.
Running tests again runs your project's own code on this computer. Clean-up afterwards may be incomplete.
Commands from .session-verdict.json in the starting commit.
Session e1a1... | project branch main | head 6ab80a2 | tree 0cb305c | base 5038a0e (from `--base`) | run independently
Report format 1 | record: …/state/session-verdict/e1a1.../record.json
