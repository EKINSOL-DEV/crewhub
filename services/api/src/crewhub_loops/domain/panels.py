"""Folded cards of the ticket page's side column (CL-525): per person, kept on the server.

A panel key is one of the core cards (`CORE_PANELS`) or `plugin:<plugin id>:<card id>` of a plugin
card that is installed. A person has at most one row per key, so the table is bounded by the cards
that exist."""

from crewhub_loops.api.errors import ApiError
from crewhub_loops.contracts.panels import PanelPrefs
from crewhub_loops.db.connection import Database
from crewhub_loops.domain.tx import write_tx

CORE_PANELS = frozenset({"ticket.latest", "ticket.connections", "ticket.props"})


def check_panel(panel: str, plugin_cards: set[tuple[str, str]]) -> None:
    """`plugin_cards`: the (plugin id, card id) pairs of the installed plugins."""
    if panel in CORE_PANELS:
        return
    parts = panel.split(":")
    if len(parts) == 3 and parts[0] == "plugin" and (parts[1], parts[2]) in plugin_cards:
        return
    raise ApiError("validation_error", f"Unknown panel: {panel[:64]}")


def get_prefs(db: Database, user_id: str) -> PanelPrefs:
    with db.lock:
        rows = db.conn.execute(
            "SELECT panel, folded FROM user_panel_prefs WHERE user_id = ?", (user_id,)
        ).fetchall()
    return PanelPrefs(panels={str(r["panel"]): bool(r["folded"]) for r in rows})


def put_pref(db: Database, user_id: str, panel: str, folded: bool) -> PanelPrefs:
    with write_tx(db) as tx:
        tx.execute(
            "INSERT INTO user_panel_prefs (user_id, panel, folded) VALUES (?, ?, ?)"
            " ON CONFLICT (user_id, panel) DO UPDATE SET folded = excluded.folded",
            (user_id, panel, int(folded)),
        )
    return get_prefs(db, user_id)
