"""The first filling of the project roles in a test world: the owner is signed in and says why."""

from crewhub_loops.api.state import AppState
from crewhub_loops.auth.deps import Principal
from crewhub_loops.domain import project_access_seed

SESSION, REASON = "own-browser", "The roles start here"


def sign_in(app: AppState, who: str, *, until: str = "2999-01-01T00:00:00Z") -> None:
    with app.db.exclusive("a test world: a browser session") as conn:
        conn.execute(
            "INSERT OR REPLACE INTO sessions (token_hash,user_id,created_at,last_seen_at,expires_at)"
            " VALUES (?,?,'t','t',?)",
            (SESSION, who, until),
        )


def seed(app: AppState, caller: Principal, *, expected_version: str) -> str:
    sign_in(app, caller.id)
    return project_access_seed.seed(
        app, caller, session=SESSION, reason=REASON, expected_version=expected_version
    )
