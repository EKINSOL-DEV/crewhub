"""One app per test module for a module whose tests each built and started their own (`create_app` and a lifespan: about 30 ms a test).

The app is the conftest's door world (`real_door`): built and started once per module, and before every test its database is put back to the
snapshot taken at the build, with its limiters, write-boundary recorder and read log (`_DoorWorld.reset`). What a test can change on the app
outside the database is put back before and after each test by `as_built`, or fails the test: a dependency override and a service made on
first use (the stream limiter) are removed; a change of the settings or of the routes fails. `test_cli_logins.py` proves the reset.

NOT put back: the counters a service keeps in process memory for the life of the app, for example `CliLogins._touched` (when a login was last
seen) and the same time of an agent's key and a computer's key (written once, so only the first test that uses the key writes it), the event
bus's counters and the permission observer's counters. They carry over from one test to the next, so no test may assert on
them through the shared app: a test that needs one builds its own app.

The baseline (what the app was as built) and the world's portal are kept ON the app (`app.state`), so they live and die with it.
"""

import contextlib
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from conftest import TEST_HOME

_BASELINE = (
    "tests_shared_app_baseline"  # (service names, settings, route count) of the app as built
)
_PORTAL = "tests_shared_app_portal"


def shared_app(real_door: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[FastAPI]:
    """The body of a module's `app` fixture."""
    # the door world names its own folder as the agents' home; these tests keep the home every other test has
    monkeypatch.setenv("CHL_AGENT_HOME", TEST_HOME)
    app = real_door.app
    state = app.state.chl
    if not hasattr(app.state, _BASELINE):  # the first test of the world: the app as built
        setattr(
            app.state,
            _BASELINE,
            (frozenset(state.services), state.settings.model_dump(), len(app.router.routes)),
        )
        setattr(app.state, _PORTAL, real_door.portal)
    as_built(app)
    yield app
    as_built(app)


def as_built(app: FastAPI) -> None:
    services, settings, routes = getattr(app.state, _BASELINE)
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
    client.portal = getattr(app.state, _PORTAL)
    yield client
