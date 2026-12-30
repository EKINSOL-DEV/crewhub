"""CL-856: no project can switch Intake on while something about it is open."""

from pathlib import Path
from typing import Any

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import AppState
from crewhub_loops.domain import intake_open, plugin_receipts, plugins
from test_intake_service import ADMIN, PROJECT
from test_plugin_intake_host import app as app
from test_plugin_intake_host import bind, mount
from test_plugin_permissions import _switch

ONE = intake_open.Line("one", "This is not done.")
TWO = intake_open.Line("two", "Nor is this.")


def _switches(app: AppState) -> int:
    row = app.db.query_one("SELECT count(*) AS n FROM audit_entries WHERE action LIKE 'plugins.%'")
    assert row is not None
    return int(row["n"])


def test_the_list_as_it_stands_in_the_code_keeps_intake_off(
    app: AppState, intake_list: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Whoever takes a line away does it here too, on purpose, and in the guide with the last."""
    assert [line.id for line in intake_list] == [
        "parts", "told", "programs", "trial", "roles", "mac", "disk", "backup", "versions", "review",
        "owner",
    ]  # fmt: skip
    guide = (Path(__file__).parents[3] / "docs/plugins.md").read_text(encoding="utf-8")
    assert ("As it is now, Intake cannot be switched on" in guide) == bool(intake_list)
    mount(app)
    _switch(app, "plugins", False, 1, ADMIN, plugin="intake")
    before = _switches(app)
    monkeypatch.setattr(intake_open, "OPEN", intake_list)
    for road in ("plugins", "features"):
        with pytest.raises(ApiError) as refused:
            _switch(app, road, True, 2, ADMIN, plugin="intake")
        detail = refused.value.detail or {}
        assert (refused.value.status, detail["reason"]) == (409, "intake_not_ready")
        assert detail["missing"] == [{"id": x.id, "sentence": x.sentence} for x in intake_list]
    assert plugins.state_of(app.db, PROJECT, "intake") == (False, 2)
    assert _switches(app) == before


@pytest.mark.parametrize(
    ("lines", "said"),
    [
        ((ONE,), "This is not done."),
        ((ONE, TWO), "This is not done. 1 more thing is not ready."),
        ((ONE, TWO, TWO), "This is not done. 2 more things are not ready."),
    ],
)
def test_one_line_is_enough_and_switching_off_never_asks_the_list(
    app: AppState,
    monkeypatch: pytest.MonkeyPatch,
    lines: tuple[intake_open.Line, ...],
    said: str,
) -> None:
    mount(app)
    monkeypatch.setattr(intake_open, "OPEN", lines)
    _switch(app, "plugins", False, 1, ADMIN, plugin="intake")
    with pytest.raises(ApiError) as refused:
        _switch(app, "plugins", True, 2, ADMIN, plugin="intake")
    assert refused.value.message == f"Intake cannot be switched on yet. {said}"
    monkeypatch.setattr(intake_open, "OPEN", ())
    _switch(app, "plugins", True, 2, ADMIN, plugin="intake")
    assert plugins.state_of(app.db, PROJECT, "intake") == (True, 3)


def test_only_the_switch_asks_the_list_and_a_project_where_intake_is_on_keeps_it(
    app: AppState, intake_list: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An admin approves and the owner agrees while lines stand; a line that comes later stops nobody."""
    monkeypatch.setattr(intake_open, "OPEN", intake_list)
    _, request = bind(app, lambda _: True)
    plugin_receipts.record(app, ADMIN, request, decision="approve", expected_revision=0)
    plugin_receipts.record(app, ADMIN, request, decision="opt_in", expected_revision=1)
    with pytest.raises(ApiError):
        _switch(app, "plugins", True, 0, ADMIN, plugin="intake")
    monkeypatch.setattr(intake_open, "OPEN", ())
    _switch(app, "plugins", True, 0, ADMIN, plugin="intake")
    monkeypatch.setattr(intake_open, "OPEN", intake_list)
    assert plugins.state_of(app.db, PROJECT, "intake") == (True, 1)
    _switch(app, "plugins", True, 1, ADMIN, plugin="intake")
    assert plugins.state_of(app.db, PROJECT, "intake") == (True, 2)
