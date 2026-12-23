"""CL-329: an agent whose tool says its login expired is `needs login`.

Recognition is the lane watch's (`config/lane-signals.yaml`, rule `login_expired`: a FIXED list of
the tools' own lines; nothing else is a login problem). The ingest (`lanes.py`) calls `note` with
what each observation showed. While an agent has an open row:
  * postman does not claim its deliveries (`deliveries.list_deliveries`): they stay `pending`, in
    order, and go out once the row clears;
  * the web shows ONE notice for all such agents (`GET /api/needs-login`) and, after a clear, one
    "is back" line for `BACK_WINDOW_S`.
Nothing secret is read or stored: the agent's name, when it was first seen, when it cleared and
how many deliveries were waiting then."""

from typing import Any

from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.tx import Tx
from crewhub_loops.timeutil import iso_after, now_iso, parse_iso

RULE = "login_expired"
BACK_WINDOW_S = 600  # the "is back" line is shown this long, once


def note(
    tx: Tx,
    agent_id: str,
    *,
    signal_kind: str | None,
    signal_rule: str | None,
    read: bool,
    status: str,
) -> None:
    """One observation of `agent_id`'s lane. A login line opens the episode (first sighting =
    `since`); a READ of the screen without it, or the lane working again, closes it. An observation
    that did not read the screen changes nothing."""
    if tx.query_one("SELECT 1 FROM agents WHERE principal_id = ?", (agent_id,)) is None:
        return
    open_row = tx.query_one(
        "SELECT id FROM agent_login_state WHERE agent_id = ? AND cleared_at IS NULL", (agent_id,)
    )
    if signal_kind == "error" and signal_rule == RULE:
        if open_row is None:
            tx.execute(
                "INSERT INTO agent_login_state (agent_id, since) VALUES (?, ?)",
                (agent_id, now_iso()),
            )
        return
    if open_row is not None and (read or status == "working"):
        held = tx.query_one(
            "SELECT count(*) AS n FROM deliveries WHERE recipient_id = ? AND state = 'pending'"
            " AND seen_at IS NULL",
            (agent_id,),
        )
        tx.execute(
            "UPDATE agent_login_state SET cleared_at = ?, held = ? WHERE id = ?",
            (now_iso(), 0 if held is None else int(held["n"]), open_row["id"]),
        )


HOLD_SQL = "recipient_id NOT IN (SELECT agent_id FROM agent_login_state WHERE cleared_at IS NULL)"


def waiting_since(reader: Reader) -> dict[str, str]:
    """{agent id: since} of every agent in `needs login` now."""
    return {
        str(r["agent_id"]): str(r["since"])
        for r in reader.query(
            "SELECT agent_id, since FROM agent_login_state WHERE cleared_at IS NULL"
        )
    }


def back_until(reader: Reader, agent_id: str) -> str | None:
    """Until when `notice` says that this agent is back, with the number that waited then."""
    row = reader.query_one(
        "SELECT max(cleared_at) AS at FROM agent_login_state"
        " WHERE agent_id = ? AND cleared_at >= ?",
        (agent_id, iso_after(-BACK_WINDOW_S)),
    )
    at = row and row["at"]
    return iso_after(BACK_WINDOW_S, base=parse_iso(at)) if at else None


def notice(reader: Reader) -> dict[str, Any]:
    """What the owner sees: who needs a login now (name, since) and who came back in the last
    `BACK_WINDOW_S` (name, when, how many held messages were waiting)."""
    back = reader.query(
        "SELECT agent_id, cleared_at, held FROM agent_login_state WHERE cleared_at IS NOT NULL"
        " AND cleared_at >= ? ORDER BY cleared_at",
        (iso_after(-BACK_WINDOW_S),),
    )
    return {
        "needsLogin": [{"agent": a, "since": s} for a, s in sorted(waiting_since(reader).items())],
        "back": [
            {"agent": str(r["agent_id"]), "at": str(r["cleared_at"]), "held": int(r["held"])}
            for r in back
        ],
    }
