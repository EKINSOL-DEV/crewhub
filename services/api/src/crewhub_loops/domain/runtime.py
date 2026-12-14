"""AG3: bounded runtime observations, separate from the authoritative lane inventory.

Missing values stay NULL. An unreadable process may retain an actual start record for the same
pane and conversation, labelled `started`; desired inventory values are never a substitute.
"""

import re
from datetime import datetime, timedelta
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AfterValidator, Field, model_validator

from crewhub_loops.api.bus import Bus
from crewhub_loops.contracts.common import Request
from crewhub_loops.contracts.vocab import ProgramKind
from crewhub_loops.db.connection import Database
from crewhub_loops.domain import features
from crewhub_loops.domain.tx import write_tx
from crewhub_loops.ids import OBSERVED_MODEL_RE, PANE_ID_RE, PRINCIPAL_ID_RE
from crewhub_loops.timeutil import to_iso, utcnow

MAX_BODY_BYTES = 64 * 1024
MAX_LANES = 200
PRUNE_S = 24 * 3600


# `claude-haiku-4-5-20251001`: a dated snapshot of the inventory's `claude-haiku-4-5`
DATED_SNAPSHOT = re.compile(r"-[0-9]{8}(?=\[1m\]$|$)")
SESSION_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
NAME_RE = PRINCIPAL_ID_RE  # CL-646: an agent's name is written once, in `ids`


def _session(value: str | None) -> str | None:
    return value if value is not None and SESSION_RE.fullmatch(value) else None


def _name(value: str | None) -> str | None:
    return value if value is not None and NAME_RE.fullmatch(value) else None


def _pane(value: str | None) -> str | None:
    return value if value is not None and PANE_ID_RE.fullmatch(value) else None


def _conversation(value: str | None) -> str | None:
    if value is None:
        return None
    try:
        return value if str(UUID(value)) == value else None
    except ValueError:
        return None


def _safe_model(value: str | None) -> str | None:
    # Shape screening happens before inventory lookup. Unrecognized values are unknown, never
    # preserved as free text or echoed as validation evidence.
    return value if value is not None and OBSERVED_MODEL_RE.fullmatch(value) else None


def canonical_model(value: str | None, trusted: frozenset[str]) -> str | None:
    """The inventory's id for an observed model, or None. The inventory decides the exact ids: an
    id that IS in it stays as it is (`claude-opus-5-5[1m]` is its own entry); a dated snapshot of
    one (`claude-haiku-4-5-20251001`, what a lane really runs) is that entry (`claude-haiku-4-5`),
    the date taken off, the `[1m]` kept (CL-212: such lanes showed no model). Anything else, a
    family-looking secret included, is unknown."""
    if value is None:
        return None
    if value in trusted:
        return value
    base = DATED_SNAPSHOT.sub("", value, count=1)
    return base if base != value and base in trusted else None


class RuntimeLane(Request):
    session: Annotated[str | None, Field(max_length=64), AfterValidator(_session)]
    name: Annotated[str | None, Field(max_length=64), AfterValidator(_name)]
    kind: ProgramKind | None
    model: Annotated[str | None, Field(max_length=80), AfterValidator(_safe_model)]
    # Observation is not a policy write: codex supports effort values beyond the inventory's set.
    effort: Literal["minimal", "low", "medium", "high", "xhigh", "max", "ultra"] | None
    account: Annotated[int | None, Field(strict=True, ge=1, le=2)]
    permission_mode: (
        Literal["default", "bypassPermissions", "acceptEdits", "plan", "dontAsk"] | None
    )
    session_id: Annotated[str | None, Field(max_length=64), AfterValidator(_conversation)]
    pane: Annotated[str | None, Field(max_length=64), AfterValidator(_pane)]


class RuntimeIn(Request):
    v: Literal[1] = 1
    lanes: Annotated[list[RuntimeLane], Field(max_length=MAX_LANES)]

    @model_validator(mode="after")
    def _unique(self) -> Self:
        keys = [(lane.session, lane.name) for lane in self.lanes]
        if len(set(keys)) != len(keys):
            raise ValueError("Duplicate runtime lanes")
        return self


def store_runtime(
    db: Database,
    bus: Bus,
    actor_id: str,
    payload: RuntimeIn,
    *,
    owner_user_id: str,
    now: datetime | None = None,
) -> None:
    """Only observations change. Authenticate the actor in the route; recheck the owner/flag in
    the write transaction. Prune unseen rows; never refresh the age of a cached start record.

    `source=started` is reserved for trusted executor records, never accepted from the probe.
    A start record survives an unreadable report only with matching pane AND conversation id.
    """
    moment = now or utcnow()
    stamp = to_iso(moment)
    with write_tx(db, bus) as tx:
        features.require_owner_ready(tx, owner_user_id)
        changed = bool(
            tx.execute(
                "DELETE FROM agent_observed WHERE seen_at < ?",
                (to_iso(moment - timedelta(seconds=PRUNE_S)),),
            ).rowcount
        )
        models = frozenset(
            str(row["model"])
            for row in tx.query(
                "SELECT model FROM agent_profiles UNION SELECT model FROM policy_overrides"
                " WHERE model IS NOT NULL AND ended_at IS NULL AND (until IS NULL OR until > ?)",
                (stamp,),
            )
        )
        trusted_models = models
        names = {str(row["principal_id"]) for row in tx.query("SELECT principal_id FROM agents")}
        sessions = {
            str(row["session"])
            for row in tx.query(
                "SELECT herdr_session AS session FROM agents UNION SELECT session FROM agent_lanes"
            )
        }
        for lane in payload.lanes:
            # Unknown names/sessions have no valid observation key; never persist their raw ids.
            if lane.name not in names or lane.session not in sessions:
                continue
            # The inventory decides the exact model ids; a family-looking secret is still unknown.
            model = canonical_model(lane.model, trusted_models)
            old = tx.query_one(
                "SELECT * FROM agent_observed WHERE session = ? AND name = ?",
                (lane.session, lane.name),
            )
            unreadable = all(
                value is None
                for value in (
                    lane.kind,
                    model,
                    lane.effort,
                    lane.account,
                    lane.permission_mode,
                )
            )
            if (
                unreadable
                and old is not None
                and old["source"] == "started"
                and lane.pane is not None
                and lane.session_id is not None
                and old["pane"] == lane.pane
                and old["session_id"] == lane.session_id
            ):
                continue
            values = (
                lane.kind,
                model,
                lane.effort,
                lane.account,
                lane.permission_mode,
                lane.session_id,
                lane.pane,
                "probe",
            )
            columns = (
                "kind",
                "model",
                "effort",
                "account",
                "permission_mode",
                "session_id",
                "pane",
                "source",
            )
            changed |= old is None or tuple(old[key] for key in columns) != values
            tx.execute(
                "INSERT INTO agent_observed (session, name, kind, model, effort, account,"
                " permission_mode, session_id, pane, source, seen_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(session, name) DO UPDATE SET kind=excluded.kind,"
                " model=excluded.model,"
                " effort=excluded.effort, account=excluded.account,"
                " permission_mode=excluded.permission_mode, session_id=excluded.session_id,"
                " pane=excluded.pane, source=excluded.source, seen_at=excluded.seen_at",
                (lane.session, lane.name, *values, stamp),
            )
        if changed:
            tx.emit("team.updated", actor_id=actor_id)
