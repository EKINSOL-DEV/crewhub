"""CL-386: the 'run again' line of `crewhub setup` for `crewhub agent start` can be pasted as it is. Outside the herdr session it names (a plain Terminal) the start has no pane of the caller's to split next to
and refuses, so the line holds `--where space`; inside that session it is unchanged."""

import importlib.util
from pathlib import Path

import pytest

CREWHUB = Path(__file__).resolve().parents[3] / "clients" / "crewhub.py"


def test_the_again_line_holds_where_space_outside_the_session_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spec = importlib.util.spec_from_file_location("crewhub_cl386", CREWHUB)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    line = module._agent_start_again
    base = "crewhub agent start boing --kind claude --model opus --session default"
    for variable in ("HERDR_PANE_ID", "HERDR_SESSION"):
        monkeypatch.delenv(variable, raising=False)
    assert line("boing", "claude", "opus", "default") == base + " --where space"  # a plain Terminal
    monkeypatch.setenv("HERDR_PANE_ID", "w1:p1")
    monkeypatch.setenv("HERDR_SESSION", "other")
    assert (
        line("boing", "claude", "opus", "default") == base + " --where space"
    )  # a pane of ANOTHER session
    monkeypatch.setenv("HERDR_SESSION", "default")
    assert line("boing", "claude", "opus", "default") == base  # inside the session: nothing changes
    monkeypatch.delenv("HERDR_PANE_ID")
    assert (
        line("boing", "claude", "opus", "default") == base + " --where space"
    )  # the session name alone is no pane
    # both places of setup build the line through it
    text = CREWHUB.read_text()
    assert text.count("again = _agent_start_again(name, kind, model, args.session)") == 2


def test_the_gone_lead_again_line_carries_every_flag_the_start_needs(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """CL-407: by hand `lead start` reads only its flags, so the line holds the lane row's kind, model, cwd
    and effort and the session; `--where space` outside. Its no_lane sentence names the missing flags."""
    spec = importlib.util.spec_from_file_location("crewhub_cl407", CREWHUB)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    # a row in the exact shape GET /api/lanes serves: the router's own output model, dumped by alias
    from crewhub_loops.contracts.agents import LaneOut

    def served(cwd: str | None) -> dict[str, object]:
        return LaneOut(
            id="l1", kind="claude", session="default", name="boing", agent_id="boing", cwd=cwd,
            desired={"model": "opus", "effort": "high", "permission_mode": "default"},
            lifecycle="fixed", restarting=False, sort=0, revision=1,
        ).model_dump(mode="json", by_alias=True)  # fmt: skip

    row = served("/srv/my lead")
    base = "crewhub lead start boing --kind claude --model opus --effort high --cwd '/srv/my lead'"
    for variable in ("HERDR_PANE_ID", "HERDR_SESSION"):
        monkeypatch.delenv(variable, raising=False)
    assert (
        module._lead_start_again("boing", "default", row)
        == base + " --session default --where space"
    )
    monkeypatch.setenv("HERDR_PANE_ID", "w1:p1")
    monkeypatch.setenv("HERDR_SESSION", "default")
    assert module._lead_start_again("boing", "default", row) == base + " --session default"
    assert (
        module._lead_start_again("boing", "default") == "crewhub lead start boing --session default"
    )
    assert "crewhub lead start --help" not in CREWHUB.read_text()
    answer, pane = module.start_lead("boing", {"session": "default", "kind": "claude"})
    assert (answer, pane) == ("no_lane", None)
    err = capsys.readouterr().err
    assert "give --model, --cwd" in err and "agent start" not in err
