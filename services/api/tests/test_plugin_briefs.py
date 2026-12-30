"""CL-936: a plugin asks an agent something, and the agent gets only what belongs to that."""

from collections.abc import Iterator
from dataclasses import replace
from datetime import timedelta
from unittest.mock import patch

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.state import AppState
from crewhub_loops.auth.deps import Principal
from crewhub_loops.domain import plugin_receipts
from crewhub_loops.plugins import briefs, loader
from crewhub_loops.plugins.briefs import HOW, MOST_OPEN, Briefs
from crewhub_loops.timeutil import utcnow
from test_plugin_permissions import ADMIN, _install, _switch
from test_plugin_permissions import app as app
from test_plugin_receipts import approve, declared, mount

LEAD = Principal(id="leader", kind="agent", display_name="Lead", via="key", agent_role="lead")


@pytest.fixture
def ours(app: AppState) -> Iterator[Briefs]:
    _install(app)
    approve(app, mount(app, declared(guard=False)))
    yield Briefs(app.db, "demo", "stable", lambda p: loader._switched_on(app, p, "demo"))


def ask(ours: Briefs, task: str = "one", project: str = "pr_1") -> str:
    return ours.offer(
        project, task, instructions="Name the class.", data={"text": f"The words of {task}"}
    )


def test_the_lead_gets_one_task_and_answers_it_once(ours: Briefs) -> None:
    one, two = ask(ours), ask(ours, "two")
    assert ours.waiting(LEAD, "pr_1") == (one, two)
    brief = ours.read(LEAD, one)
    assert (brief.instructions, dict(brief.data), brief.how) == (
        "Name the class.",
        {"text": "The words of one"},
        HOW,
    )
    assert "words of" not in repr(brief)
    assert ours.finish(LEAD, one) == "one"
    with pytest.raises(ApiError, match="not there"):
        ours.finish(LEAD, one)
    assert ours.waiting(LEAD, "pr_1") == (two,)


@pytest.mark.parametrize(
    "other",
    [
        replace(LEAD, id="somebody"),
        replace(LEAD, key_scope="admin"),
        replace(LEAD, via="session"),
        replace(LEAD, bound_user="ada"),
        replace(LEAD, viewer=True),
        replace(LEAD, reader=True),
        replace(LEAD, restricted=True),
        replace(LEAD, builder_reader=True),
        replace(LEAD, kind="user"),
        ADMIN,
    ],
)
def test_nobody_else_learns_that_it_is_there(ours: Briefs, other: Principal) -> None:
    one = ask(ours)
    assert ours.waiting(other, "pr_1") == ()
    for refused in (one, "br_of_nobody"):
        with pytest.raises(ApiError) as said:
            ours.read(other, refused)
        assert (said.value.code, said.value.message) == (
            "not_found",
            "This brief is not there, or no longer for you",
        )
    assert ours.read(LEAD, one)


@pytest.mark.parametrize(
    "change", ["revoked", "off", "off and on", "another lead", "roles off", "late", "new"]
)
def test_a_brief_ends_with_what_it_stood_on(app: AppState, ours: Briefs, change: str) -> None:
    one = ask(ours)
    now = utcnow()
    if change == "revoked":
        request = mount(app, declared(guard=False))
        plugin_receipts.record(app, ADMIN, request, decision="revoke", expected_revision=1)
        approve(app, request, 2)  # a new approval does not bring it back
    elif change.startswith("off"):
        _switch(app, "plugins", False, 1)
        if change == "off and on":
            _switch(app, "plugins", True, 2)
    elif change == "another lead":
        with app.db.write() as conn:
            conn.execute(
                "INSERT INTO principals (id, kind, display_name, created_at)"
                " VALUES ('next', 'agent', 'Next', 't')"
            )
            conn.execute(
                "INSERT INTO agents (principal_id, herdr_session, role) VALUES ('next', 'n', 'lead')"
            )
            conn.execute("UPDATE projects SET lead_id = 'next' WHERE id = 'pr_1'")
    elif change == "roles off":
        with app.db.write() as conn:
            conn.execute("UPDATE global_features SET value='false' WHERE key='roles_enforced'")
    elif change == "late":
        now += timedelta(minutes=31)
    else:
        assert ask(ours) != one
    with patch.object(briefs, "utcnow", lambda: now):
        for agent in (LEAD, replace(LEAD, id="next")):  # nor does the next lead get the old one
            assert one not in ours.waiting(agent, "pr_1")
            with pytest.raises(ApiError, match="not there"):
                ours.finish(agent, one)


def test_a_brief_needs_an_approved_project_a_lead_and_a_limit(app: AppState, ours: Briefs) -> None:
    with pytest.raises(ApiError, match="not approved"):
        ask(ours, project="pr_2")
    with pytest.raises(ApiError, match="too long"):
        ours.offer("pr_1", "one", instructions="Read.", data={"text": "x" * 20_001})
    for n in range(MOST_OPEN):
        ask(ours, str(n))
    with pytest.raises(ApiError, match="Too many"):
        ask(ours, "one more")
    with app.db.write() as conn:
        conn.execute("UPDATE agents SET disabled = 1 WHERE principal_id = 'leader'")
    with pytest.raises(ApiError, match="no lead agent"):
        ask(ours, "0")


def test_the_server_gives_each_plugin_its_own_briefs(app: AppState, ours: Briefs) -> None:
    ctx = loader._sdk2_context(
        app, app.services["plugin_secrets"], None, declared(guard=False), guards={}
    )
    one = ask(ctx.briefs)
    assert ctx.briefs.waiting(LEAD, "pr_1") == (one,)
    assert ours.waiting(LEAD, "pr_1") == ()
    with pytest.raises(ApiError, match="not approved"):
        ask(ctx.briefs, project="pr_2")


def test_an_answer_can_be_taken_and_saved_in_one_change(app: AppState, ours: Briefs) -> None:
    one = ask(ours)
    with app.db.lock, app.db.write() as conn:
        assert ours.finish(LEAD, one) == "one"
        conn.execute("INSERT INTO p_demo_log VALUES ('answer')")
    assert app.db.query("SELECT value FROM p_demo_log")[0]["value"] == "answer"
