"""CL-632: the caller's HERDR_* and CREWHUB_* variables are cleared for a test, and given back afterwards (in memory)."""

import os

import pytest

import caller_env
import child_env
from owner_id import OWNER_ID


def test_the_callers_pane_variables_are_cleared_and_restored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HERDR_PANE_ID", "w1:p2")
    monkeypatch.setenv("CREWHUB_AGENT", "postman")
    monkeypatch.setenv("CHL_KEEP_ME", "1")
    with pytest.MonkeyPatch.context() as inner:
        names = caller_env.clear_caller_environment(inner)
        assert {"HERDR_PANE_ID", "CREWHUB_AGENT"} <= set(names)
        assert not [n for n in os.environ if n.startswith(caller_env.PREFIXES)]
        assert os.environ["CHL_KEEP_ME"] == "1"  # only the two prefixes
    assert os.environ["HERDR_PANE_ID"] == "w1:p2" and os.environ["CREWHUB_AGENT"] == "postman"


def test_a_test_sees_no_pane_variable_unless_it_sets_one() -> None:
    """The autouse fixture ran before this body: nothing of the caller's pane is left, in or out of a pane. The only CREWHUB_* names that remain are the SAFE DEFAULTS of
    `child_env.SAFE_PATHS` (CL-639: `CREWHUB_SOCKET`, `CREWHUB_SECRETS_DIR`, ...: paths under the worker's never-made folder, CL-836, never a value the caller had)."""
    left = {n for n in os.environ if n.startswith(caller_env.PREFIXES)}
    assert left == {n for n in child_env.SAFE_PATHS if n.startswith(caller_env.PREFIXES)}
    assert not [n for n in left if n.startswith("HERDR_")]


def test_the_clear_removes_what_the_caller_had_even_where_the_caller_had_nothing() -> None:
    """CL-633: the sentinels are planted before the autouse fixture runs (conftest.py `pytest_runtest_protocol`), so without the clear this fails on every machine."""
    assert set(caller_env.planted) == set(
        caller_env.SENTINELS
    )  # the plant itself ran, or this test proves nothing
    assert not [
        n for n in caller_env.SENTINELS if n in os.environ and n != "CHL_OWNER_USER_ID"
    ]  # every other planted name: absent
    assert (
        os.environ.get("CHL_OWNER_USER_ID") == OWNER_ID
    )  # CL-752: Settings() answers the tests' own owner (conftest.py sets it after the clear), never a stranger the shell named


def test_the_last_sweep_removes_a_name_that_holds_its_made_up_value_and_nothing_else(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CL-633: what the session's end does after an interrupt (in memory; no pytest is interrupted here)."""
    monkeypatch.setenv("HERDR_CL633_SENTINEL", caller_env.SENTINELS["HERDR_CL633_SENTINEL"])
    monkeypatch.setenv("CREWHUB_CL633_SENTINEL", "a value the caller chose")
    assert caller_env.sweep_sentinels() == ["HERDR_CL633_SENTINEL"]
    assert "HERDR_CL633_SENTINEL" not in os.environ
    assert os.environ["CREWHUB_CL633_SENTINEL"] == "a value the caller chose"
