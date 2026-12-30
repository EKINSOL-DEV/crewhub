"""Owner requests (CL-246 + CL-269; design: the CL-246 + CL-269 design note, v3).

A terminal login (`auth/cli_logins.py`) can ask for a change; it cannot make it. The change
becomes an OWNER REQUEST: the operation, its target, its payload, what the world must still look
like (`expect`) and an exact `card` for the owner, all frozen in one row. The owner approves it in
the web; the same login then asks to EXECUTE it, with no body, and the server does the change as
the owner in ONE transaction with the consumption and the audit rows.

  pending -> approved | declined | expired,   approved -> consumed | expired

What this module never does: take a payload at execute; run an operation twice; run it for another
login or when the issuing web session is gone; widen an operation (each one is a closed adapter);
or call a domain function that opens its own transaction (the adapters use the `*_in_tx` bodies).
"""

import hashlib
import json
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, get_args

from pydantic import ValidationError

from crewhub_loops.api.bus import Bus
from crewhub_loops.api.errors import ApiError, revision_conflict
from crewhub_loops.auth.agents import fingerprint_of
from crewhub_loops.auth.cli_logins import _owner_ok, session_alive
from crewhub_loops.auth.deps import Principal
from crewhub_loops.auth.write_catalogue import IDENTITY
from crewhub_loops.contracts.common import Request
from crewhub_loops.contracts.owner_requests import (
    RETIRED_OPERATIONS,
    AgentRemovePayload,
    LaneSetPayload,
    LeadKeyPayload,
    LeadNewPayload,
    Operation,
    ProjectCheckoutPayload,
    ProjectLeadPayload,
)
from crewhub_loops.db import migrate as schema
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import agent_validation as rules
from crewhub_loops.domain import (
    approval_context,
    audit,
    delegations,
    host_tasks,
    inventory,
    removal_rest,
    request_cards,
)
from crewhub_loops.domain.agent_admin import create_agent_rows
from crewhub_loops.domain.agents import (
    NEEDS_ACCOUNT,
    PROGRAM_DIR_KIND_CHANGE,
    PROGRAM_DIR_NARROW_ROAD,
    check_agent_removable,
    ending_memberships,
    ending_rules,
    register_first_key_in_tx,
    remove_agent_in_tx,
    resolve_account,
    write_lane_in_tx,
    write_program_dir_in_tx,
)
from crewhub_loops.domain.common import Reader, require_lead_agent
from crewhub_loops.domain.projects import (
    apply_project_update,
    archive_in_tx,
    check_archivable,
    get_project,
    require_active_project,
)
from crewhub_loops.domain.tx import Tx, write_tx
from crewhub_loops.ids import PREFIXES, new_id
from crewhub_loops.textsafe import clean_text
from crewhub_loops.timeutil import now_iso, to_iso, utcnow

REQUEST_TTL = timedelta(minutes=10)
PANE_TTL = timedelta(minutes=15)
POLL_MIN_INTERVAL = 1.0  # seconds between two reads of one request by one login
MAX_EXECUTE_ATTEMPTS = 5
CARD_ORDER = (
    "v", "title", "lines", "operation", "target", "warnings", "fields", "before", "after",
    "terminal", "requestedAt", "expiresAt",
)  # fmt: skip
MAX_PENDING_PER_LOGIN = 10
MAX_PENDING_PER_OWNER = 20
MAX_PENDING_ALL = 50
OPEN = ("pending", "approved")


def _plain(value: object, limit: int = 120) -> str:
    return clean_text(str(value))[:limit]


def _ended() -> ApiError:
    return ApiError("login_ended", "This terminal login has ended: run crewhub login")


def check_login(tx: Tx, login_id: str, owner_user_id: str) -> sqlite3.Row:
    """The login row if it is live NOW, read in the caller's transaction (R2): not revoked, not
    expired, its issuing session alive (read-only) and the owner an enabled admin. Else 401."""
    row = tx.query_one("SELECT * FROM cli_logins WHERE id = ?", (login_id,))
    if (
        row is None
        or row["revoked_at"] is not None
        or row["expires_at"] <= now_iso()
        or session_alive(tx.conn, row["session_id"], row["user_id"]) is None
        or not _owner_ok(tx.conn, row["user_id"], owner_user_id, row["cred_version"])
    ):
        raise _ended()
    return row


# -- the operations: closed adapters ----------------------------------------------------------
# Each adapter is a typed payload, a `prepare` (checks now, says what the world must still look
# like and what the owner's card shows), a `stale` (does the world still look like that?) and a
# `run` (the change, in the executing transaction, as the owner). None of them reads a body at
# execute time and none calls a function that opens its own transaction.


@dataclass(frozen=True)
class Adapter:
    model: type[Request]
    prepare: Callable[[Tx, Any], tuple[str, dict[str, Any], dict[str, Any]]]
    stale: Callable[[Tx, sqlite3.Row], bool]
    run: Callable[[Tx, sqlite3.Row, str], dict[str, Any]]


AGENT_COLUMNS = (
    "role, successor_id, herdr_session, is_coordinator, is_operator, is_launcher,"
    " is_crewhub_lead, disabled"
)


def _agent(tx: Reader, name: str) -> sqlite3.Row | None:
    return tx.query_one(f"SELECT {AGENT_COLUMNS} FROM agents WHERE principal_id = ?", (name,))  # noqa: S608


def _stamp(tx: Reader, name: str) -> str | None:
    row = tx.query_one("SELECT created_at FROM principals WHERE id = ?", (name,))
    return None if row is None else str(row["created_at"])


def _lane(tx: Reader, name: str) -> sqlite3.Row | None:
    return tx.query_one("SELECT * FROM agent_lanes WHERE agent_id = ?", (name,))


def _plain_lead_problem(tx: Reader, name: str) -> str | None:
    """Why `name` is not a plain, unprotected lead agent (the only kind a login may touch)."""
    agent = _agent(tx, name)
    if agent is None:
        return "no such agent"
    if (
        agent["role"] != "lead"
        or agent["successor_id"] is not None
        or agent["is_coordinator"]
        or agent["is_operator"]
        or agent["is_launcher"]
        or agent["is_crewhub_lead"]
        or delegations.is_protected(tx, name)
    ):
        return "only a plain lead agent may be changed from a terminal login"
    return None


def _need_plain(tx: Tx, name: str) -> sqlite3.Row:
    problem = _plain_lead_problem(tx, name)
    if problem == "no such agent":
        raise ApiError("not_found", "agent not found", status=404)
    if problem is not None:
        raise ApiError("not_your_team", problem, status=403)
    agent = _agent(tx, name)
    assert agent is not None
    return agent


def _first_lane_class(tx: Tx, name: str, agent: sqlite3.Row) -> str | None:
    """`self` (the seeded crewhub lead) or `postman` when `name` is one of the two FIRST lanes
    `setup` writes on a database seeded fresh: no lane row, never written before (the lasting
    `lanes.first` audit mark), the same conditions as the crewhub lead's own door."""
    origin = tx.query_one("SELECT value FROM meta WHERE key = ?", (inventory.AUTHORITY_ORIGIN_KEY,))
    if origin is None or origin["value"] != "fresh" or _lane(tx, name) is not None:
        return None
    if agent["disabled"] or agent["successor_id"] is not None or agent["is_launcher"]:
        return None
    if (
        agent["role"] == "lead"
        and agent["is_crewhub_lead"]
        and name not in delegations.PROTECTED_NAMES
    ):
        kind = "self"
    elif name == "postman" and agent["role"] == "router":
        kind = "postman"
    else:
        return None
    if tx.query_one(
        "SELECT 1 FROM audit_entries WHERE action = 'lanes.first'"
        " AND json_extract(evidence, '$.for') = ?",
        (kind,),
    ):
        return None
    return kind


STANDARD_ACCOUNT = "the standard account (no folder)"


def _account_dir(tx: Tx, account_id: int | None) -> str | None:
    """The config folder of account `account_id`, or None for no account, no such row, and the
    STANDARD account (its folder is NULL: never the string "None")."""
    if account_id is None:
        return None
    row = tx.query_one("SELECT config_dir FROM claude_accounts WHERE id = ?", (account_id,))
    return None if row is None or row["config_dir"] is None else str(row["config_dir"])


def _account_words(tx: Tx, account_id: int | None) -> str | None:
    """What a card shows for a lane's account: its folder, `the standard account` when it has no
    folder, None when the lane states none."""
    if account_id is None:
        return None
    return _account_dir(tx, account_id) or STANDARD_ACCOUNT


def _lane_facts(tx: Tx, lane: sqlite3.Row | None) -> dict[str, Any] | None:
    if lane is None:
        return None
    return {
        "session": lane["session"], "kind": lane["kind"], "model": lane["desired_model"],
        "effort": lane["desired_effort"], "cwd": lane["cwd"], "pane": lane["pane"],
        "where": lane["placement"], "account": _account_words(tx, lane["desired_account"]),
    } | ({} if lane["desired_program_dir"] is None else {
        "program folder": lane["desired_program_dir"],  # CL-744: only when the lane has one
    })  # fmt: skip


def _resolve_account(
    tx: Tx, kind: str, selector: str | None, account_id: int | None = None
) -> dict[str, Any] | None:
    """ONE exact claude account for a request, resolved NOW and frozen in `expect`: its id and
    its whole config folder (None for the STANDARD account, which has no folder: never the string
    "None"). Two accounts that end alike are an error, not a pick. CL-308: `account_id` names it
    by number, with the rules of the lane PUT (not together with the folder; no such number is
    refused)."""
    if selector is not None and account_id is not None:
        raise ApiError(
            "validation_error",
            "Send accountId or accountDir, not both",
            {"field": "accountId", "reason": "both"},
        )
    if selector is None and account_id is None:
        if kind == "claude":
            # CL-388: the owner is never asked to approve a claude lane the server would
            # refuse at the write
            raise ApiError("conflict", NEEDS_ACCOUNT, status=409)
        return None
    if kind != "claude":
        raise ApiError("conflict", "only a claude lane has an account", status=409)
    if account_id is not None:
        row = tx.query_one("SELECT id, config_dir FROM claude_accounts WHERE id = ?", (account_id,))
        if row is None:
            raise ApiError("conflict", "there is no claude account with that number", status=409)
    else:
        assert selector is not None
        row = resolve_account(tx, selector)
    return {
        "id": int(row["id"]),
        "configDir": None if row["config_dir"] is None else str(row["config_dir"]),
    }


def _account_changed(tx: Tx, expect: dict[str, Any]) -> bool:
    account = expect.get("account")
    return account is not None and _account_dir(tx, account["id"]) != account["configDir"]


def _validate_lane_values(wanted: Any) -> None:
    rules.validate_kind(wanted.kind)
    rules.validate_model(wanted.model)
    rules.validate_ident(wanted.session, "session")
    rules.validate_cwd(wanted.cwd)
    rules.validate_where(wanted.where)


def _need_db_authority(tx: Tx) -> None:
    authority = tx.query_one("SELECT value FROM meta WHERE key = 'lanes_authority'")
    if authority is None or authority["value"] != "db":
        raise ApiError("authority_files", "Lane configuration is file-owned", status=409)


# project.lead ---------------------------------------------------------------------------------


def _project_lead_prepare(
    tx: Tx, wanted: ProjectLeadPayload
) -> tuple[str, dict[str, Any], dict[str, Any]]:
    project = get_project(tx, wanted.slug)
    require_active_project(tx, str(project["id"]))
    if int(project["revision"]) != wanted.revision:
        raise revision_conflict("project", int(project["revision"]))
    require_lead_agent(tx, wanted.lead_id)
    if project["lead_id"] == wanted.lead_id:
        raise ApiError("conflict", "That agent already leads the project", status=409)
    expect = {
        "projectId": str(project["id"]),
        "revision": int(project["revision"]),
        "currentLead": str(project["lead_id"]),
        "leadStamp": _stamp(tx, wanted.lead_id),  # the identity the project is handed to
    }
    card = {
        "target": {"project": wanted.slug},
        "fields": [
            {"name": "project", "value": wanted.slug},
            {"name": "revision", "value": wanted.revision},
            {"name": "new lead", "value": wanted.lead_id},
        ],
        "before": {"lead": str(project["lead_id"])},
        "after": {"lead": wanted.lead_id},
        "warnings": [],
    }
    return wanted.slug, expect, card


def _project_lead_stale(tx: Tx, request: sqlite3.Row) -> bool:
    expect = json.loads(request["expect"])
    project = tx.query_one("SELECT * FROM projects WHERE id = ?", (expect["projectId"],))
    return (
        project is None
        or project["slug"] != request["target"]
        or project["archived_at"] is not None
        or int(project["revision"]) != expect["revision"]
        or project["lead_id"] != expect["currentLead"]
        or _stamp(tx, json.loads(request["payload"])["leadId"]) != expect["leadStamp"]
    )


def _project_lead_run(tx: Tx, request: sqlite3.Row, owner_id: str) -> dict[str, Any]:
    payload = json.loads(request["payload"])
    row = require_active_project(tx, json.loads(request["expect"])["projectId"])
    apply_project_update(
        tx,
        request["target"],
        row,
        {"lead_id": payload["leadId"]},
        actor_id=owner_id,
        revision=int(payload["revision"]),
        evidence={},
        door=False,
    )
    done = tx.query_one("SELECT revision FROM projects WHERE id = ?", (row["id"],))
    assert done is not None
    return {"project": request["target"], "revision": int(done["revision"])}


# lead.new ---------------------------------------------------------------------------------------


def _key_warning(name: str, digest: str) -> str:
    return (
        f"Approving this lets whoever holds the key {fingerprint_of(digest)} act as the agent "
        f"{name}."
    )


def _lead_new_prepare(tx: Tx, wanted: LeadNewPayload) -> tuple[str, dict[str, Any], dict[str, Any]]:
    rules.validate_lane_name(wanted.name)
    _validate_lane_values(wanted)
    if wanted.program_dir is not None:  # CL-744/CL-770: a NEW codex or opencode lane's own folder
        rules.validate_program_dir(wanted.kind, wanted.program_dir)
    if wanted.name in delegations.PROTECTED_NAMES:
        raise ApiError("not_your_team", "That name is reserved", status=403)
    if _stamp(tx, wanted.name) is not None:
        raise ApiError("exists", "Agent already exists", {"field": "name"})
    _need_db_authority(tx)
    account = _resolve_account(tx, wanted.kind, wanted.account_dir, wanted.account_id)
    # CL-681 (a named exception): a NEW name that looks like a key is refused when the request is
    # MADE, so a doomed request never reaches the owner's Confirm card; the LAST check, so every
    # answer above (taken, authority, account, the lane's fields) still comes first
    rules.validate_new_name(wanted.name)
    expect = {"absent": wanted.name, "session": wanted.session, "account": account}
    values = {
        "program": wanted.kind, "model": wanted.model, "effort": wanted.effort,
        "folder": wanted.cwd, "session": wanted.session, "place": wanted.where,
        "account": None if account is None else account["configDir"] or STANDARD_ACCOUNT,
    }  # fmt: skip
    if wanted.program_dir is not None:  # CL-744: the owner sees the home the lane will run on
        values["program folder"] = wanted.program_dir
    card = {
        "target": {"agent": wanted.name},
        "fields": [{"name": "name", "value": wanted.name}]
        + [{"name": k, "value": v} for k, v in values.items()]
        + [{"name": "first key", "value": fingerprint_of(wanted.key_digest)}],
        "before": None,
        "after": values,
        "warnings": [
            _key_warning(wanted.name, wanted.key_digest),
            "A pane for this agent will be recorded once, within 15 minutes, by this terminal.",
        ],
        "panePending": True,
    }
    return wanted.name, expect, card


def _lead_new_stale(tx: Tx, request: sqlite3.Row) -> bool:
    return _stamp(tx, request["target"]) is not None or _account_changed(
        tx, json.loads(request["expect"])
    )  # the name must still be free, and the account still the one the owner saw


def _lead_new_run(tx: Tx, request: sqlite3.Row, owner_id: str) -> dict[str, Any]:
    payload = json.loads(request["payload"])
    name = request["target"]
    _need_db_authority(tx)
    account = json.loads(request["expect"])["account"]
    create_agent_rows(
        tx, actor_id=owner_id, name=name, display_name=name,
        herdr_session=payload["session"], role="lead",
    )  # fmt: skip
    fingerprint = register_first_key_in_tx(
        tx, actor_id=owner_id, name=name, digest=payload["keyDigest"]
    )
    agent = _agent(tx, name)
    written = write_lane_in_tx(
        tx, actor_id=owner_id, name=name, agent=agent, session=payload["session"], pane=None,
        kind=payload["kind"], model=payload["model"], effort=payload["effort"], cwd=payload["cwd"],
        account_dir=None if account is None else account["configDir"],
        account_id=None if account is None else account["id"],
        where=payload["where"], expect_absent=True,
    )  # fmt: skip
    if payload.get("programDir") is not None:  # CL-744: the owner's confirmed folder, audited
        lane = tx.query_one("SELECT * FROM agent_lanes WHERE id = ?", (written["laneId"],))
        written = write_program_dir_in_tx(
            tx, actor_id=owner_id, lane=lane, program_dir=payload["programDir"]
        )
    until = to_iso(utcnow() + PANE_TTL)
    tx.execute(
        "UPDATE owner_requests SET pane_state = 'open', pane_lane_id = ?, pane_revision = ?,"
        " pane_agent_stamp = ?, pane_expires_at = ? WHERE id = ?",
        (written["laneId"], written["revision"], _stamp(tx, name), until, request["id"]),
    )
    return {
        "agent": name, "laneId": written["laneId"], "revision": written["revision"],
        "fingerprint": fingerprint, "panePending": True, "paneUntil": until,
    }  # fmt: skip


# lead.key ---------------------------------------------------------------------------------------


def _is_off(tx: Tx, name: str) -> bool:
    row = tx.query_one("SELECT disabled FROM agents WHERE principal_id = ?", (name,))
    return row is not None and bool(row["disabled"])


def _need_on(tx: Tx, name: str) -> None:
    """An agent that is off gets no key and no lane, as in the chat."""
    if _is_off(tx, name):
        raise ApiError("conflict", "The agent is switched off. Switch it on first", status=409)


def _lead_key_prepare(tx: Tx, wanted: LeadKeyPayload) -> tuple[str, dict[str, Any], dict[str, Any]]:
    _need_plain(tx, wanted.name)
    _need_on(tx, wanted.name)
    if tx.query_one("SELECT 1 FROM agent_keys WHERE agent_id = ?", (wanted.name,)):
        raise ApiError("conflict", "This agent has or had a key", status=409)
    expect = {"agentStamp": _stamp(tx, wanted.name), "everKeyed": False}
    card = {
        "target": {"agent": wanted.name},
        "fields": [
            {"name": "agent", "value": wanted.name},
            {"name": "key", "value": fingerprint_of(wanted.key_digest)},
        ],
        "before": {"keys": 0},
        "after": {"keys": 1},
        "warnings": [_key_warning(wanted.name, wanted.key_digest)],
    }
    return wanted.name, expect, card


def _ends_too(reader: Reader, name: str) -> dict[str, Any]:
    """What else a removal ends and its card names: in how many projects it has roles, and whether
    it is the assistant."""
    from crewhub_loops.domain import assistant, restriction

    return {
        "roleProjects": restriction.count_role_projects(reader, name),
        "assistant": assistant.is_chosen(reader, name),
    }


def _agent_stale(tx: Tx, request: sqlite3.Row) -> bool:
    """The agent is the same one (identity stamp) and, where the request recorded them, its lane
    and the lane's revision are as they were. A delete-and-recreate under the same name fails."""
    expect = json.loads(request["expect"])
    if _stamp(tx, request["target"]) != expect["agentStamp"] or _account_changed(tx, expect):
        return True
    if "archive" not in expect and _is_off(tx, request["target"]):
        return True  # only a removal goes on: off first and then remove is the ordinary order
    if "archive" in expect and [
        (str(p["id"]), int(p["revision"])) for p in _led_live_projects(tx, request["target"])
    ] != [(a["id"], a["revision"]) for a in expect["archive"]]:
        return True  # CL-550: a live project it leads was added, archived or changed: void
    # Only a removal's card: it names where a membership ends (one that does not, names none)
    if "archive" in expect and ending_memberships(tx, request["target"]) != expect.get(
        "memberships", []
    ):
        return True
    if "archive" in expect and ending_rules(tx, request["target"]) != expect.get("rules", []):
        return True  # and what goes off (CL-952)
    if "roleProjects" in expect:  # a card of before this has neither
        now = _ends_too(tx, request["target"])
        if now != {key: expect[key] for key in now}:
            return True
    if "liveKeys" in expect:
        counted = tx.query_one(
            "SELECT COUNT(*) AS n FROM agent_keys WHERE agent_id = ? AND revoked_at IS NULL",
            (request["target"],),
        )
        if (0 if counted is None else int(counted["n"])) != expect["liveKeys"]:
            return True
    if "everKeyed" in expect and tx.query_one(
        "SELECT 1 FROM agent_keys WHERE agent_id = ?", (request["target"],)
    ):
        return True
    if "laneId" in expect:
        lane = _lane(tx, request["target"])
        have = None if lane is None else (str(lane["id"]), int(lane["revision"]))
        want = None if expect["laneId"] is None else (expect["laneId"], expect["laneRevision"])
        return have != want
    return False


def _lead_key_run(tx: Tx, request: sqlite3.Row, owner_id: str) -> dict[str, Any]:
    payload = json.loads(request["payload"])
    fingerprint = register_first_key_in_tx(
        tx, actor_id=owner_id, name=request["target"], digest=payload["keyDigest"]
    )
    return {"agent": request["target"], "fingerprint": fingerprint}


# lane.set ---------------------------------------------------------------------------------------


def _lane_set_prepare(tx: Tx, wanted: LaneSetPayload) -> tuple[str, dict[str, Any], dict[str, Any]]:
    if wanted.program_dir is not None:  # CL-744: refused, never ignored (only the narrow road)
        raise ApiError(
            "validation_error",
            PROGRAM_DIR_NARROW_ROAD,
            {"field": "programDir", "reason": "narrow_road"},
            status=422,  # CL-744 (Sol r2): the specified status of this refusal
        )
    _validate_lane_values(wanted)
    rules.validate_ident(wanted.pane, "pane")
    agent = _agent(tx, wanted.name)
    if agent is None:
        raise ApiError("not_found", "agent not found", status=404)
    first = None
    if _plain_lead_problem(tx, wanted.name) is not None:
        first = _first_lane_class(tx, wanted.name, agent)
        if first is None:
            raise ApiError(
                "not_your_team",
                "only a plain lead agent, or a fresh install's first lane, may be written",
                status=403,
            )
    _need_on(tx, wanted.name)
    if wanted.session != agent["herdr_session"]:
        raise ApiError(
            "conflict",
            "this agent belongs to another herdr session: give that one with --session",
            status=409,
        )
    account = _resolve_account(tx, wanted.kind, wanted.account_dir, wanted.account_id)
    _need_db_authority(tx)
    lane = _lane(tx, wanted.name)
    if wanted.expected_revision is not None and (
        lane is None or int(lane["revision"]) != wanted.expected_revision
    ):
        raise ApiError("request_stale", "The lane changed since it was read", status=409)
    expect = {
        "agentStamp": _stamp(tx, wanted.name),
        "laneId": None if lane is None else str(lane["id"]),
        "laneRevision": None if lane is None else int(lane["revision"]),
        "first": first,
        "account": account,
    }
    after = {
        "session": wanted.session, "kind": wanted.kind, "model": wanted.model,
        "effort": wanted.effort, "cwd": wanted.cwd, "pane": wanted.pane, "where": wanted.where,
        "account": None if account is None else account["configDir"] or STANDARD_ACCOUNT,
    }  # fmt: skip
    if lane is not None and lane["desired_program_dir"] is not None:
        if (
            wanted.kind != lane["kind"]
        ):  # CL-744: told now, not at the owner's click (CL-770: any kind change)
            raise ApiError("conflict", PROGRAM_DIR_KIND_CHANGE, status=409)
        after["program folder"] = lane["desired_program_dir"]  # kept: the card says so
    card = {
        "target": {"agent": wanted.name},
        "fields": [{"name": "agent", "value": wanted.name}]
        + [{"name": k, "value": v} for k, v in after.items()],  # `after` holds `account` already
        "before": _lane_facts(tx, lane),
        "after": after,
        "warnings": ["This is the first lane of this install."] if first else [],
    }
    return wanted.name, expect, card


def _lane_set_run(tx: Tx, request: sqlite3.Row, owner_id: str) -> dict[str, Any]:
    payload = json.loads(request["payload"])
    expect = json.loads(request["expect"])
    name = request["target"]
    agent = _agent(tx, name)
    # the class the owner approved must still hold NOW (a flag set since would make it a role the
    # login may not touch): a plain lead, or still exactly that fresh install's first lane
    if agent is None or (
        _plain_lead_problem(tx, name) is not None
        if expect["first"] is None
        else _first_lane_class(tx, name, agent) != expect["first"]
    ):
        raise ApiError("request_stale", "The agent is no longer what was approved", status=409)
    written = write_lane_in_tx(
        tx, actor_id=owner_id, name=name, agent=agent, session=payload["session"],
        pane=payload["pane"], kind=payload["kind"], model=payload["model"],
        effort=payload["effort"], cwd=payload["cwd"],
        account_dir=None if expect["account"] is None else expect["account"]["configDir"],
        account_id=None if expect["account"] is None else expect["account"]["id"],
        where=payload["where"], first_lane_for=expect["first"],
        expected_revision=expect["laneRevision"], expect_absent=expect["laneId"] is None,
    )  # fmt: skip
    return {"agent": name, "laneId": written["laneId"], "revision": written["revision"]}


# agent.remove -----------------------------------------------------------------------------------


def _refuse_external_removal(tx: Tx, name: str) -> None:
    """CL-314: the same sentence as the direct road: an external bot is the owner's, in the web."""
    from crewhub_loops.domain.agents import is_external

    if is_external(tx, name):
        raise ApiError(
            "not_your_team", "an external bot is removed by the owner in the web", status=403
        )


def _led_live_projects(tx: Tx, name: str) -> list[sqlite3.Row]:
    """The LIVE projects `name` leads, by slug (CL-550): what a confirmed remove archives first."""
    return tx.query(
        "SELECT id, slug, revision FROM projects WHERE lead_id = ? AND archived_at IS NULL"
        " ORDER BY slug",
        (name,),
    )


def _led_line(name: str, slugs: list[str]) -> str:
    """The one line the card says, from the server's own plan: `a leads 1 live project: a`."""
    plural = "" if len(slugs) == 1 else "s"
    return f"{name} leads {len(slugs)} live project{plural}: {', '.join(slugs)}"


def _rules_line(ending: list[list[str]]) -> str:
    """Numbers and projects only: an agent can choose the name of a task or an automation."""
    kinds = [kind for kind, _name, _slug in ending]
    counted = " and ".join(
        f"{kinds.count(kind)} {kind}{'' if kinds.count(kind) == 1 else 's'}"
        for kind in ("scheduled task", "automation")
        if kind in kinds
    )
    where = ", ".join(sorted({slug for _kind, _name, slug in ending}))
    return f"Goes off, until somebody chooses who takes it over: {counted}, in {where}."


def _agent_finish_prepare(tx: Tx, name: str) -> tuple[str, dict[str, Any], dict[str, Any]]:
    """The card of a removal that left roles behind (CL-945)."""
    ending = ending_rules(tx, name)
    expect = {
        "finish": True, "archive": [], "memberships": [], "liveKeys": 0,
        "rules": ending, **_ends_too(tx, name),
        "agentStamp": _stamp(tx, name), "laneId": None, "laneRevision": None,
    }  # fmt: skip
    card = {
        "target": {"agent": name},
        "fields": [{"name": "agent", "value": name}],
        "before": {"lane": None},
        "after": None,
        "warnings": [
            "The agent is gone already, but its roles could not all be ended then. They end now,"
            " and its name is free again when nothing else points at it."
        ]
        + ([_rules_line(ending)] if ending else []),
    }
    return name, expect, card


def _agent_remove_prepare(
    tx: Tx, wanted: AgentRemovePayload
) -> tuple[str, dict[str, Any], dict[str, Any]]:
    if removal_rest.unfinished(tx, wanted.name):
        return _agent_finish_prepare(tx, wanted.name)
    _refuse_external_removal(tx, wanted.name)
    _need_plain(tx, wanted.name)
    lane = _lane(tx, wanted.name)
    led = _led_live_projects(tx, wanted.name)
    memberships = ending_memberships(tx, wanted.name)
    ending = ending_rules(tx, wanted.name)
    # CL-539: every refusal of the removal is said NOW, before the card exists and before any click
    # (a running agent, a live project it belongs to, a protected one, one with history: the
    # deletes are tried in a savepoint and rolled back); only the live keys do
    # not refuse: this very confirmation revokes them. Nothing is changed here.
    owner = Principal(id="owner", kind="user", display_name="owner", via="session", role="admin")
    # CL-550: a lead of LIVE projects is not refused: this confirmation archives them first. The
    # refusals of the archive (open tickets, a running lead, work in flight) and then the removal's
    # own are tried NOW in a savepoint that is rolled back (nothing is changed).
    tx.execute("SAVEPOINT agent_archive_trial")
    try:
        for project in led:
            row = get_project(tx, str(project["slug"]))
            check_archivable(tx, row)
            archive_in_tx(tx, row, wanted.name, action=IDENTITY, emit=False)
        _lane_row, live = check_agent_removable(
            tx, actor=owner, name=wanted.name, revoke_keys=True, trial=True
        )
    finally:
        tx.execute("ROLLBACK TO agent_archive_trial")
        tx.execute("RELEASE agent_archive_trial")
    expect = {
        "archive": [
            {"id": str(p["id"]), "slug": str(p["slug"]), "revision": int(p["revision"])}
            for p in led
        ],  # the plan: a project added or changed since voids the confirm
        "memberships": memberships,
        "rules": ending,
        **_ends_too(tx, wanted.name),
        "agentStamp": _stamp(tx, wanted.name),
        "laneId": None if lane is None else str(lane["id"]),
        "laneRevision": None if lane is None else int(lane["revision"]),
        "liveKeys": live,  # the COUNT the card names: a key made or revoked since = stale
    }
    keys = (
        f"Its {live} access key{'s are' if live != 1 else ' is'} revoked, and its agent row, lane"
        " and principal are removed."
        if live
        else "Its agent row, lane and principal are removed."
    )
    slugs = [str(p["slug"]) for p in led]
    card = {
        "target": {"agent": wanted.name},
        "fields": [{"name": "agent", "value": wanted.name}]
        + ([{"name": "live projects", "value": _led_line(wanted.name, slugs)}] if led else []),
        "before": {"lane": _lane_facts(tx, lane)},
        "after": None,
        "warnings": (
            [
                f"One confirmation ARCHIVES {'it' if len(slugs) == 1 else 'them'} first (read-only,"
                f" its history stays) and then removes the agent: {', '.join(slugs)}."
            ]
            if led
            else []
        )
        + (
            [
                f"Its membership of the project{'' if len(memberships) == 1 else 's'}"
                f" {', '.join(memberships)} ends too, and does not come back when a project is"
                " opened again."
            ]
            if memberships
            else []
        )
        + ([_rules_line(ending)] if ending else [])
        + [f"{keys} History keeps it from going."],
    }
    return wanted.name, expect, card


def _agent_remove_run(tx: Tx, request: sqlite3.Row, owner_id: str) -> dict[str, Any]:
    if not json.loads(request["expect"]).get("finish"):
        _refuse_external_removal(tx, request["target"])
        _need_plain(tx, request["target"])  # still plain at the moment of the removal
    owner = Principal(id=owner_id, kind="user", display_name=owner_id, via="session", role="admin")
    # CL-550: the live projects it leads are archived FIRST, by the rules of the archive (a refusal
    # rolls the whole confirmation back: nothing archived, nothing removed), then the agent goes.
    archived: list[str] = []
    for item in json.loads(request["expect"]).get("archive", []):
        row = get_project(tx, item["slug"])
        check_archivable(tx, row, revision=item["revision"])
        archive_in_tx(tx, row, owner_id, action=IDENTITY)
        audit.record(
            tx,
            actor_id=owner_id,
            action="projects.archive_with_remove",
            target_id=str(row["id"]),
            evidence={"projectSlug": item["slug"], "revision": item["revision"]},
            outcome="archived",
        )
        archived.append(item["slug"])
    # CL-539: the owner's confirmation carries the key revoke WITH it: one transaction, the revokes
    # (one audit row each) and the removal, or nothing at all
    done = remove_agent_in_tx(tx, actor=owner, name=request["target"], revoke_keys=True)
    return {**done, "archivedProjects": archived} if archived else done


# project.checkout (CL-516) -------------------------------------------------------------------
# The owner's confirmation BEFORE a computer writes into a project's root folder: `crewhub project
# checkout <slug>` asks, the owner approves the card in the web, the terminal executes and gets the
# FROZEN facts back (repo, branch, folder) and clones exactly those. The execute changes nothing on
# the server (the clone is made on the computer and reported with `POST .../start/report`); the
# request only proves the owner's click and pins what was approved.


def _checkout_facts(tx: Tx, slug: str) -> dict[str, Any]:
    """The start of an ACTIVE project that can still be cloned: pending, stopped or failed (never
    `cloned`), with a root folder. Else a plain refusal."""
    project = tx.query_one(
        "SELECT id, archived_at, root_folder FROM projects WHERE slug = ?", (slug,)
    )
    if project is None:
        raise ApiError("not_found", "Project not found")
    if project["archived_at"] is not None:
        raise ApiError("project_archived", "This project is archived")
    start = tx.query_one("SELECT * FROM project_starts WHERE project_id = ?", (project["id"],))
    if start is None:
        raise ApiError("not_found", "This project does not start from a repo")
    if start["state"] == "cloned":
        raise ApiError("conflict", "The repo is already cloned")
    if not project["root_folder"]:
        raise ApiError(
            "validation_error",
            "The project has no root folder to clone into",
            {"field": "rootFolder"},
        )
    host_tasks.sweep(tx)  # what nobody answered in time is `expired` and blocks nothing
    if host_tasks.clone_open(tx, project["id"]):  # CL-529, one owner per request: "Clone now" asks
        raise ApiError("conflict", "The web is already cloning this project")
    return {
        "projectId": project["id"],
        "owner": start["owner"],
        "repo": start["repo"],
        "branch": start["branch"],
        "rootFolder": project["root_folder"],
    }


def _project_checkout_prepare(
    tx: Tx, wanted: ProjectCheckoutPayload
) -> tuple[str, dict[str, Any], dict[str, Any]]:
    facts = _checkout_facts(tx, wanted.slug)
    branch = facts["branch"] or "the repo's default branch"
    card = {
        "target": {"slug": wanted.slug},
        "fields": [
            {"name": "project", "value": wanted.slug},
            {"name": "repo", "value": f"github.com/{facts['owner']}/{facts['repo']}"},
            {"name": "branch", "value": _plain(branch, 100)},
            {"name": "folder", "value": _plain(facts["rootFolder"], 255)},
        ],
        "before": None,
        "after": {"repo": f"{facts['owner']}/{facts['repo']}", "folder": facts["rootFolder"]},
        "warnings": [
            "Nothing changes on the server. The computer where you ran this command clones the repo"
            " into that folder with its own git login. The folder must be empty. Nothing from the"
            " repo is run."
        ],
    }
    return wanted.slug, facts, card


def _project_checkout_stale(tx: Tx, request: sqlite3.Row) -> bool:
    """Fail closed: the repo, the branch or the folder is not what the owner saw, or it is cloned
    now, or the project is archived."""
    try:
        return bool(_checkout_facts(tx, request["target"]) != json.loads(request["expect"]))
    except ApiError:
        return True


def _project_checkout_run(tx: Tx, request: sqlite3.Row, owner_id: str) -> dict[str, Any]:
    facts = _checkout_facts(tx, request["target"])
    return {
        "slug": request["target"],
        "owner": facts["owner"],
        "repo": facts["repo"],
        "branch": facts["branch"],
        "rootFolder": facts["rootFolder"],
    }


ADAPTERS: dict[str, Adapter] = {
    "project.lead": Adapter(
        ProjectLeadPayload, _project_lead_prepare, _project_lead_stale, _project_lead_run
    ),
    "lead.new": Adapter(LeadNewPayload, _lead_new_prepare, _lead_new_stale, _lead_new_run),
    "lead.key": Adapter(LeadKeyPayload, _lead_key_prepare, _agent_stale, _lead_key_run),
    "lane.set": Adapter(LaneSetPayload, _lane_set_prepare, _agent_stale, _lane_set_run),
    "agent.remove": Adapter(
        AgentRemovePayload, _agent_remove_prepare, _agent_stale, _agent_remove_run
    ),
    "project.checkout": Adapter(
        ProjectCheckoutPayload,
        _project_checkout_prepare,
        _project_checkout_stale,
        _project_checkout_run,
    ),
}


class OperationsDiffer(RuntimeError):  # noqa: N818 (a start stop, named for what it finds)
    """CL-691: the three lists of owner-request operations are not equal; the message is ONE
    sentence that names, per list, what it lacks or has too many."""


TABLE_LIST = "the table owner_request_operations"


def _differences(conn: sqlite3.Connection) -> list[tuple[str, str, list[str]]]:
    """(list, `lacks` or `has too many:`, names) per list that differs. A name that two lists hold
    and the third does not is what the third LACKS; a name only one list holds is what that one has
    TOO MANY. Read-only (one SELECT).

    CL-737: a RETIRED name (`RETIRED_OPERATIONS`) is left out of the TABLE's list before the
    comparison, and only there: the table may still hold it (or not, after the clean-up), and the
    check stays exactly as strict for every other name. A code list that holds a retired name is
    refused as having one too many."""
    retired = set(RETIRED_OPERATIONS)
    lists = {
        "the Operation list (contracts/owner_requests.py)": set(get_args(Operation)),
        "ADAPTERS (domain/owner_requests.py)": set(ADAPTERS),
        TABLE_LIST: {str(row[0]) for row in conn.execute("SELECT id FROM owner_request_operations")}
        - retired,
    }
    every = set().union(*lists.values())
    held = {name: sum(name in names for names in lists.values()) for name in every}
    found: list[tuple[str, str, list[str]]] = []
    for label, names in lists.items():
        lacks = sorted(n for n in every - names if held[n] >= 2)
        extra = sorted(n for n in names if held[n] == 1)
        extra = sorted(set(extra) | (names & retired))
        if lacks:
            found.append((label, "lacks", lacks))
        if extra:
            found.append((label, "has too many:", extra))
    return found


def _sentence(found: list[tuple[str, str, list[str]]]) -> str | None:
    if not found:
        return None
    said = "; ".join(f"{label} {kind} {', '.join(names)}" for label, kind, names in found)
    return "the owner-request operations differ: " + said


def operations_problem(conn: sqlite3.Connection) -> str | None:
    """CL-691: None when the `Operation` list (`contracts/owner_requests.py`), `ADAPTERS` (this
    module) and the rows of `owner_request_operations` (migration 098) name the SAME operations;
    else ONE sentence. The sentence is built from the code's names and the table's rows (whose
    CHECK allows only `a-z` and `.`), never from a request or an exception's text.

    It defends against an honest mistake (a list forgotten when an operation is added); the API
    checks it at every start, after the migrations (`operations_at_start`, `api/main.py`)."""
    return _sentence(_differences(conn))


def operations_at_start(conn: sqlite3.Connection) -> tuple[str | None, list[str]]:
    """The API's start check: (the sentence that stops the start, or None; the names to WARN of).

    A ROLLBACK onto a newer database (`schema.rollback_start`: the allowance of `db/migrate.py`
    is set and the database is newer than this program) is the one case that is not strict: an
    operation that ONLY the table holds is one a newer version added, which this program's lists
    never accept, so it is returned to be warned of, not refused (`guard_schema` says the same of
    every row a newer version added). Everything else still stops the start: the two code lists
    disagreeing, the table LACKING a name the code has. Without the allowance the three must be
    equal."""
    found = _differences(conn)
    if not schema.rollback_start(schema.current_version(conn), len(schema.discover())):
        return _sentence(found), []
    newer = [names for label, kind, names in found if label == TABLE_LIST and kind != "lacks"]
    rest = [d for d in found if not (d[0] == TABLE_LIST and d[1] != "lacks")]
    return _sentence(rest), [name for names in newer for name in names]


def check_operations(conn: sqlite3.Connection) -> None:
    """`operations_problem`, raised as `OperationsDiffer` when there is one."""
    problem = operations_problem(conn)
    if problem is not None:
        raise OperationsDiffer(problem)


# -- the engine ---------------------------------------------------------------------------------


def view(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "operation": row["operation"],
        "target": row["target"],
        "state": row["state"],
        "card": json.loads(row["card"]),
        "created_at": row["created_at"],
        "expires_at": row["expires_at"],
        "approved_at": row["approved_at"],
        "consumed_at": row["consumed_at"],
        "result": None if row["result"] is None else json.loads(row["result"]),
    }


def _expire(tx: Tx, rows: list[sqlite3.Row]) -> None:
    for row in rows:
        tx.execute(
            "UPDATE owner_requests SET state = 'expired' WHERE id = ?"
            " AND state IN ('pending', 'approved')",
            (row["id"],),
        )
        audit.record(
            tx, actor_id=row["user_id"], action="owner_request.expired", target_id=row["id"],
            outcome="expired",
            evidence={"requestId": row["id"], "loginId": row["login_id"],
                      "operation": row["operation"]},
        )  # fmt: skip


def _lapse(tx: Tx, about: str, *values: str | bool) -> None:
    """End the open requests of a terminal login that `about` names, and the owner's page drops the
    card. Not the request that is carried out now."""
    running = approval_context.current(tx)
    rows = tx.query(
        "SELECT id, login_id, user_id, operation FROM owner_requests"  # noqa: S608 - fixed text
        f" WHERE state IN ('pending', 'approved') AND id IS NOT ? AND ({about})",
        (None if running is None else running.request_id, *values),
    )
    _expire(tx, rows)
    for row in rows:
        _announce(tx, str(row["user_id"]), str(row["id"]), "expired")


def lapse_for_agent(tx: Tx, name: str, *, removal: bool = True) -> None:
    """An agent that is removed (CL-938), or switched off or on (`request_ends.agent_switched`): the
    requests about it end. Not `lead.new`: that one makes an agent and waits for none.

    `removal` False: a request to remove it stays. It only takes away, and an agent is switched off
    first and removed then."""
    _lapse(
        tx,
        "(operation IN ('lead.key', 'lane.set') AND target = ?)"
        " OR (operation = 'project.lead' AND json_extract(payload, '$.leadId') = ?)"
        " OR (operation = 'agent.remove' AND target = ? AND ?)",
        name,
        name,
        name,
        removal,
    )
    tx.execute(
        "UPDATE owner_requests SET pane_state = 'void' WHERE pane_state = 'open' AND target = ?",
        (name,),
    )


def lapse_for_archived_project(tx: Tx, project: str) -> None:
    """A project that is archived, or opened again: the requests about it end."""
    _lapse(
        tx,
        "operation IN ('project.lead', 'project.checkout')"
        " AND target = (SELECT slug FROM projects WHERE id = ?)",
        project,
    )


def _sweep(tx: Tx) -> None:
    """Close what lapsed, and say so: one `owner_request.expired` audit row per request."""
    lapsed = tx.query(
        "SELECT id, login_id, user_id, operation FROM owner_requests"
        " WHERE state IN ('pending', 'approved') AND expires_at <= ?",
        (now_iso(),),
    )
    _expire(tx, lapsed)
    tx.execute(
        "UPDATE owner_requests SET pane_state = 'void' WHERE pane_state = 'open'"
        " AND pane_expires_at <= ?",
        (now_iso(),),
    )


def _announce(tx: Tx, user_id: str, request_id: str, state: str) -> None:
    """One live event (CL-298): the owner's open pages refetch the pending list at once instead of
    waiting for the next poll. Ids and a state word only (no card, no payload); the stream shows it
    to that owner alone."""
    payload = {"userId": user_id, "requestId": request_id, "state": state}
    tx.emit("owner-request.updated", actor_id=user_id, payload=payload)


def submit(
    db: Database, bus: Bus | None, login: Principal, operation: str, payload: dict[str, Any],
    owner_user_id: str,
) -> dict[str, Any]:  # fmt: skip
    adapter = ADAPTERS.get(operation)
    if adapter is None:
        raise ApiError("operation_unsupported", "This terminal login cannot ask for that yet")
    try:
        wanted = adapter.model.model_validate(payload)
    except ValidationError:
        raise ApiError(
            "validation_error", f"{operation} does not take that payload", {"field": "payload"}
        ) from None
    canonical_payload = wanted.model_dump(by_alias=True, mode="json")
    with write_tx(db, bus) as tx:
        enrolled = check_login(tx, login.id, owner_user_id)
        _sweep(tx)
        counts = tx.query_one(  # CL-737: a stored request of a retired operation takes no place
            "SELECT sum(login_id = ?) AS mine, sum(user_id = ?) AS owner, count(*) AS every"
            " FROM owner_requests WHERE state IN ('pending', 'approved')"
            " AND operation NOT IN (SELECT value FROM json_each(?))",
            (login.id, enrolled["user_id"], json.dumps(RETIRED_OPERATIONS)),
        )
        assert counts is not None
        if (
            (counts["mine"] or 0) >= MAX_PENDING_PER_LOGIN
            or (counts["owner"] or 0) >= MAX_PENDING_PER_OWNER
            or counts["every"] >= MAX_PENDING_ALL
        ):
            raise ApiError("too_many_requests", "Too many requests wait for the owner")
        target, expect, card_body = adapter.prepare(tx, wanted)
        lines = request_cards.terminal_lines(
            tx, operation, wanted.model_dump(), expect, str(enrolled["label"])
        )
        canonical = json.dumps(
            {"operation": operation, "payload": canonical_payload},
            sort_keys=True,
            separators=(",", ":"),
        )
        now = utcnow()
        ident = new_id(PREFIXES["owner_request"])
        expires = to_iso(now + REQUEST_TTL)
        whole = {
            "v": 1,
            "operation": operation,
            **card_body,
            "title": lines[0]["value"],  # the terminal prints it: the sentence of the card
            "lines": lines,
            "terminal": {
                "label": _plain(enrolled["label"], 64),
                "labelUnverified": True,  # a name the terminal gave itself: it proves nothing
                "loginId": login.id,
                "enrolledAt": enrolled["created_at"],
                "loginExpiresAt": enrolled["expires_at"],
            },
            "requestedAt": to_iso(now),
            "expiresAt": expires,
        }
        # Stored in READING order (CL-299): what is asked, the warnings, the facts, who asks.
        # The web shows `lines` (CL-949); the rest is what the request was made of. A key not
        # listed follows at the end: nothing is dropped.
        card = {k: whole[k] for k in CARD_ORDER if k in whole}
        card.update({k: v for k, v in whole.items() if k not in card})
        tx.execute(
            "INSERT INTO owner_requests (id, login_id, user_id, session_id, operation, target,"
            " payload, expect, card, payload_hash, created_at, expires_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                ident, login.id, enrolled["user_id"], enrolled["session_id"], operation, target,
                json.dumps(canonical_payload, sort_keys=True),
                json.dumps(expect, sort_keys=True), json.dumps(card),
                hashlib.sha256(canonical.encode()).hexdigest(), to_iso(now), expires,
            ),
        )  # fmt: skip
        audit.record(
            tx, actor_id=enrolled["user_id"], action="owner_request.submitted", target_id=ident,
            outcome="pending",
            evidence={"requestId": ident, "loginId": login.id, "operation": operation},
        )  # fmt: skip
        _announce(tx, enrolled["user_id"], ident, "pending")
        row = tx.query_one("SELECT * FROM owner_requests WHERE id = ?", (ident,))
    assert row is not None
    return view(row)


def _retired(row: sqlite3.Row) -> bool:
    """CL-737: a stored request of an operation the product no longer offers."""
    return str(row["operation"]) in RETIRED_OPERATIONS


def _no_longer_offered() -> ApiError:
    return ApiError("request_ended", "This request is no longer offered", status=409)


def read_for_login(db: Database, login: Principal, request_id: str) -> dict[str, Any]:
    """The login's OWN request; another login of the same owner gets 404, and so does a request of
    a retired operation (CL-737: no command asks for one any more)."""
    row = db.query_one(
        "SELECT * FROM owner_requests WHERE id = ? AND login_id = ?", (request_id, login.id)
    )
    if row is None or _retired(row):
        raise ApiError("not_found", "No such request")
    return view(row)


def pending_for_owner(db: Database, user_id: str) -> list[dict[str, Any]]:
    """The cards that wait for the owner; never a request of a retired operation (CL-737), which
    the sweep still ends when it lapses."""
    with db.reading() as reader:  # the time is read INSIDE the lock, as before the move
        rows = reader.query(
            "SELECT * FROM owner_requests WHERE user_id = ? AND state = 'pending'"
            " AND expires_at > ?"
            " ORDER BY created_at",
            (user_id, now_iso()),
        )
    return [view(r) for r in rows if not _retired(r)]


def decide(
    db: Database, bus: Bus | None, owner: Principal, request_id: str, *, approve: bool,
    owner_user_id: str,
) -> dict[str, Any]:  # fmt: skip
    """The owner's click on a pending request; any live owner session may click, but the request
    is only worth approving while the login and its issuing session are alive."""
    with write_tx(db, bus) as tx:
        _sweep(tx)
        row = tx.query_one("SELECT * FROM owner_requests WHERE id = ?", (request_id,))
        if row is None or row["user_id"] != owner.id:
            raise ApiError("not_found", "No such request")
        if _retired(row):  # CL-737: never approved (nor declined: it simply lapses)
            raise _no_longer_offered()
        if row["state"] != "pending":
            raise ApiError("request_ended", "This request is no longer waiting", status=409)
        if approve:
            check_login(tx, row["login_id"], owner_user_id)
        stamp = now_iso()
        tx.execute(
            "UPDATE owner_requests SET state = ?, approved_at = ?, declined_at = ? WHERE id = ?"
            " AND state = 'pending'",
            ("approved" if approve else "declined", stamp if approve else None,
             None if approve else stamp, request_id),
        )  # fmt: skip
        audit.record(
            tx, actor_id=owner.id, action=f"owner_request.{'approved' if approve else 'declined'}",
            target_id=request_id, outcome="approved" if approve else "declined",
            evidence={"requestId": request_id, "loginId": row["login_id"],
                      "operation": row["operation"]},
        )  # fmt: skip
        _announce(tx, owner.id, request_id, "approved" if approve else "declined")
        done = tx.query_one("SELECT * FROM owner_requests WHERE id = ?", (request_id,))
    assert done is not None
    return view(done)


def execute(
    db: Database, bus: Bus | None, login: Principal, request_id: str, owner_user_id: str
) -> dict[str, Any]:
    """Do the approved change, once, as the owner, in ONE transaction: the checks, the change, the
    consumption and every audit row. Takes no payload: what runs is what the owner approved. Any
    refusal rolls the whole thing back and leaves the request as it was (a stale or lapsed one is
    ended in its own small transaction, after)."""
    _charge(db, login.id, request_id)
    verdict: str | None = None
    result: dict[str, Any] = {}
    with write_tx(db, bus) as tx:
        enrolled = check_login(tx, login.id, owner_user_id)
        _sweep(tx)
        row = tx.query_one(
            "SELECT * FROM owner_requests WHERE id = ? AND login_id = ?", (request_id, login.id)
        )
        if row is None:
            raise ApiError("not_found", "No such request")
        if _retired(row):  # CL-737: never carried out, whatever its state
            raise _no_longer_offered()
        if row["state"] == "consumed":
            raise ApiError("request_used", "This request was already executed", status=409)
        if row["state"] != "approved":
            word = "not_approved" if row["state"] == "pending" else "request_ended"
            raise ApiError(word, "The owner has not approved this request", status=409)
        if (
            row["session_id"] != enrolled["session_id"]
        ):  # the binding never differs; belt and braces
            raise _ended()
        adapter = ADAPTERS[row["operation"]]
        if adapter.stale(tx, row):
            tx.execute(
                "UPDATE owner_requests SET state = 'expired' WHERE id = ? AND state = 'approved'",
                (request_id,),
            )
            audit.record(
                tx, actor_id=enrolled["user_id"], action="owner_request.refused",
                target_id=request_id, outcome="stale",
                evidence={"requestId": request_id, "loginId": login.id,
                          "operation": row["operation"], "word": "request_stale"},
            )  # fmt: skip
            verdict = "request_stale"
        else:
            approval_context.bind(tx, approval_context.Approval(request_id, login.id))
            result = adapter.run(tx, row, enrolled["user_id"])
            consumed = tx.execute(
                "UPDATE owner_requests SET state = 'consumed', consumed_at = ?, result = ?"
                " WHERE id = ? AND state = 'approved'",
                (now_iso(), json.dumps(result, sort_keys=True), request_id),
            )
            if consumed.rowcount != 1:
                raise ApiError("request_used", "This request was already executed", status=409)
            audit.record(
                tx, actor_id=enrolled["user_id"], action="owner_request.executed",
                target_id=request_id, outcome="executed",
                evidence={"requestId": request_id, "loginId": login.id,
                          "operation": row["operation"]},
            )  # fmt: skip
    if verdict is not None:
        raise ApiError(
            verdict, "The world changed since the owner approved this: ask again", status=409
        )
    return result


def project_context(db: Database, slug: str) -> dict[str, Any]:
    row = get_project(db, slug)
    return {
        "slug": row["slug"],
        "revision": int(row["revision"]),
        "lead_id": str(row["lead_id"]),
        "archived": row["archived_at"] is not None,
    }


def crewhub_lead_context(db: Database) -> dict[str, Any]:
    row = db.query_one(
        "SELECT principal_id FROM agents WHERE is_crewhub_lead = 1 AND disabled = 0"
        " ORDER BY principal_id LIMIT 1"
    )
    return {"name": None if row is None else str(row["principal_id"])}


# -- limits kept in memory (a restart forgets them; the caps on open requests are in the DB) --
# CL-298, which counters survive a restart: the attempts that guard a SECRET are columns (a wrong
# code burns the code and the global budget in `cli_logins`; `execute_attempts` is a column of the
# request). Only this poll gate is in memory: it limits how often one login READS a request (one a
# second), protects nothing secret, and a restart forgets at most the last second, so a restart
# gives a client nothing it could not have by waiting one second.

_polls: dict[str, float] = {}


def poll_gate(login_id: str) -> None:
    """One read of a request per `POLL_MIN_INTERVAL` per login: a polling loop, not a flood."""
    now = time.monotonic()
    last = _polls.get(login_id)
    if last is not None and now - last < POLL_MIN_INTERVAL:
        raise ApiError("too_many_attempts", "Ask less often", headers={"Retry-After": "1"})
    if len(_polls) > 1000:
        _polls.clear()
    _polls[login_id] = now


def _charge(db: Database, login_id: str, request_id: str) -> None:
    """Count one try to execute, against the request, only for the login that OWNS it (another
    login, a made-up id or a finished request is not charged and cannot exhaust anything). The
    count is a column, so it survives a restart and a flood of ids; it is written in its own small
    transaction so a refused execute does not roll it back. CL-737: a request of a retired operation
    is not charged either (only the sweep changes such a row; `execute` refuses it as ended)."""
    over = False
    with db.write() as conn:
        done = conn.execute(
            "UPDATE owner_requests SET execute_attempts = execute_attempts + 1"
            " WHERE id = ? AND login_id = ? AND state IN ('pending', 'approved')"
            " AND operation NOT IN (SELECT value FROM json_each(?))",
            (request_id, login_id, json.dumps(RETIRED_OPERATIONS)),
        )
        if done.rowcount == 1:
            row = conn.execute(
                "SELECT execute_attempts FROM owner_requests WHERE id = ?", (request_id,)
            ).fetchone()
            over = int(row["execute_attempts"]) > MAX_EXECUTE_ATTEMPTS
    if over:
        raise ApiError("too_many_attempts", "This request was tried too often", status=429)


def end_login(db: Database, login: Principal) -> None:
    """The terminal ends its OWN login (`crewhub logout`): it can only end, never extend. Its open
    requests and any open pane continuation end with it."""
    with write_tx(db) as tx:
        stamp = now_iso()
        done = tx.execute(
            "UPDATE cli_logins SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL",
            (stamp, login.id),
        )
        if done.rowcount != 1:
            raise _ended()
        tx.execute(
            "UPDATE owner_requests SET state = 'expired' WHERE login_id = ?"
            " AND state IN ('pending', 'approved')",
            (login.id,),
        )
        tx.execute(
            "UPDATE owner_requests SET pane_state = 'void' WHERE login_id = ?"
            " AND pane_state = 'open'",
            (login.id,),
        )
        audit.record(
            tx, actor_id=str(login.bound_user), action="cli_login.revoked", target_id=login.id,
            outcome="revoked", evidence={"loginId": login.id},
        )  # fmt: skip


def _pane_permission_void(tx: Tx, request: sqlite3.Row, lane: sqlite3.Row) -> bool:
    """Is what the owner approved still true? The lane is the one execute left (same revision), the
    agent is the SAME agent (identity stamp) and still a plain, unprotected lead (a flag set since
    is a promotion nobody approved), and the account is still the approved folder. None of the
    agent-level changes moves the lane's revision, so each is checked here, in the pane's own
    transaction."""
    name = request["target"]
    if int(lane["revision"]) != int(request["pane_revision"]):
        return True
    if lane["agent_id"] != name or _stamp(tx, name) != request["pane_agent_stamp"]:
        return True
    if _plain_lead_problem(tx, name) is not None:
        return True
    expect = json.loads(request["expect"])
    account = expect.get("account")
    if account is not None and (
        _account_changed(tx, expect) or lane["desired_account"] != account["id"]
    ):
        return True
    return False


def record_pane(
    db: Database, bus: Bus | None, login: Principal, request_id: str, pane: str, owner_user_id: str
) -> dict[str, Any]:
    """Record the pane of a lead the login created, ONCE: only on a consumed `lead.new` whose card
    said so, within `PANE_TTL`, while the login and its issuing session are alive and the lane is
    exactly as the approved execute left it. It writes pane and workspace and nothing else; it is
    not the ordinary lane write."""
    verdict: str | None = None
    result: dict[str, Any] = {}
    rules.validate_ident(pane, "pane")
    with write_tx(db, bus) as tx:
        enrolled = check_login(tx, login.id, owner_user_id)
        _sweep(tx)
        row = tx.query_one(
            "SELECT * FROM owner_requests WHERE id = ? AND login_id = ?", (request_id, login.id)
        )
        if row is None:
            raise ApiError("not_found", "No such request")
        if row["state"] != "consumed" or row["pane_state"] != "open":
            raise ApiError("request_ended", "No pane is waiting to be recorded", status=409)
        lane = tx.query_one("SELECT * FROM agent_lanes WHERE id = ?", (row["pane_lane_id"],))
        if lane is None or _pane_permission_void(tx, row, lane):
            tx.execute("UPDATE owner_requests SET pane_state = 'void' WHERE id = ?", (request_id,))
            verdict = (
                "request_stale"  # the lane, the agent or the account is no longer what was approved
            )
        else:
            approval_context.bind(tx, approval_context.Approval(request_id, login.id))
            workspace = pane.split(":")[0]
            tx.execute(
                "UPDATE agent_lanes SET pane = ?, workspace = ?, host_id = NULL,"
                " revision = revision + 1 WHERE id = ? AND revision = ?",
                (pane, workspace, lane["id"], lane["revision"]),
            )
            revision = int(lane["revision"]) + 1
            tx.execute(
                "UPDATE owner_requests SET pane_state = 'used', pane_used_at = ? WHERE id = ?",
                (now_iso(), request_id),
            )
            audit.record(
                tx, actor_id=enrolled["user_id"], action="lanes.upsert", target_id=str(lane["id"]),
                outcome="updated", evidence={"changed": ["pane"], "revision": revision},
            )  # fmt: skip
            audit.record(
                tx, actor_id=enrolled["user_id"], action="owner_request.pane",
                target_id=request_id, outcome="recorded",
                evidence={"requestId": request_id, "loginId": login.id,
                          "operation": row["operation"]},
            )  # fmt: skip
            delegations.emit(
                tx,
                "lane.updated",
                actor_id=enrolled["user_id"],
                payload={"laneId": str(lane["id"])},
            )
            result = {"laneId": str(lane["id"]), "revision": revision, "pane": pane}
    if verdict is not None:
        raise ApiError(verdict, "The lane changed since it was created: ask again", status=409)
    return result


def agent_context(db: Database, name: str) -> dict[str, Any]:
    """What a login may know of an agent: whether it exists, whether it is a plain lead, whether
    it ever had a key, its identity stamp and its lane. Nothing else (no rights, no digests)."""
    with db.reading() as tx:  # ONE hold across every read, in the order they always ran
        agent = tx.query_one("SELECT role FROM agents WHERE principal_id = ?", (name,))
        if agent is None:
            return {"name": name, "exists": False}
        plain = _plain_lead_problem(tx, name) is None
        lane = _lane(tx, name) if plain else None
        has_key = tx.query_one("SELECT 1 FROM agent_keys WHERE agent_id = ?", (name,)) is not None
        lane_exists = _lane(tx, name) is not None
        stamp = _stamp(tx, name) if plain else None
    return {
        "name": name,
        "exists": True,
        "role": str(agent["role"]),
        "plain": plain,
        "ever_keyed": has_key if plain else None,  # unknown (null) for what a login may not see
        "lane_exists": lane_exists,
        "agent_stamp": stamp,
        "lane": None
        if lane is None
        else {
            "id": str(lane["id"]), "session": lane["session"], "kind": lane["kind"],
            "pane": lane["pane"], "revision": int(lane["revision"]),
        },
    }  # fmt: skip


def key_use_context(db: Database, name: str) -> dict[str, Any]:
    """The last use of a plain lead's own keys: what `lead new` compares to prove a start."""
    with db.reading() as tx:  # one hold for both reads, in their order
        problem = _plain_lead_problem(tx, name)
        if problem is not None:
            raise ApiError("not_found", "No such plain lead")
        row = tx.query_one(
            "SELECT max(last_used_at) AS last, count(*) AS n FROM agent_keys"
            " WHERE agent_id = ? AND scope = 'agent' AND revoked_at IS NULL",
            (name,),
        )
    assert row is not None
    return {"name": name, "last_used_at": row["last"], "live_keys": int(row["n"])}
