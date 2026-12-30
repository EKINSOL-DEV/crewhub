"""The one check that a plugin's locked history is still what the reviewed package made.

A plugin's own migration may not make a trigger, so core's guard of that plugin installs the locks
in the transaction of the migration (each guard keeps its own `install`, with every statement
written out) and asks `intact` at every start. It reads only: a store that differs stays untouched
for recovery."""

import hashlib
from dataclasses import dataclass

from crewhub_loops.domain.common import Reader


@dataclass(frozen=True)
class HistoryLock:
    """`pin`: `migrations.checksum` of the numbered files. Each holds nothing but CREATE TABLE
    statements, without a comment or an index of its own: the first one those of `tables`, in that
    order, every next one those of its entry in `later`.
    `protections`: the full text of every trigger on those tables."""

    plugin_id: str
    pin: str
    tables: tuple[str, ...]
    protections: frozenset[str]
    later: tuple[tuple[str, ...], ...] = ()


def intact(reader: Reader, lock: HistoryLock) -> bool:
    """Check the persisted definitions, including each trigger body, not just its name."""
    files = (lock.tables, *lock.later)
    known = [table for file in files for table in file]
    schema = reader.query_one(
        "SELECT version, checksum FROM plugin_schema WHERE plugin_id = ?", (lock.plugin_id,)
    )
    if schema is None or schema["version"] != len(files) or schema["checksum"] != lock.pin:
        return False
    rows = [
        r
        for table in known
        for r in reader.query(
            "SELECT type, name, sql FROM main.sqlite_schema WHERE tbl_name = ? AND sql IS NOT NULL",
            (table,),
        )
    ]
    # An additional unique index introduces a new REPLACE conflict outside the
    # primary and unique keys checked by the immutable INSERT guards.
    if any(r["type"] == "index" for r in rows):
        return False
    if {r["sql"] for r in rows if r["type"] == "trigger"} != lock.protections:
        return False
    tables = {r["name"]: r["sql"] for r in rows if r["type"] == "table"}
    if set(tables) != set(known):
        return False
    # SQLite stores each CREATE TABLE statement without its final separator.
    ddl = "".join(
        f"{number}:" + ";\n\n".join(tables[name] for name in file) + ";\n"
        for number, file in enumerate(files, 1)
    )
    return hashlib.sha256(ddl.encode()).hexdigest() == lock.pin
