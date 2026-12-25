"""CL-853: an admin gives an account a project role by hand, or takes one away."""

import sqlite3
from dataclasses import replace
from typing import Any

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.deps import Principal
from crewhub_loops.auth.permission_roles import ROLES
from crewhub_loops.auth.write_catalogue import IDENTITY
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import project_access as access
from crewhub_loops.domain import role_changes, role_contents, stood_then, write_journal
from crewhub_loops.domain.held_roles import BY_HAND, held_roles
from crewhub_loops.domain.restriction import standing_given
from crewhub_loops.domain.tx import write_tx
from test_write_journal import _break as break_journal

ADA = Principal("ada", "user", "", "session", role="admin")  # the owner
BOSS = replace(ADA, id="boss")
PERSON = {"contributor", "planner", "reviewer"}


@pytest.fixture
def db(project_db: Database) -> Database:
    """`pr_1` led by `leader`: an admin, a person, a restricted person, a member agent and `far`."""
    with project_db.write() as conn:
        for name, kind in (
            ("boss", "user"), ("sam", "user"), ("rina", "user"), ("mate", "agent"), ("far", "agent")
        ):  # fmt: skip
            conn.execute(
                "INSERT INTO principals (id,kind,display_name,created_at) VALUES (?,?,?,'t')",
                (name, kind, name.title()),
            )
            if kind == "user":
                conn.execute(
                    "INSERT INTO users (principal_id,role,updated_at) VALUES (?,?,'t')",
                    (name, "admin" if name == "boss" else "member"),
                )
            else:
                conn.execute(
                    "INSERT INTO agents (principal_id,herdr_session,role) VALUES (?,'s','lead')",
                    (name,),
                )
        for admin in ("ada", "boss"):
            conn.execute(
                "INSERT INTO sessions (token_hash,user_id,created_at,last_seen_at,expires_at)"
                " VALUES (?,?,'t','t','2999-01-01T00:00:00Z')",
                (admin, admin),
            )
        conn.execute("INSERT INTO agent_projects VALUES ('mate','pr_1','ada','t')")
        conn.execute("INSERT INTO restriction_events VALUES (1,'rina','set','op','ada','t')")
        conn.execute("INSERT INTO project_access_seed VALUES (1,'seed1','ada','t')")
        conn.execute(
            "INSERT INTO project_access_revisions (project_id,revision,operation_id,plan_kind,"
            "saved_by,saved_at) VALUES ('pr_1',1,'seed1','seed','ada','t')"
        )
        for role in PERSON:
            conn.execute(
                "INSERT INTO project_roles VALUES ('pr_1','sam',?,'standard',1,NULL)", (role,)
            )
    return project_db


def _show(db: Database, change: Any, role: str, who: str, by: Principal = ADA) -> dict[str, Any]:
    with db.reading() as reader:
        return role_changes.preview(
            reader, "alpha", who, actor=by, owner_user_id="ada", change=change, role=role
        )


def _do(
    db: Database, change: Any, role: str, who: str, by: Principal = ADA, shown: Any = None
) -> dict[str, Any]:
    shown = shown or _show(db, change, role, who, by)
    return role_changes.apply(
        db, None, "alpha", who, actor=by, session=by.id, owner_user_id="ada", change=change,
        role=role, expected_hash=shown["hash"],
    )  # fmt: skip


def _held(db: Database, who: str) -> set[str]:
    with db.reading() as window:
        return {role.id for role in held_roles(window, who, "pr_1")}


def _refused(db: Database, change: Any, role: str, who: str, by: Principal = ADA) -> str:
    before = len(access.revisions(db, "pr_1"))
    with pytest.raises(ApiError) as error:
        _do(db, change, role, who, by)
    assert len(access.revisions(db, "pr_1")) == before
    return error.value.message


def test_a_role_is_given_and_taken_as_shown_and_the_history_says_who_and_what(
    db: Database,
) -> None:
    shown = _show(db, "give", "triager", "sam", BOSS)
    assert "intake.admit" in shown["gains"] and not shown["loses"]
    assert shown["inForce"] is False and shown["yourself"] is False  # they do nothing yet
    done = _do(db, "give", "triager", "sam", BOSS, shown)
    assert _held(db, "sam") == PERSON | {"triager"}

    shown = _show(db, "take", "triager", "sam")
    assert "intake.admit" in shown["loses"] and not shown["gains"]
    assert {r["role"] for r in shown["roles"] if r["byHand"]} == {"triager"}
    _do(db, "take", "triager", "sam", shown=shown)
    assert _held(db, "sam") == PERSON
    gave, took = access.revisions(db, "pr_1")[1:]
    assert (gave.saved_by, gave.note) == ("boss", "Gave the role triager to sam")
    assert (took.saved_by, took.note) == ("ada", "Took the role triager from sam")
    assert gave.operation_id == done["operationId"] and gave.plan_kind == took.plan_kind == "save"
    rows = db.query("SELECT actor_id,action FROM audit_entries WHERE target_id='sam' ORDER BY id")
    assert [tuple(r) for r in rows] == [
        ("boss", "project-access.give"), ("ada", "project-access.take")
    ]  # fmt: skip
    with write_tx(db) as tx:  # what was taken away stays away at a change of the account
        standing_given(tx, "sam", actor_id="ada", action=IDENTITY)
    assert _held(db, "sam") == PERSON


def test_a_confirmation_counts_only_for_what_it_showed(db: Database) -> None:
    first = _show(db, "give", "triager", "sam")
    _do(db, "give", "triager", "sam", shown=first)
    _do(db, "take", "triager", "sam")
    for old in (first, {"hash": "0" * 64}):  # the same picture again, after a whole round
        with pytest.raises(ApiError, match="look at it again"):
            _do(db, "give", "triager", "sam", shown=old)
    assert "triager" not in _held(db, "sam")


CLEAR = "INSERT INTO restriction_events VALUES (3,'sam','cleared','op3','ada','t')"
RESTRICT = "INSERT INTO restriction_events VALUES (2,'{}','set','op2','ada','t')"


@pytest.mark.parametrize(
    ("who", "now"),
    [
        ("sam", RESTRICT.format("sam")),
        ("sam", "UPDATE users SET disabled=1 WHERE principal_id='sam'"),
        ("sam", "UPDATE users SET role='admin' WHERE principal_id='sam'"),
        ("mate", "UPDATE agents SET disabled=1 WHERE principal_id='mate'"),
        ("mate", "DELETE FROM agent_projects WHERE agent_id='mate'"),
    ],
)
def test_an_account_that_changed_since_the_preview_gets_nothing_and_still_loses_the_role(
    db: Database, who: str, now: str
) -> None:
    role = "triager" if who == "sam" else "viewer"
    given = _show(db, "give", role, who)
    _do(db, "give", role, who)
    taken = _show(db, "take", role, who)
    with db.write() as conn:
        conn.execute(now)
    _do(db, "take", role, who, shown=taken)  # the role is still there: an old page is no reason
    live = access.live_roles(db, "pr_1")
    assert not [r for r in live if (r.principal_id, r.role, r.source) == (who, role, "admin")]
    _nothing_written(db, "give", role, who, given)


@pytest.mark.parametrize("left", [(), ("legacy",)])
def test_a_role_that_is_gone_or_only_follows_from_the_account_is_not_taken_from_an_older_page(
    db: Database, left: tuple[str, ...]
) -> None:
    _do(db, "give", "triager", "sam")
    shown = _show(db, "take", "triager", "sam")
    _do(db, "take", "triager", "sam")
    with db.write() as conn:
        for source in left:
            conn.execute(
                "INSERT INTO project_roles VALUES ('pr_1','sam','triager',?,3,NULL)", (source,)
            )
    _nothing_written(db, "take", "triager", "sam", shown)


@pytest.mark.parametrize("change", ["give", "take"])
@pytest.mark.parametrize(
    "lost",
    [
        "UPDATE users SET role='member' WHERE principal_id='boss'",
        "UPDATE users SET disabled=1 WHERE principal_id='boss'",
        "DELETE FROM sessions WHERE user_id='boss'",
        "UPDATE sessions SET expires_at='2020-01-01T00:00:00Z' WHERE user_id='boss'",
        "UPDATE sessions SET user_id='sam' WHERE user_id='boss'",
    ],
)
def test_an_admin_who_lost_their_right_or_session_since_the_preview_changes_nothing(
    db: Database, change: str, lost: str
) -> None:
    """Refused in the transaction itself: the caller here is still the admin of the preview."""
    if change == "take":
        _do(db, "give", "triager", "sam")
    shown = _show(db, change, "triager", "sam", BOSS)
    with db.write() as conn:
        conn.execute(lost)
    _nothing_written(db, change, "triager", "sam", shown, BOSS)


@pytest.mark.parametrize("change", ["give", "take"])
def test_an_admin_whose_identity_is_being_moved_changes_nothing(db: Database, change: str) -> None:
    if change == "take":
        _do(db, "give", "triager", "sam")
    shown = _show(db, change, "triager", "sam", BOSS)
    with db.write() as conn:
        conn.execute(
            "INSERT INTO meta (key,value,updated_at) VALUES ('identity_freeze','{\"ids\":[\"boss\"]}','t')"
        )
    _nothing_written(db, change, "triager", "sam", shown, BOSS)


@pytest.mark.parametrize(
    ("who", "role", "now"),
    [
        ("sam", "triager", (RESTRICT.format("sam"), CLEAR)),  # restricted and back again
        ("mate", "viewer", ("UPDATE agents SET is_crewhub_lead=1 WHERE principal_id='mate'",)),
    ],
)
def test_a_change_that_the_picture_does_not_show_counts_too(
    db: Database, who: str, role: str, now: tuple[str, ...]
) -> None:
    shown = _show(db, "give", role, who)
    with db.write() as conn:
        for statement in now:
            conn.execute(statement)
    again = _show(db, "give", role, who)
    assert {**again, "hash": ""} == {**shown, "hash": ""}
    _nothing_written(db, "give", role, who, shown)


def _nothing_written(
    db: Database, change: str, role: str, who: str, shown: Any, by: Principal = ADA
) -> None:
    def stored() -> list[list[tuple[Any, ...]]]:
        tables = ("project_roles", "project_access_revisions", "audit_entries", "events")
        return [[tuple(r) for r in db.query(f"SELECT * FROM {t}")] for t in tables]

    before = stored()
    with pytest.raises(ApiError):
        _do(db, change, role, who, by, shown)
    assert stored() == before


@pytest.mark.parametrize("state", ["unseeded", "no first version", "archived"])
def test_nothing_is_given_without_a_first_version_or_in_an_archived_project(
    project_db: Database, state: str
) -> None:
    with project_db.write() as conn:
        if state != "unseeded":
            conn.execute("INSERT INTO project_access_seed VALUES (1,'seed1','ada','t')")
        if state == "archived":
            conn.execute("UPDATE projects SET archived_at='t', archived_by='ada'")
    reason = _refused(project_db, "give", "triager", "ada")
    assert ("archived" if state == "archived" else "no first version") in reason
    assert not access.revisions(project_db, "pr_1")


def test_each_kind_of_account_is_given_only_what_stands_in_the_list(db: Database) -> None:
    """Red after a new role? Somebody decides first who may be given it."""
    accounts = {"person": "sam", "admin": "boss", "requester": "rina", "agent": "mate"}
    given: dict[str, set[str]] = {}
    with db.write() as conn:  # so that the ordinary roles can be given to them too
        conn.execute("INSERT INTO project_access_revisions VALUES ('pr_1',2,'x','save','a','t','')")
        conn.execute("UPDATE project_roles SET to_rev=2")
    for kind, who in accounts.items():
        for role in (role.id for role in ROLES):
            try:
                _do(db, "give", role, who)
            except ApiError:
                continue
            given.setdefault(kind, set()).add(role)
        assert _held(db, who) == given[kind]
    assert given == {
        "person": PERSON | {"viewer", "project_admin", "intake", "triager", "sensitive_reviewer"},
        "admin": {"intake", "triager", "sensitive_reviewer"},
        "requester": {"intake"},
        "agent": {"viewer", "contributor", "planner", "reviewer"},
    }
    assert set(role_changes.MAY_HOLD) == {role.id for role in ROLES}
    for role, kinds in role_changes.MAY_HOLD.items():  # nothing is given that would not count
        assert all(role in BY_HAND["agent" if k == "agent" else "user"] for k in kinds)
    assert "never given by hand" in _refused(db, "give", "lead_triage", "leader")
    assert "member first" in _refused(db, "give", "contributor", "far")


def test_a_person_loses_here_what_follows_from_the_account_and_it_stays_away(db: Database) -> None:
    shown = _show(db, "take", "reviewer", "sam", BOSS)
    assert "ticket.close" in shown["loses"] and not shown["gains"] and not shown["stays"]
    _do(db, "take", "reviewer", "sam", BOSS, shown)
    assert _held(db, "sam") == PERSON - {"reviewer"}
    took = access.revisions(db, "pr_1")[-1]
    assert (took.saved_by, took.note) == ("boss", "Took the role reviewer from sam")
    (line,) = db.query("SELECT actor_id,action FROM audit_entries WHERE target_id='sam'")
    assert tuple(line) == ("boss", "project-access.take")
    with write_tx(db) as tx:  # a change of the account does not bring it back
        standing_given(tx, "sam", actor_id="ada", action=IDENTITY)
    assert _held(db, "sam") == PERSON - {"reviewer"}
    assert "does not have" in _refused(db, "take", "reviewer", "sam")
    _do(db, "give", "reviewer", "sam")
    assert _held(db, "sam") == PERSON
    assert "already" in _refused(db, "give", "planner", "sam")


def test_taking_only_contributor_from_a_planner_loses_nothing(db: Database) -> None:
    """The page says so (`projectRoles.take.planner`)."""
    shown = _show(db, "take", "contributor", "sam")
    assert not shown["loses"] and not shown["stays"]
    _do(db, "take", "contributor", "sam", shown=shown)
    assert "ticket.create" in _show(db, "take", "planner", "sam")["loses"]


def test_a_role_from_the_account_and_by_hand_goes_at_once(db: Database) -> None:
    with db.write() as conn:
        conn.execute("INSERT INTO project_roles VALUES ('pr_1','sam','reviewer','admin',1,NULL)")
    shown = _show(db, "take", "reviewer", "sam")
    assert "ticket.close" in shown["loses"] and not shown["stays"]
    _do(db, "take", "reviewer", "sam", shown=shown)
    assert _held(db, "sam") == PERSON - {"reviewer"}


def test_only_the_owner_takes_a_role_that_the_owner_has_from_the_account(db: Database) -> None:
    with db.write() as conn:
        conn.execute("INSERT INTO project_roles VALUES ('pr_1','ada','reviewer','standard',1,NULL)")
    assert "Only the owner" in _refused(db, "take", "reviewer", "ada", BOSS)
    _do(db, "take", "reviewer", "ada")


def test_an_agent_keeps_here_what_follows_from_its_place(db: Database) -> None:
    with db.write() as conn:
        conn.execute(
            "INSERT INTO project_roles VALUES ('pr_1','mate','contributor','legacy',1,NULL)"
        )
    assert "what this agent is" in _refused(db, "take", "contributor", "mate")


def test_project_admin_of_an_agent_names_the_right_it_comes_from(db: Database) -> None:
    for role in ("project_admin", "contributor"):
        with db.write() as conn:
            conn.execute(
                "INSERT INTO project_roles VALUES ('pr_1','mate',?,'legacy',1,NULL)", (role,)
            )
    assert "from the project admin right of this agent" in _refused(
        db, "take", "project_admin", "mate"
    )
    assert "what this agent is" in _refused(db, "take", "contributor", "mate")


def test_a_triager_who_loses_contributor_and_planner_reads_that_the_text_goes_too(
    db: Database,
) -> None:
    """Triager itself does not contain that right: it leans on what every ordinary person has."""
    _do(db, "give", "triager", "sam")
    _do(db, "take", "contributor", "sam")
    assert "ticket.edit_text" in _show(db, "take", "planner", "sam")["loses"]
    _do(db, "take", "planner", "sam")
    assert _held(db, "sam") == {"reviewer", "triager"}
    may = {role.id for role in ROLES if "ticket.edit_text" in role.actions}
    assert may == {"contributor", "planner"}


def test_an_admin_may_give_themselves_a_role_and_it_says_so(db: Database) -> None:
    assert _show(db, "give", "triager", "boss", BOSS)["yourself"] is True
    _do(db, "give", "triager", "boss", BOSS)
    assert access.revisions(db, "pr_1")[-1].note == "Gave the role triager to boss (themselves)"
    row = db.query_one("SELECT json_extract(evidence,'$.yourself') AS own FROM audit_entries")
    assert row is not None and row["own"] == 1


def test_only_the_owner_takes_a_role_of_the_owner_away(db: Database) -> None:
    _do(db, "give", "triager", "ada")
    assert "Only the owner" in _refused(db, "take", "triager", "ada", BOSS)
    _do(db, "take", "triager", "ada")
    assert _held(db, "ada") == set()


@pytest.mark.parametrize(
    "by",
    [
        replace(ADA, via="key"),
        replace(ADA, via="terminal"),
        Principal("sam", "user", "", "session", role="admin"),  # no admin any more
        Principal("leader", "agent", "", "key", agent_role="lead", key_scope="admin"),
    ],
)
def test_only_an_admin_in_their_own_session_changes_a_role(db: Database, by: Principal) -> None:
    for change in ("give", "take"):
        _refused(db, change, "triager", "sam", by)


@pytest.mark.parametrize(
    "trouble",
    ["events", "audit_entries", "journal", "off", "gone", "archived", "unknown role"],
)
def test_taking_a_role_away_works_whatever_else_is_broken(db: Database, trouble: str) -> None:
    _do(db, "give", "triager", "sam")
    role = "triager"
    with db.write() as conn:
        if trouble in ("events", "audit_entries"):
            conn.execute(
                f"CREATE TRIGGER broken BEFORE INSERT ON {trouble}"
                " BEGIN SELECT RAISE(ABORT, 'broken'); END"
            )
        elif trouble == "off":
            conn.execute("UPDATE users SET disabled=1 WHERE principal_id='sam'")
        elif trouble == "gone":
            conn.execute("DELETE FROM users WHERE principal_id='sam'")
        elif trouble == "archived":
            conn.execute("UPDATE projects SET archived_at='t', archived_by='ada'")
        elif trouble == "unknown role":
            role = "from_a_later_version"
            conn.execute(
                "INSERT INTO project_roles VALUES ('pr_1','sam',?,'admin',2,NULL)", (role,)
            )
    if trouble == "journal":
        write_journal.sandbox(db)
        break_journal(db)
    _do(db, "take", role, "sam")
    rows = access.live_roles(db, "pr_1")
    assert not [r for r in rows if (r.principal_id, r.role) == ("sam", role)]
    last = access.revisions(db, "pr_1")[-1]
    assert (last.saved_by, last.note) == ("ada", f"Took the role {role} from sam")


def test_a_fault_about_the_agents_that_were_asked_stops_giving_and_never_taking(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unreadable(*_: object, **__: object) -> None:
        raise sqlite3.OperationalError("the history")

    monkeypatch.setattr(stood_then, "after_change", unreadable)
    shown = _show(db, "take", "planner", "sam")
    assert shown["agentsAsked"] is None
    _do(db, "take", "planner", "sam", shown=shown)
    assert _held(db, "sam") == PERSON - {"planner"}
    before = len(access.revisions(db, "pr_1"))
    with pytest.raises(sqlite3.OperationalError):
        _do(db, "give", "planner", "sam")
    assert _held(db, "sam") == PERSON - {"planner"}
    assert len(access.revisions(db, "pr_1")) == before


def test_giving_goes_through_whole_or_not_at_all(db: Database) -> None:
    with db.write() as conn:
        conn.execute(
            "CREATE TRIGGER broken BEFORE INSERT ON audit_entries"
            " BEGIN SELECT RAISE(ABORT, 'broken'); END"
        )
    with pytest.raises(sqlite3.Error):
        _do(db, "give", "triager", "sam")
    assert _held(db, "sam") == PERSON and len(access.revisions(db, "pr_1")) == 1


def test_the_page_reads_where_a_role_comes_from_and_what_can_be_done(db: Database) -> None:
    _do(db, "give", "triager", "sam", BOSS)
    with db.reading() as reader:
        page = role_changes.overview(reader, "alpha", actor=ADA, owner_user_id="ada")
    assert (page["inForce"], page["firstVersion"], page["closed"]) == (False, True, None)
    found = {a["id"]: a for a in page["accounts"]}
    assert {r["role"]: (r["byHand"], r["canBeTaken"]) for r in found["sam"]["roles"]} == {
        "triager": (True, True),
        **{role: (False, True) for role in PERSON},  # from the account,
    }
    assert found["rina"]["mayBeGiven"] == ["intake"] and found["rina"]["restricted"]
    assert set(found["sam"]["mayBeGiven"]) == {
        "viewer", "project_admin", "intake", "sensitive_reviewer"
    }  # fmt: skip
    assert {n["reason"] for n in found["far"]["notGiven"]} >= {"not_a_member", "wrong_kind"}
    assert [(h["savedBy"], h["savedByName"], h["changes"]) for h in page["history"]] == [
        (
            "boss",
            "Boss",
            [
                {
                    "principalId": "sam",
                    "displayName": "Sam",
                    "role": "triager",
                    "source": "admin",
                    "change": "began",
                }
            ],
        )
    ]


def test_a_role_is_what_the_project_made_of_it(db: Database) -> None:
    with db.write() as conn:
        conn.execute("INSERT INTO project_own_roles VALUES ('pr_1','reviewer',1,NULL)")
        conn.execute(
            "INSERT INTO project_own_role_actions VALUES ('pr_1','reviewer','ticket.close',1,NULL)"
        )
    with db.reading() as window:
        held = {role.id: role.actions for role in held_roles(window, "sam", "pr_1")}
    assert set(held) == PERSON and held["reviewer"] == {"ticket.close", "ticket.mark_ready"}
    assert held["planner"] == next(r.actions for r in ROLES if r.id == "planner")
    _do(db, "give", "viewer", "mate")
    assert _show(db, "give", "reviewer", "mate")["gains"] == []  # closing stays with people


def test_contents_that_cannot_be_read_give_nothing_and_never_stop_taking_away(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    _do(db, "give", "reviewer", "mate")
    _do(db, "give", "intake", "sam")

    def unreadable(*_args: object) -> None:
        raise sqlite3.OperationalError("no such table: project_own_roles")

    monkeypatch.setattr(role_contents, "in_project", unreadable)
    assert _held(db, "sam") == _held(db, "mate") == set()
    assert "unavailable" in _refused(db, "give", "planner", "mate")
    _do(db, "take", "reviewer", "mate")
    left = db.query("SELECT role FROM project_roles WHERE principal_id='mate' AND to_rev IS NULL")
    assert left == []
