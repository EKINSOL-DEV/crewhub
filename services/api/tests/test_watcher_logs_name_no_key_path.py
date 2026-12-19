"""CL-840 (review round 2): the path of a refused key file never reaches a watcher's log. The refusal is the real one
(`read_key_file`'s, with its file read replaced by a refusal); the API, the nudger and the lead start road are fakes."""

import threading
from pathlib import Path
from types import SimpleNamespace

import crewhub
import pytest

from test_herdr_program_rule import load_script
from test_lane_watch_pinned_to_the_contract import load_lane_watch

POSTMAN = load_script("postman-watch", "postman_watch_key_paths")
LANE = load_lane_watch()
FOLDER = "/private/lab-marker"


@pytest.fixture
def refused(monkeypatch: pytest.MonkeyPatch):
    """The CliError `read_key_file` raises for an unusable key file. No secrets folder is named in the environment,
    so the watchers' last-line net cannot hide the path: only the road's own handling can."""
    monkeypatch.delenv("CREWHUB_SECRETS_DIR", raising=False)
    monkeypatch.setattr(crewhub, "secrets_hint", lambda *_: "")

    def unusable(_path, _folder, _modes, _limit, refuse, **_kw):
        raise refuse("not a regular file", True)

    monkeypatch.setattr(crewhub, "read_private_bytes", unusable)

    def make() -> crewhub.CliError:
        try:
            crewhub.read_key_file(
                Path(FOLDER) / "agent-postman.key", crewhub.KEY_FORMAT, "chl_", folder=FOLDER
            )
        except crewhub.CliError as exc:
            assert FOLDER in str(exc)  # a person at a terminal still gets the path
            return exc
        raise AssertionError("the key file was not refused")

    return make


def test_the_postman_stream_thread_logs_a_refused_key_without_its_path(refused, capsys) -> None:
    class Api:
        def stream_lines(self, _path):
            raise refused()

    wake, stop = threading.Event(), threading.Event()
    POSTMAN.stream_loop(Api(), wake, stop, sleep=lambda _s: None)
    err = capsys.readouterr().err
    assert stop.is_set() and "SecretPathError" in err
    assert "lab-marker" not in err


def test_the_postman_lane_thread_logs_a_refused_key_without_its_path(refused, capsys) -> None:
    def fast_lane(_now):
        raise refused()

    nudger = SimpleNamespace(fast_lane=fast_lane, lane_hold_until=0.0)
    client = SimpleNamespace(CliError=crewhub.CliError, EXIT_AUTH=crewhub.EXIT_AUTH)
    stop = threading.Event()
    POSTMAN.lane_loop(client, nudger, stop, clock=lambda: 0.0, wait=lambda _e, _t: True)
    err = capsys.readouterr().err
    assert stop.is_set() and "SecretPathError" in err
    assert "lab-marker" not in err


def test_a_lead_start_by_the_host_watch_names_the_agent_not_where_its_key_lies(
    monkeypatch, capsys
) -> None:
    lane = {"session": "s1", "kind": "claude", "model": "opus", "cwd": "/w"}
    monkeypatch.setattr(crewhub, "secrets_hint", lambda *_: "")
    monkeypatch.setattr(
        crewhub, "agent_start", lambda _spec: crewhub.lead_key_answer("w-lead", Path(FOLDER), False)
    )
    outcome = crewhub.StartResult()
    crewhub.start_lead("w-lead", lane, result=outcome)  # the host watch's road: not by a person
    assert (
        outcome.word == "no_key" and "agent w-lead" in outcome.detail
    )  # the lane's RESULT line reads this detail
    assert "lab-marker" not in outcome.detail + capsys.readouterr().err


@pytest.mark.parametrize("watch", [LANE, POSTMAN], ids=["lane-watch", "postman-watch"])
def test_the_watchers_log_never_shows_the_secrets_folder(watch, monkeypatch, capsys) -> None:
    monkeypatch.setenv("CREWHUB_SECRETS_DIR", FOLDER + "/")
    watch.log(f"cannot read {FOLDER}/agent-x.key")
    err = capsys.readouterr().err
    assert "lab-marker" not in err and "<the secrets folder>/agent-x.key" in err
