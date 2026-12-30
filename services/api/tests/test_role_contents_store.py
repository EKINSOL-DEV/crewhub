"""What a role contains in a project, and its status rules, cannot be rewritten: a row begins in the
newest revision, ends once and never comes back. In memory, on the migrated snapshot."""

import sqlite3

import pytest

from test_project_access_s2 import REV, SEED

TABLES = {
    "project_own_roles": ("role", ("reviewer",)),
    "project_own_role_actions": ("role, action", ("reviewer", "ticket.close")),
    "project_status_rules": ("change, action", ("move:backlog>planned:open", "none")),
}


@pytest.mark.parametrize("table", TABLES)
def test_a_stored_row_begins_ends_once_and_is_never_rewritten(project_db, table: str) -> None:  # noqa: ANN001
    columns, values = TABLES[table]
    marks = ", ".join("?" * len(values))
    add = f"INSERT {{}} INTO {table} (project_id, {columns}, from_rev) VALUES ('pr_1', {marks}, ?)"
    end = f"UPDATE {table} SET to_rev = ? WHERE to_rev IS NULL"  # noqa: S608
    with project_db.write() as conn:
        with pytest.raises(sqlite3.IntegrityError):  # no revision: not even the first filling
            conn.execute(add.format(""), (*values, 1))
        conn.execute(SEED.format(""))
        conn.execute(REV.format(""), (1, "seed1", "seed"))
        if table == "project_own_role_actions":
            conn.execute("INSERT INTO project_own_roles VALUES ('pr_1', 'reviewer', 1, NULL)")
        conn.execute(add.format(""), (*values, 1))
        for refused, given in (
            (add.format("OR REPLACE"), (*values, 1)),
            (f"DELETE FROM {table}", ()),  # noqa: S608
            (end, (1,)),
        ):
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(refused, given)
        conn.execute(REV.format(""), (2, "op2", "definition"))
        with pytest.raises(sqlite3.IntegrityError):  # a second live row
            conn.execute(add.format("OR REPLACE"), (*values, 2))
        conn.execute(end, (2,))
        with pytest.raises(sqlite3.IntegrityError):  # never revived
            conn.execute(f"UPDATE {table} SET to_rev = NULL")  # noqa: S608
        conn.execute(add.format(""), (*values, 2))
        rows = conn.execute(f"SELECT from_rev, to_rev FROM {table} ORDER BY 1").fetchall()  # noqa: S608
    assert [tuple(r) for r in rows] == [(1, 2), (2, None)]
