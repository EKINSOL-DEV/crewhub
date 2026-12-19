"""CL-875: the guard of the bitbucket-only route set (conftest.py `_cached_openapi`), in memory, on a small stand-in app (APIRoute objects, no server, no schema build):
a test that reaches that schema without the fixture's own value is recorded BEFORE the error is raised (so a handler that turns it into a 500 cannot hide it); a
parameter or a local fixture of the same name does not count; and the identity is the route set, so a plugin without routes beside bitbucket is the same set."""

from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.routing import APIRoute

import conftest

CORE = frozenset({("/api/health", ("GET",)), ("/api/tickets", ("GET", "POST"))})
BITBUCKET = ("/api/plugins/bitbucket/repo", ("GET",))


def _endpoint() -> None:
    return None


def _app(*plugins: str) -> Any:
    """Bitbucket's route on the core, with `plugins` installed (a plugin other than bitbucket adds no route)."""
    routes = [
        APIRoute(path, _endpoint, methods=list(methods))
        for path, methods in sorted(CORE | {BITBUCKET})
    ]
    installed = {name: None for name in plugins}
    return SimpleNamespace(
        routes=routes,
        openapi_schema=None,
        state=SimpleNamespace(
            chl=SimpleNamespace(services={"plugins": SimpleNamespace(installed=installed)})
        ),
    )


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(conftest, "_core_key", [CORE])


def _as(monkeypatch: pytest.MonkeyPatch, **funcargs: object) -> SimpleNamespace:
    item = SimpleNamespace(
        nodeid="tests/test_x.py::test_y", fixturenames=[*funcargs], funcargs=funcargs
    )
    monkeypatch.setattr(conftest, "_current_item", [item])
    return item


@pytest.mark.usefixtures("world")
def test_a_test_without_the_fixture_is_recorded_before_the_error_even_with_a_routeless_plugin_beside_bitbucket(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _as(monkeypatch)
    with pytest.raises(RuntimeError, match="CL-875: tests/test_x.py::test_y"):
        conftest._cached_openapi(
            _app("bitbucket", "quiet")
        )  # "quiet" adds no route: the same route set
    assert (
        len(conftest._bitbucket_violations) == 1
        and "tests/test_x.py::test_y" in conftest._bitbucket_violations[0]
    )
    conftest._bitbucket_violations.clear()  # this test's own record (the teardown would fail it)


@pytest.mark.usefixtures("world")
def test_a_parameter_or_local_fixture_of_the_same_name_is_not_the_fixture(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _app("bitbucket")
    monkeypatch.setitem(
        conftest._schemas, conftest._route_key(app), {"built": "warm worker"}
    )  # a warm worker: the schema is there, the fixture did not run for this test
    _as(monkeypatch, bitbucket_only_schema="a value of a local fixture")
    with pytest.raises(RuntimeError, match="CL-875"):
        conftest._cached_openapi(app)
    conftest._bitbucket_violations.clear()


@pytest.mark.usefixtures("world")
def test_the_fixtures_own_value_and_the_built_schema_let_it_through(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _app("bitbucket", "quiet")
    monkeypatch.setitem(conftest._schemas, conftest._route_key(app), {"built": "by the fixture"})
    _as(monkeypatch, bitbucket_only_schema=conftest._bitbucket_only_token)
    assert conftest._cached_openapi(app) == {"built": "by the fixture"}
    assert conftest._bitbucket_violations == []


def _teardown(item: SimpleNamespace, inner: BaseException | None = None) -> None:
    """The conftest's teardown WRAPPER, driven by hand (as test_live_paths_guard.py does): it runs to its `yield`, then the stand-in rest of the teardown ends
    normally or with `inner`."""
    wrapper = conftest.pytest_runtest_teardown(item, None)
    next(wrapper)
    try:
        if inner is None:
            wrapper.send(None)
        else:
            wrapper.throw(inner)
    except StopIteration:
        return


def _swallowed(app: Any) -> None:
    """What a handler that answers 500 does with the error: nothing reaches the test."""
    try:
        conftest._cached_openapi(app)
    except RuntimeError:
        pass


@pytest.mark.usefixtures("world")
def test_the_teardown_wrapper_fails_a_swallowed_violation_after_every_finalizer(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The conftest hooks on a stand-in item: the setup clears, a violation a handler swallowed is a Failed at the teardown that names the test; a teardown that raised
    keeps its own exception with the violation as a note; a test with none passes. The real test is armed again at the end."""
    stand_in = SimpleNamespace(nodeid="tests/fake.py::a_test", fixturenames=[], funcargs={})
    monkeypatch.setattr(conftest, "_current_item", [stand_in])
    try:
        conftest.pytest_runtest_setup(stand_in)
        _swallowed(_app("bitbucket"))
        with pytest.raises(pytest.fail.Exception) as failed:
            _teardown(stand_in)
        assert "CL-875: tests/fake.py::a_test" in str(failed.value)
        conftest.pytest_runtest_setup(stand_in)
        _swallowed(_app("bitbucket", "quiet"))
        broke = RuntimeError("a finalizer broke")
        with pytest.raises(RuntimeError) as raised:
            _teardown(stand_in, broke)
        assert raised.value is broke and any("CL-875" in note for note in broke.__notes__)
        conftest.pytest_runtest_setup(stand_in)
        _teardown(stand_in)  # nothing recorded: no failure
    finally:
        conftest.pytest_runtest_setup(request.node)
