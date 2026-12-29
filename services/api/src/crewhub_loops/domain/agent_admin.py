"""The agent writes of the admin and the crewhub lead: create an agent, patch it, set its project
lead, set its flags. CL-233 3.1a: moved out of `actions.py`, which goes with the old road."""

from collections.abc import Callable
from functools import partial
from typing import Any, Literal

from crewhub_loops import fault_record
from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth import still
from crewhub_loops.auth.agents import set_disabled_in_tx, set_session_in_tx
from crewhub_loops.auth.deps import Principal
from crewhub_loops.auth.store import add_principal, rename_principal
from crewhub_loops.auth.write_catalogue import IDENTITY
from crewhub_loops.db.connection import Database, delegated_in_flight
from crewhub_loops.domain import (
    audit,
    delegations,
    external_limits,
    lead_triage,
    removed_agents,
    request_ends,
    restriction,
    taking_away,
)
from crewhub_loops.domain.agent_access import require_owner
from crewhub_loops.domain.agent_validation import (
    validate_lane_name,
    validate_new_name,
)
from crewhub_loops.domain.planned import is_planned
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.domain.write_journal import INSERT, UPDATE, Entry, authorize, one_row
from crewhub_loops.ids import OWNER_UNSET
from crewhub_loops.timeutil import now_iso

# CL-314: the herdr session stored for an external bot. `agents.herdr_session` must be a valid
# identifier (every reader treats it as "where this agent's lane runs"); an external agent has no
# lane, so it holds this fixed word. It names no herdr session (a colon is not in a herdr session
# name), every reader of the session that matters is behind the `external` mark (postman never
# claims, the watchdog skips it, a lane row is refused), and `setup_lead` rewrites only an exact
# match of a real session name.
EXTERNAL_SESSION = "external:none"


def _write_guard(
    tx: Tx,
    actor_id: str,
    owner_user_id: str,
    authorization: Any,
    *,
    reduce_only: bool = False,
) -> None:
    """Who may write. Everything that grants access or changes an identity is the OWNER's (and an
    agent's only through a verified delegation). `reduce_only`: a write that only takes access
    away (disabling an agent): any enabled human admin may do it, owner or not, so an emergency
    never waits for the owner (CL-70)."""
    from crewhub_loops.domain.agent_access import require_human_admin
    from crewhub_loops.domain.features import require_owner_ready

    is_agent = isinstance(authorization, delegations.PreparedWrite) or tx.query_one(
        "SELECT 1 FROM agents WHERE principal_id = ?", (actor_id,)
    )
    if reduce_only and not is_agent:
        require_human_admin(tx, actor_id)
        return
    require_owner_ready(tx, owner_user_id)
    if is_agent:
        if reduce_only:
            delegations.authorize_mutation(tx, authorization, actor_id)
        else:
            delegations.authorize_grant(tx, authorization, actor_id, owner_user_id)
    else:
        require_owner(tx, actor_id, owner_user_id)


@delegations.delegated_write("agents.create", "name")
def create_agent(
    db: Database,
    bus: Bus | None,
    *,
    actor_id: str,
    owner_user_id: str,
    name: str,
    display_name: str,
    herdr_session: str,
    authorization: Any = None,
    role: str = "lead",
    external: bool = False,
    reader: bool = False,
    viewer: bool = False,
) -> None:
    from crewhub_loops.domain.agent_validation import validate_display_name, validate_ident

    if role not in ("lead", "probe"):  # the route's model says so too; a caller in code too
        raise ApiError("validation_error", "Invalid role", {"field": "role"})
    if reader and not external:
        # CL-313: a reader is a bot's agent: no lane, no pane, a key the owner makes in the web
        raise ApiError(
            "validation_error", "A read-only agent is an external bot", {"field": "reader"}
        )
    if viewer and not external:
        # L1: a viewer is a page's agent, made the same way
        raise ApiError("validation_error", "A viewer is an external bot", {"field": "viewer"})
    if viewer and reader:
        # one key, one table: the reader's is the member projects' tickets, the viewer's is the
        # whole installation's reads (the database refuses the pair too)
        raise ApiError(
            "validation_error", "A bot is read-only or a viewer, not both", {"field": "viewer"}
        )
    if external:
        # CL-314: the owner's own doing, in a human session, at creation only (never patched)
        if not (isinstance(authorization, Principal) and authorization.is_human):
            raise ApiError(
                "forbidden", "An external bot is made by the owner in the web", status=403
            )
        if role != "lead":
            raise ApiError("validation_error", "An external bot has the role lead")
        herdr_session = EXTERNAL_SESSION
    validate_lane_name(name)
    validate_ident(herdr_session, "herdrSession")
    if not display_name.strip() or len(display_name) > 100:
        raise ApiError("validation_error", "Invalid display name")
    validate_display_name(display_name)
    delegations.payload_hash({"displayName": display_name})
    with write_tx(db, bus) as tx:
        _write_guard(tx, actor_id, owner_user_id, authorization)
        create_agent_rows(
            tx,
            actor_id=actor_id,
            name=name,
            display_name=display_name,
            herdr_session=herdr_session,
            role=role,
            external=external,
            reader=reader,
            viewer=viewer,
        )


def create_agent_rows(
    tx: Tx,
    *,
    actor_id: str,
    name: str,
    display_name: str,
    herdr_session: str,
    role: str = "lead",
    external: bool = False,
    reader: bool = False,
    viewer: bool = False,
) -> None:
    """The principal and the agent row, audited, in the caller's transaction and with no guard of
    its own: the caller decides who may (the owner's `create_agent`; the New project wizard, whose
    agent has no key until the owner confirms the action that makes one)."""
    if tx.query_one("SELECT 1 FROM principals WHERE id = ?", (name,)):
        raise ApiError("exists", "Agent already exists", {"field": "name"})
    add_principal(tx, name, "agent", display_name.strip(), now_iso())
    with authorize(tx, IDENTITY, one_row("agents", INSERT, name)):
        tx.execute(
            "INSERT INTO agents (principal_id, role, herdr_session, external, reader, viewer)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (name, role, herdr_session, int(external), int(reader), int(viewer)),
        )
    restriction.standing_given(tx, name, actor_id=actor_id, action=IDENTITY)
    request_ends.agent_made_or_removed(tx, name, made=True)
    removed_agents.new_name(tx, name, actor_id=actor_id)
    validate_new_name(
        name
    )  # CL-681: where the audit below refuses it today, with the kind sentence
    audit.record(
        tx,
        actor_id=actor_id,
        action="agents.create",
        target_id=name,
        evidence={
            "changed": [
                "displayName",
                "herdrSession",
                *(["role"] if role != "lead" else []),
                *(["external"] if external else []),
                *(["reader"] if reader else []),
                *(["viewer"] if viewer else []),
            ]
        },
        outcome="created",
    )
    delegations.emit(tx, "agent.created", actor_id=actor_id, payload={"agentId": name})
    if (
        name == OWNER_UNSET
    ):  # CL-752: LAST, after every refusal of this function (the tx rolls back)
        raise ApiError(
            "validation_error", "This name is reserved", {"field": "name", "reason": "reserved"}
        )


def _next_revision(tx: Tx, name: str) -> None:
    with authorize(tx, IDENTITY, one_row("agents", UPDATE, name, "revision")):
        tx.execute("UPDATE agents SET revision = revision + 1 WHERE principal_id = ?", (name,))


def _move_lane(tx: Tx, name: str, session: str) -> None:
    """A trigger of the lane writes the same session on its agent, with a revision."""
    with authorize(tx, IDENTITY, one_row("agents", UPDATE, name, "herdr_session", "revision")):
        tx.execute(
            "UPDATE agent_lanes SET session = ?, host_id = NULL,"
            " revision = revision + 1 WHERE agent_id = ?",
            (session, name),
        )


@delegations.delegated_write("agents.patch", "name")
def patch_agent(
    db: Database,
    bus: Bus | None,
    *,
    actor_id: str,
    owner_user_id: str,
    name: str,
    revision: int,
    changes: dict[str, Any],
    authorization: Any = None,
) -> list[request_ends.StillThere]:
    """Answers what an open request would have taken away and is still there, now that the agent
    was switched off or on and the request has ended with it."""
    from crewhub_loops.domain.agent_validation import validate_display_name, validate_ident

    kept: list[request_ends.StillThere] = []

    if not changes or set(changes) - {"display_name", "disabled", "herdr_session"}:
        raise ApiError("validation_error", "Unknown or empty agent edit")
    if "herdr_session" in changes:
        validate_ident(changes["herdr_session"], "herdrSession")
    if "display_name" in changes and (
        not isinstance(changes["display_name"], str)
        or not changes["display_name"].strip()
        or len(changes["display_name"]) > 100
    ):
        raise ApiError("validation_error", "Invalid display name")
    if "disabled" in changes and type(changes["disabled"]) is not bool:
        raise ApiError("validation_error", "Disabled is boolean")
    if "display_name" in changes:
        validate_display_name(changes["display_name"])
    delegations.payload_hash(changes)
    # Turning an agent off only takes access away: any enabled admin may, without the owner.
    reduce_only = set(changes) == {"disabled"} and changes["disabled"] is True
    # What an agent asked for keeps its history line, that shows who confirmed it.
    alone = reduce_only and delegated_in_flight.get() is None
    if reduce_only:
        still.only_takes_away()
        fault_record.ends_access()
    with write_tx(db, bus) as tx:
        _write_guard(tx, actor_id, owner_user_id, authorization, reduce_only=reduce_only)
        row = tx.query_one("SELECT * FROM agents WHERE principal_id = ?", (name,))
        if row is None:
            raise ApiError("not_found", "Agent not found")
        if row["revision"] != revision:
            raise ApiError("version_conflict", "Agent revision changed", status=409)
        if row["external"] and "herdr_session" in changes:
            raise ApiError(
                "conflict", "an external bot has no herdr session: there is nothing to change"
            )
        if changes.get("disabled") is False and row["successor_id"] is not None:
            raise ApiError(
                "agent_renamed", f"{name} was renamed and cannot be switched on again", status=409
            )
        if changes.get("disabled") is False and any(
            is_planned(lane)
            for lane in tx.query("SELECT * FROM agent_lanes WHERE agent_id = ?", (name,))
        ):
            # An agent whose lane is only planned is enabled by the owner moving its create into
            # `requested`, nowhere else, not even by the owner's PATCH (CL-79b).
            raise ApiError(
                "pending_create", f"{name} has a lead create that is not confirmed", status=409
            )
        if "display_name" in changes:
            rename_principal(tx, name, changes["display_name"].strip())
        if changes.get("disabled") is True:
            from crewhub_loops.domain.deliveries import settle_pending_of_external

            settle_pending_of_external(tx, name)  # CL-314: nothing waits for a switched-off bot
        if "disabled" in changes:
            set_disabled_in_tx(tx, name, bool(changes["disabled"]))
            if bool(row["disabled"]) != changes["disabled"]:
                kept = request_ends.agent_switched(tx, name, on=not changes["disabled"])
            lead_triage.follow_agent(tx, name, actor_id=actor_id, action=IDENTITY)
        if "herdr_session" in changes:
            if tx.query_one("SELECT 1 FROM agent_lanes WHERE agent_id = ?", (name,)):
                _move_lane(tx, name, changes["herdr_session"])
            set_session_in_tx(tx, name, changes["herdr_session"])
        _next_revision(tx, name)
        line = partial(
            audit.record,
            tx,
            actor_id=actor_id,
            action="agents.patch",
            target_id=name,
            evidence={"changed": sorted(changes), "revision": revision + 1},
            outcome="changed",
        )
        what = f"agents.patch of {name}, {', '.join(sorted(changes))}"
        _and_tell(tx, line, name, who=actor_id, what=what, needed=not alone)
    return kept


def _and_tell(
    tx: Tx, line: Callable[[], object], name: str, *, who: str, what: str, needed: bool
) -> None:
    """The history line of a change of this agent, and the event that refreshes the pages."""
    tx.assert_not_frozen(who)  # not left to the event: that one may fail apart
    taking_away.aside(tx, line, who=who, what=what, needed=needed)
    tell = partial(delegations.emit, tx, "agent.updated", actor_id=who, payload={"agentId": name})
    taking_away.aside(tx, tell, who=who, what=what, needed=needed, history=False)


def _refuse_external(row: Any) -> None:
    """CL-314: an external bot holds no role (crewhub lead, coordinator, operator)."""
    if row is not None and row["external"]:
        raise ApiError(
            "conflict", "an external bot holds no role: it has no lane, nothing runs for it"
        )


def _make_lead(tx: Tx, name: str) -> None:
    """A trigger revokes the admin keys of the agent that was the lead until now."""
    before = tx.query(
        "SELECT principal_id FROM agents WHERE is_crewhub_lead = 1 AND principal_id != ?", (name,)
    )
    for agent, flag in (*((str(row["principal_id"]), 0) for row in before), (name, 1)):
        changed = one_row("agents", UPDATE, agent, "is_crewhub_lead", "revision")
        revoked = Entry("agent_keys", UPDATE, agent, columns=frozenset({"revoke"}))
        with authorize(tx, IDENTITY, (*changed, revoked)):
            tx.execute(
                "UPDATE agents SET is_crewhub_lead = ?, revision = revision + 1"
                " WHERE principal_id = ?",
                (flag, agent),
            )


def set_lead(
    db: Database,
    bus: Bus | None,
    principal: Principal,
    owner_user_id: str,
    *,
    name: str,
    revision: int,
) -> None:
    from crewhub_loops.domain.features import require_owner_ready

    with write_tx(db, bus) as tx:
        require_owner_ready(tx, owner_user_id)
        require_owner(tx, principal.id, owner_user_id)
        row = tx.query_one(
            "SELECT revision, disabled, role, external FROM agents WHERE principal_id = ?", (name,)
        )
        if row is None or row["disabled"]:
            raise ApiError("validation_error", "An enabled agent is required")
        _refuse_external(row)
        if row["role"] != "lead":
            # the schema allows the flag on a lead only; a 4xx here, never a constraint error
            raise ApiError(
                "validation_error", "Only an agent with the lead role can be crewhub lead"
            )
        if row["revision"] != revision:
            raise ApiError("version_conflict", "Agent revision changed", status=409)
        before = [
            str(r["principal_id"])
            for r in tx.query(
                "SELECT principal_id FROM agents WHERE is_crewhub_lead = 1 AND principal_id != ?",
                (name,),
            )
        ]
        _make_lead(tx, name)
        # Becoming the installation lead gives no role, it only ends the one of a right to
        # administer. So no fault in the roles may keep the old installation lead in place.
        for changed in (name, *before):
            restriction.standing_taken(tx, changed, actor_id=principal.id, action=IDENTITY)
        for old in before:
            request_ends.lead_changed(tx, old, appointed=False)
            request_ends.lead_changed(tx, name, appointed=True)
        audit.record(
            tx,
            actor_id=principal.id,
            action="agents.lead",
            target_id=name,
            evidence={"revision": revision + 1},
            outcome="appointed",
        )
        delegations.emit(tx, "agent.updated", actor_id=principal.id, payload={"agentId": name})


_SET_FLAG = {
    "is_coordinator": "UPDATE agents SET is_coordinator = ?, revision = revision + 1"
    " WHERE principal_id = ?",
    "is_operator": "UPDATE agents SET is_operator = ?, revision = revision + 1"
    " WHERE principal_id = ?",
    # CL-491.2 PR-2c: a protected agent's delegated writes need the owner's ticket and click
    "protected": "UPDATE agents SET protected = ?, revision = revision + 1 WHERE principal_id = ?",
}


def _set_flag(tx: Tx, name: str, flag: str, value: bool) -> None:
    with authorize(tx, IDENTITY, one_row("agents", UPDATE, name, flag, "revision")):
        tx.execute(_SET_FLAG[flag], (int(value), name))


def set_agent_flag(
    db: Database,
    bus: Bus | None,
    principal: Principal,
    owner_user_id: str,
    *,
    name: str,
    flag: Literal["is_coordinator", "is_operator", "protected"],
    value: bool,
    revision: int,
) -> None:
    """Owner only (like `set_lead`): an operator may not grant operator, or the coordinator role,
    to itself or anybody else. The coordinator is unique: setting it clears the previous holder."""
    from crewhub_loops.domain.features import require_owner_ready

    if not value and flag != "protected":  # that one gives something
        still.only_takes_away()
    with write_tx(db, bus) as tx:
        require_owner_ready(tx, owner_user_id)
        require_owner(tx, principal.id, owner_user_id)
        row = tx.query_one(
            "SELECT revision, disabled, successor_id, role, is_crewhub_lead, external FROM agents"
            " WHERE principal_id = ?",
            (name,),
        )
        if value:
            _refuse_external(row)
        if row is None or row["successor_id"] is not None or (value and row["disabled"]):
            raise ApiError(
                "validation_error", "An enabled agent is required"
            )  # revoking is always allowed
        if row["revision"] != revision:
            raise ApiError("version_conflict", "Agent revision changed", status=409)
        if flag == "is_coordinator" and value:
            for old in tx.query(
                "SELECT principal_id FROM agents WHERE is_coordinator = 1 AND principal_id != ?",
                (name,),
            ):
                _set_flag(tx, old["principal_id"], "is_coordinator", False)
                delegations.emit(
                    tx,
                    "agent.updated",
                    actor_id=principal.id,
                    payload={"agentId": old["principal_id"]},
                )
        if flag == "is_operator" and value:
            restriction.standing_settled(tx, name, actor_id=principal.id, action=IDENTITY)
        _set_flag(tx, name, flag, value)
        if flag == "is_operator":  # the other two flags carry no project role
            follow = restriction.standing_given if value else restriction.standing_taken
            follow(tx, name, actor_id=principal.id, action=IDENTITY)
        audit.record(
            tx,
            actor_id=principal.id,
            action={
                "is_coordinator": "agents.coordinator",
                "is_operator": "agents.operator",
                "protected": "agents.protected",
            }[flag],
            target_id=name,
            evidence={"revision": revision + 1},
            outcome="granted" if value else "revoked",
        )
        delegations.emit(tx, "agent.updated", actor_id=principal.id, payload={"agentId": name})


def _end_waiting(tx: Tx, name: str, removed: list[str], actor_id: str) -> int:
    """What the bot already sent to who went off the list, and is not being typed yet; also what
    could not be delivered, which an operator could queue again. An `uncertain` line stays: it may
    have been typed, and its late receipt still has to find it."""
    from crewhub_loops.domain.deliveries import settle_obsolete

    ended = 0
    for agent in removed:
        for line in tx.query(
            "SELECT d.* FROM deliveries d JOIN events e ON e.seq = d.event_seq"
            " WHERE d.recipient_id = ? AND e.actor_id = ? AND (d.state IN ('pending', 'unroutable')"
            " OR (d.state = 'claimed' AND d.attempt_started_at IS NULL))",
            (agent, name),
        ):
            settle_obsolete(tx, line, actor_id, external_limits.NOT_ON_LIST)
            ended += 1
    return ended


def set_external_limits(
    db: Database,
    bus: Bus | None,
    principal: Principal,
    owner_user_id: str,
    *,
    name: str,
    per_hour: int,
    wakes: list[str],
    revision: int,
) -> None:
    """The whole list and the number, as the page shows them. More is the owner's to give, as the
    bot itself is; every human admin may take away, so an emergency never waits for the owner."""
    from crewhub_loops.domain.agent_access import require_human_admin
    from crewhub_loops.domain.common import load_party
    from crewhub_loops.domain.features import require_owner_ready

    with db.reading() as reader:
        now = reader.query_one("SELECT revision FROM agents WHERE principal_id = ?", (name,))
        had = external_limits.limits_of(reader, name)
    same = now is not None and now["revision"] == revision  # else the write is refused anyway
    if same and per_hour <= had.per_hour and set(wakes) <= set(had.wakes):
        still.only_takes_away()
        fault_record.ends_access()
    with write_tx(db, bus) as tx:
        require_human_admin(tx, principal.id)
        row = tx.query_one(
            "SELECT external, reader, viewer, revision FROM agents WHERE principal_id = ?", (name,)
        )
        if row is None:
            raise ApiError("not_found", "Agent not found")
        if not row["external"] or row["reader"] or row["viewer"]:
            raise ApiError("conflict", "Only an external bot that writes has these limits")
        if row["revision"] != revision:
            raise ApiError("version_conflict", "Agent revision changed", status=409)
        if not 1 <= per_hour <= external_limits.MAX_PER_HOUR:
            raise ApiError(
                "validation_error",
                f"Choose a number from 1 to {external_limits.MAX_PER_HOUR}",
                {"field": "perHour"},
            )
        if len(set(wakes)) != len(wakes) or len(wakes) > external_limits.MAX_WAKES:
            raise ApiError("validation_error", "Invalid list of agents", {"field": "wakes"})
        before = external_limits.limits_of(tx, name)
        added = sorted(set(wakes) - set(before.wakes))
        removed = sorted(set(before.wakes) - set(wakes))
        if added or per_hour > before.per_hour:
            require_owner_ready(tx, owner_user_id)
            require_owner(tx, principal.id, owner_user_id)
        for agent in added:
            party = load_party(tx, agent)
            if party is None or not party.receives_deliveries or agent == name:
                raise ApiError(
                    "validation_error",
                    "An enabled agent that takes work is required",
                    {"field": "wakes"},
                )
        if not added and not removed and per_hour == before.per_hour:
            return
        external_limits.store(tx, name, before, per_hour, added, removed)
        _next_revision(tx, name)
        ended = _end_waiting(tx, name, removed, principal.id)
        line = partial(
            audit.record,
            tx,
            actor_id=principal.id,
            action="agents.external_limits",
            target_id=name,
            evidence={
                "added": added,
                "removed": removed,
                "from": before.per_hour,
                "to": per_hour,
                "settledDeliveries": ended,
                "revision": revision + 1,
            },
            outcome="changed",
        )
        more = bool(added) or per_hour > before.per_hour
        what = f"agents.external_limits of {name}"
        _and_tell(tx, line, name, who=principal.id, what=what, needed=more)
