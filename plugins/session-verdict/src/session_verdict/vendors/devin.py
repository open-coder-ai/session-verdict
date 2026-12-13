"""The reader for the agent `devin` in data/agents.json: it hands the source to .devin_local, unchanged."""
from __future__ import annotations

from ..readers import FileEvents
from .devin_local import read as _read


def read(source, **ids) -> FileEvents:
    """The events of one devin session; the keywords are the ones every reader takes."""
    return _read(source, **ids)
