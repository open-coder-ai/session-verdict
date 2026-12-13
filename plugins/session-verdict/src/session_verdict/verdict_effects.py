"""The verdict effects: each flag in data/verdict_effects.json turns one effect of the action ledger, the prohibitions or
the asks on. Every flag is off unless the file says true; a missing, unreadable or malformed file means all off."""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

from .asks import MET
from .asks import Asks as AskResult

FLAGS = ("prohibition_not_done", "failed_action_not_done", "unmatched_action_partly", "settled_ask_done")
DATA = Path(__file__).with_name("data") / "verdict_effects.json"


def load(path: Path = DATA) -> frozenset[str]:
    """The flags the file at path turns on; only a value that is exactly true counts."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return frozenset()
    if not isinstance(data, dict):
        return frozenset()
    return frozenset(flag for flag in FLAGS if data.get(flag) is True)


@lru_cache(maxsize=1)
def enabled() -> frozenset[str]:
    """The flags that are on in the shipped file, read once."""
    return load()


def settled_texts(ask_result: AskResult | None) -> list[str]:
    """The text of each ask whose row settled Met, in the order the file lists them."""
    if ask_result is None:
        return []
    return [row.ask for row in ask_result.rows if row.status == MET]
