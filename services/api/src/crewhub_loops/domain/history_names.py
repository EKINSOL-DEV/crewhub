"""The name of an agent in a history (CL-949).

A line keeps the fixed name of who did it, and nobody keeps an old shown name. The audit does say
when an agent was made and when its shown name was changed. So the shown name of today stands in a
line only when the audit proves that it was the name of then; in every other case (changed later, or
not known since when) the fixed name stands there alone. Never a guess."""

from collections.abc import Collection
from typing import NamedTuple

from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.identity_migration import MAX_ALIAS_CHAIN
from crewhub_loops.domain.request_words import one_short_line


class NameThen(NamedTuple):
    shown: str  # the fixed name itself when the shown name of then is not known
    now: str | None  # the fixed name of today, when the agent got another one


class NamesThen:
    """For the agents among `ids`, read once for a whole page."""

    def __init__(self, reader: Reader, ids: Collection[str]) -> None:
        wanted = tuple(sorted(set(ids)))
        marks = ", ".join("?" for _ in wanted)
        rows = reader.query(
            "SELECT p.id, p.display_name, a.successor_id FROM principals p"  # noqa: S608
            f" JOIN agents a ON a.principal_id = p.id WHERE p.id IN ({marks})",
            wanted,
        )
        self._shown = {str(r["id"]): one_short_line(r["display_name"]) for r in rows}
        self._now = {
            str(r["id"]): _last(reader, str(r["successor_id"])) if r["successor_id"] else None
            for r in rows
        }
        self._since = {
            str(r["target_id"]): str(r["since"])
            for r in reader.query(
                "SELECT target_id, max(ts) AS since FROM audit_entries"  # noqa: S608
                f" WHERE target_id IN ({marks}) AND (action = 'agents.create'"
                " OR (action = 'agents.patch' AND EXISTS (SELECT 1 FROM"
                " json_each(evidence, '$.changed') WHERE value = 'display_name')))"
                " GROUP BY target_id",
                wanted,
            )
        }

    def at(self, principal_id: str, ts: str) -> NameThen | None:
        """None: not an agent."""
        if principal_id not in self._shown:
            return None
        since = self._since.get(principal_id)
        known = since is not None and since < ts
        return NameThen(
            self._shown[principal_id] if known else principal_id, self._now[principal_id]
        )


def _last(reader: Reader, agent: str) -> str:
    """The end of a row of new names, switched off or not: so somebody can still find the agent."""
    for _ in range(MAX_ALIAS_CHAIN):
        row = reader.query_one("SELECT successor_id FROM agents WHERE principal_id = ?", (agent,))
        if row is None or row["successor_id"] is None:
            break
        agent = str(row["successor_id"])
    return agent
