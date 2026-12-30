"""CL-854: the check of a plugin that can refuse a write is closed. A plugin from outside decides
nothing inside the server, and no setting, approval or yes of the owner changes that."""

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import AppState
from crewhub_loops.domain import plugin_receipts, plugin_vetoes
from test_plugin_permissions import OWNER
from test_plugin_permissions import app as app
from test_plugin_vetoes import make, put_in, saved


def test_no_position_approval_or_yes_of_the_owner_opens_it(app: AppState) -> None:
    """The approval is refused. Both yeses put into the database by hand open nothing either."""
    assert plugin_vetoes.OPEN_FOR == frozenset()
    with pytest.raises(ApiError, match="cannot register a veto"):
        put_in(app, lambda _: False)
    item = app.services["plugins"].get("demo")
    scope = plugin_receipts._snapshot(item.current_review())
    with app.db.write() as conn:
        for revision, decision in enumerate(("approve", "opt_in"), 1):
            conn.execute(
                "INSERT INTO plugin_permission_receipts (project_id,receipt_id,plugin_id,channel,"
                "revision,decision,actor_id,saved_at,scope)"
                " VALUES ('pr_1',?,'demo','stable',?,?,?,'t',?)",
                (f"demo:stable:{revision}", revision, decision, OWNER.id, scope),
            )
    kept = plugin_receipts.read(app.db, "pr_1", "demo", "stable")
    assert kept.approval is not None and kept.consent is not None
    for number, position in enumerate(("false", '"log"', "true"), 1):
        with app.db.write() as conn:
            conn.execute(
                "UPDATE global_features SET value = ? WHERE key = 'roles_enforced'", (position,)
            )
        make(app)
        assert saved(app) == number
    assert (item.watch, item.may_veto) == (None, False)
