"""A planned lane (CL-79b): the one definition, imported by the gate, the export and the import.
No imports here, so nothing can form a cycle with it."""

import sqlite3
from typing import Any

PLANNED = "planned"  # `closed_note` of a lane that is planned, not started


def is_planned(lane: sqlite3.Row | dict[str, Any]) -> bool:
    """A planned lane: closed with the note and no pane. Anything else closed is closed."""
    return lane["lifecycle"] == "closed" and lane["closed_note"] == PLANNED and lane["pane"] is None
