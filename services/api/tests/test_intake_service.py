"""Private service behavior with an in-memory authority, no routes or real users."""

from dataclasses import replace

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.deps import Principal
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import (
    held_roles,
    projects,
    role_contents_changes,
    tickets,
    write_journal,
)
from crewhub_loops.domain import intake_store as store
from crewhub_loops.domain.intake_history import InvalidDecisionError, Scope
from crewhub_loops.domain.intake_service import Intake
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.plugins import bundled, intake_guard
from test_role_contents_changes import save

PROJECT = "pr_1"
ADMIN = Principal("ada", "user", "Ada", "session", role="admin")
REQUESTER = replace(ADMIN, id="kim", role="member", restricted=True)
OTHER = replace(REQUESTER, id="sam")
TRIAGER = replace(ADMIN, id="jo", role="member")
BOTH = replace(TRIAGER, id="eli")
SECOND = replace(TRIAGER, id="morgan")


class Host:
    def __init__(self):
        self.notices = []
        self.ready = True
        self.fail_notice = False
        self.destinations = ("backlog", "planned")
        self.lead = True

    def permits(self, tx, actor, project, action, *, destination=None):
        if not self.ready or project != PROJECT:
            return False
        return destination in self.destinations if action == "intake.admit" else destination is None

    def lead_takes_part(self, tx, project):
        return self.lead

    def owner(self, tx):
        return "ada"

    def notify(self, tx, owner, project, revision):
        if self.fail_notice:
            raise RuntimeError("Unavailable queue")
        self.notices.append((owner, project, revision))


def prepare_intake(project_db: Database, *, switched: bool = True) -> None:
    assert intake_guard.startup(project_db, bundled.program_plugins_dir()) == "off"
    with project_db.write() as conn:
        conn.execute("INSERT INTO project_access_seed VALUES (1,'seed','ada','t')")
        conn.execute("INSERT INTO global_features VALUES ('roles_enforced','true',1,'t','ada')")
        conn.execute(
            "INSERT INTO project_access_revisions"
            " (project_id,revision,operation_id,plan_kind,saved_by,saved_at)"
            " VALUES ('pr_1',1,'seed','seed','ada','t')"
        )
        if switched:
            conn.execute("INSERT INTO project_plugins VALUES ('pr_1','intake',1,1,'t','ada')")
            conn.execute(
                "INSERT INTO audit_entries (ts,actor_id,action,target_id,evidence,outcome) VALUES"
                """ ('t','ada','plugins.enable','pr_1','{"plugin":"intake","revision":1}','enabled')"""
            )
        for i, (actor, roles) in enumerate(
            (
                (REQUESTER, ("intake",)),
                (OTHER, ("intake",)),
                (TRIAGER, ("triager",)),
                (BOTH, ("triager", "sensitive_reviewer")),
                (SECOND, ("sensitive_reviewer",)),
            ),
            1,
        ):
            conn.execute(
                "INSERT INTO principals (id,kind,display_name,created_at) VALUES (?, 'user', ?, 't')",
                (actor.id, actor.id.title()),
            )
            conn.execute(
                "INSERT INTO users (principal_id,role,updated_at) VALUES (?, 'member','t')",
                (actor.id,),
            )
            if actor.restricted:
                conn.execute(
                    "INSERT INTO restriction_events VALUES (?,?,'set','mark','ada','t')",
                    (i, actor.id),
                )
            for role in roles:
                conn.execute(
                    "INSERT INTO project_roles VALUES ('pr_1',?,?,'admin',1,NULL)", (actor.id, role)
                )


@pytest.fixture
def world(project_db):
    prepare_intake(project_db)
    with write_tx(project_db) as tx:
        yield tx, Host()


def use(world, actor=TRIAGER):
    return Intake(world[0], actor, PROJECT, world[1])


def submit(world):
    request = use(world, REQUESTER)
    assert request.submit("r1", "Spelling", "Fix a heading") == 1
    return Scope(PROJECT, "r1", 1, 0, 0)


def assess(world, scope, *classes):
    revision = store.append(
        world[0],
        PROJECT,
        "r1",
        scope.revision,
        "assess",
        "leader",
        {
            "classes": list(classes),
            "request_revision": scope.revision,
            "policy_revision": scope.policy_revision,
            "prompt_revision": scope.prompt_revision,
            "evidence": "private evidence",
        },
    )
    return replace(scope, revision=revision)


def test_a_request_goes_through_after_a_save_whose_rows_could_not_be_named(project_db, monkeypatch):
    prepare_intake(project_db)
    with project_db.write() as conn:
        conn.execute(
            "INSERT INTO sessions (token_hash,user_id,created_at,last_seen_at,expires_at)"
            " VALUES ('ada','ada','t','t','2999-01-01T00:00:00Z')"
        )
    write_journal.sandbox(project_db)  # rows that are not covered, on purpose
    monkeypatch.setattr(role_contents_changes, "row_key", None)
    save(project_db, {"reviewer": ["ticket.close"]}, {})
    assert write_journal.status()["state"] == "on"  # Intake writes nothing without it
    write_journal.reset_process_state()
    with write_tx(project_db) as tx:
        submit((tx, Host()))


@pytest.mark.parametrize("destination", ["in_progress", "done"])
def test_an_accepted_request_goes_to_no_other_column(world, destination):
    """Also when the host would let it through."""
    tx, host = world
    host.destinations = (destination,)
    scope = assess(world, submit(world), "copy")
    with pytest.raises(InvalidDecisionError, match="Backlog or Planned"):
        use(world).accept(scope, destination)
    assert not tx.query("SELECT id FROM tickets")


@pytest.mark.parametrize("destination", ["backlog", "planned"])
def test_accept_once_preserves_the_public_key_and_the_normal_writer(world, destination):
    tx, _ = world
    current = submit(world)
    with pytest.raises(ApiError, match="reserved"):
        projects.apply_project_update(
            tx,
            "alpha",
            projects.get_project(tx, "alpha"),
            {"key": "ZZ"},
            actor_id="ada",
            revision=None,
            evidence={},
            door=False,
        )
    assert not tx.query("SELECT id FROM tickets")
    with pytest.raises(ApiError, match="admission"):
        tickets.create_ticket_in_tx(
            tx,
            actor_id="jo",
            project="alpha",
            title="Spelling",
            intake_request="r1",
            creation_road="intake.admit",
        )
    assert (
        tickets.create_ticket_in_tx(tx, actor_id="ada", project="alpha", title="Other")["key"]
        == "AL-2"
    )
    scope = assess(world, current, "copy", "ui")
    assert use(world).accept(scope, destination) == "AL-1"
    with pytest.raises(store.ConflictError):
        use(world).accept(scope, destination)
    with pytest.raises(store.ConflictError):
        use(world).decline(replace(scope, revision=3), "Late")
    assert tx.query_one("SELECT next_number FROM projects")[0] == 3
    assert tx.query_one("SELECT count(*) FROM tickets")[0] == 2
    assert tx.query_one("SELECT count(*) FROM events WHERE type='ticket.created'")[0] == 2
    assert use(world).inbox() == ()
    ticket = use(world, REQUESTER).requester("r1").ticket
    assert (ticket.key, ticket.status, ticket.body) == ("AL-1", destination, "Fix a heading")


def test_only_own_public_facts_and_no_triage_notes_reach_the_requester(world):
    scope = submit(world)
    worker = use(world)
    assert worker.ask(scope, "Internal detail", internal=True) == 2
    assert worker.ask(replace(scope, revision=2), "Which page?") == 3
    requester = use(world, REQUESTER)
    assert requester.reply(replace(scope, revision=3), "Settings") == 4
    (request,) = requester.own()
    assert [m.body for m in request.messages] == ["Which page?", "Settings"]
    assert "Internal detail" not in repr(request)
    (queue,) = worker.inbox()
    assert [m.body for m in queue.notes] == ["Internal detail"]
    assert not use(world, OTHER).own()
    with pytest.raises(ApiError, match="not found"):
        use(world, OTHER).requester("r1")
    with pytest.raises(ApiError, match="not found"):
        use(world, OTHER).reply(queue.scope, "Wrong author")
    latest = assess(world, queue.scope, "database")
    with pytest.raises(InvalidDecisionError):
        use(world, BOTH).accept(latest, "planned")
    worker.decline(latest, "Outside the project")
    view = requester.requester("r1")
    assert view.reason == "Outside the project" and "private evidence" not in repr(view)
    assert not world[0].query("SELECT 1 FROM tickets")
    with pytest.raises(store.ConflictError):
        requester.reply(replace(latest, revision=6), "Late")


def test_current_assessment_binds_every_class_and_requires_a_dual_role(world):
    current = assess(world, submit(world), "ui", "billing")
    with pytest.raises(ApiError):
        use(world).accept(current, "planned")
    with pytest.raises(ApiError):
        use(world, SECOND).accept(current, "planned")
    assert use(world).triage("r1").needs_sensitive == ("billing",)
    assert use(world, BOTH).triage("r1").needs_sensitive == ()  # they accept it themselves
    assert use(world, BOTH).accept(current, "planned") == "AL-1"


def test_restricted_removal_needs_another_reviewer_and_the_first_grant_stays_live(world):
    scope = assess(world, submit(world), "database")
    triager = use(world, BOTH)
    triager.correct(scope, frozenset({"ui"}), "Only labels change")
    pending = triager.triage("r1")
    assert pending.pending == {"ui"} and pending.classes == {"database"}
    assert pending.refused == ("database",)
    proposal = use(world, SECOND).review_correction("r1")
    assert proposal.scope == pending.scope and proposal.author == BOTH.id.title()
    assert (proposal.key, proposal.title) == ("AL-1", "Spelling")
    assert proposal.reason == "Only labels change"
    assert proposal.before == {"database"} and proposal.after == {"ui"}
    with pytest.raises(ApiError):
        use(world, SECOND).inbox()
    with pytest.raises(ApiError):
        use(world, REQUESTER).review_correction("r1")
    assert proposal.reason not in repr(use(world, REQUESTER).requester("r1"))
    with pytest.raises(ApiError, match="not_found"):
        triager.confirm_correction(pending.scope)
    with pytest.raises(InvalidDecisionError):
        triager.accept(pending.scope, "backlog")
    world[0].execute(
        "INSERT INTO project_access_revisions"
        " (project_id,revision,operation_id,plan_kind,saved_by,saved_at)"
        " VALUES ('pr_1',2,'role','save','ada','t')"
    )
    world[0].execute(
        "UPDATE project_roles SET to_rev=2 WHERE principal_id='eli' AND role='triager'"
    )
    with pytest.raises(ApiError, match="not_found"):
        use(world, SECOND).confirm_correction(pending.scope)
    assert len(store.history(world[0], PROJECT, "r1")) == 3


def test_second_reviewer_uses_saved_classes_and_a_new_reply_invalidates_the_result(world):
    worker = use(world)
    scope = assess(world, submit(world), "database", "copy")
    assert worker.correct(scope, frozenset({"copy"}), "Content only") == 3
    assert use(world, SECOND).confirm_correction(replace(scope, revision=3)) == 4
    ready = worker.triage("r1")
    assert ready.classes == {"copy"} and ready.pending is None
    use(world, REQUESTER).reply(ready.scope, "New requirement")
    with pytest.raises(store.ConflictError):
        worker.accept(ready.scope, "planned")
    with pytest.raises(InvalidDecisionError):
        worker.accept(replace(ready.scope, revision=5), "planned")


def test_versioned_policy_notifies_the_owner_and_supersedes_old_assessments(world):
    tx, host = world
    scope = assess(world, submit(world), "ui")
    admin = use(world, ADMIN)
    with pytest.raises(ApiError):
        use(world, BOTH).publish_policy({"ui": "allow"}, 0)
    host.fail_notice = True
    with pytest.raises(RuntimeError, match="queue"):
        admin.publish_policy({"ui": "refuse"}, 0)
    assert not admin.policy_history()
    host.fail_notice = False
    assert admin.publish_policy({"ui": "refuse"}, 0) == 1
    assert host.notices == [("ada", PROJECT, 1)]
    with pytest.raises(store.ConflictError):
        admin.publish_policy({"ui": "allow"}, 0)
    with pytest.raises(store.ConflictError):
        use(world).accept(scope, "backlog")
    with pytest.raises(InvalidDecisionError):
        use(world).accept(replace(scope, policy_revision=1), "backlog")
    latest = assess(world, replace(scope, policy_revision=1), "ui")
    with pytest.raises(InvalidDecisionError, match="refuse"):
        use(world, BOTH).accept(latest, "backlog")
    assert admin.publish_policy({"ui": "allow"}, 1) == 2
    assert [p.rules["ui"] for p in admin.policy_history()] == ["refuse", "allow"]
    now = assess(world, replace(latest, policy_revision=2), "ui")
    store.append(tx, PROJECT, "@prompt", 0, "publish_prompt", "ada", {"text": "New"})
    with pytest.raises(InvalidDecisionError):
        use(world).accept(replace(now, prompt_revision=1), "backlog")


def test_live_visibility_and_moderation_never_duplicate_followups_into_comments(world):
    tx, _ = world
    worker = use(world)
    worker.accept(assess(world, submit(world), "ui"), "backlog")
    requester = use(world, REQUESTER)
    tx.execute(
        "INSERT INTO comments (id,ticket_id,author_id,kind,body_json,body_text,created_at)"
        " SELECT 'first',id,'jo','normal','{}','Discussed','t' FROM tickets"
    )
    tx.execute(
        "INSERT INTO comments (id,ticket_id,author_id,kind,body_json,body_text,created_at,deleted_at)"
        " SELECT 'second',id,'jo','normal','{}','Removed','t','t' FROM tickets"
    )
    for comment, parent in (("asked", None), ("remark", "asked")):  # a grill question, replied to
        tx.execute(
            "INSERT INTO comments (id,ticket_id,author_id,kind,body_json,body_text,created_at,parent_id)"
            " SELECT ?,id,'jo','normal','{}','Only for the team','t',? FROM tickets",
            (comment, parent),
        )
    tx.execute(
        "INSERT INTO ticket_grill (question_comment_id,ticket_id,asker_id,question,position)"
        " SELECT 'asked',id,'jo','Only for the team',1 FROM tickets"
    )
    discussion = requester.requester("r1").ticket.discussion
    assert [(item.author, item.body) for item in discussion] == [("Jo", "Discussed")]
    scope = worker.triage("r1").scope
    requester.reply(scope, "Another detail")
    assert not requester.requester("r1").ticket.followups
    (waiting,) = worker.inbox()
    assert waiting.waiting_moderation == (4,)
    worker.moderate(waiting.scope, 4)
    assert [m.body for m in requester.requester("r1").ticket.followups] == ["Another detail"]
    assert tx.query_one("SELECT count(*) FROM comments")[0] == 4  # the four above
    with pytest.raises(InvalidDecisionError):
        worker.moderate(worker.triage("r1").scope, 4)
    with pytest.raises(ApiError):
        worker.set_visibility("outcome", 0)
    assert use(world, ADMIN).set_visibility("outcome", 0) == 1
    limited = requester.requester("r1")
    assert limited.ticket is None and limited.view.outcome.status == "accepted"
    assert "Discussed" not in repr(limited)


def test_current_session_switch_freeze_and_host_permission_are_all_required(world):
    tx, host = world
    with pytest.raises(store.UnavailableError):
        Intake(tx, REQUESTER, PROJECT).submit("r1", "Test", "Details")
    for actor in (
        replace(REQUESTER, via="key"),
        replace(REQUESTER, role="admin"),
        replace(REQUESTER, restricted=False),
        replace(REQUESTER, bound_user="ada"),
        Principal("leader", "agent", "Leader", "key"),
        TRIAGER,
    ):
        with pytest.raises(ApiError):
            use(world, actor).submit("r1", "Test", "Details")
    host.ready = False
    with pytest.raises(ApiError):
        submit(world)
    host.ready = True
    tx.execute("INSERT OR REPLACE INTO meta VALUES ('identity_freeze',?,'t')", ('{"ids":["kim"]}',))
    with pytest.raises(ApiError, match="migrated"):
        submit(world)
    tx.execute("DELETE FROM meta WHERE key='identity_freeze'")
    tx.execute("UPDATE project_plugins SET enabled=0 WHERE project_id='pr_1'")
    with pytest.raises(store.UnavailableError):
        submit(world)
    assert not tx.query("SELECT 1 FROM p_intake_requests")


def test_a_failed_ticket_insert_rolls_back_the_admission_and_preserves_the_number(
    world, monkeypatch
):
    tx, _ = world
    scope = assess(world, submit(world), "copy")
    real_create = tickets.create_ticket_in_tx

    def fail(*args, **kwargs):
        real_create(*args, **kwargs)
        raise ValueError("Rejected after creation")

    with monkeypatch.context() as patch:
        patch.setattr(tickets, "create_ticket_in_tx", fail)
        with pytest.raises(ValueError, match="after creation"):
            use(world).accept(scope, "backlog")
    assert use(world).triage("r1").scope == scope
    assert not tx.query("SELECT 1 FROM tickets")
    assert not tx.query("SELECT 1 FROM events WHERE type='ticket.created'")
    assert use(world).accept(scope, "planned") == "AL-1"
    assert len(store.history(tx, PROJECT, "r1")) == 3


def test_a_rule_of_the_project_stops_accepting_into_planned_and_leaves_the_request_open(world):
    tx, _ = world
    tx.execute(
        "INSERT INTO project_status_rules (project_id,change,action,from_rev)"
        " VALUES ('pr_1','move:backlog>planned:open','none',1)"
    )
    scope = assess(world, submit(world), "copy")

    def everything():
        names = [r[0] for r in tx.query("SELECT name FROM sqlite_schema WHERE type='table'")]
        return {n: [tuple(r) for r in tx.query(f'SELECT * FROM "{n}"')] for n in names}

    before = everything()
    with pytest.raises(ApiError, match="nobody can accept a request into Planned") as error:
        use(world).accept(scope, "planned")
    assert "accept it into Backlog" in error.value.message
    # the same change as making a ticket directly in Planned
    assert (error.value.detail or {})["change"] == "move:backlog>planned:open"
    assert everything() == before  # no ticket, no word to the requester, the request is open
    assert use(world).accept(scope, "backlog") == "AL-1"


@pytest.mark.parametrize("extra", [(), ("reviewer",)])
def test_accepting_into_planned_is_compared_as_the_server_decides_it(world, extra):
    """A triager needs the right to accept, and beside it what the project asks for that move."""
    tx, _ = world
    rules = (("move:backlog>planned:open", "ticket.close"),)
    scope = assess(world, submit(world), "copy")
    for role in extra:
        tx.execute(
            "INSERT INTO project_roles VALUES ('pr_1',?,?,'admin',1,NULL)",
            (use(world).actor.id, role),
        )
    admin = replace(ADMIN, via="session")
    facts = role_contents_changes._facts(tx, "alpha", admin)
    wanted = role_contents_changes.Wanted({}, dict(rules), facts.contents_revision)
    shown = role_contents_changes._show(facts, wanted, admin, None)
    lost = {a["id"]: a["loses"] for a in shown["accounts"]}.get(use(world).actor.id, [])
    assert ("intake:admit_planned" in lost) is not bool(extra)
    tx.execute(
        "INSERT INTO project_status_rules (project_id,change,action,from_rev)"
        " VALUES ('pr_1',?,?,1)", rules[0],
    )  # fmt: skip
    if extra:
        assert use(world).accept(scope, "planned") == "AL-1"
    else:
        with pytest.raises(ApiError, match="needs the right to close tickets"):
            use(world).accept(scope, "planned")


def test_a_triager_who_does_not_plan_accepts_into_planned_while_there_is_no_rule(world):
    """With one that does not name them they do not: the test above."""
    scope = assess(world, submit(world), "copy")
    _, roles = held_roles.kinds_and_roles(world[0], use(world).actor.id, PROJECT)
    assert roles and not any("ticket.move_plan" in role.actions for role in roles)
    assert use(world).accept(scope, "planned") == "AL-1"


def test_disabled_previous_reviewer_invalidates_the_decision_but_not_the_inbox(world):
    current = assess(world, submit(world), "database")
    use(world, BOTH).correct(current, frozenset({"ui"}), "Only labels change")
    world[0].execute("UPDATE users SET disabled=1 WHERE principal_id='eli'")
    (item,) = use(world).inbox()
    assert item.pending is None and not item.classes
    with pytest.raises(ApiError, match="not_found"):
        use(world, SECOND).confirm_correction(item.scope)
    with pytest.raises(InvalidDecisionError, match="previous reviewer"):
        use(world).accept(item.scope, "planned")
    requester = use(world, REQUESTER)
    public = requester.requester("r1")
    with pytest.raises(store.ConflictError):
        requester.reply_to(public.request_id, 1, "Stale")
    assert requester.reply_to(public.request_id, public.view.revision, "Labels only") == 4
    # A fresh answer that no longer names it does not drop what was found before
    next_scope = assess(world, use(world).triage("r1").scope, "ui")
    assert use(world).triage("r1").classes == {"ui", "database"}
    with pytest.raises(InvalidDecisionError, match="refuse"):
        use(world).accept(next_scope, "backlog")
    use(world).correct(next_scope, frozenset({"ui"}), "Only labels change")
    use(world, SECOND).confirm_correction(use(world).triage("r1").scope)
    assert use(world).accept(use(world).triage("r1").scope, "backlog") == "AL-1"


def test_a_triager_classifies_a_new_request_alone_and_without_waiting(world):
    worker = use(world)
    worker.clarify(submit(world), frozenset({"copy"}), "A spelling error")
    item = worker.triage("r1")
    assert item.lead_state == "review" and item.classes == {"copy"} and item.pending is None
    assert worker.accept(item.scope, "planned") == "AL-1"


def test_naming_classes_again_after_a_reply_never_drops_a_refused_one_alone(world):
    worker, requester = use(world), use(world, REQUESTER)
    worker.clarify(submit(world), frozenset({"database"}), "A new column")
    requester.reply(worker.triage("r1").scope, "Only the label")
    worker.clarify(worker.triage("r1").scope, frozenset({"copy"}), "Only the label")
    item = worker.triage("r1")
    assert item.pending == {"copy"} and item.classes == {"database"}
    with pytest.raises(InvalidDecisionError):
        worker.accept(item.scope, "planned")
    use(world, SECOND).confirm_correction(item.scope)
    assert worker.accept(worker.triage("r1").scope, "planned") == "AL-1"


def test_a_request_can_be_declined_before_anybody_classified_it(world):
    scope = submit(world)
    use(world).decline(scope, "Not for this project")
    assert use(world, REQUESTER).requester("r1").reason == "Not for this project"
    assert not use(world).inbox()


def test_a_confirmation_drops_only_what_the_second_person_saw_go(world):
    worker = use(world)
    scope = assess(world, submit(world), "ui", "database")
    worker.correct(scope, frozenset({"database"}), "Not in the interface")  # allowed now: alone
    worker.correct(worker.triage("r1").scope, frozenset({"copy"}), "Only text")
    second = use(world, SECOND)
    assert second.review_correction("r1").before == {"database"}
    second.confirm_correction(use(world).triage("r1").scope)
    use(world, ADMIN).publish_policy({"copy": "allow", "ui": "refuse"}, 0)
    worker.clarify(worker.triage("r1").scope, frozenset({"copy"}), "Only text")
    item = worker.triage("r1")
    assert item.pending == {"copy"} and item.classes == {"ui"}
    with pytest.raises(InvalidDecisionError):
        worker.accept(item.scope, "planned")
