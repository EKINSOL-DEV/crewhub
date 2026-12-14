"""CL-632: no test reads the caller's pane environment. A test run from inside a herdr pane inherits `HERDR_*` (HERDR_PANE_ID, HERDR_SESSION, ...) and `CREWHUB_*`
(CREWHUB_AGENT, CREWHUB_SOCKET, ...); code under test reads them (`app_identity` takes HERDR_PANE_ID for the pane's vouched identity), so a result could depend on where
the run was started. conftest.py's autouse fixture clears them for every test; a test that needs one sets it itself, after the fixture."""

import os

import pytest

PREFIXES = ("HERDR_", "CREWHUB_")
# CL-633: a variable outside the two prefixes that code under test reads and the caller's shell may hold: `Settings.owner_user_id` (CHL_OWNER_USER_ID) decides who the owner is, so a
# test that builds `Settings()` without naming it would answer differently in a shell that exports one. Cleared for each test like the prefixes; a test that needs it sets it itself.
CLEARED = ("CHL_OWNER_USER_ID",)

# CL-633: what the self-test (`test_caller_env.py`) plants BEFORE the autouse clear runs, so that removing the clear fails it on every machine, not only where the caller happens to
# have such a variable. Made-up values; planted for that module's tests only, taken out again when each test ends (conftest.py `pytest_runtest_protocol`).
SENTINELS = {
    "HERDR_CL633_SENTINEL": "pane-of-a-stranger",
    "CREWHUB_CL633_SENTINEL": "agent-of-a-stranger",
    "CHL_OWNER_USER_ID": "stranger-cl633",
}
SELF_TEST_MODULE = "test_caller_env"
planted: list[
    str
] = []  # the names planted for the test that is running now (empty for every other test)
_before: dict[
    str, str | None
] = {}  # what each planted name held before (the caller's own value comes back, not a deletion)


def plant_sentinels(module: str | None) -> None:
    """Called before any fixture of a test is built. Only the self-test's module gets the sentinels (nothing else may see them)."""
    if module == SELF_TEST_MODULE:
        for name, value in SENTINELS.items():
            _before[name] = os.environ.get(name)
            os.environ[name] = value
        planted[:] = list(SENTINELS)


def take_out_sentinels() -> None:
    """Called when the test is over, after every finalizer (the monkeypatch of the clear has put back what it removed: the sentinels): none is left for the next test."""
    for name in planted:
        was = _before.pop(name, None)
        if was is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = was
    planted.clear()


def clear_caller_environment(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Remove every HERDR_* and CREWHUB_* variable and the names of `CLEARED` (restored when the monkeypatch ends); the names cleared, never their values."""
    names = [name for name in os.environ if name.startswith(PREFIXES) or name in CLEARED]
    for name in names:
        monkeypatch.delenv(name)
    return names


def sweep_sentinels() -> list[str]:
    """CL-633 (outside review, round 1): the last sweep, at the END of the session, after every fixture is finalized. On a normal test the clear's monkeypatch is undone before
    `take_out_sentinels` runs; after an interrupt (`KeyboardInterrupt`) pytest finalizes the function fixtures only at the session's end (`runner.pytest_sessionfinish`), and that undo puts
    the planted values BACK. A name that still holds exactly its made-up VALUE is removed; a name that holds anything else (a caller's own value) is never touched. Returns the names removed."""
    gone = [name for name, value in SENTINELS.items() if os.environ.get(name) == value]
    for name in gone:
        del os.environ[name]
    return gone
