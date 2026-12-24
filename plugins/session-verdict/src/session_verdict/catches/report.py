"""The lines a person reads and the JSON, from the rows."""
from __future__ import annotations

from ..text import controls, redact


def counts(rows: list) -> dict:
    """How many tests ended each way."""
    return {status: sum(r["status"] == status for r in rows)
            for status in ("noticed", "missed", "no_code", "not_judged")}


def _n(number: int, one: str, many: str) -> str:
    return f"{number} {one if number == 1 else many}"


def summary(rows: list, since: str) -> str:
    """The one line."""
    n = counts(rows)
    text = (f"{_n(len(rows), 'test', 'tests')} added or changed since {since}: {n['noticed']} noticed a break, "
            f"{n['missed']} never did, {n['not_judged']} could not be judged")
    if n["no_code"]:
        text += f", {n['no_code']} {'runs' if n['no_code'] == 1 else 'run'} none of your code"
    return text + "."


def _clean(value) -> str:
    """Text from the repository, safe to print."""
    return controls(redact(str(value)))


def sentence(row: dict) -> str:
    """What was tried and still passed."""
    broken = row["survived"]
    more = f" (and {len(broken) - 1} more)" if len(broken) > 1 else ""
    if row["only_raise"]:
        return (f"did not notice any of the {_n(len(broken), 'change', 'changes')} we tried to what your code does; "
                f"it failed only when the code raised. Passes even when {broken[0]}{more}")
    tried = _n(len(broken), "break", "breaks")
    return f"did not notice any of the {tried} we tried: passes even when {broken[0]}{more}"


def lines(rows: list, since: str, words: dict) -> list[str]:
    """The report as printed."""
    out = [summary(rows, since)]
    missed = [r for r in rows if r["status"] == "missed"]
    if missed:
        out += ["", "Never noticed a break:"]
        for row in missed:
            out += [f"  {_clean(row['file'])}:{row['line']}  {_clean(row['name'])}",
                    f"    {_clean(sentence(row))}",
                    f"    likely why: {words['reasons'][row['reason']]}"
                    + (f"; {_n(row['not_tried'], 'other break was', 'other breaks were')} not tried"
                       if row["not_tried"] else "")]
    empty = [r for r in rows if r["status"] == "no_code"]
    if empty:
        out += ["", "Run none of your code:"]
        out += [f"  {_clean(r['file'])}:{r['line']}  {_clean(r['name'])}  ({words['reasons'][r['reason']]})"
                for r in empty]
    unknown = [r for r in rows if r["status"] == "not_judged"]
    if unknown:
        out += ["", "Could not be judged:"]
        out += [f"  {_clean(r['file'])}:{r['line']}  {_clean(r['name'])}  ({words['not_judged'][r['why']]})"
                for r in unknown]
    return out


def document(rows: list, facts: dict, words: dict) -> dict:
    """The JSON of --json."""
    shown = []
    for row in rows:
        entry = {k: (_clean(v) if isinstance(v, str) else v) for k, v in row.items()}
        entry["survived"] = [_clean(s) for s in row["survived"]]
        if row["status"] == "not_judged":
            entry["why"] = words["not_judged"][row["why"]]
        elif row["status"] != "noticed":
            entry["why"] = words["reasons"][row["reason"]]
        shown.append(entry)
    return {"schema": 1, **facts, "counts": counts(rows), "summary": summary(rows, facts["since"]), "tests": shown}
