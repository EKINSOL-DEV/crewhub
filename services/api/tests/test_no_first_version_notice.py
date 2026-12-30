"""CL-853: with the roles on, an admin is told which projects have no first version of their roles.
A program of before the project roles makes such a project, and then only an admin can work in it."""

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from crewhub_loops.api.routers import health
from crewhub_loops.auth.deps import Principal
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import project_access
from crewhub_loops.settings import Settings
from test_held_roles import db  # noqa: F401 - the fixture: `pr_1` has a first version, `pr_2` none
from test_roles_unreadable import ADMIN, OTHERS, put


def _told(db: Database, who: Any, monkeypatch: pytest.MonkeyPatch) -> Any:  # noqa: F811
    for probe in ("_connects", "_socket_ok"):
        monkeypatch.setattr(health, probe, lambda *_: True)
    state: Any = SimpleNamespace(settings=Settings(db_path=Path(":memory:")), db=db, services={})
    request: Any = SimpleNamespace(state=SimpleNamespace(principal=who))
    said = health.health(request, state)
    assert said["ok"] is True
    return said.get("noFirstVersion", "no word of it")


def _project(db: Database, slug: str, name: str) -> None:  # noqa: F811
    with db.write() as conn:
        conn.execute(
            "INSERT INTO projects (id,slug,key,name,lead_id,created_at,updated_at)"
            " VALUES (?,?,?,?,'leader','t','t')",
            (f"pr_{slug}", slug, slug.upper(), name),
        )


def test_an_admin_is_told_while_the_roles_are_on_and_it_goes_away_by_itself(
    db: Database,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for position in ("off", "log"):
        put(db, position)
        assert _told(db, ADMIN, monkeypatch) == "no word of it"
    put(db, "on")
    beta = {"projects": [{"slug": "beta", "name": "Beta"}], "more": 0}
    assert _told(db, ADMIN, monkeypatch) == beta
    with db.write() as conn:
        conn.execute("UPDATE projects SET archived_at='t' WHERE id='pr_2'")
    assert _told(db, ADMIN, monkeypatch) == "no word of it"  # nobody works in it
    with db.write() as conn:
        conn.execute("UPDATE projects SET archived_at=NULL WHERE id='pr_2'")
    assert _told(db, ADMIN, monkeypatch) == beta
    with db.write() as conn:
        conn.execute(
            "INSERT INTO project_access_revisions (project_id,revision,operation_id,plan_kind,"
            "saved_by,saved_at) VALUES ('pr_2',1,'seed1','seed','ada','t')"
        )
    assert _told(db, ADMIN, monkeypatch) == "no word of it"


def test_only_a_human_admin_in_their_own_browser_is_told(
    db: Database,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    put(db, "on")
    login = Principal("boss", "user", "x", "login", role="admin")
    for who in (*OTHERS, login):
        assert _told(db, who, monkeypatch) == "no word of it"


@pytest.mark.parametrize(("extra", "more"), [(4, 0), (5, 1), (9, 5)])
def test_five_are_named_and_the_others_counted(
    db: Database,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    extra: int,
    more: int,
) -> None:
    put(db, "on")
    for n in range(extra):
        _project(db, f"n{n}", f"alfa {n}")
    said = _told(db, ADMIN, monkeypatch)
    names = [p["name"] for p in said["projects"]]
    assert names == sorted([*(f"alfa {n}" for n in range(extra)), "Beta"], key=str.lower)[:5]
    assert said["more"] == more


def test_a_fault_never_makes_the_server_look_ill(
    db: Database,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    put(db, "on")
    monkeypatch.setattr(project_access, "without_history", lambda _: 1 / 0)
    assert _told(db, ADMIN, monkeypatch) == "no word of it"
    put(db, "off")
    with db.write() as conn:
        conn.execute("UPDATE global_features SET value='[1]' WHERE key='roles_enforced'")
    assert _told(db, ADMIN, monkeypatch) == "no word of it"  # another line says that already
