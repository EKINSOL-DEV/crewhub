"""The ticket kind at the contract's edge (CL-245). A grill is stored as kind `question` with the
column `grill = 1` (the table CHECK list is not edited); every reader and writer goes through here,
so the API, the CLI and the web see a real fifth kind `grill`."""

import sqlite3
from typing import Any

GRILL = "grill"


def to_db(kind: str) -> tuple[str, int]:
    """(the `kind` column, the `grill` column) of a kind the API names."""
    return ("question", 1) if kind == GRILL else (kind, 0)


def shown(row: sqlite3.Row | dict[str, Any]) -> str:
    """The kind the API shows for a ticket row (`SELECT *` carries the `grill` column)."""
    try:
        grill = row["grill"]
    except (KeyError, IndexError):
        grill = 0
    return GRILL if grill else str(row["kind"])


def filter_sql(column: str, grill_column: str, kinds: list[str], params: list[Any]) -> str:
    """The columns restricted to the kinds the API names (`question` is the plain one)."""
    parts: list[str] = []
    for kind in kinds:
        db_kind, grill = to_db(kind)
        parts.append(f"({column} = ? AND {grill_column} = {grill})")
        params.append(db_kind)
    return "(" + " OR ".join(parts) + ")"
