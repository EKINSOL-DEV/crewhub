"""CL-854: a status of a plugin: a word ON TOP of a ticket's own status, which it never changes.

- A plugin declares its words in `plugin.json` (`statuses`), each on one built-in status. The start
  hands them over (`declare`); a plugin itself can set or clear nothing here.
- `ticket_plugin_status` holds the word that was chosen last. It COUNTS only while the ticket has
  the status the word belongs to, has not changed its status since, and is not rejected, and while
  the plugin is loaded, on in the project and still declares the word. So every other move ends it
  without knowing of it, and a plugin that is off or gone leaves the ticket where it stood.
- Who may: with a move, whoever may make that move. Without one (another word, or none, on the
  same status): the right to set that status and `ticket.set_fields`, not the one on the order."""

import sqlite3
from collections.abc import Iterable, Mapping
from weakref import WeakKeyDictionary

from crewhub_loops.api.errors import ApiError
from crewhub_loops.contracts.plugins import PluginManifest, PluginStatus
from crewhub_loops.contracts.tickets import PluginStatusOut
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import role_asks, status_rules
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.tx import Tx
from crewhub_loops.timeutil import now_iso

KEEP = "__keep__"  # a move that says nothing about the word
Words = Mapping[str, PluginStatus]  # by full name: `<plugin>:<id>`

_declared: WeakKeyDictionary[object, Words] = WeakKeyDictionary()

# Every condition but the word itself, which stands in the manifest and not in the database.
_COUNTS = (
    "FROM ticket_plugin_status s JOIN tickets st ON st.id = s.ticket_id"
    " JOIN project_plugins pp ON pp.project_id = st.project_id AND pp.plugin_id = s.plugin_id"
    " WHERE pp.enabled = 1 AND s.since = st.status_changed_at AND st.resolution IS NULL"
)


def declare(db: Database, manifests: Iterable[PluginManifest]) -> None:
    """The words of the plugins that run here. Only the start calls it."""
    _declared[db] = {f"{m.id}:{word.id}": word for m in manifests for word in m.statuses}


def words_of(reader: Reader) -> Words:
    """None inside a read window or a write: those are asked with the words of their database."""
    return _declared.get(reader, {})


def _shown(row: sqlite3.Row | None, words: Words) -> PluginStatusOut | None:
    if row is None:
        return None
    name = f"{row['plugin_id']}:{row['status_id']}"
    word = words.get(name)
    if word is None or word.on != row["status"]:
        return None
    return PluginStatusOut(id=name, title=word.title, color=word.color)


def by_ticket(reader: Reader, ids: list[str]) -> dict[str, PluginStatusOut]:
    """The word of each of these tickets that has one that counts (one query, or none)."""
    words = words_of(reader)
    if not words or not ids:
        return {}
    marks = ", ".join("?" for _ in ids)
    rows = reader.query(
        f"SELECT s.*, st.status {_COUNTS} AND s.ticket_id IN ({marks})",  # noqa: S608
        tuple(ids),
    )
    found = {str(r["ticket_id"]): _shown(r, words) for r in rows}
    return {tid: word for tid, word in found.items() if word is not None}


def filter_clause(reader: Reader, names: Iterable[str]) -> tuple[str, list[str]]:
    """Tickets with one of these words (any of), and its values; `{ticket_id}` is the column of the
    outer query. A name nobody declares fits no ticket."""
    words = words_of(reader)
    parts: list[str] = []
    params: list[str] = []
    for name in dict.fromkeys(names):
        if (word := words.get(name)) is not None:
            parts.append("(s.plugin_id = ? AND s.status_id = ? AND st.status = ?)")
            params += [*name.split(":"), word.on]
    if not parts:
        return "0", []
    either = " OR ".join(parts)
    clause = f"EXISTS (SELECT 1 {_COUNTS} AND s.ticket_id = {{ticket_id}} AND ({either}))"  # noqa: S608
    return clause, params


def current(tx: Tx, words: Words, ticket_id: str) -> PluginStatusOut | None:
    row = tx.query_one(f"SELECT s.*, st.status {_COUNTS} AND s.ticket_id = ?", (ticket_id,))  # noqa: S608
    return _shown(row, words)


def _choose(tx: Tx, words: Words, name: str, ticket: sqlite3.Row) -> PluginStatusOut:
    on_here = {
        str(r["plugin_id"])
        for r in tx.query(
            "SELECT plugin_id FROM project_plugins WHERE project_id = ? AND enabled = 1",
            (ticket["project_id"],),
        )
    }
    here = {n: word for n, word in words.items() if n.split(":")[0] in on_here}
    word = here.get(name)
    if word is None:
        raise ApiError(
            "validation_error",
            "This project has no such status of a plugin. It has: "
            + (", ".join(sorted(here)) or "none"),
            {"field": "pluginStatus", "choices": sorted(here)},
        )
    if word.on != ticket["status"] or ticket["resolution"] is not None:
        raise ApiError(
            "validation_error",
            "That status of a plugin belongs to another status of the ticket",
            {"field": "pluginStatus", "status": word.on},
        )
    return PluginStatusOut(id=name, title=word.title, color=word.color)


def require_change(tx: Tx, actor_id: str, ticket: sqlite3.Row) -> None:
    """A word on the status the ticket has already: the right to set that status, and the right on
    the fields. Not the right on the order of the column: the ticket keeps its place."""
    status_rules.require_word(tx, actor_id, ticket)
    on = ("ticket", str(ticket["id"]))
    role_asks.ask(tx, actor_id, "ticket.set_fields", str(ticket["project_id"]), on=on)


def follow_move(
    tx: Tx,
    words: Words,
    actor_id: str,
    before: tuple[sqlite3.Row, PluginStatusOut | None],
    ticket: sqlite3.Row,
    name: str | None,
    *,
    asked: bool = False,
) -> None:
    """After the move, in its transaction, so a refusal takes the move back too. `before`: the
    ticket and its word as they were; `name`: the word asked for, None for no word; `asked`: the
    caller asked `require_change` already."""
    stood, had = before
    tid = str(ticket["id"])
    moved = stood["status_changed_at"] != ticket["status_changed_at"]
    now_has = None if moved else had
    kept = None  # a word nobody sees now, because its plugin is off or gone: it can come back
    if now_has is None:
        kept = tx.query_one(
            "SELECT plugin_id, status_id FROM ticket_plugin_status"
            " WHERE ticket_id = ? AND since = ?",
            (tid, ticket["status_changed_at"]),
        )
    if name is None and now_has is None and kept is None:
        return
    chosen = None if name is None else _choose(tx, words, name, ticket)
    if chosen is not None and now_has is not None and chosen.id == now_has.id:
        return
    if not moved and not asked:
        require_change(tx, actor_id, stood)
    if chosen is None:
        tx.execute("DELETE FROM ticket_plugin_status WHERE ticket_id = ?", (tid,))
    else:
        plugin_id, status_id = chosen.id.split(":")
        tx.execute(
            "INSERT INTO ticket_plugin_status"
            " (ticket_id, plugin_id, status_id, since, set_by, set_at) VALUES (?, ?, ?, ?, ?, ?)"
            " ON CONFLICT (ticket_id) DO UPDATE SET plugin_id = excluded.plugin_id,"
            " status_id = excluded.status_id, since = excluded.since, set_by = excluded.set_by,"
            " set_at = excluded.set_at",
            (tid, plugin_id, status_id, ticket["status_changed_at"], actor_id, now_iso()),
        )
    was = None if now_has is None else now_has.title  # the words as they read today
    if chosen is None and kept is not None:
        was = f"{kept['plugin_id']}:{kept['status_id']}"
    tx.add_history(
        tid,
        actor_id,
        "plugin_status",
        was,
        None if chosen is None else chosen.title,
    )
