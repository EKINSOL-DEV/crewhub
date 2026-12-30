"""A start looks for the agent's name in EVERY running herdr session, not only the lane row's (CL-276).

A lead that runs in session B while its lane row says A used to be started a second time with the same key. Fake herdr and no API: the pure start
(`start_lead`, the road of `host watch`) and setup's space road.
"""

import json
from pathlib import Path
from typing import Any

import pytest

from test_setup_space import LEAD, POSTMAN, World


def lane(world: World, session: str = "a") -> dict[str, Any]:
    return {
        "session": session,
        "kind": "claude",
        "model": "opus",
        "effort": "medium",
        "cwd": str(world.work),
    }


def started(world: World) -> list[list[str]]:
    return [c for c in world.calls() if c[2:4] == ["agent", "start"] or c[2:4] == ["pane", "split"]]


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: its code looks at HOME, which existed for every test before
def test_a_lead_running_in_another_session_is_not_started_a_second_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    world = World(tmp_path, monkeypatch, sessions={"a": {"other": "idle"}, "b": {LEAD: "idle"}})
    answer, pane = world.crewhub.start_lead(LEAD, lane(world), lambda: True)
    assert (answer, pane) == ("name_taken", None)
    assert "session b" in capsys.readouterr().err  # the detail names where it runs
    assert started(world) == []  # no pane split, no agent started


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: its code looks at HOME, which existed for every test before
def test_the_postman_of_another_installation_in_another_session_is_not_a_reason_to_refuse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two installations on one machine each have a `postman` in their OWN session: the scan is for leads only."""
    world = World(tmp_path, monkeypatch, sessions={"a": {"other": "idle"}, "b": {POSTMAN: "idle"}})
    answer, pane = world.crewhub.start_lead(POSTMAN, lane(world), lambda: True)
    assert answer == "ok" and pane is not None


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: its code looks at HOME, which existed for every test before
def test_a_stopped_session_is_ignored_and_the_start_goes_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = World(tmp_path, monkeypatch, sessions={"a": {"other": "idle"}}, stopped=["b"])
    answer, pane = world.crewhub.start_lead(LEAD, lane(world), lambda: True)
    assert answer == "ok" and pane is not None


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: its code looks at HOME, which existed for every test before
def test_a_session_that_cannot_be_listed_is_skipped_with_one_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    world = World(tmp_path, monkeypatch, sessions={"a": {"other": "idle"}, "c": {}})
    config = world.config()
    config.update(hang_agent_list=["c"], hang_seconds=3)  # c accepts the call and never answers
    (world.fake / "config.json").write_text(json.dumps(config))
    monkeypatch.setenv("POSTMAN_HERDR_LIST_TIMEOUT", "0.5")
    answer, _pane = world.crewhub.start_lead(LEAD, lane(world), lambda: True)
    assert answer == "ok"
    assert capsys.readouterr().err.count("could not look in herdr session c") == 1


@pytest.mark.usefixtures(
    "private_home"
)  # CL-836: its code looks at HOME, which existed for every test before
def test_when_session_list_itself_fails_the_start_goes_on_with_a_line_never_silently(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    world = World(tmp_path, monkeypatch, sessions={"a": {"other": "idle"}})

    def broken() -> Any:
        raise world.crewhub.Answer("no_herdr", "herdr did not list its sessions")

    monkeypatch.setattr(world.crewhub, "herdr_session_rows", broken)
    answer, _pane = world.crewhub.start_lead(LEAD, lane(world), lambda: True)
    assert answer == "ok" and "looked for in session a only" in capsys.readouterr().err


def test_setups_space_road_makes_nothing_for_a_lead_that_runs_in_another_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = World(tmp_path, monkeypatch, sessions={"a": {}, "b": {LEAD: "idle"}})
    steps = world.setup("a")
    assert steps[-1]["answer"] == "name_taken" and "session b" in steps[-1]["detail"]
    assert "created" not in world.config()  # no workspace, no pane
