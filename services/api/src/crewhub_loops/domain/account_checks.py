"""CL-330: what the machine says about each claude account folder (see migration 067): signed in or
not, and a short fingerprint of the organisation it is signed in to. The fingerprint is the ONLY
identity kept (never the organisation's id or name, a token or an e-mail). Whoever may READ the
account inventory (a human admin, or the crewhub lead's admin key) records one check per account
(`crewhub accounts check`); the inventory returns them with the accounts. Two accounts signed in
with the same fingerprint are the same organisation (`same_as`)."""

import re
from typing import Any

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.timeutil import now_iso

STATES = ("signed_in", "signed_out", "folder_missing", "unknown")
_KEY_RE = re.compile(r"[0-9a-f]{12}")


def record_check(
    db: Any,
    bus: Bus | None,
    *,
    actor: Any,
    account_id: int,
    state: str,
    org_key: str | None,
) -> dict[str, Any]:
    """Store the latest check of account `account_id`. The route decides who (the right to read the
    account inventory: `require_admin_or_lead`); a terminal login is refused here too."""
    if getattr(actor, "kind", None) == "pairing":
        raise ApiError("forbidden", "A terminal login opens its own routes only", status=403)
    if state not in STATES:
        raise ApiError("validation_error", "Invalid state", {"field": "state", "reason": "value"})
    if state == "signed_in":
        if org_key is None or _KEY_RE.fullmatch(org_key) is None:
            raise ApiError(
                "validation_error", "Invalid fingerprint", {"field": "orgKey", "reason": "format"}
            )
    elif org_key is not None:
        raise ApiError(
            "validation_error",
            "A fingerprint only with signed_in",
            {"field": "orgKey", "reason": "state"},
        )
    with write_tx(db, bus) as tx:
        if not tx.query_one("SELECT 1 FROM claude_accounts WHERE id = ?", (account_id,)):
            raise ApiError("not_found", "there is no claude account with that number", status=404)
        at = now_iso()
        tx.execute(
            "INSERT INTO claude_account_checks (account_id, state, org_key, checked_at, checked_by)"
            " VALUES (?, ?, ?, ?, ?) ON CONFLICT(account_id) DO UPDATE SET state = excluded.state,"
            " org_key = excluded.org_key, checked_at = excluded.checked_at,"
            " checked_by = excluded.checked_by",
            (account_id, state, org_key, at, actor.id),
        )
    return {"accountId": account_id, "state": state, "checkedAt": at}


def checks(reader: Reader) -> dict[int, dict[str, Any]]:
    """The latest check of every account that has one, with `sameAs`: the other accounts that are
    signed in to the same organisation. The fingerprint itself is not returned."""
    rows = reader.query("SELECT * FROM claude_account_checks ORDER BY account_id")
    by_key: dict[str, list[int]] = {}
    for row in rows:
        if row["state"] == "signed_in" and row["org_key"]:
            by_key.setdefault(str(row["org_key"]), []).append(int(row["account_id"]))
    out: dict[int, dict[str, Any]] = {}
    for row in rows:
        ident = int(row["account_id"])
        same = (
            [a for a in by_key.get(str(row["org_key"]), []) if a != ident]
            if row["state"] == "signed_in"
            else []
        )
        out[ident] = {"state": row["state"], "checkedAt": row["checked_at"], "sameAs": same}
    return out
