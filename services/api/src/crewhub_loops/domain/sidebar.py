"""Sidebar favourites and order (CL-16): per-user, kept on the server so every device agrees."""

from crewhub_loops.api.errors import ApiError
from crewhub_loops.contracts.sidebar import PutSidebarRequest, SidebarItem, SidebarPrefs
from crewhub_loops.db.connection import Database
from crewhub_loops.domain.projects import INBOX_SLUG
from crewhub_loops.domain.tx import write_tx


def get_prefs(db: Database, user_id: str) -> SidebarPrefs:
    with db.lock:
        rows = db.conn.execute(
            "SELECT p.project_id, p.favorite FROM user_project_prefs p"
            " JOIN projects j ON j.id = p.project_id"
            " WHERE p.user_id = ? AND j.archived_at IS NULL ORDER BY p.position",
            (user_id,),
        ).fetchall()
    return SidebarPrefs(
        items=[
            SidebarItem(project_id=str(r["project_id"]), favorite=bool(r["favorite"])) for r in rows
        ]
    )


def put_prefs(db: Database, user_id: str, body: PutSidebarRequest) -> SidebarPrefs:
    ids = [i.project_id for i in body.items]
    if len(set(ids)) != len(ids):
        raise ApiError("validation_error", "A project appears twice")
    with write_tx(db) as tx:
        known = {
            str(r["id"]): str(r["slug"])
            for r in tx.query("SELECT id, slug FROM projects WHERE archived_at IS NULL")
        }
        for project_id in ids:
            if project_id not in known:
                raise ApiError("validation_error", f"Unknown project: {project_id}")
            if known[project_id] == INBOX_SLUG:
                raise ApiError("validation_error", "The Inbox cannot be ordered or favourited")
        tx.execute("DELETE FROM user_project_prefs WHERE user_id = ?", (user_id,))
        for position, item in enumerate(body.items):
            tx.execute(
                "INSERT INTO user_project_prefs (user_id, project_id, favorite, position)"
                " VALUES (?, ?, ?, ?)",
                (user_id, item.project_id, int(item.favorite), position),
            )
    return get_prefs(db, user_id)
