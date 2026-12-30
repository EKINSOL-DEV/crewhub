"""CL-853: a role that is given or taken by hand ends the open requests about the same agent in the
same project, as a right and a membership do."""

from collections.abc import Iterator
from contextlib import closing

import pytest

import test_delegated_writes_consume as asked
from crewhub_loops.api.errors import ApiError
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import project_access, role_changes
from test_request_valid_later import _by_hand
from test_requests_together import Asked, _project, _request, _with_broken_requests, _world


@pytest.fixture
def db() -> Iterator[Database]:
    """`second` is a member of alpha and beta, and both have a first version of their roles."""
    with closing(_world()) as db:
        for slug in ("alpha", "beta"):
            action, content = _request(db, f"member second {slug}")
            _by_hand(db, action, **content)
        with db.write() as conn:
            conn.execute(
                "INSERT INTO sessions (token_hash,user_id,created_at,last_seen_at,expires_at)"
                " VALUES ('own',?,'t','t','2999-01-01T00:00:00Z')",
                (asked.OWNER,),
            )
            conn.execute("INSERT INTO project_access_seed VALUES (1,'seed1',?,'t')", (asked.OWNER,))
            conn.execute(
                "INSERT INTO project_access_revisions (project_id,revision,operation_id,plan_kind,"
                "saved_by,saved_at) SELECT id,1,'seed1','seed',?,'t' FROM projects",
                (asked.OWNER,),
            )
        yield db


def _role(db: Database, change: role_changes.Change) -> None:
    """Gives `second` the role of reviewer in alpha, or takes it away, as an admin does it."""
    with db.reading() as reader:
        shown = role_changes.preview(
            reader, "alpha", "second", actor=asked.OWNER_P, owner_user_id=asked.OWNER,
            change=change, role="reviewer",
        )  # fmt: skip
    role_changes.apply(
        db, None, "alpha", "second", actor=asked.OWNER_P, session="own",
        owner_user_id=asked.OWNER, change=change, role="reviewer", expected_hash=shown["hash"],
    )  # fmt: skip


def _has_it(db: Database) -> bool:
    live = project_access.live_roles(db, _project(db, "alpha")["id"])
    return ("second", "reviewer") in {(r.principal_id, r.role) for r in live}


@pytest.mark.parametrize("clicked", [True, False])
@pytest.mark.parametrize("change", ["give", "take"])
@pytest.mark.parametrize(
    "name", ["right second alpha", "right second *", "no-member second alpha", "lead second alpha"]
)
def test_a_role_by_hand_ends_the_requests_about_that_agent_there(
    db: Database, name: str, change: role_changes.Change, clicked: bool
) -> None:
    if change == "take":
        _role(db, "give")
    request = Asked(db, _request(db, name), click=clicked)
    others = [Asked(db, _request(db, n)) for n in ("right second beta", "right worker *")]
    _role(db, change)
    assert _has_it(db) is (change == "give")
    ended = db.query_one(
        "SELECT declined_at FROM delegations WHERE message_id = ?", (request.message,)
    )
    assert ended is not None and ended["declined_at"] is not None
    request.has_ended(clicked=clicked)
    for other in others:
        other.carry_out()


@pytest.mark.parametrize("name", ["right second *", "no-member second alpha", "lead second alpha"])
def test_a_role_is_taken_also_when_the_request_cannot_be_ended(db: Database, name: str) -> None:
    """And the request is looked at again when it is carried out."""
    _role(db, "give")
    request = Asked(db, _request(db, name))
    _with_broken_requests(db, lambda: _role(db, "take"))
    assert not _has_it(db)
    request.has_ended()


def test_a_role_is_not_given_when_the_request_cannot_be_ended(db: Database) -> None:
    request = Asked(db, _request(db, "right second alpha"))
    with pytest.raises(ApiError, match="nothing changed"):
        _with_broken_requests(db, lambda: _role(db, "give"))
    assert not _has_it(db)
    request.carry_out()
