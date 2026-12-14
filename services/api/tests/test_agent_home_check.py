"""CL-280, CL-446: EVERY install (a generic config or this pc's own) without `CHL_AGENT_HOME` stops the start with one plain line naming the variable (there is no built-in home any
more: it was one machine's), `agent_home()` says the same, and the `outside_home` refusal names the home it was judged against (the code and the field stay as they were)."""

from pathlib import Path

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.main import create_app
from crewhub_loops.domain.agent_validation import MISSING_HOME, agent_home, validate_cwd
from crewhub_loops.settings import Settings

ROOT = Path(__file__).resolve().parents[3]


def app_for(tmp_path: Path, config: Path) -> None:
    create_app(
        Settings(
            state_dir=tmp_path,
            db_path=Path(":memory:"),
            uploads_dir=tmp_path / "u",
            config_dir=config,
            watchdog_mode="off",
        )
    )


@pytest.mark.parametrize(
    "config", ["config/generic", "config"]
)  # a generic install and this pc's own config
@pytest.mark.parametrize(
    "value", [None, ""]
)  # compose.local passes an EMPTY string when the env file lacks it
def test_an_install_without_the_home_stops_the_start_with_one_plain_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, config: str, value: str | None
) -> None:
    monkeypatch.delenv("CHL_AGENT_HOME", raising=False)
    if value is not None:
        monkeypatch.setenv("CHL_AGENT_HOME", value)
    with pytest.raises(ValueError, match="CHL_AGENT_HOME is not set") as stopped:
        app_for(tmp_path, ROOT / config)
    assert "\n" not in str(stopped.value) and str(stopped.value) == MISSING_HOME
    with pytest.raises(ValueError, match="CHL_AGENT_HOME is not set"):
        agent_home()  # not a silent fallback at run time either
    monkeypatch.setenv("CHL_AGENT_HOME", "/Users/someone")
    app_for(tmp_path, ROOT / config)  # with the variable it starts


def test_the_outside_home_refusal_names_the_home_it_was_judged_against(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CHL_AGENT_HOME", "/Users/someone")
    with pytest.raises(ApiError) as named:
        validate_cwd("/tmp/somewhere")
    assert "/Users/someone" in named.value.message
    assert named.value.detail == {"field": "cwd", "reason": "outside_home"}
