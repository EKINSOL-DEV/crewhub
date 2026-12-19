"""One app per test module for a module whose tests each built and started their own (`create_app` and a lifespan: about 30 ms a test).

The app is the conftest's door world (`real_door`): built and started once per module, and before every test its database is put back to the
snapshot taken at the build, with its limiters, write-boundary recorder and read log (`_DoorWorld.reset`). What a test can change on the app
outside the database is put back before and after each test by `as_built`, or fails the test: a dependency override and a service made on
first use (the stream limiter) are removed; a change of the settings or of the routes fails. `test_cli_logins.py` proves the reset.
"""

import contextlib
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from conftest import TEST_HOME

_PORTALS: dict[int, Any] = {}
_BUILT: dict[int, tuple[frozenset[str], dict[str, Any], int]] = {}


def shared_app(real_door: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[FastAPI]:
    """The body of a module's `app` fixture."""
    # the door world names its own folder as the agents' home; these tests keep the home every other test has
    monkeypatch.setenv("CHL_AGENT_HOME", TEST_HOME)
    app = real_door.app
    _PORTALS[id(app)] = real_door.portal
    state = app.state.chl
    if id(app) not in _BUILT:  # the first test of the world: the app as built
        _BUILT[id(app)] = (
            frozenset(state.services),
            state.settings.model_dump(),
            len(app.router.routes),
        )
    as_built(app)
    yield app
    as_built(app)


def as_built(app: FastAPI) -> None:
    services, settings, routes = _BUILT[id(app)]
    state = app.state.chl  # type: ignore[attr-defined]
    app.dependency_overrides.clear()
    for name in set(state.services) - services:
        del state.services[name]
    assert state.settings.model_dump() == settings, "a test changed the settings of the shared app"
    assert len(app.router.routes) == routes, "a test added or removed a route of the shared app"


@contextlib.contextmanager
def served(app: FastAPI, **kw: Any) -> Iterator[TestClient]:
    """A client of the running app: its requests go through the world's own portal (no lifespan of its own)."""
    client = TestClient(app, base_url="http://localhost", **kw)
    client.portal = _PORTALS[id(app)]
    yield client
