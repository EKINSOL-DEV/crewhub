"""CL-776 (the coordinator's Q6; Sol round 1 on #1698): a service install has no gate tool (`ekinsol-gate-slot`), so its lane watch runs with
`CHL_LANE_WATCH_GATE=none`. Then the gate is never looked for or run and the journal gets no "the gate status is not available" line every
10 minutes; quiet lanes report jobs `unknown`, as they did without the tool (no quiet wake). Without the setting (our host) nothing changes:
the gate is asked and a missing one is warned about. A value that is neither empty nor `none` is a configuration error, never a silent switch.

`scripts/lane-watch` is loaded as a module (its `main` does not run): a fake herdr records the gate calls, `lane_sweep.gate_candidates` is
replaced for the call, the clock is fixed. In memory: no process, no file, no network."""

from types import SimpleNamespace
from typing import Any

import pytest

from test_lane_watch_pinned_to_the_contract import load_lane_watch

QUIET = (("default", "crewhub-lead"), "w1:p1")  # one quiet lane past the 181 s mark: (key, pane)


class FakeHerdr:
    def __init__(self) -> None:
        self.gate_calls = 0
        self.gate_problem = "not found"

    def gate(self, _timeout: float) -> None:
        self.gate_calls += 1
        return None  # the tool is missing


def verdicts(
    watch: Any, monkeypatch: pytest.MonkeyPatch, *, gate: bool
) -> tuple[Any, FakeHerdr, tuple[dict, int]]:
    herdr = FakeHerdr()
    watcher = watch.Watcher(
        sessions=["default"], host="box", herdr=herdr, put=lambda _b: None,
        spool=SimpleNamespace(rows=0), rules=None, mono=lambda: 1000.0, wall=lambda: 1.8e9, gate=gate,
    )  # fmt: skip
    monkeypatch.setattr(watch.lane_sweep, "gate_candidates", lambda _step, _now: [QUIET])
    return watcher, herdr, watcher._gates(None, 1000.0, 1002.0)


def test_with_no_gate_tool_the_gate_is_never_run_nor_warned_about_and_our_host_is_unchanged(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    watch = load_lane_watch()
    assert watch.gate_wanted({}) is True and watch.gate_wanted({"CHL_LANE_WATCH_GATE": ""}) is True
    assert watch.gate_wanted({"CHL_LANE_WATCH_GATE": "none"}) is False
    for typo in ("off", "None", "no", " none"):
        with pytest.raises(watch.ConfigProblem):
            watch.gate_wanted({"CHL_LANE_WATCH_GATE": typo})

    watcher, herdr, result = verdicts(watch, monkeypatch, gate=False)
    assert result == ({QUIET[0]: "unknown"}, 0)
    assert herdr.gate_calls == 0 and watcher.gate_status is None
    assert "gate status is not available" not in capsys.readouterr().err

    watcher, herdr, result = verdicts(watch, monkeypatch, gate=True)  # our host: as before
    assert result == ({QUIET[0]: "unknown"}, 0)
    assert herdr.gate_calls == 1 and watcher.gate_status == "missing"
    assert "gate status is not available" in capsys.readouterr().err
