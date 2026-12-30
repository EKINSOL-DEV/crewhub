"""Single-use, exact request delegations. Message text is evidence, never executable input."""

import hashlib
import json
import re
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, ParamSpec, TypeVar, cast
from weakref import WeakKeyDictionary

from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.deps import Principal
from crewhub_loops.db.connection import Database, delegated_in_flight
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.tx import Tx
from crewhub_loops.domain.write_journal import net_changes
from crewhub_loops.ids import new_id
from crewhub_loops.timeutil import now_iso, parse_iso, to_iso, utcnow

CLICK_ACTIONS = frozenset(
    {
        "rights.grant",
        "rights.revoke",
        "projects.archive",
        "features.set",
    }
)
NEVER_ACTIONS = frozenset(
    {
        "cross_kind",  # AG7c: the owner's own act, never a lead's or a delegation's
        "done",
        "tickets.done",
        "keys.read",
        "keys.register",
        "keys.revoke",
        "users.update",
        "release.publish",
        "release.withdraw",
        "release.delete",
        "tickets.release",
        "automations.create",  # CL-312: written by a person's own session, never delegated
        "automations.update",
        "automations.delete",
        "automations.switch",
        "automations.layout",  # CL-496 S1: an admin's own session saves it, never delegated
        "automations.open",  # CL-312 S5: a person opens or declines a proposal, never delegated
        "automations.decline",
        "automations.dismiss_missed",  # CL-860: an admin takes a missed event off the list
        "scheduled_tasks.create",  # CL-497: a person's own save, never delegated
        "scheduled_tasks.update",
        "scheduled_tasks.delete",
        "scheduled_tasks.switch",
        "scheduled_tasks.open",  # CL-497 S3: an admin opens or declines a proposal, never delegated
        "scheduled_tasks.decline",
        "desktop.assistant_setup",  # CL-350 S1: the owner's click in the app, never delegated
        "desktop.trust_terminal",  # CL-350 S3: the same, for opening Terminal on the trust step
        "desktop.lead_create",  # CL-421: the owner's click in the wizard, never delegated
        "rules.set",  # CL-115: a rule loosens reviews and gates: a person writes it, never a lead
        "rules.override",
    }
)
OWNER_ACTIONS = CLICK_ACTIONS | {
    "rights.list",
}
# CL-737: actions the product no longer has (remote work sessions were removed on 15 November
# 2026). No delegated write is registered for them. A stored request of one is never shown to
# the owner, its confirm and its decline are refused as ended (a decline would also post a line
# naming it to the lead), and `verify` refuses it: it simply lapses.
RETIRED_ACTIONS = frozenset({"remotes.add", "remotes.remove"})


@dataclass(frozen=True)
class VerifiedDelegation:
    id: str
    actor_id: str
    user_id: str
    message_id: str
    payload_hash: str
    revision: int | None


def _owner_in_force(tx: Any, owner_user_id: str) -> bool:
    """CL-752: the one owner check (`owner_problem`), and ONLY its new reason acts: a message or a
    request of an id that can never be an owner (`reserved`) does not count as the owner's. Every
    other state keeps the base's answers (an enabled-admin check runs before each caller)."""
    from crewhub_loops.domain.agent_validation import owner_problem

    return owner_problem(tx, owner_user_id) != "reserved"


def payload_hash(payload: dict[str, Any]) -> str:
    from crewhub_loops.domain.agent_validation import key_like

    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    if key_like(encoded):
        raise ApiError("validation_error", "Request contains key-like data")
    return hashlib.sha256(encoded.encode()).hexdigest()


def _message(
    tx: Tx, message_id: str, actor_id: str, owner_user_id: str, action: str
) -> sqlite3.Row:
    from crewhub_loops.domain.agent_access import is_human_admin

    row = tx.query_one(
        "SELECT m.*, t.agent_id FROM dm_messages m JOIN dm_threads t ON t.id = m.thread_id"
        " WHERE m.id = ?",
        (message_id,),
    )
    if row is None or row["agent_id"] != actor_id or not is_human_admin(tx, row["author_id"]):
        raise ApiError(
            "delegation_invalid",
            "An enabled admin's message in the lead thread is required",
            status=403,
        )
    if action in OWNER_ACTIONS and (
        row["author_id"] != owner_user_id or not _owner_in_force(tx, owner_user_id)
    ):  # CL-752: the one owner check
        raise ApiError("owner_only", "The owner's message is required", status=403)
    stamp = parse_iso(row["created_at"])
    if stamp > utcnow() or utcnow() - stamp > timedelta(hours=24):
        raise ApiError("delegation_expired", "The request message has expired", status=403)
    return row


# Protect system principals and legacy agent names for backward compatibility.
# Regardless of name, `is_protected` also protects the crewhub lead, the coordinator
# and any agent whose owner has set `agents.protected` (migration 112).
PROTECTED_NAMES = frozenset({"g-man", "gman", "omarchy", "postman", "team-probe"})
# CL-491.2 PR-2c: protected by role or by flag (the columns only, never a name)
_BY_ROLE_OR_FLAG = (
    "SELECT 1 FROM agents WHERE principal_id = ?"
    " AND (is_crewhub_lead = 1 OR is_coordinator = 1 OR protected = 1)"
)


def target_names(tx: Reader, target: str) -> set[str]:
    names = {target}
    for row in tx.query(
        "SELECT agent_id, name FROM agent_lanes WHERE id = ? OR agent_id = ? OR name = ?",
        (target, target, target),
    ):
        names.update((row["agent_id"], row["name"]))
    right = tx.query_one("SELECT agent_id FROM agent_rights WHERE id = ?", (target,))
    if right:
        names.add(right["agent_id"])
    return names


def affected_agents(tx: Tx, target: str) -> set[str]:
    """Resolve direct and indirect targets from current rows, never from a cached membership."""
    return {
        name
        for name in target_names(tx, target)
        if name in PROTECTED_NAMES
        or tx.query_one("SELECT 1 FROM agents WHERE principal_id = ?", (name,))
    }


def _successor_of_protected(tx: Reader, target: str) -> bool:
    """A rename keeps the protection: the successor of a protected name or of an agent protected
    by its role or flag (down the chain) is too."""
    marks = ",".join("?" for _ in PROTECTED_NAMES)
    return (
        tx.query_one(
            # S608: only the placeholders are formatted in, every value is bound
            "WITH RECURSIVE chain(id) AS ("  # noqa: S608
            f" SELECT principal_id FROM agents WHERE principal_id IN ({marks})"
            " OR is_crewhub_lead = 1 OR is_coordinator = 1 OR protected = 1"
            " UNION SELECT a.successor_id FROM agents a JOIN chain c ON a.principal_id = c.id"
            " WHERE a.successor_id IS NOT NULL) SELECT 1 FROM chain WHERE id = ?",
            (*sorted(PROTECTED_NAMES), target),
        )
        is not None
    )


def is_protected(tx: Reader, target: str) -> bool:
    return (
        target in PROTECTED_NAMES
        or _successor_of_protected(tx, target)
        or bool(tx.query_one(_BY_ROLE_OR_FLAG, (target,)))
        or bool(target_names(tx, target) & PROTECTED_NAMES)
        or any(tx.query_one(_BY_ROLE_OR_FLAG, (name,)) for name in target_names(tx, target))
    )


def protected_ticket(tx: Tx, target: str, ticket_ref: str | None, owner_user_id: str) -> bool:
    """Every currently affected protected agent needs live owner evidence in the same ticket."""
    protected = {agent for agent in affected_agents(tx, target) if is_protected(tx, agent)}
    if not protected:
        return False
    from crewhub_loops.domain.tickets import get_ticket
    from crewhub_loops.ids import parse_ticket_ref

    error = "Protected targets need an open owner's ticket naming every protected agent"
    if not ticket_ref or parse_ticket_ref(ticket_ref) is None:
        raise ApiError("ticket_required", error, status=403)
    try:
        ticket = get_ticket(tx, ticket_ref)
    except ApiError:
        raise ApiError("ticket_required", error, status=403) from None
    if ticket["status"] == "done" or ticket["closed_at"] or ticket["archived_at"]:
        raise ApiError("ticket_required", error, status=403)
    comments = tx.query(
        "SELECT body_text FROM comments WHERE ticket_id = ? AND author_id = ?"
        " AND kind = 'normal' AND deleted_at IS NULL",
        (ticket["id"], owner_user_id),
    )

    def names_target(text: str, names: set[str]) -> bool:
        return any(
            re.search(r"(?<![a-z0-9-])" + re.escape(name) + r"(?![a-z0-9-])", text.casefold())
            for name in names
        )

    for agent in protected:
        names = target_names(tx, agent)
        owner_target = ticket["created_by"] == owner_user_id and (
            ticket["assignee_id"] in names
            or names_target(ticket["title"] + " " + ticket["body_text"], names)
        )
        if not owner_target and not any(names_target(row["body_text"], names) for row in comments):
            raise ApiError("ticket_required", error, status=403)
    return True


def _require_as_shown(tx: Tx, row: sqlite3.Row) -> None:
    from crewhub_loops.domain.request_cards import only_decline

    reason = only_decline(tx, row)
    if reason is not None:
        raise ApiError(
            "request_outdated",
            "This is not what the owner's card says (any more), so nothing was changed. Ask the"
            " owner again with a new message",
            {"reason": reason},
        )


def bind(
    tx: Tx,
    principal: Principal,
    owner_user_id: str,
    *,
    message_id: str | None,
    action: str,
    target_id: str,
    target_name: str,
    payload: dict[str, Any],
    revision: int | None,
    self_sensitive: bool = False,
    ticket_id: str | None = None,
) -> sqlite3.Row:
    from crewhub_loops.auth.authorize import require_lead

    require_lead(tx, principal, owner_user_id)
    if action in NEVER_ACTIONS:
        raise ApiError("human_only", "This action stays human-only", status=403)
    if self_sensitive and principal.id == target_id:
        raise ApiError(
            "self_change", "Agents never change their own rights or identity controls", status=403
        )
    if not message_id:
        raise ApiError("delegation_invalid", "A request message is required", status=403)
    protected = protected_ticket(tx, target_id, ticket_id, owner_user_id)
    message = _message(tx, message_id, principal.id, owner_user_id, action)
    if protected and (
        message["author_id"] != owner_user_id or not _owner_in_force(tx, owner_user_id)
    ):  # CL-752: the one owner check
        raise ApiError("owner_only", "Protected targets require the owner", status=403)
    digest = payload_hash(payload)
    row = tx.query_one("SELECT * FROM delegations WHERE message_id = ?", (message_id,))
    if row is not None:
        if row["consumed_at"] is not None:
            raise ApiError("delegation_used", "This message has already been used", status=409)
        if (
            row["action"],
            row["target_id"],
            row["payload_hash"],
            row["expected_revision"],
        ) != (action, target_id, digest, revision):
            raise ApiError(
                "delegation_invalid", "The delegation does not match this request", status=403
            )
        if row["declined_at"] is not None:
            raise _ended(tx, row)
        return row
    from crewhub_loops.domain.request_cards import lines_of_now

    # CL-240: EVERY bound request waits for the owner's CLICK (a card in the chat). The old shortcut
    # (the owner's message names the target and holds `create`, `add`, `restart` ... = confirmed at
    # once) is gone: reading words in a message confirms nothing. (`target_name` is no longer read).
    ident = new_id("dg_")
    tx.execute(
        "INSERT INTO delegations (id, message_id, user_id, action, target_id, payload_hash,"
        " expected_revision, expires_at, confirmed_by, confirmed_at, facts) VALUES (?, ?, ?, ?,"
        " ?, ?, ?, ?, ?, ?, ?)",
        (
            ident,
            message_id,
            message["author_id"],
            action,
            target_id,
            digest,
            revision,
            to_iso(parse_iso(message["created_at"]) + timedelta(hours=24)),
            None,
            None,
            lines_of_now(tx, action, payload),
        ),
    )
    row = tx.query_one("SELECT * FROM delegations WHERE id = ?", (ident,))
    assert row is not None
    return row


CONFIRMED_FOR = timedelta(hours=1)


def ends_at(row: sqlite3.Row) -> str:
    """When a request stops being valid, and the ONE place that says so: 24 hours after the message
    (`expires_at`, which the database never lets change) and one hour after the click, whichever
    comes first."""
    until = str(row["expires_at"])
    if row["confirmed_at"] is None:
        return until
    return min(until, to_iso(parse_iso(row["confirmed_at"]) + CONFIRMED_FOR))


def _ended(tx: Tx, row: sqlite3.Row) -> ApiError:
    """Why this request can no longer be carried out, as the line in the chat said it."""
    said = {
        str(line["client_id"]).rpartition("_")[2]
        for line in tx.query(
            "SELECT client_id FROM dm_messages WHERE author_id = 'system' AND thread_id ="
            " (SELECT thread_id FROM dm_messages WHERE id = ?) AND client_id IN (?, ?, ?)",
            (row["message_id"], *(f"cf_{row['id']}_{key}" for key in ("end", "withdrawn", "no"))),
        )
    }
    why = "This request was declined or has ended"  # its line could not be written
    if "no" in said:
        why = "The owner declined this request"
    elif "withdrawn" in said:
        why = "The owner withdrew this request"
    elif "end" in said:
        why = "This request has ended: what it is about was changed since"
    return ApiError("delegation_invalid", f"{why}. Ask again with a new message", status=403)


def verify(
    tx: Tx,
    principal: Principal,
    owner_user_id: str,
    row: sqlite3.Row,
    *,
    require_confirmation: bool = True,
    protected: bool = False,
) -> VerifiedDelegation:
    from crewhub_loops.auth.authorize import require_lead

    require_lead(tx, principal, owner_user_id)
    if row["action"] in RETIRED_ACTIONS:  # CL-737: nothing carries it out
        raise _retired_request()
    _message(tx, row["message_id"], principal.id, owner_user_id, row["action"])
    if row["consumed_at"] is not None:
        raise ApiError("delegation_used", "Delegation already used", status=409)
    if row["declined_at"] is not None:
        raise _ended(tx, row)
    if ends_at(row) <= now_iso():
        raise ApiError(
            "delegation_expired",
            "This request has expired: it counts for 24 hours after the message and for one hour"
            " after the owner's click. Ask again with a new message",
            status=403,
        )
    if require_confirmation and (
        row["confirmed_at"] is None
        or ((protected or is_protected(tx, row["target_id"])) and not row["confirmation_clicked"])
    ):
        raise ApiError(
            "confirmation_required",
            "The owner must confirm the bound request",
            {"delegationId": row["id"]},
            status=409,
        )
    return VerifiedDelegation(
        row["id"],
        principal.id,
        row["user_id"],
        row["message_id"],
        row["payload_hash"],
        row["expected_revision"],
    )


PENDING_TEXT_MAX = 140


def _retired_request() -> ApiError:
    return ApiError("delegation_expired", "This request is no longer offered", status=403)


def confirmed_for_owner(reader: "Reader", owner_user_id: str) -> list[dict[str, Any]]:
    """The confirmed requests that nobody has used yet, each with when it was confirmed and when it
    stops being valid. One whose hour has passed (`overdue`) stays in the list until its 24 hours
    have, so that the owner can still withdraw it."""
    now = now_iso()
    return [
        {**card, "confirmed_at": r["confirmed_at"], "expires_at": end, "overdue": end <= now}
        for r, card in _cards(reader, owner_user_id, confirmed=True)
        for end in (ends_at(r),)
    ]


def pending_for_owner(reader: "Reader", owner_user_id: str) -> list[dict[str, Any]]:
    """The owner's bound requests that wait for a click (CL-240): not confirmed, not declined,
    not used, not expired. For each: the request id, the message it is bound to (the card sits
    next to it), the lead that asks, the action and its target, when it lapses and a short
    excerpt of the owner's own message, and `facts`: the plain lines of the bound body that the
    action's card shows (only a few actions have them; never a key or a command output)."""
    return [card for _, card in _cards(reader, owner_user_id, confirmed=False)]


def _asked(row: sqlite3.Row) -> dict[str, Any] | None:
    """The content a request was made for, as it is stored with its first line."""
    return next((line.get("asked") for line in json.loads(row["facts"] or "[]")), None)


def _cards(
    reader: "Reader", owner_user_id: str, *, confirmed: bool
) -> list[tuple[sqlite3.Row, dict[str, Any]]]:
    from crewhub_loops.domain.request_cards import only_decline, project_of, target_shown
    from crewhub_loops.domain.request_words import one_short_line

    rows = reader.query(
        "SELECT d.id, d.message_id, d.action, d.target_id, d.expires_at, d.facts, m.body_text,"
        " m.created_at AS message_at,"
        " d.expected_revision, d.confirmed_at,"
        " t.agent_id, p.display_name FROM delegations d"
        " JOIN dm_messages m ON m.id = d.message_id JOIN dm_threads t ON t.id = m.thread_id"
        " JOIN principals p ON p.id = t.agent_id"
        " WHERE d.user_id = ? AND (d.confirmed_at IS NOT NULL) = ? AND d.declined_at IS NULL"
        " AND d.consumed_at IS NULL AND d.expires_at > ?"
        " AND d.action NOT IN (SELECT value FROM json_each(?)) ORDER BY d.rowid",
        (owner_user_id, confirmed, now_iso(), json.dumps(sorted(RETIRED_ACTIONS))),
    )
    return [
        (
            r,
            {
                "id": r["id"],
                "message_id": r["message_id"],
                # the agent whose key asked: `bind` takes only a message in its own thread
                "agent": r["agent_id"],
                "agent_name": one_short_line(r["display_name"]),
                "action": r["action"],
                "target": target_shown(
                    reader,
                    r["action"],
                    r["target_id"],
                    _asked(r),
                ),
                "project": project_of(reader, r["action"], _asked(r)),
                "message_at": r["message_at"],
                "expires_at": r["expires_at"],
                "text": " ".join(str(r["body_text"]).split())[:PENDING_TEXT_MAX],
                "facts": None
                if r["facts"] is None
                else [
                    {k: v for k, v in fact.items() if k in ("name", "value", "full")}
                    for fact in json.loads(r["facts"])
                ],
                "only_decline": only_decline(reader, r),
            },
        )
        for r in rows
    ]


def consume(tx: Tx, grant: VerifiedDelegation, action_id: str | None = None) -> None:
    cur = tx.execute(
        "UPDATE delegations SET consumed_at = ?, consumed_by_action = ? WHERE id = ? AND"
        " consumed_at IS NULL",
        (now_iso(), action_id, grant.id),
    )
    if cur.rowcount != 1:
        raise ApiError("delegation_used", "Delegation already used", status=409)


def confirm(
    tx: Tx, ident: str, principal: Principal, owner_user_id: str, *, decline: bool = False
) -> sqlite3.Row:
    from crewhub_loops.domain.agent_access import require_owner

    require_owner(tx, principal.id, owner_user_id)
    row = tx.query_one("SELECT * FROM delegations WHERE id = ?", (ident,))
    if row is None:
        raise ApiError("not_found", "Delegation not found")
    # CL-737: a retired action is neither confirmed nor declined, and no line reaches the lead
    if row["action"] in RETIRED_ACTIONS:
        raise _retired_request()
    if row["consumed_at"] is not None:
        raise ApiError("delegation_used", "Delegation already used", status=409)
    if row["declined_at"] is not None or row["expires_at"] <= now_iso():
        raise ApiError("delegation_expired", "Delegation declined or expired", status=403)
    if not decline and row["confirmation_clicked"]:
        raise ApiError("delegation_used", "This request was already confirmed", status=409)
    if decline:
        tx.execute("UPDATE delegations SET declined_at = ? WHERE id = ?", (now_iso(), ident))
    else:
        _require_as_shown(tx, row)
        tx.execute(
            "UPDATE delegations SET confirmed_at = ?, confirmed_by = ?,"
            " confirmation_clicked = 1 WHERE id = ?",
            (now_iso(), principal.id, ident),
        )
    result = tx.query_one("SELECT * FROM delegations WHERE id = ?", (ident,))
    assert result is not None
    tell_the_lead(tx, result, confirmed=not decline)
    return result


def withdraw(tx: Tx, ident: str, principal: Principal, owner_user_id: str) -> str:
    """The owner takes a confirmed request back: `withdrawn`, also a second time, or `used` or
    `expired` when there is nothing left to take back."""
    from crewhub_loops.domain.agent_access import require_owner

    require_owner(tx, principal.id, owner_user_id)
    row = tx.query_one("SELECT * FROM delegations WHERE id = ?", (ident,))
    if row is None:
        raise ApiError("not_found", "Delegation not found")
    if row["consumed_at"] is not None:
        return "used"
    if row["declined_at"] is not None:
        return "withdrawn"
    if row["expires_at"] <= now_iso() or row["action"] in RETIRED_ACTIONS:
        return "expired"
    tx.execute("UPDATE delegations SET declined_at = ? WHERE id = ?", (now_iso(), ident))
    return "withdrawn"


def withdraw_request(
    db: Database, bus: Any, ident: str, principal: Principal, owner_user_id: str
) -> str:
    """`withdraw` in a transaction of its own, and only then the line to the lead and the history:
    whatever goes wrong with those, the request has ended."""
    from crewhub_loops.domain import audit
    from crewhub_loops.domain.features import require_owner_ready
    from crewhub_loops.domain.request_ends import log, tell
    from crewhub_loops.domain.tx import write_tx

    with write_tx(db, bus) as tx:
        require_owner_ready(tx, owner_user_id)
        row = tx.query_one("SELECT * FROM delegations WHERE id = ?", (ident,))
        outcome = withdraw(tx, ident, principal, owner_user_id)
    if outcome != "withdrawn" or row is None or row["declined_at"] is not None:
        return outcome
    try:
        with write_tx(db, bus) as tx:
            tell(tx, row, "withdrawn", "was withdrawn by the owner")
            audit.record(
                tx,
                actor_id=principal.id,
                action="delegation.decline",
                target_id=row["target_id"],
                outcome="withdrawn",
                evidence={
                    "messageId": row["message_id"],
                    "author": row["user_id"],
                    "payloadHash": row["payload_hash"],
                    "revision": row["expected_revision"],
                },
            )
    except Exception:
        log.exception("the chat or the history could not take the withdrawal of a request")
    return outcome


def line_to_the_lead(tx: Tx, row: sqlite3.Row, key: str, what: str, kept: str = "") -> None:
    """One line of `system` in the lead's chat about a request that ended without being used.
    `kept`: what it would have taken away and still is there; the owner reads this chat too."""
    from crewhub_loops.domain import dm  # noqa: PLC0415 - as in `tell_the_lead`
    from crewhub_loops.textsafe import shown

    message = tx.query_one("SELECT thread_id FROM dm_messages WHERE id = ?", (row["message_id"],))
    if message is None:
        return
    text = (
        f"Your request {row['id']} ({row['action']} on {shown(row['target_id'])}) {what}. Nothing"
        f" was changed by it.{kept} Do not run it again; if it is still needed, ask again with a"
        " new message of the owner."
    )
    dm.notice(tx, str(message["thread_id"]), text, f"cf_{row['id']}_{key}")


def tell_the_lead(tx: Tx, row: sqlite3.Row, *, confirmed: bool) -> None:
    """CL-412: the owner's click only approves (or declines) on the server; the lead that asked
    must run the same command again, and it was not told (the event goes to the owner alone). One
    message of `system` in the lead's thread, delivered like any chat message, says so. It names the
    request, the action and the target and nothing of the payload; it authorises nothing: the
    retry is checked by the server like any other (`verify`: the message, the exact binding, the
    expiry, the single use)."""
    from crewhub_loops.domain import dm  # noqa: PLC0415 - dm imports far more than this module

    message = tx.query_one("SELECT thread_id FROM dm_messages WHERE id = ?", (row["message_id"],))
    if message is None:
        return
    what = f"{row['action']} on {row['target_id']}"
    if confirmed:
        text = (
            f"The owner confirmed your request {row['id']} ({what}). Run the exact same command"
            f" again, once, within one hour, with the same --message"
            f" {row['message_id']}. This message authorises nothing by itself: the server checks"
            " the retry."
        )
    else:
        text = (
            f"The owner declined your request {row['id']} ({what}). Do not run it again; tell the"
            " owner in the chat if you need something else."
        )
    dm.notice(tx, str(message["thread_id"]), text, f"cf_{row['id']}_{'yes' if confirmed else 'no'}")


@dataclass(frozen=True)
class PreparedWrite:
    principal: Principal
    owner_user_id: str
    delegation_id: str
    action: str
    target_id: str
    digest: str
    revision: int | None
    ticket_id: str | None = None
    payload: dict[str, Any] = field(default_factory=dict)


P = ParamSpec("P")
T = TypeVar("T")


# CL-314: the delegated writes that name an agent (by `target`): closed for an external agent.
EXTERNAL_CLOSED_ACTIONS = frozenset(
    {"agents.patch", "membership.set", "rights.grant", "rights.revoke"}
)


def delegated_write(
    action: str,
    target_argument: str,
    *,
    direct: Callable[[dict[str, Any]], bool] | None = None,
    people_only: Callable[[dict[str, Any]], bool] | None = None,
) -> Callable[[Callable[P, T]], Callable[P, T]]:
    """Bind the actual domain arguments before a write; consume inside its guard transaction.

    Preflight commits pending confirmations without performing the mutation. The guard then
    rechecks the flag, message, expiry and exact binding in the mutation's transaction.
    Human calls follow their existing path and need no delegation. `direct` (CL-236) names the
    one call shape that skips the delegation because the function itself authorizes it (the
    crewhub lead setting a project's lead with its own admin key): it gets the bound arguments.
    `people_only` (CL-514) names the call shape that no agent may make, a confirmed delegation
    and an admin-scope key included: a person does it in the web page.
    """
    import dataclasses
    import functools
    import inspect

    if action in NEVER_ACTIONS:
        # CL-692: checked as each decorated function is defined (its module's import), so no
        # registration can come late: a person-only action never gets a delegated road
        raise RuntimeError(
            f"{action} is a person-only action (NEVER_ACTIONS): it cannot be delegated"
        )

    def decorate(function: Callable[P, T]) -> Callable[P, T]:
        signature = inspect.signature(function)

        @functools.wraps(function)
        def wrapped(*args: Any, **kwargs: Any) -> Any:
            arguments = signature.bind(*args, **kwargs)
            arguments.apply_defaults()
            principal = arguments.arguments.get("authorization")
            if isinstance(principal, Principal) and principal.kind == "pairing":
                raise ApiError(
                    "pairing_not_allowed", "A terminal login opens its own routes only", status=403
                )
            if not isinstance(principal, Principal) or principal.is_human:
                return function(*args, **kwargs)
            if people_only is not None and people_only(arguments.arguments):
                raise ApiError("forbidden", "Only a person can do this", status=403)
            if direct is not None and direct(arguments.arguments):
                return function(*args, **kwargs)
            from crewhub_loops.domain.tx import write_tx
            from crewhub_loops.settings import Settings

            db = arguments.arguments["db"]
            lead = db.query_one(
                "SELECT is_crewhub_lead FROM agents WHERE principal_id = ?", (principal.id,)
            )
            if principal.key_scope != "admin" and (lead is None or not lead["is_crewhub_lead"]):
                return function(*args, **kwargs)
            actor_id = arguments.arguments["actor_id"]
            if actor_id != principal.id:
                raise ApiError("delegation_invalid", "Authenticated actor mismatch", status=403)
            owner = arguments.arguments.get("owner_user_id") or Settings().owner_user_id
            target = str(arguments.arguments.get(target_argument) or "global")
            if target_argument == "ref":
                # A milestone's key can go to a milestone of another project: from here the
                # request, its card and the write itself hold the stored id
                from crewhub_loops.domain.milestones import get_milestone

                arguments.arguments["ref"] = str(get_milestone(db, target)["id"])
            excluded = {
                "db",
                "bus",
                "actor_id",
                "owner_user_id",
                "authorization",
                "after_commit",
                "reserved",
                "known_types",
            }
            payload = {
                key: value for key, value in arguments.arguments.items() if key not in excluded
            }

            def encode(value: Any) -> Any:
                if dataclasses.is_dataclass(value) and not isinstance(value, type):
                    return dataclasses.asdict(value)
                # Domain UNSET sentinels carry no user input.
                if type(value) is object:
                    return {"absent": True}
                raise TypeError("Unsupported delegation payload")

            payload = json.loads(json.dumps(payload, default=encode, sort_keys=True))
            named = target
            if action == "rights.revoke":  # the target is a right: its agent is the one named
                found = db.query_one("SELECT agent_id FROM agent_rights WHERE id = ?", (target,))
                named = "" if found is None else str(found["agent_id"])
            if payload.get("external") is True or (
                action in EXTERNAL_CLOSED_ACTIONS
                and db.query_one(
                    "SELECT 1 FROM agents WHERE principal_id = ? AND external = 1", (named,)
                )
            ):
                # CL-314: an external bot is the owner's own doing, at the screen: no delegation
                raise ApiError(
                    "external_agent",
                    "An external bot is made and changed by the owner in the web, never through"
                    " a delegation",
                    status=403,
                )
            if action == "features.set" and payload.get("key") in {
                "releases",
                "watchdog_nudge",
            }:
                raise ApiError("human_only", "This feature stays human-only", status=403)
            ticket_id = principal.owner_ticket or payload.get("ticket_id")
            if ticket_id is not None:
                payload["ownerTicket"] = ticket_id
            revision = payload.get("revision", payload.get("project_revision"))
            db = arguments.arguments["db"]
            with write_tx(db, arguments.arguments.get("bus")) as tx:
                row = bind(
                    tx,
                    principal,
                    owner,
                    message_id=principal.request_message,
                    action=action,
                    target_id=target,
                    target_name=target,
                    payload=payload,
                    revision=revision,
                    self_sensitive=action in {"rights.grant", "rights.revoke", "agents.patch"},
                    ticket_id=ticket_id,
                )
                prepared = PreparedWrite(
                    principal,
                    owner,
                    row["id"],
                    action,
                    target,
                    row["payload_hash"],
                    revision,
                    ticket_id,
                    payload,
                )
            # A refusal here preserves the bound request for the owner's confirmation UI.
            with write_tx(db) as tx:
                current = tx.query_one(
                    "SELECT * FROM delegations WHERE id = ?", (prepared.delegation_id,)
                )
                assert current is not None
                verify(tx, principal, owner, current)
            arguments.arguments["authorization"] = prepared
            # CL-643: from here to its end the function is a delegated write: `write_tx` refuses to
            # commit a transaction of it that changed rows without consuming the request above
            token = delegated_in_flight.set(_InFlight(prepared.delegation_id))
            try:
                return function(*arguments.args, **arguments.kwargs)
            finally:
                delegated_in_flight.reset(token)

        DELEGATED_WRITES.append(DelegatedWrite(action, target_argument, function))
        return cast(Callable[P, T], wrapped)

    return decorate


@dataclass(frozen=True)
class DelegatedWrite:
    """One function the `delegated_write` decorator wrapped: what the test of CL-643 lists."""

    action: str
    target_argument: str
    function: Callable[..., Any]  # the function as written, without the wrapper


# Every decorated function, in the order its module was imported (CL-643): the test that proves
# each one consumes its request reads this list, so a new decorated function is in it.
DELEGATED_WRITES: list[DelegatedWrite] = []


class _InFlight:
    """What `Database.write` asks of a transaction made while a delegated write runs (CL-643): if it
    changed any row (`net_changes`: the write journal's own temp rows do not count), the
    confirmed request must have been consumed in THIS transaction (it was
    unused when the transaction began, it is used when it ends). Else 500 `delegation_not_consumed`
    and the transaction rolls back: a decorated function that forgot its guard (through `write_tx`
    or a bare `db.write`) would otherwise leave the request usable until it expires."""

    def __init__(self, delegation_id: str) -> None:
        self.delegation_id = delegation_id

    def _used(self, conn: sqlite3.Connection) -> bool:
        row = conn.execute(
            "SELECT consumed_at FROM delegations WHERE id = ?", (self.delegation_id,)
        ).fetchone()
        return row is not None and row[0] is not None

    def begin(self, conn: sqlite3.Connection) -> tuple[int, bool]:
        return net_changes(conn), self._used(conn)

    def finish(self, conn: sqlite3.Connection, state: tuple[int, bool]) -> None:
        changes, used_before = state
        if net_changes(conn) != changes and (used_before or not self._used(conn)):
            raise ApiError(
                "delegation_not_consumed",
                "A delegated write must consume its confirmed request in the transaction that"
                " writes",
                status=500,
            )


def authorize_mutation(tx: Tx, authorization: Any, actor_id: str) -> dict[str, str]:
    """Called only inside the domain mutation transaction, immediately before the change."""
    if not isinstance(authorization, PreparedWrite) or authorization.principal.id != actor_id:
        raise ApiError("delegation_invalid", "A bound delegation is required", status=403)
    row = tx.query_one("SELECT * FROM delegations WHERE id = ?", (authorization.delegation_id,))
    if row is None or (
        row["action"],
        row["target_id"],
        row["payload_hash"],
        row["expected_revision"],
    ) != (
        authorization.action,
        authorization.target_id,
        authorization.digest,
        authorization.revision,
    ):
        raise ApiError("delegation_invalid", "Delegation binding changed", status=403)
    if payload_hash(authorization.payload) != authorization.digest:
        raise ApiError("delegation_invalid", "Delegation payload changed", status=403)
    protected = protected_ticket(
        tx, authorization.target_id, authorization.ticket_id, authorization.owner_user_id
    )
    grant = verify(
        tx, authorization.principal, authorization.owner_user_id, row, protected=protected
    )
    _require_as_shown(tx, row)
    # Self rights revocations resolve an id to its agent, rather than trusting request text.
    if authorization.action == "rights.revoke":
        right = tx.query_one(
            "SELECT agent_id FROM agent_rights WHERE id = ?", (authorization.target_id,)
        )
        if right and right["agent_id"] == actor_id:
            raise ApiError("self_change", "Agents never change their own rights", status=403)
    count = tx.query_one(
        "SELECT count(*) n FROM delegations d JOIN dm_messages m ON m.id = d.message_id"
        " JOIN dm_threads t ON t.id = m.thread_id WHERE d.consumed_at > ? AND t.agent_id = ?",
        (to_iso(utcnow() - timedelta(hours=1)), grant.actor_id),
    )
    if count and count["n"] >= 60:
        raise ApiError("rate_limited", "Delegated write rate exceeded", status=429)
    consume(tx, grant)
    _attributions[tx] = grant
    _confirmed[tx] = authorization
    from crewhub_loops.domain import audit

    audit.record(
        tx,
        actor_id=actor_id,
        action="delegation.consume",
        target_id=authorization.target_id,
        evidence={
            "messageId": grant.message_id,
            "author": grant.user_id,
            "payloadHash": grant.payload_hash,
            "revision": grant.revision,
        },
        outcome="changed",
        delegation=grant,
    )
    tx.emit(
        "delegation.consumed",
        actor_id=actor_id,
        payload={"delegationId": grant.id, "onBehalfOf": grant.user_id},
    )
    system_line(tx, grant, authorization.action, authorization.target_id)
    return {"onBehalfOf": grant.user_id, "delegationId": grant.id}


def authorize_grant(
    tx: Tx, authorization: Any, actor_id: str, owner_user_id: str
) -> dict[str, str]:
    """`authorize_mutation` for a write that GRANTS access or changes an identity: only a request
    the owner wrote counts. A reduction (a disable, a removal) may rest on any admin's (CL-70)."""
    result = authorize_mutation(tx, authorization, actor_id)
    if result["onBehalfOf"] != owner_user_id or not _owner_in_force(
        tx, owner_user_id
    ):  # CL-752: the one owner check
        raise ApiError("owner_only", "Only the owner may ask for this", status=403)
    return result


# Transaction identity scopes attribution; weak keys disappear with the transaction.
_attributions: WeakKeyDictionary[Tx, VerifiedDelegation] = WeakKeyDictionary()
_confirmed: WeakKeyDictionary[Tx, PreparedWrite] = WeakKeyDictionary()


def confirmed(tx: Tx, actor_id: str) -> PreparedWrite | None:
    """The confirmed request that THIS transaction used up for this caller: its action, target and
    content, each compared with the stored request right before (`authorize_mutation`). Still used
    up now: a part of the transaction that was rolled back gave the request back."""
    found = _confirmed.get(tx)
    if found is None or found.principal.id != actor_id:
        return None
    used = "SELECT 1 FROM delegations WHERE id = ? AND consumed_at IS NOT NULL"
    return found if tx.query_one(used, (found.delegation_id,)) else None


def attribution(tx: Tx, actor_id: str) -> VerifiedDelegation | None:
    grant = _attributions.get(tx)
    return grant if grant and grant.actor_id == actor_id else None


def emit(
    tx: Tx,
    type_: str,
    *,
    actor_id: str,
    payload: dict[str, Any] | None = None,
    ticket_id: str | None = None,
    project_id: str | None = None,
) -> int:
    """The mutation event and, for legacy controls, its own audit row share attribution."""
    grant = attribution(tx, actor_id)
    payload = dict(payload or {})
    if grant:
        thread = tx.query_one(
            "SELECT t.agent_id FROM dm_messages m JOIN dm_threads t ON t.id = m.thread_id"
            " WHERE m.id = ?",
            (grant.message_id,),
        )
        if thread is not None:
            tx.assert_not_frozen(str(thread["agent_id"]))  # acting for a frozen agent
        payload.update(onBehalfOf=grant.user_id, delegationId=grant.id)
        row = tx.query_one("SELECT action, target_id FROM delegations WHERE id = ?", (grant.id,))
        assert row is not None
        if not tx.query_one(
            "SELECT 1 FROM audit_entries WHERE delegation_id = ? AND actor_id = ?"
            " AND action != 'delegation.consume'",
            (grant.id, actor_id),
        ):
            from crewhub_loops.domain import audit

            audit.record(
                tx,
                actor_id=actor_id,
                action=row["action"],
                target_id=row["target_id"],
                evidence={"changed": sorted(set(payload) - {"onBehalfOf", "delegationId"})},
                outcome="changed",
                delegation=grant,
            )
    return tx.emit(
        type_, actor_id=actor_id, payload=payload, ticket_id=ticket_id, project_id=project_id
    )


def system_line(tx: Tx, grant: VerifiedDelegation, action: str, target: str) -> None:
    """The line "did <action> on <target>, acting for <person>" in the lead's thread, after a
    confirmed delegated write. CL-692: built as `dm.notice` builds its message (the chat's
    sanitizer, `sanitize_doc`), with the TARGET printed cleaned (`textsafe.shown`): the target is
    the decorated function's argument, which the requester words; `action` is the decorator's own
    name and the person is the grant's user id. ON PURPOSE without a delivery (unlike `dm.notice`):
    the lead made this write itself; the line only stands in the thread."""
    from crewhub_loops.richtext.sanitize import sanitize_doc
    from crewhub_loops.textsafe import shown

    row = tx.query_one("SELECT thread_id FROM dm_messages WHERE id = ?", (grant.message_id,))
    assert row is not None
    ident = new_id("dm_")
    text = f"did {action} on {shown(target)}, acting for {grant.user_id}"
    paragraph = {"type": "paragraph", "content": [{"type": "text", "text": text}]}
    sanitized = sanitize_doc({"type": "doc", "content": [paragraph]})
    stamp = now_iso()
    tx.execute(
        "INSERT INTO dm_messages (id, thread_id, author_id, body, body_text, client_id,"
        " created_at) VALUES (?, ?, 'system', ?, ?, ?, ?)",
        (
            ident,
            row["thread_id"],
            json.dumps(sanitized.envelope),  # the envelope `dm.message_out` reads, as before
            sanitized.body_text,
            ident,
            stamp,
        ),
    )
    tx.execute("UPDATE dm_threads SET last_message_at = ? WHERE id = ?", (stamp, row["thread_id"]))
    tx.emit(
        "dm.created",
        actor_id=grant.actor_id,
        payload={
            "threadId": row["thread_id"],
            "agentId": grant.actor_id,
            "messageId": ident,
            "recipientIds": [grant.actor_id, grant.user_id],
            "onBehalfOf": grant.user_id,
        },
    )
