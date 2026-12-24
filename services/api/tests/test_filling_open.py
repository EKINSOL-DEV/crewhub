"""CL-853: the roles are not filled in while a line of the list in the code is left."""

from pathlib import Path
from typing import Any

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import AppState
from crewhub_loops.domain import filling_open
from first_filling import Copy, seed
from test_filling_obstacles import OWNER, _look
from test_filling_obstacles import app as app


def test_the_list_as_it_stands_in_the_code_keeps_the_roles_unfilled(
    app: AppState, filling_list: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Whoever takes a line away does it here too, on purpose, and in the guide with the last."""
    assert [line.id for line in filling_list] == ["no_member", "tried", "owner"]
    guide = (Path(__file__).parents[3] / "docs/permissions.md").read_text(encoding="utf-8")
    assert ("**As it is now, crewhub refuses it.**" in guide) == bool(filling_list)
    monkeypatch.setattr(filling_open, "OPEN", filling_list)
    shown = _look(app)
    said = [line.sentence for line in filling_list]
    assert [(o.kind, o.sentences) for o in shown.filling_obstacles] == [("not_ready", said)]
    kept = Copy()
    with pytest.raises(ApiError) as refused:
        seed(app, OWNER, expected_version=shown.version, copy=kept)
    assert refused.value.detail == {"reason": "filling_not_ready", "missing": said}
    assert not kept.kept and not app.db.query("SELECT 1 FROM project_access_seed")


def test_the_comparison_names_the_roles_that_every_account_gets(app: AppState) -> None:
    def roles() -> dict[str | None, list[str]]:
        return {item.principal_id: item.roles for item in _look(app).items}

    before = roles()
    seed(app, OWNER, expected_version=_look(app).version)
    stored: dict[str | None, list[str]] = {}
    for row in app.db.query("SELECT principal_id, role FROM project_roles ORDER BY role"):
        stored.setdefault(str(row["principal_id"]), []).append(str(row["role"]))
    assert stored and {who: got for who, got in before.items() if got} == stored
    assert roles() == before
