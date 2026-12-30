"""CL-853 F3: a role that somebody took away from a person stays away when that person was an admin
for a while. Only somebody gives it back."""

import itertools
import sys

import pytest

from crewhub_loops.api.bus import Bus
from crewhub_loops.auth.deps import Principal
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import project_access as access
from crewhub_loops.domain import restriction, role_changes
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.domain.write_journal import approval

ORDINARY = {"contributor", "planner", "reviewer"}
STANDARD = {(role, "standard") for role in ORDINARY}
ADA = Principal("ada", "user", "", "session", role="admin")
FILLED = "2026-12-01T00:00:00.000Z"
_clock = itertools.count()
_now = [""]


def _later() -> None:
    """The next thing somebody does. All that one click writes has one time, the worst case."""
    _now[0] = f"2026-12-02T00:00:00.{next(_clock):03d}Z"


@pytest.fixture(autouse=True)
def clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys.modules[__name__], "_clock", itertools.count())
    monkeypatch.setattr(restriction, "now_iso", lambda: _now[0])


@pytest.fixture
def db(project_db: Database) -> Database:
    """Two projects with their first roles; `pat` is an ordinary person in both."""
    with project_db.write() as conn:
        conn.execute("UPDATE projects SET created_at='2026-11-01T00:00:00Z'")
        conn.execute(
            "INSERT INTO principals (id,kind,display_name,created_at) VALUES ('pat','user','Pat','t')"
        )
        conn.execute("INSERT INTO users (principal_id,role,updated_at) VALUES ('pat','member','t')")
        conn.execute("INSERT INTO project_access_seed VALUES (1,'seed1','ada',?)", (FILLED,))
        _project(conn, "pr_1", None, FILLED)
        _project(conn, "pr_2", "beta", FILLED)
    return project_db


def _project(conn: object, project: str, slug: str | None, first: str, *, pat: bool = True) -> None:
    """`first`: when it got its first version. The project itself is older."""
    run = conn.execute  # type: ignore[attr-defined]
    if slug:
        run(
            "INSERT INTO projects (id,slug,key,name,lead_id,created_at,updated_at)"
            " VALUES (?,?,?,?,'leader',?,?)",
            (project, slug, slug[:2].upper(), slug, *["2026-11-01T00:00:00Z"] * 2),
        )
    run(
        "INSERT INTO project_access_revisions (project_id,revision,operation_id,plan_kind,"
        "saved_by,saved_at) VALUES (?,1,?,'new_project','ada',?)",
        (project, f"op_{project}", first),
    )
    for role in ORDINARY if pat else ():
        run("INSERT INTO project_roles VALUES (?,'pat',?,'standard',1,NULL)", (project, role))


def _roles(db: Database, project: str) -> set[tuple[str, str]]:
    return {(r.role, r.source) for r in access.live_roles(db, project) if r.principal_id == "pat"}


def _restrict(db: Database) -> None:
    _later()
    shown = restriction.preview_marking(db, "pat", "ada", "ada")
    restriction.mark(
        db, Bus(), "pat", actor_id="ada", owner_user_id="ada", expected_hash=shown["hash"]
    )


def _lift(db: Database, *roles: str) -> None:
    _later()
    grants = [restriction.Grant("beta", role) for role in roles]
    shown = restriction.preview_conversion(db, "pat", "ada", "ada", grants)
    restriction.convert(
        db,
        Bus(),
        "pat",
        actor_id="ada",
        owner_user_id="ada",
        grants=grants,
        expected_hash=shown["hash"],
    )


def _by_hand(db: Database, role: str, *, give: bool) -> None:
    """What the page saves (`role_changes.apply`)."""
    _later()
    with write_tx(db, Bus()) as tx:
        ending = [(have, source) for have, source in _roles_in(tx, "pr_2") if have == role]
        restriction._revise(
            tx,
            "pr_2",
            "pat",
            "op_hand",
            "save",
            "ada",
            () if give else ending,
            (role,) if give else (),
            given_as="admin",
            action=approval("project.manage_access"),
        )


def _roles_in(tx: object, project: str) -> list[tuple[str, str]]:
    return restriction._live_rows(tx, "pat").get(project, [])  # type: ignore[arg-type]


def _admin_and_back(db: Database) -> None:
    _later()
    for role, follow in (
        ("admin", restriction.standing_given),
        ("member", restriction.standing_taken),
    ):
        with write_tx(db, Bus()) as tx:
            tx.execute("UPDATE users SET role = ? WHERE principal_id = 'pat'", (role,))
            follow(tx, "pat", actor_id="ada", action=approval("settings.users_admin"))


def _page(db: Database, slug: str) -> list[str]:
    with db.reading() as reader:
        shown = role_changes.overview(reader, slug, actor=ADA, owner_user_id="ada")
    (pat,) = (a for a in shown["accounts"] if a["id"] == "pat")
    kept: list[str] = pat["keptAway"]
    assert set(kept) <= set(pat["mayBeGiven"])  # "You can give it again"
    return kept


@pytest.mark.parametrize("roles", [("viewer",), ("contributor",), ()])
def test_what_was_not_given_after_a_restriction_does_not_come_back(
    db: Database, roles: tuple[str, ...]
) -> None:
    _restrict(db)
    _lift(db, *roles)
    left = {(role, "conversion") for role in roles}
    for _ in range(2):  # and not the second time either
        assert (_roles(db, "pr_1"), _roles(db, "pr_2")) == (set(), left)
        assert _page(db, "beta") == sorted(ORDINARY - set(roles))
        _admin_and_back(db)
    assert (_roles(db, "pr_1"), _roles(db, "pr_2")) == (set(), left)


def test_a_first_version_from_before_the_lifting_gives_nothing_back_a_later_one_does(
    db: Database,
) -> None:
    _restrict(db)
    with db.write() as conn:  # nobody ever held anything here: only the lifting decided
        _project(conn, "pr_3", "gamma", FILLED, pat=False)
    _lift(db)
    with db.write() as conn:
        _project(conn, "pr_4", "delta", "2999-01-01T00:00:00Z")
    _admin_and_back(db)
    assert (_roles(db, "pr_3"), _roles(db, "pr_4")) == (set(), STANDARD)
    assert (_page(db, "gamma"), _page(db, "delta")) == (sorted(ORDINARY), [])


@pytest.mark.parametrize("same_moment", [False, True])
def test_a_lifting_is_a_newer_decision_than_an_older_gift(
    db: Database, monkeypatch: pytest.MonkeyPatch, same_moment: bool
) -> None:
    """Found by the reader: a fault had ended the gift, so the restriction had no row to end."""
    _restrict(db)
    _lift(db)
    _by_hand(db, "contributor", give=True)
    if same_moment:  # the clock stands still from here
        monkeypatch.setattr(sys.modules[__name__], "_later", lambda: None)
    with write_tx(db, Bus()) as tx:
        assert restriction.end_roles(
            tx, "pat", actor_id="ada", action=approval("settings.users_admin")
        )
    _restrict(db)
    _lift(db, "planner")
    assert _page(db, "beta") == ["contributor", "reviewer"]
    _admin_and_back(db)
    assert _roles(db, "pr_2") == {("planner", "conversion")}


def test_the_last_decision_by_hand_counts(db: Database) -> None:
    _restrict(db)
    _lift(db, "contributor", "planner")
    _by_hand(db, "planner", give=False)
    _admin_and_back(db)
    assert _roles(db, "pr_2") == {("contributor", "conversion")}
    _by_hand(db, "planner", give=True)
    _admin_and_back(db)
    assert _roles(db, "pr_2") == {("contributor", "conversion"), ("planner", "admin")}
    assert _page(db, "beta") == ["reviewer"]


def test_a_role_from_the_account_that_was_taken_stays_away_here_and_nowhere_else(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real click of the page, then everything that brings roles back by itself."""
    monkeypatch.setattr(role_changes, "session_alive", lambda *_: True)

    def click(change: role_changes.Change) -> None:
        _later()
        who = {"actor": ADA, "owner_user_id": "ada", "change": change, "role": "reviewer"}
        with db.reading() as reader:
            shown = role_changes.preview(reader, "beta", "pat", **who)  # type: ignore[arg-type]
        role_changes.apply(
            db,
            Bus(),
            "beta",
            "pat",
            session="s",
            expected_hash=shown["hash"],
            **who,  # type: ignore[arg-type]
        )

    click("take")
    left = STANDARD - {("reviewer", "standard")}
    assert (_roles(db, "pr_1"), _roles(db, "pr_2")) == (STANDARD, left)
    for _ in range(2):
        _admin_and_back(db)
        assert (_roles(db, "pr_1"), _roles(db, "pr_2")) == (STANDARD, left)
        assert (_page(db, "alpha"), _page(db, "beta")) == ([], ["reviewer"])
    with db.write() as conn:  # a new project gives the standard again
        _project(conn, "pr_3", "gamma", "2999-01-01T00:00:00Z")
    _admin_and_back(db)
    assert _roles(db, "pr_3") == STANDARD
    click("give")
    _admin_and_back(db)
    assert _roles(db, "pr_2") == left | {("reviewer", "admin")} and _page(db, "beta") == []
    _restrict(db)
    _lift(db, "reviewer")
    click("take")
    _admin_and_back(db)
    assert _roles(db, "pr_2") == set()


def test_what_somebody_gave_last_comes_back_after_a_fault_ended_everything(db: Database) -> None:
    """`roles_taken` ends every role when they cannot be worked out. That is nobody's decision."""
    _restrict(db)
    _lift(db, "reviewer")
    _by_hand(db, "planner", give=True)
    with write_tx(db, Bus()) as tx:
        assert restriction.end_roles(
            tx, "pat", actor_id="ada", action=approval("settings.users_admin")
        )
    assert _page(db, "beta") == ["contributor"]
    _admin_and_back(db)
    assert _roles(db, "pr_2") == {("planner", "standard"), ("reviewer", "standard")}


def test_without_a_decision_the_ordinary_roles_come_back(db: Database) -> None:
    _admin_and_back(db)
    _admin_and_back(db)
    assert _roles(db, "pr_1") == _roles(db, "pr_2") == STANDARD
    assert _page(db, "beta") == []


def test_a_restriction_from_before_the_first_filling_took_no_role_away(db: Database) -> None:
    with db.write() as conn:
        for seq, event in ((1, "set"), (2, "cleared")):
            conn.execute(
                "INSERT INTO restriction_events VALUES (?,'pat',?,?,'ada','2026-11-15T00:00:00Z')",
                (seq, event, f"op_{event}"),
            )
    _admin_and_back(db)
    assert _roles(db, "pr_1") == _roles(db, "pr_2") == STANDARD


def test_a_history_that_cannot_be_read_gives_no_role_and_stops_nobody(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unreadable(*_: object) -> None:
        raise RuntimeError("the history")

    monkeypatch.setattr(restriction, "_kept_away", unreadable)
    _admin_and_back(db)
    assert _roles(db, "pr_1") == _roles(db, "pr_2") == set()
    (person,) = db.query("SELECT role FROM users WHERE principal_id = 'pat'")
    assert person["role"] == "member"
