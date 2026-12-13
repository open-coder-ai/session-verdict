"""The reader for the agent `openhands` in data/agents.json: it hands the source to .openhands_events, unchanged."""
from __future__ import annotations

from ..readers import FileEvents
from .openhands_events import read as _read


def read(source, **ids) -> FileEvents:
    """The events of one openhands session; the keywords are the ones every reader takes."""
    return _read(source, **ids)
