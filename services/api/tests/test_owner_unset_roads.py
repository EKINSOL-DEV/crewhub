"""CL-752 (#1632 round 1): the built-in owner id (`ids.OWNER_UNSET`) names no one, on every road, and every new refusal sits LAST on its road:
an input that was refused before keeps its word and status. In memory: the terminal-login and owner-session checks, the setup, the users road,
an agent principal, the lead's name, piece B's naming, and the two user ids (`export`, `cutover`) that stay valid owners and users."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from crewhub_loops.api.errors import ApiError
from crewhub_loops.api.routers.cli_logins import owner_session
from crewhub_loops.auth import owner, owner_name
from crewhub_loops.auth import setup_token as st
from crewhub_loops.auth.cli_logins import _owner_ok
from crewhub_loops.auth.deps import Principal, _owner_in_force
from crewhub_loops.auth.service import HOST, AuthService
from crewhub_loops.auth.setup import SetupService
from crewhub_loops.db.connection import Database
from crewhub_loops.db.migrate import migrate
from crewhub_loops.domain.agent_admin import create_agent_rows
from crewhub_loops.domain.agent_validation import owner_problem
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.ids import OWNER_UNSET
from crewhub_loops.seed.config_loader import ConfigError, check_lead_name
from test_setup_lead import (  # noqa: F401  (`waiting`: the fixture of a fresh database whose lead is not named yet)
    choose,
    waiting,
)

PASSWORD = "a-long-enough-password-cl752"


def _fresh() -> Database:
    db = Database(":memory:")
    migrate(db.conn)
    return db


def _admin(db: Database, who: str) -> None:
    """An enabled admin written past every road's refusal, as a hand-made or adopted database could hold it."""
    with db.write() as conn:
        conn.execute(
            "INSERT INTO principals (id, kind, display_name, created_at) VALUES (?, 'user', 'x', '2026-01-01T00:00:00Z')",
            (who,),
        )
        conn.execute(
            "INSERT INTO users (principal_id, role, updated_at) VALUES (?, 'admin', '2026-01-01T00:00:00Z')",
            (who,),
        )


def _code(error: pytest.ExceptionInfo[ApiError]) -> tuple[str, int, object]:
    return error.value.code, error.value.status, (error.value.detail or {}).get("reason")  # type: ignore[union-attr]


def test_the_terminal_login_and_the_owner_session_never_take_an_admin_who_carries_the_reserved_id() -> (
    None
):
    db = _fresh()
    _admin(db, OWNER_UNSET)
    _admin(db, "ada")
    assert not _owner_ok(
        db.conn, OWNER_UNSET, OWNER_UNSET
    )  # the login code, its redeeming, the owner requests (decide, execute)
    assert _owner_ok(db.conn, "ada", "ada")
    state = SimpleNamespace(db=db, settings=SimpleNamespace(owner_user_id=OWNER_UNSET))
    held = Principal(id=OWNER_UNSET, kind="user", display_name="x", via="session", role="admin")
    with pytest.raises(ApiError) as refused:
        owner_session(held, state)  # type: ignore[arg-type]
    assert (refused.value.code, refused.value.status) == (
        "owner_only",
        403,
    )  # the same word as for any other person
    assert not _owner_in_force(
        state, OWNER_UNSET
    )  # auth/deps.py: the owner's session and login on the routes
    assert _owner_in_force(SimpleNamespace(db=db), "ada")


def test_the_setup_refuses_the_reserved_id_last_and_every_earlier_answer_is_as_before() -> None:
    closed = _fresh()
    _admin(closed, "ada")  # the users trigger closed setup
    with pytest.raises(ApiError) as refused:
        SetupService(AuthService(closed), owner_user_id=None).create_admin(
            "chs_x", OWNER_UNSET, "X", PASSWORD, user_agent=None
        )
    assert _code(refused)[:2] == ("setup_done", 409)  # a closed setup answers as before
    no_code = _fresh()
    with pytest.raises(ApiError) as refused:
        SetupService(AuthService(no_code), owner_user_id=None).create_admin(
            "chs_x", OWNER_UNSET, "X", PASSWORD, user_agent=None
        )
    assert _code(refused)[:2] == ("setup_token_invalid", 401)  # a bad code answers as before
    open_db = _fresh()
    token, _ = st.issue(open_db)
    with pytest.raises(ApiError) as refused:
        SetupService(AuthService(open_db), owner_user_id=None).create_admin(
            token, OWNER_UNSET, "X", PASSWORD, user_agent=None
        )
    assert _code(refused)[:2] == ("validation_error", 400)  # LAST: the word of the id check
    assert (
        open_db.conn.execute(
            "SELECT count(*) FROM principals WHERE id = ?", (OWNER_UNSET,)
        ).fetchone()[0]
        == 0
    )
    server = _fresh()
    token, _ = st.issue(server)
    with pytest.raises(
        ApiError
    ) as refused:  # a server whose configuration names no owner says what to set
        SetupService(AuthService(server), owner_user_id=OWNER_UNSET).create_admin(
            token, "ada", "X", PASSWORD, user_agent=None
        )
    assert _code(refused) == ("validation_error", 400, "owner_unset")
    assert "set CHL_OWNER_USER_ID" in refused.value.message


def test_the_users_road_refuses_only_the_reserved_id_and_last() -> None:
    db = _fresh()
    service = AuthService(db)
    with pytest.raises(ApiError) as refused:
        service.create_user(OWNER_UNSET, "X", "member", None, acting=HOST)
    assert _code(refused) == ("validation_error", 400, "reserved")
    with pytest.raises(ApiError) as refused:
        service.create_user("system", "X", "member", None, acting=HOST)
    assert _code(refused)[:2] == ("exists", 409)  # as before: the system principal exists
    assert (
        service.create_user("cutover", "X", "member", None, acting=HOST).id == "cutover"
    )  # a valid user id, as before
    assert (
        db.conn.execute("SELECT count(*) FROM principals WHERE id = ?", (OWNER_UNSET,)).fetchone()[
            0
        ]
        == 0
    )


def test_an_agent_principal_refuses_the_reserved_id_after_exists() -> None:
    db = _fresh()
    with pytest.raises(ApiError) as refused, write_tx(db, None) as tx:
        create_agent_rows(
            tx, actor_id="system", name=OWNER_UNSET, display_name="x", herdr_session="s"
        )
    assert _code(refused) == ("validation_error", 400, "reserved")
    held = _fresh()
    _admin(held, OWNER_UNSET)
    with pytest.raises(ApiError) as refused, write_tx(held, None) as tx:
        create_agent_rows(
            tx, actor_id="system", name=OWNER_UNSET, display_name="x", herdr_session="s"
        )
    assert _code(refused)[:2] == ("exists", 409)  # an existing principal answers as before


def test_an_owner_named_export_stays_the_owner_and_only_ids_that_can_never_own_are_reserved() -> (
    None
):
    db = _fresh()
    _admin(db, "export")
    assert owner_problem(db, "export") is None
    assert owner_problem(db, "system") == "missing" and owner.NOT_OWNERS == {
        "system",
        "legacy-import",
        OWNER_UNSET,
    }


def test_the_lead_name_refuses_the_reserved_id_with_another_owner_configured(
    waiting: Database,  # noqa: F811  (the fixture imported from test_setup_lead)
) -> None:
    with pytest.raises(ConfigError, match="CHL_LEAD_NAME cannot be"):
        check_lead_name(OWNER_UNSET, "ada")
    with pytest.raises(ApiError) as refused:
        choose(waiting, lead=OWNER_UNSET)
    assert _code(refused)[:2] == ("validation_error", 400)
    assert (
        waiting.conn.execute(
            "SELECT count(*) FROM principals WHERE id = ?", (OWNER_UNSET,)
        ).fetchone()[0]
        == 0
    )


def test_piece_b_refuses_an_id_that_can_never_be_the_owner_before_anything_is_written(
    project_db: Database,
) -> None:
    _admin(project_db, OWNER_UNSET)
    hashed = AuthService(project_db).hash_password(PASSWORD)
    with project_db.write() as conn:
        conn.execute(
            "UPDATE users SET password_hash = ? WHERE principal_id = ?", (hashed, OWNER_UNSET)
        )
    before = project_db.conn.execute("SELECT count(*) FROM meta").fetchone()[0]
    shown: list[str] = []
    code = owner_name.name_owner(
        project_db,
        OWNER_UNSET,
        read_password=lambda: PASSWORD,
        out=shown.append,
        sleep=lambda _s: None,
        no_admin_sentence="no admin (the test's sentence)",  # type: ignore[arg-type]
        named_once_sentence="named once (the test's sentence)",
        settings=owner_name.Settings.model_construct(
            service_profile=True, owner_user_id="the-code-default"
        ),
    )
    assert code == owner_name.REFUSED and shown == [owner_name.NEVER_OWNER]
    assert (
        project_db.conn.execute("SELECT count(*) FROM meta").fetchone()[0] == before
    )  # nothing written
    assert owner.named(project_db) is None


def test_the_setup_lead_road_answers_a_missing_configuration_as_the_base_does(
    waiting: Database,  # noqa: F811  (the fixture imported from test_setup_lead)
    tmp_path: Path,
) -> None:
    """#1632 round 2: the new refusal sits behind the configuration check: with the lead pending and no seed configuration, the reserved name
    answers `conflict` 409, as the base does."""
    from crewhub_loops.domain.setup_lead import choose_lead
    from owner_id import OWNER_ID

    with pytest.raises(ApiError) as refused:
        choose_lead(
            waiting,
            None,
            actor_id=OWNER_ID,
            owner_user_id=OWNER_ID,
            name=OWNER_UNSET,
            session="main",
            config_dir=tmp_path / "none",
        )
    assert _code(refused)[:2] == ("conflict", 409)


def test_the_owner_session_check_acts_only_for_an_id_that_can_never_own_and_behind_the_origin() -> (
    None
):
    """#1632 round 2: `auth/deps.py` lets ONLY the reserved reason act, behind the Origin check. A demoted owner (still a session of the owner's id)
    gets the base's answers: `origin_required` without an Origin, and through the check with one (the domain then answers, as on the base)."""
    from crewhub_loops.auth.deps import require_owner_session

    db = _fresh()
    _admin(db, OWNER_UNSET)
    _admin(db, "ada")
    with db.write() as conn:
        conn.execute(
            "UPDATE users SET role = 'member' WHERE principal_id = 'ada'"
        )  # demoted by the host tool; the session lives on

    def call(owner_id: str, who: str, origin: bool) -> object:
        state = SimpleNamespace(db=db, settings=SimpleNamespace(owner_user_id=owner_id))
        request = SimpleNamespace(
            app=SimpleNamespace(state=SimpleNamespace(chl=state)),
            headers={"origin": "http://x"} if origin else {},
        )
        principal = Principal(
            id=who,
            kind="user",
            display_name="x",
            via="session",
            role="member" if who == "ada" else "admin",
        )
        try:
            return require_owner_session(request, principal)  # type: ignore[arg-type]
        except ApiError as error:
            return (error.code, error.status)

    assert call("ada", "ada", origin=False) == ("origin_required", 403)
    assert isinstance(
        call("ada", "ada", origin=True), Principal
    )  # the base's road: the domain decides next
    assert call(OWNER_UNSET, OWNER_UNSET, origin=False) == (
        "origin_required",
        403,
    )  # the base's first answer stays first
    assert call(OWNER_UNSET, OWNER_UNSET, origin=True) == ("owner_only", 403)


def test_a_server_naming_no_owner_with_the_value_typed_reaches_the_stores_last_refusal() -> None:
    db = _fresh()
    token, _ = st.issue(db)
    with pytest.raises(ApiError) as refused:
        SetupService(AuthService(db), owner_user_id=OWNER_UNSET).create_admin(
            token, OWNER_UNSET, "X", PASSWORD, user_agent=None
        )
    assert _code(refused) == (
        "validation_error",
        400,
        None,
    )  # the id check's word, not the server-road sentence
    assert (
        db.conn.execute("SELECT count(*) FROM principals WHERE id = ?", (OWNER_UNSET,)).fetchone()[
            0
        ]
        == 0
    )


# -- The coordinator's invariant (ii), #1632 round 3: an input or a caller that CARRIES the reserved value is always REFUSED, never accepted and
# never the owner. WHICH word is not fixed for that value, so these rows assert a refusal, that nothing was made and that nobody is the owner,
# never the word. One row per road that can make a principal; no road can make one with the value on this head. ----------------------------------


def _nothing_made_and_no_owner(db: Database) -> None:
    assert (
        db.conn.execute("SELECT count(*) FROM principals WHERE id = ?", (OWNER_UNSET,)).fetchone()[
            0
        ]
        == 0
    )
    assert owner_problem(db, OWNER_UNSET) is not None  # nobody is the owner under this id


def _config_with_an_agent_named_the_value(tmp_path: Path) -> Path:
    import shutil

    folder = tmp_path / "config" / "generic"
    shutil.copytree(Path(__file__).resolve().parents[3] / "config" / "generic", folder)
    agents = folder / "agents.yaml"
    agents.write_text(agents.read_text().replace("name: team-probe", f"name: {OWNER_UNSET}"))
    return folder


def test_ii_the_browser_setup_cannot_make_it() -> None:
    db = _fresh()
    token, _ = st.issue(db)
    with pytest.raises(ApiError) as refused:
        SetupService(AuthService(db), owner_user_id=None).create_admin(
            token, OWNER_UNSET, "X", PASSWORD, user_agent=None
        )
    assert 400 <= refused.value.status < 500
    _nothing_made_and_no_owner(db)


@pytest.mark.parametrize("road", ["the host tool", "the API, by the owner"])
def test_ii_the_users_road_cannot_make_it(road: str) -> None:
    from crewhub_loops.auth.service import Acting

    db = _fresh()
    _admin(db, "ada")
    acting = HOST if road == "the host tool" else Acting(actor_id="ada", owner_user_id="ada")
    with pytest.raises(ApiError) as refused:
        AuthService(db).create_user(OWNER_UNSET, "X", "admin", None, acting=acting)
    assert 400 <= refused.value.status < 500
    _nothing_made_and_no_owner(db)


def test_ii_the_seed_cannot_make_it_as_a_user_or_an_agent(tmp_path: Path) -> None:
    from crewhub_loops.seed.config_loader import load_config, load_users

    users = tmp_path / "users"
    users.mkdir()
    (users / "users.yaml").write_text(
        f"users:\n  - {{ id: {OWNER_UNSET}, displayName: X, role: admin }}\n"
    )
    with pytest.raises(ConfigError):
        load_users(users)
    with pytest.raises(ConfigError):
        load_config(_config_with_an_agent_named_the_value(tmp_path))


def test_ii_the_importer_cannot_make_it(tmp_path: Path) -> None:
    from crewhub_loops.seed.importer import import_missing

    db = _fresh()
    with pytest.raises(ConfigError):
        import_missing(db, _config_with_an_agent_named_the_value(tmp_path))
    _nothing_made_and_no_owner(db)


def test_ii_agent_creation_cannot_make_it() -> None:
    db = _fresh()
    with pytest.raises(ApiError) as refused, write_tx(db, None) as tx:
        create_agent_rows(
            tx, actor_id="system", name=OWNER_UNSET, display_name="x", herdr_session="s"
        )
    assert 400 <= refused.value.status < 500
    _nothing_made_and_no_owner(db)


def test_ii_the_lead_roads_cannot_make_it(waiting: Database) -> None:  # noqa: F811  (the fixture imported from test_setup_lead)
    with pytest.raises(ConfigError):
        check_lead_name(OWNER_UNSET, "ada")  # CHL_LEAD_NAME, at start
    with pytest.raises(ApiError) as refused:
        choose(waiting, lead=OWNER_UNSET)  # the setup-lead request
    assert 400 <= refused.value.status < 500
    _nothing_made_and_no_owner(
        waiting
    )  # `lead new` makes its agent through `create_agent_rows` (the row above)
