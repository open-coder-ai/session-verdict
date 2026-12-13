"""The reader for the agent `goose` in data/agents.json: it hands the source to .goose_session, unchanged."""
from __future__ import annotations

from ..readers import FileEvents
from .goose_session import read as _read


def read(source, **ids) -> FileEvents:
    """The events of one goose session; the keywords are the ones every reader takes."""
    return _read(source, **ids)
