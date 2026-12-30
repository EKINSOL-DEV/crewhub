"""Agents Management, the reads and the first writes (CL-41 AG2, PLAN-crewhub-loops-agents §5.2).

Reads: what `GET /api/agents` adds per agent (the crewhub lead flag, the successor, the projects,
the lane, the rights) and the inventory as the import left it (lanes, profiles, overrides,
accounts). Nothing here is derived from a file or from herdr: these are the rows.

Writes: the membership of an agent in a project, and the label and directory of a Claude account.
Each decides who may (`agent_access`), checks the flag inside its transaction and writes its audit
entry there.

Observed values come from `agent_observed` (fed by AG3). A lane nobody has seen has no observed
values and no drift: unknown is shown as unknown, never as "the same".
"""

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from crewhub_loops import fault_record
from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError
from crewhub_loops.auth.agents import DIGEST_RE, fingerprint_of
from crewhub_loops.auth.write_catalogue import IDENTITY
from crewhub_loops.contracts.models import ModelOut
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import agent_validation as rules
from crewhub_loops.domain import (
    audit,
    delegations,
    external_limits,
    inventory,
    lead_by_key,
    removal_rest,
    request_ends,
    restriction,
    role_asks,
)
from crewhub_loops.domain import models as model_list
from crewhub_loops.domain.agent_access import (
    is_human_admin,
    is_owner,
    require_human_admin,
    require_owner,
)
from crewhub_loops.domain.common import Reader
from crewhub_loops.domain.delegations import delegated_write
from crewhub_loops.domain.external_limits import Limits
from crewhub_loops.domain.features import require_owner_ready
from crewhub_loops.domain.planned import PLANNED
from crewhub_loops.domain.projects import get_project, require_active_project
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.domain.write_journal import (
    DELETE,
    INSERT,
    UPDATE,
    Entry,
    approval,
    authorize,
    one_row,
)
from crewhub_loops.ids import PREFIXES, new_id
from crewhub_loops.textsafe import BAD_CHARS
from crewhub_loops.timeutil import now_iso, to_iso, utcnow

# The `meta` keys of the lane authority (`files` until the cutover, then `db`, and how it became
# `db`) are `inventory.AUTHORITY_KEY` and `inventory.AUTHORITY_ORIGIN_KEY`, written once there.
MEMBERS_ADD = approval("project.members_add")  # for the write journal
MEMBERS_REMOVE = approval("project.members_remove")  # for the write journal
LABEL_MAX = 80
# desired column of the lane -> observed column -> the name in `drift`
_DRIFT_FIELDS = (
    ("kind", "o_kind", "kind"),
    ("desired_model", "o_model", "model"),
    ("desired_effort", "o_effort", "effort"),
    ("desired_account", "o_account", "account"),
    ("permission_mode", "o_permission_mode", "permissionMode"),
)
_LANES_SQL = (
    "SELECT l.*, o.session AS o_session, o.kind AS o_kind, o.model AS o_model,"
    " o.effort AS o_effort, o.account AS o_account, o.permission_mode AS o_permission_mode,"
    " o.source AS o_source, o.seen_at AS o_seen_at,"
    " 0 AS restarting"
    " FROM agent_lanes l"
    " LEFT JOIN agent_observed o ON o.session = l.session AND o.name = l.name"
)


@dataclass(frozen=True)
class LaneView:
    """A lane with what was seen of it. `drift` names the values that were seen and differ from
    the desired ones; `None` = never seen. `restarting` is always false: nothing writes
    `agent_actions` any more, so no executor holds an open action (kept for the API shape)."""

    row: sqlite3.Row
    drift: list[str] | None
    restarting: bool

    @property
    def observed(self) -> bool:
        return self.row["o_session"] is not None


@dataclass(frozen=True)
class ProjectLink:
    slug: str
    key: str


@dataclass(frozen=True)
class RightView:
    id: str
    right: str
    project: ProjectLink | None  # None = every project
    granted_by: str
    granted_at: str


@dataclass
class AgentExtras:
    is_crewhub_lead: bool = False
    is_coordinator: bool = False
    is_operator: bool = False
    is_launcher: bool = False
    is_builder_reader: bool = False
    protected: bool = False  # CL-491.2 PR-2c: protected by the owner's flag
    successor_id: str | None = None
    lead: list[ProjectLink] = field(default_factory=list)
    member: list[ProjectLink] = field(default_factory=list)
    member_archived: list[ProjectLink] | None = None  # admins only: it can still be ended there
    lane: LaneView | None = None
    rights: list[RightView] | None = None  # admins only
    external: bool = False  # CL-314: a bot on another machine, no lane
    reader: bool = False  # CL-313: an external bot that only reads
    viewer: bool = False  # L1: an external bot that only looks (CrewHub World)
    not_picked_up: int = 0  # CL-314: its deliveries unacked for more than a day (a number)
    needs_login_since: str | None = None  # CL-329: its tool says the login expired (first seen)
    external_limits: Limits | None = None  # an external bot that writes; admins only
    image_id: str | None = (
        None  # CL-584: the id of its uploaded picture (instead of the letter), or None
    )


def _lane_view(row: sqlite3.Row) -> LaneView:
    drift: list[str] | None = None
    if row["o_session"] is not None:
        drift = [
            name
            for desired, observed, name in _DRIFT_FIELDS
            if row[desired] is not None
            and row[observed] is not None
            and row[desired] != row[observed]
        ]
    return LaneView(row=row, drift=drift, restarting=bool(row["restarting"]))


def list_lanes(reader: Reader) -> list[LaneView]:
    """Every lane, closed ones and lanes without a principal too, in the order of the export. A
    PLANNED lane (CL-79b) is not in the inventory: a pending request is another read."""
    return [
        _lane_view(r)
        for r in reader.query(
            _LANES_SQL
            + " WHERE NOT (l.lifecycle = 'closed' AND l.closed_note IS :planned AND l.pane IS NULL)"
            " ORDER BY l.session, l.sort, l.name",
            {"planned": PLANNED},
        )
    ]


def list_profiles(reader: Reader) -> list[sqlite3.Row]:
    return reader.query("SELECT * FROM agent_profiles ORDER BY sort, key, variant")


def profile_lane_counts(reader: Reader) -> dict[str, int]:
    """The number of lanes (closed ones too: the reference stays) that use each profile."""
    return {
        str(r["profile_id"]): int(r["n"])
        for r in reader.query(
            "SELECT profile_id, count(*) AS n FROM agent_lanes"
            " WHERE profile_id IS NOT NULL GROUP BY profile_id"
        )
    }


def override_live(row: sqlite3.Row, now: str) -> bool:
    """Not ended, and its moment, when it has one, not passed (as `allowed_models` reads it)."""
    return row["ended_at"] is None and (row["until"] is None or str(row["until"]) > now)


def list_overrides(reader: Reader) -> list[sqlite3.Row]:
    return reader.query("SELECT * FROM policy_overrides ORDER BY created_at, id")


def list_accounts(reader: Reader) -> list[sqlite3.Row]:
    return reader.query("SELECT * FROM claude_accounts ORDER BY id")


def agent_extras(reader: Reader, *, with_rights: bool) -> dict[str, AgentExtras]:
    """What `GET /api/agents` adds, per agent id. Archived projects are left out, as everywhere,
    but an admin sees where a membership is left in one: it counts again when it is opened.
    The reads are separate statements: a row of an agent that arrived after the first one is
    skipped, the next call shows it."""
    extras: dict[str, AgentExtras] = {}
    for r in reader.query(
        "SELECT principal_id, is_crewhub_lead, is_coordinator, is_operator, is_launcher,"
        " is_builder_reader, protected, successor_id, external, reader, viewer, image_id"
        " FROM agents"
    ):
        extras[str(r["principal_id"])] = AgentExtras(
            is_crewhub_lead=bool(r["is_crewhub_lead"]),
            is_coordinator=bool(r["is_coordinator"]),
            is_operator=bool(r["is_operator"]),
            is_launcher=bool(r["is_launcher"]),
            is_builder_reader=bool(r["is_builder_reader"]),
            protected=bool(r["protected"]),
            successor_id=None if r["successor_id"] is None else str(r["successor_id"]),
            rights=[] if with_rights else None,
            member_archived=[] if with_rights else None,
            external=bool(r["external"]),
            reader=bool(r["reader"]),
            viewer=bool(r["viewer"]),
            image_id=None if r["image_id"] is None else str(r["image_id"]),
        )
    from crewhub_loops.domain.deliveries import not_picked_up
    from crewhub_loops.domain.needs_login import waiting_since

    for agent_id, since in waiting_since(reader).items():
        if agent_id in extras:
            extras[agent_id].needs_login_since = since
    for agent_id, waiting in not_picked_up(reader).items():
        if agent_id in extras:
            extras[agent_id].not_picked_up = waiting
    for r in reader.query(
        "SELECT lead_id, slug, key FROM projects WHERE archived_at IS NULL ORDER BY sort, key"
    ):
        found = extras.get(str(r["lead_id"]))
        if found is not None:
            found.lead.append(ProjectLink(str(r["slug"]), str(r["key"])))
    for r in reader.query(
        "SELECT ap.agent_id, p.slug, p.key, p.archived_at FROM agent_projects ap"
        " JOIN projects p ON p.id = ap.project_id ORDER BY p.sort, p.key"
    ):
        found = extras.get(str(r["agent_id"]))
        if found is None:
            continue
        into = found.member if r["archived_at"] is None else found.member_archived
        if into is not None:
            into.append(ProjectLink(str(r["slug"]), str(r["key"])))
    for r in reader.query(_LANES_SQL + " WHERE l.agent_id IS NOT NULL"):
        found = extras.get(str(r["agent_id"]))
        if found is not None:
            found.lane = _lane_view(r)
    if with_rights:
        for agent_id, extra in extras.items():
            if extra.external and not extra.reader and not extra.viewer:
                extra.external_limits = external_limits.limits_of(reader, agent_id)
        for r in reader.query(
            'SELECT ar.id, ar.agent_id, ar."right", ar.granted_by, ar.granted_at, p.slug, p.key'
            " FROM agent_rights ar LEFT JOIN projects p ON p.id = ar.project_id"
            " WHERE ar.revoked_at IS NULL ORDER BY ar.granted_at, ar.id"
        ):
            found = extras.get(str(r["agent_id"]))
            if found is None or found.rights is None:
                continue
            found.rights.append(
                RightView(
                    id=str(r["id"]),
                    right=str(r["right"]),
                    project=(
                        None if r["slug"] is None else ProjectLink(str(r["slug"]), str(r["key"]))
                    ),
                    granted_by=str(r["granted_by"]),
                    granted_at=str(r["granted_at"]),
                )
            )
    return extras


# -- membership ----------------------------------------------------------------------------------


def _require_agent(reader: Reader, name: str) -> None:
    if reader.query_one("SELECT 1 FROM agents WHERE principal_id = ?", (name,)) is None:
        raise ApiError("not_found", "Agent not found")


@delegated_write("membership.set", "name")
def set_membership(
    db: Database,
    bus: Bus | None,
    name: str,
    slug: str,
    *,
    member: bool,
    actor_id: str,
    owner_user_id: str,
    authorization: Any = None,
) -> bool:
    """Make the agent a member of the project, or end that. True when a row changed; a request
    that finds things as it wants them changes nothing and writes no audit entry.

    Who: adding a member grants access, so it is the owner's; ending a membership only takes access
    away, so any enabled human admin may, owner or not (CL-70). The crewhub lead is refused until it
    can show a delegation (AG6).

    In an archived project only ending one works (CL-957): it takes access away, and the membership
    would count again as soon as somebody opens the project. Adding one is 409 there."""
    if not member:
        fault_record.ends_access(otherwise=fault_record.STILL_IN)
    with write_tx(db, bus) as tx:
        if isinstance(authorization, delegations.PreparedWrite) or tx.query_one(
            "SELECT 1 FROM agents WHERE principal_id = ?", (actor_id,)
        ):
            from crewhub_loops.domain.delegations import authorize_grant, authorize_mutation

            require_owner_ready(tx, owner_user_id)
            if member:
                authorize_grant(tx, authorization, actor_id, owner_user_id)
            else:
                authorize_mutation(tx, authorization, actor_id)
        elif member:
            require_owner_ready(tx, owner_user_id)
            require_owner(tx, actor_id, owner_user_id)
        else:
            require_human_admin(tx, actor_id)
        _require_agent(tx, name)
        project = get_project(tx, slug)
        project_id = str(project["id"])
        if member:
            require_active_project(tx, project_id)
        found = tx.query_one(
            "SELECT 1 FROM agent_projects WHERE agent_id = ? AND project_id = ?",
            (name, project_id),
        )
        if (found is not None) == member:
            return False
        if member:
            role_asks.ask(tx, actor_id, "project.members_add", project_id, thing=name)
            restriction.roles_settled(tx, name, project_id, actor_id=actor_id, action=MEMBERS_ADD)
            tx.execute(
                "INSERT INTO agent_projects (agent_id, project_id, added_by, added_at)"
                " VALUES (?, ?, ?, ?)",
                (name, project_id, actor_id, now_iso()),
            )
            restriction.roles_given(tx, name, project_id, actor_id=actor_id, action=MEMBERS_ADD)
        else:
            role_asks.ask(tx, actor_id, "project.members_remove", project_id, thing=name)
            tx.execute(
                "DELETE FROM agent_projects WHERE agent_id = ? AND project_id = ?",
                (name, project_id),
            )
            restriction.roles_taken(tx, name, project_id, actor_id=actor_id, action=MEMBERS_REMOVE)
        request_ends.membership_changed(tx, name, project_id, given=member)
        evidence: dict[str, Any] = {"projectId": project_id, "projectSlug": slug}
        if (
            not member
        ):  # CL-152: its open tickets here go back to the lead, in this same transaction
            from crewhub_loops.domain.membership_handoff import reassign_open_tickets

            handoff = reassign_open_tickets(tx, actor_id, project_id, name)
            if handoff.touched:
                evidence |= {
                    "handed": len(handoff.handed),
                    "unassigned": len(handoff.unassigned),
                    "ticketKeys": [*handoff.handed, *handoff.unassigned][:50],
                    "waitingOnAgent": handoff.waiting_on_agent[:50],
                    "settledDeliveries": handoff.settled_deliveries,
                }
        # Saved with the change or not at all: `stood_then.removed_since` decides by this line
        audit.record(
            tx,
            actor_id=actor_id,
            action=audit.MEMBERSHIP_ADD if member else audit.MEMBERSHIP_REMOVE,
            target_id=name,
            evidence=evidence,
            transition="none -> member" if member else "member -> none",
            outcome="added" if member else "removed",
        )
        if delegations.attribution(tx, actor_id):
            delegations.emit(
                tx,
                "agent-membership.updated",
                actor_id=actor_id,
                project_id=project_id,
                payload={"agentId": name, "member": member},
            )
        return True


# -- Claude accounts -----------------------------------------------------------------------------


def lanes_authority(reader: Reader) -> str:
    """`files` or `db`. No row yet (nothing was imported) reads as `files`: the files decide until
    the cutover says otherwise."""
    row = reader.query_one("SELECT value FROM meta WHERE key = ?", (inventory.AUTHORITY_KEY,))
    return "db" if row is not None and row["value"] == "db" else "files"


def _clean_label(label: str) -> str:
    if BAD_CHARS.search(label) or label != label.strip() or not 1 <= len(label) <= LABEL_MAX:
        raise ApiError("validation_error", "Invalid label", {"field": "label", "reason": "format"})
    if rules.key_like(label):
        raise ApiError(
            "validation_error",
            "The label looks like a key",
            {"field": "label", "reason": "key_like"},
        )
    return label


def _account_fields(row: sqlite3.Row) -> dict[str, Any]:
    return {"label": row["label"], "configDir": row["config_dir"]}


def update_account(
    db: Database,
    bus: Bus | None,
    account_id: int,
    *,
    label: str,
    config_dir: str | None,
    actor_id: str,
    owner_user_id: str,
) -> sqlite3.Row:
    """The owner sets the label and the directory of a Claude account (`None` = the default
    account, the one that starts without a directory).

    While the files decide (`lanes_authority = files`) this is 409 `authority_files`: the accounts
    are a table of MODELS.md and the next import would take the file's values again, so a write
    here would be a second source (CL-41-CONSTRAINTS rule 1)."""
    label = _clean_label(label)
    if config_dir is not None:
        rules.validate_config_dir(config_dir)
    with write_tx(db, bus) as tx:
        require_owner_ready(tx, owner_user_id)
        require_owner(tx, actor_id, owner_user_id)
        old = tx.query_one("SELECT * FROM claude_accounts WHERE id = ?", (account_id,))
        if old is None:
            raise ApiError("not_found", "Account not found")
        if lanes_authority(tx) != "db":
            raise ApiError(
                "authority_files",
                "MODELS.md is the source of the accounts until the cutover: change it there",
            )
        before = _account_fields(old)
        after = {"label": label, "configDir": config_dir}
        changed = sorted(k for k in after if before[k] != after[k])
        if not changed:
            return old
        try:
            tx.execute(
                "UPDATE claude_accounts SET label = ?, config_dir = ? WHERE id = ?",
                (label, config_dir, account_id),
            )
        except sqlite3.IntegrityError:
            # the unique index: two accounts never share a directory, one account is the default
            raise ApiError(
                "exists", "Another account has this directory", {"field": "configDir"}
            ) from None
        audit.record(
            tx,
            actor_id=actor_id,
            action=audit.CLAUDE_ACCOUNT_UPDATE,
            target_id=f"claude-account-{account_id}",
            evidence={"changed": changed, "before": before, "after": after},
            outcome="updated",
        )
        row = tx.query_one("SELECT * FROM claude_accounts WHERE id = ?", (account_id,))
        assert row is not None
        return row


def json_object(text: str) -> dict[str, str]:
    """A stored JSON object of strings (`resume_ids`, `env`)."""
    value = json.loads(text)
    return {str(k): str(v) for k, v in value.items()} if isinstance(value, dict) else {}


def register_first_key_in_tx(tx: Tx, *, actor_id: str, name: str, digest: str) -> str:
    """The checks and the insert of a FIRST agent key, in the CALLER's transaction (see
    `register_first_key` for the rules): the crewhub lead's road, and the approved owner request
    of a terminal login (CL-246), which never uses the wider human registration."""

    def refuse(detail: str) -> ApiError:
        return ApiError("not_your_team", detail, status=403)

    if name == actor_id:
        raise refuse("an agent never registers a key for itself")
    agent = tx.query_one(
        "SELECT role, successor_id, is_coordinator, is_operator, is_launcher, is_crewhub_lead"
        " FROM agents WHERE principal_id = ?",
        (name,),
    )
    if agent is None:
        raise ApiError("not_found", "agent not found", status=404)
    if is_external(tx, name):
        raise refuse("an external bot's key is made by the owner in the web, never by an agent")
    if (
        agent["role"] != "lead"
        or agent["successor_id"] is not None
        or agent["is_coordinator"]
        or agent["is_operator"]
        or agent["is_launcher"]
        or agent["is_crewhub_lead"]
        or delegations.is_protected(tx, name)
    ):
        raise refuse("only a plain lead agent may get a key from the crewhub lead")
    if tx.query_one("SELECT 1 FROM agent_keys WHERE agent_id = ?", (name,)):
        # a key REVOKED on purpose is the owner's decision: the crewhub lead never gives that
        # identity a new key (it would be that identity without the owner)
        raise ApiError(
            "conflict",
            "this agent has or had a key: only a first key is registered here, and a revoked"
            " one is replaced only by the owner",
            status=409,
        )
    fingerprint = fingerprint_of(digest)
    if tx.query_one(
        "SELECT 1 FROM agent_keys WHERE digest = ? OR fingerprint = ?", (digest, fingerprint)
    ):
        raise ApiError("conflict", "this key is already registered", status=409)
    with authorize(tx, IDENTITY, (Entry("agent_keys", INSERT, name, fingerprint),)):
        tx.execute(
            "INSERT INTO agent_keys (fingerprint, agent_id, digest, created_at, scope)"
            " VALUES (?, ?, ?, ?, 'agent')",
            (fingerprint, name, digest, now_iso()),
        )
    audit.record(
        tx,
        actor_id=actor_id,
        action="keys.register",
        target_id=name,
        evidence={"fingerprint": fingerprint, "scope": "agent"},
        outcome="registered",
    )
    return fingerprint


def register_first_key(
    db: Database, bus: Bus | None, *, actor_id: str, name: str, digest: str
) -> str:
    """CL-235: an AGENT (the crewhub lead; its admin-scope key was checked by the route)
    registers the digest of an agent's FIRST key. A second key for a running agent is a silent
    takeover of that identity ("nobody ever uses another agent's key"), so every rule is checked
    in the SAME transaction as the insert (two concurrent registers for one new agent: one key,
    one 409): the target is not the caller; not protected (`delegations.is_protected`: the
    protected names, their successors, the crewhub lead) and no coordinator, operator, launcher,
    router or probe (a plain lead); it has NO live key (a rotation is the owner revoking the old
    key first); scope `agent` only. Returns the fingerprint. A human admin does not come here.
    With the project roles on, the first key of a project's lead asks the owner's click
    (`lead_by_key.first_key`): asked last, so every other refusal keeps its own words, and a
    refusal takes the insert back."""
    if not DIGEST_RE.fullmatch(digest):
        raise ApiError("validation_error", "the digest is not a sha256 hex digest")
    with write_tx(db, bus) as tx:
        fingerprint = register_first_key_in_tx(tx, actor_id=actor_id, name=name, digest=digest)
        lead_by_key.first_key(tx, actor_id, name)
        return fingerprint


def _first_lane_door(tx: Tx, actor: Any, name: str, agent: Any) -> str | None:
    """CL-268: the ONE exception to the refusal of an agent caller in `upsert_lane`, for a FIRST
    lane on a database whose authority was born FRESH (never production: its origin is the
    cutover). Answers `self` or `postman` (the audit evidence) when ALL hold, read inside the
    caller's write transaction: the caller came in with an ADMIN-scope key and is the enabled
    crewhub lead (no successor); the origin is `fresh`; the agent has NO lane row yet (so never an
    update: a later change is the owner's, or the lead-start road that only moves a pane); and the
    agent is (i) the caller's OWN row (the crewhub lead, role lead, not disabled, not a launcher,
    no protected NAME, no successor) or (ii) the agent named `postman` of role router (not disabled,
    no successor, not a launcher). What the door lifts for the own row: that it is the caller's
    own row, and the coordinator, operator and crewhub-lead flags of the seeded lead (they only
    say who it is, and `is_protected` is true for the crewhub lead by its flag; a first lane records
    what runs); for the postman: that it is a router and a
    protected name. Every other check of `upsert_lane` still follows."""
    if actor.kind != "agent" or actor.via != "key" or actor.key_scope != "admin":
        return None
    me = tx.query_one(
        "SELECT disabled, is_crewhub_lead, successor_id FROM agents WHERE principal_id = ?",
        (actor.id,),
    )
    if me is None or me["disabled"] or not me["is_crewhub_lead"] or me["successor_id"] is not None:
        return None
    origin = tx.query_one("SELECT value FROM meta WHERE key = ?", (inventory.AUTHORITY_ORIGIN_KEY,))
    if origin is None or origin["value"] != "fresh":
        return None
    if tx.query_one("SELECT 1 FROM agent_lanes WHERE agent_id = ?", (name,)) is not None:
        return None
    if agent["disabled"] or agent["successor_id"] is not None or agent["is_launcher"]:
        return None
    # "First" is a LASTING mark, not "no lane row now": the audit row `lanes.first` of this agent
    # (append-only by trigger: nothing updates or deletes it) says the door was used, so a deleted
    # lane row does not reopen it. It is keyed by TARGET, not by who wrote it (this road or a
    # terminal login's, CL-246): `for` self = the crewhub lead's row, `for` postman = the postman.
    kind = "self" if name == actor.id else "postman"
    if tx.query_one(
        "SELECT 1 FROM audit_entries WHERE action = 'lanes.first'"
        " AND json_extract(evidence, '$.for') = ?",
        (kind,),
    ):
        return None
    if name == actor.id:
        # `is_protected` is true for the crewhub lead by its flag; a protected NAME stays refused
        if (
            agent["role"] == "lead"
            and agent["is_crewhub_lead"]
            and name not in delegations.PROTECTED_NAMES
        ):
            return "self"
        return None
    if name == "postman" and agent["role"] == "router":
        return "postman"
    return None


def refuse_pairing(actor: Any) -> None:
    """A terminal login is not a person and not an agent: no ordinary entry point takes it. It acts
    only through an approved owner request (`domain/owner_requests.py`)."""
    if getattr(actor, "kind", None) == "pairing":
        raise ApiError(
            "pairing_not_allowed", "A terminal login opens its own routes only", status=403
        )


def resolve_account(tx: Tx, selector: str) -> sqlite3.Row:
    """ONE claude account for a selector: the exact config folder, else the one account whose
    folder's last part IS the selector (a literal, case-sensitive comparison). Two accounts that
    end alike are an error, never a pick."""
    exact = tx.query_one("SELECT * FROM claude_accounts WHERE config_dir = ?", (selector,))
    if exact is not None:
        return exact
    # a basename is compared LITERALLY (case and underscores count: `ops_2` is not `ops2`)
    rows = [
        r
        for r in tx.query("SELECT * FROM claude_accounts WHERE config_dir IS NOT NULL")
        if "/" not in selector and str(r["config_dir"]).rsplit("/", 1)[-1] == selector
    ]
    if not rows:
        raise ApiError("conflict", "no such claude account", status=409)
    if len(rows) > 1:
        raise ApiError(
            "conflict",
            "more than one claude account ends like that: give the whole folder",
            status=409,
        )
    return rows[0]


def is_external(reader: Any, name: str) -> bool:
    """CL-314: an agent made for an external bot (no lane, no pane, a key used over HTTPS)."""
    row = reader.query_one("SELECT external FROM agents WHERE principal_id = ?", (name,))
    return row is not None and bool(row["external"])


def not_a_plain_lead_for(tx: Reader, actor_id: str, name: str, agent: Any) -> bool:
    """Whether an agent caller (the crewhub lead's key) may NOT write or start the lane of `name`:
    itself, anything but a plain lead (a successor, a coordinator, an operator, a launcher, the
    crewhub lead) or a protected agent. `agent` holds those columns of `name`'s row. The one list
    the lane write (`upsert_lane`) and the start's read of the program folder share."""
    return bool(
        name == actor_id
        or agent["role"] != "lead"
        or agent["successor_id"] is not None
        or agent["is_coordinator"]
        or agent["is_operator"]
        or agent["is_launcher"]
        or agent["is_crewhub_lead"]
        or delegations.is_protected(tx, name)
    )


def require_has_a_lane(reader: Any, name: str) -> None:
    if is_external(reader, name):
        raise ApiError(
            "conflict",
            "this agent is an external bot: it has no lane, nothing is started for it",
            status=409,
        )


# CL-744: a lane write that would change the kind of a lane with a stored program folder (CL-770:
# the folder means its kind's own thing, a codex home or an opencode settings folder)
PROGRAM_DIR_KIND_CHANGE = (
    "this lane has a program folder, which belongs to its kind (a codex home or an opencode"
    " settings folder): clear it first"
    " (PUT /api/agents/{name}/lane/program-dir with programDir null, the owner or an operator);"
    " nothing was written"
)
# CL-744: a general lane write that names a program folder (only the narrow road sets one)
PROGRAM_DIR_NARROW_ROAD = (
    "a lane's program folder is set only through PUT /api/agents/{name}/lane/program-dir (the"
    " owner or an operator), or for a new lead in lead.new; nothing was written"
)

NEEDS_ACCOUNT = (
    "a claude lane needs an account: send accountId (1 is the standard account) or accountDir"
)


def write_lane_in_tx(
    tx: Tx,
    *,
    actor_id: str,
    name: str,
    agent: Any,
    session: str,
    pane: str | None,
    kind: str,
    model: str,
    effort: str | None,
    cwd: str,
    account_dir: str | None,
    where: str | None,
    first_lane_for: str | None = None,
    expected_revision: int | None = None,
    expect_absent: bool = False,
    account_id: int | None = None,
) -> dict[str, Any]:
    """The write of a lane row, in the CALLER's transaction and with no authorization of its own
    (the caller decided who may): `upsert_lane` after its guards, and the approved owner request
    of a terminal login (CL-246), which also binds the lane's revision (`expected_revision`) or
    its absence (`expect_absent`) and may leave the pane empty (it is recorded once, later).
    CL-744: the program's own folder (`desired_program_dir`) is never written here: it is SET and
    CHANGED only by the narrow audited road (`set_lane_program_dir`, and `lead.new` for a new lane
    through `write_program_dir_in_tx`). This write keeps it, and refuses a change of the kind to
    one that holds no folder while one is stored (409: it is cleared first, through that road)."""
    require_has_a_lane(tx, name)
    authority = tx.query_one("SELECT value FROM meta WHERE key = 'lanes_authority'")
    if authority is None or authority["value"] != "db":
        raise ApiError("authority_files", "Lane configuration is file-owned", status=409)
    if session != agent["herdr_session"]:
        raise ApiError("conflict", "the session is not this agent's herdr session", status=409)
    account: int | None = None
    if account_dir is not None or account_id is not None:
        if kind != "claude":
            raise ApiError("conflict", "only a claude lane has an account", status=409)
        if account_id is not None:
            if not tx.query_one("SELECT 1 FROM claude_accounts WHERE id = ?", (account_id,)):
                raise ApiError(
                    "conflict", "there is no claude account with that number", status=409
                )
            account = int(account_id)
        else:
            assert account_dir is not None
            account = int(resolve_account(tx, account_dir)["id"])
    if kind == "claude" and account is None:
        # CL-388: a claude lane always runs on SOME account (1 = the standard one, whose
        # folder is null); "no account" is a row the export refuses
        raise ApiError("conflict", NEEDS_ACCOUNT, status=409)
    lane = tx.query_one("SELECT * FROM agent_lanes WHERE agent_id = ?", (name,))
    if expect_absent and lane is not None:
        raise ApiError("request_stale", "The agent got a lane meanwhile", status=409)
    if expected_revision is not None and (
        lane is None or int(lane["revision"]) != expected_revision
    ):
        raise ApiError("request_stale", "The lane changed since it was approved", status=409)
    workspace = None if pane is None else pane.split(":")[0]
    if lane is not None and lane["desired_program_dir"] is not None and kind != lane["kind"]:
        raise ApiError("conflict", PROGRAM_DIR_KIND_CHANGE, status=409)
    # A trigger of the lane also writes the session of its agent, when that is another one.
    moved = one_row("agents", UPDATE, name, "herdr_session", "revision")
    if lane is not None:
        # CL-711: the lane's computer (`host_id`) is only ever SET by the host's own key
        # (`lead_starts._write_pane`). An edit that keeps the session AND the pane (`pane IS ?`:
        # a pane that stays empty is the same pane) KEEPS the computer that key wrote for this
        # very session and pane; one that changes either clears it, as before. The CASE reads the
        # row as it was before this UPDATE, so it can only keep a value or clear it, never set one
        # (the same comparison as the inventory import, `inventory._apply_lanes`).
        with authorize(tx, IDENTITY, moved):
            tx.execute(
                "UPDATE agent_lanes SET session = ?, pane = ?, workspace = ?, kind = ?,"
                " desired_model = ?, desired_effort = ?, desired_account = ?, cwd = ?,"
                " placement = COALESCE(?, placement),"
                " lifecycle = 'fixed', closed_at = NULL, closed_note = NULL,"
                " host_id = CASE WHEN session = ? AND pane IS ? THEN host_id ELSE NULL END,"
                " revision = revision + 1 WHERE id = ?",
                (
                    session,
                    pane,
                    workspace,
                    kind,
                    model,
                    effort,
                    account,
                    cwd,
                    where,
                    session,
                    pane,
                    lane["id"],
                ),
            )
        ident = str(lane["id"])
        outcome = "updated"
    else:
        ident = new_id(PREFIXES["lane"])
        with authorize(tx, IDENTITY, moved):
            tx.execute(
                "INSERT INTO agent_lanes (id, agent_id, session, name, kind, pane, workspace, cwd,"
                " desired_model, desired_effort, desired_account, placement, lifecycle, sort)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'fixed',"
                " (SELECT COALESCE(MAX(sort), 0) + 1 FROM agent_lanes WHERE session = ?))",
                (
                    ident,
                    name,
                    session,
                    name,
                    kind,
                    pane,
                    workspace,
                    cwd,
                    model,
                    effort,
                    account,
                    where or "split",
                    session,
                ),
            )
        outcome = "inserted"
    result = tx.query_one("SELECT * FROM agent_lanes WHERE id = ?", (ident,))
    assert result is not None
    evidence: dict[str, Any] = {
        "changed": ["session", "pane", "kind", "model", "effort", "account", "cwd"]
        + (["where"] if where is not None else []),
        "revision": result["revision"],
    }
    if first_lane_for is not None:
        evidence["for"] = first_lane_for  # CL-268: told apart from every other lane write
    audit.record(
        tx,
        actor_id=actor_id,
        action="lanes.first" if first_lane_for is not None else "lanes.upsert",
        target_id=ident,
        evidence=evidence,
        outcome=outcome,
    )
    delegations.emit(tx, "lane.updated", actor_id=actor_id, payload={"laneId": ident})
    return {"laneId": ident, "outcome": outcome, "revision": int(result["revision"])}


def _not_moved(lane: Any, expected_revision: int | None, must_name: bool) -> None:
    """CL-954: a change of a lane names the revision it was based on; an older one changes nothing.
    `must_name`: a browser always knows the lane it changes. A key may leave it out, because a
    command line of an older version does not send it. Asked after the rights, never before."""
    if expected_revision is None:
        if must_name:
            raise ApiError(
                "validation_error",
                "This change must name the revision of the lane. Reload the page and try again",
                {"field": "revision", "reason": "missing"},
            )
    elif int(lane["revision"]) != expected_revision:
        raise ApiError(
            "request_stale",
            "The lane changed since it was read: nothing was changed. Read it again and try again",
            status=409,
        )


def set_lane_account(
    db: Database,
    bus: Bus | None,
    *,
    actor: Any,
    name: str,
    account_id: int,
    owner_user_id: str | None = None,
    expected_revision: int | None = None,
    must_name: bool = False,
) -> dict[str, Any]:
    """CL-330: change ONLY the account (`desired_account`) of the lane of agent `name`: a narrow
    write that changes nothing else about who may write a lane row (`upsert_lane` is as it was).
    Who: the owner and the other human admins (`Principal.is_operator` is true for them) and an
    ENABLED agent that carries the operator flag (its own key; never by name); no other agent, the
    crewhub lead included. Whose lane: a lead's or an operator's (the rows the crewhub lead may
    not write: a plain lead's lane is the crewhub lead's business). The account must exist and
    the lane must be a claude lane. Audited `lanes.account` (who, when, from which account number
    to which) in the same transaction; asking for the account it already has changes nothing and
    writes nothing. CL-569: the OWNER (the one person of `owner_user_id`, an enabled admin) may set
    the account of ANY claude lane (the postman's, a builder's); everyone else keeps the rule
    above."""
    refuse_pairing(actor)
    if not getattr(actor, "is_operator", False):
        raise ApiError(
            "not_your_team", "only the owner or an operator may set a lane's account", status=403
        )
    with write_tx(db, bus) as tx:
        agent = tx.query_one(
            "SELECT role, is_operator, disabled FROM agents WHERE principal_id = ?", (name,)
        )
        if agent is None:
            raise ApiError("not_found", "agent not found", status=404)
        if not actor.is_human:
            mine = tx.query_one(
                "SELECT is_operator, disabled FROM agents WHERE principal_id = ?", (actor.id,)
            )
            if mine is None or not mine["is_operator"] or mine["disabled"]:
                raise ApiError(
                    "not_your_team",
                    "only the owner or an operator may set a lane's account",
                    status=403,
                )
        owner = bool(
            owner_user_id and actor.is_human and is_owner(tx, actor.id, owner_user_id)
        )  # CL-569: the owner's own act, never an agent's or another admin's
        if agent["role"] != "lead" and not agent["is_operator"] and not owner:
            raise ApiError(
                "not_your_team",
                "only the account of a lead's or an operator's lane may be set here",
                status=403,
            )
        require_has_a_lane(tx, name)
        authority = tx.query_one("SELECT value FROM meta WHERE key = 'lanes_authority'")
        if authority is None or authority["value"] != "db":
            raise ApiError("authority_files", "Lane configuration is file-owned", status=409)
        lane = tx.query_one("SELECT * FROM agent_lanes WHERE agent_id = ?", (name,))
        if lane is None:
            raise ApiError("not_found", "this agent has no lane", status=404)
        if lane["kind"] != "claude":
            raise ApiError("conflict", "only a claude lane has an account", status=409)
        _not_moved(lane, expected_revision, must_name)
        if not tx.query_one("SELECT 1 FROM claude_accounts WHERE id = ?", (account_id,)):
            raise ApiError("conflict", "there is no claude account with that number", status=409)
        before = lane["desired_account"]
        if before == account_id:
            return {
                "laneId": str(lane["id"]),
                "outcome": "unchanged",
                "revision": int(lane["revision"]),
            }
        tx.execute(
            "UPDATE agent_lanes SET desired_account = ?, revision = revision + 1 WHERE id = ?",
            (account_id, lane["id"]),
        )
        revision = int(lane["revision"]) + 1
        audit.record(
            tx,
            actor_id=actor.id,
            action="lanes.account",
            target_id=str(lane["id"]),
            evidence={"from": before, "to": account_id, "revision": revision},
            outcome="changed",
        )
        delegations.emit(tx, "lane.updated", actor_id=actor.id, payload={"laneId": str(lane["id"])})
        return {"laneId": str(lane["id"]), "outcome": "changed", "revision": revision}


def set_lane_model(
    db: Database,
    bus: Bus | None,
    *,
    actor: Any,
    name: str,
    model: str,
    effort: str,
    models: list[ModelOut],
    owner_user_id: str | None = None,
    expected_revision: int | None = None,
    must_name: bool = False,
) -> dict[str, Any]:
    """CL-604: change ONLY the model and the effort (`desired_model`, `desired_effort`) of the lane
    of agent `name`: the same road as `set_lane_account`, with the same gates (the owner and the
    other human admins, an ENABLED agent that carries the operator flag; the crewhub lead's key and
    every other agent get `not_your_team`; a lead's or an operator's lane, and the OWNER any claude
    lane), the same lane rules (`lanes_authority` is `db`; the lane must be a claude lane: a
    codex or opencode lane is 409 `conflict`, its model stays the lane PUT's business) and one audit
    line
    `lanes.model` (before and after, in the same transaction). The model must pass the shape check
    the start road applies (`validate_model`: a known id or a free one) and the effort must be one
    the form offers for that model (`models.check_effort` over `models`, CL-665); a refused value
    writes nothing. Used from the lane's NEXT
    start or restart: nothing is restarted and a running pane is never touched. The same values
    write nothing (`unchanged`)."""
    refuse_pairing(actor)
    if not getattr(actor, "is_operator", False):
        raise ApiError(
            "not_your_team", "only the owner or an operator may set a lane's model", status=403
        )
    with write_tx(db, bus) as tx:
        agent = tx.query_one(
            "SELECT role, is_operator, disabled FROM agents WHERE principal_id = ?", (name,)
        )
        if agent is None:
            raise ApiError("not_found", "agent not found", status=404)
        if not actor.is_human:
            mine = tx.query_one(
                "SELECT is_operator, disabled FROM agents WHERE principal_id = ?", (actor.id,)
            )
            if mine is None or not mine["is_operator"] or mine["disabled"]:
                raise ApiError(
                    "not_your_team",
                    "only the owner or an operator may set a lane's model",
                    status=403,
                )
        owner = bool(owner_user_id and actor.is_human and is_owner(tx, actor.id, owner_user_id))
        if agent["role"] != "lead" and not agent["is_operator"] and not owner:
            raise ApiError(
                "not_your_team",
                "only the model of a lead's or an operator's lane may be set here",
                status=403,
            )
        rules.validate_model(model)  # after the gates: a refused caller learns nothing else
        # CL-665: the efforts the forms offer for a claude lane's model (`models.check_effort`; the
        # list as `GET /api/models` reads it): 400 `effort_not_offered` with the list otherwise
        model_list.check_effort(models, "claude", model, effort)
        require_has_a_lane(tx, name)
        authority = tx.query_one("SELECT value FROM meta WHERE key = 'lanes_authority'")
        if authority is None or authority["value"] != "db":
            raise ApiError("authority_files", "Lane configuration is file-owned", status=409)
        lane = tx.query_one("SELECT * FROM agent_lanes WHERE agent_id = ?", (name,))
        if lane is None:
            raise ApiError("not_found", "this agent has no lane", status=404)
        if lane["kind"] != "claude":
            raise ApiError("conflict", "only a claude lane's model is changed here", status=409)
        _not_moved(lane, expected_revision, must_name)
        if lane["desired_model"] == model and lane["desired_effort"] == effort:
            return {
                "laneId": str(lane["id"]),
                "outcome": "unchanged",
                "revision": int(lane["revision"]),
            }
        tx.execute(
            "UPDATE agent_lanes SET desired_model = ?, desired_effort = ?, revision = revision + 1"
            " WHERE id = ?",
            (model, effort, lane["id"]),
        )
        revision = int(lane["revision"]) + 1
        audit.record(
            tx,
            actor_id=actor.id,
            action="lanes.model",
            target_id=str(lane["id"]),
            evidence={
                "from": lane["desired_model"],
                "fromEffort": lane["desired_effort"],
                "to": model,
                "toEffort": effort,
                "revision": revision,
            },
            outcome="changed",
        )
        delegations.emit(tx, "lane.updated", actor_id=actor.id, payload={"laneId": str(lane["id"])})
        return {"laneId": str(lane["id"]), "outcome": "changed", "revision": revision}


def lane_program_dir_for_start(db: Database, *, actor: Any, name: str) -> dict[str, Any]:
    """CL-744 (the coordinator, #1721): the program folder of ONE lane, read by whoever may
    START that lane, so a start exports the SAVED folder. Who: the owner and the other human
    admins (any lane); an ENABLED agent with the operator flag (a lead's or an operator's lane, as
    the setter); the crewhub lead's key for a plain lead (`not_a_plain_lead_for`, the lane write's
    own list; an agent it may not write that has NO lane yet answers "no lane": nothing to show).
    Every other caller is refused before this (the route); another agent's lane is 403
    `not_your_team` here. The answer: whether the lane exists, its kind and its folder (null:
    none). `GET /api/lanes` is unchanged."""
    refuse_pairing(actor)
    denied = "only the owner, an operator or the crewhub lead (for a plain lead) may read this"
    with db.reading() as tx:  # one hold for the whole read
        agent = tx.query_one(
            "SELECT role, successor_id, is_coordinator, is_operator, is_launcher, is_crewhub_lead,"
            " disabled FROM agents WHERE principal_id = ?",
            (name,),
        )
        if agent is None:
            raise ApiError("not_found", "agent not found", status=404)
        lane = tx.query_one(
            "SELECT kind, desired_program_dir, revision FROM agent_lanes WHERE agent_id = ?",
            (name,),
        )
        if not actor.is_admin:
            mine = tx.query_one(
                "SELECT is_operator, is_crewhub_lead, disabled FROM agents WHERE principal_id = ?",
                (actor.id,),
            )
            if mine is None or mine["disabled"]:
                raise ApiError("not_your_team", denied, status=403)
            if mine["is_operator"]:
                allowed = agent["role"] == "lead" or bool(agent["is_operator"])
            elif mine[
                "is_crewhub_lead"
            ]:  # its admin key (the route let no other agent key through)
                allowed = not not_a_plain_lead_for(tx, actor.id, name, agent) or lane is None
            else:  # another lead's key: refused here too, whatever the route let through
                allowed = False
            if not allowed:
                raise ApiError("not_your_team", denied, status=403)
    return _program_dir_answer(name, lane)


def _program_dir_answer(name: str, lane: Any) -> dict[str, Any]:
    return {
        "name": name,
        "lane": lane is not None,
        "kind": None if lane is None else lane["kind"],
        "program_dir": None if lane is None else lane["desired_program_dir"],
        "revision": None if lane is None else int(lane["revision"]),
    }


def lane_program_dir_for_login(db: Database, name: str) -> dict[str, Any]:
    """CL-744 (Sol r2 on #1721): the same answer as `lane_program_dir_for_start`, for the OWNER's
    terminal login (`GET /api/owner-requests/context/lane-program-dir`, a route of the login's
    own list): a login speaks for the owner, who may start any lane, so ANY agent's lane (the
    crewhub lead's and the postman's too, which the login's agent view does not detail)."""
    if db.query_one("SELECT 1 FROM agents WHERE principal_id = ?", (name,)) is None:
        raise ApiError("not_found", "agent not found", status=404)
    lane = db.query_one(
        "SELECT kind, desired_program_dir, revision FROM agent_lanes WHERE agent_id = ?", (name,)
    )
    return _program_dir_answer(name, lane)


def set_lane_program_dir(
    db: Database,
    bus: Bus | None,
    *,
    actor: Any,
    name: str,
    program_dir: str | None,
    owner_user_id: str | None = None,
    expected_revision: int | None = None,
    must_name: bool = False,
) -> dict[str, Any]:
    """CL-744: change ONLY the program's own folder (`desired_program_dir`: a codex lane's home, an
    opencode lane's settings folder, CL-770) of the lane of agent `name`; `None` takes it away
    (the lane then starts as before). The same road as `set_lane_model`, with the same gates (the
    owner and the other human admins, an ENABLED agent that carries the operator flag; the crewhub
    lead's key and every other agent get `not_your_team`; a lead's or an operator's lane, and the
    OWNER any lane), `lanes_authority` is `db`, and one audit line `lanes.program_dir` (before and
    after, in the same transaction). Only a codex or an opencode lane has one: a claude lane is 409
    `conflict`. The folder's shape is checked here
    (`validate_program_dir`); whether it is safe to run from is judged at the start, on the
    machine. Used from the lane's NEXT start or restart: nothing is restarted and a running pane
    is never touched. The same value writes nothing (`unchanged`)."""
    refuse_pairing(actor)
    denied = "only the owner or an operator may set a lane's program folder"
    if not getattr(actor, "is_operator", False):
        raise ApiError("not_your_team", denied, status=403)
    with write_tx(db, bus) as tx:
        agent = tx.query_one(
            "SELECT role, is_operator, disabled FROM agents WHERE principal_id = ?", (name,)
        )
        if agent is None:
            raise ApiError("not_found", "agent not found", status=404)
        if not actor.is_human:
            mine = tx.query_one(
                "SELECT is_operator, disabled FROM agents WHERE principal_id = ?", (actor.id,)
            )
            if mine is None or not mine["is_operator"] or mine["disabled"]:
                raise ApiError("not_your_team", denied, status=403)
        owner = bool(owner_user_id and actor.is_human and is_owner(tx, actor.id, owner_user_id))
        if agent["role"] != "lead" and not agent["is_operator"] and not owner:
            raise ApiError(
                "not_your_team",
                "only the program folder of a lead's or an operator's lane may be set here",
                status=403,
            )
        require_has_a_lane(tx, name)
        authority = tx.query_one("SELECT value FROM meta WHERE key = 'lanes_authority'")
        if authority is None or authority["value"] != "db":
            raise ApiError("authority_files", "Lane configuration is file-owned", status=409)
        lane = tx.query_one("SELECT * FROM agent_lanes WHERE agent_id = ?", (name,))
        if lane is None:
            raise ApiError("not_found", "this agent has no lane", status=404)
        _not_moved(lane, expected_revision, must_name)
        return write_program_dir_in_tx(tx, actor_id=actor.id, lane=lane, program_dir=program_dir)


def write_program_dir_in_tx(
    tx: Tx, *, actor_id: str, lane: Any, program_dir: str | None
) -> dict[str, Any]:
    """CL-744: THE write of a lane's program folder, in the caller's transaction, after the
    caller's gate (the narrow setter's; `lead.new`'s owner confirmation for a new lane): only a
    codex or opencode lane (409 otherwise), the folder's shape, and one `lanes.program_dir` audit
    line (from, to, the new revision). The same value writes nothing (`unchanged`)."""
    if lane["kind"] not in rules.PROGRAM_DIR_ENV:
        raise ApiError("conflict", "only a codex or opencode lane has a program folder", status=409)
    if program_dir is not None:
        rules.validate_program_dir(lane["kind"], program_dir)
    before = lane["desired_program_dir"]
    if before == program_dir:
        return {
            "laneId": str(lane["id"]),
            "outcome": "unchanged",
            "revision": int(lane["revision"]),
        }
    tx.execute(
        "UPDATE agent_lanes SET desired_program_dir = ?, revision = revision + 1 WHERE id = ?",
        (program_dir, lane["id"]),
    )
    revision = int(lane["revision"]) + 1
    audit.record(
        tx,
        actor_id=actor_id,
        action="lanes.program_dir",
        target_id=str(lane["id"]),
        evidence={"from": before, "to": program_dir, "revision": revision},
        outcome="changed",
    )
    delegations.emit(tx, "lane.updated", actor_id=actor_id, payload={"laneId": str(lane["id"])})
    return {"laneId": str(lane["id"]), "outcome": "changed", "revision": revision}


def set_profile_model(
    db: Database,
    bus: Bus | None,
    *,
    actor: Any,
    profile_id: str,
    model: str,
    effort: str | None,
    revision: int,
    models: list[ModelOut],
) -> dict[str, Any]:
    """CL-605: change ONLY the model and the effort of one role profile (a row of MODELS.md's roles
    table, `agent_profiles`): the one write road of a profile since the old `profiles.*` road was
    removed (CL-233 3.1b, CL-644). Who: a human admin (the owner and the other admins), an enabled
    one read from the row; every key (an agent, an operator agent, the crewhub lead's admin key)
    and a terminal login get 403 `not_your_team`. Then, as `set_lane_model`: `lanes_authority` is
    `db`, the profile exists (404), it starts a program (a `none` row is 409 `conflict`),
    `revision` is the profile's as the page read it (409 `request_stale`), the model passes the
    start road's shape check and the effort is one the forms offer for that program and model
    (`models.check_effort`); an opencode row takes no effort (null, stored NULL). One audit line
    `profiles.model` (before and after, the role key and its program) in the same transaction;
    the same values write nothing (`unchanged`). Used for NEW starts of the role only (through
    the export's MODELS.md): no lane row changes and no pane is touched; the next
    `crewhub agents export` shows it."""
    refuse_pairing(actor)
    denied = ApiError("not_your_team", "only a human admin may set a role's model", status=403)
    if not actor.is_admin:
        raise denied
    with write_tx(db, bus) as tx:
        if not is_human_admin(tx, actor.id):  # the row decides: a disabled admin is refused
            raise denied
        authority = tx.query_one("SELECT value FROM meta WHERE key = 'lanes_authority'")
        if authority is None or authority["value"] != "db":
            raise ApiError("authority_files", "Lane configuration is file-owned", status=409)
        profile = tx.query_one("SELECT * FROM agent_profiles WHERE id = ?", (profile_id,))
        if profile is None:
            raise ApiError("not_found", "role profile not found", status=404)
        kind = profile["kind"]
        if kind is None:
            raise ApiError("conflict", "this role starts no program", status=409)
        if int(profile["revision"]) != revision:
            raise ApiError("request_stale", "The role changed since it was read", status=409)
        rules.validate_model(model)  # after the gates: a refused caller learns nothing else
        if kind == "opencode":
            if effort is not None:
                raise ApiError(
                    "effort_not_offered",
                    "an opencode role takes no effort",
                    {"field": "effort", "offered": []},
                    status=400,
                )
        elif effort is None:
            raise ApiError(
                "validation_error",
                "An effort is required",
                {"field": "effort", "reason": "required"},
            )
        else:
            model_list.check_effort(models, kind, model, effort)
        if profile["model"] == model and profile["effort"] == effort:
            return {
                "profileId": str(profile["id"]),
                "outcome": "unchanged",
                "revision": int(profile["revision"]),
            }
        tx.execute(
            "UPDATE agent_profiles SET model = ?, effort = ?, revision = revision + 1 WHERE id = ?",
            (model, effort, profile["id"]),
        )
        after = int(profile["revision"]) + 1
        audit.record(
            tx,
            actor_id=actor.id,
            action="profiles.model",
            target_id=str(profile["id"]),
            evidence={
                "from": profile["model"],
                "fromEffort": profile["effort"],
                "to": model,
                "toEffort": effort,
                "revision": after,
                "role": profile["key"],
                "kind": kind,
            },
            outcome="changed",
        )
        delegations.emit(
            tx, "profile.updated", actor_id=actor.id, payload={"profileId": str(profile["id"])}
        )
        return {"profileId": str(profile["id"]), "outcome": "changed", "revision": after}


def set_lane_permission_mode(
    db: Database,
    bus: Bus | None,
    *,
    actor: Any,
    name: str,
    mode: str,
    owner_user_id: str,
    expected_revision: int | None = None,
    must_name: bool = False,
) -> dict[str, Any]:
    """CL-574: change ONLY the permission mode (`permission_mode`, one of `PERMISSION_MODES`) of the
    lane of agent `name`, a claude lane. Who: ONLY the owner's own human session (the one person of
    `owner_user_id`, an enabled admin): never an agent key, an operator agent, another admin or a
    delegated request. `lanes_authority` must be `db`. The value is used at the lane's NEXT start or
    restart; nothing touches a running pane. Audited `lanes.permission_mode` (who, when, from which
    value to which) in the same transaction; the same value writes nothing; `expected_revision`
    (when given) must be the lane's revision, else `request_stale`."""
    refuse_pairing(actor)
    with write_tx(db, bus) as tx:
        if not (actor.is_human and is_owner(tx, actor.id, owner_user_id)):
            raise ApiError(
                "owner_only", "only the owner may set a lane's permission mode", status=403
            )
        rules.validate_permission_mode(mode)  # after the gate: a refused caller learns nothing else
        if not tx.query_one("SELECT 1 FROM agents WHERE principal_id = ?", (name,)):
            raise ApiError("not_found", "agent not found", status=404)
        require_has_a_lane(tx, name)
        authority = tx.query_one("SELECT value FROM meta WHERE key = 'lanes_authority'")
        if authority is None or authority["value"] != "db":
            raise ApiError("authority_files", "Lane configuration is file-owned", status=409)
        lane = tx.query_one("SELECT * FROM agent_lanes WHERE agent_id = ?", (name,))
        if lane is None:
            raise ApiError("not_found", "this agent has no lane", status=404)
        if lane["kind"] != "claude":
            raise ApiError("conflict", "only a claude lane has a permission mode here", status=409)
        _not_moved(lane, expected_revision, must_name)
        before = lane["permission_mode"]
        if before == mode:
            return {
                "laneId": str(lane["id"]),
                "outcome": "unchanged",
                "revision": int(lane["revision"]),
            }
        tx.execute(
            "UPDATE agent_lanes SET permission_mode = ?, revision = revision + 1 WHERE id = ?",
            (mode, lane["id"]),
        )
        revision = int(lane["revision"]) + 1
        audit.record(
            tx,
            actor_id=actor.id,
            action="lanes.permission_mode",
            target_id=str(lane["id"]),
            evidence={"from": before, "to": mode, "revision": revision},
            outcome="changed",
        )
        delegations.emit(tx, "lane.updated", actor_id=actor.id, payload={"laneId": str(lane["id"])})
        return {"laneId": str(lane["id"]), "outcome": "changed", "revision": revision}


def upsert_lane(
    db: Database,
    bus: Bus | None,
    *,
    actor: Any,
    name: str,
    session: str,
    pane: str,
    kind: str,
    model: str,
    effort: str | None,
    cwd: str,
    account_dir: str | None,
    where: str | None = None,
    account_id: int | None = None,
    expected_revision: int | None = None,
    expect_absent: bool = False,
    program_dir: str | None = None,
) -> dict[str, Any]:
    """CL-235: after a proven start the agent's lane row says what runs: session, pane, kind,
    model, effort, account, cwd, lifecycle `fixed`. The agent's lane is updated, a missing one
    created, in ONE transaction with its audit row (`lanes.upsert`). `resume_ids`, env and
    permission mode are never touched. The owner (a human admin) may do it for any agent; an
    agent caller (the crewhub lead) only for a plain lead that is not itself and not protected
    (the same rule as its first key)."""
    refuse_pairing(actor)
    if program_dir is not None:  # CL-744: refused, never ignored: only the narrow road sets it
        raise ApiError(
            "validation_error",
            PROGRAM_DIR_NARROW_ROAD,
            {"field": "programDir", "reason": "narrow_road"},
            status=422,  # CL-744 (Sol r2): the specified status of this refusal
        )
    if account_dir is not None and account_id is not None:
        raise ApiError(
            "validation_error",
            "Send accountId or accountDir, not both",
            {"field": "accountId", "reason": "both"},
        )
    rules.validate_kind(kind)
    rules.validate_model(model)
    rules.validate_ident(pane, "pane")
    rules.validate_cwd(cwd)
    if where is not None:
        rules.validate_where(where)
    if effort is not None:  # the column's own shape (`rules.LANE_EFFORT_RE`), not a whitelist
        rules.validate_lane_effort(effort)
    with write_tx(db, bus) as tx:
        agent = tx.query_one(
            "SELECT role, successor_id, herdr_session, is_coordinator, is_operator, is_launcher,"
            " is_crewhub_lead, disabled FROM agents WHERE principal_id = ?",
            (name,),
        )
        if agent is None:
            raise ApiError("not_found", "agent not found", status=404)
        first_lane_for: str | None = None
        if not actor.is_human:
            refused = not_a_plain_lead_for(tx, actor.id, name, agent)
            if refused:
                first_lane_for = _first_lane_door(tx, actor, name, agent)
            if refused and first_lane_for is None:
                raise ApiError(
                    "not_your_team",
                    "only a plain lead agent's lane may be written by the crewhub lead",
                    status=403,
                )
        return write_lane_in_tx(
            tx,
            actor_id=actor.id,
            name=name,
            agent=agent,
            session=session,
            pane=pane,
            kind=kind,
            model=model,
            effort=effort,
            cwd=cwd,
            account_dir=account_dir,
            account_id=account_id,
            where=where,
            first_lane_for=first_lane_for,
            expected_revision=expected_revision,
            expect_absent=expect_absent,
        )


_HISTORY_SENTENCE = (
    "this agent has history (tickets, messages, actions or rights point at it):"
    " switch it off instead; nothing was removed"
)


def lane_running_now(reader: Reader, lane: sqlite3.Row) -> bool:
    """The signal for "this agent is running right now" (CL-542 and the removal's refusal): the
    probe saw the lane's process in herdr (`lane_observations.status` in `capacity.RUNNING`) and
    both the observation and its receipt are younger than `capacity.FRESH_S` (60 s)."""
    from crewhub_loops.domain import capacity

    cut = to_iso(utcnow() - timedelta(seconds=capacity.FRESH_S))
    seen = reader.query(
        "SELECT status, observed_at, received_at FROM lane_observations"
        " WHERE session = ? AND name = ?",
        (lane["session"], lane["name"]),
    )
    return any(
        r["status"] in capacity.RUNNING
        and str(r["observed_at"]) >= cut
        and str(r["received_at"]) >= cut
        for r in seen
    )


def agent_running_now(reader: Reader, name: str) -> bool:
    """`lane_running_now` for the lane of the agent `name` (False when it has no lane row)."""
    lane = reader.query_one("SELECT id, session, name FROM agent_lanes WHERE agent_id = ?", (name,))
    return lane is not None and lane_running_now(reader, lane)


def _delete_principal(tx: Tx, name: str) -> None:
    with authorize(tx, IDENTITY, one_row("principals", DELETE, name)):
        tx.execute("DELETE FROM principals WHERE id = ?", (name,))


def _delete_agent_rows(
    tx: Tx, name: str, lane: sqlite3.Row | None, *, principal: bool = True
) -> tuple[list[str], int]:
    """The deletes of the removal, in their order: (what was removed, how many key rows). An
    `IntegrityError` means something points at the agent (its history). `principal=False`
    (CL-683): the principal's own DELETE is left to the caller, which makes it right after its
    audit record (the audit accepts a key-shaped name only while it is a stored principal); the
    list still says "principal" when it is to go."""
    removed = ["agent"]
    with authorize(tx, IDENTITY, (Entry("agent_keys", DELETE, name),)):
        keys = tx.execute("DELETE FROM agent_keys WHERE agent_id = ?", (name,)).rowcount
    if lane is not None:
        tx.execute("DELETE FROM agent_lanes WHERE agent_id = ?", (name,))
        removed.append("lane")
    # A live project refused before this (`check_agent_removable`), and would refuse here again
    tx.execute(
        "DELETE FROM agent_projects WHERE agent_id = ? AND project_id IN"
        " (SELECT id FROM projects WHERE archived_at IS NOT NULL)",
        (name,),
    )
    # CL-584: the agent's uploaded picture goes with it, in this transaction (its file is
    # removed by the uploads janitor's orphan sweep)
    tx.execute(
        "UPDATE attachments SET deleted_at = ? WHERE deleted_at IS NULL AND id ="
        " (SELECT image_id FROM agents WHERE principal_id = ?)",
        (now_iso(), name),
    )
    if tx.execute("DELETE FROM dm_threads WHERE agent_id = ?", (name,)).rowcount:
        removed.append("dm thread")
    # CL-969: how far it has read in Threads goes along. What it wrote there is history: with that
    # the principal cannot go, as with a comment.
    with authorize(tx, IDENTITY, (Entry("thread_reads", DELETE, None, key=name),)):
        tx.execute("DELETE FROM thread_reads WHERE reader_id = ?", (name,))
    # CL-554: the agent's OWN start requests (`agent_id`; the first-key registration is two
    # columns of that row) are not history, they are the wizard click that made the lead. A
    # request that only names the agent as `requested_by` is another principal's and stays.
    if tx.execute("DELETE FROM lead_start_requests WHERE agent_id = ?", (name,)).rowcount:
        removed.append("start requests")
    gone = (*one_row("agents", DELETE, name), *external_limits.gone(tx, name))
    with authorize(tx, IDENTITY, gone):
        tx.execute("DELETE FROM agents WHERE principal_id = ?", (name,))
    if _only_archived_projects_point_at(tx, name):
        # the principal stays: its name is history on the archived project; the agent is gone
        return removed, keys
    if principal:
        _delete_principal(tx, name)
    removed.append("principal")
    return removed, keys


def _only_archived_projects_point_at(tx: Tx, name: str) -> bool:
    """CL-552: True when the ONLY rows that still point at the principal are archived projects
    (their `lead_id`, kept as history: an archived project is read-only). Found by deleting the
    principal inside a savepoint with the foreign keys deferred and reading `PRAGMA
    foreign_key_check`; the savepoint is rolled back, nothing is changed. Anything else pointing
    at it (a ticket, a message, a live project...) makes this False, and the real delete then
    refuses as it always did."""
    archived = {
        int(r["rowid"])
        for r in tx.query(
            "SELECT rowid FROM projects WHERE archived_at IS NOT NULL AND lead_id = ?", (name,)
        )
    }
    if not archived:
        return False
    tx.execute("SAVEPOINT principal_probe")
    try:
        tx.execute("PRAGMA defer_foreign_keys = ON")
        _delete_principal(tx, name)
        # WITHOUT ROWID tables report no rowid (None): no archived project matches (refused)
        pointing = {
            (str(r["table"]), None if r["rowid"] is None else int(r["rowid"]))
            for r in tx.query("PRAGMA foreign_key_check")
        }
    finally:
        tx.execute("ROLLBACK TO principal_probe")
        tx.execute("RELEASE principal_probe")
        tx.execute("PRAGMA defer_foreign_keys = OFF")
    return pointing == {("projects", rowid) for rowid in archived}


def ending_memberships(tx: Tx, name: str) -> list[str]:
    """The projects, by slug, where a membership ends when the agent is removed: the archived ones,
    and the ones it leads, which the owner's confirmation archives first."""
    rows = tx.query(
        "SELECT p.slug FROM agent_projects m JOIN projects p ON p.id = m.project_id"
        " WHERE m.agent_id = ? AND (p.archived_at IS NOT NULL OR p.lead_id = m.agent_id)"
        " ORDER BY p.slug",
        (name,),
    )
    return [str(row["slug"]) for row in rows]


def ending_rules(tx: Tx, name: str) -> list[list[str]]:
    """What goes off when the agent is removed: the kind, the name and the project of each. The
    card counts them and never says a name, which an agent can choose."""
    from crewhub_loops.domain import automations, scheduled_tasks

    tasks = [("scheduled task", row) for row in scheduled_tasks.on_for(tx, name)]
    ending = [("automation", r) for r in automations.naming(tx, name) if r["state"] == "on"]
    return [
        [kind, automations.display_name(str(row["name"])), str(row["slug"])]
        for kind, row in tasks + ending
    ]


def check_agent_removable(
    tx: Tx, *, actor: Any, name: str, revoke_keys: bool = False, trial: bool = False
) -> tuple[sqlite3.Row | None, int]:
    """Every refusal of `remove_agent`, and nothing else is done: (the agent's lane row or None,
    its number of LIVE keys). A live key refuses ("the owner revokes it first") unless
    `revoke_keys` (CL-539: the owner's confirmed request revokes them in the same transaction);
    every other refusal is the same either way. The owner's request calls this when the card is
    made, so a refusal is said before the click and nothing is done, and again when it runs.
    `trial` (the request's `prepare`, CL-539): the history refusal too, found by trying the very
    deletes of the removal inside a savepoint that is rolled back, so nothing is changed."""

    agent = tx.query_one(
        "SELECT role, successor_id, is_coordinator, is_operator, is_launcher, is_crewhub_lead"
        " FROM agents WHERE principal_id = ?",
        (name,),
    )
    if agent is None:
        raise ApiError("not_found", "agent not found", status=404)
    flagged = (
        agent["successor_id"] is not None
        or agent["is_coordinator"]
        or agent["is_operator"]
        or agent["is_launcher"]
        or agent["is_crewhub_lead"]
        or delegations.is_protected(tx, name)
    )
    if not actor.is_human and (name == actor.id or agent["role"] != "lead" or flagged):
        raise ApiError(
            "not_your_team",
            "only a plain lead agent may be removed by the crewhub lead",
            status=403,
        )
    if not actor.is_human and is_external(tx, name):
        raise ApiError(
            "not_your_team", "an external bot is removed by the owner in the web", status=403
        )
    if flagged:
        raise ApiError(
            "conflict",
            "this agent holds a role (crewhub lead, coordinator, operator, launcher or a"
            " protected name): hand the role over first",
            status=409,
        )
    led = [
        str(r["slug"])
        for r in tx.query(
            "SELECT slug FROM projects WHERE lead_id = ? AND archived_at IS NULL ORDER BY slug",
            (name,),
        )  # CL-552: an archived project is read-only, its lead cannot be changed: never blocks
    ]
    if led:
        raise ApiError(
            "conflict",
            f"this agent is the lead of {', '.join(led)}: assign another lead first",
            status=409,
        )
    member = [
        str(r["slug"])
        for r in tx.query(
            "SELECT p.slug FROM agent_projects m JOIN projects p ON p.id = m.project_id"
            " WHERE m.agent_id = ? AND p.archived_at IS NULL ORDER BY p.slug",
            (name,),
        )  # an archived project is read-only: a membership there goes with the agent
    ]
    if member:
        raise ApiError(
            "conflict",
            f"this agent is a member of {', '.join(member)}: remove it from the project first",
            status=409,
        )
    counted = tx.query_one(
        "SELECT COUNT(*) AS n FROM agent_keys WHERE agent_id = ? AND revoked_at IS NULL", (name,)
    )
    live_keys = 0 if counted is None else int(counted["n"])
    if live_keys and not revoke_keys:
        raise ApiError(
            "conflict", "this agent has a live key: the owner revokes it first", status=409
        )
    lane = tx.query_one("SELECT id, session, name FROM agent_lanes WHERE agent_id = ?", (name,))
    if lane is not None and lane_running_now(tx, lane):
        raise ApiError(
            "conflict",
            "this agent's lane is running in herdr just now: stop it first",
            status=409,
        )
    if trial:
        tx.execute("SAVEPOINT agent_remove_trial")
        try:
            _delete_agent_rows(tx, name, lane)
        except sqlite3.IntegrityError:
            raise ApiError("conflict", _HISTORY_SENTENCE, status=409) from None
        finally:
            tx.execute("ROLLBACK TO agent_remove_trial")
            tx.execute("RELEASE agent_remove_trial")
    return lane, live_keys


def remove_agent_in_tx(
    tx: Tx, *, actor: Any, name: str, revoke_keys: bool = False
) -> dict[str, Any]:
    """The checks and the removal of `remove_agent`, in the CALLER's transaction: the owner's and
    the crewhub lead's roads, and the approved owner request of a terminal login (CL-246), whose
    adapter has already narrowed the target to a plain lead. `revoke_keys` (only the owner's
    confirmed request passes it, CL-539): the live keys are revoked FIRST, one audit row
    `keys.revoke` each, in this same transaction, so any later refusal or failure rolls the
    revokes back with everything else.

    An agent that is gone but whose roles could not all be ended then: this finishes that (CL-945).
    """
    if (rest := removal_rest.finish(tx, actor=actor, name=name)) is not None:
        return rest
    lane, live_keys = check_agent_removable(tx, actor=actor, name=name, revoke_keys=revoke_keys)
    revoked = 0
    if live_keys:
        from crewhub_loops.auth.agents import revoke_keys_in_tx

        revoked = len(revoke_keys_in_tx(tx, name, actor_id=actor.id))
    request_ends.agent_made_or_removed(tx, name, made=False)
    memberships = ending_memberships(tx, name)
    ended_there = {"endedMemberships": memberships} if memberships else {}
    try:
        removed, _rows = _delete_agent_rows(tx, name, lane, principal=False)
    except sqlite3.IntegrityError:
        raise ApiError("conflict", _HISTORY_SENTENCE, status=409) from None
    # A role row has no foreign key to its account. When one could not be ended the principal stays,
    # without an agent record: nobody can act as it, and no new account can take the name.
    ended = restriction.end_roles(
        tx, name, actor_id=actor.id, note="The agent was removed", action=IDENTITY
    )
    left = {} if ended else {"unfinished": ["roles"]}  # what `removal_rest` finishes later
    if not ended and "principal" in removed:
        removed.remove("principal")
    from crewhub_loops.domain import assistant, automations, dm, owner_requests, scheduled_tasks

    # What a terminal login asked about it ends (CL-938), its scheduled tasks (CL-938) and
    # automations (CL-952) are switched off, and it is no pinned chat and no assistant any more
    # (CL-952), in the transaction of the removal: when this fails, the agent stays.
    owner_requests.lapse_for_agent(tx, name)
    paused, waiting = scheduled_tasks.pause_for_removed_agent(tx, name, actor_id=actor.id)
    stopped, still = automations.pause_for_removed_agent(tx, name, actor_id=actor.id)
    dm.unpin_removed_agent(tx, name)
    assistant_now = assistant.forget_removed_agent(tx, name, actor_id=actor.id)
    audit.record(
        tx,
        actor_id=actor.id,
        action="agents.remove",
        target_id=name,
        evidence={"removed": removed, "revokedKeys": revoked, **left, **ended_there},
        outcome="removed",
    )
    if "principal" in removed:  # CL-683: right AFTER the record, so the audit still finds the name
        try:
            _delete_principal(tx, name)
        except sqlite3.IntegrityError:
            raise ApiError("conflict", _HISTORY_SENTENCE, status=409) from None
    delegations.emit(tx, "agent.updated", actor_id=actor.id, payload={"agentId": name})
    if lane is not None:
        delegations.emit(tx, "lane.updated", actor_id=actor.id, payload={"laneId": str(lane["id"])})
    return {
        "removed": removed,
        "revokedKeys": revoked,
        **left,
        **ended_there,
        "pausedTasks": paused,
        "offTasks": waiting,
        "pausedAutomations": stopped,
        "offAutomations": still,
        **assistant_now,
    }


def remove_agent(db: Database, bus: Bus | None, *, actor: Any, name: str) -> dict[str, Any]:
    """CL-247: take an agent away: its agent row, its lane row, its (revoked) keys, its empty DM
    thread, its live roles and, when nothing at all points at it, its principal (so the name is
    free again). One transaction, one audit entry (`agents.remove`). The owner (a human admin) may
    do it for any agent that is not protected; an agent caller (the crewhub lead) only for a plain
    lead that is not itself and not protected (the same rule as its first key and its lane). It
    REFUSES, in words, an agent that is flagged or protected, leads or belongs to a live project,
    has a live key, or whose lane the probe saw running just now. An agent that was ever used (a
    ticket, a comment, a delivery, a message, an action, a right: anything with a foreign key to it)
    cannot be deleted: nothing is changed and the answer says to switch it off instead."""
    refuse_pairing(actor)
    with write_tx(db, bus) as tx:
        return remove_agent_in_tx(tx, actor=actor, name=name)


def repair_claude_lanes_without_account(
    db: Database, bus: Bus | None = None
) -> tuple[list[str], int]:
    """CL-397, one time per row: a claude lane with no account (written before CL-388, which
    refuses such a write) gets the standard account (the one whose folder is null: it starts
    without CLAUDE_CONFIG_DIR, as the lane did). ONLY kind `claude` AND a NULL account is touched;
    a lane with an account, and every other kind, never. Nothing writes `agent_actions` any more,
    so no lane has an unfinished action and none is skipped. The revision moves, as for any
    change of the row. Returns the agent names repaired and the number skipped (always 0, kept
    for the caller; nothing to do: `([], 0)`, the normal run); the caller writes the log line."""
    with write_tx(db, bus) as tx:
        standard = tx.query_one("SELECT id FROM claude_accounts WHERE config_dir IS NULL")
        if standard is None:
            return [], 0
        lanes = tx.query(
            "SELECT id, name FROM agent_lanes"
            " WHERE kind = 'claude' AND desired_account IS NULL ORDER BY name"
        )
        repaired: list[str] = []
        for lane in lanes:
            tx.execute(
                "UPDATE agent_lanes SET desired_account = ?, revision = revision + 1"
                " WHERE id = ? AND kind = 'claude' AND desired_account IS NULL",
                (standard["id"], lane["id"]),
            )
            repaired.append(str(lane["name"]))
        return repaired, 0
