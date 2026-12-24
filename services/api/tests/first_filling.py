"""The first filling of the project roles in a test world: the owner is signed in and says why."""

from pathlib import Path

from crewhub_loops.api.state import AppState
from crewhub_loops.auth.deps import Principal
from crewhub_loops.domain import project_access_seed


class Copy:
    """In the place of the real copy (`test_filling_copy.py` makes that one)."""

    def __init__(self) -> None:
        self.kept: list[str] = []

    def make(self) -> str:
        self.kept.append("before-roles.db")
        return self.kept[-1]

    def take_back(self) -> None:
        self.kept.clear()


class NamedCopy(Copy):
    """For the route, in the place of `CopyBefore`: a test world in memory has no file to copy."""

    made: Path | None = None

    def __init__(self, *_: Path) -> None:
        super().__init__()

    def make(self) -> str:
        self.made = Path("backup") / super().make()
        return self.made.name


SESSION, REASON = "own-browser", "The roles start here"


def sign_in(app: AppState, who: str, *, until: str = "2999-01-01T00:00:00Z") -> None:
    with app.db.exclusive("a test world: a browser session") as conn:
        conn.execute(
            "INSERT OR REPLACE INTO sessions (token_hash,user_id,created_at,last_seen_at,expires_at)"
            " VALUES (?,?,'t','t',?)",
            (SESSION, who, until),
        )


def seed(
    app: AppState,
    caller: Principal,
    *,
    expected_version: str,
    copy: project_access_seed.Copy | None = None,
) -> str:
    sign_in(app, caller.id)
    return project_access_seed.seed(
        app,
        caller,
        session=SESSION,
        reason=REASON,
        expected_version=expected_version,
        copy=copy or Copy(),
    )
