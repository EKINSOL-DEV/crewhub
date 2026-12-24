"""CL-853: while an agent's request runs, no statement writes a table that says `not-by-an-agent`.

`scripts/write_tables.py` proves those words by reading the code. This watches them in every test
that makes a request. It exists ONLY here: it wraps
`FastAPI.__call__` and sets SQLite's trace callback in the test process, and nothing in the package
knows it, so it cannot be switched on in a running server.

"An agent" is the caller the request itself resolved: an agent's key, or a terminal that acts with
the owner's login.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Iterator
from contextvars import ContextVar
from pathlib import Path
from typing import Any
from weakref import WeakSet

import pytest
from fastapi import FastAPI

from crewhub_loops.auth.deps import current_principal

WORDS = Path(__file__).resolve().parents[3] / "scripts" / "write-table-words.txt"
TABLES = [
    line.split(" | ")[0]
    for line in WORDS.read_text(encoding="utf-8").splitlines()
    if " | not-by-an-agent | " in line
]
_WRITE = re.compile(
    r"\b(?:INSERT\s+(?:OR\s+\w+\s+)?INTO|REPLACE\s+INTO|UPDATE(?:\s+OR\s+\w+)?|DELETE\s+FROM)\s+"
    r"[\"`\[]?(?:main[\"`\]]?\.[\"`\[]?)?(" + "|".join(TABLES) + r")\b",
    re.IGNORECASE,
)
_TEXT = re.compile(r"'(?:[^']|'')*'")
_VERBS = ("INSERT ", "UPDATE ", "DELETE ", "REPLACE ")
_scope: ContextVar[Any] = ContextVar("agent_table_scope", default=None)
_watched: WeakSet[Any] = WeakSet()
_found: list[str] = []
_BELOW = (
    "crewhub_loops.db",
    "crewhub_loops.domain.tx",
)  # the message names who asked for the write


def _by_an_agent(scope: Any) -> bool:
    principal = scope["state"].get("principal")
    if principal is None:  # a test that puts its own caller in the place of the login
        given = scope["app"].dependency_overrides.get(current_principal)
        principal = given() if given is not None and not given.__code__.co_argcount else None
    return getattr(principal, "kind", "") in ("agent", "pairing")


def _written(sql: str) -> str | None:
    """The table of `TABLES` this one statement writes. It is asked for every statement of every
    request, so the first word decides how much is read: a SELECT writes nothing, and a statement
    that begins with its verb names its table right there. Any other beginning (WITH, a comment, a
    space, small letters) is searched as a whole."""
    if sql.startswith("SELECT "):
        return None
    if (_WRITE.match if sql.startswith(_VERBS) else _WRITE.search)(sql) is None:
        return None
    hit = _WRITE.search(_TEXT.sub("''", sql))  # not: a comment that quotes a statement
    return None if hit is None else hit[1].lower()


def _judge(sql: str) -> None:
    scope = _scope.get()
    if scope is None or (table := _written(sql)) is None or not _by_an_agent(scope):
        return
    frame: Any = sys._getframe(1)
    while frame is not None and "crewhub_loops" not in frame.f_globals.get("__name__", ""):
        frame = frame.f_back
    while frame is not None and frame.f_globals["__name__"].startswith(_BELOW):
        frame = frame.f_back
    where = "?" if frame is None else f"{frame.f_globals['__name__']}.{frame.f_code.co_qualname}"
    _found.append(
        f"{scope['method']} {scope['path']}: an agent wrote {table} ({where}), and "
        "scripts/write-table-words.txt says `not-by-an-agent`"
    )


_real_call = FastAPI.__call__


async def _call(self: FastAPI, scope: Any, receive: Any, send: Any) -> None:
    db = getattr(getattr(self.state, "chl", None), "db", None)
    if scope["type"] != "http" or db is None:
        await _real_call(self, scope, receive, send)
        return
    if db not in _watched:
        _watched.add(db)
        with db.exclusive("the test recorder looks at the statements") as conn:
            conn.set_trace_callback(_judge)
    scope.setdefault("state", {})
    token = _scope.set({**scope, "app": self})
    try:
        await _real_call(self, scope, receive, send)
    finally:
        _scope.reset(token)


FastAPI.__call__ = _call  # type: ignore[method-assign]


def take() -> list[str]:
    found = list(_found)
    _found.clear()
    return found


@pytest.fixture(autouse=True)
def agents_keep_out_of_these_tables() -> Iterator[None]:
    yield
    found = take()
    assert not found, "\n".join(found)
