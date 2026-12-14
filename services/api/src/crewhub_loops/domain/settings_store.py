"""CL-689: the ONE compare-and-swap write of a keyed setting with a revision (CL-21's store).

A key without a row is "the default" at revision 0. A write names the revision its caller saw;
any other is 409 `version_conflict` with the caller's own sentence and `currentRevision` (after
the caller's own detail keys). Then the row is inserted at revision 1, or updated to the next
revision; a write that changes nothing still takes a revision, as each of its callers always did.

Four writes use it: a project feature and a project rule (`project_features`), a feature of the
installation (`global_features`) and a project's plugin switch (`project_plugins`). The ticket
rule overrides are another store (one JSON object per ticket, deleted when empty, a write that
changes nothing takes no revision) and do not use it. The callers keep their gates, their checks,
their audit rows and their events: this module only reads the revision, compares and writes.

The tables and their columns are a closed set named here; a caller names one of them and never
gives SQL text of its own."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass

from crewhub_loops.api.errors import ApiError
from crewhub_loops.domain.tx import Tx


@dataclass(frozen=True)
class Store:
    table: str
    keys: tuple[str, ...]  # the primary key's columns, in their order in the statements
    column: str  # the stored value's column


STORES: dict[str, Store] = {
    s.table: s
    for s in (
        Store("project_features", ("project_id", "key"), "value"),
        Store("global_features", ("key",), "value"),
        Store("project_plugins", ("project_id", "plugin_id"), "enabled"),
    )
}


def cas_write(
    tx: Tx,
    table: str,
    key: Mapping[str, str],
    stored: object,
    *,
    expected: int,
    actor_id: str,
    now: str,
    conflict: str,
    detail: Mapping[str, object] | None = None,
    before_write: Callable[[], None] | None = None,
) -> int:
    """Compare `expected` with the row's revision (0 for no row), then INSERT at 1 or UPDATE to
    +1; returns the new revision.

    `stored` is the value as the column holds it (the caller encodes it). `before_write` runs
    after the compare and before the write: a caller's own refusal that must come after a stale
    revision (the milestones in use of a project feature)."""
    store = STORES[table]
    if set(key) != set(store.keys):
        raise ValueError(f"{store.table} is keyed by {', '.join(store.keys)}")
    where = " AND ".join(f"{column} = ?" for column in store.keys)
    values = tuple(key[column] for column in store.keys)
    row = tx.query_one(f"SELECT revision FROM {store.table} WHERE {where}", values)  # noqa: S608
    current = int(row["revision"]) if row is not None else 0
    if expected != current:
        raise ApiError("version_conflict", conflict, {**(detail or {}), "currentRevision": current})
    if before_write is not None:
        before_write()
    if row is None:
        columns = ", ".join((*store.keys, store.column))
        marks = ", ".join("?" * (len(store.keys) + 1))
        tx.execute(
            f"INSERT INTO {store.table} ({columns}, revision, updated_at, updated_by)"  # noqa: S608
            f" VALUES ({marks}, 1, ?, ?)",
            (*values, stored, now, actor_id),
        )
        return 1
    tx.execute(
        f"UPDATE {store.table} SET {store.column} = ?, revision = revision + 1, updated_at = ?,"  # noqa: S608
        f" updated_by = ? WHERE {where}",
        (stored, now, actor_id, *values),
    )
    return current + 1
