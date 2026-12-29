"""Access taken without its history line, and given back: no open request is carried out that ends with the line."""

from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from typing import Any

import pytest

import test_delegated_writes_consume as asked
from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.service import HOST, AuthService
from crewhub_loops.db.connection import Database
from test_request_roles import _role
from test_request_roles import db as db
from test_requests_together import Asked, _account, _request, _switch

type Turn = Callable[..., None]


def _user(**fields: tuple[Any, Any]) -> Turn:
    """The person who clicked: what is changed, as (taken, given back)."""

    def turn(db: Database, *, on: bool) -> None:
        change = {name: both[on] for name, both in fields.items()}
        AuthService(db).update_user(asked.OWNER, acting=HOST, **change)

    return turn


TURNS: dict[str, Turn] = {
    "the agent that asked": lambda db, *, on: _switch(db, "ops-lead", on=on),
    "the agent it is about": lambda db, *, on: _switch(db, "second", on=on),
    "the person who clicked": _user(disabled=(True, False)),
    "that person is no admin": _user(role=("member", "admin")),
    "a role of the agent": lambda db, *, on: _role(db, "give" if on else "take"),
}
REQUESTS = ["right second *", "no-member second alpha", "lead second alpha", "right worker beta"]


@contextmanager
def _no_line(db: Database) -> Iterator[None]:
    with db.write() as conn:
        conn.execute(
            "CREATE TEMP TRIGGER no_line BEFORE INSERT ON main.audit_entries"
            " BEGIN SELECT RAISE(ABORT, 'broken'); END"
        )
    try:
        yield
    finally:
        with db.write() as conn:
            conn.execute("DROP TRIGGER no_line")


def _carried_out(db: Database, turn: Turn, name: str, *, clicked: bool, line: bool) -> bool:
    """Whether this one request, that stood ready, is still carried out afterwards."""
    _account(db, on=True)  # makes a second admin, so that the first can go
    if turn is TURNS["a role of the agent"]:
        turn(db, on=True)
    request = Asked(db, _request(db, name), click=clicked)
    lines = "SELECT count(*) AS n FROM audit_entries"
    before = db.query_one(lines)["n"]
    if line:
        turn(db, on=False)
    else:
        with _no_line(db):
            turn(db, on=False)
    assert (db.query_one(lines)["n"] > before) == line
    turn(db, on=True)
    try:
        if not clicked:
            request.click()
        request.carry_out()
    except ApiError:
        return False
    return True


@pytest.mark.parametrize("clicked", [True, False])
@pytest.mark.parametrize("name", REQUESTS)
@pytest.mark.parametrize("who", TURNS)
def test_no_open_request_is_carried_out_only_because_the_line_is_missing(
    db: Database, who: str, name: str, clicked: bool
) -> None:
    with closing(Database(":memory:")) as other:
        with db.exclusive("two worlds that begin the same") as one:
            with other.exclusive("the other of the two") as two:
                one.backup(two)
        whole = _carried_out(db, TURNS[who], name, clicked=clicked, line=True)
        without = _carried_out(other, TURNS[who], name, clicked=clicked, line=False)
    assert not without or whole
