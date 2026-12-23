"""Private publication revisions stay scoped to the current signed-in owner."""

from collections.abc import Callable
from dataclasses import replace

import pytest
from fastapi import Response
from fastapi.routing import APIRoute

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.intake import human_routes
from crewhub_loops.api.state import AppState
from crewhub_loops.contracts.intake_api import IntakeOwnerNoticesOut
from crewhub_loops.domain import intake_store
from crewhub_loops.domain.intake_lead import Prompts
from crewhub_loops.domain.plugin_intake_host import NOTICE_PAGE_SIZE, IntakeHost
from crewhub_loops.domain.tx import write_tx
from test_intake_service import ADMIN, PROJECT, REQUESTER, TRIAGER
from test_plugin_intake_host import app as app
from test_plugin_intake_host import mount


def notices(host: IntakeHost | None) -> Callable[..., IntakeOwnerNoticesOut]:
    return next(
        r.endpoint
        for r in human_routes(host).routes
        if isinstance(r, APIRoute) and r.name == "owner_notices"
    )


def test_notices_page_back_from_the_newest_without_exposing_other_recipients(app: AppState) -> None:
    host, _ = mount(app)
    call = notices(host)
    with write_tx(app.db) as tx:
        # Revision 2 was directed to a different owner. Neither its contents
        # nor its existence should be projected as a notice for this person.
        for n in range(NOTICE_PAGE_SIZE + 2):
            intake_store.append(
                tx,
                PROJECT,
                "@policy",
                n,
                "publish_policy",
                ADMIN.id,
                {"rules": {"ui": "allow"}, "owner_id": TRIAGER.id if n == 1 else ADMIN.id},
            )
        Prompts(tx, ADMIN, PROJECT, host).publish("Private directions", 0)
    response = Response()
    page = call(app, ADMIN, PROJECT, response, "policy")
    assert response.headers["Cache-Control"] == "private, no-store"
    assert page.dump() == {
        "setting": "policy",
        "revisions": list(range(NOTICE_PAGE_SIZE + 2, 2, -1)),
        "before": 3,
    }
    older = call(app, ADMIN, PROJECT, Response(), "policy", page.before)
    assert older.dump() == {"setting": "policy", "revisions": [1], "before": None}
    assert call(app, ADMIN, PROJECT, Response(), "prompt").dump() == {
        "setting": "prompt",
        "revisions": [1],
        "before": None,
    }


def test_only_the_current_owner_in_this_app_and_project_can_read(app: AppState) -> None:
    host, _ = mount(app)
    call = notices(host)
    with app.db.write() as conn:
        conn.execute("UPDATE users SET role='admin' WHERE principal_id=?", (TRIAGER.id,))
    for actor in (
        replace(TRIAGER, role="admin"),
        replace(ADMIN, via="key"),
        replace(ADMIN, bound_user=ADMIN.id),
        REQUESTER,
    ):
        with pytest.raises(ApiError, match="owner_only"):
            call(app, actor, PROJECT, Response(), "policy")
    with pytest.raises(ApiError, match="unavailable"):
        notices(None)(app, ADMIN, PROJECT, Response(), "policy")
    with pytest.raises(ApiError, match="unavailable"):
        call(replace(app), ADMIN, PROJECT, Response(), "policy")
    with pytest.raises(ApiError, match="unavailable"):
        call(app, ADMIN, "pr_2", Response(), "policy")
    with app.db.write() as conn:
        conn.execute("UPDATE users SET disabled=1 WHERE principal_id=?", (ADMIN.id,))
    with pytest.raises(ApiError, match="forbidden"):
        call(app, ADMIN, PROJECT, Response(), "policy")
