"""CL-856: what a new version of crewhub does to the approval and the switch of Intake.

A start with another version binds another declaration to the same database. Nothing is written for
it: only a person decides."""

from typing import Any

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import AppState
from crewhub_loops.contracts.plugins import PluginManifest
from crewhub_loops.domain import plugin_receipts
from crewhub_loops.domain.intake_service import Intake
from crewhub_loops.domain.intake_store import UnavailableError
from crewhub_loops.domain.tx import mark_storage, write_tx
from crewhub_loops.plugins import intake_package
from test_intake_service import ADMIN, PROJECT, REQUESTER, TRIAGER
from test_plugin_intake_host import app as app
from test_plugin_intake_host import bind, mount


def _newer(**changes: Any) -> PluginManifest:
    return PluginManifest.model_validate(
        intake_package.MANIFEST.model_dump(by_alias=True) | changes
    )


@pytest.mark.parametrize("update", ["restart", "version", "hooks", "fewer rights"])
def test_an_ordinary_new_version_keeps_the_approval_and_the_switch_as_they_were(
    app: AppState, update: str
) -> None:
    """Nothing is written for it, so nothing can take it for a new decision of a person."""
    ours = intake_package.MANIFEST
    old, _ = mount(app, intake_package.validate, ours=ours)
    with write_tx(app.db, app.bus) as tx:
        Intake(tx, REQUESTER, PROJECT, old).submit("r1", "Title", "Text")
    before = _decided(app)
    assert ours.access is not None
    rules = [r.model_dump(by_alias=True) for r in ours.access.permissions]
    newer = {
        "restart": ours,
        "version": _newer(version="0.2.0"),
        "hooks": _newer(version="0.2.0", requires={"hooks": ">=2.6.1 <3.0.0"}),
        "fewer rights": _newer(version="0.2.0", access={"permissions": rules[:-1]}),
    }[update]
    host, _ = bind(app, intake_package.validate, ours=newer)
    assert _decided(app) == before
    with write_tx(app.db) as tx:
        assert Intake(tx, REQUESTER, PROJECT, host).requester("r1").body == "Text"


def test_a_new_version_that_asks_for_more_is_closed_until_a_person_approves_it(
    app: AppState,
) -> None:
    ours = intake_package.MANIFEST
    old, _ = mount(app, intake_package.validate, ours=_less(ours))
    with write_tx(app.db, app.bus) as tx:
        Intake(tx, REQUESTER, PROJECT, old).submit("r1", "Title", "Text")
    before = _decided(app)
    host, request = bind(app, intake_package.validate, ours=ours)

    def reads() -> str:
        with write_tx(app.db) as tx:
            return Intake(tx, REQUESTER, PROJECT, host).requester("r1").body

    with pytest.raises(ApiError, match="needs admin approval"):
        reads()
    assert _decided(app) == before
    plugin_receipts.record(app, ADMIN, request, decision="approve", expected_revision=2)
    with pytest.raises(ApiError, match="needs owner opt-in"):
        reads()
    plugin_receipts.record(app, ADMIN, request, decision="opt_in", expected_revision=3)
    assert reads() == "Text"
    assert _decided(app) != before


@pytest.mark.parametrize("why", ["a wider version", "its storage"])
def test_closed_by_the_program_itself_it_comes_back_with_the_old_choice(
    app: AppState, why: str
) -> None:
    """A known limit, said in the guides: nobody closed it, so there is no line that tells."""
    ours = intake_package.MANIFEST
    host, _ = mount(app, intake_package.validate, ours=_less(ours))
    with write_tx(app.db, app.bus) as tx:
        Intake(tx, REQUESTER, PROJECT, host).submit("r1", "Title", "Text")
        jo = Intake(tx, TRIAGER, PROJECT, host)
        jo.clarify(jo.triage("r1").scope, frozenset({"copy"}), "Small")
        jo.accept(jo.triage("r1").scope, "backlog")

    def shown(now: Any) -> bool:
        with write_tx(app.db) as tx:
            return Intake(tx, REQUESTER, PROJECT, now).requester("r1").ticket is not None

    assert shown(host)
    if why == "its storage":
        mark_storage(app.db, "intake", verified=False)
        with pytest.raises((ApiError, UnavailableError)):
            shown(host)
        mark_storage(app.db, "intake", verified=True)
        assert shown(host)
        return
    wider, _ = bind(app, intake_package.validate, ours=ours)
    with pytest.raises(ApiError, match="needs admin approval"):
        shown(wider)
    back, _ = bind(app, intake_package.validate, ours=_less(ours))
    assert shown(back)


def _less(manifest: PluginManifest) -> PluginManifest:
    assert manifest.access is not None
    rules = [r.model_dump(by_alias=True) for r in manifest.access.permissions]
    return _newer(access={"permissions": rules[:-1]})


def _decided(app: AppState) -> list[Any]:
    """What people decided about Intake here: approvals, the switch, its history and removals."""
    return [
        app.db.query(sql)
        for sql in (
            "SELECT * FROM plugin_permission_receipts ORDER BY revision",
            "SELECT * FROM project_plugins",
            "SELECT * FROM bundled_removals",
            "SELECT id, action, evidence FROM audit_entries WHERE action LIKE 'plugins.%' ORDER BY id",
            "SELECT id, archived_at FROM projects",
        )
    ]
