"""CL-853: an admin changes what roles contain in a project, and its status rules. In memory."""

import sqlite3
from typing import Any

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.deps import Principal
from crewhub_loops.auth.permission_roles import REVIEWER, ROLES
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import project_access as access
from crewhub_loops.domain import role_changes, role_contents, write_journal
from crewhub_loops.domain import role_contents_changes as changes
from crewhub_loops.domain.held_roles import held_roles
from crewhub_loops.domain.tx import write_tx
from test_role_giving import (
    ADA,
    BOSS,
    db,  # noqa: F401 - the same project and accounts
)
from test_role_giving import _do as give
from test_write_journal import _break as break_journal

PLAN = "move:backlog>planned:open"
SMALL = {"reviewer": ["ticket.close"]}


def page(db: Database, by: Principal = ADA) -> int:  # noqa: F811
    return int(changes.overview(db, "alpha", actor=by)["contentsRevision"])


def show(  # noqa: PLR0913
    db: Database,  # noqa: F811
    roles: Any = None,
    rules: Any = None,
    by: Principal = ADA,
    made_from: int | None = None,
) -> dict[str, Any]:
    made_from = page(db, by) if made_from is None else made_from
    wanted = changes.Wanted(roles or {}, rules, made_from)
    return changes.preview(db, "alpha", wanted, actor=by, owner_user_id="ada")


def save(  # noqa: PLR0913
    db: Database,  # noqa: F811
    roles: Any = None,
    rules: Any = None,
    by: Principal = ADA,
    shown: Any = None,
    yes: bool = True,
    made_from: int | None = None,
) -> dict[str, Any]:
    made_from = page(db, by) if made_from is None else made_from
    shown = shown or show(db, roles, rules, by, made_from)
    wanted = changes.Wanted(roles or {}, rules, made_from)
    return changes.apply(
        db, None, "alpha", wanted, actor=by, session=by.id,
        owner_user_id="ada", reason="Less for reviewers", accept_nobody=yes,
        expected_hash=shown["hash"],
    )  # fmt: skip


def reviewer(db: Database) -> frozenset[str]:  # noqa: F811
    return role_contents.in_project(db, "pr_1")["reviewer"].actions


def reason(error: pytest.ExceptionInfo[ApiError]) -> str:
    return str((error.value.detail or {})["reason"])


def test_a_save_does_what_was_shown_and_the_history_says_who_why_and_what(db: Database) -> None:  # noqa: F811
    shown = show(db, SMALL, by=BOSS)
    assert [a["id"] for a in shown["accounts"]] == ["sam"] and shown["inForce"] is False
    (sam,) = shown["accounts"]
    assert sam["yourself"] is False and shown["unchanged"] > 1
    assert "ticket.reopen" in sam["loses"] and "move:done>review:open" in sam["loses"]
    assert sam["gains"] == [] and "ticket.close" not in sam["loses"]
    save(db, SMALL, by=BOSS, shown=shown)
    with db.reading() as window:
        held = {r.id: r.actions for r in held_roles(window, "sam", "pr_1")}
        page = role_changes.overview(window, "alpha", actor=ADA, owner_user_id="ada")
    assert held["reviewer"] == {"ticket.close", "ticket.mark_ready"}
    entry = page["history"][0]
    assert (entry["kind"], entry["savedBy"], entry["note"]) == (
        "definition", "boss", "Less for reviewers",
    )  # fmt: skip
    assert entry["contents"] == [
        {"what": "role", "name": "reviewer", "before": None, "after": ["ticket.close"]}
    ]


GROUPS = ("project_own_roles", "project_own_role_actions", "project_status_rules")


def journal(kind: str) -> dict[tuple[str, str], int]:
    found = {(t, op): n for (t, op, k), n in write_journal.counts().items() if k == kind}
    write_journal.reset_process_state()
    return {k: n for k, n in found.items() if k[0] in GROUPS}


def test_every_row_of_a_save_belongs_to_the_right_that_was_asked(
    db: Database,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    write_journal.reset_process_state()
    write_journal.sandbox(db)
    save(db, SMALL, {PLAN: "ticket.close"})
    assert journal("uncovered") == {}
    save(db, {"reviewer": ["ticket.close", "ticket.reject"]}, {PLAN: "none"})
    assert journal("covered") == {
        ("project_own_role_actions", "update"): 1,
        ("project_own_role_actions", "insert"): 2,
        ("project_status_rules", "update"): 1,
        ("project_status_rules", "insert"): 1,
    }
    with write_tx(db, None) as tx:  # the types of the real columns: a number is stored as one
        for table in GROUPS:
            names = write_journal.GOVERNED[table].key_cols
            for r in tx.query(f"SELECT *, json_array({','.join(names)}) AS made FROM {table}"):  # noqa: S608
                loose = {name: str(r[name]) for name in names}
                assert write_journal.row_key(tx, table, **loose) == r["made"]
    write_journal.reset_process_state()
    named = changes._rows
    monkeypatch.setattr(changes, "_rows", lambda *a: named(*a)[1:])  # one row not named
    save(db, {"reviewer": None}, {})
    assert sum(journal("uncovered").values()) == 1


@pytest.mark.parametrize("fault", [TypeError, KeyError, sqlite3.OperationalError])
def test_a_fault_at_naming_the_rows_never_stops_a_save(
    db: Database,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    fault: type[Exception],
) -> None:
    def broken(*_: object, **__: object) -> str:
        raise fault("planted")

    write_journal.reset_process_state()
    write_journal.sandbox(db)
    save(db, SMALL, {PLAN: "ticket.close"})
    journal("covered")
    monkeypatch.setattr(changes, "row_key", broken)
    save(db, {"reviewer": None}, {})
    assert reviewer(db) == REVIEWER.actions and write_journal.status()["state"] == "on"
    assert f"(contents of the roles, {fault.__name__})" in caplog.text
    assert "planted" not in caplog.text
    assert journal("covered") == {}
    save(db, SMALL, {PLAN: "ticket.close"})
    assert sum(journal("uncovered").values()) == 3  # the role, its action and the rule


def test_only_a_fault_at_naming_is_swallowed(db: Database) -> None:  # noqa: F811
    def refuse() -> str:
        raise ApiError("forbidden", "No")

    with write_tx(db, None) as tx, pytest.raises(ApiError):
        write_journal.names(tx, "a test", refuse, "")

    with pytest.raises(KeyError), write_tx(db, None) as tx:  # the transaction has ended

        def ended() -> str:
            tx.conn.execute("ROLLBACK")
            raise KeyError("planted")

        write_journal.names(tx, "a test", ended, "")


@pytest.mark.parametrize("part", ["wj_own", "wj_active"])
def test_a_broken_journal_never_stops_a_save(db: Database, part: str) -> None:  # noqa: F811
    write_journal.sandbox(db)
    save(db, SMALL, {PLAN: "ticket.close"})
    break_journal(db, part)
    save(db, {"reviewer": None}, {})
    assert reviewer(db) == REVIEWER.actions and write_journal.status()["state"] == "failed"
    write_journal.reset_process_state()


def test_own_then_standard_then_own_again_with_the_same_action(db: Database) -> None:  # noqa: F811
    save(db, SMALL)
    save(db, {"reviewer": None})
    assert reviewer(db) == REVIEWER.actions
    assert not role_contents.stored(db, "pr_1").actions  # nothing stays behind
    save(db, SMALL)
    save(db, {"reviewer": ["ticket.close", "ticket.reopen"]})
    save(db, {"reviewer": []})
    assert reviewer(db) == {"ticket.mark_ready"}
    save(db, SMALL)
    assert reviewer(db) == {"ticket.close", "ticket.mark_ready"}


def test_actions_that_a_fault_left_behind_never_stop_a_save_with_a_database_error(
    db: Database,  # noqa: F811
) -> None:
    save(db, SMALL)
    with db.write() as conn:  # only the role ends, as no road here does
        conn.execute(
            "INSERT INTO project_access_revisions (project_id,revision,operation_id,plan_kind,"
            "saved_by,saved_at) VALUES ('pr_1',3,'loose','definition','ada','t')"
        )
        conn.execute("UPDATE project_own_roles SET to_rev=3")
    assert reviewer(db) == REVIEWER.actions
    shown = show(db, SMALL)
    with db.write() as conn:  # and when the database refuses for whatever reason: a sentence
        conn.execute(
            "CREATE TRIGGER no BEFORE INSERT ON project_own_role_actions"
            " BEGIN SELECT RAISE(ABORT, 'no'); END"
        )
    with pytest.raises(ApiError, match="nothing was changed") as error:
        save(db, SMALL, shown=shown)
    assert reason(error) == "not_saved" and len(access.revisions(db, "pr_1")) == 3
    with db.write() as conn:
        conn.execute("DROP TRIGGER no")
    save(db, SMALL)
    assert reviewer(db) == {"ticket.close", "ticket.mark_ready"}


def test_no_contents_shut_out_an_admin_or_the_owner(db: Database) -> None:  # noqa: F811
    """Everything emptied, every change nobody's, the roles in force: they still go back."""
    everything = {role: [] for role in role_contents.EDITABLE}
    rules = dict.fromkeys(role_contents.CHANGES, role_contents.NOBODY)
    shown = show(db, everything, rules, BOSS)
    assert set(shown["nobody"]["transitions"]) == {*rules, "create:done"}
    assert {(s["change"], s["what"]) for s in shown["stillHappens"]} >= {
        (PLAN, "milestone_handed_off"), ("move:in_progress>review:open", "deploy_done")
    }  # fmt: skip
    with pytest.raises(ApiError) as error:
        save(db, everything, rules, BOSS, yes=False)
    assert reason(error) == "nobody"
    save(db, everything, rules, BOSS)
    with db.write() as conn:
        conn.execute(
            "INSERT INTO global_features (key,value,updated_by,updated_at)"
            " VALUES ('roles_enforced','true','ada','t')"
        )
    for who in (ADA, BOSS):
        back = show(db, dict.fromkeys(everything), {}, who)
        assert back["inForce"] is True and not any(back["nobody"].values())
    save(db, dict.fromkeys(everything), {}, BOSS, shown=back)
    assert role_contents.read(db, "pr_1") == role_contents.STANDARD
    for who in (Principal("ada", "user", "", "key", role="admin"),
                Principal("mate", "agent", "", "key", agent_role="lead")):  # fmt: skip
        with pytest.raises(ApiError):
            show(db, SMALL, by=who)


@pytest.mark.parametrize(
    ("roles", "rules", "why"),
    [
        ({"viewer": ["ticket.close"]}, None, "role_locked"),
        ({"intake": None}, None, "role_locked"),
        ({"reviewer": ["intake.admit"]}, None, "action_locked"),
        ({"reviewer": ["project.manage_access"]}, None, "action_locked"),
        ({"kept_agent_work": ["ticket.close"]}, None, "action_unusable"),
        ({}, {"move:review>done:rejected": "none"}, "change_locked"),
        ({}, {PLAN: "comment.create"}, "rule_unknown"),
        ({}, {PLAN: "ticket.move_plan"}, "nothing_changes"),
        ({"reviewer": None}, {}, "nothing_changes"),
    ],
)
def test_what_is_refused(db: Database, roles: Any, rules: Any, why: str) -> None:  # noqa: F811
    with pytest.raises(ApiError) as error:
        show(db, roles, rules)
    assert reason(error) == why


def test_an_old_preview_counts_for_nothing(db: Database) -> None:  # noqa: F811
    shown = show(db, SMALL)
    give(db, "give", "reviewer", "mate")
    with pytest.raises(ApiError, match="look at it again"):
        save(db, SMALL, shown=shown)
    assert reviewer(db) == REVIEWER.actions


def test_going_back_works_when_the_accounts_cannot_be_compared(
    db: Database,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    save(db, SMALL)
    with db.write() as conn:  # a name of another version, in a project that is archived since
        conn.execute("INSERT INTO project_access_revisions (project_id,revision,operation_id,"
                     "plan_kind,saved_by,saved_at) VALUES ('pr_1',3,'x','definition','ada','t')")  # fmt: skip
        conn.execute("INSERT INTO project_own_roles VALUES ('pr_1','later_role',3,NULL)")
        conn.execute("UPDATE projects SET archived_at='t' WHERE id='pr_1'")

    def broken(*_: Any) -> None:
        raise sqlite3.DatabaseError("broken")

    monkeypatch.setattr(changes.project_access_standing, "one_project", broken)
    with pytest.raises(ApiError) as error:
        show(db, {"reviewer": []})
    assert reason(error) == "archived"
    back = show(db, {"reviewer": None})
    assert back["accounts"] is None and "give people back" in back["warning"]
    save(db, {"reviewer": None, "later_role": None})
    assert tuple(role_contents.in_project(db, "pr_1").values()) == ROLES
    assert not role_contents.stored(db, "pr_1").own


def test_giving_a_role_shows_what_a_status_rule_opens_and_an_old_picture_does_not_count(
    db: Database,  # noqa: F811
) -> None:
    def shown() -> dict[str, Any]:
        with db.reading() as window:
            return role_changes.preview(
                window, "alpha", "pat", actor=ADA, owner_user_id="ada", change="give",
                role="contributor",
            )  # fmt: skip

    with db.write() as conn:  # a person without a role here
        conn.execute("INSERT INTO principals (id,kind,display_name,created_at)"
                     " VALUES ('pat','user','Pat','t')")  # fmt: skip
        conn.execute("INSERT INTO users (principal_id,role,updated_at) VALUES ('pat','member','t')")
    before = shown()
    assert before["transitions"] == []
    save(db, rules={"move:review>done:plain": "ticket.move_work"})
    after = shown()
    assert after["transitions"] == [
        {"id": "move:review>done:plain", "now": "deny", "after": "allow"}
    ]
    assert "move:review>done:plain" in after["gains"] and "ticket.close" not in after["gains"]
    save(db, rules={"move:review>done:plain": "none"})
    closed = shown()  # nothing to see, and still another picture
    assert closed["transitions"] == [] and closed["actions"] == before["actions"]
    assert len({before["hash"], after["hash"], closed["hash"]}) == 3
    with pytest.raises(ApiError, match="look at it again"):
        give(db, "give", "contributor", "pat", shown=after)


@pytest.mark.parametrize(
    ("now", "why"),
    [
        ("INSERT INTO project_roles VALUES ('pr_1','mate','reviewer','admin',1,NULL)", "stale"),
        ("DELETE FROM sessions WHERE user_id='boss'", "session"),
        ("UPDATE users SET role='member' WHERE principal_id='boss'", None),
        (
            "INSERT INTO meta (key,value,updated_at)"
            """ VALUES ('identity_freeze','{"ids":["boss"]}','t')""",
            None,
        ),
    ],
)
def test_what_changes_between_the_calculation_and_the_write_saves_nothing(
    db: Database,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    now: str,
    why: str | None,
) -> None:
    shown, calculate = show(db, SMALL, by=BOSS), changes._show

    def then(*args: Any) -> dict[str, Any]:
        found = calculate(*args)
        with db.write() as conn:
            conn.execute(now)
        return found

    monkeypatch.setattr(changes, "_show", then)
    with pytest.raises(ApiError) as error:
        save(db, SMALL, by=BOSS, shown=shown)
    assert why is None or reason(error) == why
    assert reviewer(db) == REVIEWER.actions and len(access.revisions(db, "pr_1")) == 1


def test_an_account_that_is_off_shows_its_loss_and_a_whole_round_makes_a_picture_old(
    db: Database,  # noqa: F811
) -> None:
    with db.write() as conn:
        conn.execute("UPDATE users SET disabled=1 WHERE principal_id='sam'")
    shown = show(db, SMALL)
    assert [(a["id"], a["disabled"]) for a in shown["accounts"]] == [("sam", True)]
    save(db, SMALL)
    save(db, {"reviewer": None})
    with pytest.raises(ApiError, match="look at it again"):
        save(db, SMALL, shown=shown)


RULE = {"move:done>review:open": "none"}


@pytest.mark.parametrize(
    "theirs", [{"roles": {"planner": ["ticket.move_plan"]}}, {"rules": {PLAN: "ticket.close"}}]
)
@pytest.mark.parametrize(
    "mine",
    [
        {"roles": {"contributor": ["ticket.move_plan"]}},
        {"rules": {**RULE, PLAN: "none"}},
        {"roles": {"reviewer": None}},  # back to the standard, for a role and for the moves
        {"rules": {}},
    ],
)
def test_a_choice_made_on_an_older_page_undoes_nothing_of_somebody_else(
    db: Database,  # noqa: F811
    theirs: Any,
    mine: Any,
) -> None:
    save(db, SMALL, RULE)
    old = page(db)
    give(db, "give", "triager", "sam")  # a role that somebody gets makes no page of contents old
    assert page(db) == old
    before = show(db, **mine, made_from=old)
    save(db, **theirs, by=BOSS)
    stored = role_contents.stored(db, "pr_1")
    for late in (
        lambda: show(db, **mine, made_from=old),
        lambda: save(db, **mine, shown=before, made_from=old),
        lambda: save(db, **mine, shown=show(db, **mine), made_from=old),
    ):
        with pytest.raises(ApiError, match="Somebody changed what the roles may do") as error:
            late()
        assert error.value.code == "stale" and reason(error) == "contents_changed"
    assert role_contents.stored(db, "pr_1") == stored
    save(db, **mine)  # looked at again
