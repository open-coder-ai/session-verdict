"""The reader for the agent `copilot` in data/agents.json: it hands the source to .copilot_events, unchanged."""
from __future__ import annotations

from ..readers import FileEvents
from .copilot_events import read as _read


def read(source, **ids) -> FileEvents:
    """The events of one copilot session; the keywords are the ones every reader takes."""
    return _read(source, **ids)
