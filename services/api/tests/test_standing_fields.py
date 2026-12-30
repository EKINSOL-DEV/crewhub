"""CL-917: `AuthStore.update_user` and `apply_project_update` choose their columns at run time, so
`scripts/check_standing_writers.py` lists them with a `?`. Here their fields are written out.

Red after a new field? First say whether it touches a role (a lead, a membership, or what an account
is). If it does, that road writes the project roles too. Only then add it here."""

import inspect
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

import crewhub_loops
from crewhub_loops.auth.store import AuthStore
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import projects

SRC = Path(crewhub_loops.__file__).parent
# parameter -> a value that changes something
USER = {"display_name": "Else", "role": "admin", "disabled": True, "password_hash": "h"}
USER_NO_COLUMN = {
    "self", "user_id", "keep_session", "new_session", "expected_cred_version", "require_session",
    "guard", "audit",
}  # fmt: skip
USER_COLUMNS = {"role", "disabled", "password_hash", "cred_version", "updated_at"}
# what `wanted` may hold, and beside it
PROJECT = {
    "name": "Else", "key": "ZZ", "lead_id": "other", "description": "Else", "herdr_session": "s2",
    "color": "coral", "icon": "star", "root_folder": "/srv/else", "type": "app",
}  # fmt: skip
PROJECT_BESIDE = {"extra_folders": ["/srv/more"], "release": {"app_note": "own"}}
PROJECT_NO_COLUMN = {
    "db", "bus", "slug", "actor_id", "revision", "known_types", "reserved", "after_commit",
    "owner_user_id", "authorization",
}  # fmt: skip
PROJECT_COLUMNS = {
    *PROJECT, "extra_folders", "app_note", "release_seeded_at", "revision", "folders_revision",
    "updated_at",
}  # fmt: skip


@contextmanager
def _written(db: Database, table: str) -> Iterator[set[str]]:
    """The columns that the UPDATE statements on this table name."""
    columns: set[str] = set()

    def look(sql: str) -> None:
        if found := re.match(rf"UPDATE {table} SET (.*) WHERE ", sql, re.DOTALL):
            columns.update(re.findall(r"(\w+) = ", found[1]))

    with db.write() as conn:
        conn.set_trace_callback(look)
    try:
        yield columns
    finally:
        with db.write() as conn:
            conn.set_trace_callback(None)


def _parameters(function: Callable[..., Any]) -> set[str]:
    return set(inspect.signature(function).parameters)


def test_the_fields_of_an_account_change_are_the_known_ones(project_db: Database) -> None:
    assert _parameters(AuthStore.update_user) == USER.keys() | USER_NO_COLUMN
    store = AuthStore(project_db)
    store.create_user("sam", "Sam", "member", None)
    with _written(project_db, "users") as columns:
        assert store.update_user("sam", **USER)  # type: ignore[arg-type]
    assert columns == USER_COLUMNS


def test_the_fields_of_a_project_change_are_the_known_ones(
    project_db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    given = PROJECT.keys() | PROJECT_BESIDE.keys()
    assert _parameters(projects.update_project) == given | PROJECT_NO_COLUMN
    assert set(projects.RELEASE_COLUMNS) == PROJECT_BESIDE["release"].keys()  # type: ignore[attr-defined]
    held: list[set[str]] = []
    real = projects.apply_project_update

    def look(tx: Any, slug: str, row: Any, wanted: dict[str, Any], **more: Any) -> bool:
        held.append(set(wanted))
        return real(tx, slug, row, wanted, **more)

    monkeypatch.setattr(projects, "apply_project_update", look)
    with project_db.write() as conn:
        conn.execute(
            "INSERT INTO principals (id,kind,display_name,created_at)"
            " VALUES ('other','agent','Other','t')"
        )
        conn.execute(
            "INSERT INTO agents (principal_id,herdr_session,role) VALUES ('other','s','lead')"
        )
    with _written(project_db, "projects") as columns:
        projects.update_project(
            project_db, None, "alpha", known_types=["app"], **PROJECT, **PROJECT_BESIDE
        )
    assert held == [set(PROJECT)]
    assert columns == PROJECT_COLUMNS


def test_a_project_change_has_no_caller_with_fields_of_its_own() -> None:
    """The fourth argument is `wanted`, an open dictionary: each caller is written out."""
    calls = {
        (path.relative_to(SRC).as_posix(), call.split(",")[3].strip())
        for path in SRC.rglob("*.py")
        for call in path.read_text(encoding="utf-8").split("apply_project_update(")[1:]
    }
    assert calls == {
        ("domain/projects.py", "wanted: dict[str"),  # the function itself
        ("domain/projects.py", "wanted"),  # `update_project`, above
        ("domain/owner_requests.py", '{"lead_id": payload["leadId"]}'),
    }
