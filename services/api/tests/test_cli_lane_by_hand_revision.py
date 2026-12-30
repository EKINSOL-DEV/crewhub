"""CL-954: after a start by hand the saved lane gets its new pane, also when the watcher cleared the
old one meanwhile; a lane that somebody changed meanwhile is not written over."""

from typing import Any

import pytest

from test_start_proof import load_crewhub

ROW: dict[str, Any] = {
    "agentId": "web-lead", "session": "s", "kind": "claude", "cwd": "/home/x/web", "pane": "w1:p1",
    "revision": 4, "desired": {"model": "opus", "effort": "high", "account": 1},
}  # fmt: skip
CLEARED = {**ROW, "pane": None, "revision": 5}
CHANGED = {**CLEARED, "desired": {**ROW["desired"], "model": "sonnet"}}
OTHER_ACCOUNT = {**CLEARED, "desired": {**ROW["desired"], "account": 2}}


@pytest.mark.parametrize(
    ("now", "written"), [(ROW, [4]), (CLEARED, [5]), (CHANGED, []), (OTHER_ACCOUNT, [])]
)
def test_only_the_pane_may_have_moved_during_a_start_by_hand(
    now: dict[str, Any],
    written: list[int],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cli = load_crewhub()
    writes: list[Any] = []
    monkeypatch.setattr(cli, "admin_name", lambda: "crew-lead")
    monkeypatch.setattr(cli, "AdminApi", lambda *_: None)
    monkeypatch.setattr(cli, "existing_lane", lambda _api, _name: now)
    monkeypatch.setattr(cli, "put_lane", lambda _api, _name, fields: writes.append(fields))
    cli.fix_lane_by_hand("web-lead", cli._lane_to_restart(ROW, "s"), "w2:p1")
    assert [(w["revision"], w["pane"]) for w in writes] == [(n, "w2:p1") for n in written]
    assert ("was changed while it started" in capsys.readouterr().err) is not bool(written)
